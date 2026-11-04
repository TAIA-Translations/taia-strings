"""Gettext PO files (Django, WordPress, most Python and PHP apps): reader and writer.

One file per locale, found by a `path` pattern with `{locale}`
(`locale/{locale}/LC_MESSAGES/django.po`, `languages/plugin-{locale}.po`).

The source text is always `msgid`, never the source file's `msgstr`: in gettext
the msgid *is* the source-language string, and a source-locale PO usually has
every msgstr empty. The server key is `msgid`, or `msgctxt` + U+0004 + `msgid`
when the entry has a context, which is gettext's own convention (it is how a
compiled `.mo` file keys them too). `#.` extracted comments (the developer's
`# Translators:` notes) go to Taia as context, with the msgctxt when there is one.

Left alone, never pushed and never rewritten: the header (`msgid ""`) and obsolete
entries (`#~`).

Plurals (taia-ops #593). An entry with `msgid_plural` is pushed as one plural key with
the forms `{"one": msgid, "other": msgid_plural}` (same key as a singular entry: msgctxt +
U+0004 + msgid). An entry where either is blank is not pushed.

On pull the server sends, per plural key, a text for each CLDR category of the target
language, while a PO file numbers its forms `msgstr[0]`..`msgstr[N-1]` by the expression
in its `Plural-Forms:` header. `GETTEXT_PLURALS` maps a base language (`pt-BR` is `pt`,
`sr-Latn` is `sr`) to GNU gettext's `nplurals`, its expression and the CLDR category each
index stands for (Polish has 3 gettext forms for 4 CLDR categories, and the table says which).
The index map for one file is built from the `nplurals` in that file's header:

- the language is in the table, the header's `nplurals` equals the table's and its `plural=`
  expression gives the same index as the table's for every n from 0 to 1000 and a few large
  ones: index i gets the table's category i. `nplurals` alone is not enough, because it does
  not say which form is which (Latvian: one/other/zero in classic gettext, zero/one/other in
  a CLDR-faithful file). The expression is customer input and is read by a small parser of
  the C subset gettext uses (`n`, integers, `?:`, `||`, `&&`, comparisons, `+ - * / %`, `!`),
  never eval; one it cannot read, or one over 500 characters, counts as different. A language
  may have alternative rules (`ALTERNATIVE_PLURALS`: Latvian in CLDR order); the table row is
  the one written into a new file;
- the language is not in the table: only a one-form file, or a two-form file whose server
  categories are one/other and whose expression gives n=1 index 0 (and no index beyond 1),
  is accepted. With three or more forms the order cannot be known without CLDR rules, so it
  is refused;
- a file created in this pull for a language outside the table still has the source's
  Plural-Forms, so its plural entries are refused;
- anything else (no `Plural-Forms:` or a POT placeholder, a different `nplurals`, a different
  or unreadable expression, a category the map needs that Taia did not send) is refused: the
  entry is left untouched and named in one warning per file, with the header to set.
  Guessing which form is which would put a wrong sentence in front of users, and msgfmt cannot tell.

Pull never rewrites a file from server state. It reads the locale's file, sets
`msgstr` on the entries Taia has a translation for and writes the file back only
if something changed. Every entry it did not change stays byte-identical, so do
comments, flags, references and order. A plural entry gets `msgstr[0..N-1]` (indexes
beyond N are removed). An entry marked `#, fuzzy` is overwritten
only by an approved translation (a plain pull, never `--preview`), and then
loses the fuzzy flag and its `#|` previous-msgid lines, as msgmerge would.
A plural key that is absent from an export (not ready, or a delta that skipped it) is
never touched: only the keys an export carries are written.
A key the target file lacks is added from the source file, after the nearest
entry that precedes it there. A missing target file is created from the source
file (a POT works: set `source_path`) with `Language:` set in the header and, when the
language is in `GETTEXT_PLURALS`, `Plural-Forms:` set to the table's rule (else the
source's line is dropped, because it is for another language and plural pulls are refused
until the file has its own); entries Taia has no translation for get an empty msgstr.

Files must be UTF-8 (a POT's `charset=CHARSET` placeholder counts as UTF-8).
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath

from ..errors import ConfigError
from .code_json import SourceEntry, SourceScan
from .json_files import LOCALE_PLACEHOLDER

DEFAULT_PATH = "{locale}.po"
CONTEXT_SEPARATOR = "\x04"
# A locale lands in a path, so it may not carry path syntax or pattern syntax.
_LOCALE_BAD = re.compile(r"[/\\*{}]|^\.|\.\.")
_KEYWORD = re.compile(r'^(msgctxt|msgid_plural|msgid|msgstr(?:\[(\d+)\])?)[ \t]+(".*)$')
_CHARSET = re.compile(r"charset=([^\s;]+)", re.IGNORECASE)
_SIMPLE_ESCAPES = {
    "n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v",
    "\\": "\\", '"': '"', "'": "'", "?": "?",
}
_ESCAPE_OUT = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r",
               "\a": "\\a", "\b": "\\b", "\f": "\\f", "\v": "\\v"}


CLDR_ORDER = ("zero", "one", "two", "few", "many", "other")
_RU = "(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2)"
_GERMANIC = (2, "(n != 1)", ("one", "other"))
_NONE = (1, "0", ("other",))

# Base language -> (nplurals, plural expression, CLDR category of each msgstr index), from GNU
# gettext's list of plural forms. A language not listed here is not guessed: pull then trusts
# the file's own header (see the module docstring). Left out on purpose because the common
# files disagree with Unicode or with each other: Hebrew (gettext has 2 to 4 forms).
# Every row was compared with CLDR for n = 0..2000 and 10**6, 2*10**6. The known differences are
# the standard gettext rules' own: `ro` (n%100 == 1 is `few` in gettext, `other` in CLDR), `pt`
# (n == 0 is `other` in European Portuguese) and the classic Latvian and Irish alternatives.
GETTEXT_PLURALS: dict[str, tuple[int, str, tuple[str, ...]]] = {
    **dict.fromkeys(("ja", "zh", "ko", "vi", "th", "id", "ms"), _NONE),
    **dict.fromkeys(
        ("en", "de", "nl", "sv", "da", "nb", "nn", "no", "fi", "et", "hu", "el", "it", "es",
         "pt", "ca", "tr", "bg", "eu", "gl", "af", "sq"),
        _GERMANIC,
    ),
    "fr": (2, "(n > 1)", ("one", "other")),
    "sl": (4, "(n%100==1 ? 0 : n%100==2 ? 1 : n%100==3 || n%100==4 ? 2 : 3)",
           ("one", "two", "few", "other")),
    "pl": (3, "(n==1 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2)",
           ("one", "few", "many")),
    **dict.fromkeys(("ru", "uk", "be"), (3, _RU, ("one", "few", "many"))),
    **dict.fromkeys(("hr", "sr", "bs"), (3, _RU, ("one", "few", "other"))),
    **dict.fromkeys(("cs", "sk"), (3, "(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2",
                                   ("one", "few", "other"))),
    "lt": (3, "(n%10==1 && n%100!=11 ? 0 : n%10>=2 && (n%100<10 || n%100>=20) ? 1 : 2)",
           ("one", "few", "other")),
    "lv": (3, "(n%10==0 || (n%100>=11 && n%100<=19) ? 0 : n%10==1 && n%100!=11 ? 1 : 2)",
           ("zero", "one", "other")),
    "ro": (3, "(n==1 ? 0 : (n==0 || (n%100 > 0 && n%100 < 20)) ? 1 : 2)",
           ("one", "few", "other")),
    "ar": (6, "(n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : n%100>=11 ? 4 : 5)",
           ("zero", "one", "two", "few", "many", "other")),
    "ga": (5, "(n==1 ? 0 : n==2 ? 1 : (n>2 && n<7) ? 2 : (n>6 && n<11) ? 3 : 4)",
           ("one", "two", "few", "many", "other")),
    # Verified against CLDR (Babel) for n = 0..2000 and 10**6, 2*10**6. Icelandic's `one` is
    # n%10==1 && n%100!=11; Macedonian's the same; the others' `one` is 0 and 1.
    "is": (2, "(n%10!=1 || n%100==11)", ("one", "other")),
    "mk": (2, "(n%10==1 && n%100!=11 ? 0 : 1)", ("one", "other")),
    **dict.fromkeys(("hi", "bn", "fa", "gu", "kn", "am", "zu", "hy"),
                    (2, "(n > 1)", ("one", "other"))),
    # Brazilian Portuguese counts 0 as singular, unlike European Portuguese (`pt`).
    "pt-br": (2, "(n > 1)", ("one", "other")),
}
_PLURAL_FORMS_FIELD = re.compile(r"^\s*plural-forms\s*:(.*)$", re.IGNORECASE)
_NPLURALS = re.compile(r"nplurals\s*=\s*(\d+)", re.IGNORECASE)
_PLURAL_EXPR = re.compile(r"(?<![A-Za-z])plural\s*=([^;]*)", re.IGNORECASE)


# Further accepted rules for a language, when a file may legitimately order its forms another
# way. The table row stays the one written into a new file's header.
ALTERNATIVE_PLURALS: dict[str, list[tuple[int, str, tuple[str, ...]]]] = {
    # Classic gettext Latvian (its `zero` is only n == 0; the table row is CLDR's).
    "lv": [(3, "(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2)", ("one", "other", "zero"))],
    # Classic gettext Irish, where n < 7 also takes 0.
    "ga": [(5, "(n==1 ? 0 : n==2 ? 1 : n<7 ? 2 : n<11 ? 3 : 4)",
            ("one", "two", "few", "many", "other"))],
}


def plural_rules(language: str) -> list[tuple[int, str, tuple[str, ...]]]:
    """Every accepted rule for a language: the table row first, then any alternatives."""
    rule = plural_rule(language)
    if rule is None:
        return []
    tag = language.strip().lower().replace("_", "-")
    base = re.split(r"[-_]", tag)[0]
    return [rule, *ALTERNATIVE_PLURALS.get(tag, ALTERNATIVE_PLURALS.get(base, []))]


def plural_rule(language: str) -> tuple[int, str, tuple[str, ...]] | None:
    """The `GETTEXT_PLURALS` row for a locale or language tag, or None if it has none."""
    tag = language.strip().lower().replace("_", "-")
    return GETTEXT_PLURALS.get(tag) or GETTEXT_PLURALS.get(re.split(r"[-_]", tag)[0])


def held_warning(locale: str, language: str, key: str, extra: list[str]) -> str:
    """The warning for a plural left untouched because the file has forms Taia did not send."""
    forms = ", ".join(f"`{q}`" for q in extra)
    return (
        f"warning: {locale}: left {key!r} untouched: the file has {forms}, which Taia "
        f"doesn't send for {language}. Remove {'that item' if len(extra) == 1 else 'those items'} "
        f"if you don't need {'it' if len(extra) == 1 else 'them'}, then run pull --full."
    )


# CLDR cardinal plural categories per language, from Babel 2.16.0 (CLDR 45, the version
# taia-cat pins): `Locale.parse(tag).plural_form` keys plus `other`. This is what Android's ICU
# uses at runtime, unlike the gettext rows above (which fold `many` into `other`). The same table
# is in js/src/formats/po_files.js; keep them identical. A language not listed has no entry.
CLDR_CATEGORIES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("id", "ja", "km", "ko", "lo", "ms", "my", "th", "vi", "zh",), ("other",)),
    **dict.fromkeys((
        "af", "am", "az", "bg", "bn", "da", "de", "el", "en", "et", "eu", "fa", "fi", "fil",
        "gl", "gu", "hi", "hu", "hy", "is", "ka", "kk", "kn", "lb", "mk", "ml", "mn", "mr",
        "nb", "ne", "nl", "nn", "no", "si", "sq", "sv", "sw", "ta", "te", "tr", "ur", "uz", "zu",
    ), ("one", "other")),
    **dict.fromkeys(("ca", "es", "fr", "it", "pt", "pt-br", "pt-pt",), ("one", "many", "other")),
    **dict.fromkeys(("sl",), ("one", "two", "few", "other")),
    **dict.fromkeys(("be", "cs", "lt", "pl", "ru", "sk", "uk",), ("one", "few", "many", "other")),
    **dict.fromkeys(("bs", "hr", "ro", "sr",), ("one", "few", "other")),
    **dict.fromkeys(("lv",), ("zero", "one", "other")),
    **dict.fromkeys(("ar", "cy",), ("zero", "one", "two", "few", "many", "other")),
    **dict.fromkeys(("ga", "mt",), ("one", "two", "few", "many", "other")),
    **dict.fromkeys(("he",), ("one", "two", "other")),
}


def used_plural_categories(locale: str, language: str | None) -> frozenset[str] | None:
    """The CLDR cardinal categories the language uses at runtime, or None when the table
    above does not list it (the caller then treats every on-disk form as used)."""
    tag = rule_tag(locale, language).strip().lower().replace("_", "-")
    cats = CLDR_CATEGORIES.get(tag) or CLDR_CATEGORIES.get(re.split(r"[-_]", tag)[0])
    return frozenset(cats) if cats else None


def rule_tag(locale: str, language: str | None) -> str:
    """The tag whose rule applies: the locale if the table knows it (`pt-BR` finds the `pt-br`
    row even when `locale_map` sends it to the Taia language `pt`), else the Taia language.
    One exception: a bare locale that the Taia language refines takes the language's own row,
    so `pt` mapped to `pt-BR` gets `pt-br`. A region-tagged locale such as `pt-PT` keeps its
    own base row, whatever language it maps to."""
    norm_locale = locale.strip().lower().replace("_", "-")
    if norm_locale in GETTEXT_PLURALS:
        norm_language = (language or "").strip().lower().replace("_", "-")
        if (
            "-" not in norm_locale
            and norm_language in GETTEXT_PLURALS
            and norm_language.split("-")[0] == norm_locale
        ):
            return language or locale
        return locale
    return locale if plural_rule(locale) is not None else (language or locale)


def plural_forms_header(rule: tuple[int, str, tuple[str, ...]]) -> str:
    return f"nplurals={rule[0]}; plural={rule[1]};"


def _plural_forms_field(po: PoFile) -> str | None:
    for entry in po.entries():
        if entry.is_header:
            for line in (entry.msgstr or "").split("\n"):
                m = _PLURAL_FORMS_FIELD.match(line)
                if m:
                    return m.group(1)
            return None
    return None


def header_nplurals(po: PoFile) -> int | None:
    """`nplurals` from the file's `Plural-Forms:` header; None if absent or a POT placeholder."""
    field = _plural_forms_field(po)
    n = _NPLURALS.search(field) if field is not None else None
    return int(n.group(1)) if n else None


