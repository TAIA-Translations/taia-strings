"""Apple `.strings` files (taia-ops #594): reader and writer.

One file per locale, found by a `path` pattern with `{locale}`
(`{locale}.lproj/Localizable.strings`). The folder is the Taia locale as written
(`de`, `pt-BR`, `zh-Hans`, `sr-Latn`): Apple uses BCP 47 style names directly. The source is
the source locale's file, or `Base.lproj` when the project keeps its source strings there.
Pull never writes into either.

The server key is the left-hand side of `"key" = "value";`. The comment(s) directly above an
entry (no blank line between) go to Taia as context. A comment separated from the entry by a
blank line is a file header and belongs to nobody.

Parsing follows what Apple's own reader accepts: any whitespace between tokens, `/* */` and
`//` comments, unquoted keys and values made of `[A-Za-z0-9_.-]`, and the escapes `\\"` `\\\\`
`\\n` `\\t` `\\r` `\\0` `\\'` `\\Uxxxx` (a UTF-16 surrogate pair written as two `\\U` escapes
is one character). An unknown escape keeps the character after the backslash. A syntax error
refuses the file, naming it and the line. A key that appears twice sends its last value (the
one iOS uses) and says so on stderr.

Files are UTF-8 (with or without BOM) or UTF-16 with a BOM, which is what Xcode exports. Each
file's encoding, BOM and dominant line ending are remembered and pull writes them back
unchanged; a file created by pull copies the source's. UTF-16 without a BOM is refused.

Pull never regenerates a file from server state. It replaces only the value token of each
entry Taia has a translation for and writes the file only if something changed, so comments,
spacing and every other entry stay byte-identical. A key the target lacks goes after the
nearest preceding source key (with the source's comment above it), or at the top, after the
header, if none precedes. A missing target file is created from the source file with the
untranslated entries (and their comments) left out. Keys the target has and the source no
longer does are left alone.

A translation whose printf placeholders (`%@`, `%1$@`, `%d`, `%lld`, `%.2f`, ...) differ from
the source's, as a multiset, is refused: it is not written and the key is named on stderr.
`%%` is not a placeholder.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ..errors import ConfigError
from .code_json import SourceEntry, SourceScan

DEFAULT_PATH = "{locale}.lproj/Localizable.strings"
LOCALE_PLACEHOLDER = "{locale}"
BASE = "Base"

# CoreFoundation's old-style plist set. Comments are only recognised between tokens.
_UNQUOTED = re.compile(r"[A-Za-z0-9_.\-$:/]+")
_BREAK = re.compile(r"\r\n|\r|\n")
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_HEX4 = re.compile(r"[0-9A-Fa-f]{4}")
_SIMPLE_ESCAPES = {
    "n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v",
    '"': '"', "\\": "\\", "'": "'",
}
# printf conversions as Foundation reads them. No space flag, so "100 % de" is not one.
_PLACEHOLDER = re.compile(
    r"%(?:\d+\$)?[-#+0]*(?:\d+|\*)?(?:\.(?:\d+|\*))?(?:hh|h|ll|l|q|L|z|t|j)?[@diuoxXfFeEgGaAcCsSpDUO]"
)


def validate_pattern(pattern: str) -> str:
    """Check a `path` pattern from the config; return it unchanged, or raise."""
    example = DEFAULT_PATH
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError(f"path must be a non-empty string such as {example!r}")
    p = PurePosixPath(pattern)
    if p.is_absolute() or ".." in p.parts or "\\" in pattern:
        raise ConfigError(
            f"path {pattern!r} must be relative to --dir, use '/' and never '..'"
        )
    if "{qualifier}" in pattern:
        raise ConfigError(
            f"path {pattern!r}: format 'ios-strings' uses {{locale}}, not {{qualifier}}; "
            f"write {example!r}"
        )
    if pattern.count(LOCALE_PLACEHOLDER) != 1:
        raise ConfigError(
            f"path {pattern!r} must contain {{locale}} exactly once, "
            f"for example {example!r}"
        )
    if not pattern.endswith(".strings"):
        raise ConfigError(f"path {pattern!r} must end in .strings")
    if "*" in pattern:
        raise ConfigError(
            f"path {pattern!r}: format 'ios-strings' reads one file per locale, no '*'"
        )
    return pattern


# --- reading the file ---------------------------------------------------------


@dataclass
class Entry:
    key: str
    value: str
    start: int  # first character of the key token
    end: int  # just after the `;`
    vstart: int  # the value token, quotes included
    vend: int
    lead: int  # start of the comments attached above it (== start when none)
    comments: list[str] = field(default_factory=list)
    # End of the same-line comment after the `;` (== end when there is none).
    tail_end: int = 0
    # That same-line comment, markers stripped. Context only when nothing is above the entry.
    trailing: str | None = None

    def __post_init__(self) -> None:
        self.tail_end = self.tail_end or self.end


@dataclass
class Doc:
    path: Path | str
    text: str
    encoding: str  # "utf-8", "utf-16-le" or "utf-16-be"
    bom: bool
    eol: str
    entries: list[Entry]
    # End of the last header comment before the first entry, or None.
    header_end: int | None
    duplicates: list[str]

    def by_key(self) -> dict[str, Entry]:
        """Each key's last entry: iOS uses the last value."""
        return {e.key: e for e in self.entries}

    def unique(self) -> list[Entry]:
        """The last entry of each key, in the order the keys first appear."""
        last = self.by_key()
        seen: set[str] = set()
        out = []
        for e in self.entries:
            if e.key not in seen:
                seen.add(e.key)
                out.append(last[e.key])
        return out

    def encode(self, text: str) -> bytes:
        bom = {"utf-8": b"\xef\xbb\xbf", "utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}
        return (bom[self.encoding] if self.bom else b"") + text.encode(self.encoding)


def _breaks(text: str, start: int, end: int) -> int:
    """Line breaks (CRLF, CR or LF) in text[start:end]."""
    return len(_BREAK.findall(text, start, end))


def _line_of(text: str, pos: int) -> int:
    return _breaks(text, 0, pos) + 1


def decode_bytes(data: bytes, path: Path | str) -> tuple[str, str, bool]:
    """(text, encoding, has_bom). UTF-8 or UTF-16 with a BOM; a BOM-less UTF-16 is refused."""
    try:
        if data.startswith(b"\xef\xbb\xbf"):
            return data[3:].decode("utf-8"), "utf-8", True
        if data.startswith(b"\xff\xfe"):
            return data[2:].decode("utf-16-le"), "utf-16-le", True
        if data.startswith(b"\xfe\xff"):
            return data[2:].decode("utf-16-be"), "utf-16-be", True
        if b"\x00" in data:
            raise ConfigError(
                f"{path}: looks like UTF-16 without a byte order mark; save it as UTF-8 or "
                f"UTF-16 with a BOM"
            )
        return data.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path}: not valid UTF-8 or UTF-16 text ({e.reason})") from None


