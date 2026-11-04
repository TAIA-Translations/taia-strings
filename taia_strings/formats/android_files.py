"""Android `strings.xml` (taia-ops #582): reader and writer.

One file per locale, found by a `path` pattern with `{qualifier}`
(`app/src/main/res/values{qualifier}/strings.xml`). The source locale is the
unqualified `values/`; a target maps to Android's resource qualifier by
`android_qualifier`: `de` is `values-de`, `pt-BR` is `values-pt-rBR`, and anything
with a script (`sr-Latn`) uses the BCP 47 form `values-b+sr+Latn`.

The server key is the `<string>` `name`. A `<!-- ... -->` comment directly before the
element goes to Taia as context, the way PO's `#.` does.

Plurals (taia-ops #593). A `<plurals name="x">` is pushed as one key with a form per
`<item quantity="...">` (`zero one two few many other`), each decoded exactly like a
`<string>`; the comment above it is the context. It needs an `other` item and nothing
else odd: an unknown or repeated quantity, an empty item or a resource reference leaves
the whole element alone.

Left alone, never pushed and never rewritten, and counted in a note on stderr that
names each kind: `translatable="false"` strings and plurals, the `<plurals>` just
described that cannot be pushed, `<string-array>`, resource references
(`@string/app_name`, `?attr/x`) and every other resource (`<integer>`, `<color>`, ...).

The text follows aapt's rules, so it round-trips: `\\'` `\\"` `\\n` `\\@` `\\?` `\\uXXXX`,
quoted runs keep their whitespace, other whitespace collapses, entities and CDATA are
read, and inline markup (`<b>`, `<xliff:g id="n">%1$s</xliff:g>`) stays in the Taia text
as tags, exactly as written. Pull writes an apostrophe always as `\\'`, which aapt needs.

Pull never regenerates a file from server state. It replaces only the inside of the
`<string>` elements Taia has a translation for and writes the file only if something
changed, so comments, attribute order, indentation, `tools:` attributes and every other
element stay byte-identical. A translation that drops or adds a placeholder (`%1$s`) or
a tag is refused, with the key named, and not written. A key the target lacks goes after
the nearest preceding source key (a string or a plurals element); a missing target file is
created from the source file with the untranslated strings left out.

A plural key from the export replaces the items of the target's `<plurals>` with one
`<item quantity="...">` per category Taia sent, in CLDR order, written like a string (the
apostrophe is `\\'`), unless that would delete a form the language uses: when the file has a
category Taia did not send and the language uses it (Russian `many` against an export of
`one`/`other`; any extra form for a language outside the gettext table), the key is left
untouched and a warning names the key and the extra forms. A form the language never uses
(`zero` in Russian, a copied English `one` in Japanese) is replaced as usual. The
`<plurals>` start tag, its attributes and everything outside the items stay as they are, and a
`<plurals>` whose forms already equal Taia's is not touched. Every form
is checked against the source's `other` form: adding a placeholder or tag is refused, and
leaving a placeholder out is allowed for every category but `other` ("one file" for "%d file"),
because the source language's `one` says nothing about a language whose `one` covers more
numbers. A plural key that is absent from an export (not every form ready) is never touched.
A `<plurals>` with a comment inside, or an `<item>` attribute other than `quantity`, is left as
it is and named in the warning.

Files must be UTF-8. A DOCTYPE or entity declaration is refused (a real strings.xml has
none, and it is how a billion-laughs file would arrive).
"""

from __future__ import annotations

import os
import re
import sys
import xml.parsers.expat as expat
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ..errors import ConfigError
from .code_json import SourceEntry, SourceScan
from .po_files import held_warning, used_plural_categories

DEFAULT_PATH = "app/src/main/res/values{qualifier}/strings.xml"
QUALIFIER_PLACEHOLDER = "{qualifier}"
CLDR_ORDER = ("zero", "one", "two", "few", "many", "other")
# Android still creates these old ISO 639 codes (`values-iw`), so a project may have them.
_LEGACY_LANGUAGES = {"he": "iw", "id": "in", "yi": "ji"}

# A tag with quote-aware attribute values (`>` may sit inside one). Not `<!` or `<?`.
_TAG = re.compile(r"""<(?![!?])[^<>"']*(?:(?:"[^"]*"|'[^']*')[^<>"']*)*>""")
_CDATA_TAG = re.compile(r"<[^<>]+>")
_TOKEN = re.compile(
    r"(?P<comment><!--.*?-->)|(?P<cdata><!\[CDATA\[.*?\]\]>)|(?P<pi><\?.*?\?>)"
    r"|(?P<tag>" + _TAG.pattern + r")|(?P<entity>&[^;&<\s]*;)|(?P<text>[^<&]+)"
    r"|(?P<stray>[<&])",
    re.DOTALL,
)
# printf conversions as Android's formatter reads them, date/time ones (`%tY`, `%1$tB`) included
# as one placeholder each. No space flag, so the French "100 % de" is not a placeholder.
# `%%` and `%n` are not counted.
_PLACEHOLDER = re.compile(
    r"%(?:\d+\$)?[-#+0,(]*\d*(?:(?:\.\d+)?[bBhHsScCdoxXeEfgGaA]|[tT][A-Za-z])"
)
# aapt2 treats these as transparent: they do not split a whitespace run or make a string styled.
_XLIFF = re.compile(r"</?xliff:")
_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}
_SPACE = " \t\n\r"
_XML_DECL_ENCODING = re.compile(rb"^(?:\xef\xbb\xbf)?\s*<\?xml[^>]*?encoding\s*=\s*[\"']([^\"']+)")


def validate_pattern(pattern: str) -> str:
    """Check a `path` pattern from the config; return it unchanged, or raise."""
    example = "app/src/main/res/values{qualifier}/strings.xml"
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError(f"path must be a non-empty string such as {example!r}")
    p = PurePosixPath(pattern)
    if p.is_absolute() or ".." in p.parts or "\\" in pattern:
        raise ConfigError(
            f"path {pattern!r} must be relative to --dir, use '/' and never '..'"
        )
    if "{locale}" in pattern:
        raise ConfigError(
            f"path {pattern!r}: format 'android' uses {{qualifier}}, not {{locale}}; "
            f"write {example!r}"
        )
    if pattern.count(QUALIFIER_PLACEHOLDER) != 1:
        raise ConfigError(
            f"path {pattern!r} must contain {{qualifier}} exactly once, "
            f"for example {example!r}"
        )
    if not pattern.endswith(".xml"):
        raise ConfigError(f"path {pattern!r} must end in .xml")
    if "*" in pattern:
        raise ConfigError(f"path {pattern!r}: format 'android' reads one file per locale, no '*'")
    return pattern


