"""Xcode String Catalogs, `.xcstrings` (taia-ops #595): reader and writer.

One JSON file holds every language: `path` is that file (`Localizable.xcstrings`) and never
contains `{locale}` or `{qualifier}`. The catalog's `sourceLanguage` must be the configured
source locale, else push and pull refuse (nothing is guessed). Pull never writes the source
language.

The server key is the key of the catalog's `strings` object. Its source text is
`localizations.<source>.stringUnit.value`, or the key itself when the catalog has no source
localization (Xcode's normal case: the key is the text). A `comment` goes to Taia as context.
A `variations.plural` in the source is pushed as one plural key with a form per category.
These are left alone on push and on pull, and counted in one note on stderr: strings with
`shouldTranslate: false`, `extractionState: "stale"` (no longer in the code, Xcode keeps them;
`include_stale` handles them like any other string, and push warns about the ones it skipped),
device variations, substitutions (`%#@name@`, or a `substitutions` object), and a plural
with no `other` form.

The file is read losslessly: UTF-8 (a BOM is kept), a duplicate key anywhere is refused, an
invalid file is refused with its line, and numbers are kept as written. It is written back in
Xcode's own layout: 2-space indent, `"key" : value`, members in the order held, an empty object
as `{`, a blank line, `}`, non-ASCII text raw, and `/` escaped as `\\/` only if the file being
written already escaped it. The trailing newline and the BOM stay as they were. A file that is
not byte-for-byte what that layout would produce is still written, but only when something
changed, and then with one note: the diff is larger than the changed values (Xcode rewrites it
the same way on save). A pull that changes nothing never writes.

Pull touches only `strings.<key>.localizations.<locale>`. Every other locale, including ones
Taia does not pull, stays as it is, and so does every other key of the string. A key the file
lacks is not added (the note counts them). A translation is `state: "translated"` when
approved and `"needs_review"` for `pull --preview`; a preview never downgrades a `translated`
unit that already holds the same value. A new localization (or a new `localizations`) goes in
its sorted place when the keys around it are sorted, else at the end. A plural becomes exactly
the categories Taia sent, sorted, and a plural for a singular source (or the reverse) is left
alone, as is a localization that already has `variations` where a singular is expected.

A translation whose printf placeholders (`%@`, `%1$@`, `%d`, `%lld`, `%.2f`, ...) differ from
the source's, as a multiset, is refused: it is not written and the key is named on stderr.
`%%` is not a placeholder. A plural form other than `other` is compared with the source form
of the same category, else with `other`, and may drop placeholders ("one file" for "%lld
files") but never add one.
"""

from __future__ import annotations

import bisect
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from ..errors import ConfigError
from .android_files import CLDR_ORDER
from .code_json import SourceEntry, SourceScan
from .ios_strings import placeholders, write_atomic
from .po_files import held_warning

DEFAULT_PATH = "Localizable.xcstrings"
_BOM = b"\xef\xbb\xbf"
# A `\/` that is an escape: preceded by an even number of backslashes (`\\/` is not one).
_REAL_SLASH = re.compile(r"(?<!\\)(?:\\\\)*\\/")

# Why a string is left alone, in the order the note lists them.
_REASONS = {
    "no_translate": "marked shouldTranslate false",
    "stale": "stale (Xcode found no use in the code)",
    "device": "with device variations",
    "substitution": "with substitutions",
    "plural_no_other": 'plural without an "other" form',
    "unsupported": "in a shape taia-strings does not read",
    "plural_for_singular": "sent as a plural for a singular source",
    "singular_for_plural": "sent as a singular for a plural source",
    "has_variations": "whose localization already has variations",
    "has_substitutions": "whose localization already has substitutions",
    "empty": "with an empty source text or translation",
}


def validate_pattern(pattern: str) -> str:
    """Check a `path` from the config; return it unchanged, or raise."""
    example = DEFAULT_PATH
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError(f"path must be a non-empty string such as {example!r}")
    p = PurePosixPath(pattern)
    if p.is_absolute() or ".." in p.parts or "\\" in pattern:
        raise ConfigError(
            f"path {pattern!r} must be relative to --dir, use '/' and never '..'"
        )
    if "{locale}" in pattern or "{qualifier}" in pattern:
        raise ConfigError(
            f"path {pattern!r}: format 'xcstrings' keeps every language in one file, so the "
            f"path names that file and has no {{locale}} or {{qualifier}}; write {example!r}"
        )
    if "*" in pattern:
        raise ConfigError(f"path {pattern!r}: format 'xcstrings' reads one file, no '*'")
    if not pattern.endswith(".xcstrings"):
        raise ConfigError(f"path {pattern!r} must end in .xcstrings")
    return pattern