def _dominant_eol(text: str) -> str:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    if crlf > lf and crlf >= cr:
        return "\r\n"
    return "\r" if cr > lf else "\n"


def _comment_text(raw: str) -> str:
    if raw.startswith("/*"):
        return raw[2:-2].strip()
    return raw[2:].strip()


def parse(data: bytes, path: Path | str) -> Doc:
    text, encoding, bom = decode_bytes(data, path)
    n = len(text)
    entries: list[Entry] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    pending: list[tuple[int, int, str]] = []  # attached-candidate comments: start, end, text
    detached_end: int | None = None
    header_end: int | None = None

    def fail(pos: int, msg: str) -> ConfigError:
        if pos >= n:  # the end of the file: report the last line that has something on it
            pos = max(len(text.rstrip()) - 1, 0)
        return ConfigError(f"{path}: line {_line_of(text, pos)}: {msg}")

    def skip(i: int, collect: bool) -> int:
        """Skip whitespace and comments from `i`; comments go to `pending` when `collect`."""
        nonlocal detached_end
        while i < n:
            c = text[i]
            if c.isspace():
                i += 1
            elif text.startswith("/*", i):
                j = text.find("*/", i + 2)
                if j < 0:
                    raise fail(i, "unterminated /* comment")
                if collect:
                    if pending and _breaks(text, pending[-1][1], i) >= 2:
                        detached_end = pending[-1][1]
                        pending.clear()
                    pending.append((i, j + 2, _comment_text(text[i : j + 2])))
                i = j + 2
            elif text.startswith("//", i):
                m = _BREAK.search(text, i)
                j = n if m is None else m.start()
                raw = text[i:j]
                if collect:
                    if pending and _breaks(text, pending[-1][1], i) >= 2:
                        detached_end = pending[-1][1]
                        pending.clear()
                    pending.append((i, i + len(raw), _comment_text(raw)))
                i = j
            else:
                break
        return i

    def token(i: int, what: str) -> tuple[str, int]:
        """Read a quoted or unquoted string at `i`; return (value, end)."""
        if i >= n:
            raise fail(n, f"unexpected end of file, expected {what}")
        if text[i] == '"':
            out: list[str] = []
            j = i + 1
            while True:
                if j >= n:
                    raise fail(i, "unterminated string")
                c = text[j]
                if c == '"':
                    return "".join(out), j + 1
                if c != "\\":
                    out.append(c)
                    j += 1
                    continue
                j += 1
                if j >= n:
                    raise fail(i, "unterminated string")
                e = text[j]
                if e == "U":
                    m = _HEX4.match(text, j + 1)
                    if not m:
                        raise fail(j - 1, "\\U needs four hex digits")
                    code = int(m.group(), 16)
                    j += 5
                    if 0xD800 <= code < 0xDC00 and text.startswith("\\U", j):
                        m2 = _HEX4.match(text, j + 2)
                        low = int(m2.group(), 16) if m2 else 0
                        if 0xDC00 <= low < 0xE000:
                            code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                            j += 6
                    if 0xD800 <= code < 0xE000:
                        code = 0xFFFD  # a lone surrogate cannot be stored in UTF-8
                    out.append(chr(code))
                elif e in "01234567":
                    k = j
                    while k < n and k < j + 3 and text[k] in "01234567":
                        k += 1
                    out.append(chr(int(text[j:k], 8)))
                    j = k
                else:
                    out.append(_SIMPLE_ESCAPES.get(e, e))
                    j += 1
        m = _UNQUOTED.match(text, i)
        if not m:
            raise fail(i, f"expected {what}, found {text[i]!r}")
        return m.group(), m.end()

    i = 0
    while True:
        i = skip(i, True)
        if i >= n:
            break
        start = i
        key, i = token(i, "a key")
        i = skip(i, False)
        if i >= n or text[i] != "=":
            raise fail(i, "expected '=' after the key")
        i = skip(i + 1, False)
        vstart = i
        value, vend = token(i, "a value")
        i = skip(vend, False)
        if i >= n or text[i] != ";":
            raise fail(i, "expected ';' after the value")
        i += 1
        end = i
        # A comment that starts on the same line as the `;` belongs to this entry.
        t = i
        while t < n and text[t] in " \t":
            t += 1
        if text.startswith("//", t):
            m = _BREAK.search(text, t)
            j = n if m is None else m.start()
            i = t + len(text[t:j].rstrip())  # not the spaces before the line break
        elif text.startswith("/*", t):
            close = text.find("*/", t + 2)
            if close < 0:
                raise fail(t, "unterminated /* comment")
            i = close + 2
        trailing = _comment_text(text[t:i]) if i > end else None
        if pending and _breaks(text, pending[-1][1], start) >= 2:
            detached_end = pending[-1][1]
            pending.clear()
        if not entries:
            header_end = detached_end
        lead = pending[0][0] if pending else start
        entries.append(
            Entry(key, value, start, end, vstart, vend, lead, [c[2] for c in pending], i, trailing)
        )
        if key in seen and key not in duplicates:
            duplicates.append(key)
        seen.add(key)
        pending.clear()
    return Doc(path, text, encoding, bom, _dominant_eol(text), entries, header_end, duplicates)