def android_qualifier(locale: str) -> str:
    """The resource-directory suffix (with its leading dash) for a Taia locale.

    `de` -> `-de`, `pt-BR` -> `-pt-rBR`, `sr-Latn` -> `-b+sr+Latn`, `es-419` ->
    `-b+es+419`, `fil` -> `-b+fil`. Android's short `-xx-rYY` form exists only for a
    two-letter language with a two-letter region; everything else takes the BCP 47 form.
    """
    if not isinstance(locale, str) or not locale:
        raise ConfigError("locale must be a non-empty string such as 'de' or 'pt-BR'")
    parts = re.split(r"[-_]", locale)
    if not all(p.isascii() and p.isalnum() for p in parts):
        raise ConfigError(f"locale {locale!r} cannot be mapped to an Android qualifier")
    lang = parts[0]
    if not (lang.isalpha() and 2 <= len(lang) <= 3):
        raise ConfigError(
            f"locale {locale!r} cannot be mapped to an Android qualifier: "
            f"the language must be 2 or 3 letters"
        )
    lang = lang.lower()
    if len(parts) == 1 and len(lang) == 2:
        return f"-{lang}"
    if len(parts) == 2 and len(lang) == 2 and len(parts[1]) == 2 and parts[1].isalpha():
        return f"-{lang}-r{parts[1].upper()}"
    cased = [lang]
    for p in parts[1:]:
        if len(p) == 4 and p.isalpha():
            cased.append(p.title())
        elif len(p) == 2 and p.isalpha():
            cased.append(p.upper())
        else:
            cased.append(p)
    return "-b+" + "+".join(cased)


# --- reading the file ---------------------------------------------------------


@dataclass
class Child:
    """One direct child of `<resources>`, with the byte offsets of its pieces."""

    tag: str
    attrs: dict[str, str]
    start: int  # start of the start tag
    cstart: int  # end of the start tag (start of the content)
    cend: int = 0  # start of the end tag (== cstart for a self-closing element)
    end: int = 0  # end of the end tag
    self_closing: bool = False
    # Start of the comments attached above it (== start when there are none).
    lead: int = 0
    comments: list[str] = field(default_factory=list)

    @property
    def name(self) -> str | None:
        return self.attrs.get("name")


@dataclass
class Item:
    """One `<item quantity="...">` of a `<plurals>`, with its byte offsets in the file."""

    quantity: str | None
    attrs: dict[str, str]
    start: int
    cstart: int
    cend: int
    end: int


@dataclass
class Decoded:
    """What the inside of a `<string>` says."""

    text: str
    # The real tag tokens, as written in the file. They are markup (a styled string).
    tags: Counter[str]
    only_cdata: bool
    reference: bool
    # `<...>` that sit as text inside CDATA (HTML for getString). Used for the drift
    # check only: they are never markup, so the encoder does not see them.
    cdata_tags: Counter[str] = field(default_factory=Counter)
    has_comment: bool = False

    @property
    def cdata_special(self) -> bool:
        """A CDATA string whose point is its HTML or `&`: it is written back as CDATA."""
        return self.only_cdata and (bool(self.cdata_tags) or "&" in self.text)


@dataclass
class Doc:
    path: Path | str
    data: bytes
    root_start: int
    root_cstart: int
    root_cend: int
    root_end: int
    root_self_closing: bool
    children: list[Child]
    eol: str
    _cache: dict[int, Decoded] = field(default_factory=dict)
    _items: dict[int, list[Item] | None] = field(default_factory=dict)

    def inner(self, child: Child) -> str:
        return self.data[child.cstart : child.cend].decode("utf-8")

    def items(self, child: Child) -> list[Item] | None:
        """The `<item>` children of a `<plurals>`; None if it holds anything else.

        Whitespace between the items is fine; another element, text or a comment is not
        a plain list of items, and pull leaves such a `<plurals>` alone.
        """
        if child.start not in self._items:
            self._items[child.start] = _parse_items(self.data, child, self.path)
        return self._items[child.start]

    def item_decoded(self, item: Item) -> Decoded:
        if item.start not in self._cache:
            self._cache[item.start] = decode_inner(
                self.data[item.cstart : item.cend].decode("utf-8")
            )
        return self._cache[item.start]

    def plural_problem(self, child: Child) -> str | None:
        """Why a `<plurals>` cannot be pushed, or None. Pull is more tolerant (see `kind`)."""
        items = self.items(child)
        if not items:
            return "no items"
        seen: set[str] = set()
        for it in items:
            if it.quantity not in CLDR_ORDER or it.quantity in seen:
                return "unknown or repeated quantity"
            seen.add(it.quantity)
            dec = self.item_decoded(it)
            if dec.reference:
                return "resource reference"
            if not dec.text.strip():
                return "empty item"
        if "other" not in seen:
            return "no 'other' item"
        return None

    def decoded(self, child: Child) -> Decoded:
        if child.start not in self._cache:
            self._cache[child.start] = decode_inner(self.inner(child))
        return self._cache[child.start]

    def kind(self, child: Child, push: bool = False) -> str:
        """`ok` for a translatable string, `plural` for a `<plurals>` taia-strings handles,
        else why it is left alone. `push` asks the stricter question: can it be sent?"""
        if child.tag == "string":
            if child.attrs.get("translatable") == "false":
                return "translatable=false"
            if "product" in child.attrs:
                return "product"
            if self.decoded(child).reference:
                return "reference"
            return "ok"
        if child.tag == "plurals":
            if child.attrs.get("translatable") == "false":
                return "translatable=false"
            if child.name is None or self.items(child) is None or (
                push and self.plural_problem(child)
            ):
                return "plurals"
            return "plural"
        if child.tag == "string-array":
            return child.tag
        return "other"

    def plurals(self) -> dict[str, Child]:
        return {c.name: c for c in self.children if c.tag == "plurals" and c.name is not None}

    def strings(self) -> dict[str, Child]:
        return {
            c.name: c
            for c in self.children
            if c.tag == "string" and c.name is not None and "product" not in c.attrs
        }


def _parse_items(data: bytes, child: Child, path: Path | str) -> list[Item] | None:
    """The `<item>`s of a `<plurals>` child, or None if its content is not just items."""
    if child.self_closing:
        return []
    if b"<!--" in data[child.cstart : child.cend]:
        return None
    parser = expat.ParserCreate()
    base = child.start
    depth = 0
    items: list[Item] = []
    open_item: list[Item] = []
    plain = True

    def on_start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth, plain
        depth += 1
        if depth != 2:
            return
        idx = base + parser.CurrentByteIndex
        cstart = _tag_end(data, idx, path)
        if name != "item" or data[cstart - 2 : cstart] == b"/>":
            plain = False
            return
        open_item.append(Item(attrs.get("quantity"), dict(attrs), idx, cstart, 0, 0))

    def on_end(name: str) -> None:
        nonlocal depth
        if depth == 2 and open_item:
            item = open_item.pop()
            item.cend = base + parser.CurrentByteIndex
            item.end = data.index(b">", item.cend) + 1
            items.append(item)
        depth -= 1

    def on_text(text: str) -> None:
        nonlocal plain
        if depth == 1 and text.strip():
            plain = False

    parser.StartElementHandler = on_start
    parser.EndElementHandler = on_end
    parser.CharacterDataHandler = on_text
    try:
        parser.Parse(data[child.start : child.end], True)
    except expat.ExpatError:
        return None
    return items if plain else None


