"""A fake Taia Strings API, implementing the real contract from SPEC.md.

Served over real HTTP on localhost (`http.server.ThreadingHTTPServer`), on an
ephemeral port, so the CLI's `urllib.request`-based client is exercised
exactly as it would be against the real service. This is not a convenience
stub: it enforces the auth header, the 1000-entry cap, the "no jobs on this
project" refusal, the upsert-by-key (counted per key AND per target
language, same as `/tmp/strings_staging.py`'s `batch_segments`) and
source-text-clears-translations rules, and the delta/removed/not_ready/
unchanged semantics of `GET .../export`, including the one hole in the
contract that the CLI has to work around (a hard delete leaves no trace at
all, so it lands in neither `removed` nor `not_ready`).

Test-side helpers below (`add_job`, `set_translation`, `approve`, `reopen`,
`orphan_translation_unit`, `hard_delete`) let a test drive server-side state
directly, the way a reviewer or another integration would, without going
through the CLI's own `push`.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MAX_BATCH = 1000


@dataclass
class Translation:
    text: str
    status: str = "approved"  # "draft" | "approved"


@dataclass
class Segment:
    key: str
    source_text: str
    context: str | None = None
    target_languages: set[str] = field(default_factory=set)
    # translations: language -> Translation
    translations: dict[str, Translation] = field(default_factory=dict)
    # events: list of (version, language_or_None, kind) — "language=None" means
    # the event affects every language (a source-text edit clears all of
    # them at once); "kind" is "removed" for a language tombstone, else
    # "changed". Consulted only by delta export; hard-deleting the whole
    # segment throws this list away too, which is what makes a hard delete
    # invisible to a delta consumer.
    events: list[tuple[int, str | None, str]] = field(default_factory=list)
    # Archived keys are kept (text, translations, history) but left out of
    # `/keys?state=active` and of every export. Archiving a key is reported to
    # a delta consumer like a removal; restoring one is a normal change.
    archived: bool = False
    # A plural key (taia-ops #593): CLDR category -> source text, and per language the
    # translation of each category. `source_text` is then forms["other"].
    forms: dict[str, str] | None = None
    plural_translations: dict[str, dict[str, Translation]] = field(default_factory=dict)


COUNT_KEYS = ("untranslated", "draft", "in_review", "approved", "rejected")
CLDR_ORDER = ("zero", "one", "two", "few", "many", "other")
PLURALITY_CHANGE = (
    "this key is {kind}; converting a key between singular and plural is not supported, "
    "so push it under a new key"
)


class Project:
    def __init__(self) -> None:
        self.version = 0
        self.jobs: set[str] = set()
        self.segments: dict[str, Segment] = {}

    def bump(self) -> int:
        self.version += 1
        return self.version


class FakeTaiaState:
    """The in-memory store behind the fake server, plus test-side helpers."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.projects: dict[str, Project] = {}
        self.lock = threading.Lock()
        # Knobs for `handle_translate`, set by tests.
        self.credits_per_string = 10
        self.engine_fails: set[str] = set()  # languages whose engine call raises
        self.unusable: set[str] = set()  # languages whose answers all come back empty
        self.out_of_credits = False
        # languages another translate run already holds (taia-ops #416): reported as failed
        # "already_running", and answered 409 when nothing else was translated
        self.already_running: set[str] = set()
        self.known_engines = {"basic", "standard", "advanced", "claude-sonnet", "claude-opus"}
        # False models a server that predates key archiving: its /keys routes 404.
        self.archive_supported = True
        # Keys whose plain-string (no `forms`) push is skipped, for the #666 re-send path.
        self.refuse_plain_keys: set[str] = set()
        # Archive calls to answer with a 500, for "archiving failed midway" tests.
        self.fail_archive_calls: set[int] = set()
        self.archive_call_count = 0
        # `archived_keys` in the archive reply: newer servers send it, older ones don't.
        self.archive_reply_names_keys = True
        # Keys a misbehaving server archives on top of the ones it was asked for.
        self.archive_also: list[str] = []
        # A plan-limit refusal (taia-ops #629) every push answers with, when set.
        self.push_refusal: tuple[int, dict] | None = None
        # `GET .../summary`: None answers normally, 500 / 404 make the route fail (404 models
        # a server that predates it), "bad_shape" answers 200 with a body that has no
        # `languages` list.
        self.summary_mode: int | str | None = None
        # Per-language counts to answer with, {language: {"untranslated": n, "draft": n, ...}};
        # missing counts are 0 and `total` is their sum. None derives them from the segments.
        self.summary_counts: dict[str, dict[str, int]] | None = None
        # Entries to answer with verbatim as `languages` (malformed ones included); wins over
        # `summary_counts`.
        self.summary_raw_languages: list | None = None
        # Every pages/strings and pages/build call, in order: (route, body).
        self.page_calls: list[tuple[str, dict]] = []

    def _project(self, project_id: str) -> Project:
        return self.projects.setdefault(project_id, Project())

    # -- test-side helpers -------------------------------------------------

    def add_job(self, project_id: str, language: str) -> None:
        """Register that a translation job exists for `language`."""
        with self.lock:
            self._project(project_id).jobs.add(language)

    def set_translation(
        self, project_id: str, key: str, language: str, text: str, status: str = "approved"
    ) -> None:
        """Directly set a key's translation for one language, as a reviewer would.

        Creates the segment if it does not exist yet (with `key` as a
        placeholder source_text) so tests can set up state without a prior
        push. Bumps the project's shared translation_version.
        """
        with self.lock:
            project = self._project(project_id)
            segment = project.segments.setdefault(
                key, Segment(key=key, source_text=key)
            )
            segment.target_languages.add(language)
            segment.translations[language] = Translation(text=text, status=status)
            version = project.bump()
            segment.events.append((version, language, "changed"))

    def set_plural_translation(
        self, project_id: str, key: str, language: str, forms: dict[str, str],
        status: str = "approved",
    ) -> None:
        """Set every form of a plural key's translation for one language.

        Creates the plural segment if it does not exist yet (its source forms are the
        translation's own categories with the key as text).
        """
        with self.lock:
            project = self._project(project_id)
            segment = project.segments.setdefault(
                key, Segment(key=key, source_text=key, forms={c: key for c in forms})
            )
            segment.target_languages.add(language)
            segment.plural_translations[language] = {
                c: Translation(text=t, status=status) for c, t in forms.items()
            }
            version = project.bump()
            segment.events.append((version, language, "changed"))

    def approve(self, project_id: str, key: str, language: str) -> None:
        with self.lock:
            project = self._project(project_id)
            segment = project.segments[key]
            if segment.forms is not None:
                for tr in segment.plural_translations[language].values():
                    tr.status = "approved"
            else:
                segment.translations[language].status = "approved"
            version = project.bump()
            segment.events.append((version, language, "changed"))

    def reopen(self, project_id: str, key: str, language: str) -> None:
        """Send an approved string back to draft, without touching its text.

        This is exactly what makes a key land in `not_ready` on the next
        delta pull for a status=approved consumer: the row still exists, it
        is still "theirs", it simply has no value under that status filter
        right now.
        """
        with self.lock:
            project = self._project(project_id)
            segment = project.segments[key]
            segment.translations[language].status = "draft"
            version = project.bump()
            segment.events.append((version, language, "changed"))

    def orphan_translation_unit(self, project_id: str, key: str, language: str) -> None:
        """Model the one row shape that lands a key in a delta's `removed[]`.

        On the real server (see `/tmp/strings_staging.py`), a key reaches
        `removed` only when its TranslationUnit has no TranslationSegment
        behind it at all for this language. No route in that file produces
        this on its own: `create_dynamic_string` always makes both rows
        together, and `delete_segment` removes both together too. So this
        is a fabricated row anomaly, useful for exercising the `removed[]`
        envelope in a test, NOT a real server feature and NOT something a
        reviewer or any documented action actually does. The CLI must treat
        a delta's `removed` accordingly: report it, never delete on it (see
        `pull.py`). Contrast with `hard_delete`, which erases the segment
        (and its whole event history) so nothing is left to stamp at all.
        """
        with self.lock:
            project = self._project(project_id)
            segment = project.segments[key]
            segment.translations.pop(language, None)
            segment.target_languages.discard(language)
            version = project.bump()
            segment.events.append((version, language, "removed"))

    def hard_delete(self, project_id: str, key: str) -> None:
        """Delete a key entirely: no row, no event, nothing to stamp.

        The whole point of the fixture: this must reach neither `removed`
        nor `not_ready` in any subsequent delta, because the server itself
        has nothing left to report it with.
        """
        with self.lock:
            project = self._project(project_id)
            project.segments.pop(key, None)
            project.bump()

    def archive_key(self, project_id: str, key: str) -> None:
        """Archive a key directly, as an editor user would."""
        with self.lock:
            project = self._project(project_id)
            self._archive_segment(project, project.segments[key])

    def is_archived(self, project_id: str, key: str) -> bool:
        with self.lock:
            return self._project(project_id).segments[key].archived

    @staticmethod
    def _archive_segment(project: Project, seg: Segment) -> None:
        seg.archived = True
        seg.events.append((project.bump(), None, "removed"))

    def current_version(self, project_id: str) -> int:
        with self.lock:
            return self._project(project_id).version

    # -- request handling ----------------------------------------------

    def handle_push(self, project_id: str, body: dict) -> tuple[int, dict]:
        if self.push_refusal is not None:
            return self.push_refusal
        segments = body.get("segments")
        if not isinstance(segments, list):
            return 400, {"error": "segments must be a list"}
        if len(segments) > MAX_BATCH:
            return 400, {"error": f"at most {MAX_BATCH} segments per call"}

        with self.lock:
            project = self._project(project_id)
            if not project.jobs:
                # Matches the real server: `batch_segments` 400s a project
                # with no jobs at all, before it ever looks at an entry.
                return 400, {"error": "Project has no jobs"}

            created = 0
            updated = 0
            skipped: list[dict] = []
            changed = False
            restored: list[Segment] = []

            for entry in segments:
                if not isinstance(entry, dict):
                    # Real shape: {"reason": "not an object"}, no "key" at
                    # all -- there's nothing to report a key from.
                    skipped.append({"reason": "not an object"})
                    continue
                key = entry.get("key")
                # Match the real server's `(entry.get('source_text') or
                # '').strip()`: a whitespace-only source_text is skipped just
                # like a missing one, not accepted as real content.
                forms = entry.get("forms")
                if forms is not None:
                    # A plural item: forms and no source_text. `other` is required, every
                    # value non-empty, and only CLDR categories are known.
                    if (
                        not isinstance(forms, dict)
                        or not key
                        or "other" not in forms
                        or any(c not in CLDR_ORDER for c in forms)
                        or any(not isinstance(t, str) or not t.strip() for t in forms.values())
                    ):
                        skipped.append({"key": key, "reason": "invalid forms"})
                        continue
                    forms = {c: forms[c].strip() for c in CLDR_ORDER if c in forms}
                    source_text = forms["other"]
                else:
                    source_text = (entry.get("source_text") or "").strip()
                    if key in self.refuse_plain_keys:
                        skipped.append({"key": key, "reason": "refused by the test"})
                        continue
                if not source_text or not key:
                    skipped.append({"key": key, "reason": "source_text and key required"})
                    continue

                context = entry.get("context")
                target_languages = set(entry.get("target_languages") or project.jobs)
                existing = project.segments.get(key)
                if existing is not None and (existing.forms is None) != (forms is None):
                    skipped.append({
                        "key": key,
                        "reason": PLURALITY_CHANGE.format(
                            kind="plural" if existing.forms is not None else "singular"
                        ),
                    })
                    continue

                if existing is None:
                    # A brand-new key creates one TranslationUnit PER target
                    # language (one per job), the same as the real server's
                    # `for lang in target_languages: ... create_dynamic_string`
                    # loop -- so it counts as `len(target_languages)` created,
                    # not one per key.
                    seg = Segment(
                        key=key,
                        source_text=source_text,
                        context=context,
                        target_languages=set(target_languages),
                        forms=forms,
                    )
                    project.segments[key] = seg
                    created += len(target_languages)
                    changed = True
                    continue

                if existing.archived:
                    # Pushing an archived key brings it back, with its
                    # translations, no matter whether the text changed.
                    existing.archived = False
                    restored.append(existing)
                    changed = True

                # An already-known key: languages it didn't reach before are
                # newly created TUs, languages it already had are updated
                # ones -- again per language, not once for the whole key.
                new_languages = target_languages - existing.target_languages
                old_languages = target_languages & existing.target_languages
                created += len(new_languages)
                updated += len(old_languages)
                if new_languages:
                    existing.target_languages |= new_languages
                    changed = True
                if existing.source_text != source_text or existing.forms != forms:
                    existing.source_text = source_text
                    existing.forms = forms
                    existing.translations.clear()  # source edit clears translations
                    existing.plural_translations.clear()
                    changed = True
                if context is not None and existing.context != context:
                    existing.context = context
                    changed = True

            version = project.bump() if changed else project.version
            for seg in restored:
                seg.events.append((version, None, "changed"))
            return 200, {
                "created": created,
                "updated": updated,
                "skipped": skipped,
                "translation_version": version,
            }

    def handle_keys(self, project_id: str, query: dict) -> tuple[int, dict]:
        if not self.archive_supported:
            return 404, {"error": "not found"}
        state = query.get("state", ["active"])[0]
        if state not in ("active", "archived", "all"):
            return 400, {"error": "state must be active, archived or all"}
        with self.lock:
            project = self._project(project_id)
            items = [
                {"key": k, "archived": seg.archived}
                for k, seg in sorted(project.segments.items())
                if state == "all" or seg.archived == (state == "archived")
            ]
            return 200, {
                "keys": items,
                "active": sum(1 for s in project.segments.values() if not s.archived),
                "archived": sum(1 for s in project.segments.values() if s.archived),
            }

    def handle_archive(self, project_id: str, body: dict, restore: bool) -> tuple[int, dict]:
        if not self.archive_supported:
            return 404, {"error": "not found"}
        keys = body.get("keys")
        if not isinstance(keys, list) or not keys:
            return 400, {"error": "keys must be a non-empty list"}
        if len(keys) > MAX_BATCH:
            return 400, {"error": f"at most {MAX_BATCH} keys per call"}
        if not restore:
            self.archive_call_count += 1
            if self.archive_call_count in self.fail_archive_calls:
                return 500, {"error": "archive failed"}
        with self.lock:
            project = self._project(project_id)
            done = already = 0
            not_found: list[str] = []
            archived_keys: list[str] = []
            for key in keys + ([] if restore else self.archive_also):
                seg = project.segments.get(key)
                if seg is None:
                    not_found.append(key)
                elif seg.archived == (not restore):
                    already += 1
                elif restore:
                    seg.archived = False
                    seg.events.append((project.bump(), None, "changed"))
                    done += 1
                else:
                    self._archive_segment(project, seg)
                    archived_keys.append(key)
                    done += 1
            if restore:
                return 200, {"restored": done}
            reply = {
                "archived": done,
                "already_archived": already,
                "not_found": not_found,
                "translation_version": project.version,
            }
            if self.archive_reply_names_keys:
                reply["archived_keys"] = archived_keys
            return 200, reply

    def handle_translate(self, project_id: str, body: dict) -> tuple[int, dict]:
        """POST .../translate, in the shape of taia-cat's `translate_pending`.

        Every untranslated (segment, language) pair gets a draft
        `[<language>] <source>`. 200 carries `translated`, `unusable`,
        `failed`, `credits_deducted`, `credits_refunded`, `translation_version`;
        when nothing at all was stored and something failed it is 402
        (out of credits) or 500 (engine), with the same maps in the body.
        """
        engine = (body.get("engine") or "basic").lower()
        if engine not in self.known_engines:
            return 400, {
                "error": f"Unknown engine '{engine}'",
                "supported": sorted(self.known_engines),
            }
        with self.lock:
            project = self._project(project_id)
            requested = body.get("target_languages")
            languages = sorted(
                lang for lang in project.jobs if not requested or lang in requested
            )
            translated: dict[str, int] = {}
            unusable: dict[str, int] = {}
            failed: dict[str, str] = {}
            deducted = refunded = 0
            for lang in languages:
                # The server takes the per-job lock before anything else (strings.py ~1467).
                if lang in self.already_running:
                    failed[lang] = "already_running"
                    continue
                pending = [
                    seg
                    for seg in project.segments.values()
                    if lang in seg.target_languages and lang not in seg.translations
                ]
                if not pending:
                    continue
                if self.out_of_credits:
                    failed[lang] = "insufficient_credits"
                    break
                if lang in self.engine_fails:
                    failed[lang] = "engine_error"
                    continue
                cost = len(pending) * self.credits_per_string
                if lang in self.unusable:
                    unusable[lang] = len(pending)
                    refunded += cost
                    continue
                version = project.bump()
                for seg in pending:
                    seg.translations[lang] = Translation(
                        text=f"[{lang}] {seg.source_text}", status="draft"
                    )
                    seg.events.append((version, lang, "changed"))
                translated[lang] = len(pending)
                deducted += cost
            if not translated and failed:
                payload = {
                    "failed": failed,
                    "unusable": unusable,
                    "credits_deducted": deducted,
                    "credits_refunded": refunded,
                }
                if all(reason == "already_running" for reason in failed.values()):
                    return 409, {
                        "error": "translate_in_progress",
                        "message": "A translation is already running for this project. "
                        "Wait for it to finish, then run translate again.",
                        "languages": list(failed),
                        **payload,
                    }
                if self.out_of_credits:
                    return 402, {**payload, "error": "Insufficient credits"}
                return 500, {**payload, "error": "Translation failed"}
            return 200, {
                "translated": translated,
                "unusable": unusable,
                "failed": failed,
                "credits_deducted": deducted,
                "credits_refunded": refunded,
                "translation_version": project.version,
            }

    # -- markdown pages (#683) ---------------------------------------------
    #
    # A stand-in for the server's Filters-based cutting, close enough for the CLI: a page is
    # its paragraphs (blocks between blank lines, a leading frontmatter block skipped), keyed
    # `<path>#<sha1[:12]>` with `~n` for a repeat, as the server does.

    @staticmethod
    def page_paragraphs(path: str, content: str) -> list[tuple[str, str]]:
        body = re.sub(r"\A---\n.*?\n---\n", "", content, flags=re.S)
        out, seen = [], {}
        for block in re.split(r"\n\s*\n", body):
            text = " ".join(block.split())
            if not text:
                continue
            d = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
            seen[d] = seen.get(d, 0) + 1
            out.append((f"{path}#{d}" + (f"~{seen[d]}" if seen[d] > 1 else ""), text))
        return out

    def handle_page_strings(self, project_id: str, body: dict) -> tuple[int, dict]:
        self.page_calls.append(("strings", body))
        path, content = body.get("path"), body.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            return 400, {"error": "path and content are required", "code": "bad_body"}
        if not path.lower().endswith((".md", ".markdown")) or "#" in path or "~" in path:
            return 400, {"error": "Only Markdown pages", "code": "unsupported_page"}
        strings = [{"key": k, "text": t, "context": f"Page {path}"}
                   for k, t in self.page_paragraphs(path, content)]
        return 200, {"path": path, "namespace": path, "strings": strings,
                     "words": sum(len(s["text"].split()) for s in strings)}

    def handle_page_build(self, project_id: str, body: dict) -> tuple[int, dict]:
        self.page_calls.append(("build", body))
        path, content, language = body.get("path"), body.get("content"), body.get("language")
        if not isinstance(path, str) or not isinstance(content, str):
            return 400, {"error": "path and content are required", "code": "bad_body"}
        with self.lock:
            project = self._project(project_id)
            if language not in project.jobs:
                return 404, {"error": f"No job for target language {language}",
                             "code": "no_such_language"}
            paragraphs = self.page_paragraphs(path, content)
            missing, parts = [], []
            for key, _text in paragraphs:
                seg = project.segments.get(key)
                t = seg.translations.get(language) if seg and not seg.archived else None
                if seg is None or seg.archived:
                    missing.append({"key": key, "reason": "not_pushed"})
                elif t is None or t.status != "approved":
                    missing.append({"key": key, "reason": "not_approved",
                                    "status": t.status if t else None})
                else:
                    parts.append(t.text)
        if missing:
            return 200, {"path": path, "language": language, "complete": False,
                         "strings": len(paragraphs), "missing": missing}
        return 200, {"path": path, "language": language, "complete": True,
                     "strings": len(paragraphs), "content": "\n\n".join(parts) + "\n"}

    def handle_summary(self, project_id: str) -> tuple[int, dict]:
        if self.summary_mode == 404:
            return 404, {"error": "not found"}
        if self.summary_mode == 500:
            return 500, {"error": "summary failed"}
        if self.summary_mode == "bad_shape":
            return 200, {"languages": "nope"}
        if self.summary_raw_languages is not None:
            return 200, {"project_id": project_id, "languages": self.summary_raw_languages}
        with self.lock:
            project = self._project(project_id)
            if self.summary_counts is not None:
                counts = {lang: dict(c) for lang, c in self.summary_counts.items()}
            else:
                counts = {}
                for language in sorted(project.jobs):
                    c = dict.fromkeys(COUNT_KEYS, 0)
                    for seg in project.segments.values():
                        if seg.archived:
                            continue
                        t = seg.translations.get(language)
                        if t is None:
                            c["untranslated"] += 1
                        elif t.status == "approved":
                            c["approved"] += 1
                        else:
                            c["draft"] += 1
                    counts[language] = c
            languages = []
            for language, c in counts.items():
                entry = {"language": language, "job_id": f"job-{language}"}
                full = dict.fromkeys(COUNT_KEYS, 0)
                full.update(c)
                entry["total"] = (
                    full["untranslated"] + full["draft"] + full["in_review"] + full["approved"]
                )
                entry.update(full)
                languages.append(entry)
            return 200, {"project_id": project_id, "languages": languages}

    def handle_export(self, project_id: str, query: dict) -> tuple[int, dict]:
        if "language" not in query:
            return 400, {"error": "language is required"}
        language = query["language"][0]
        status = query.get("status", ["approved"])[0]  # the server default since taia-ops#733
        since_raw = query.get("since_version")
        since_version: int | None = None
        if since_raw:
            try:
                since_version = int(since_raw[0])
            except ValueError:
                # Matches the real server: `since_version must be an
                # integer` is a 400, not an uncaught ValueError turning into
                # a 500 from deep inside the handler.
                return 400, {"error": "since_version must be an integer"}

        with self.lock:
            project = self._project(project_id)

            # The real server (see /tmp/strings_staging.py export_translations)
            # checks "is the caller already caught up" BEFORE it even looks
            # for a job on this language: `if since_version_int is not None
            # and since_version_int >= project.translation_version` returns
            # `unchanged` immediately. Only once that's ruled out does it
            # resolve jobs and 404 if none matches. So a locale whose job was
            # removed still answers `200 unchanged` for as long as nothing
            # else has moved the project version -- it only 404s once the
            # version has actually advanced past the caller's cursor.
            if since_version is not None and since_version >= project.version:
                return 200, {
                    "language": language,
                    "status": status,
                    "translation_version": project.version,
                    "translations": {},
                    "unchanged": True,
                }

            if language not in project.jobs:
                return 404, {"error": f"No job for target language {language}"}

            if since_version is None:
                translations = {}
                plurals: dict[str, dict[str, str]] = {}
                for key, seg in project.segments.items():
                    if seg.archived or language not in seg.target_languages:
                        continue
                    if seg.forms is not None:
                        ready = _ready_forms(seg, language, status)
                        if ready is not None:
                            plurals[key] = ready
                        continue
                    tr = seg.translations.get(language)
                    if tr and _status_matches(tr.status, status):
                        translations[key] = tr.text
                body = {
                    "language": language,
                    "status": status,
                    "translation_version": project.version,
                    "translations": translations,
                }
                if plurals:
                    body["plurals"] = plurals
                return 200, body

            # Every other case falls through to a delta envelope below, even
            # when it turns out to carry nothing for this language --
            # batch_segments bumps `updated_count` (and the version) on
            # every existing key unconditionally, including a no-op
            # re-push, and any change in a language this caller doesn't pull
            # still bumps the same project-wide counter. Collapsing "nothing
            # to report" into `unchanged` here would hide that shape entirely.
            translations = {}
            plurals = {}
            removed: list[str] = []
            not_ready: list[str] = []
            for key, seg in project.segments.items():
                relevant = [
                    e for e in seg.events if e[0] > since_version and e[1] in (None, language)
                ]
                if not relevant:
                    continue
                if relevant[-1][2] == "removed":
                    removed.append(key)
                    continue
                if language not in seg.target_languages:
                    # touched historically but no longer targets this
                    # language and wasn't tombstoned as such: treat as
                    # not-ours any more, nothing to report.
                    continue
                if seg.forms is not None:
                    ready = _ready_forms(seg, language, status)
                    if ready is not None:
                        plurals[key] = ready
                    else:
                        not_ready.append(key)
                    continue
                tr = seg.translations.get(language)
                if tr and _status_matches(tr.status, status):
                    translations[key] = tr.text
                else:
                    not_ready.append(key)

            body = {
                "language": language,
                "status": status,
                "translation_version": project.version,
                "translations": translations,
                "delta": True,
                "removed": sorted(removed),
                "not_ready": sorted(not_ready),
            }
            if plurals:
                body["plurals"] = plurals
            return 200, body