def load(path: Path) -> Doc:
    return parse(path.read_bytes(), path)


# --- writing values -----------------------------------------------------------


def encode_value(text: str) -> str:
    """A quoted string token for `text`. Non-ASCII stays literal."""
    out = ['"']
    for c in text:
        if c == "\\":
            out.append("\\\\")
        elif c == '"':
            out.append('\\"')
        elif c == "\n":
            out.append("\\n")
        elif c == "\t":
            out.append("\\t")
        elif unicodedata.category(c) in ("Cc", "Zl", "Zp"):
            out.append(f"\\U{ord(c):04X}")
        else:
            out.append(c)
    out.append('"')
    return "".join(out)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace `path` with `data` through a temp file in the same folder, keeping its mode.

    The temp file is removed if anything fails. A new file gets the mode a plain `open` would
    (0o666 minus the umask), not the 0o600 `mkstemp` starts with.
    """
    path = Path(os.path.realpath(path))  # a symlink is written through, never replaced
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    else:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def placeholders(text: str) -> Counter[str]:
    return Counter(_PLACEHOLDER.findall(text.replace("%%", "")))


def _drift(source: str, translation: str) -> str | None:
    want, got = placeholders(source), placeholders(translation)
    problems = [f"missing {p}" for p in sorted((want - got).elements())]
    problems += [f"extra {p}" for p in sorted((got - want).elements())]
    return ", ".join(problems) or None


# --- layout helpers -----------------------------------------------------------


def _indent_of(doc: Doc, entry: Entry) -> str:
    line_start = max(doc.text.rfind("\n", 0, entry.lead), doc.text.rfind("\r", 0, entry.lead)) + 1
    lead_ws = doc.text[line_start : entry.lead]
    return lead_ws if not lead_ws.strip() else ""


def _blank_lines_between(doc: Doc) -> bool:
    """Whether the file's entries are mostly separated by a blank line."""
    blank = tight = 0
    for a, b in zip(doc.entries, doc.entries[1:], strict=False):
        if _breaks(doc.text, a.tail_end, b.lead) >= 2:
            blank += 1
        else:
            tight += 1
    return blank > tight