def _tag_end(data: bytes, start: int, path: Path | str) -> int:
    """Index just past the `>` that closes the start tag at `start` (quotes honoured)."""
    quote = 0
    i = start + 1
    while i < len(data):
        c = data[i]
        if quote:
            if c == quote:
                quote = 0
        elif c in (34, 39):
            quote = c
        elif c == 62:
            return i + 1
        i += 1
    raise ConfigError(f"{path}: a tag is never closed")


def _check_bytes(data: bytes, path: Path | str) -> None:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ConfigError(f"{path}: not UTF-8 (it has a UTF-16 byte order mark)")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path}: not UTF-8 ({e})") from e
    m = _XML_DECL_ENCODING.match(data)
    # Only `utf-8` itself: expat treats `utf8` or `UTF_8` as an unknown single-byte encoding
    # and refuses any non-ASCII byte, so a pull that wrote `ü` would leave a file nothing reads.
    if m and m.group(1).decode("ascii", "replace").lower() != "utf-8":
        raise ConfigError(
            f"{path}: the XML declaration says encoding={m.group(1).decode('ascii', 'replace')!r}; "
            f"taia-strings reads UTF-8 strings.xml files only"
        )
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ConfigError(
            f"{path}: DOCTYPE/entity declarations are refused (a real strings.xml has none)"
        )


def parse(data: bytes, path: Path | str) -> Doc:
    _check_bytes(data, path)
    parser = expat.ParserCreate()
    depth = 0
    root: dict[str, int | bool] = {}
    children: list[Child] = []
    # Direct children in file order: ("comment", start, end, text) or ("elem", Child).
    items: list[tuple] = []
    cur: Child | None = None

    def refuse_doctype(*_args: object) -> None:
        raise ConfigError(
            f"{path}: DOCTYPE/entity declarations are refused (a real strings.xml has none)"
        )

    def on_start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth, cur
        depth += 1
        idx = parser.CurrentByteIndex
        if depth == 1:
            if name != "resources":
                raise ConfigError(f"{path}: the root element is <{name}>, expected <resources>")
            root["start"] = idx
            root["cstart"] = _tag_end(data, idx, path)
            root["self"] = data[int(root["cstart"]) - 2 : int(root["cstart"])] == b"/>"
        elif depth == 2:
            cstart = _tag_end(data, idx, path)
            cur = Child(name, dict(attrs), idx, cstart)
            cur.self_closing = data[cstart - 2 : cstart] == b"/>"
            items.append(("elem", cur))

    def on_end(name: str) -> None:
        nonlocal depth
        idx = parser.CurrentByteIndex
        if depth == 2:
            assert cur is not None
            if cur.self_closing:
                cur.cend = cur.end = cur.cstart
            else:
                cur.cend = idx
                cur.end = data.index(b">", idx) + 1
            children.append(cur)
        elif depth == 1:
            if root["self"]:
                root["cend"] = root["end"] = root["cstart"]
            else:
                root["cend"] = idx
                root["end"] = data.index(b">", idx) + 1
        depth -= 1

    def on_comment(text: str) -> None:
        if depth == 1:
            idx = parser.CurrentByteIndex
            items.append(("comment", idx, data.index(b"-->", idx + 4) + 3, text))

    parser.StartElementHandler = on_start
    parser.EndElementHandler = on_end
    parser.CommentHandler = on_comment
    parser.StartDoctypeDeclHandler = refuse_doctype
    parser.EntityDeclHandler = refuse_doctype
    try:
        parser.Parse(data, True)
    except expat.ExpatError as e:
        raise ConfigError(f"{path}:{e.lineno}: not well-formed XML ({e})") from e

    # A comment belongs to the element after it when only whitespace lies between.
    for n, item in enumerate(items):
        if item[0] != "elem":
            continue
        child: Child = item[1]
        boundary = child.start
        j = n - 1
        while j >= 0 and items[j][0] == "comment":
            _, cs, ce, text = items[j]
            if data[ce:boundary].strip():
                break
            if text.strip():
                child.comments.insert(0, text.strip())
            boundary = cs
            j -= 1
        child.lead = boundary

    eol = "\r\n" if b"\r\n" in data else "\n"
    return Doc(
        path, data, int(root["start"]), int(root["cstart"]), int(root["cend"]),
        int(root["end"]), bool(root["self"]), children, eol,
    )


def load(path: Path) -> Doc:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"{path}: could not be read ({e})") from e
    doc = parse(data, path)
    seen: set[tuple[str, str | None]] = set()
    for c in doc.children:
        if c.tag == "string":
            if c.name is None:
                raise ConfigError(f"{path}: a <string> without a name attribute")
            # `product` variants of one name are valid; the same name and product is not.
            if (c.name, c.attrs.get("product")) in seen:
                raise ConfigError(f"{path}: duplicate <string name={c.name!r}>; aapt rejects this")
            seen.add((c.name, c.attrs.get("product")))
    return doc


# --- the text model -----------------------------------------------------------


def _entity(ref: str) -> str:
    body = ref[1:-1]
    try:
        if body.startswith("#x") or body.startswith("#X"):
            return chr(int(body[2:], 16))
        if body.startswith("#"):
            return chr(int(body[1:]))
    except (ValueError, OverflowError):
        return ref
    return _ENTITIES.get(body, ref)


