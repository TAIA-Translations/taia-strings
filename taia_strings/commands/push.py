"""`taia-strings push`: send the source-locale file to the Strings API.

Reads the source locale only. The server decides what is new versus already
present (upsert by `tu_metadata.key` per job); this command's own job is
chunking, aggregating the per-chunk responses, and turning "the server
skipped something" into the exit-3 contract.
"""

from __future__ import annotations

import json as jsonlib
import sys
from argparse import Namespace
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..api import TaiaClient
from ..config import Config
from ..errors import ApiError, ArchiveBlockedError, ConfigError, SkippedError
from ..formats import Format
from ..formats.code_json import SourceEntry
from ..state import StateStore

MAX_CHUNK_SIZE = 1000
# `push` lists this many missing keys and counts the rest; thousands of lines
# would bury the upload report.
MISSING_KEYS_SHOWN = 10
ARCHIVE_REASON = "removed_from_source"
# Safety cap for --archive-missing: refuse when the keys to archive are more than
# this fraction of the project's active keys AND more than the minimum. A wrong
# --dir, source_locale or folder layout makes every key look like it left the
# files; small projects are never blocked because deleting most of 20 strings is
# plausible. --force-archive overrides.
ARCHIVE_CAP_FRACTION = 0.5
ARCHIVE_CAP_MIN_KEYS = 20


def _exceeds_archive_cap(missing: int, active: int | None) -> bool:
    """`active` None (project size unknown) fails closed: only the minimum applies."""
    if missing <= ARCHIVE_CAP_MIN_KEYS:
        return False
    return active is None or missing > active * ARCHIVE_CAP_FRACTION