def _comment_block(source: Doc, entry: Entry, eol: str, indent: str) -> str:
    """The source's comments above `entry`, verbatim, in the target's line ending."""
    if entry.lead == entry.start:
        return ""
    raw = source.text[entry.lead : entry.start].rstrip()
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\n", eol + indent)
    return raw + eol + indent


def _new_entry(source: Doc, src: Entry, value: str, eol: str, indent: str) -> str:
    return _comment_block(source, src, eol, indent) + f"{encode_value(src.key)} = {value};"


class IosStrings:
    """The file layout one `path` pattern describes."""

    def __init__(self, pattern: str, source_locale: str = "en"):
        self.pattern = validate_pattern(pattern)
        self.source_locale = source_locale

    @staticmethod
    def _norm(locale: str) -> str:
        return locale.replace("_", "-").lower()

    def _is_source(self, locale: str) -> bool:
        return self._norm(locale) == self._norm(self.source_locale)

    def _path(self, root: str | Path, folder: str) -> Path:
        return Path(root) / self.pattern.replace(LOCALE_PLACEHOLDER, folder)

    def path_for_locale(self, root: str | Path, locale: str) -> Path:
        """The locale's file. For the source locale, `Base.lproj` when its own is missing."""
        bad = not isinstance(locale, str) or not locale
        if bad or "/" in locale or "\\" in locale or ".." in locale:
            raise ConfigError(f"locale {locale!r} cannot be used as a folder name")
        path = self._path(root, locale)
        if self._is_source(locale) and not path.is_file():
            base = self._path(root, BASE)
            if base.is_file():
                return base
        return path

    def source_present(self, root: str | Path, locale: str) -> bool:
        return self.path_for_locale(root, locale).is_file()

    # --- push -----------------------------------------------------------------

    def scan_source(
        self, root: str | Path, locale: str, include_theme: bool = False
    ) -> SourceScan:
        path = self.path_for_locale(root, locale)
        if not path.is_file():
            return SourceScan([], [])
        doc = load(path)
        if doc.duplicates:
            shown = ", ".join(repr(k) for k in doc.duplicates[:5])
            more = f" and {len(doc.duplicates) - 5} more" if len(doc.duplicates) > 5 else ""
            print(
                f"note: {path}: {len(doc.duplicates)} key(s) appear more than once "
                f"({shown}{more}); the last value is sent, as iOS uses it",
                file=sys.stderr,
            )
        entries: list[SourceEntry] = []
        for e in doc.unique():
            if not e.value.strip():
                continue
            entries.append(SourceEntry(e.key, e.value, "\n".join(e.comments) or e.trailing or None))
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
    ) -> None:
        """Set the value of each translated entry; write the file only if it changed."""
        if (
            self._is_source(locale)
            or self._norm(locale) == self._norm(BASE)
            or (source_locale is not None and locale == source_locale)
        ):
            print(
                f"warning: {locale} is the source locale; nothing written to "
                f"{self.path_for_locale(root, self.source_locale)}",
                file=sys.stderr,
            )
            return
        target = self.path_for_locale(root, locale)
        src_path = self.path_for_locale(root, source_locale or self.source_locale)
        source = load(src_path) if src_path.is_file() else None
        tgt = load(target) if target.is_file() and target.read_bytes().strip() else None
        if source is None:
            print(
                f"warning: {locale}: no source file ({src_path}) to check the translations "
                f"against; nothing written",
                file=sys.stderr,
            )
            return

        src_by_key = source.by_key()
        tgt_by_key = tgt.by_key() if tgt is not None else {}
        skipped: list[str] = []
        refused: list[tuple[str, str]] = []
        unwritable: list[str] = []
        edits: list[tuple[int, int, str]] = []
        new: dict[str, str] = {}
        for key, text in translations.items():
            src = src_by_key.get(key)
            if src is None or not isinstance(text, str) or not text.strip():
                skipped.append(key)
                continue
            if _LONE_SURROGATE.search(text):
                unwritable.append(key)
                continue
            why = _drift(src.value, text)
            if why:
                refused.append((key, why))
                continue
            cur = tgt_by_key.get(key)
            if cur is None:
                new[key] = text
            elif cur.value != text:
                edits.append((cur.vstart, cur.vend, encode_value(text)))

        if skipped:
            shown = ", ".join(repr(k) for k in sorted(skipped)[:5])
            print(
                f"warning: {locale}: left {len(skipped)} key(s) unwritten: no matching key in "
                f"{src_path}, or the translation was empty ({shown}). Fix the file, then run "
                f"pull --full to fetch them again.",
                file=sys.stderr,
            )
        if unwritable:
            shown = ", ".join(repr(k) for k in unwritable[:5])
            print(
                f"warning: {locale}: skipped {len(unwritable)} translation(s) that contain a "
                f"lone surrogate and cannot be stored as text: {shown}",
                file=sys.stderr,
            )
        if refused:
            shown = ", ".join(f"{k!r} ({why})" for k, why in refused[:5])
            more = f" and {len(refused) - 5} more" if len(refused) > 5 else ""
            print(
                f"warning: {locale}: refused {len(refused)} translation(s) that drop or add "
                f"a placeholder: {shown}{more}",
                file=sys.stderr,
            )

        if tgt is None:
            out = self._create(source, new)
        else:
            out = self._edit(tgt, source, edits, new)
        if out is None:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(target, out)

    @staticmethod
    def _create(source: Doc, new: dict[str, str]) -> bytes | None:
        """A target from the source's text: only the translated entries, values replaced."""
        text = source.text
        keep = {id(e): e for e in source.unique() if e.key in new}
        if not keep:
            return None
        edits: list[tuple[int, int, str]] = []
        removals: list[tuple[int, int]] = []
        for idx, e in enumerate(source.entries):
            if id(e) in keep:
                edits.append((e.vstart, e.vend, encode_value(new[e.key])))
                continue
            if idx == 0 and source.header_end is not None:
                # Keep the blank line after the header, or the header becomes the next
                # entry's comment: take the whitespace after the entry instead of before.
                end = e.tail_end
                while end < len(text) and text[end].isspace():
                    end += 1
                removals.append((e.lead, end))
                continue
            # Walk back over whitespace, but never into the previous entry or its comment.
            # If something else follows on this line, take only the entry and the spaces
            # after it: taking the line break would glue that remainder onto the previous
            # line, where a // comment swallows it.
            floor = source.entries[idx - 1].tail_end if idx else 0
            eol = e.tail_end
            while eol < len(text) and text[eol] in " \t":
                eol += 1
            if eol < len(text) and text[eol] not in "\r\n":
                removals.append((e.lead, eol))
                continue
            ws = e.lead
            while ws > floor and text[ws - 1].isspace():
                ws -= 1
            removals.append((ws, e.tail_end))
        merged: list[list[int]] = []
        for start, end in sorted(removals):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        edits += [(a, b, "") for a, b in merged]
        out = text
        for start, end, body in sorted(edits, key=lambda x: (x[0], x[1]), reverse=True):
            out = out[:start] + body + out[end:]
        if not text[:1].isspace():
            out = out.lstrip()  # the first entry was dropped: its trailing gap is not a header
        return source.encode(out)

    @staticmethod
    def _edit(
        tgt: Doc, source: Doc, edits: list[tuple[int, int, str]], new: dict[str, str]
    ) -> bytes | None:
        """The target with changed values replaced and the new entries inserted."""
        eol = tgt.eol
        if new:
            blank = _blank_lines_between(tgt)
            tgt_by_key = tgt.by_key()
            first = tgt.entries[0] if tgt.entries else None
            default_indent = _indent_of(tgt, first) if first is not None else ""
            groups: dict[int, list[str]] = {}
            anchor: int | None = None  # None: before the first entry (or the file's end)
            indent = default_indent
            top: list[str] = []
            for s in source.unique():
                if s.key in tgt_by_key:
                    t = tgt_by_key[s.key]
                    anchor = t.tail_end
                    indent = _indent_of(tgt, t)
                elif s.key in new:
                    block = _new_entry(source, s, encode_value(new[s.key]), eol, indent)
                    if anchor is None:
                        top.append(block)
                    else:
                        groups.setdefault(anchor, []).append(
                            eol + (eol if blank else "") + indent + block
                        )
            if top:
                if first is None:
                    sep = "" if not tgt.text or tgt.text.endswith(("\n", "\r")) else eol
                    pos = len(tgt.text)
                    edits.append((pos, pos, sep + "".join(t + eol for t in top)))
                elif tgt.header_end is not None:
                    pos = tgt.header_end
                    body = "".join(eol + eol + t for t in top)
                    edits.append((pos, pos, body))
                else:
                    body = "".join(t + eol + (eol if blank else "") + default_indent for t in top)
                    edits.append((first.lead, first.lead, body))
            for pos, chunks in groups.items():
                edits.append((pos, pos, "".join(chunks)))
        if not edits:
            return None
        out = tgt.text
        for start, end, body in sorted(edits, key=lambda x: (x[0], x[1]), reverse=True):
            out = out[:start] + body + out[end:]
        if out == tgt.text:
            return None
        return tgt.encode(out)
