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
from typing import Any

from ..api import TaiaClient
from ..config import Config
from ..errors import ApiError, ConfigError, SkippedError
from ..formats import Format
from ..formats.code_json import SourceEntry

MAX_CHUNK_SIZE = 1000


def _entry_to_segment(entry: SourceEntry) -> dict[str, Any]:
    segment: dict[str, Any] = {"key": entry.key, "source_text": entry.source_text}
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
    if not source_path.is_file():
        raise ConfigError(
            f"Source locale file not found: {source_path} "
            f"(checked --source-locale '{source_locale}' under --dir '{config.dir}')"
        )
    scan = fmt.scan_source(config.dir, source_locale, include_theme=config.include_theme)
    entries = scan.entries
    if scan.skipped_theme:
        # stderr, so `--json` output stays one object on stdout.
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

    if args.dry_run:
        # No network call at all: push's only call to the API is the mutating
        # batch upsert, so a "dry run" that actually made it would push for
        # real. The preview is client-side: what would be sent, in how many
        # chunks, computed from the local file alone.
        _report_dry_run(entries, chunks, as_json=args.json)
        return 0

    client = TaiaClient(config.base_url, config.api_key)
    created = 0
    updated = 0
    skipped: list[dict[str, Any]] = []
    translation_version: int | None = None
    for i, chunk in enumerate(chunks, start=1):
        payload = [_entry_to_segment(e) for e in chunk]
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
        skipped.extend(resp.get("skipped", []))
        translation_version = resp.get("translation_version", translation_version)

    _report(created, updated, skipped, translation_version, as_json=args.json)

    if skipped and not args.allow_skipped:
        noun = "entry" if len(skipped) == 1 else "entries"
        raise SkippedError(f"{len(skipped)} {noun} skipped by the server")
    return 0


def _report_dry_run(
    entries: list[SourceEntry], chunks: list[list[SourceEntry]], *, as_json: bool
) -> None:
    if as_json:
        print(jsonlib.dumps({"dry_run": True, "entries": len(entries), "chunks": len(chunks)}))
        return
    noun = "entry" if len(entries) == 1 else "entries"
    print(f"Would push {len(entries)} {noun} in {len(chunks)} chunk(s).")
    for entry in entries:
        print(f"  {entry.key}")


def _report(
    created: int,
    updated: int,
    skipped: list[dict[str, Any]],
    translation_version: int | None,
    *,
    as_json: bool,
) -> None:
    if as_json:
        print(
            jsonlib.dumps(
                {
                    "created": created,
                    "updated": updated,
                    "skipped": skipped,
                    "translation_version": translation_version,
                }
            )
        )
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