def decode_inner(inner: str) -> Decoded:
    """The Taia text of a `<string>`'s content, by aapt2's rules.

    Whitespace collapses per text run (a run ends at a tag), and the quotes split runs,
    so `a "" b` is two spaces. A string with no markup other than `xliff:g` is trimmed on
    its first and last raw text segment, before collapsing.
    """
    pieces: list[tuple[str, str, bool]] = []  # (kind, text, from CDATA)
    tags: Counter[str] = Counter()
    cdata_count = 0
    other_content = False
    has_comment = False
    for m in _TOKEN.finditer(inner):
        kind = m.lastgroup
        s = m.group()
        if kind in ("comment", "pi"):
            has_comment = True
            continue
        if kind == "cdata":
            pieces.append(("t", s[9:-3], True))
            cdata_count += 1
        elif kind == "tag":
            pieces.append(("tag", s, False))
            tags[s] += 1
            other_content = True
        elif kind == "entity":
            pieces.append(("t", _entity(s), False))
            other_content = True
        else:
            pieces.append(("t", s, False))
            if s.strip():
                other_content = True
    only_cdata = cdata_count == 1 and not other_content
    stripped = inner.lstrip()
    reference = stripped[:1] in ("@", "?") and stripped != ""

    # Adjacent text pieces join first: `\` + `&apos;` is the escape `\'`.
    runs: list[tuple[str, str | list[tuple[str, bool]]]] = []
    for kind, s, cd in pieces:
        if kind == "tag":
            runs.append(("xtag" if _XLIFF.match(s) else "tag", s))
            continue
        if not runs or runs[-1][0] != "run":
            runs.append(("run", []))
        runs[-1][1].extend((ch, cd) for ch in s)  # type: ignore[union-attr]

    # An unstyled string is trimmed on the raw text, before whitespace collapses: leading
    # whitespace of the first text segment and trailing whitespace of the last. Segments
    # split at every tag, xliff:g included. Quotes are not whitespace, but an escaped
    # trailing space (`a\\ `) is trimmed, as aapt2 does. An empty CDATA is not a segment.
    if all(_XLIFF.match(t) for t in tags):
        texts = [content for kind, content in runs if kind == "run" and content]
        if texts:
            first: list[tuple[str, bool]] = texts[0]  # type: ignore[assignment]
            while first and first[0][0] in _SPACE:
                first.pop(0)
            last: list[tuple[str, bool]] = texts[-1]  # type: ignore[assignment]
            while last and last[-1][0] in _SPACE:
                last.pop()

    out: list[tuple[str, bool]] = []  # (char, from CDATA)
    quoted = False
    last_space = False
    for kind, content in runs:
        if kind in ("tag", "xtag"):
            out.extend((ch, False) for ch in content)  # type: ignore[union-attr]
            if kind == "tag":
                # A span tag ends the text run and aapt2 starts unquoted after it.
                quoted = False
                last_space = False
            continue
        chars: list[tuple[str, bool]] = content  # type: ignore[assignment]
        i = 0
        while i < len(chars):
            ch, cd = chars[i]
            i += 1
            if ch == "\\":
                if i >= len(chars):
                    break
                nxt, ncd = chars[i]
                i += 1
                last_space = False
                hexa = "".join(c for c, _ in chars[i : i + 4])
                if nxt == "n":
                    out.append(("\n", ncd))
                elif nxt == "t":
                    out.append(("\t", ncd))
                elif nxt == "u" and re.match(r"[0-9a-fA-F]{1,4}", hexa):
                    digits = re.match(r"[0-9a-fA-F]{1,4}", hexa).group()  # type: ignore[union-attr]
                    out.append((chr(int(digits, 16)), ncd))
                    i += len(digits)
                else:
                    out.append((nxt, ncd))
            elif ch == '"':
                quoted = not quoted
                last_space = False
            elif ch in _SPACE and not quoted:
                if not last_space:
                    out.append((" ", cd))
                    last_space = True
            else:
                out.append((ch, cd))
                last_space = False
    text = "".join(c for c, _ in out)
    cdata_tags: Counter[str] = Counter(
        m.group() for m in _TAG.finditer(text) if out[m.start()][1]
    )
    return Decoded(text, tags, only_cdata, reference, cdata_tags, has_comment)


def encode_text(text: str, real_tags: Counter[str], cdata: bool) -> str:
    """The inside of a `<string>` that `decode_inner` turns back into `text`.

    Only `real_tags` (the markup of the source element) are written as tags; any other
    `<...>` is text and is escaped. In CDATA nothing is markup.
    """
    remaining = Counter() if cdata else Counter(real_tags)
    units: list[tuple[str, str]] = []
    pos = 0
    for m in _TAG.finditer(text):
        if remaining[m.group()] > 0:
            remaining[m.group()] -= 1
            if m.start() > pos:
                units.append(("t", text[pos : m.start()]))
            units.append(("tag", m.group()))
            pos = m.end()
    if pos < len(text):
        units.append(("t", text[pos:]))
    # aapt2 trims a string without tags and leaves a styled one alone.
    styled = any(kind == "tag" and not _XLIFF.match(s) for kind, s in units)

    # aapt2 trims the first text segment's start and the last one's end, whichever tags
    # (xliff:g included) come before or after them.
    t_units = [n for n, (kind, _) in enumerate(units) if kind == "t"]
    first_t = t_units[0] if t_units else -1
    last_t = t_units[-1] if t_units else -1

    out: list[str] = []
    sp = False  # the last thing written was a plain space (it would swallow the next)
    for n, (kind, s) in enumerate(units):
        if kind == "tag":
            out.append(s)
            if not _XLIFF.match(s):
                sp = False  # a span tag ends the run; an xliff tag does not
            continue
        for i, ch in enumerate(s):
            if ch == " ":
                trimmed = not styled and (
                    (n == first_t and i == 0) or (n == last_t and i == len(s) - 1)
                )
                if trimmed or sp:
                    out.append("\\u0020")
                    sp = False
                else:
                    out.append(" ")
                    sp = True
                continue
            sp = False
            if ch == "\\":
                out.append("\\\\")
            elif ch == "'":
                out.append("\\'")
            elif ch == '"':
                out.append('\\"')
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\t":
                out.append("\\t")
            elif ord(ch) < 0x20:
                out.append(f"\\u{ord(ch):04x}")
            elif not cdata and ch == "&":
                out.append("&amp;")
            elif not cdata and ch == "<":
                out.append("&lt;")
            elif not cdata and ch == ">":
                out.append("&gt;")
            elif not out and ch in "@?":
                out.append("\\" + ch)
            else:
                out.append(ch)
    body = "".join(out)
    return f"<![CDATA[{body}]]>" if cdata else body


_ALLOWED_PERCENT = re.compile(r"%%|%n|%t[A-Za-z]")


def _has_stray_percent(text: str) -> bool:
    """A `%` left once `%%`, `%n`, `%tY` and the recognised placeholders are removed."""
    return "%" in _PLACEHOLDER.sub("", _ALLOWED_PERCENT.sub("", text))


def _is_formatted(attrs: dict[str, str]) -> bool:
    """Whether an element is a format string for aapt2 (`formatted="false"`, any case, is not)."""
    return attrs.get("formatted", "true").strip().lower() != "false"


def _aapt2_refuses_format(text: str) -> bool:
    """aapt2's `VerifyJavaStringFormat`: more than one substitution with at least one
    that is not numbered (`%1$s`). A `%` that ends the string is not read, `%%` is skipped,
    and a `%` followed (after flags) by one of `DFKMWZkmwyz` means a Time format that aapt2
    does not check at all. So `50 % à 70 %` passes and `%s %d` does not."""
    n = len(text)
    i = 0
    arg_count = 0
    nonpositional = False
    while i < n:
        if text[i] == "%" and i + 1 < n:
            i += 1
            if text[i] in "%n":
                i += 1
                continue
            arg_count += 1
            j = i
            while j < n and text[j] in "0123456789":
                j += 1
            if j > i:
                i = j
                if i < n and text[i] != "$":
                    nonpositional = True
            elif text[i] == "<":
                nonpositional = True
                i += 1
                if i < n and text[i] == "$":
                    i += 1
            else:
                nonpositional = True
            while i < n and text[i] in "-#+ ,(0123456789":
                i += 1
            if i < n and text[i] in "DFKMWZkmwyz":
                return False
        if i < n:
            i += 1
    return arg_count > 1 and nonpositional


def _strip_tags(text: str, wanted: Counter[str]) -> str:
    return _TAG.sub(lambda m: "" if m.group() in wanted else m.group(), text)


def _placeholders(text: str, wanted: Counter[str]) -> Counter[str]:
    return Counter(_PLACEHOLDER.findall(_strip_tags(text, wanted).replace("%%", "")))


