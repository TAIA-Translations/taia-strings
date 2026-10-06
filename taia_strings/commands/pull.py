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
from ..config import Config
from ..errors import ApiError, ConfigError
from ..formats import Format
from ..state import StateStore

STATUS_PREVIEW = "all"  # trap #1: NEVER "draft", or every approved string vanishes from preview
STATUS_DEFAULT = "approved"


def run(args: Namespace, config: Config, fmt: Format) -> int:
    locales = args.locale or config.locales
    if not locales:
        raise ConfigError("No locales to pull: pass --locale or set `locales` in taia-strings.toml")

    status = STATUS_PREVIEW if args.preview else STATUS_DEFAULT
    client = TaiaClient(config.base_url, config.api_key)
    # The cursor (and preview-key bookkeeping) is keyed by LOCALE, not by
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
        preview_keys = state.get_preview_keys(config.project_id, locale)
        # A plain pull on a locale that still has unreconciled --preview keys
        # must ask for a full, authoritative export regardless of --full or
        # the stored cursor: the reconciliation below (see _apply_payload)
        # needs the complete current set of approved keys to know which
        # preview-written drafts never made it, and a delta can't give it that.
        cleanup_pending = bool(preview_keys) and not args.preview
        force_full = args.full or cleanup_pending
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
            report = _apply_payload(config, fmt, state, locale, payload, args, preview_keys)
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

    _print_reports(reports, as_json=args.json)

    if had_error:
        raise ApiError(f"{sum(1 for r in reports.values() if 'error' in r)} locale(s) failed")
    return 0


def _apply_payload(
    config: Config,
    fmt: Format,
    state: StateStore,
    locale: str,
    payload: dict[str, Any],
    args: Namespace,
    preview_keys: list[str],
) -> dict[str, Any]:
    translation_version = payload.get("translation_version")

    if payload.get("unchanged"):
        return {
            "unchanged": True,
            "written": 0,
            "reported_removed": 0,
            "not_ready": 0,
            "delta": False,
            "deleted": [],
        }

    translations: dict[str, str] = payload.get("translations") or {}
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
        print(
            f"warning: {locale}: delta reported {len(removed)} key(s) as removed "
            f"({', '.join(sorted(removed))}); keeping them locally -- a delta never "
            f"deletes.",
            file=sys.stderr,
        )

    # The one deletion this tool performs: a plain pull reconciling a locale
    # whose last --preview pull left draft keys in the file. `preview_keys`
    # is only ever populated with keys THIS tool itself wrote under
    # --preview, so this can never touch a customer's hand-written key.
    # `translations` here is always a full, status=approved export (the
    # cursor logic in `run` forces a full request whenever preview_keys is
    # non-empty), so anything in `preview_keys` that isn't in it has not
    # been approved.
    deleted: list[str] = []
    if not args.preview and preview_keys:
        deleted = sorted(set(preview_keys) - set(translations))

    if args.dry_run:
        return {
            "unchanged": False,
            "written": len(translations),
            "reported_removed": len(removed),
            "not_ready": len(not_ready),
            "delta": is_delta,
            "deleted": deleted,
        }

    if translations or deleted:
        fmt.write_translations(config.dir, locale, translations, removed=deleted)

    if deleted:
        print(
            f"{locale}: removed {len(deleted)} key(s) written by --preview, not approved: "
            f"{', '.join(deleted)}",
            file=sys.stderr,
        )

    if args.preview:
        # --preview reads status=all through the SAME (project, locale) state
        # entry as a plain pull, but must never advance the cursor a plain
        # pull relies on: a string that was still draft at preview time and
        # never changes again afterwards would otherwise never be mentioned
        # in a later plain delta, so its unapproved text would stay in the
        # production file permanently. Instead it records which keys it
        # wrote, for a later plain pull to reconcile (see above).
        if translations:
            state.add_preview_keys(config.project_id, locale, list(translations))
            state.save()
    else:
        state_changed = False
        if preview_keys:
            state.clear_preview_keys(config.project_id, locale)
            state_changed = True
        if translation_version is not None:
            state.set_cursor(config.project_id, locale, translation_version)
            state_changed = True
        if state_changed:
            state.save()

    return {
        "unchanged": False,
        "written": len(translations),
        "reported_removed": len(removed),
        "not_ready": len(not_ready),
        "delta": is_delta,
        "deleted": deleted,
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
            print(f"{locale}: unchanged")
            continue
        line = (
            f"{locale}: written={report['written']} "
            f"reported_removed={report['reported_removed']} not_ready={report['not_ready']}"
        )
        if report["deleted"]:
            line += f" deleted={len(report['deleted'])}"
        print(line)
