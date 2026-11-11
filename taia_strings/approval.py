"""Approval counts for `pull` and `status`, read from `GET .../summary`.

`pull` writes only approved strings, so a language whose strings are translated
but not yet approved reports `written=0` and says nothing else. The summary
route knows how many strings wait for a reviewer; this module reads it, once
per run, and never lets a failure change what the command does or returns.
"""

from __future__ import annotations

import sys
from typing import Any

from .api import TaiaClient
from .errors import ApiError

Counts = dict[str, int]


class _ShapeError(Exception):
    """The summary answered 200 with a body that is not the documented shape."""


def _int(value: Any) -> int | None:
    """A count: a non-negative integer. Anything else (str, bool, float, negative) is unknown."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def fetch_languages(
    client: TaiaClient, project_id: str, *, as_json: bool
) -> list[dict[str, Any]] | None:
    """The summary's `languages` list, or None when it cannot be read.

    One stderr line says why, in text mode only. Never raises.
    """
    try:
        payload = client.summary(project_id)
        languages = payload.get("languages") if isinstance(payload, dict) else None
        if not isinstance(languages, list):
            raise _ShapeError("unexpected response shape")
        return [entry for entry in languages if isinstance(entry, dict)]
    except Exception as e:
        if isinstance(e, ApiError):
            reason = f"HTTP {e.status}" if e.status is not None else str(e)
        elif isinstance(e, _ShapeError):
            reason = str(e)
        else:
            reason = type(e).__name__
        if not as_json:
            print(f"note: could not read approval counts from Taia ({reason})", file=sys.stderr)
        return None


def counts_for(
    languages: list[dict[str, Any]] | None, language: Any
) -> Counts | None:
    """awaiting_approval (draft + in_review) and untranslated for one Taia language.

    The match ignores case ("de-de" finds "de-DE"). No entry, or an entry whose
    counts are not integers, means unknown.
    """
    if languages is None:
        return None
    wanted = str(language).lower()
    for entry in languages:
        name = entry.get("language")
        if not isinstance(name, str) or name.lower() != wanted:
            continue
        draft, in_review, untranslated = (
            _int(entry.get("draft")),
            _int(entry.get("in_review")),
            _int(entry.get("untranslated")),
        )
        if draft is None or in_review is None or untranslated is None:
            return None
        return {"awaiting_approval": draft + in_review, "untranslated": untranslated}
    return None


def read_counts(
    client: TaiaClient,
    project_id: str,
    locales: list[str] | tuple[str, ...],
    locale_map: dict[str, str],
    *,
    as_json: bool,
) -> dict[str, Counts | None]:
    """Counts per locale from ONE summary call; every value None when unknown."""
    languages = fetch_languages(client, project_id, as_json=as_json)
    return {
        locale: counts_for(languages, locale_map.get(locale, locale)) for locale in locales
    }


def approval_note(counts: dict[str, Counts | None]) -> str | None:
    """The one-line text-mode note, or None when nothing waits for approval."""
    waiting = [
        (locale, c["awaiting_approval"])
        for locale, c in counts.items()
        if c is not None and c["awaiting_approval"] > 0
    ]
    if not waiting:
        return None
    total = sum(n for _, n in waiting)
    detail = ", ".join(f"{locale} {n}" for locale, n in waiting)
    return (
        f"note: {total} string(s) are translated but not approved yet ({detail}). "
        "Approve them in Taia; a plain pull writes only approved strings."
    )