# --- reading the file ---------------------------------------------------------


class _Num:
    """A JSON number (or NaN/Infinity) kept as its source token, so it is written back as is."""

    __slots__ = ("token",)

    def __init__(self, token: str):
        self.token = token

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Num) and other.token == self.token

    def __hash__(self) -> int:
        return hash(self.token)


@dataclass
class Doc:
    path: Path | str
    data: dict[str, Any]
    bom: bool
    newline: bool  # the file ends with a line break
    slash: bool  # the file escapes `/` as `\/`
    canonical: bool  # writing it back unchanged gives the same bytes

    @property
    def strings(self) -> dict[str, Any]:
        return self.data["strings"]

    @property
    def source(self) -> str:
        return self.data["sourceLanguage"]

    def encode(self) -> bytes:
        text = dumps(self.data, self.slash) + ("\n" if self.newline else "")
        return (_BOM if self.bom else b"") + text.encode("utf-8")


def parse(data: bytes, path: Path | str) -> Doc:
    bom = data.startswith(_BOM)
    try:
        text = (data[len(_BOM) :] if bom else data).decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path}: not valid UTF-8 text ({e.reason})") from None

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in items:
            if k in out:
                raise ConfigError(f"{path}: the key {k!r} appears twice in one object")
            out[k] = v
        return out

    try:
        root = json.loads(
            text, object_pairs_hook=pairs, parse_int=_Num, parse_float=_Num, parse_constant=_Num
        )
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path}: line {e.lineno}: not valid JSON ({e.msg})") from None
    except RecursionError:
        raise ConfigError(f"{path}: nested too deeply to read") from None
    if not isinstance(root, dict):
        raise ConfigError(f"{path}: not a string catalog: the top level is not an object")
    if not isinstance(root.get("sourceLanguage"), str):
        raise ConfigError(f"{path}: not a string catalog: no `sourceLanguage`")
    if not isinstance(root.get("strings"), dict):
        raise ConfigError(f"{path}: not a string catalog: no `strings` object")
    newline = text.endswith("\n")
    slash = bool(_REAL_SLASH.search(text))
    canonical = dumps(root, slash) + ("\n" if newline else "") == text
    return Doc(path, root, bom, newline, slash, canonical)


def load(path: Path) -> Doc:
    return parse(path.read_bytes(), path)


# --- writing in Xcode's layout ------------------------------------------------

_ESCAPES = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b",
            "\f": "\\f"}


def _string(text: str, slash: bool) -> str:
    out = ['"']
    for c in text:
        if c in _ESCAPES:
            out.append(_ESCAPES[c])
        elif c == "/" and slash:
            out.append("\\/")
        elif c < " " or "\ud800" <= c <= "\udfff":
            out.append(f"\\u{ord(c):04x}")
        else:
            out.append(c)
    out.append('"')
    return "".join(out)


def dumps(node: Any, slash: bool, depth: int = 0) -> str:
    """`node` as Xcode writes JSON: `"key" : value`, and a blank line inside an empty object."""
    pad = "  " * depth
    if isinstance(node, dict):
        if not node:
            return "{\n\n" + pad + "}"
        body = ",\n".join(
            f"{pad}  {_string(k, slash)} : {dumps(v, slash, depth + 1)}" for k, v in node.items()
        )
        return "{\n" + body + "\n" + pad + "}"
    if isinstance(node, list):
        if not node:
            return "[\n\n" + pad + "]"
        return "[\n" + ",\n".join(f"{pad}  {dumps(v, slash, depth + 1)}" for v in node) + (
            "\n" + pad + "]"
        )
    if isinstance(node, str):
        return _string(node, slash)
    if node is True:
        return "true"
    if node is False:
        return "false"
    if node is None:
        return "null"
    return node.token if isinstance(node, _Num) else str(node)


# --- reading a string ---------------------------------------------------------


class _Info(NamedTuple):
    """What the source side of one catalog string comes to."""

    reason: str | None  # a key of _REASONS: why the string is left alone
    text: str = ""
    forms: dict[str, str] | None = None  # a plural: category -> source text
    context: str | None = None


def _unit_value(node: Any) -> str | None:
    unit = node.get("stringUnit") if isinstance(node, dict) else None
    value = unit.get("value") if isinstance(unit, dict) else None
    return value if isinstance(value, str) else None


