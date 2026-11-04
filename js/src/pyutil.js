// Small helpers that reproduce Python behaviour the Python CLI's output depends
// on: repr(), str(), truthiness, str.strip(), isprintable(), code point sorting,
// pathlib-style joins and OSError messages.

import fs from 'node:fs';

import { cmpCp, cpLen, floatRepr, Raw } from './pyjson.js';

export { cmpCp, cpLen };

/** `sorted(strings)` */
export function sortedCp(items) {
  return [...items].sort(cmpCp);
}

// Characters Python's str.isspace() accepts (and so str.strip() removes).
export const PY_SPACE =
  '\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000';
const BLANK = new RegExp(`^[${PY_SPACE}]*$`);
const STRIP_ENDS = new RegExp(`^[${PY_SPACE}]+|[${PY_SPACE}]+$`, 'g');

/** s.strip() */
export function pyStrip(s) {
  return s.replace(STRIP_ENDS, '');
}

/** `not s.strip()` */
export function isBlank(s) {
  return BLANK.test(s);
}

const NOT_PRINTABLE = /[\p{C}\p{Z}]/u;

// Known difference: "printable" follows the Unicode database of the runtime (ICU in Node,
// unicodedata in Python), so a character assigned in one version and not yet in the other
// is judged differently. Python 3.11 and 3.12 already disagree with each other this way.
/** Python str.isprintable(): no control, format, surrogate, private, unassigned or separator (except space). */
export function isPrintable(s) {
  for (const ch of s) {
    if (ch === ' ') continue;
    if (NOT_PRINTABLE.test(ch)) return false;
  }
  return true;
}

/** Name of the Python type of a parsed JSON value (for messages such as "got list"). */
export function pyTypeName(v) {
  if (v === null || v === undefined) return 'NoneType';
  if (typeof v === 'boolean') return 'bool';
  if (typeof v === 'string') return 'str';
  if (typeof v === 'number' || typeof v === 'bigint') return 'int';
  if (v instanceof Raw) return v.kind === 'int' ? 'int' : 'float';
  if (Array.isArray(v)) return 'list';
  if (v instanceof Map) return 'dict';
  return typeof v;
}

export function isPyInt(v) {
  return (
    typeof v === 'bigint' ||
    (typeof v === 'number' && Number.isInteger(v)) ||
    (v instanceof Raw && v.kind === 'int')
  );
}

/** Python truthiness of a parsed JSON value. */
export function truthy(v) {
  if (v === null || v === undefined || v === false) return false;
  if (v === true) return true;
  if (typeof v === 'string') return v.length > 0;
  if (typeof v === 'number') return v !== 0;
  if (typeof v === 'bigint') return v !== 0n;
  if (v instanceof Raw) return !(Number(v.text) === 0);
  if (Array.isArray(v)) return v.length > 0;
  if (v instanceof Map) return v.size > 0;
  return true;
}

/** Python repr() of a str. */
function strRepr(s) {
  const quote = s.includes("'") && !s.includes('"') ? '"' : "'";
  let out = quote;
  for (const ch of s) {
    const cp = ch.codePointAt(0);
    if (ch === quote || ch === '\\') out += `\\${ch}`;
    else if (ch === '\n') out += '\\n';
    else if (ch === '\r') out += '\\r';
    else if (ch === '\t') out += '\\t';
    else if (cp < 0x20 || cp === 0x7f) out += `\\x${cp.toString(16).padStart(2, '0')}`;
    else if (cp < 0x7f || isPrintable(ch)) out += ch;
    else if (cp < 0x100) out += `\\x${cp.toString(16).padStart(2, '0')}`;
    else if (cp < 0x10000) out += `\\u${cp.toString(16).padStart(4, '0')}`;
    else out += `\\U${cp.toString(16).padStart(8, '0')}`;
  }
  return out + quote;
}

/** Python repr() of a parsed JSON / TOML value. */
export function pyRepr(v) {
  if (v === null || v === undefined) return 'None';
  if (v === true) return 'True';
  if (v === false) return 'False';
  if (typeof v === 'string') return strRepr(v);
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : floatRepr(v);
  if (typeof v === 'bigint') return v.toString();
  if (v instanceof Raw) {
    if (v.kind === 'int') return BigInt(v.text).toString();
    return floatRepr(Number(v.text));
  }
  if (Array.isArray(v)) return `[${v.map(pyRepr).join(', ')}]`;
  if (v instanceof Map) {
    return `{${[...v].map(([k, x]) => `${pyRepr(k)}: ${pyRepr(x)}`).join(', ')}}`;
  }
  return String(v);
}

/** Python str() of a parsed JSON value. */
export function pyStr(v) {
  return typeof v === 'string' ? v : pyRepr(v);
}

/** Python's formatting of a float timeout, e.g. 60 -> "60.0". */
export function fmtFloat(n) {
  return Number.isInteger(n) ? `${n}.0` : floatRepr(n);
}

// --- paths ------------------------------------------------------------------

/** pathlib's rendering of `Path(root) / rel`: no empty or "." parts, no trailing slash. */
export function joinPath(root, ...rest) {
  const all = [root, ...rest];
  const absolute = String(root).startsWith('/');
  const parts = [];
  for (const piece of all) {
    for (const part of String(piece).split('/')) {
      if (part === '' || part === '.') continue;
      parts.push(part);
    }
  }
  if (absolute) return `/${parts.join('/')}`;
  return parts.length ? parts.join('/') : '.';
}