def header_plural_expr(po: PoFile) -> str | None:
    """The `plural=` expression of the header's `Plural-Forms:`, or None if there is none."""
    field = _plural_forms_field(po)
    m = _PLURAL_EXPR.search(field) if field is not None else None
    return m.group(1).strip() if m else None


# --- gettext plural expressions -------------------------------------------------------------
#
# The header's expression comes from a customer's file, so it is parsed here by a small
# recursive-descent parser and evaluated on its own tree: never eval or exec. Anything the C
# subset below does not cover is an error, and pull then refuses the entry.

MAX_EXPR_LENGTH = 500
_MAX_EXPR_DEPTH = 40
_EXPR_TOKEN = re.compile(
    r"\s*(?:(?P<num>\d+)|(?P<op>\|\||&&|==|!=|<=|>=|[-+*/%<>!?:()])|(?P<n>n)(?![A-Za-z0-9_]))"
)
# Every n the table's expression and the file's must agree on.
_CHECKED_N = (*range(1001), 10**6, 10**6 + 1, 2 * 10**6)


class PluralExpressionError(ValueError):
    """The text is not a gettext plural expression this module can evaluate."""


def _tokenize(text: str) -> list[tuple[str, str]]:
    if len(text) > MAX_EXPR_LENGTH:
        raise PluralExpressionError(f"longer than {MAX_EXPR_LENGTH} characters")
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        if not text[pos:].strip():
            break
        m = _EXPR_TOKEN.match(text, pos)
        if not m:
            raise PluralExpressionError(f"cannot read {text[pos:pos + 10].strip()!r}")
        kind = m.lastgroup or ""
        tokens.append((kind, m.group(kind)))
        pos = m.end()
    return tokens


