"""Generic JSON translation files (i18next, react-intl, vue-i18n): reader and writer.

One file per locale (`locales/{locale}.json`), or a folder of files per locale
(`locales/{locale}/*.json`, i18next namespaces), chosen by the `path` pattern.
`{locale}` is required; one `*` is allowed, in the file name only.

Values may be nested to any depth. Nested objects are flattened to dot keys on
push (`{"nav": {"home": "Home"}}` -> `nav.home`) and rebuilt on pull. A key that
itself contains a dot is escaped, so it cannot be mistaken for nesting:
`{"v1.2": "x"}` -> `v1\\.2`, and a backslash in a key becomes `\\\\`. Flat files
(`{"nav.home": "Home"}`, i18next with `keySeparator: false`) therefore show
their keys escaped in Taia, and pull writes them back flat, exactly as they were.

With a `*` in the pattern, the server key starts with what the `*` matched:
`common#nav.home` for `locales/en/common.json`. Without one, keys are bare.

Only string values are translated. Arrays, numbers, `true`/`false`/`null` and
empty objects are reported on push and left alone: pull never removes or
rewrites them, and never rewrites a file from server state. It reads the
locale's existing file, sets the translated values in it, and writes it back
only if something changed, keeping key order and indentation. Keys the server
does not know (a developer's own untranslated key) are kept.
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from ..errors import ConfigError
from .code_json import SourceEntry, SourceScan

LOCALE_PLACEHOLDER = "{locale}"
DEFAULT_PATH = "{locale}.json"
# What the `*` in a pattern may match: one plain file-name fragment, nothing
# Windows refuses in a file name either.
_NAME_BAD = re.compile(r'[/\\#:<>"|?*]')
# A locale lands in a path, so it may not carry path syntax or pattern syntax.
_LOCALE_BAD = re.compile(r"[/\\*{}]|^\.|\.\.")


def _name_ok(name: str | None) -> bool:
    return bool(name) and name.isprintable() and not name.startswith(".") and not (
        _NAME_BAD.search(name)
    )


def validate_pattern(pattern: str) -> str:
    """Check a `path` pattern from the config; return it unchanged, or raise."""
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError("path must be a non-empty string such as 'locales/{locale}.json'")
    p = PurePosixPath(pattern)
    if p.is_absolute() or ".." in p.parts or "\\" in pattern:
        raise ConfigError(
            f"path {pattern!r} must be relative to --dir, use '/' and never '..'"
        )
    if LOCALE_PLACEHOLDER not in pattern:
        raise ConfigError(f"path {pattern!r} must contain {{locale}}")
    if not pattern.endswith(".json"):
        raise ConfigError(f"path {pattern!r} must end in .json")
    if pattern.count("*") > 1 or "*" in str(p.parent):
        raise ConfigError(
            f"path {pattern!r}: one '*' at most, and only in the file name "
            f"(e.g. 'locales/{{locale}}/*.json')"
        )
    return pattern


# --- key escaping -----------------------------------------------------------


def _escape(part: str) -> str:
    return part.replace("\\", "\\\\").replace(".", "\\.")


def join_key(parts: list[str]) -> str:
    return ".".join(_escape(p) for p in parts)


def split_flat_key(key: str) -> list[str]:
    """Inverse of `join_key`. A backslash before anything else is taken literally."""
    parts: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(key):
        ch = key[i]
        if ch == "\\" and i + 1 < len(key) and key[i + 1] in "\\.":
            cur.append(key[i + 1])
            i += 2
            continue
        if ch == ".":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


# --- files ------------------------------------------------------------------


_RAW_PREFIX = "@@taia-raw-"
_RAW_TOKEN = re.compile(r'"(@@taia-raw-[0-9a-f]{16}-\d+@@)"')


class _Raw(str):
    """A number or constant from a file being rewritten, held as a placeholder.

    `json.dumps` would re-render `1e3` as `1000.0` and `1e400` as `Infinity`
    (which JavaScript cannot parse). Pull writes the file's own text back instead.
    """


def _load(
    path: Path, raw_numbers: dict[str, str] | None = None
) -> tuple[dict[str, Any], str | None]:
    """(parsed object, raw text) of a file, or ({}, None) if it does not exist.

    With `raw_numbers`, every number and constant is read as a `_Raw` placeholder
    and its original text stored there, for `_dump` to put back.
    """
    if not path.is_file():
        return {}, None
    kwargs: dict[str, Any] = {}
    if raw_numbers is not None:
        nonce = secrets.token_hex(8)

        def keep(text: str) -> _Raw:
            token = f"{_RAW_PREFIX}{nonce}-{len(raw_numbers)}@@"
            raw_numbers[token] = text
            return _Raw(token)

        def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            obj = dict(pairs)
            if len(obj) != len(pairs):
                seen: set[str] = set()
                dup = next(k for k, _ in pairs if k in seen or seen.add(k))
                raise ConfigError(
                    f"{path}: key {dup!r} appears twice in one object; rewriting the "
                    f"file would drop one of them, so it was left alone"
                )
            return obj

        kwargs = dict(
            parse_float=keep, parse_int=keep, parse_constant=keep,
            object_pairs_hook=no_duplicates,
        )
    try:
        # Bytes, not read_text: universal newlines would hide a CRLF file. A
        # BOM is read past here and written back by `_dump`.
        text = path.read_bytes().decode("utf-8")
        data = json.loads(text.removeprefix("\ufeff"), **kwargs)
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path}: not valid JSON ({e})") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"{path}: could not be read ({e})") from e
    if not isinstance(data, dict):
        raise ConfigError(
            f"{path}: expected a JSON object at the top level, got {type(data).__name__}"
        )
    return data, text


def _indent_of(text: str | None) -> str | int:
    """The indent the file already uses: its first indented line. Default 2 spaces."""
    if text:
        for line in text.splitlines()[1:]:
            stripped = line.lstrip(" \t")
            if stripped and len(stripped) < len(line):
                return line[: len(line) - len(stripped)]
    return 2


def _dump(data: dict[str, Any], original: str | None, raw_numbers: dict[str, str]) -> str:
    out = json.dumps(data, indent=_indent_of(original), ensure_ascii=False)
    if raw_numbers:
        out = _RAW_TOKEN.sub(lambda m: raw_numbers.get(m.group(1), m.group(0)), out)
    if original is not None and original.startswith("\ufeff"):
        out = "\ufeff" + out
    if original is None or original.endswith("\n"):
        out += "\n"
    if original is not None and "\r\n" in original:
        out = out.replace("\n", "\r\n")
    return out


def _flatten(
    obj: dict[str, Any], prefix: list[str], out: list[tuple[str, Any]]
) -> None:
    for k, v in obj.items():
        if isinstance(v, dict) and v:
            _flatten(v, prefix + [k], out)
        else:
            out.append((join_key(prefix + [k]), v))


class JsonFiles:
    """The file layout one `path` pattern describes."""

    def __init__(self, pattern: str):
        self.pattern = validate_pattern(pattern)
        self.multi = "*" in pattern

    def _fill(self, root: str | Path, locale: str, name: str | None = None) -> Path:
        if not locale or _LOCALE_BAD.search(locale) or not locale.isprintable():
            raise ConfigError(f"locale {locale!r} cannot be used in a file path")
        rel = self.pattern.replace(LOCALE_PLACEHOLDER, locale)
        if name is not None:
            rel = rel.replace("*", name)
        return Path(root) / rel

    def path_for_locale(self, root: str | Path, locale: str) -> Path:
        """The file (or, with a `*`, the folder) for a locale. Used in messages."""
        p = self._fill(root, locale)
        return p.parent if self.multi else p

    def source_present(self, root: str | Path, locale: str) -> bool:
        return bool(self.files(root, locale))

    def files(self, root: str | Path, locale: str) -> list[tuple[str | None, Path]]:
        """(name the `*` matched, path) per file of a locale, sorted. Name is None single-file."""
        if not self.multi:
            p = self._fill(root, locale)
            return [(None, p)] if p.is_file() else []
        file_glob = self._fill(root, locale)
        folder = file_glob.parent
        if not folder.is_dir():
            return []
        head, _, tail = file_glob.name.partition("*")
        found: list[tuple[str | None, Path]] = []
        for f in sorted(folder.iterdir()):
            n = f.name
            if not f.is_file() or n.startswith(".") or len(n) < len(head) + len(tail) + 1:
                continue
            if not (n.startswith(head) and n.endswith(tail)):
                continue
            name = n[len(head) : len(n) - len(tail)]
            if not _name_ok(name):
                print(f"warning: {f}: file name not supported, skipped", file=sys.stderr)
                continue
            found.append((name, f))
        return found

    def _target(self, root: str | Path, locale: str, name: str | None) -> Path | None:
        if not self.multi:
            return self._fill(root, locale)
        if not _name_ok(name):
            return None
        return self._fill(root, locale, name)

    def _server_key(self, name: str | None, flat: str) -> str:
        return flat if name is None else f"{name}#{flat}"

    def _route(self, server_key: str) -> tuple[str | None, str] | None:
        if not self.multi:
            return None, server_key
        name, sep, flat = server_key.partition("#")
        return (name, flat) if sep else None

    # --- push ---------------------------------------------------------------

    def scan_source(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> SourceScan:
        entries: list[SourceEntry] = []
        for name, path in self.files(root, locale):
            data, _ = _load(path)
            flat: list[tuple[str, Any]] = []
            _flatten(data, [], flat)
            left_alone: list[str] = []
            for key, value in flat:
                if not isinstance(value, str):
                    left_alone.append(key)
                    continue
                if not value.strip():
                    continue
                if "" in split_flat_key(key):
                    # An empty key at any level: no i18n library looks one up.
                    left_alone.append(key or '""')
                    continue
                entries.append(SourceEntry(self._server_key(name, key), value, None))
            if left_alone:
                shown = ", ".join(left_alone[:5])
                more = f" and {len(left_alone) - 5} more" if len(left_alone) > 5 else ""
                print(
                    f"note: {path}: left {len(left_alone)} value(s) alone that are not "
                    f"text (arrays, numbers, true/false/null, empty objects): {shown}{more}",
                    file=sys.stderr,
                )
        return SourceScan(entries, [])

    def read_source_entries(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> list[SourceEntry]:
        return self.scan_source(root, locale, include_theme).entries

    # --- pull ---------------------------------------------------------------

    def write_translations(
        self,
        root: str | Path,
        locale: str,
        translations: dict[str, str],
        include_theme: bool = False,
        source_locale: str | None = None,
        approved: bool = True,
    ) -> None:
        """Merge `translations` into the locale's files; write each changed one atomically.

        New keys go where the source file has them, relative to the keys the
        target already holds; nothing already in the target moves.
        """
        by_target: dict[Path, tuple[str | None, dict[str, str]]] = {}
        unroutable = 0
        for server_key, text in translations.items():
            routed = self._route(server_key)
            target = None if routed is None else self._target(root, locale, routed[0])
            if routed is None or target is None:
                unroutable += 1
                continue
            by_target.setdefault(target, (routed[0], {}))[1][routed[1]] = text
        if unroutable:
            print(
                f"warning: {locale}: ignored {unroutable} key(s) that name no file "
                f"matching '{self.pattern}'",
                file=sys.stderr,
            )

        skipped: list[str] = []
        planned: list[tuple[Path, str, str | None]] = []
        # Read and merge every file before writing any, so a corrupt file fails
        # the locale before it has half-written the others.
        for target, (name, items) in by_target.items():
            raw_numbers: dict[str, str] = {}
            data, original = _load(target, raw_numbers)
            before = copy.deepcopy(data)
            order_hint: dict[str, Any] = {}
            if source_locale is not None and source_locale != locale:
                src = self._target(root, source_locale, name)
                if src is not None:
                    order_hint, _ = _load(src)
            for flat, text in items.items():
                if not isinstance(text, str) or not text:
                    skipped.append(flat)
                    continue
                parts = split_flat_key(flat)
                # Push never sends a key with an empty segment; writing one would
                # leave the file holding a key the next push rejects.
                if "" in parts or not _set_path(data, parts, text, order_hint):
                    skipped.append(flat)
            # Untouched files are never rewritten: that is what keeps a file
            # whose arrays or spacing json.dumps would lay out differently
            # byte-identical when nothing in it changed.
            if data == before:
                continue
            planned.append((target, _dump(data, original, raw_numbers), original))
        if skipped:
            shown = ", ".join(sorted(skipped)[:5])
            print(
                f"warning: {locale}: left {len(skipped)} key(s) unwritten: the local file "
                f"holds something other than text there, or the translation was empty "
                f"({shown}). Fix the file, then run pull --full to fetch them again.",
                file=sys.stderr,
            )

        for target, new_text, _ in planned:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = target.parent / f".{target.name}.tmp"
            # Bytes, so the line endings are exactly the ones `_dump` chose.
            tmp_path.write_bytes(new_text.encode("utf-8"))
            os.replace(tmp_path, target)


def _insert_ordered(obj: dict[str, Any], key: str, value: Any, hint: Any) -> None:
    """Add a new `key` to `obj` in place, after the nearest key that precedes it in `hint`."""
    if not isinstance(hint, dict) or key not in hint:
        obj[key] = value
        return
    hint_keys = list(hint)
    before = set(hint_keys[: hint_keys.index(key)])
    items = list(obj.items())
    pos = 0
    for i, (k, _) in enumerate(items):
        if k in before:
            pos = i + 1
    items.insert(pos, (key, value))
    obj.clear()
    obj.update(items)


def _set_path(data: dict[str, Any], parts: list[str], text: str, hint: Any) -> bool:
    """Set the string at `parts`; False (nothing changed) if the file has a non-string there."""
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        sub_hint = hint.get(part) if isinstance(hint, dict) else None
        if child is None and part not in node:
            child = {}
            _insert_ordered(node, part, child, hint)
        elif not isinstance(child, dict):
            return False
        node, hint = child, sub_hint
    last = parts[-1]
    if last in node:
        if not isinstance(node[last], str) or isinstance(node[last], _Raw):
            return False
        node[last] = text
    else:
        _insert_ordered(node, last, text, hint)
    return True