def _entry_to_segment(entry: SourceEntry, format_: str) -> dict[str, Any]:
    # `format` goes on every key, `po` included (#937): the server keeps a key's marker until
    # a later push replaces it and matches keys by name alone, so a PO push that sent nothing
    # would leave another format's marker in place. Only some non-PO formats let a
    # single-number plural form drop its count (taia-cat COUNT_OPTIONAL_FORMATS); PO stays
    # strict because `ngettext(...) % n` raises on an unused argument.
    segment: dict[str, Any] = {"key": entry.key, "format": format_}
    if entry.forms:
        # A plural key sends its forms and no source_text (the server's contract).
        segment["forms"] = dict(entry.forms)
    else:
        segment["source_text"] = entry.source_text
    if entry.context:
        segment["context"] = entry.context
    if entry.max_length:
        segment["max_length"] = entry.max_length
    return segment


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def run(args: Namespace, config: Config, fmt: Format) -> int:
    if args.chunk_size < 1:
        # `_chunks(items, -1)` yields `[]` (a Python slice step is never
        # negative here, the range just never runs), so a negative or zero
        # chunk size used to mean zero HTTP requests and a silent exit 0 --
        # exactly the CI failure the exit-code contract exists to prevent.
        raise ConfigError(f"--chunk-size must be at least 1 (got {args.chunk_size})")

    source_locale = args.source_locale or config.source_locale
    # A typo'd --dir, a moved i18n/, or a wrong --source-locale must not be
    # allowed to silently push nothing: `_load_raw` treats a missing file as
    # "no entries", which without this check gives zero HTTP requests,
    # created=0 updated=0 skipped=0, and exit 0 -- the exact CI failure the
    # exit-code contract exists to prevent.
    source_path = fmt.path_for_locale(config.dir, source_locale)
    if fmt.pages is not None:
        # The layout first: `path = "."` must not walk the whole --dir (node_modules) first.
        fmt.pages.check_layout(config.dir)
        # Said before "not found": a docs folder whose only pages were left out must say why.
        fmt.pages.pages(config.dir)
        fmt.pages.warn_unusable()
    if not fmt.has_source(config.dir, source_locale):
        raise ConfigError(
            f"Source locale file not found: {source_path} "
            f"(checked --source-locale '{source_locale}' under --dir '{config.dir}')"
        )
    client = TaiaClient(config.base_url, config.api_key)
    if fmt.pages is not None:
        # Pages are cut into strings by Taia (read-only), so even a dry run asks it.
        scan = fmt.pages.scan(client, config.project_id, config.dir)
    elif fmt.theme_aware:
        state = StateStore(config.dir)
        scan = fmt.scan_source(
            config.dir,
            source_locale,
            theme=config.theme,
            targets=config.locales,
            written=lambda loc: state.get_theme_written(config.project_id, loc),
        )
    else:
        scan = fmt.scan_source(config.dir, source_locale, include_theme=config.theme == "all")
    entries = scan.entries
    if config.theme == "missing" and fmt.theme_aware:
        if scan.sent_theme or scan.skipped_theme:
            # stderr, so `--json` output stays one object on stdout.
            print(
                f"note: theme.* keys: sent {scan.sent_theme} that Docusaurus leaves "
                f"untranslated in at least one language, left out {len(scan.skipped_theme)} "
                f"it already translates. (set theme = \"skip\" in taia-strings.toml to send none)",
                file=sys.stderr,
            )
    elif scan.skipped_theme:
        print(
            f"note: left out {len(scan.skipped_theme)} theme.* key(s): Docusaurus "
            f"translates those itself. Pass --include-theme (or set include_theme = "
            f"true in taia-strings.toml) to send them.",
            file=sys.stderr,
        )
    if not entries:
        hint = (
            f" (the {len(scan.skipped_theme)} theme.* key(s) in it were left out; "
            f"see --include-theme)"
            if scan.skipped_theme
            else ""
        )
        raise ConfigError(
            f"{source_path} exists but has no translatable entries{hint}; "
            f"check --source-locale and --dir"
        )
    chunk_size = min(args.chunk_size, MAX_CHUNK_SIZE)
    chunks = _chunks(entries, chunk_size)

    local_keys = {e.key for e in entries}
    keep_keys = set(scan.skipped_keys)
    left_out_theme = set(scan.skipped_theme)

    if args.dry_run:
        # No mutating call at all: push's only writes are the batch upsert
        # and the archive call, so a "dry run" that made either would act for
        # real. The upload preview is client-side, computed from the local
        # file alone. Only when archiving was asked for does a dry run make
        # one read-only GET, to say what --archive-missing would archive.
        found_dry: tuple[list[str], int] | None = ([], 0)
        supported = True
        if config.archive_missing:
            found_dry = _find_missing(
                client, config.project_id, local_keys, keep=keep_keys, pushed=False,
                owns=fmt.owns_key,
            )
            supported = found_dry is not None
        missing, active = found_dry or ([], 0)
        _report_dry_run(
            entries,
            chunks,
            missing,
            left_out_theme,
            would_archive=config.archive_missing and supported,
            supported=supported,
            blocked=(
                config.archive_missing
                and supported
                and not args.force_archive
                and _exceeds_archive_cap(len(missing), active)
            ),
            active=active,
            as_json=args.json,
        )
        return 0

    active_before: int | None = None
    if config.archive_missing and not args.force_archive:
        # Only the cap needs the size, and --force-archive skips the cap.
        active_before = _active_before_push(client, config.project_id, fmt.owns_key)

    created = 0
    updated = 0
    skipped: list[dict[str, Any]] = []
    translation_version: int | None = None
    # Only Docusaurus' pipe-joined plurals can go back as the plain strings they were.
    plural_keys = {e.key for e in entries if e.forms} if fmt.theme_aware else set()
    resent_plain: list[str] = []
    for i, chunk in enumerate(chunks, start=1):
        payload = [_entry_to_segment(e, fmt.name) for e in chunk]
        try:
            resp = client.push_batch(config.project_id, payload)
        except ApiError:
            # Upsert-by-key makes a re-run safe, but whatever chunk(s) before
            # this one already landed server-side must not vanish from the
            # operator's view just because a later chunk blew up: print what
            # got in before re-raising, rather than leaving a bare exit 2
            # and empty stdout that looks identical to nothing having run
            # at all.
            print(
                f"push failed on chunk {i}/{len(chunks)}: {created} created, "
                f"{updated} updated, {len(skipped)} skipped before the failure",
                file=sys.stderr,
            )
            _report(created, updated, skipped, translation_version, as_json=args.json)
            raise
        created += resp.get("created", 0)
        updated += resp.get("updated", 0)
        # A key Taia holds as a single string cannot become a plural: the server skips it
        # per item. Send those as the plain strings they always were (the pre-plural
        # behaviour) in a follow-up request, and do not count them as skipped.
        rejected = [
            item for item in resp.get("skipped", [])
            if isinstance(item, dict)
            and item.get("key") in plural_keys and "this key is singular" in str(item.get("reason"))
        ]
        skipped.extend(i for i in resp.get("skipped", []) if not any(i is r for r in rejected))
        translation_version = resp.get("translation_version", translation_version)
        if rejected:
            names = list(dict.fromkeys(item["key"] for item in rejected))
            plain = [
                e._replace(source_text="|".join(e.forms.values()), forms=None)
                for e in chunk if e.key in names and e.forms
            ]
            try:
                again = client.push_batch(
                    config.project_id, [_entry_to_segment(e, fmt.name) for e in plain]
                )
            except ApiError:
                print(
                    f"push failed re-sending {len(plain)} plural key(s) as plain strings",
                    file=sys.stderr,
                )
                _report(created, updated, skipped, translation_version, as_json=args.json)
                raise
            created += again.get("created", 0)
            updated += again.get("updated", 0)
            again_skipped = again.get("skipped", [])
            skipped.extend(again_skipped)
            translation_version = again.get("translation_version", translation_version)
            # A key the server skipped on the re-send too was not sent: its `skipped:` line
            # says so.
            not_sent = {i.get("key") for i in again_skipped if isinstance(i, dict)}
            resent_plain.extend(n for n in names if n not in not_sent and n not in resent_plain)

    if resent_plain:
        shown = ", ".join(repr(k) for k in resent_plain[:MISSING_KEYS_SHOWN])
        more = len(resent_plain) - MISSING_KEYS_SHOWN
        print(
            f"note: {len(resent_plain)} key(s) are plurals in your files but single strings in "
            f"Taia, which cannot convert them: {shown}"
            + (f" and {more} more" if more > 0 else "")
            + ". They were sent as plain strings and stay single strings; to translate them "
            "form by form, push them under a new key.",
            file=sys.stderr,
        )

    # The upload ran to the end without an API failure. Only a *clean* upload
    # is a complete picture of the source: if the server skipped entries, this
    # run neither checks for departed keys nor archives anything.
    archive = _MissingKeys(supported=True, checked=not skipped)
    if skipped:
        print(
            "note: not checking for keys that left your files, because the server "
            "skipped some entries; nothing was archived.",
            file=sys.stderr,
        )
    else:
        try:
            found = _find_missing(
                client, config.project_id, local_keys, keep=keep_keys, owns=fmt.owns_key
            )
        except _UntrustedListing as e:
            found = None
            archive.checked = False
            print(
                f"warning: Taia's key list does not contain {e.absent} key(s) this push "
                f"just sent, so it cannot be compared with your files; nothing was archived.",
                file=sys.stderr,
            )
            if config.archive_missing:
                _report(
                    created, updated, skipped, translation_version,
                    archive=archive, requested=True, as_json=args.json,
                )
                raise ApiError("key list from Taia is inconsistent with the push") from None
        except ApiError:
            if config.archive_missing:
                archive.checked = False
                _report(
                    created, updated, skipped, translation_version,
                    archive=archive, requested=True, as_json=args.json,
                )
                print("push succeeded, but listing the keys in Taia failed", file=sys.stderr)
                raise
            # Not asked to archive: a failing read-only check must not fail a
            # push that worked.
            print(
                "note: could not list the keys in Taia, so the check for keys that left "
                "your files was skipped.",
                file=sys.stderr,
            )
            found = None
            archive.checked = False
        if found is None:
            if archive.checked:  # not a failed check: the server has no /keys
                archive.supported = False
        else:
            archive.missing = found[0]
            archive.active = active_before
            archive.left_out_theme = sorted(set(archive.missing) & left_out_theme)

    if config.archive_missing and archive.missing:
        if not args.force_archive and _exceeds_archive_cap(len(archive.missing), archive.active):
            archive.blocked = True
            _report(
                created, updated, skipped, translation_version,
                archive=archive, requested=True, as_json=args.json,
            )
            raise ArchiveBlockedError(_blocked_message(
                    len(archive.missing), archive.active, len(archive.left_out_theme)
                )
            )
        try:
            (
                archive.archived,
                archive.already_archived,
                archive.not_found,
                version,
                archive.unexpected,
            ) = _archive(client, config.project_id, archive.missing)
        except _PartialArchive as partial:
            archive.archived = partial.archived
            archive.unexpected = partial.unexpected
            _report(
                created, updated, skipped, translation_version,
                archive=archive, requested=True, as_json=args.json,
            )
            print(
                f"archiving failed after {partial.archived} of {len(archive.missing)} key(s)",
                file=sys.stderr,
            )
            raise partial.error from None
        if version is not None:
            translation_version = version

    _report(
        created, updated, skipped, translation_version,
        archive=archive, requested=config.archive_missing, as_json=args.json,
    )

    if skipped and not args.allow_skipped:
        noun = "entry" if len(skipped) == 1 else "entries"
        raise SkippedError(f"{len(skipped)} {noun} skipped by the server")
    return 0