def _drift(
    source: Decoded,
    translation: str,
    check_placeholders: bool,
    check_format: bool = True,
    allow_dropped_placeholders: bool = False,
) -> str | None:
    """Why `translation` may not stand in for `source`, or None.

    A tag is a `<...>` that the source has as markup or as HTML inside CDATA. Any other
    `<...>` in the translation is plain text (`Press <Enter>`) and is escaped on write.
    `check_placeholders` follows the source element's `formatted`; `check_format` (aapt2's
    own non-positional rule) follows the element being written. `allow_dropped_placeholders`
    is for a plural form other than `other` ("one file" for "%d file"): it may leave a
    placeholder out, never add one.
    """
    wanted = source.tags + source.cdata_tags
    problems: list[str] = []
    bare = _strip_tags(translation, wanted)
    stray = False
    if check_placeholders:
        want = _placeholders(source.text, wanted)
        got = _placeholders(translation, wanted)
        if not allow_dropped_placeholders:
            problems += [f"missing {p}" for p in sorted((want - got).elements())]
        problems += [f"extra {p}" for p in sorted((got - want).elements())]
        if want and _has_stray_percent(bare):
            # aapt2 reads `% d` or `% f` as a substitution, and a second one in a
            # format with `%1$s` fails the build.
            problems.append("stray '%': write %% for a literal percent sign")
            stray = True
    # A styled string (markup other than xliff:g) is not checked by aapt2.
    styled = any(not _XLIFF.match(t) for t in source.tags)
    if check_format and not stray and not styled and _aapt2_refuses_format(bare):
        # Even when the source has no placeholder: `%s %d` or `% à 20 % x`.
        problems.append(
            "multiple non-positional '%' substitutions: number them (%1$s) "
            "or write %% for a literal percent sign"
        )
    got_t = Counter(m.group() for m in _TAG.finditer(translation) if m.group() in wanted)
    problems += [f"missing {t}" for t in sorted((wanted - got_t).elements())]
    problems += [f"extra {t}" for t in sorted((got_t - wanted).elements())]
    return ", ".join(problems) or None


def _nested_xliff(content: str) -> bool:
    """Whether an `<xliff:g>` opens inside another one (aapt2 rejects that)."""
    depth = 0
    for m in _TAG.finditer(content):
        tag = m.group()
        if tag.startswith("<xliff:g") and not tag.endswith("/>"):
            depth += 1
            if depth > 1:
                return True
        elif tag.startswith("</xliff:g"):
            depth -= 1
    return False


_XMLNS = re.compile(r"""xmlns:([^\s=/>]+)\s*=\s*(?:"[^"]*"|'[^']*')""")
_TAG_NAME = re.compile(r"^<[^\s/>]*")
_QUOTED = re.compile(r""""[^"]*"|'[^']*'""")
_PREFIXED = re.compile(r"(?<![\w.:-])([A-Za-z_][\w.-]*):[A-Za-z_]")


def _root_tag(doc: Doc) -> bytes:
    """The root start tag without its closing `>` (and without a self-closing `/`)."""
    tag = doc.data[doc.root_start : doc.root_cstart]
    return tag[:-2].rstrip() if doc.root_self_closing else tag[:-1]


def _decls(tag: str) -> dict[str, str]:
    """prefix -> the `xmlns:prefix="..."` text, as written in a start tag."""
    return {m.group(1): m.group(0) for m in _XMLNS.finditer(_TAG_NAME.sub("", tag, count=1))}


def _declared(doc: Doc) -> dict[str, str]:
    """The namespace declarations on the root."""
    return _decls(_root_tag(doc).decode("utf-8"))


def _element_decls(doc: Doc, child: Child) -> dict[str, str]:
    """The namespace declarations on a child's own start tag."""
    return _decls(doc.data[child.start : child.cstart].decode("utf-8"))


def _local_prefixes(content: str) -> set[str]:
    """Prefixes the tags inside `content` declare themselves (`<q:b xmlns:q="u">`)."""
    return {p for m in _TAG.finditer(content) for p in _decls(m.group())}


def _used_prefixes(content: str) -> set[str]:
    """Namespace prefixes the markup in `content` uses (element and attribute names)."""
    used: set[str] = set()
    for m in _TAG.finditer(content):
        used.update(_PREFIXED.findall(_QUOTED.sub('""', m.group())))
    return used - {"xml", "xmlns"}


def _well_formed(doc: Doc, content: str, extra: str = "", string_attrs: str = "") -> bool:
    """Whether `content` parses, namespaces resolved, as the inside of a `<string>` under
    this file's root (plus the `extra` declarations that would be added to it)."""
    root_tag = _root_tag(doc).decode("utf-8") + (" " + extra if extra else "") + ">"
    open_string = "<string" + (" " + string_attrs if string_attrs else "") + ">"
    xml = f"{root_tag}{open_string}{content}</string></resources>".encode()
    try:
        expat.ParserCreate(namespace_separator=" ").Parse(xml, True)
    except expat.ExpatError:
        return False
    return True


# --- notes --------------------------------------------------------------------

_NOTE_LABELS = {
    "plurals": "<plurals>",
    "string-array": "<string-array>",
    "translatable=false": 'translatable="false"',
    "product": 'product="..."',
    "reference": "resource reference",
    "other": "other resources",
}


def _left_alone_note(path: Path | str, doc: Doc, verb: str, push: bool = False) -> None:
    counts: Counter[str] = Counter()
    names: list[str] = []
    for c in doc.children:
        kind = doc.kind(c, push=push)
        if kind in ("ok", "plural"):
            continue
        counts[kind] += 1
        names.append(c.name or c.tag)
    if not counts:
        return
    parts = ", ".join(f"{counts[k]} {label}" for k, label in _NOTE_LABELS.items() if counts[k])
    shown = ", ".join(repr(n) for n in names[:3])
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    print(f"note: {path}: {verb} {parts}: {shown}{more}", file=sys.stderr)


# --- the layout ---------------------------------------------------------------


