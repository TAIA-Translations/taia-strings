"""`taia-strings translate`: machine-translate everything still pending.

The middle step of push -> translate -> approve -> pull. It spends the
customer's credits, so the report leads with what was done and what it cost,
and anything the server could not do is printed, not hidden in a count.

With known locales it makes one request per language. A request that outlives
the proxy's 300s limit is answered 504 while the server keeps working, and a
blind retry of one big request could pay for the same strings twice; one
language per request keeps each call short and a retry small.
"""

from __future__ import annotations

import json as jsonlib
import sys
from argparse import Namespace
from typing import Any

from ..api import TaiaClient, is_plan_limit
from ..config import Config
from ..engines import server_engine
from ..errors import ApiError


def run(args: Namespace, config: Config) -> int:
    locales = args.locale or config.locales
    # Docusaurus locale dir -> Taia language, same mapping push/pull use.
    # Order kept, duplicates dropped (pt-BR and pt-PT can both mean "pt").
    languages = list(dict.fromkeys(config.locale_map.get(loc, loc) for loc in locales))

    if not languages:
        print(
            "warning: no locales given, so every language of the project goes in one "
            "request; with many languages that can outlast the proxy's 5 minute limit. "
            "Pass --locale or set `locales` in taia-strings.toml.",
            file=sys.stderr,
        )

    engine = server_engine(args.engine)  # refuses an unknown level before any request
    client = TaiaClient(config.base_url, config.api_key)
    calls: list[list[str] | None] = [[lang] for lang in languages] or [None]

    total: dict[str, Any] = {
        "translated": {},
        "unusable": {},
        "failed": {},
        "credits_deducted": 0,
        "credits_refunded": 0,
        "translation_version": None,
    }
    errors: list[str] = []
    got_report = False
    for call in calls:
        try:
            result = client.translate(config.project_id, call, engine)
        except ApiError as e:
            # The server answers 402 (out of credits) and 500 (engine down) with a
            # body that still says what was charged and refunded. Show it.
            if not e.payload or not ({"failed", "credits_deducted"} & set(e.payload)):
                errors.append(str(e))
                print(f"error: {e}", file=sys.stderr)
                if e.payload and e.payload.get("message") and not is_plan_limit(e.payload):
                    print(f"  {e.payload['message']}", file=sys.stderr)
                if e.payload is None:
                    print(
                        "  The server may still be translating. Wait a few minutes "
                        "before running translate again, or strings can be charged twice.",
                        file=sys.stderr,
                    )
                if e.status is not None and 400 <= e.status < 500 and e.status != 402:
                    break  # auth or request problem: the next language would fail the same way
                continue
            errors.append(str(e))
            print(f"error: {e}", file=sys.stderr)
            result = dict(e.payload)
        _merge(total, result)
        got_report = True

    if languages:
        seen = set(total["translated"]) | set(total["unusable"]) | set(total["failed"])
        if not seen and not errors:
            print(
                f"warning: nothing came back for {', '.join(languages)}: either nothing was "
                f"pending, or the project has no job for that language code "
                f"(check `locale_map`)",
                file=sys.stderr,
            )

    _print_report(total, as_json=args.json, show_credits=got_report)

    if errors or total["failed"]:
        n = len(total["failed"])
        raise ApiError(f"{n} language(s) failed" if n else "translate failed")
    return 0


def _merge(total: dict[str, Any], result: dict[str, Any]) -> None:
    for field in ("translated", "unusable", "failed"):
        total[field].update(result.get(field) or {})
    total["credits_deducted"] += result.get("credits_deducted") or 0
    total["credits_refunded"] += result.get("credits_refunded") or 0
    version = result.get("translation_version")
    if version is not None:
        total["translation_version"] = max(version, total["translation_version"] or 0)


def _print_report(result: dict[str, Any], *, as_json: bool, show_credits: bool) -> None:
    if as_json:
        if not show_credits:
            # No call returned a report: what was charged is unknown, not zero.
            result = {**result, "credits_deducted": None, "credits_refunded": None}
        print(jsonlib.dumps(result))
        return
    translated = result.get("translated") or {}
    unusable = result.get("unusable") or {}
    failed = result.get("failed") or {}
    if translated:
        for language, count in sorted(translated.items()):
            print(f"{language}: translated {count}")
    else:
        print("Nothing was translated.")
    if show_credits:
        print(
            f"credits: {result['credits_deducted']} charged, "
            f"{result['credits_refunded']} refunded"
        )
    if result.get("translation_version") is not None:
        print(f"translation_version={result['translation_version']}")
    for language, count in sorted(unusable.items()):
        print(
            f"  unusable: {language}: {count} string(s) came back empty; "
            f"refunded, still untranslated, run translate again",
            file=sys.stderr,
        )
    for language, reason in sorted(failed.items()):
        if reason == "already_running":
            # taia-ops #416: a retry now only meets the same lock; say to wait instead.
            print(
                f"  failed: {language}: already_running; another translate is still running "
                f"for it, wait for it to finish (nothing charged)",
                file=sys.stderr,
            )
        else:
            print(f"  failed: {language}: {reason}; nothing stored, safe to retry", file=sys.stderr)