@dataclass
class _MissingKeys:
    """What push learned about keys that are in Taia but not in the files."""

    supported: bool
    checked: bool = True
    missing: list[str] = field(default_factory=list)
    left_out_theme: list[str] = field(default_factory=list)
    archived: int = 0
    already_archived: int = 0
    not_found: list[str] = field(default_factory=list)
    # Active keys in Taia before this push (the cap compares against it); None if unreadable.
    active: int | None = None
    blocked: bool = False
    # Keys the server says it archived that this run did not ask for.
    unexpected: list[str] = field(default_factory=list)


class _UntrustedListing(Exception):
    def __init__(self, absent: int) -> None:
        super().__init__(f"{absent} key(s) just pushed are not in the key list")
        self.absent = absent


class _PartialArchive(Exception):
    def __init__(self, archived: int, error: ApiError, unexpected: list[str]) -> None:
        super().__init__(str(error))
        self.archived = archived
        self.error = error
        self.unexpected = unexpected


def _blocked_message(missing: int, active: int | None, theme_missing: int = 0) -> str:
    what = (
        f"{missing} of {active} active keys in Taia: that is more than half of the project"
        if active is not None
        else f"{missing} keys in Taia: the project's size could not be read to check whether "
        f"that is most of it"
    )
    return (
        f"refusing to archive {what}. This usually means --dir, --source-locale or the "
        f"locale folder "
        f"points at the wrong place, not that most strings were removed. Nothing was archived "
        f"(the upload itself went through).\n"
        f"Check the list with a plain `push` (without --archive-missing). If you do want these "
        f"keys archived, run again with --force-archive."
        + (f"\n{_theme_note(theme_missing)}" if theme_missing else "")
    )


