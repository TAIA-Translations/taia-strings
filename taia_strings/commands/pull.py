"""`taia-strings pull`: fetch approved (or, with `--preview`, all) translations.

Each locale is resolved and fetched independently. One locale erroring (a
404 because its job does not exist yet, a corrupt local file, or any other
failure) must not stop the others and must not touch that locale's own
cursor either, so a retry starts from the last version that was actually
written to disk.
"""

from __future__ import annotations

import json as jsonlib
import sys
from argparse import Namespace
from typing import Any

from ..api import TaiaClient
from ..approval import approval_note, read_counts
from ..config import Config
from ..errors import ApiError, ConfigError
from ..formats import Format
from ..state import StateStore

STATUS_PREVIEW = "all"  # trap #1: NEVER "draft", or every approved string vanishes from preview
STATUS_DEFAULT = "approved"
# The --preview warning names this many keys and counts the rest: a status=all
# export is the whole project, and one line per locale listing thousands of
# keys would bury the report.
PREVIEW_KEYS_SHOWN = 20


def run(args: Namespace, config: Config, fmt: Format) -> int:
    locales = args.locale or config.locales
    if not locales:
        raise ConfigError("No locales to pull: pass --locale or set `locales` in taia-strings.toml")

    status = STATUS_PREVIEW if args.preview else STATUS_DEFAULT
    client = TaiaClient(config.base_url, config.api_key)
    # The cursor is keyed by LOCALE, not by
    # Taia language: two locales can map to the same language through
    # `locale_map` (e.g. pt-BR and pt-PT both -> "pt"), and a shared key would
    # let one of them advance the other's cursor past changes it never
    # downloaded. translation_version is also per PROJECT, and ANY language
    # bumps it (trap #2), which is the other reason this can never be one
    # shared value.
    state = StateStore(config.dir)

    reports: dict[str, dict[str, Any]] = {}
    had_error = False

    for locale in locales:
        language = config.locale_map.get(locale, locale)
        # --preview always asks for a full export. The stored cursor belongs to
        # plain pulls; sending it here would short-circuit to `unchanged`
        # whenever a plain pull ran after the last change in Taia, which with a
        # nightly CI pull is most of the time, and the preview would show
        # nothing at all.
        force_full = args.full or args.preview
        since_version = None if force_full else state.get_cursor(config.project_id, locale)
        try:
            payload = client.export(
                config.project_id,
                language=language,
                status=status,
                since_version=since_version,
            )
        except ApiError as e:
            reports[locale] = {"error": str(e)}
            had_error = True
            continue

        try:
            report = _apply_payload(config, fmt, state, locale, language, payload, args)
        except Exception as e:
            # A corrupt local file, a disk failure mid-write, or anything
            # else unexpected must not take the other locales down with it:
            # report it the same way an export failure is reported, and move
            # on. `cli.main`'s own catch-all is still there for anything that
            # happens outside this loop entirely.
            reports[locale] = {"error": f"{type(e).__name__}: {e}"}
            had_error = True
            continue
        reports[locale] = report

    # One summary call for the whole run, a read, so --dry-run and --preview make it
    # too. Skipped when no locale got as far as a report (nothing worked: the summary
    # would only add a second complaint). It never changes the exit code or a file.
    counts: dict[str, Any] = {}
    if any("error" not in r for r in reports.values()):
        counts = read_counts(
            client,
            config.project_id,
            list(reports),
            config.locale_map,
            as_json=args.json,
        )
        for locale, report in reports.items():
            if "error" not in report:
                c = counts.get(locale)
                report["awaiting_approval"] = c["awaiting_approval"] if c else None
                report["untranslated"] = c["untranslated"] if c else None

    _print_reports(reports, as_json=args.json)
    if not args.json:
        note = approval_note(counts)
        if note:
            print(note)

    if had_error:
        raise ApiError(f"{sum(1 for r in reports.values() if 'error' in r)} locale(s) failed")
    return 0


def _shown(keys: list[str]) -> str:
    ordered = sorted(keys)
    text = ", ".join(ordered[:PREVIEW_KEYS_SHOWN])
    if len(ordered) > PREVIEW_KEYS_SHOWN:
        text += f" and {len(ordered) - PREVIEW_KEYS_SHOWN} more"
    return text