def _xml_attr(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")


def _expand(doc: Doc, child: Child) -> bytes:
    """The start tag of a self-closing `<string .../>`, turned into an opening tag."""
    return doc.data[child.start : child.cstart - 2].rstrip() + b">"


def _indent_of(data: bytes, child: Child) -> bytes:
    nl = data.rfind(b"\n", 0, child.start)
    seg = data[nl + 1 : child.start]
    return seg if nl >= 0 and not seg.strip() else b"    "


def _at_line_start(data: bytes, pos: int) -> bool:
    nl = data.rfind(b"\n", 0, pos)
    return nl >= 0 and not data[nl + 1 : pos].strip()


def _item_xml(quantity: str, content: str) -> bytes:
    return f'<item quantity="{quantity}">{content}</item>'.encode()


def _items_separator(doc: Doc, plurals: Child, items: list[Item]) -> bytes:
    """What sits between two `<item>`s of this `<plurals>`: the file's own, else a new line."""
    if len(items) >= 2:
        return doc.data[items[0].end : items[1].start]
    if _at_line_start(doc.data, items[0].start):
        return doc.eol.encode() + _indent_of(doc.data, items[0])
    return doc.eol.encode() + _indent_of(doc.data, plurals) + b"    "


def _plural_edit(
    tgt: Doc, tp: Child, written: list[tuple[str, str]], sp: Child | None, source: Doc | None
) -> tuple[int, int, bytes]:
    """The byte range of a target `<plurals>`'s items and what replaces it.

    Everything outside the first and last `<item>` (the start tag with its attributes,
    the indentation, the end tag) is left as the file has it.
    """
    xml = [_item_xml(q, c) for q, c in written]
    items = tgt.items(tp) or []
    if items:
        return items[0].start, items[-1].end, _items_separator(tgt, tp, items).join(xml)
    eol = tgt.eol.encode()
    base = _indent_of(tgt.data, tp)
    src_items = (source.items(sp) if source is not None and sp is not None else None) or []
    ind = _indent_of(source.data, src_items[0]) if src_items and source is not None else (
        base + b"    "
    )
    body = b"".join(eol + ind + x for x in xml) + eol + base
    if tp.self_closing:
        return tp.start, tp.end, _expand(tgt, tp) + body + b"</plurals>"
    return tp.cstart, tp.cend, body


def _item_step(doc: Doc, plurals: Child) -> bytes | None:
    """How far this `<plurals>`'s first item is indented beyond the element, or None."""
    items = doc.items(plurals) or []
    if not items or not _at_line_start(doc.data, items[0].start):
        return None
    own = _indent_of(doc.data, plurals)
    step = _indent_of(doc.data, items[0])
    return step[len(own) :] if step.startswith(own) and len(step) > len(own) else None


def _new_plural_element(
    source: Doc, c: Child, written: list[tuple[str, str]], eol: bytes, indent: bytes,
    step: bytes | None = None,
) -> bytes:
    """A fresh `<plurals name="...">` for a target that lacks it. Its items are indented like
    the target's own plurals (`step`), else like the source's."""
    step = step or _item_step(source, c) or b"    "
    name = _xml_attr(c.name or "")
    formatted = c.attrs.get("formatted")
    extra = f' formatted="{_xml_attr(formatted)}"' if formatted is not None else ""
    out = f'<plurals name="{name}"{extra}>'.encode()
    for q, content in written:
        out += eol + indent + step + _item_xml(q, content)
    return out + eol + indent + b"</plurals>"


class AndroidFiles:
    """The file layout one `path` pattern describes."""

    def __init__(self, pattern: str, source_locale: str = "en"):
        self.pattern = validate_pattern(pattern)
        self.source_locale = source_locale

    @staticmethod
    def _norm(locale: str) -> str:
        return locale.replace("_", "-").lower()

    def _is_source(self, locale: str) -> bool:
        return self._norm(locale) == self._norm(self.source_locale)

    def _path(self, root: str | Path, qualifier: str) -> Path:
        return Path(root) / self.pattern.replace(QUALIFIER_PLACEHOLDER, qualifier)

    def path_for_locale(self, root: str | Path, locale: str) -> Path:
        """The locale's file: `values/` for the source locale, else its qualifier's."""
        if self._is_source(locale):
            return self._path(root, "")
        path = self._path(root, android_qualifier(locale))
        if not path.is_file():
            parts = re.split(r"[-_]", locale)
            legacy = _LEGACY_LANGUAGES.get(parts[0].lower())
            if legacy is not None:
                old = self._path(root, android_qualifier("-".join([legacy, *parts[1:]])))
                if old.is_file():
                    return old
        return path

    # --- push -----------------------------------------------------------------

    def scan_source(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> SourceScan:
        path = self.path_for_locale(root, locale)
        if not path.is_file():
            return SourceScan([], [])
        doc = load(path)
        entries: list[SourceEntry] = []
        for c in doc.children:
            kind = doc.kind(c, push=True)
            if kind == "plural" and c.name is not None:
                items = doc.items(c)
                assert items
                forms = {it.quantity: doc.item_decoded(it).text for it in items if it.quantity}
                forms = {q: forms[q] for q in CLDR_ORDER if q in forms}
                entries.append(
                    SourceEntry(c.name, forms["other"], "\n".join(c.comments) or None, forms=forms)
                )
                continue
            if kind != "ok":
                continue
            text = doc.decoded(c).text
            if not text.strip():
                continue
            assert c.name is not None
            entries.append(SourceEntry(c.name, text, "\n".join(c.comments) or None))
        _left_alone_note(path, doc, "left alone", push=True)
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
        """Set the text of each translated `<string>` and `<plurals>` (`plurals` is the
        export's `{key: {cldr category: text}}`); write the file only if it changed.
        The categories come from the export itself. A `<plurals>` whose file has a category
        the export lacks AND the language uses (or a language the table does not know) is
        left as it is, with a warning, because replacing its items would delete a translated
        form; a category the language never uses is replaced. Returns the held keys, so pull
        does not count them as written."""
        plurals = plurals or {}
        if self._is_source(locale) or (source_locale is not None and locale == source_locale):
            print(
                f"warning: {locale} is the source locale; nothing written to "
                f"{self.path_for_locale(root, self.source_locale)}",
                file=sys.stderr,
            )
            return []
        target = self.path_for_locale(root, locale)
        source: Doc | None = None
        if source_locale is not None:
            src_path = self.path_for_locale(root, source_locale)
            if src_path.is_file():
                source = load(src_path)

        tgt: Doc | None = None
        if target.is_file() and target.read_bytes().strip():
            tgt = load(target)
        if tgt is None and source is None:
            print(
                f"warning: {locale}: {target} does not exist and there is no source file "
                f"to create it from; nothing written",
                file=sys.stderr,
            )
            return []
        # The document the strings are read against and the one whose root is used.
        base = tgt if tgt is not None else source
        assert base is not None
        tgt_strings = tgt.strings() if tgt is not None else {}
        # Names the target has only as something else: a plural, an array, a product variant.
        tgt_other = (
            {c.name for c in tgt.children if c.name and (c.tag != "string" or "product" in c.attrs)}
            if tgt else set()
        )
        src_strings = source.strings() if source is not None else {}
        used = used_plural_categories(locale, language)
        tgt_plurals = tgt.plurals() if tgt is not None else {}
        src_plurals = source.plurals() if source is not None else {}
        # Names the target has as something other than a plural.
        tgt_not_plural = (
            {c.name for c in tgt.children if c.name and c.tag != "plurals"} if tgt else set()
        )

        skipped: list[str] = []
        commented: list[str] = []
        dropped: dict[str, list[str]] = {}  # plural -> dead forms its rewrite removes
        held: list[tuple[str, list[str]]] = []  # plural, its on-disk forms the export lacks
        refused: list[tuple[str, str]] = []
        unwritable: list[tuple[str, str]] = []
        edits: list[tuple[int, int, bytes]] = []
        new: dict[str, str] = {}
        new_plurals: dict[str, list[tuple[str, str]]] = {}
        ns_add: dict[str, str] = {}  # prefix -> declaration to add to the target root
        have_ns = _declared(base)
        source_ns = _declared(source) if source is not None else {}

        def build(
            key: str, text: str, ref_dec: Decoded, cdata: bool, own: dict[str, str],
            avail: dict[str, str],
        ) -> str | None:
            """The element content for `text`, or None (and `unwritable` says why).

            `own` are the declarations the written element's start tag already has, `avail`
            the ones that can be copied from the source when the content needs more. The
            prefixes it needs are added to `ns_add`.
            """
            if "<!DOCTYPE" in text or "<!ENTITY" in text:
                # The file would be refused on every later read.
                unwritable.append((key, "contains a DOCTYPE or entity declaration"))
                return None
            if cdata and "]]>" in text:
                unwritable.append((key, "contains ]]>, which cannot sit in CDATA"))
                return None
            content = encode_text(text, ref_dec.tags, cdata)
            # Prefixes the written element can see: the target root, the element's own start
            # tag (the copied source element's, when the file is created from the source) and
            # the tags in the content. Anything else is taken from the source and put on the
            # target root.
            missing = (
                set()
                if cdata
                else _used_prefixes(content)
                - set(have_ns) - set(ns_add) - set(own) - _local_prefixes(content)
            )
            unbound = sorted(p for p in missing if p not in avail)
            if unbound:
                unwritable.append(
                    (key, f"uses the namespace prefix {unbound[0]!r}, which no file declares")
                )
                return None
            extra = " ".join([*ns_add.values(), *(avail[p] for p in sorted(missing))])
            if decode_inner(content).text != text or not _well_formed(
                base, content, extra, " ".join(own.values())
            ):
                unwritable.append((key, "tags are not properly nested"))
                return None
            if not cdata and _nested_xliff(content):
                unwritable.append((key, "xliff:g tags are nested, which aapt2 rejects"))
                return None
            for p in sorted(missing):
                ns_add[p] = avail[p]
            return content

        for key, text in translations.items():
            if not isinstance(text, str) or not text.strip():
                skipped.append(key)
                continue
            t = tgt_strings.get(key)
            s = src_strings.get(key)
            if s is not None and source is not None and source.kind(s) != "ok":
                skipped.append(key)
                continue
            if t is not None:
                assert tgt is not None
                if tgt.kind(t) != "ok":
                    skipped.append(key)
                    continue
            elif key in tgt_other or s is None:
                skipped.append(key)
                continue
            # What the translation is checked against, and how it is written.
            ref_doc, ref = (source, s) if s is not None and source is not None else (tgt, t)
            assert ref_doc is not None and ref is not None
            ref_dec = ref_doc.decoded(ref)
            if t is not None:
                assert tgt is not None
                cur = tgt.decoded(t)
                if text == cur.text:
                    continue
                if cur.has_comment:
                    # Rewriting the content would drop the comment.
                    commented.append(key)
                    continue
                cdata = cur.only_cdata or (ref_doc is source and ref_dec.cdata_special)
            else:
                cdata = ref_dec.only_cdata
            # Placeholders are checked when the source is a format string; aapt2's own
            # non-positional rule follows the element being written (the target's attribute,
            # else the source's).
            why = _drift(
                ref_dec,
                text,
                _is_formatted(ref.attrs),
                _is_formatted((t if t is not None else ref).attrs),
            )
            if why:
                refused.append((key, why))
                continue
            own: dict[str, str] = {}
            if t is not None:
                assert tgt is not None
                own = _element_decls(tgt, t)
            elif tgt is None and s is not None and source is not None:
                own = _element_decls(source, s)
            avail = dict(source_ns)
            if s is not None and source is not None:
                avail.update(_element_decls(source, s))
            content = build(key, text, ref_dec, cdata, own, avail)
            if content is None:
                continue
            if t is not None:
                assert tgt is not None
                body = content.encode("utf-8")
                if t.self_closing:
                    edits.append((t.start, t.end, _expand(tgt, t) + body + b"</string>"))
                else:
                    edits.append((t.cstart, t.cend, body))
            else:
                new[key] = content

        for key, forms in plurals.items():
            if (
                not isinstance(forms, dict)
                or "other" not in forms
                or any(
                    c not in CLDR_ORDER or not isinstance(t, str) or not t.strip()
                    for c, t in forms.items()
                )
            ):
                skipped.append(key)
                continue
            tp = tgt_plurals.get(key)
            sp = src_plurals.get(key)
            if sp is not None and source is not None and source.kind(sp, push=True) != "plural":
                skipped.append(key)
                continue
            if tp is not None:
                assert tgt is not None
                if tgt.kind(tp) != "plural":
                    skipped.append(key)
                    continue
            elif key in tgt_not_plural or sp is None:
                skipped.append(key)
                continue
            ref_doc, ref = (source, sp) if sp is not None and source is not None else (tgt, tp)
            assert ref_doc is not None and ref is not None
            ref_items = ref_doc.items(ref) or []
            ref_forms = {it.quantity: ref_doc.item_decoded(it) for it in ref_items}
            if "other" not in ref_forms or any(d.reference for d in ref_forms.values()):
                skipped.append(key)
                continue
            cats = [c for c in CLDR_ORDER if c in forms]
            cur_items: dict[str | None, Item] = {}
            if tp is not None:
                assert tgt is not None
                tp_items = tgt.items(tp) or []
                cur_items = {it.quantity: it for it in tp_items}
                if any(set(it.attrs) - {"quantity"} for it in tp_items) or len(cur_items) != len(
                    tp_items
                ):
                    # Replacing the items would drop an attribute, or merge repeated ones.
                    unwritable.append((
                        key,
                        "an <item> has attributes other than quantity"
                        if any(set(i.attrs) - {"quantity"} for i in tp_items)
                        else "a quantity is repeated",
                    ))
                    continue
                if {q: tgt.item_decoded(it).text for q, it in cur_items.items()} == forms:
                    continue
                extra = [q for q in CLDR_ORDER if q in cur_items and q not in forms]
                # A form the language never uses (`zero` in Russian) is dead weight and is
                # replaced as before; one it does use would be lost, so the key is held.
                if extra and (used is None or any(q in used for q in extra)):
                    held.append((key, extra))
                    continue
                if extra:
                    dropped[key] = extra
                if b"<!--" in tgt.data[tp.cstart : tp.cend]:
                    commented.append(key)
                    continue
            ref_attrs_formatted = _is_formatted(ref.attrs)
            target_formatted = _is_formatted((tp if tp is not None else ref).attrs)
            own = _element_decls(tgt, tp) if tp is not None and tgt is not None else {}
            if tp is None and tgt is None and sp is not None and source is not None:
                own = _element_decls(source, sp)
            avail = dict(source_ns)
            if sp is not None and source is not None:
                avail.update(_element_decls(source, sp))
            written: list[tuple[str, str]] = []
            failed = False
            for cat in cats:
                # `other` is held to the source's `other`. Any other category is too: the source
                # language's `one` ("One file") says nothing about a language whose `one`
                # covers more numbers, so only an added placeholder or tag is refused.
                ref_dec = ref_forms["other"]
                text = forms[cat]
                why = _drift(
                    ref_dec, text, ref_attrs_formatted, target_formatted,
                    allow_dropped_placeholders=cat != "other",
                )
                if why:
                    refused.append((key, f"{cat}: {why}"))
                    failed = True
                    break
                cur_item = cur_items.get(cat)
                cdata = (
                    tgt.item_decoded(cur_item).only_cdata
                    if cur_item is not None and tgt is not None
                    else ref_dec.only_cdata
                ) or (ref_doc is source and ref_dec.cdata_special)
                content = build(f"{key}[{cat}]", text, ref_dec, cdata, own, avail)
                if content is None:
                    failed = True
                    break
                written.append((cat, content))
            if failed:
                continue
            if tp is not None:
                assert tgt is not None
                edits.append(_plural_edit(tgt, tp, written, sp, source))
                if key in dropped:
                    forms = ", ".join(f"`{q}`" for q in dropped[key])
                    print(
                        f"note: {locale}: {key!r}: dropped {forms}, which "
                        f"{language or locale} never uses",
                        file=sys.stderr,
                    )
            else:
                new_plurals[key] = written

        if skipped or commented:
            reasons: list[str] = []
            if skipped:
                shown = ", ".join(repr(k) for k in sorted(skipped)[:5])
                reasons.append(
                    f"no matching translatable <string> or <plurals> in {target} or the source "
                    f"file, "
                    f"or the translation was empty ({shown})"
                )
            if commented:
                shown = ", ".join(repr(k) for k in sorted(commented)[:5])
                reasons.append(f"{shown}: the element has a comment inside")
            print(
                f"warning: {locale}: left {len(skipped) + len(commented)} key(s) unwritten: "
                f"{'; '.join(reasons)}. Fix the file, then run pull --full to fetch them again.",
                file=sys.stderr,
            )
        for key, extra in held[:5]:
            print(held_warning(locale, language or locale, key, extra), file=sys.stderr)
        if len(held) > 5:
            print(f"warning: {locale}: and {len(held) - 5} more plural(s) left untouched",
                  file=sys.stderr)
        for items, lead in (
            (refused, "that drop or add a placeholder or tag"),
            (unwritable, "that cannot be written as valid Android XML"),
        ):
            if items:
                shown = ", ".join(f"{k!r} ({why})" for k, why in items[:5])
                more = f" and {len(items) - 5} more" if len(items) > 5 else ""
                print(
                    f"warning: {locale}: refused {len(items)} translation(s) {lead}: "
                    f"{shown}{more}",
                    file=sys.stderr,
                )
        if tgt is not None:
            _left_alone_note(target, tgt, "left alone")

        if tgt is None:
            assert source is not None
            out = self._create(source, new, new_plurals)
            if out is None:
                return [k for k, _ in held]
            _left_alone_note(target, source, "left out")
        else:
            out = self._edit(tgt, source, edits, new, list(ns_add.values()), new_plurals)
            if out is None:
                return [k for k, _ in held]
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.name}.tmp"
        tmp_path.write_bytes(out)
        os.replace(tmp_path, target)
        return [k for k, _ in held]

    @staticmethod
    def _new_element(src_child: Child, name: str, content: str) -> bytes:
        formatted = src_child.attrs.get("formatted")
        extra = f' formatted="{_xml_attr(formatted)}"' if formatted is not None else ""
        return f'<string name="{_xml_attr(name)}"{extra}>{content}</string>'.encode()

    @staticmethod
    def _create(
        source: Doc, new: dict[str, str], new_plurals: dict[str, list[tuple[str, str]]]
    ) -> bytes | None:
        """A target from the source's bytes: only the translated strings and plurals, tags
        verbatim."""
        data = source.data
        out = bytearray(data[: source.root_cstart])
        count = 0
        for c in source.children:
            is_plural = c.tag == "plurals" and c.name in new_plurals
            if not is_plural and (c.tag != "string" or c.name not in new or "product" in c.attrs):
                continue
            ws_start = c.lead
            while ws_start > 0 and data[ws_start - 1 : ws_start] in (b" ", b"\t", b"\r", b"\n"):
                ws_start -= 1
            if is_plural:
                items = source.items(c) or []
                xml = [_item_xml(q, t) for q, t in new_plurals[c.name or ""]]
                out += (
                    data[ws_start : items[0].start]
                    + _items_separator(source, c, items).join(xml)
                    + data[items[-1].end : c.end]
                )
                count += 1
                continue
            body = new[c.name].encode("utf-8")
            if c.self_closing:
                out += data[ws_start : c.start] + _expand(source, c) + body + b"</string>"
            else:
                out += data[ws_start : c.cstart] + body + data[c.cend : c.end]
            count += 1
        if not count:
            return None
        body = data[source.root_cstart : source.root_cend]
        out += body[len(body.rstrip()) :] + data[source.root_cend :]
        return bytes(out)

    @staticmethod
    def _edit(
        tgt: Doc,
        source: Doc | None,
        edits: list[tuple[int, int, bytes]],
        new: dict[str, str],
        ns_decls: list[str] | None = None,
        new_plurals: dict[str, list[tuple[str, str]]] | None = None,
    ) -> bytes | None:
        """The target's bytes with the changed strings replaced and the new ones inserted."""
        eol = tgt.eol.encode()
        decl = b"".join(b" " + d.encode("utf-8") for d in ns_decls or [])
        if decl and not tgt.root_self_closing:
            # Only the start tag of `<resources>` changes: the declarations go in before `>`.
            pos = tgt.root_cstart - 1
            while tgt.data[pos - 1 : pos] in (b" ", b"\t", b"\r", b"\n"):
                pos -= 1
            edits.append((pos, pos, decl))
        new_plurals = new_plurals or {}
        if new or new_plurals:
            assert source is not None
            tgt_strings = tgt.strings()
            tgt_plurals = tgt.plurals()
            step = next(
                (st for p in tgt_plurals.values() if (st := _item_step(tgt, p)) is not None), None
            )
            groups: dict[int, list[bytes]] = {}
            indents: dict[int, bytes] = {}
            first = tgt.children[0] if tgt.children else None
            root_indent = _indent_of(tgt.data, first) if first is not None else b"    "
            anchor = tgt.root_cstart
            indents[anchor] = root_indent
            for c in source.children:
                if c.tag == "plurals" and c.name is not None:
                    # Plurals are anchors too: a new string can follow one, and the other way.
                    if c.name in tgt_plurals:
                        anchor = tgt_plurals[c.name].end
                        indents.setdefault(anchor, _indent_of(tgt.data, tgt_plurals[c.name]))
                    elif c.name in new_plurals:
                        groups.setdefault(anchor, []).append(
                            _new_plural_element(
                                source, c, new_plurals[c.name], eol, indents[anchor], step
                            )
                        )
                    continue
                if c.tag != "string" or c.name is None or "product" in c.attrs:
                    continue
                if c.name in tgt_strings:
                    t = tgt_strings[c.name]
                    anchor = t.end
                    indents.setdefault(anchor, _indent_of(tgt.data, t))
                elif c.name in new:
                    groups.setdefault(anchor, []).append(
                        AndroidFiles._new_element(c, c.name, new[c.name])
                    )
            for pos, elements in groups.items():
                inserted = b"".join(eol + indents[pos] + e for e in elements)
                if tgt.root_self_closing:
                    # `<resources .../>`: open it in place, keeping its attributes.
                    head = _root_tag(tgt) + decl + b">"
                    edits.append(
                        (tgt.root_start, tgt.root_cstart,
                         head + inserted + eol + b"</resources>")
                    )
                else:
                    edits.append((pos, pos, inserted))
        if not edits:
            return None
        out = bytearray(tgt.data)
        for start, end, body in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            out[start:end] = body
        return bytes(out)