def _remote_keys(resp: Any) -> set[str]:
    if not isinstance(resp, dict):
        raise ApiError("GET /keys returned an unexpected body")
    return {
        item["key"]
        for item in resp.get("keys") or []
        if isinstance(item, dict)
        and isinstance(item.get("key"), str)
        and not item.get("archived")
    }


def _active_before_push(
    client: TaiaClient, project_id: str, owns: Callable[[str], bool] = lambda key: True
) -> int | None:
    """Active keys in Taia before this push added anything; None when unknown.

    The archive cap needs this number: after the upload every local key is
    active too, so a project whose keys were all renamed (or a --dir pointing at
    a bigger site) would look half-healthy and slip under the cap.
    """
    try:
        # Only this format's keys: a site's pages must not let its interface strings make
        # a mass archive of pages look small, nor the other way round.
        remote = _remote_keys(client.list_keys(project_id, state="active"))
        return sum(1 for k in remote if owns(k))
    except ApiError as e:
        # A server without /keys is reported by the listing after the upload. A
        # failing read is not: without this number the cap cannot tell a
        # renamed project from a normal one, so it fails closed (see
        # `_exceeds_archive_cap`).
        if e.status != 404:
            print(
                "note: could not read the project's key count before the upload; "
                "--archive-missing will refuse more than "
                f"{ARCHIVE_CAP_MIN_KEYS} keys unless --force-archive is given.",
                file=sys.stderr,
            )
        return None