def _apply_payload(
    config: Config,
    fmt: Format,
    state: StateStore,
    locale: str,
    language: str,
    payload: dict[str, Any],
    args: Namespace,
) -> dict[str, Any]:
    translation_version = payload.get("translation_version")

    if payload.get("unchanged"):
        return {
            "unchanged": True,
            "written": 0,
            "reported_removed": 0,
            "not_ready": 0,
            "delta": False,
        }

    # Plural keys come in their own object, {key: {cldr_category: text}}; `translations`
    # is singular-only. A malformed value for one key is ignored, not the whole export.
    raw_plurals = payload.get("plurals")
    plurals: dict[str, dict[str, str]] = (
        {k: v for k, v in raw_plurals.items() if isinstance(k, str) and isinstance(v, dict)}
        if isinstance(raw_plurals, dict)
        else {}
    )
    # Docusaurus' own theme.* labels (#406, #666): never written in `skip`; in `missing`
    # only where this locale still lacks Docusaurus' translation (or holds what an earlier
    # pull wrote), so a translation Docusaurus maintains is never overwritten.
    translations, plurals, skipped_theme, theme_texts = fmt.filter_theme(
        config.dir,
        locale,
        config.source_locale,
        payload.get("translations") or {},
        plurals,
        config.theme,
        state.get_theme_written(config.project_id, locale),
    )
    is_delta = bool(payload.get("delta"))
    removed = payload.get("removed") or [] if is_delta else []
    not_ready = payload.get("not_ready") or [] if is_delta else []

    if is_delta and removed:
        # A delta's `removed` is NOT a confirmed deletion. On the real server
        # (see /tmp/strings_staging.py: delete_segment, batch_segments) the
        # only way a key reaches this list is a TranslationUnit with no
        # TranslationSegment behind it at all for this language -- a row
        # shape no normal route produces on its own (create_dynamic_string
        # always makes both rows together; delete_segment removes both
        # together too). Treat it as a row anomaly worth reporting, never as
        # permission to delete a customer's live production string. Nothing
        # in this tool deletes a key on the strength of a delta.
        # Since key archiving, the usual reason is a key archived in Taia
        # (`push --archive-missing`, or an editor): it left the export, and the
        # delta reports it the way it reports a removal. Same handling: keep
        # whatever the user has locally. If the key is still in a source file
        # the next push restores it in Taia.
        print(
            f"warning: {locale}: delta reported {len(removed)} key(s) as removed "
            f"or archived in Taia ({_shown(removed)}); keeping them locally "
            f"-- a delta never deletes.",
            file=sys.stderr,
        )

    if args.dry_run:
        return {
            "unchanged": False,
            "written": len(translations) + (len(plurals) if fmt.supports_plurals else 0),
            "reported_removed": len(removed),
            "not_ready": len(not_ready),
            "delta": is_delta,
            "skipped_theme": len(skipped_theme),
        }

    if plurals and not fmt.supports_plurals:
        print(
            f"note: {locale}: {len(plurals)} plural key(s) left out: format "
            f"'{fmt.name}' does not write plurals yet",
            file=sys.stderr,
        )
        plurals = {}

    # Plural keys the format refused to write (a form the file has and Taia did not send,
    # a Plural-Forms header it cannot trust). The warning names them; they do not count as
    # written. The cursor still advances: holding it back would re-download everything on
    # every pull and overwrite hand edits, and the warning says to run `pull --full`.
    held: list[str] = []
    if translations or plurals:
        extra: dict[str, Any] = {}
        if fmt.supports_plurals:
            extra = {"plurals": plurals, "language": language}
        refused = fmt.write_translations(
            config.dir,
            locale,
            translations,
            include_theme=True,  # filter_theme already applied the `theme` setting
            approved=not args.preview,
            **extra,
        )
        if isinstance(refused, list):
            held = refused

    if args.preview:
        # --preview never deletes anything, now or later (Q-80, taia-ops #318).
        # It writes draft text into the same file a plain pull writes, and a
        # later plain pull cannot undo that: an unapproved key is simply absent
        # from a status=approved export, and "absent" also means a string a
        # translator reopened after it was approved, so any automatic clean-up
        # would delete delivered translations. Removing preview text is the
        # operator's job; say so, and say what was written.
        #
        # It also never advances the cursor a plain pull relies on: a string
        # that was still draft at preview time and never changes again would
        # otherwise never be mentioned in a later plain delta.
        written = sorted(
            [k for k, v in translations.items() if isinstance(v, str) and v]
            + [k for k, v in plurals.items() if v and k not in held]
        )
        if written:
            shown = ", ".join(repr(k) for k in written[:PREVIEW_KEYS_SHOWN])
            more = len(written) - PREVIEW_KEYS_SHOWN
            if more > 0:
                shown += f" and {more} more (`git diff` on the file shows them all)"
            print(
                f"warning: {locale}: --preview wrote {len(written)} key(s) at every "
                f"review status, approved or not: {shown}. A later pull will not "
                f"remove them; discard this checkout or revert the file before "
                f"publishing."
                + (
                    " Theme keys it wrote will not be updated by later pulls in this "
                    "checkout."
                    if any(k in theme_texts for k in written)
                    else ""
                ),
                file=sys.stderr,
            )
    else:
        if translation_version is not None:
            state.set_cursor(config.project_id, locale, translation_version)
        # What this pull put into theme keys, so a later pull still updates them (#666).
        texts = {k: v for k, v in theme_texts.items() if k not in held}
        state.set_theme_written(config.project_id, locale, texts)
        if translation_version is not None or texts:
            state.save()

    return {
        "unchanged": False,
        "written": len(translations) + len(plurals) - len(set(held) & set(plurals)),
        "reported_removed": len(removed),
        "not_ready": len(not_ready),
        "delta": is_delta,
        "skipped_theme": len(skipped_theme),
    }


def _print_reports(reports: dict[str, dict[str, Any]], *, as_json: bool) -> None:
    if as_json:
        print(jsonlib.dumps(reports))
        return
    for locale, report in reports.items():
        if "error" in report:
            print(f"{locale}: error: {report['error']}")
            continue
        if report.get("unchanged"):
            print(f"{locale}: unchanged{_counts_suffix(report)}")
            continue
        line = (
            f"{locale}: written={report['written']} "
            f"reported_removed={report['reported_removed']} not_ready={report['not_ready']}"
        )
        if report.get("skipped_theme"):
            line += f" skipped_theme={report['skipped_theme']}"
        print(line + _counts_suffix(report))


def _counts_suffix(report: dict[str, Any]) -> str:
    if report.get("awaiting_approval") is None or report.get("untranslated") is None:
        return ""
    return f" awaiting_approval={report['awaiting_approval']} untranslated={report['untranslated']}"