def _classify(key: str, node: Any, source: str, include_stale: bool = False) -> _Info:
    if not isinstance(node, dict):
        return _Info("unsupported")
    if node.get("shouldTranslate") is False:
        return _Info("no_translate")
    if node.get("extractionState") == "stale" and not include_stale:
        return _Info("stale")
    comment = node.get("comment")
    context = comment if isinstance(comment, str) and comment else None
    locs = node.get("localizations")
    if locs is not None and not isinstance(locs, dict):
        return _Info("unsupported")
    src = locs.get(source) if locs else None
    forms: dict[str, str] | None = None
    if src is None:
        text = key
    elif not isinstance(src, dict):
        return _Info("unsupported")
    elif "substitutions" in src:
        return _Info("substitution")
    elif "variations" in src:
        var = src["variations"]
        if not isinstance(var, dict):
            return _Info("unsupported")
        if "device" in var:
            return _Info("device")
        plural = var.get("plural")
        if not isinstance(plural, dict) or not plural:
            return _Info("unsupported")
        forms = {}
        for cat, form in plural.items():
            value = _unit_value(form)
            if cat not in CLDR_ORDER or value is None:
                return _Info("unsupported")
            forms[cat] = value
        if any("%#@" in v for v in forms.values()):
            return _Info("substitution")
        if "other" not in forms:
            return _Info("plural_no_other")
        text = forms["other"]
    else:
        value = _unit_value(src)
        if value is None:
            return _Info("unsupported")
        text = value
    if forms is None and "%#@" in text:
        return _Info("substitution")
    if not text.strip():
        return _Info("empty")
    return _Info(None, text, forms, context)


def _drift(source: str, translation: str, may_drop: bool = False) -> str | None:
    want, got = placeholders(source), placeholders(translation)
    problems = [] if may_drop else [f"missing {p}" for p in sorted((want - got).elements())]
    problems += [f"extra {p}" for p in sorted((got - want).elements())]
    return ", ".join(problems) or None


def _shown(keys: list[str], limit: int = 5) -> str:
    text = ", ".join(repr(k) for k in sorted(keys)[:limit])
    return text + (f" and {len(keys) - limit} more" if len(keys) > limit else "")


def _counts(counter: Counter[str]) -> str:
    return ", ".join(f"{counter[r]} {_REASONS[r]}" for r in _REASONS if counter[r])


# --- editing ------------------------------------------------------------------


def _insert(node: dict[str, Any], key: str, value: Any) -> None:
    """Add `key` at its sorted place if the existing keys are sorted, else at the end."""
    keys = list(node)
    items = list(node.items())
    items.insert(bisect.bisect(keys, key) if keys == sorted(keys) else len(items), (key, value))
    node.clear()
    node.update(items)


def _unit(state: str, value: str) -> dict[str, Any]:
    return {"state": state, "value": value}


def _same_unit(unit: Any, state: str, value: str) -> bool:
    """Whether a stringUnit already is `value`, so writing it would only touch the state."""
    if not isinstance(unit, dict) or unit.get("value") != value:
        return False
    cur = unit.get("state")
    return cur == state or (state == "needs_review" and cur == "translated")


def _set_unit(loc: dict[str, Any], state: str, value: str) -> bool:
    """Put `value` in the localization's stringUnit, in place. False if nothing changed."""
    unit = loc.get("stringUnit")
    if unit is None:
        _insert(loc, "stringUnit", _unit(state, value))
        return True
    if _same_unit(unit, state, value):
        return False
    if "state" in unit:
        unit["state"] = state
    else:
        items = {"state": state, **unit}
        unit.clear()
        unit.update(items)
    unit["value"] = value
    return True