def _find_missing(
    client: TaiaClient,
    project_id: str,
    local_keys: set[str],
    *,
    keep: set[str] = frozenset(),
    pushed: bool = True,
    owns: Callable[[str], bool] = lambda key: True,
) -> tuple[list[str], int] | None:
    """Active keys in Taia that `local_keys` (what push just computed) lacks.

    Returns (missing keys, number of active keys in Taia at the time of the
    listing). With `pushed=False` (dry run) that is the project's size before the
    push, which is what the archive safety cap compares against.

    `keep` are keys push left out on purpose (stale) but which are still in the files: they
    are never candidates, and are not expected in the listing.

    `pushed=False` (dry run) skips the sanity check that those keys are active.

    `owns` says which of Taia's keys this format answers for. A project can hold a site's
    interface strings and its pages side by side; a push of either must never archive the
    other's keys as "gone from your files".

    None means the server predates key archiving (404 on `/keys`). Any other
    API failure propagates. The comparison runs against the exact key set push
    built, theme filter included, so key identity cannot drift from push.
    """
    try:
        resp = client.list_keys(project_id, state="active")
    except ApiError as e:
        if e.status == 404:
            print(
                "note: this Taia server does not support archiving keys yet; "
                "skipping the check for keys that left your files.",
                file=sys.stderr,
            )
            return None
        raise
    remote = _remote_keys(resp)
    absent = local_keys - remote
    if absent and pushed:
        # Push just upserted every one of these, and an upsert leaves a key
        # active. Finding some of them absent means the listing is not in the
        # same key shape as push, or is truncated, or is another project's:
        # "everything else is missing" would then be wrong, so say nothing.
        raise _UntrustedListing(len(absent))
    missing = sorted(k for k in remote - local_keys - keep if owns(k))
    return missing, sum(1 for k in remote if owns(k))


def _archive(
    client: TaiaClient, project_id: str, keys: list[str]
) -> tuple[int, int, list[str], int | None, list[str]]:
    archived = 0
    unexpected: list[str] = []
    already = 0
    not_found: list[str] = []
    version: int | None = None
    for batch in _chunks(keys, MAX_CHUNK_SIZE):
        try:
            resp = client.archive_keys(project_id, batch, ARCHIVE_REASON)
        except ApiError as e:
            raise _PartialArchive(archived, e, unexpected) from e
        if not isinstance(resp, dict):
            raise _PartialArchive(
                archived,
                ApiError("POST /keys/archive returned an unexpected body"),
                unexpected,
            )
        archived += _count(resp.get("archived"), len(batch))
        already += _count(resp.get("already_archived"), 0)
        nf = resp.get("not_found")
        if isinstance(nf, list):
            not_found.extend(str(k) for k in nf)
        version = resp.get("translation_version", version)
        # Newer servers name the keys they archived. Servers without the field
        # (or with something else in it) are simply not checked.
        named = resp.get("archived_keys")
        if isinstance(named, list):
            asked = set(batch)
            unexpected.extend(sorted({k for k in named if isinstance(k, str) and k not in asked}))
    return archived, already, not_found, version, unexpected


def _count(value: Any, fallback: int) -> int:
    """A count from the server; anything else than an int falls back instead of crashing."""
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def _missing_lines(keys: list[str]) -> list[str]:
    lines = [f"  {k}" for k in keys[:MISSING_KEYS_SHOWN]]
    if len(keys) > MISSING_KEYS_SHOWN:
        lines.append(f"  and {len(keys) - MISSING_KEYS_SHOWN} more")
    return lines


def _missing_headline(n: int) -> str:
    if n == 1:
        return "1 key in Taia is no longer in your files."
    return f"{n} keys in Taia are no longer in your files."


def _theme_note(n: int) -> str:
    return (
        f"{n} of them {'is a' if n == 1 else 'are'} theme.* key{'' if n == 1 else 's'} "
        f"this push leaves out; pass --include-theme to keep "
        f"{'it' if n == 1 else 'them'} instead."
    )