class _ExprParser:
    # Lowest to highest precedence, as in C; each level is left-associative.
    _LEVELS = (("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"), ("*", "/", "%"))

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.i = 0
        self.depth = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, op: str) -> bool:
        tok = self.peek()
        if tok is not None and tok == ("op", op):
            self.i += 1
            return True
        return False

    def enter(self) -> None:
        self.depth += 1
        if self.depth > _MAX_EXPR_DEPTH:
            raise PluralExpressionError("nested too deeply")

    def ternary(self) -> tuple:
        self.enter()
        cond = self.binary(0)
        if self.take("?"):
            yes = self.ternary()
            if not self.take(":"):
                raise PluralExpressionError("'?' without ':'")
            node: tuple = ("?", cond, yes, self.ternary())
        else:
            node = cond
        self.depth -= 1
        return node

    def binary(self, level: int) -> tuple:
        if level == len(self._LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while True:
            tok = self.peek()
            if tok is None or tok[0] != "op" or tok[1] not in self._LEVELS[level]:
                return left
            self.i += 1
            left = (tok[1], left, self.binary(level + 1))

    def unary(self) -> tuple:
        self.enter()
        try:
            if self.take("!"):
                return ("!", self.unary())
            if self.take("-"):
                return ("-", ("num", 0), self.unary())
            return self.atom()
        finally:
            self.depth -= 1

    def atom(self) -> tuple:
        tok = self.peek()
        if tok is None:
            raise PluralExpressionError("ends too early")
        self.i += 1
        if tok[0] == "num":
            return ("num", int(tok[1]))
        if tok[0] == "n":
            return ("n",)
        if tok == ("op", "("):
            inner = self.ternary()
            if not self.take(")"):
                raise PluralExpressionError("missing ')'")
            return inner
        raise PluralExpressionError(f"unexpected {tok[1]!r}")


def _evaluate(node: tuple, n: int) -> int:
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "n":
        return n
    if kind == "!":
        return int(not _evaluate(node[1], n))
    if kind == "?":
        return _evaluate(node[2] if _evaluate(node[1], n) else node[3], n)
    if kind == "||":
        return int(bool(_evaluate(node[1], n)) or bool(_evaluate(node[2], n)))
    if kind == "&&":
        return int(bool(_evaluate(node[1], n)) and bool(_evaluate(node[2], n)))
    a, b = _evaluate(node[1], n), _evaluate(node[2], n)
    if kind in ("/", "%"):
        if b == 0:
            raise PluralExpressionError("division by zero")
        q = abs(a) // abs(b)  # C truncates toward zero
        q = q if (a < 0) == (b < 0) else -q
        return q if kind == "/" else a - q * b
    return int({
        "==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b,
        "+": a + b, "-": a - b, "*": a * b,
    }[kind])


def compile_plural_expression(text: str) -> Callable[[int], int]:
    """A function n -> msgstr index for a gettext `plural=` expression; raises
    `PluralExpressionError` for anything outside the C subset (or over 500 characters)."""
    parser = _ExprParser(_tokenize(text))
    tree = parser.ternary()
    if parser.peek() is not None:
        raise PluralExpressionError("trailing text")
    return lambda n: _evaluate(tree, n)


@lru_cache(maxsize=256)
def _same_indexes(expr_a: str, expr_b: str) -> bool:
    """Whether two expressions give every checked n the same msgstr index."""
    try:
        fa, fb = compile_plural_expression(expr_a), compile_plural_expression(expr_b)
        return all(fa(n) == fb(n) for n in _CHECKED_N)
    except PluralExpressionError:
        return False


@lru_cache(maxsize=256)
def _germanic_order(expr: str) -> bool:
    """Whether an expression uses index 0 for n=1 and only the indexes 0 and 1."""
    try:
        f = compile_plural_expression(expr)
        return f(1) == 0 and all(f(n) in (0, 1) for n in _CHECKED_N)
    except PluralExpressionError:
        return False


def plural_index_map(
    nplurals: int | None, expr: str | None, language: str, forms: dict[str, str]
) -> tuple[list[str] | None, str | None]:
    """See `_index_map`; cached on the categories, because the equivalence check evaluates
    both expressions about a thousand times and a file has one answer per set of categories."""
    cats, why = _index_map(nplurals, expr, language.strip().lower(), frozenset(forms))
    return (list(cats) if cats is not None else None), why


@lru_cache(maxsize=256)
def _index_map(
    nplurals: int | None, expr: str | None, language: str, forms: frozenset[str]
) -> tuple[tuple[str, ...] | None, str | None]:
    """(CLDR category of each msgstr index, None), or (None, why it is refused).

    `nplurals` and `expr` are the file's own. `why` is "header" (no usable nplurals, or not
    the table's), "expr" (the table language's expression is missing, unreadable or gives
    other indexes than any accepted one), "unknown" (a language outside the table whose
    order cannot be checked) or "forms" (Taia did not send a category the map needs).
    """
    rules = plural_rules(language)
    if nplurals is None:
        return None, "header"
    if rules:
        fitting = [r for r in rules if r[0] == nplurals]
        if not fitting:
            return None, "header"
        # nplurals alone does not say which index is which (Latvian: one/other/zero in
        # classic gettext, zero/one/other in a CLDR-faithful file).
        match = next(
            (r for r in fitting if expr is not None and _same_indexes(expr, r[1])), None
        )
        if match is None:
            return None, "expr"
        cats = list(match[2])
    else:
        # Without the language's rule only the simplest files can be trusted: one form, or
        # the two-form one/other file where n=1 is index 0.
        if nplurals != len(forms) or not set(forms) <= set(CLDR_ORDER):
            return None, "header"
        if nplurals == 1:
            cats = list(forms)
        elif nplurals == 2 and set(forms) == {"one", "other"}:
            if expr is None or not _germanic_order(expr):
                return None, "expr"
            cats = ["one", "other"]
        else:
            return None, "unknown"
    if any(c not in forms for c in cats):
        return None, "forms"
    return tuple(cats), None


def validate_pattern(pattern: str) -> str:
    """Check a `path` pattern from the config; return it unchanged, or raise."""
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError("path must be a non-empty string such as 'locale/{locale}.po'")
    p = PurePosixPath(pattern)
    if p.is_absolute() or ".." in p.parts or "\\" in pattern:
        raise ConfigError(
            f"path {pattern!r} must be relative to --dir, use '/' and never '..'"
        )
    if LOCALE_PLACEHOLDER not in pattern:
        raise ConfigError(f"path {pattern!r} must contain {{locale}}")
    if not pattern.endswith(".po"):
        raise ConfigError(f"path {pattern!r} must end in .po")
    if "*" in pattern:
        raise ConfigError(f"path {pattern!r}: format 'po' reads one file per locale, no '*'")
    return pattern


def validate_source_path(source_path: str) -> str:
    """Check `source_path` (a POT or the source PO, no `{locale}` needed); return it or raise."""
    if not isinstance(source_path, str) or not source_path:
        raise ConfigError("source_path must be a non-empty string such as 'languages/plugin.pot'")
    p = PurePosixPath(source_path)
    if p.is_absolute() or ".." in p.parts or "\\" in source_path:
        raise ConfigError(
            f"source_path {source_path!r} must be relative to --dir, use '/' and never '..'"
        )
    if not (source_path.endswith(".po") or source_path.endswith(".pot")):
        raise ConfigError(f"source_path {source_path!r} must end in .po or .pot")
    if "*" in source_path or "{" in source_path:
        raise ConfigError(f"source_path {source_path!r} names one file: no '*' or '{{...}}'")
    return source_path


# --- strings ------------------------------------------------------------------


def _unquote(token: str, where: str) -> bytes:
    """The bytes of one `"..."` token (C escapes resolved); raise if malformed.

    Octal and hex escapes are bytes, as in C and gettext (`"caf\\303\\251"` is
    "café"), and one character may be split across continuation lines, so a
    string is decoded (`_decode`) only once all its lines are joined.
    """
    token = token.strip()
    if len(token) < 2 or token[0] != '"' or token[-1] != '"':
        raise ConfigError(f"{where}: expected a quoted string, got {token!r}")
    body = token[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == '"':
            raise ConfigError(f"{where}: unescaped '\"' inside a string")
        if ch != "\\":
            out += ch.encode("utf-8", "surrogatepass")
            i += 1
            continue
        if i + 1 >= len(body):
            raise ConfigError(f"{where}: string ends in a lone backslash")
        nxt = body[i + 1]
        if nxt in _SIMPLE_ESCAPES:
            out += _SIMPLE_ESCAPES[nxt].encode("ascii")
            i += 2
            continue
        if nxt in "01234567":
            digits = re.match(r"[0-7]{1,3}", body[i + 1 :]).group(0)  # type: ignore[union-attr]
            value, i = int(digits, 8), i + 1 + len(digits)
        elif nxt == "x":
            m = re.match(r"[0-9a-fA-F]+", body[i + 2 :])
            if not m:
                raise ConfigError(f"{where}: '\\x' without hex digits")
            value, i = int(m.group(0), 16), i + 2 + len(m.group(0))
        else:
            raise ConfigError(f"{where}: unknown escape '\\{nxt}'")
        if not 0 < value <= 0xFF:
            raise ConfigError(f"{where}: escape is not a byte from 1 to 255")
        out.append(value)
    return bytes(out)


def _decode(data: bytes, where: str) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{where}: the string is not valid UTF-8 ({e})") from e
    if "\x00" in text:
        raise ConfigError(f"{where}: NUL character in a string")
    return text


def _escape(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if ch in _ESCAPE_OUT:
            out.append(_ESCAPE_OUT[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\{ord(ch):03o}")
        else:
            out.append(ch)
    return "".join(out)


def _render(keyword: str, text: str) -> list[str]:
    """`keyword "text"` lines, gettext style.

    A string with a newline before its end is written as `keyword ""` followed by
    one line per `\\n`-terminated piece, the way msgmerge lays it out.
    """
    if "\n" not in text[:-1]:
        return [f'{keyword} "{_escape(text)}"']
    pieces = text.split("\n")
    lines = [f'{keyword} ""']
    for i, piece in enumerate(pieces):
        last = i == len(pieces) - 1
        if last and piece == "":
            break
        lines.append(f'"{_escape(piece if last else piece + chr(10))}"')
    return lines


# --- parsing ------------------------------------------------------------------


@dataclass
class Entry:
    """One PO entry: its raw lines (no line endings) and what they say."""

    lines: list[str] = field(default_factory=list)
    first_line: int = 0
    msgctxt: str | None = None
    msgid: str | None = None
    msgid_plural: str | None = None
    msgstr: str | None = None
    msgstr_plural: dict[int, str] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    extracted: list[str] = field(default_factory=list)
    # Index into `lines` of the first msgstr line; msgstr runs to the end.
    msgstr_at: int | None = None
    # "\r" in a CRLF file: appended to every line this module writes. Lines read
    # from the file keep their own ending, so a mixed file stays as it was.
    eol: str = ""

    @property
    def is_header(self) -> bool:
        return self.msgctxt is None and self.msgid == ""

    @property
    def is_plural(self) -> bool:
        return self.msgid_plural is not None or bool(self.msgstr_plural)

    @property
    def key(self) -> str:
        assert self.msgid is not None
        if self.msgctxt is None:
            return self.msgid
        return f"{self.msgctxt}{CONTEXT_SEPARATOR}{self.msgid}"

    @property
    def fuzzy(self) -> bool:
        return "fuzzy" in self.flags


@dataclass
class PoFile:
    # Each item is an Entry, or a raw line (blank lines, obsolete `#~` blocks,
    # comments that belong to no entry) kept exactly as read.
    items: list[Entry | str]
    eol: str
    bom: bool
    ends_with_newline: bool

    def entries(self) -> list[Entry]:
        return [i for i in self.items if isinstance(i, Entry)]

    def dump(self) -> str:
        lines: list[str] = []
        for item in self.items:
            lines.extend(item.lines if isinstance(item, Entry) else [item])
        text = "\n".join(lines)
        if self.ends_with_newline:
            text += "\n"
        return ("\ufeff" if self.bom else "") + text


def parse(text: str, path: Path | str) -> PoFile:
    bom = text.startswith("\ufeff")
    text = text.removeprefix("\ufeff")
    # Each line keeps its own "\r"; lines this module writes follow the majority.
    eol = "\r" if text.count("\r\n") * 2 > text.count("\n") else ""
    ends_with_newline = text.endswith("\n")
    raw_lines = text.split("\n")
    if ends_with_newline:
        raw_lines.pop()

    items: list[Entry | str] = []
    cur = Entry(eol=eol)
    # Which string the next `"..."` continuation line extends.
    last: tuple[str, int | None] | None = None
    seen_keys: dict[str, int] = {}
    # (field, plural index) -> (bytes so far, where it started); decoded in finish().
    pending: dict[tuple[str, int | None], tuple[bytearray, str]] = {}

    def finish() -> None:
        nonlocal cur, last
        for (name, idx), (data, started) in pending.items():
            value = _decode(bytes(data), started)
            if name == "msgstr" and idx is not None:
                cur.msgstr_plural[idx] = value
            else:
                setattr(cur, name, value)
        pending.clear()
        if cur.msgid is None:
            if cur.msgstr is not None or cur.msgctxt is not None:
                raise ConfigError(
                    f"{path}:{cur.first_line}: entry without msgid; is the file truncated?"
                )
            items.extend(cur.lines)
        else:
            if cur.msgstr is None and not cur.msgstr_plural:
                raise ConfigError(f"{path}:{cur.first_line}: msgid without msgstr")
            if not cur.is_header:
                if cur.key in seen_keys:
                    raise ConfigError(
                        f"{path}:{cur.first_line}: duplicate entry (also at line "
                        f"{seen_keys[cur.key]}); msgfmt rejects this file too"
                    )
                seen_keys[cur.key] = cur.first_line
            items.append(cur)
        cur = Entry(eol=eol)
        last = None

    for n, line in enumerate(raw_lines, start=1):
        where = f"{path}:{n}"
        stripped = line.strip()
        if not cur.lines:
            cur.first_line = n
        if not stripped:
            finish()
            items.append(line)
            continue
        if stripped.startswith("#"):
            if cur.msgid is not None or cur.msgctxt is not None:
                finish()
                cur.first_line = n
            if stripped.startswith("#~"):
                # An obsolete line ends the comments above it: they are that
                # obsolete entry's, never the flags of an entry glued below it.
                items.extend(cur.lines)
                items.append(line)
                cur = Entry(eol=eol)
                last = None
                continue
            cur.lines.append(line)
            last = None
            if stripped.startswith("#,"):
                cur.flags.extend(f.strip() for f in stripped[2:].split(",") if f.strip())
            elif stripped.startswith("#."):
                cur.extracted.append(stripped[2:].strip())
            continue
        if stripped.startswith('"'):
            if last is None:
                raise ConfigError(f"{where}: string continuation with nothing to continue")
            pending[last][0].extend(_unquote(stripped, where))
            cur.lines.append(line)
            continue
        m = _KEYWORD.match(stripped)
        if not m:
            raise ConfigError(f"{where}: cannot read this line: {stripped[:60]!r}")
        keyword, index, token = m.group(1), m.group(2), m.group(3)
        value_bytes = _unquote(token, where)
        # A placeholder until finish() decodes the joined bytes.
        value = ""
        if keyword in ("msgctxt", "msgid") and (
            cur.msgstr is not None or cur.msgstr_plural or
            (keyword == "msgid" and cur.msgid is not None) or
            (keyword == "msgctxt" and (cur.msgctxt is not None or cur.msgid is not None))
        ):
            # A new entry with no blank line or comment before it.
            finish()
            cur.first_line = n
        if keyword == "msgid_plural":
            if cur.msgid is None:
                raise ConfigError(f"{where}: msgid_plural before msgid")
            if cur.msgstr_at is not None:
                raise ConfigError(f"{where}: msgid_plural after msgstr")
            cur.msgid_plural = value
            last = ("msgid_plural", None)
            pending[last] = (bytearray(value_bytes), where)
        elif keyword.startswith("msgstr"):
            if cur.msgid is None:
                raise ConfigError(f"{where}: msgstr before msgid")
            if cur.msgstr_at is None:
                cur.msgstr_at = len(cur.lines)
            if index is not None:
                cur.msgstr_plural[int(index)] = value
                last = ("msgstr", int(index))
                pending[last] = (bytearray(value_bytes), where)
            else:
                if cur.msgstr is not None:
                    raise ConfigError(f"{where}: second msgstr in one entry")
                cur.msgstr = value
                last = ("msgstr", None)
                pending[last] = (bytearray(value_bytes), where)
        else:
            if cur.msgstr_at is not None:
                raise ConfigError(f"{where}: {keyword} after msgstr")
            setattr(cur, keyword, value)
            last = (keyword, None)
            pending[last] = (bytearray(value_bytes), where)
        cur.lines.append(line)
    finish()
    return PoFile(items, eol, bom, ends_with_newline)


def _check_charset(po: PoFile, path: Path) -> None:
    for entry in po.entries():
        if entry.is_header:
            m = _CHARSET.search(entry.msgstr or "")
            if m and m.group(1).upper() not in ("UTF-8", "UTF8", "CHARSET", "ASCII", "US-ASCII"):
                raise ConfigError(
                    f"{path}: declares charset={m.group(1)}; taia-strings reads UTF-8 PO "
                    f"files only. Convert it with: msgconv --to-code=UTF-8"
                )
            return


def load(path: Path) -> PoFile:
    try:
        # Bytes, not read_text: universal newlines would hide a CRLF file.
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigError(
            f"{path}: not UTF-8 ({e}). Convert it with: msgconv --to-code=UTF-8"
        ) from e
    except OSError as e:
        raise ConfigError(f"{path}: could not be read ({e})") from e
    po = parse(text, path)
    _check_charset(po, path)
    return po


# --- rewriting entries --------------------------------------------------------


def _head_lines(entry: Entry, clear_fuzzy: bool) -> list[str]:
    """The entry's lines above its msgstr, with the fuzzy flag and `#|` lines dropped if asked."""
    assert entry.msgstr_at is not None
    head = entry.lines[: entry.msgstr_at]
    # A `#~` line cannot sit inside an entry, so the indent of msgstr is "".
    out: list[str] = []
    for line in head:
        s = line.strip()
        if clear_fuzzy and s.startswith("#|"):
            continue
        if clear_fuzzy and s.startswith("#,"):
            flags = [f.strip() for f in s[2:].split(",") if f.strip() and f.strip() != "fuzzy"]
            if flags:
                out.append("#, " + ", ".join(flags) + entry.eol)
            continue
        out.append(line)
    return out


def _with_msgstr(entry: Entry, text: str, clear_fuzzy: bool) -> list[str]:
    """The entry's lines with msgstr set to `text`, the rest kept as they were."""
    return _head_lines(entry, clear_fuzzy) + [
        ln + entry.eol for ln in _render("msgstr", text)
    ]


def _set_msgstr(entry: Entry, text: str, clear_fuzzy: bool) -> None:
    """Rewrite `entry` in place with msgstr `text`, keeping its parsed fields in step."""
    lines = _with_msgstr(entry, text, clear_fuzzy)
    entry.msgstr_at = len(lines) - len(_render("msgstr", text))
    entry.lines = lines
    entry.msgstr = text
    if clear_fuzzy:
        entry.flags = [f for f in entry.flags if f != "fuzzy"]


def _set_msgstr_plural(entry: Entry, texts: list[str], clear_fuzzy: bool) -> None:
    """Rewrite a plural `entry` in place with msgstr[0..len(texts)-1] set to `texts`."""
    head = _head_lines(entry, clear_fuzzy)
    entry.lines = head + [
        ln + entry.eol for i, t in enumerate(texts) for ln in _render(f"msgstr[{i}]", t)
    ]
    entry.msgstr_at = len(head)
    entry.msgstr = None
    entry.msgstr_plural = dict(enumerate(texts))
    if clear_fuzzy:
        entry.flags = [f for f in entry.flags if f != "fuzzy"]


def _header_with_language(
    header: Entry, locale: str, rule: tuple[int, str, tuple[str, ...]] | None = None
) -> tuple[list[str], str]:
    """The source header's lines with `Language:` set to `locale` (added if absent)."""
    msgstr = header.msgstr or ""
    fields = msgstr.split("\n")
    for i, f in enumerate(fields):
        if f.lower().startswith("language:"):
            fields[i] = f"Language: {locale}"
            break
    else:
        # After Language-Team, where msginit puts it; else first.
        at = next((i + 1 for i, f in enumerate(fields) if f.startswith("Language-Team:")), 0)
        fields.insert(at, f"Language: {locale}")
    # A POT's `Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;` is a placeholder
    # that Python's gettext refuses to load from a compiled .mo, so a new target
    # does not keep it. A language in `GETTEXT_PLURALS` gets its real rule, replacing the
    # source's line (a source PO's English rule is wrong for German or Slovenian) or added
    # when there is none. For any other language the line is dropped, not kept.
    fields = [
        f
        for f in fields
        if not (
            f.strip().lower().startswith("plural-forms:") and ("INTEGER" in f or "EXPRESSION" in f)
        )
    ]
    if rule is None:
        # Not in the table: the source's rule is for another language (an English source says
        # n != 1), and a later pull would trust it. No line means a later pull refuses.
        fields = [f for f in fields if not _PLURAL_FORMS_FIELD.match(f)]
    if rule is not None:
        field_ = f"Plural-Forms: {plural_forms_header(rule)}"
        at = next(
            (i for i, f in enumerate(fields) if _PLURAL_FORMS_FIELD.match(f)), None
        )
        if at is not None:
            fields[at] = field_
        else:
            # Before the trailing empty piece the final "\n" leaves, as msginit writes it.
            end = len(fields) - 1 if fields and fields[-1] == "" else len(fields)
            fields.insert(end, field_)
    new_msgstr = "\n".join(fields).replace("charset=CHARSET", "charset=UTF-8")
    assert header.msgstr_at is not None
    # A new file is not fuzzy any more than msginit's output is: drop the POT's flag.
    head: list[str] = []
    for line in header.lines[: header.msgstr_at]:
        s = line.strip()
        if s.startswith("#,"):
            flags = [f.strip() for f in s[2:].split(",") if f.strip() and f.strip() != "fuzzy"]
            if flags:
                head.append("#, " + ", ".join(flags) + header.eol)
            continue
        head.append(line)
    # One header field per line, as gettext writes it (`_render` does exactly that).
    return head + [ln + header.eol for ln in _render("msgstr", new_msgstr)], new_msgstr


def _with_msgid_edges(msgid: str, text: str) -> str:
    """`text` with the leading and trailing whitespace of `msgid` put back.

    Taia stores source text stripped, so a translation comes back without the
    `\\n` a C-style msgid ends with, and a lost trailing space glues text
    together on screen. Whitespace is put back only where the translation has
    none of its own. A `\\n` at either end then follows the msgid exactly,
    whatever the translation brought: msgfmt refuses a file where msgid and
    msgstr disagree on it.
    """
    if not msgid.strip() or not text.strip():
        return text
    lead = msgid[: len(msgid) - len(msgid.lstrip())]
    trail = msgid[len(msgid.rstrip()) :]
    if not text[:1].isspace():
        text = lead + text
    if not text[-1:].isspace():
        text = text + trail
    if msgid.startswith("\n") != text.startswith("\n"):
        text = "\n" + text if msgid.startswith("\n") else text.lstrip("\n")
    if msgid.endswith("\n") != text.endswith("\n"):
        text = text + "\n" if msgid.endswith("\n") else text.rstrip("\n")
    return text


# Where an obsolete entry starts inside a run of `#~` lines (msgid_plural does not).
_OBSOLETE_START = re.compile(r"(msgctxt|msgid)[ \t]")


def _obsolete_blocks(items: list[Entry | str]) -> dict[str, tuple[int, int]]:
    """Key -> (start, end) item range of each obsolete `#~` entry kept as raw lines.

    The range takes in the comments directly above the entry (its translator
    comment, its `#,` flags), which go when the entry does.
    """

    def raw(item: Entry | str) -> str | None:
        return item.strip() if isinstance(item, str) else None

    def obsolete(item: Entry | str) -> bool:
        return (raw(item) or "").startswith("#~")

    def comment(item: Entry | str) -> bool:
        text = raw(item) or ""
        return text.startswith("#") and not text.startswith("#~")

    blocks: dict[str, tuple[int, int]] = {}
    i = 0
    while i < len(items):
        if not obsolete(items[i]):
            i += 1
            continue
        j = i
        while j < len(items) and obsolete(items[j]):
            j += 1
        # Entries with no blank line between them are split where a new
        # msgctxt, msgid, `#~|` or `#~ #` comment starts after a msgstr.
        starts = [i]
        after_msgstr = False
        for k in range(i, j):
            body = str(items[k]).strip()[2:].strip()
            if after_msgstr and (_OBSOLETE_START.match(body) or body.startswith(("|", "#"))):
                starts.append(k)
                after_msgstr = False
            if body.startswith("msgstr"):
                after_msgstr = True
        for start, end in zip(starts, starts[1:] + [j], strict=True):
            body = [
                str(ln).strip()[2:].strip()
                for ln in items[start:end]
                if not str(ln).strip().startswith("#~|")
            ]
            try:
                entries = parse("\n".join(body) + "\n", "obsolete").entries()
            except ConfigError:
                entries = []
            first = start
            if start == i:
                while first > 0 and comment(items[first - 1]):
                    first -= 1
            for e in entries:
                if not e.is_header:
                    blocks[e.key] = (first, end)
        i = j
    return blocks


class PoFiles:
    """The file layout one `path` pattern describes."""

    def __init__(self, pattern: str, source_path: str | None = None, source_locale: str = "en"):
        self.pattern = validate_pattern(pattern)
        self.source_path = None if source_path is None else validate_source_path(source_path)
        self.source_locale = source_locale

    def path_for_locale(self, root: str | Path, locale: str) -> Path:
        """The locale's file; the source locale's is `source_path` when that is set."""
        if self.source_path is not None and locale == self.source_locale:
            return Path(root) / self.source_path
        if not locale or _LOCALE_BAD.search(locale) or not locale.isprintable():
            raise ConfigError(f"locale {locale!r} cannot be used in a file path")
        return Path(root) / self.pattern.replace(LOCALE_PLACEHOLDER, locale)

    # --- push -----------------------------------------------------------------

    def scan_source(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> SourceScan:
        path = self.path_for_locale(root, locale)
        if not path.is_file():
            return SourceScan([], [])
        po = load(path)
        entries: list[SourceEntry] = []
        broken: list[str] = []
        for e in po.entries():
            if e.is_header:
                continue
            assert e.msgid is not None
            if not e.msgid.strip():
                continue
            notes = list(e.extracted)
            if e.msgctxt is not None:
                notes.insert(0, f"msgctxt: {e.msgctxt}")
            context = "\n".join(notes) or None
            if e.is_plural:
                # Not pushed: a plural entry without a usable singular and plural msgid.
                if e.msgid_plural is None or not e.msgid_plural.strip():
                    broken.append(e.msgid)
                    continue
                entries.append(SourceEntry(
                    e.key, e.msgid_plural, context,
                    forms={"one": e.msgid, "other": e.msgid_plural},
                ))
                continue
            entries.append(SourceEntry(e.key, e.msgid, context))
        if broken:
            shown = ", ".join(repr(m) for m in broken[:3])
            more = f" and {len(broken) - 3} more" if len(broken) > 3 else ""
            noun = "entry" if len(broken) == 1 else "entries"
            print(
                f"note: {path}: left alone {len(broken)} plural {noun} without a "
                f"msgid_plural: {shown}{more}",
                file=sys.stderr,
            )
        return SourceScan(entries, [])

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
        """Set msgstr for each translated key; write the file only if something changed.
        Returns the plural keys it refused, so pull does not count them as pulled.

        `approved` is False for `pull --preview`, whose text may be a draft: then
        fuzzy entries are left as they are. `plurals` is the export's `{key: {cldr category:
        text}}` and `language` the Taia language of `locale` (it picks the plural rule).
        """
        plurals = plurals or {}
        lang = rule_tag(locale, language)
        if self.source_path is not None and locale == self.source_locale:
            # That path is the template (`source_path`), never a translation.
            print(
                f"warning: {locale} is the source locale; nothing written to {self.source_path}",
                file=sys.stderr,
            )
            return []
        target = self.path_for_locale(root, locale)
        source: PoFile | None = None
        if source_locale is not None and source_locale != locale:
            src_path = self.path_for_locale(root, source_locale)
            if src_path.is_file():
                source = load(src_path)

        # An empty file has no header to keep: create it like a missing one.
        po_existing = load(target) if target.is_file() else None
        # A file with no entries at all has no header to keep: create it like a
        # missing one, or it ends up with no charset declaration.
        # A file created in this pull for a language outside the table still carries the
        # source's Plural-Forms, which say nothing about this language.
        copied_rule = False
        if po_existing is not None and (source is None or po_existing.entries()):
            po = po_existing
        elif source is not None:
            po = self._new_from_source(source, locale, lang)
            copied_rule = plural_rule(lang) is None
        else:
            print(
                f"warning: {locale}: {target} does not exist and there is no source file "
                f"to create it from; nothing written",
                file=sys.stderr,
            )
            return []

        by_key = {e.key: e for e in po.entries() if not e.is_header}
        changed = False
        kept_fuzzy: list[str] = []
        skipped: list[str] = []
        missing: dict[str, str | list[str]] = {}
        refused: dict[str, list[str]] = {
            "header": [], "expr": [], "unknown": [], "newfile": [], "forms": [],
        }
        nplurals = header_nplurals(po)
        expr = header_plural_expr(po)
        for key, text in translations.items():
            if not isinstance(text, str) or not text:
                skipped.append(key)
                continue
            entry = by_key.get(key)
            if entry is None:
                missing[key] = text
                continue
            if entry.is_plural:
                skipped.append(key)
                continue
            if entry.fuzzy and not approved:
                kept_fuzzy.append(key)
                continue
            assert entry.msgid is not None
            text = _with_msgid_edges(entry.msgid, text)
            if entry.msgstr == text and not entry.fuzzy:
                continue
            _set_msgstr(entry, text, clear_fuzzy=entry.fuzzy)
            changed = True

        for key, forms in plurals.items():
            if not forms or not all(
                isinstance(c, str) and isinstance(t, str) and t for c, t in forms.items()
            ):
                skipped.append(key)
                continue
            entry = by_key.get(key)
            if entry is not None and not entry.is_plural:
                skipped.append(key)
                continue
            cats, why = plural_index_map(nplurals, expr, lang, forms)
            if copied_rule:
                cats, why = None, "newfile"
            if cats is None:
                refused[why or "header"].append(key)
                continue
            if entry is None:
                missing[key] = [forms[c] for c in cats]
                continue
            if entry.msgid is None or entry.msgid_plural is None:
                # msgstr[n] without msgid_plural: a broken entry, left as it is.
                skipped.append(key)
                continue
            if entry.fuzzy and not approved:
                kept_fuzzy.append(key)
                continue
            texts = [
                _with_msgid_edges(entry.msgid if i == 0 else entry.msgid_plural, forms[c])
                for i, c in enumerate(cats)
            ]
            if (
                [entry.msgstr_plural.get(i) for i in range(len(texts))] == texts
                and len(entry.msgstr_plural) == len(texts)
                and not entry.fuzzy
            ):
                continue
            _set_msgstr_plural(entry, texts, clear_fuzzy=entry.fuzzy)
            changed = True

        if missing:
            src_entries = {} if source is None else {
                e.key: e for e in source.entries() if not e.is_header
            }
            unplaced = [
                k for k, v in missing.items()
                if k not in src_entries
                or src_entries[k].is_plural != isinstance(v, list)
                # msgstr[n] with no msgid_plural: inserting it would not compile
                or (src_entries[k].is_plural and src_entries[k].msgid_plural is None)
            ]
            if unplaced:
                skipped.extend(unplaced)
            placeable = {k: v for k, v in missing.items() if k not in unplaced}
            if src_entries and placeable:
                changed = self._insert_new(po, source, src_entries, placeable) or changed

        if skipped:
            shown = ", ".join(repr(k) for k in sorted(skipped)[:5])
            print(
                f"warning: {locale}: left {len(skipped)} key(s) unwritten: no matching "
                f"entry of the same kind (singular or plural) in {target} or the source "
                f"file, or the translation was empty ({shown}). Fix the file, then run "
                f"pull --full to fetch them again.",
                file=sys.stderr,
            )
        if any(refused.values()):
            self._refusal_warning(locale, lang, target, nplurals, expr, refused, plurals)
        if kept_fuzzy:
            print(
                f"note: {locale}: --preview left {len(kept_fuzzy)} fuzzy entr"
                f"{'y' if len(kept_fuzzy) == 1 else 'ies'} as they were; a plain pull "
                f"overwrites them with the approved translation",
                file=sys.stderr,
            )
        held = [k for keys in refused.values() for k in keys]
        if not changed:
            return held
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.name}.tmp"
        # Bytes, so the line endings are exactly the file's own.
        tmp_path.write_bytes(po.dump().encode("utf-8"))
        os.replace(tmp_path, target)
        return held

    @staticmethod
    def _refusal_warning(
        locale: str, language: str, target: Path, nplurals: int | None, expr: str | None,
        refused: dict[str, list[str]], plurals: dict[str, dict[str, str]],
    ) -> None:
        """One warning for the plural entries pull left untouched, and why."""
        rule = plural_rule(language)
        parts: list[str] = []

        def lead(keys: list[str]) -> tuple[str, str]:
            shown = ", ".join(repr(k) for k in sorted(keys)[:5])
            more = f" and {len(keys) - 5} more" if len(keys) > 5 else ""
            noun = "entry" if len(keys) == 1 else "entries"
            return f"left {len(keys)} plural {noun} untouched: {target}", f"({shown}{more})"

        if refused["header"]:
            head, keys = lead(refused["header"])
            have = len(plurals[sorted(refused["header"])[0]])
            forms = rule[0] if rule is not None else have
            says = (
                f"says nplurals={nplurals}" if nplurals is not None
                else "has no usable Plural-Forms header (no nplurals)"
            )
            header = (
                plural_forms_header(rule) if rule is not None
                else "nplurals=1; plural=0;" if have == 1
                else "nplurals=2; plural=(n != 1);" if have == 2
                else None
            )
            fix = (
                f'Set its Plural-Forms header to "{header}", then run pull --full.'
                if header is not None
                # Outside the table only one or two forms are accepted, so no header would do.
                else f"{language} is not in taia-strings' gettext table, and outside it only "
                f"languages with one form, or two (n != 1), are accepted."
            )
            parts.append(
                f"{head} {says}{' but' if nplurals is not None else ' and'} "
                f"{language} has {forms} plural forms {keys}. {fix}"
            )
        if refused["expr"]:
            head, keys = lead(refused["expr"])
            if rule is not None:
                accepted = " or ".join(
                    f'"{plural_forms_header(r)}"' for r in plural_rules(language)
                )
                parts.append(
                    f"{head} has a plural= expression ({expr or 'none'}) that is missing, "
                    f"unreadable or differs from the standard one for {language} {keys}. "
                    f"Set its Plural-Forms header to {accepted}, then run pull --full."
                )
            else:
                parts.append(
                    f"{head} has a plural= expression ({expr or 'none'}) that is missing, "
                    f"unreadable or does not give n=1 the first form {keys}. Set its "
                    f'Plural-Forms header to "nplurals=2; plural=(n != 1);", then run pull --full.'
                )
        if refused["unknown"]:
            head, keys = lead(refused["unknown"])
            parts.append(
                f"{head} says nplurals={nplurals}, and {language} is not in taia-strings' "
                f"gettext table, so the order of its forms cannot be checked {keys}. Only "
                f"languages with one form, or two (n != 1), are accepted outside the table."
            )
        if refused["newfile"]:
            head, keys = lead(refused["newfile"])
            parts.append(
                f"{head} was created from the source without a Plural-Forms header, because "
                f"{language} is not in taia-strings' gettext table {keys}. Add its "
                f"Plural-Forms header, then run pull --full."
            )
        if refused["forms"]:
            head, keys = lead(refused["forms"])
            parts.append(
                f"{head.split(': ')[0]}: Taia did not send every plural form {language} "
                f"needs {keys}"
            )
        print(f"warning: {locale}: " + "; ".join(parts), file=sys.stderr)

    @staticmethod
    def _new_from_source(source: PoFile, locale: str, language: str | None = None) -> PoFile:
        """A target file for `locale`: the source's header and entries, every msgstr empty."""
        rule = plural_rule(language or locale)
        # How many msgstr[] a plural entry gets: the new header's nplurals, which is the
        # table's for a known language and else whatever the source header says.
        nplurals = rule[0] if rule is not None else None
        items: list[Entry | str] = []
        # Obsolete `#~` entries, and the comments above them, belong to the
        # source's own history.
        history = {k for start, end in _obsolete_blocks(source.items).values()
                   for k in range(start, end)}
        for n, item in enumerate(source.items):
            if not isinstance(item, Entry):
                if n not in history and not item.lstrip().startswith("#~"):
                    items.append(item)
                continue
            clone = Entry(**{**item.__dict__, "lines": list(item.lines),
                             "msgstr_plural": dict(item.msgstr_plural)})
            if item.is_header:
                clone.lines, clone.msgstr = _header_with_language(item, locale, rule)
            elif not item.is_plural:
                _set_msgstr(clone, "", clear_fuzzy=True)
            elif item.msgstr_at is not None:
                # The source's own plural msgstr (an English en.po) is not a translation.
                count = nplurals or max(len(item.msgstr_plural), 1)
                _set_msgstr_plural(clone, [""] * count, clear_fuzzy=True)
            items.append(clone)
        # Dropping `#~` blocks leaves their blank separators behind: one blank
        # line between entries, none at the end.
        tidy: list[Entry | str] = []
        for item in items:
            blank = isinstance(item, str) and not item.strip()
            if blank and (not tidy or (isinstance(tidy[-1], str) and not tidy[-1].strip())):
                continue
            tidy.append(item)
        while tidy and isinstance(tidy[-1], str) and not tidy[-1].strip():
            tidy.pop()
        return PoFile(tidy, source.eol, source.bom, True)

    @staticmethod
    def _insert_new(
        po: PoFile, source: PoFile | None, src_entries: dict[str, Entry],
        missing: dict[str, str | list[str]],
    ) -> bool:
        """Add entries the target lacks, each after the nearest one preceding it in the source."""
        assert source is not None
        order = [e.key for e in source.entries() if not e.is_header]
        changed = False
        for key in order:
            if key not in missing or key not in src_entries:
                continue
            # msgmerge would revive an obsolete `#~` entry for this key; leaving it
            # beside the new one is a duplicate msgfmt refuses.
            obsolete = _obsolete_blocks(po.items).get(key)
            if obsolete is not None:
                start, end = obsolete
                while end < len(po.items) and not str(po.items[end]).strip():
                    end += 1
                del po.items[start:end]
            src = src_entries[key]
            # The source's lines, with this file's line ending.
            lines = [ln.rstrip("\r") + po.eol for ln in src.lines]
            new = Entry(**{**src.__dict__, "lines": lines})
            present = {e.key: i for i, e in enumerate(po.items)
                       if isinstance(e, Entry) and not e.is_header}
            at = next((present[k] + 1 for k in reversed(order[: order.index(key)])
                       if k in present), None)
            if at is None:
                # Nothing precedes it: first, right after the header if there is one.
                header = next((i for i, e in enumerate(po.items)
                               if isinstance(e, Entry) and e.is_header), None)
                at = 0 if header is None else header + 1
            new.eol = po.eol
            value = missing[key]
            if isinstance(value, list):
                _set_msgstr_plural(
                    new,
                    [_with_msgid_edges((src.msgid if i == 0 else src.msgid_plural) or "", t)
                     for i, t in enumerate(value)],
                    clear_fuzzy=True,
                )
            else:
                _set_msgstr(new, _with_msgid_edges(src.msgid or "", value), clear_fuzzy=True)
            po.items[at:at] = [po.eol, new] if at > 0 else [new, po.eol]
            changed = True
        return changed