class XcStrings:
    """The one catalog file a `path` names."""

    def __init__(self, pattern: str, source_locale: str = "en", include_stale: bool = False):
        self.pattern = validate_pattern(pattern)
        self.source_locale = source_locale
        self.include_stale = include_stale

    @staticmethod
    def _norm(locale: str) -> str:
        return locale.replace("_", "-").lower()

    def path_for_locale(self, root: str | Path, locale: str) -> Path:
        """The catalog: the same file for every locale."""
        bad = not isinstance(locale, str) or not locale
        if bad or "/" in locale or "\\" in locale or ".." in locale:
            raise ConfigError(f"locale {locale!r} cannot be used as a folder name")
        return Path(root) / self.pattern

    def source_present(self, root: str | Path, locale: str) -> bool:
        return self.path_for_locale(root, locale).is_file()

    def _check_source(self, doc: Doc, source_locale: str) -> None:
        if self._norm(doc.source) != self._norm(source_locale):
            raise ConfigError(
                f"{doc.path}: the catalog's sourceLanguage is {doc.source!r} but the source "
                f"locale is {source_locale!r}; set `source_locale` to {doc.source!r} or fix the "
                f"catalog"
            )

    # --- push -----------------------------------------------------------------

    def scan_source(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> SourceScan:
        path = self.path_for_locale(root, locale)
        if not path.is_file():
            return SourceScan([], [])
        doc = load(path)
        self._check_source(doc, locale)
        entries: list[SourceEntry] = []
        left: Counter[str] = Counter()
        stale: list[str] = []
        for key, node in doc.strings.items():
            info = _classify(key, node, doc.source, self.include_stale)
            if info.reason == "empty":
                continue
            if info.reason == "stale":
                # Name it only if --include-stale would really push it.
                again = _classify(key, node, doc.source, True)
                if again.reason is None:
                    stale.append(key)
                elif again.reason != "empty":
                    left[again.reason] += 1
                continue
            if info.reason:
                left[info.reason] += 1
                continue
            entries.append(SourceEntry(key, info.text, info.context, forms=info.forms))
        if left:
            print(
                f"note: {path}: left {sum(left.values())} string(s) out: {_counts(left)}",
                file=sys.stderr,
            )
        if stale:
            # Stale is Xcode's guess that the code no longer uses the key. A key built at
            # run time looks the same, and would never be translated.
            print(
                f"warning: {path}: skipped {len(stale)} string(s) Xcode marks stale: "
                f"{_shown(stale)}. A key built in code can look stale to Xcode; if any of "
                f"these are still in use, pass --include-stale to push them.",
                file=sys.stderr,
            )
        return SourceScan(entries, [], stale)

    def read_source_entries(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> list[SourceEntry]:
        return self.scan_source(root, locale, include_theme).entries

    # --- pull -----------------------------------------------------------------

    def write_translations(
        self,
        root: str | Path,
        locale: str,
        translations: dict[str, str],
        include_theme: bool = False,
        source_locale: str | None = None,
        approved: bool = True,
        plurals: dict[str, dict[str, str]] | None = None,
        language: str | None = None,
    ) -> list[str]:
        """Set the `<locale>` localization of each translated string; write only on a change.
        A plural that has a form the export lacks is left as it is, with a warning:
        replacing the set would delete a translated form. Returns those keys, so pull does
        not count them as written."""
        plurals = plurals or {}
        path = self.path_for_locale(root, locale)
        source_locale = source_locale or self.source_locale
        if self._norm(locale) in (self._norm(self.source_locale), self._norm(source_locale)):
            print(
                f"warning: {locale} is the source locale; nothing written to {path}",
                file=sys.stderr,
            )
            return []
        if not path.is_file():
            print(
                f"warning: {locale}: no catalog ({path}) to write into; nothing written",
                file=sys.stderr,
            )
            return []
        doc = load(path)
        self._check_source(doc, source_locale)
        if self._norm(locale) == self._norm(doc.source):
            print(
                f"warning: {locale} is the catalog's sourceLanguage; nothing written to {path}",
                file=sys.stderr,
            )
            return []

        state = "translated" if approved else "needs_review"
        missing: list[str] = []
        left: Counter[str] = Counter()
        refused: list[tuple[str, str]] = []
        held: list[tuple[str, list[str]]] = []  # plural, its on-disk forms the export lacks
        changed = 0
        # The spelling the catalog already uses for this locale, found across every string
        # once, so a key with no localization yet is written the same way.
        spellings = {
            k
            for node in doc.strings.values()
            if isinstance(node, dict) and isinstance(node.get("localizations"), dict)
            for k in node["localizations"]
            if self._norm(k) == self._norm(locale)
        }
        if len(spellings) > 1:
            first, second = sorted(spellings)[:2]
            raise ConfigError(
                f"{path}: the localizations {first!r} and {second!r} are both {locale!r}; "
                f"use one spelling before pulling"
            )
        locale = next(iter(spellings), locale)
        counted: set[str] = set()  # a key sent as both singular and plural is counted once

        def leave(key: str, reason: str) -> None:
            if key not in counted:
                counted.add(key)
                left[reason] += 1

        def target(key: str) -> tuple[dict[str, Any], _Info] | None:
            node = doc.strings.get(key)
            if node is None:
                if key not in missing:
                    missing.append(key)
                return None
            info = _classify(key, node, doc.source, self.include_stale)
            if info.reason and info.reason != "empty":
                leave(key, info.reason)
                return None
            if info.reason:
                leave(key, "empty")
                return None
            return node, info

        def localizations(node: dict[str, Any]) -> dict[str, Any] | None:
            locs = node.get("localizations")
            if locs is None:
                locs = {}
                _insert(node, "localizations", locs)
            return locs if isinstance(locs, dict) else None

        for key, text in translations.items():
            found = target(key)
            if found is None:
                continue
            node, info = found
            if info.forms is not None:
                leave(key, "singular_for_plural")
                continue
            if not isinstance(text, str) or not text.strip():
                leave(key, "empty")
                continue
            why = _drift(info.text, text)
            if why:
                refused.append((key, why))
                continue
            locs = localizations(node)
            assert locs is not None  # `target` already refused a malformed one
            cur = locs.get(locale)
            if cur is None:
                _insert(locs, locale, {"stringUnit": _unit(state, text)})
                changed += 1
            elif isinstance(cur, dict) and "substitutions" in cur:
                leave(key, "has_substitutions")
            elif not isinstance(cur, dict) or "variations" in cur:
                leave(key, "has_variations" if isinstance(cur, dict) else "unsupported")
            elif not isinstance(cur.get("stringUnit", {}), dict):
                leave(key, "unsupported")
            elif _set_unit(cur, state, text):
                changed += 1

        for key, forms in plurals.items():
            found = target(key)
            if found is None:
                continue
            node, info = found
            if info.forms is None:
                leave(key, "plural_for_singular")
                continue
            if (
                not isinstance(forms, dict)
                or "other" not in forms
                or any(
                    c not in CLDR_ORDER or not isinstance(t, str) or not t.strip()
                    for c, t in forms.items()
                )
            ):
                leave(key, "empty")
                continue
            bad = None
            for cat, text in forms.items():
                ref = info.forms.get(cat, info.forms["other"])
                why = _drift(ref, text, may_drop=cat != "other")
                if why:
                    bad = f"{cat}: {why}"
                    break
            if bad:
                refused.append((key, bad))
                continue
            locs = localizations(node)
            assert locs is not None
            cur = locs.get(locale)
            if cur is None:
                new = {c: {"stringUnit": _unit(state, forms[c])} for c in sorted(forms)}
                _insert(locs, locale, {"variations": {"plural": new}})
                changed += 1
                continue
            if isinstance(cur, dict) and "substitutions" in cur:
                leave(key, "has_substitutions")
                continue
            var = cur.get("variations") if isinstance(cur, dict) else None
            if not isinstance(cur, dict) or "stringUnit" in cur or (
                var is not None and (not isinstance(var, dict) or "device" in var)
            ):
                leave(key, "has_variations" if var is not None else "unsupported")
                continue
            old = var.get("plural") if var is not None else None
            if old is not None and not isinstance(old, dict):
                leave(key, "unsupported")
                continue
            old = old or {}
            extra = [c for c in CLDR_ORDER if c in old and c not in forms]
            if extra:
                # Apple may use any category (`zero`) in any language, so any extra form holds.
                held.append((key, extra))
                continue
            new = {}
            for c in sorted(forms):
                unit = old.get(c, {}).get("stringUnit") if isinstance(old.get(c), dict) else None
                new[c] = (
                    old[c] if _same_unit(unit, state, forms[c])
                    else {"stringUnit": _unit(state, forms[c])}
                )
            if new == old:
                continue
            if var is None:
                _insert(cur, "variations", {"plural": new})
            else:
                var["plural"] = new
            changed += 1

        if missing:
            print(
                f"note: {locale}: {len(missing)} key(s) from Taia are not in {path} and were "
                f"not added ({_shown(missing)})",
                file=sys.stderr,
            )
        if left:
            print(f"note: {locale}: left alone: {_counts(left)}", file=sys.stderr)
        if left["stale"]:
            print(
                f"note: {locale}: {left['stale']} stale string(s) were skipped; pass "
                f"--include-stale to write them. Taia won't send these again in a normal "
                f"pull, so run `pull --full --include-stale` once.",
                file=sys.stderr,
            )
        for key, extra in held[:5]:
            print(held_warning(locale, language or locale, key, extra), file=sys.stderr)
        if len(held) > 5:
            print(f"warning: {locale}: and {len(held) - 5} more plural(s) left untouched",
                  file=sys.stderr)
        if refused:
            shown = ", ".join(f"{k!r} ({why})" for k, why in refused[:5])
            more = f" and {len(refused) - 5} more" if len(refused) > 5 else ""
            print(
                f"warning: {locale}: refused {len(refused)} translation(s) that drop or add "
                f"a placeholder: {shown}{more}",
                file=sys.stderr,
            )
        if not changed:
            return [k for k, _ in held]
        if not doc.canonical:
            print(
                f"note: {path}: was not in Xcode's own layout, so the diff is larger than the "
                f"changed values; Xcode rewrites it the same way on save",
                file=sys.stderr,
            )
        write_atomic(path, doc.encode())
        return [k for k, _ in held]
