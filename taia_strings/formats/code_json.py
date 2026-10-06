"""Docusaurus `i18n/<locale>/code.json` reader/writer.

Produced by `npm run write-translations`: a flat object whose values are
either a plain string or `{"message": ..., "description": ...}`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, NamedTuple

from ..errors import ConfigError


class SourceEntry(NamedTuple):
    key: str
    source_text: str
    context: str | None
    max_length: int | None = None


def code_json_path(root: str | Path, locale: str) -> Path:
    return Path(root) / "i18n" / locale / "code.json"


def _coerce_max_length(value: Any) -> int | None:
    """A hand-written annotation, so it can be anything. Only take a usable int.

    Silently dropping a malformed value beats sending a string where the API
    wants a number and having the whole chunk skipped for a typo.
    """
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        length = int(value)
    except (TypeError, ValueError):
        return None
    return length if length > 0 else None


def _load_raw(path: Path) -> dict[str, Any]:
    """Read and parse a `code.json` file, or `{}` if it doesn't exist yet.

    Every failure here is the customer's own file, not ours, so every one of
    them names the path rather than crashing with a bare traceback: a
    `ConfigError` naming exactly which file is wrong is something a customer
    can act on, an `AttributeError` from deep inside this module is not.
    """
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path}: not valid JSON ({e})") from e
    except OSError as e:
        raise ConfigError(f"{path}: could not be read ({e})") from e
    if not isinstance(data, dict):
        raise ConfigError(
            f"{path}: expected a JSON object at the top level, got {type(data).__name__}"
        )
    return data


def read_source_entries(root: str | Path, locale: str) -> list[SourceEntry]:
    """Read the source-locale file for `push`.

    Tolerates both `{"k": {"message": ...}}` and `{"k": "..."}`. Skips
    Docusaurus' own `@@`-prefixed metadata keys, any entry whose message is
    empty, and any entry whose value is neither shape at all (a bare number,
    say, or an object whose `message` isn't a string) -- a hand-edited file
    can contain anything, and a malformed entry is skipped, not a reason to
    crash on every other entry in the file too.
    """
    path = code_json_path(root, locale)
    raw = _load_raw(path)
    entries: list[SourceEntry] = []
    for key, value in raw.items():
        if key.startswith("@@"):
            continue
        if isinstance(value, dict):
            message = value.get("message")
            if message is not None and not isinstance(message, str):
                continue
            message = message or ""
            context = value.get("description")
            # Not a Docusaurus field. `write-translations` leaves sibling keys
            # alone, so a developer can annotate an entry with `max_length` and
            # the Strings API will hold translators to it. We forward it if it
            # is there and ignore it if it is not; pull preserves it either way.
            max_length = _coerce_max_length(value.get("max_length"))
        elif isinstance(value, str):
            message = value
            context = None
            max_length = None
        else:
            # Neither an object nor a string: not a translatable entry.
            continue
        # Match the real server's `(entry.get('source_text') or '').strip()`:
        # a whitespace-only message is not a translatable string either, and
        # pushing one just gets it skipped server-side (see
        # `batch_segments`), costing an exit-3 for nothing.
        if not message.strip():
            continue
        entries.append(
            SourceEntry(
                key=key, source_text=message, context=context, max_length=max_length
            )
        )
    return entries


def write_translations(
    root: str | Path,
    locale: str,
    translations: dict[str, str],
    removed: list[str] | None = None,
) -> None:
    """Merge `translations` into `i18n/<locale>/code.json` and write atomically.

    Existing sibling fields (`description` and anything else) on a key are
    preserved. Keys not mentioned in `translations` or `removed` are left
    exactly alone. Keys in `removed` are deleted outright -- the only caller
    that ever passes one is `pull`'s reconciliation of a locale's own prior
    `--preview` keys (see `commands/pull.py`); nothing else in this tool
    deletes a key.
    """
    path = code_json_path(root, locale)
    raw = _load_raw(path)

    skipped = 0
    for key, text in translations.items():
        # Defensive: not reachable today through either server write path
        # (`export_translations` only ever emits a key when it found a real
        # translation value), but cheap insurance against ever writing a
        # blank string over a live production value if that ever changes.
        if not isinstance(text, str) or not text:
            skipped += 1
            continue
        existing = raw.get(key)
        if isinstance(existing, dict):
            existing = dict(existing)
            existing["message"] = text
            raw[key] = existing
        else:
            raw[key] = {"message": text}
    if skipped:
        print(
            f"warning: {locale}: skipped {skipped} translation(s) with an empty "
            f"or non-string value",
            file=sys.stderr,
        )

    for key in removed or []:
        raw.pop(key, None)

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.tmp"
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(raw, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, path)
