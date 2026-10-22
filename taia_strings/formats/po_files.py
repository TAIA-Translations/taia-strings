"""Gettext PO files (Django, WordPress, most Python and PHP apps): reader and writer.

One file per locale, found by a `path` pattern with `{locale}`
(`locale/{locale}/LC_MESSAGES/django.po`, `languages/plugin-{locale}.po`).

The source text is always `msgid`, never the source file's `msgstr`: in gettext
the msgid *is* the source-language string, and a source-locale PO usually has
every msgstr empty. The server key is `msgid`, or `msgctxt` + U+0004 + `msgid`
when the entry has a context, which is gettext's own convention (it is how a
compiled `.mo` file keys them too). `#.` extracted comments (the developer's
`# Translators:` notes) go to Taia as context, with the msgctxt when there is one.

Left alone, never pushed and never rewritten: the header (`msgid ""`), obsolete
entries (`#~`) and, until plurals are supported (taia-ops #481, #482), every
entry with `msgid_plural`. Push and pull both say how many plural entries they
skipped.

Pull never rewrites a file from server state. It reads the locale's file, sets
`msgstr` on the entries Taia has a translation for and writes the file back only
if something changed. Every entry it did not change stays byte-identical, so do
comments, flags, references and order. An entry marked `#, fuzzy` is overwritten
only by an approved translation (a plain pull, never `--preview`), and then
loses the fuzzy flag and its `#|` previous-msgid lines, as msgmerge would.
A key the target file lacks is added from the source file, after the nearest
entry that precedes it there. A missing target file is created from the source
file (a POT works: set `source_path`) with `Language:` set in the header;
entries Taia has no translation for get an empty msgstr.

Files must be UTF-8 (a POT's `charset=CHARSET` placeholder counts as UTF-8).
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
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


def _with_msgstr(entry: Entry, text: str, clear_fuzzy: bool) -> list[str]:
    """The entry's lines with msgstr set to `text`, the rest kept as they were."""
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
    return out + [ln + entry.eol for ln in _render("msgstr", text)]


def _set_msgstr(entry: Entry, text: str, clear_fuzzy: bool) -> None:
    """Rewrite `entry` in place with msgstr `text`, keeping its parsed fields in step."""
    lines = _with_msgstr(entry, text, clear_fuzzy)
    entry.msgstr_at = len(lines) - len(_render("msgstr", text))
    entry.lines = lines
    entry.msgstr = text
    if clear_fuzzy:
        entry.flags = [f for f in entry.flags if f != "fuzzy"]


def _header_with_language(header: Entry, locale: str) -> list[str]:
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
    # does not get it. No per-locale rule is invented: without the field,
    # gettext falls back to the Germanic default, and pull writes singulars only.
    fields = [
        f
        for f in fields
        if not (
            f.strip().lower().startswith("plural-forms:") and ("INTEGER" in f or "EXPRESSION" in f)
        )
    ]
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
    return head + [
        ln + header.eol for ln in _render("msgstr", new_msgstr)
    ]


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


def _skipped_plural_note(path: Path, plural: list[Entry], verb: str) -> None:
    if not plural:
        return
    shown = ", ".join(repr(e.msgid) for e in plural[:3])
    more = f" and {len(plural) - 3} more" if len(plural) > 3 else ""
    print(
        f"note: {path}: {verb} {len(plural)} plural entr{'y' if len(plural) == 1 else 'ies'} "
        f"(msgid_plural), which taia-strings does not translate yet: {shown}{more}",
        file=sys.stderr,
    )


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
        plural: list[Entry] = []
        for e in po.entries():
            if e.is_header:
                continue
            if e.is_plural:
                plural.append(e)
                continue
            assert e.msgid is not None
            if not e.msgid.strip():
                continue
            notes = list(e.extracted)
            if e.msgctxt is not None:
                notes.insert(0, f"msgctxt: {e.msgctxt}")
            entries.append(SourceEntry(e.key, e.msgid, "\n".join(notes) or None))
        _skipped_plural_note(path, plural, "left alone")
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
        """Set msgstr for each translated key; write the file only if something changed.

        `approved` is False for `pull --preview`, whose text may be a draft: then
        fuzzy entries are left as they are.
        """
        if self.source_path is not None and locale == self.source_locale:
            # That path is the template (`source_path`), never a translation.
            print(
                f"warning: {locale} is the source locale; nothing written to {self.source_path}",
                file=sys.stderr,
            )
            return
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
        if po_existing is not None and (source is None or po_existing.entries()):
            po = po_existing
            created = False
        elif source is not None:
            po = self._new_from_source(source, locale)
            created = True
        else:
            print(
                f"warning: {locale}: {target} does not exist and there is no source file "
                f"to create it from; nothing written",
                file=sys.stderr,
            )
            return

        by_key = {e.key: e for e in po.entries() if not e.is_header}
        changed = False
        kept_fuzzy: list[str] = []
        skipped: list[str] = []
        missing: dict[str, str] = {}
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

        if missing:
            src_entries = {} if source is None else {
                e.key: e for e in source.entries() if not e.is_header and not e.is_plural
            }
            unplaced = [k for k in missing if k not in src_entries]
            if unplaced:
                skipped.extend(unplaced)
            if src_entries and len(unplaced) < len(missing):
                changed = self._insert_new(po, source, src_entries, missing) or changed

        if skipped:
            shown = ", ".join(repr(k) for k in sorted(skipped)[:5])
            print(
                f"warning: {locale}: left {len(skipped)} key(s) unwritten: no matching "
                f"singular entry in {target} or the source file, or the translation was "
                f"empty ({shown}). Fix the file, then run pull --full to fetch them again.",
                file=sys.stderr,
            )
        if kept_fuzzy:
            print(
                f"note: {locale}: --preview left {len(kept_fuzzy)} fuzzy entr"
                f"{'y' if len(kept_fuzzy) == 1 else 'ies'} as they were; a plain pull "
                f"overwrites them with the approved translation",
                file=sys.stderr,
            )
        if created:
            _skipped_plural_note(target, [e for e in po.entries() if e.is_plural], "copied")
        if not changed:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.name}.tmp"
        # Bytes, so the line endings are exactly the file's own.
        tmp_path.write_bytes(po.dump().encode("utf-8"))
        os.replace(tmp_path, target)

    @staticmethod
    def _new_from_source(source: PoFile, locale: str) -> PoFile:
        """A target file for `locale`: the source's header and entries, every msgstr empty."""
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
                clone.lines = _header_with_language(item, locale)
            elif not item.is_plural:
                _set_msgstr(clone, "", clear_fuzzy=True)
            elif item.msgstr_at is not None:
                # The source's own plural msgstr (an English en.po) is not a translation.
                clone.lines = item.lines[: item.msgstr_at] + [
                    f'msgstr[{i}] ""' + item.eol for i in sorted(item.msgstr_plural)
                ]
                clone.msgstr_plural = {i: "" for i in item.msgstr_plural}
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
        missing: dict[str, str],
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
            _set_msgstr(new, _with_msgid_edges(src.msgid or "", missing[key]), clear_fuzzy=True)
            po.items[at:at] = [po.eol, new] if at > 0 else [new, po.eol]
            changed = True
        return changed