def _ready_forms(seg: Segment, language: str, requested: str) -> dict[str, str] | None:
    """A plural key's forms in CLDR order, only when every form is ready (else None)."""
    forms = seg.plural_translations.get(language)
    if not forms or not all(_status_matches(t.status, requested) for t in forms.values()):
        return None
    return {c: forms[c].text for c in CLDR_ORDER if c in forms}


def _status_matches(actual: str, requested: str) -> bool:
    if requested == "all":
        return True
    return actual == requested


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
        pass  # keep test output clean; nothing here is evidence

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        expected = f"Api-Key {self.server.state.api_key}"
        return self.headers.get("Authorization") == expected

    def do_POST(self) -> None:  # noqa: N802 - stdlib method name
        parsed = urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        if len(parts) < 5 or parts[:3] != ["api", "v1", "strings"]:
            self._send_json(404, {"error": "not found"})
            return
        tail = parts[4:]
        routes = {
            ("segments", "batch"): "push",
            ("translate",): "translate",
            ("keys", "archive"): "archive",
            ("keys", "unarchive"): "unarchive",
            ("pages", "strings"): "page_strings",
            ("pages", "build"): "page_build",
        }
        route = routes.get(tuple(tail))
        if route is None:
            self._send_json(404, {"error": "not found"})
            return
        if not self._check_auth():
            self._send_json(401, {"error": "invalid or missing API key"})
            return
        project_id = parts[3]
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid JSON"})
            return
        self.server.request_log.append(("POST", self.path, body))
        state = self.server.state
        if route == "archive":
            status, payload = state.handle_archive(project_id, body, restore=False)
        elif route == "unarchive":
            status, payload = state.handle_archive(project_id, body, restore=True)
        elif route == "translate":
            status, payload = state.handle_translate(project_id, body)
        elif route == "page_strings":
            status, payload = state.handle_page_strings(project_id, body)
        elif route == "page_build":
            status, payload = state.handle_page_build(project_id, body)
        else:
            status, payload = state.handle_push(project_id, body)
        self._send_json(status, payload)

    def do_GET(self) -> None:  # noqa: N802 - stdlib method name
        parsed = urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        # ["api", "v1", "strings", "<project_id>", "export" | "keys"]
        if len(parts) != 5 or parts[:3] != ["api", "v1", "strings"] or parts[4] not in (
            "export",
            "keys",
            "summary",
        ):
            self._send_json(404, {"error": "not found"})
            return
        if not self._check_auth():
            self._send_json(401, {"error": "invalid or missing API key"})
            return
        project_id = parts[3]
        query = parse_qs(parsed.query)
        self.server.request_log.append(("GET", self.path, None))
        if parts[4] == "summary":
            status, payload = self.server.state.handle_summary(project_id)
        elif parts[4] == "keys":
            status, payload = self.server.state.handle_keys(project_id, query)
        else:
            status, payload = self.server.state.handle_export(project_id, query)
        self._send_json(status, payload)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], state: FakeTaiaState) -> None:
        super().__init__(address, _Handler)
        self.state = state
        # every request the server received: (method, path-with-query, body-or-None)
        self.request_log: list[tuple[str, str, dict | None]] = []