export function isFile(p) {
  try {
    return fs.statSync(p).isFile();
  } catch {
    return false;
  }
}

export function isDir(p) {
  try {
    return fs.statSync(p).isDirectory();
  } catch {
    return false;
  }
}

export function exists(p) {
  try {
    fs.statSync(p);
    return true;
  } catch {
    return false;
  }
}

// --- exceptions -------------------------------------------------------------

const ERRNO = {
  ENOENT: [2, 'No such file or directory', 'FileNotFoundError'],
  EACCES: [13, 'Permission denied', 'PermissionError'],
  EPERM: [1, 'Operation not permitted', 'PermissionError'],
  EEXIST: [17, 'File exists', 'FileExistsError'],
  ENOTDIR: [20, 'Not a directory', 'NotADirectoryError'],
  EISDIR: [21, 'Is a directory', 'IsADirectoryError'],
  ENOTEMPTY: [39, 'Directory not empty', 'OSError'],
  EROFS: [30, 'Read-only file system', 'OSError'],
  ENOSPC: [28, 'No space left on device', 'OSError'],
  ELOOP: [40, 'Too many levels of symbolic links', 'OSError'],
};

/** True for a Node filesystem error (Python's OSError). */
export function isOsError(e) {
  return e instanceof Error && typeof e.code === 'string' && e.code in ERRNO;
}

/** The class name Python would give an exception: PermissionError, ConfigError, ... */
export function excName(e) {
  if (isOsError(e)) return ERRNO[e.code][2];
  return e?.constructor?.name ?? 'Error';
}

/** str(exception) as Python renders it. */
export function excText(e) {
  if (isOsError(e)) {
    const [errno, text] = ERRNO[e.code];
    const where = e.path ? `: ${pyRepr(e.path)}` : '';
    const dest = e.dest ? ` -> ${pyRepr(e.dest)}` : '';
    return `[Errno ${errno}] ${text}${where}${dest}`;
  }
  return e instanceof Error ? e.message : String(e);
}

export class UnicodeDecodeError extends Error {
  constructor(message) {
    super(message);
    this.name = 'UnicodeDecodeError';
  }
}

export class UnicodeEncodeError extends Error {
  constructor(message) {
    super(message);
    this.name = 'UnicodeEncodeError';
  }
}

/** Find the first invalid UTF-8 sequence the way Python reports it. */
function utf8Problem(b) {
  let i = 0;
  while (i < b.length) {
    const c = b[i];
    if (c < 0x80) {
      i++;
      continue;
    }
    let need;
    let lo = 0x80;
    let hi = 0xbf;
    if (c >= 0xc2 && c <= 0xdf) need = 1;
    else if (c >= 0xe0 && c <= 0xef) {
      need = 2;
      if (c === 0xe0) lo = 0xa0;
      if (c === 0xed) hi = 0x9f;
    } else if (c >= 0xf0 && c <= 0xf4) {
      need = 3;
      if (c === 0xf0) lo = 0x90;
      if (c === 0xf4) hi = 0x8f;
    } else return { start: i, end: i + 1, reason: 'invalid start byte' };
    let j = 1;
    for (; j <= need; j++) {
      if (i + j >= b.length) return { start: i, end: b.length, reason: 'unexpected end of data' };
      const x = b[i + j];
      const min = j === 1 ? lo : 0x80;
      const max = j === 1 ? hi : 0xbf;
      if (x < min || x > max) return { start: i, end: i + j, reason: 'invalid continuation byte' };
    }
    i += need + 1;
  }
  return null;
}

const STRICT = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

/** bytes.decode("utf-8"): a BOM is kept as U+FEFF; invalid input raises UnicodeDecodeError. */
export function decodeUtf8(bytes) {
  try {
    return STRICT.decode(bytes);
  } catch {
    const p = utf8Problem(bytes);
    if (!p) throw new UnicodeDecodeError("'utf-8' codec can't decode input");
    const where =
      p.end - p.start === 1
        ? `byte 0x${bytes[p.start].toString(16).padStart(2, '0')} in position ${p.start}`
        : `bytes in position ${p.start}-${p.end - 1}`;
    throw new UnicodeDecodeError(`'utf-8' codec can't decode ${where}: ${p.reason}`);
  }
}

/** open(path, encoding="utf-8").read(): universal newlines (CRLF and CR become LF). */
export function readTextUniversal(path) {
  return decodeUtf8(fs.readFileSync(path)).replace(/\r\n?/g, '\n');
}

/** str.encode("utf-8"): a lone surrogate raises UnicodeEncodeError. */
export function encodeUtf8(text) {
  if (!text.isWellFormed()) {
    let i = 0;
    for (; i < text.length; i++) {
      const c = text.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff) {
        const d = text.charCodeAt(i + 1);
        if (d >= 0xdc00 && d <= 0xdfff) {
          i++;
          continue;
        }
        break;
      }
      if (c >= 0xdc00 && c <= 0xdfff) break;
    }
    const pos = cpLen(text.slice(0, i));
    throw new UnicodeEncodeError(
      `'utf-8' codec can't encode character '\\u${text.charCodeAt(i).toString(16)}' in position ${pos}: surrogates not allowed`,
    );
  }
  return Buffer.from(text, 'utf-8');
}