def _report_dry_run(
    entries: list[SourceEntry],
    chunks: list[list[SourceEntry]],
    missing: list[str],
    left_out_theme: set[str],
    *,
    would_archive: bool,
    supported: bool,
    blocked: bool,
    active: int,
    as_json: bool,
) -> None:
    theme_missing = sorted(set(missing) & left_out_theme)
    if as_json:
        payload: dict[str, Any] = {
            "dry_run": True,
            "entries": len(entries),
            "chunks": len(chunks),
        }
        if would_archive or not supported:
            payload["missing_keys"] = missing if supported else None
            payload["would_archive"] = len(missing)
            payload["archive_supported"] = supported
            payload["archive_blocked"] = blocked
            payload["active_keys"] = active if supported else None
        print(jsonlib.dumps(payload))
        return
    noun = "entry" if len(entries) == 1 else "entries"
    print(f"Would push {len(entries)} {noun} in {len(chunks)} chunk(s).")
    for entry in entries:
        print(f"  {entry.key}")
    if would_archive and missing and blocked:
        print(
            f"Would refuse to archive {len(missing)} of {active} active keys: that is more "
            f"than half of the project. Check --dir and --source-locale, or pass "
            f"--force-archive if it is intended."
        )
        for line in _missing_lines(missing):
            print(line)
        if theme_missing:
            print(_theme_note(len(theme_missing)))
    elif would_archive and missing:
        print(f"Would archive {len(missing)} key(s) that are no longer in your files:")
        for line in _missing_lines(missing):
            print(line)
        if theme_missing:
            print(_theme_note(len(theme_missing)))


def _report(
    created: int,
    updated: int,
    skipped: list[dict[str, Any]],
    translation_version: int | None,
    *,
    archive: _MissingKeys | None = None,
    requested: bool = False,
    as_json: bool,
) -> None:
    if archive is not None and archive.unexpected:
        print(
            f"warning: Taia says it archived {len(archive.unexpected)} key(s) this push did "
            f"not ask for: {', '.join(archive.unexpected[:MISSING_KEYS_SHOWN])}. Check them "
            f"in Taia; a key that is in your files comes back on the next push.",
            file=sys.stderr,
        )
    if as_json:
        payload: dict[str, Any] = {
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "translation_version": translation_version,
        }
        if archive is not None:
            payload["missing_keys"] = (
                archive.missing if archive.checked and archive.supported else None
            )
            payload["archived"] = archive.archived
            payload["archive_supported"] = archive.supported
            payload["archive_blocked"] = archive.blocked
            known = archive.checked and archive.supported and requested
            payload["active_keys"] = archive.active if known else None
            payload["unexpected_archived_keys"] = archive.unexpected
        print(jsonlib.dumps(payload))
        return
    print(f"created={created} updated={updated} skipped={len(skipped)}")
    if translation_version is not None:
        print(f"translation_version={translation_version}")
    for entry in skipped:
        key = entry.get("key")
        language = entry.get("language")
        reason = entry.get("reason")
        # The server can skip an entry before it ever gets a key at all (a
        # non-object entry in the batch, say): `str(None)` prints the
        # literal word "None", which reads like a bug in this tool rather
        # than a malformed entry in the push.
        if key is None:
            where = "(entry with no key)"
        elif language:
            where = f"{key} ({language})"
        else:
            where = str(key)
        print(f"  skipped: {where}: {reason}", file=sys.stderr)
    if archive is not None and (
        archive.missing or (requested and archive.supported and archive.checked)
    ):
        _print_missing(archive, requested)


def _print_missing(archive: _MissingKeys, requested: bool) -> None:
    n = len(archive.missing)
    if not n:
        print("archived=0")
        return
    if archive.blocked:
        print("archived=0")
        print(f"{_missing_headline(n)} Nothing was archived.")
    elif requested:
        print(f"archived={archive.archived}")
        if archive.already_archived:
            print(f"already_archived={archive.already_archived}")
        if archive.not_found:
            print(
                f"warning: {len(archive.not_found)} key(s) were not found in Taia when "
                f"archiving: {', '.join(archive.not_found[:MISSING_KEYS_SHOWN])}",
                file=sys.stderr,
            )
        print("Archived keys are kept in Taia and come back if they return to your files.")
    else:
        print(
            f"{_missing_headline(n)} Run push --archive-missing to archive them."
        )
    for line in _missing_lines(archive.missing):
        print(line)
    if archive.left_out_theme:
        print(_theme_note(len(archive.left_out_theme)))
