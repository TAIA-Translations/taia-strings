"""Docusaurus `i18n/<locale>/` JSON translation files: reader and writer.

Produced by `npm run write-translations`: each file is a flat object whose
values are either a plain string or `{"message": ..., "description": ...}`.

Which files count (#407): `code.json`, plus every `*.json` sitting directly
inside a plugin or theme folder (`docusaurus-theme-classic/navbar.json`,
`docusaurus-plugin-content-docs/current.json`, ...). Nothing deeper: the docs
plugin keeps its markdown and any `_category_.json` under `.../current/`, and
those are content, not UI strings.

Key identity on the server (#407): `code.json` keys stay bare, exactly as
projects pushed before this change already hold them, so an upgrade does not
turn every existing key into a new one. Keys from any other file are sent as
`<path relative to i18n/<locale>/>#<key>`, so two files can both have a `title`.

Keys starting `theme.` are Docusaurus' own labels. It ships and maintains its
own translations for them, so they are skipped on push and on pull unless
`include_theme` is set (#406).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

from ..errors import ConfigError

CODE_JSON = "code.json"
THEME_PREFIX = "theme."
# `<relative/path.json>#<key>`. The `.json` anchor is what keeps a bare
# code.json key that happens to contain a `#` from being read as a path.
_PATHED_KEY = re.compile(r"^([^#]+\.json)#(.*)$", re.DOTALL)


class SourceEntry(NamedTuple):
    key: str
    source_text: str
    context: str | None
    max_length: int | None = None
    # A plural key: CLDR category -> source text. `source_text` is then forms["other"],
    # for listings; push sends `forms` instead of `source_text`.
    forms: dict[str, str] | None = None


class SourceScan(NamedTuple):
    entries: list[SourceEntry]
    # Server-side keys left out because they start `theme.` (see module docstring).
    skipped_theme: list[str]
    # Keys the format skipped on purpose (xcstrings: stale). They are still in the files, so
    # `--archive-missing` must not treat them as gone.
    skipped_keys: tuple[str, ...] | list[str] = ()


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


def translation_files(root: str | Path, locale: str) -> list[str]:
    """Relative paths (posix, under `i18n/<locale>/`) of every translation file there.

    `code.json` first, then the rest sorted, so push order is stable. Dotfiles
    are skipped, which also keeps our own `.name.json.tmp` leftovers out.
    """
    base = Path(root) / "i18n" / locale
    found: list[str] = []
    if (base / CODE_JSON).is_file():
        found.append(CODE_JSON)
    if base.is_dir():
        for sub in sorted(base.iterdir()):
            if not sub.is_dir() or sub.name.startswith("."):
                continue
            for f in sorted(sub.glob("*.json")):
                if f.is_file() and not f.name.startswith("."):
                    rel = f"{sub.name}/{f.name}"
                    # Push and pull must agree on which files exist: a name pull
                    # would refuse, or one whose '#' breaks the key encoding, is
                    # not sent at all.
                    if "#" in rel or _safe_target(root, locale, rel) is None:
                        print(
                            f"warning: i18n/{locale}/{rel}: file name not supported, skipped",
                            file=sys.stderr,
                        )
                        continue
                    found.append(rel)
    return found


def make_key(rel_path: str, key: str) -> str:
    """The key the server knows: bare for code.json, `<path>#<key>` otherwise."""
    return key if rel_path == CODE_JSON else f"{rel_path}#{key}"


def split_key(server_key: str) -> tuple[str, str]:
    """Inverse of `make_key`: (relative path, key in that file)."""
    m = _PATHED_KEY.match(server_key)
    if m:
        return m.group(1), m.group(2)
    return CODE_JSON, server_key


def _is_theme_key(key: str) -> bool:
    return key.startswith(THEME_PREFIX)


def split_theme_keys(
    translations: dict[str, str], include_theme: bool
) -> tuple[dict[str, str], list[str]]:
    """Drop `theme.*` keys unless asked to keep them. Returns (kept, dropped keys)."""
    if include_theme:
        return dict(translations), []
    kept: dict[str, str] = {}
    dropped: list[str] = []
    for server_key, text in translations.items():
        if _is_theme_key(split_key(server_key)[1]):
            dropped.append(server_key)
        else:
            kept[server_key] = text
    return kept, dropped


def _safe_target(root: str | Path, locale: str, rel_path: str) -> Path | None:
    """The file `rel_path` names under `i18n/<locale>/`, or None if it names anything else.

    The key comes from the server. A pull must never be turned into a write
    outside the locale folder (`../../x.json#k`), nor into a write to a file
    `translation_files` would not have read back (a docs `_category_.json`).
    """
    parts = rel_path.split("/")
    if rel_path == CODE_JSON:
        pass
    elif len(parts) == 2 and all(
        p
        and p not in (".", "..")
        and not p.startswith(".")
        and not any(ch in p for ch in '\\:') and p.isprintable()
        for p in parts
    ) and parts[1].endswith(".json"):
        pass
    else:
        return None
    base = Path(root) / "i18n" / locale
    target = base.joinpath(*parts)
    # Belt and braces: whatever the part checks let through, the file must
    # resolve to somewhere inside the locale folder.
    try:
        target.resolve().relative_to(base.resolve())
    except ValueError:
        return None
    # A key like `code.json/x.json#k` would need a file to act as a folder.
    if target.parent.exists() and not target.parent.is_dir():
        return None
    return target


def scan_source(
    root: str | Path, locale: str, include_theme: bool = False
) -> SourceScan:
    """Read every translation file of the source locale for `push`."""
    entries: list[SourceEntry] = []
    skipped_theme: list[str] = []
    for rel_path in translation_files(root, locale):
        for entry in _read_file_entries(Path(root) / "i18n" / locale / rel_path):
            server_key = make_key(rel_path, entry.key)
            if rel_path == CODE_JSON and _PATHED_KEY.match(entry.key):
                # Bare keys and path keys share one namespace; this one would
                # be read back as a path on pull and never land in code.json.
                print(
                    f"warning: {CODE_JSON}: key {entry.key!r} looks like "
                    f"'<file>.json#<key>' and cannot be told apart from a key in "
                    f"another file; left out. Rename the key.",
                    file=sys.stderr,
                )
                continue
            if not include_theme and _is_theme_key(entry.key):
                skipped_theme.append(server_key)
                continue
            entries.append(entry._replace(key=server_key))
    return SourceScan(entries, skipped_theme)


def read_source_entries(
    root: str | Path, locale: str, include_theme: bool = False
) -> list[SourceEntry]:
    return scan_source(root, locale, include_theme).entries


def _read_file_entries(path: Path) -> list[SourceEntry]:
    """Parse one translation file into entries with their file-local keys.

    Tolerates both `{"k": {"message": ...}}` and `{"k": "..."}`. Skips
    Docusaurus' own `@@`-prefixed metadata keys, any entry whose message is
    empty, and any entry whose value is neither shape at all (a bare number,
    say, or an object whose `message` isn't a string) -- a hand-edited file
    can contain anything, and a malformed entry is skipped, not a reason to
    crash on every other entry in the file too.
    """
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
    include_theme: bool = False,
    approved: bool = True,
) -> None:
    """Merge `translations` into the locale's JSON files and write each atomically.

    `approved` (False on `pull --preview`) only matters to formats with a fuzzy state.

    Server keys are routed to their file by `split_key`; a missing file (and
    its folder) is created. Existing sibling fields (`description` and anything
    else) on a key are preserved. Keys not mentioned in `translations` are left
    exactly alone: this tool only ever adds and overwrites, it never deletes a key.

    `theme.*` keys are never written unless `include_theme` is set, so a stray
    one from the server cannot overwrite Docusaurus' own translation.
    """
    translations, _ = split_theme_keys(translations, include_theme)

    by_file: dict[Path, dict[str, str]] = {}
    unsafe = 0
    for server_key, text in translations.items():
        rel_path, key = split_key(server_key)
        target = _safe_target(root, locale, rel_path)
        if target is None:
            unsafe += 1
            continue
        by_file.setdefault(target, {})[key] = text
    if unsafe:
        print(
            f"warning: {locale}: ignored {unsafe} key(s) that name a file outside "
            f"i18n/{locale}/ or not a Docusaurus translation file",
            file=sys.stderr,
        )

    skipped = 0
    # Read and merge every file before writing any, so a corrupt file fails the
    # locale before it has half-written the others.
    merged: dict[Path, dict[str, Any]] = {}
    for path, file_translations in by_file.items():
        raw = _load_raw(path)
        for key, text in file_translations.items():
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
        merged[path] = raw
    if skipped:
        print(
            f"warning: {locale}: skipped {skipped} translation(s) with an empty "
            f"or non-string value",
            file=sys.stderr,
        )

    for path, raw in merged.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.parent / f".{path.name}.tmp"
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
        os.replace(tmp_path, path)