class FakeTaia:
    """Runs the fake server in a background thread; `.base_url` for the client."""

    def __init__(self, api_key: str = "test-api-key") -> None:
        self.state = FakeTaiaState(api_key=api_key)
        self._server = _Server(("127.0.0.1", 0), self.state)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    @property
    def request_log(self) -> list[tuple[str, str, dict | None]]:
        """Every request the server has received, in order: (method, path, body)."""
        return self._server.request_log

    @property
    def request_paths(self) -> list[str]:
        """Every path (with query string) the server has received, in order."""
        return [path for _, path, _ in self._server.request_log]

    # convenience passthroughs onto the state
    def add_job(self, *a, **kw):
        self.state.add_job(*a, **kw)

    def set_translation(self, *a, **kw):
        self.state.set_translation(*a, **kw)

    def set_plural_translation(self, *a, **kw):
        return self.state.set_plural_translation(*a, **kw)

    def approve(self, *a, **kw):
        self.state.approve(*a, **kw)

    def reopen(self, *a, **kw):
        self.state.reopen(*a, **kw)

    def orphan_translation_unit(self, *a, **kw):
        self.state.orphan_translation_unit(*a, **kw)

    def hard_delete(self, *a, **kw):
        self.state.hard_delete(*a, **kw)

    def archive_key(self, *a, **kw):
        self.state.archive_key(*a, **kw)

    def is_archived(self, *a, **kw):
        return self.state.is_archived(*a, **kw)

    def current_version(self, *a, **kw):
        return self.state.current_version(*a, **kw)
