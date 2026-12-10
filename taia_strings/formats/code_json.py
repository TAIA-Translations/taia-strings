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

Keys starting `theme.` are Docusaurus' own labels. It ships translations for some of
them, not all (#666), so the `theme` setting has three modes: `skip` (#406's old
default), `missing` (the default: only the keys Docusaurus leaves untranslated in a
locale) and `all`.

Docusaurus plurals (#666): a key whose last segment is `plurals` and whose message is
pipe-joined (`1 document found|{count} documents found`) is one plural key. The forms
are in the canonical order zero, one, two, few, many, other, cut down to the locale's
`Intl.PluralRules` categories, as `usePluralForm` reads them.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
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
    # Theme keys kept in `entries` because a locale still lacks Docusaurus' translation.
    sent_theme: int = 0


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


CANONICAL_CATEGORIES = ("zero", "one", "two", "few", "many", "other")
_PLACEHOLDER = re.compile(r"\{[^{}]*\}")


def plural_categories(locale: str) -> tuple[str, ...] | None:
    """The locale's plural categories in Docusaurus' order, or None if the table lacks it.

    Docusaurus (`usePluralForm`) sorts `Intl.PluralRules(locale)`'s categories as zero, one,
    two, few, many, other, and reads the pipe-separated forms in that order. The table is the
    CLDR one the other formats use; a test compares it with Node's `Intl.PluralRules`.
    """
    from .po_files import CLDR_CATEGORIES  # po_files imports this module

    tag = locale.strip().lower().replace("_", "-")
    cats = CLDR_CATEGORIES.get(tag) or CLDR_CATEGORIES.get(re.split(r"[-_]", tag)[0])
    if not cats:
        return None
    return tuple(c for c in CANONICAL_CATEGORIES if c in cats)


def join_plural(locale: str, forms: dict[str, str]) -> tuple[str | None, list[str]]:
    """(the pipe-joined message, []) or (None, the categories the export lacks).

    With a locale the table does not know, the lacking list is empty and the text None.
    """
    cats = plural_categories(locale)
    if cats is None:
        return None, []
    absent = [c for c in cats if not isinstance(forms.get(c), str) or not forms[c]]
    if absent:
        return None, absent
    return "|".join(forms[c] for c in cats), []


def is_plural_key(key: str, message: str) -> bool:
    """A Docusaurus plural: the key's last segment is `plurals` and the message has a `|`."""
    return key.rsplit(".", 1)[-1] == "plurals" and "|" in message


def _has_letters(message: str) -> bool:
    """False for a message that is only placeholders and punctuation: nothing to translate."""
    return any(ch.isalpha() for ch in _PLACEHOLDER.sub("", message))


def _message_of(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("message")
    return value if isinstance(value, str) else None


def theme_key_missing(
    target_raw: dict[str, Any],
    key: str,
    source_message: str | None,
    written: str | None = None,
) -> bool:
    """Is this theme key still a gap in the locale's file?

    Only a key that is PRESENT can be a gap: an absent key (or a locale with no file)
    is filled in by Docusaurus from the translations it ships, and the file only
    overrides them. A present message is a gap when it is byte-identical to the source's,
    or equals the text this tool wrote into it last time (`written`, from the state file), so
    a key we filled in keeps following the source. A message with no letters is never a gap.
    """
    if source_message is not None and not _has_letters(source_message):
        return False
    current = _message_of(target_raw.get(key))
    if not current:
        return False
    return current == source_message or (written is not None and current == written)


def lacks_theme_note(locale: str) -> str:
    """The note for a locale whose file has no theme.* keys to judge Docusaurus by."""
    return (
        f"note: {locale}: i18n/{locale}/code.json is missing or has no theme.* keys, so what "
        f"Docusaurus already translates cannot be told; no theme.* keys are sent or written "
        f"for it. Run `npm run write-translations -- --locale {locale}`, then "
        f"`taia-strings pull --full` (a delta pull will not fetch the keys left out now)."
    )


def _lacks_theme_keys(raw: dict[str, Any]) -> bool:
    return not any(_is_theme_key(k) for k in raw)


def discover_locales(root: str | Path, source_locale: str) -> list[str]:
    """Locale folders under `i18n/` other than the source, for a project with no `locales`."""
    base = Path(root) / "i18n"
    if not base.is_dir():
        return []
    return sorted(
        d.name for d in base.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name != source_locale
    )


def filter_theme(
    root: str | Path,
    locale: str,
    source_locale: str,
    translations: dict[str, str],
    plurals: dict[str, dict[str, str]],
    theme: str,
    written: dict[str, str],
) -> tuple[dict[str, str], dict[str, dict[str, str]], list[str], dict[str, str]]:
    """Pull side of the `theme` setting: which theme keys may be written into this locale.

    `all` keeps everything, `skip` drops every theme key, `missing` keeps a theme key only
    if the locale still lacks Docusaurus' translation of it, or if the text in the file is
    the one an earlier pull wrote (`written`, from the state file), so an updated
    translation of a key we filled in still lands.

    Returns (translations, plurals, dropped keys, the text each kept theme key will get),
    the last for the state file.
    """
    cache: dict[tuple[str, str], dict[str, Any]] = {}

    def raw_of(loc: str, rel: str) -> dict[str, Any]:
        if (loc, rel) not in cache:
            target = _safe_target(root, loc, rel)
            cache[(loc, rel)] = _load_raw(target) if target is not None else {}
        return cache[(loc, rel)]

    def keep(server_key: str) -> bool:
        rel, key = split_key(server_key)
        if not _is_theme_key(key):
            return True
        if theme == "skip":
            return False
        if theme == "all" or _safe_target(root, locale, rel) is None:
            return True  # unsafe names are reported by write_translations
        target_raw = raw_of(locale, rel)
        source = _message_of(raw_of(source_locale, rel).get(key))
        return theme_key_missing(target_raw, key, source, written.get(server_key))

    if theme == "missing" and any(
        _is_theme_key(split_key(k)[1]) for k in (*translations, *plurals)
    ):
        code = _safe_target(root, locale, CODE_JSON)
        if code is not None and _lacks_theme_keys(_load_raw(code)):
            print(lacks_theme_note(locale), file=sys.stderr)
    dropped = [k for k in (*translations, *plurals) if not keep(k)]
    drop = set(dropped)
    kept_t = {k: v for k, v in translations.items() if k not in drop}
    kept_p = {k: v for k, v in plurals.items() if k not in drop}
    texts: dict[str, str] = {}
    if theme != "skip":
        for k, v in kept_t.items():
            if _is_theme_key(split_key(k)[1]) and isinstance(v, str) and v:
                texts[k] = v
        for k, forms in kept_p.items():
            if _is_theme_key(split_key(k)[1]):
                joined, _ = join_plural(locale, forms)
                if joined:
                    texts[k] = joined
    return kept_t, kept_p, dropped, texts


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
    root: str | Path,
    locale: str,
    include_theme: bool = False,
    *,
    theme: str | None = None,
    targets: tuple[str, ...] | list[str] = (),
    written: Callable[[str], dict[str, str]] | None = None,
) -> SourceScan:
    """Read every translation file of the source locale for `push`.

    `theme` (`skip`, `missing` or `all`) takes over from the older `include_theme` flag when
    given. In `missing` mode a theme key is kept if at least one of `targets` (default: the
    other locale folders under `i18n/`) still has it as a gap (see `theme_key_missing`).
    `written(locale)` gives the texts an earlier pull wrote for that locale.
    """
    if theme is None:
        theme = "all" if include_theme else "skip"
    target_locales = [t for t in (targets or discover_locales(root, locale)) if t != locale]
    source_cats = plural_categories(locale)
    entries: list[SourceEntry] = []
    skipped_theme: list[str] = []
    sent_theme = 0
    target_cache: dict[tuple[str, str], dict[str, Any]] = {}

    def target_raw(loc: str, rel_path: str) -> dict[str, Any]:
        if (loc, rel_path) not in target_cache:
            path = Path(root) / "i18n" / loc / rel_path
            try:
                target_cache[(loc, rel_path)] = _load_raw(path)
            except ConfigError as e:
                print(f"warning: {e}; treating it as having no theme.* keys", file=sys.stderr)
                target_cache[(loc, rel_path)] = {}
        return target_cache[(loc, rel_path)]

    written_cache: dict[str, dict[str, str]] = {}

    def written_texts(loc: str) -> dict[str, str]:
        if loc not in written_cache:
            written_cache[loc] = written(loc) if written is not None else {}
        return written_cache[loc]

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
            if _is_theme_key(entry.key):
                if theme == "skip" or (
                    theme == "missing"
                    and not any(
                        theme_key_missing(
                            target_raw(t, rel_path),
                            entry.key,
                            entry.source_text,
                            written_texts(t).get(server_key),
                        )
                        for t in target_locales
                    )
                ):
                    skipped_theme.append(server_key)
                    continue
                sent_theme += 1
            if is_plural_key(entry.key, entry.source_text):
                parts = entry.source_text.split("|")
                if source_cats is not None and len(parts) == len(source_cats):
                    forms = dict(zip(source_cats, parts, strict=True))
                    entry = entry._replace(source_text=forms["other"], forms=forms)
                else:
                    expected = (
                        f"{len(source_cats)} ({', '.join(source_cats)})"
                        if source_cats is not None
                        else f"an unknown number for {locale}"
                    )
                    print(
                        f"warning: {server_key!r} looks like a Docusaurus plural but has "
                        f"{len(parts)} forms and {locale} has {expected}; sent as a plain string",
                        file=sys.stderr,
                    )
            entries.append(entry._replace(key=server_key))
    if theme == "missing" and (sent_theme or skipped_theme):
        for loc in target_locales:
            if _lacks_theme_keys(target_raw(loc, CODE_JSON)):
                print(lacks_theme_note(loc), file=sys.stderr)
    return SourceScan(entries, skipped_theme, sent_theme=sent_theme)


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
    plurals: dict[str, dict[str, str]] | None = None,
    language: str | None = None,
) -> list[str]:
    """Merge `translations` into the locale's JSON files and write each atomically.

    `approved` (False on `pull --preview`) only matters to formats with a fuzzy state.

    Server keys are routed to their file by `split_key`; a missing file (and
    its folder) is created. Existing sibling fields (`description` and anything
    else) on a key are preserved. Keys not mentioned in `translations` are left
    exactly alone: this tool only ever adds and overwrites, it never deletes a key.

    `theme.*` keys are never written unless `include_theme` is set, so a stray
    one from the server cannot overwrite Docusaurus' own translation.

    `plurals` is `{key: {cldr_category: text}}` from the export. Each is written as one
    pipe-joined message in the locale's category order (see the module docstring). One that
    lacks a category the locale needs is not written; the keys left alone are returned.
    `language` is unused: Docusaurus reads plural forms by the locale folder's own name.
    """
    translations, _ = split_theme_keys(translations, include_theme)
    translations = dict(translations)
    held: list[str] = []
    for key, forms in split_theme_keys(plurals or {}, include_theme)[0].items():
        joined, absent = join_plural(locale, forms)
        if joined is None:
            reason = (
                f"Taia sent no text for {', '.join(absent)}, which {locale} needs"
                if absent
                else f"no plural categories known for {locale}"
            )
            print(f"warning: {locale}: left {key!r} untouched: {reason}", file=sys.stderr)
            held.append(key)
            continue
        translations[key] = joined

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
    return held
