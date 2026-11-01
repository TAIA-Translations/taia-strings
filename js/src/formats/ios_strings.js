// Apple `.strings` files (taia-ops #594): reader and writer (port of
// taia_strings/formats/ios_strings.py; the module docstring there is the full description of the
// behaviour and applies unchanged).
//
// One file per locale, found by a `path` pattern with `{locale}`
// (`{locale}.lproj/Localizable.strings`). The source is the source locale's file, or
// `Base.lproj` when the project keeps its source strings there. Pull never writes into either.
//
// Pull never regenerates a file from server state: it replaces only the value token of each
// entry Taia has a translation for and writes the file only if something changed, so comments,
// spacing and every other entry stay byte-identical. Files are UTF-8 (with or without BOM) or
// UTF-16 with a BOM; encoding, BOM and dominant line ending are written back unchanged.
//
// There are no plurals in this format (`supportsPlurals` is false, as in Python).
//
// Offsets are UTF-16 code unit indexes here and code point indexes in Python. They only ever
// index the same text, so the bytes written are identical.
//
// Names keep the Python spelling where that helps reading the two files side by side.

import fs from 'node:fs';
import path from 'node:path';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import { realpath } from './code_json.js';
import {
  PY_SPACE,
  decodeUtf8,
  encodeUtf8,
  isBlank,
  isFile,
  joinPath,
  pyRepr,
  pyStrip,
  sortedCp,
} from '../pyutil.js';

export const DEFAULT_PATH = '{locale}.lproj/Localizable.strings';
export const LOCALE_PLACEHOLDER = '{locale}';
export const BASE = 'Base';

// CoreFoundation's old-style plist set. Comments are only recognised between tokens.
const UNQUOTED = /[A-Za-z0-9_.\-$:/]+/y;
const HEX4 = /[0-9A-Fa-f]{4}/y;
const SIMPLE_ESCAPES = new Map([
  ['n', '\n'], ['t', '\t'], ['r', '\r'], ['a', '\x07'], ['b', '\b'], ['f', '\f'], ['v', '\v'],
  ['"', '"'], ['\\', '\\'], ["'", "'"],
]);
// printf conversions as Foundation reads them. No space flag, so "100 % de" is not one.
// \p{Nd} is Python's \d.
const placeholderRe = () =>
  /%(?:\p{Nd}+\$)?[-#+0]*(?:\p{Nd}+|\*)?(?:\.(?:\p{Nd}+|\*))?(?:hh|h|ll|l|q|L|z|t|j)?[@diuoxXfFeEgGaAcCsSpDUO]/gu;

const SPACE_CH = new RegExp(`^[${PY_SPACE}]$`);
const isSpaceCh = (c) => c !== undefined && c !== '' && SPACE_CH.test(c);
const RSTRIP = new RegExp(`[${PY_SPACE}]+$`);
const LSTRIP = new RegExp(`^[${PY_SPACE}]+`);
const rstrip = (s) => s.replace(RSTRIP, '');
const lstrip = (s) => s.replace(LSTRIP, '');

export function validatePattern(pattern) {
  const example = DEFAULT_PATH;
  if (typeof pattern !== 'string' || !pattern) {
    throw new ConfigError(`path must be a non-empty string such as ${pyRepr(example)}`);
  }
  const parts = pattern.split('/').filter((x) => x !== '' && x !== '.');
  if (pattern.startsWith('/') || parts.includes('..') || pattern.includes('\\')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must be relative to --dir, use '/' and never '..'`);
  }
  if (pattern.includes('{qualifier}')) {
    throw new ConfigError(
      `path ${pyRepr(pattern)}: format 'ios-strings' uses {locale}, not {qualifier}; ` +
        `write ${pyRepr(example)}`,
    );
  }
  if (pattern.split(LOCALE_PLACEHOLDER).length - 1 !== 1) {
    throw new ConfigError(
      `path ${pyRepr(pattern)} must contain {locale} exactly once, for example ${pyRepr(example)}`,
    );
  }
  if (!pattern.endsWith('.strings')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must end in .strings`);
  }
  if (pattern.includes('*')) {
    throw new ConfigError(
      `path ${pyRepr(pattern)}: format 'ios-strings' reads one file per locale, no '*'`,
    );
  }
  return pattern;
}

// --- reading the file ---------------------------------------------------------

export class Entry {
  constructor(key, value, start, end, vstart, vend, lead, comments = [], tailEnd = 0, trailing = null) {
    this.key = key;
    this.value = value;
    this.start = start; // first character of the key token
    this.end = end; // just after the `;`
    this.vstart = vstart; // the value token, quotes included
    this.vend = vend;
    this.lead = lead; // start of the comments attached above it (== start when none)
    this.comments = comments;
    // End of the same-line comment after the `;` (== end when there is none).
    this.tailEnd = tailEnd || end;
    // That same-line comment, markers stripped. Context only when nothing is above the entry.
    this.trailing = trailing;
  }
}

export class Doc {
  constructor(file, text, encoding, bom, eol, entries, headerEnd, duplicates) {
    this.path = file;
    this.text = text;
    this.encoding = encoding; // "utf-8", "utf-16-le" or "utf-16-be"
    this.bom = bom;
    this.eol = eol;
    this.entries = entries;
    // End of the last header comment before the first entry, or null.
    this.headerEnd = headerEnd;
    this.duplicates = duplicates;
  }

  /** Each key's last entry: iOS uses the last value. */
  byKey() {
    const m = new Map();
    for (const e of this.entries) m.set(e.key, e);
    return m;
  }

  /** The last entry of each key, in the order the keys first appear. */
  unique() {
    const last = this.byKey();
    const seen = new Set();
    const out = [];
    for (const e of this.entries) {
      if (!seen.has(e.key)) {
        seen.add(e.key);
        out.push(last.get(e.key));
      }
    }
    return out;
  }

  /** @returns {Buffer} */
  encode(text) {
    let body;
    let bom = Buffer.alloc(0);
    if (this.encoding === 'utf-8') {
      body = encodeUtf8(text);
      if (this.bom) bom = Buffer.from([0xef, 0xbb, 0xbf]);
    } else {
      encodeUtf8(text); // a lone surrogate raises here, as it does in Python's encode
      body = Buffer.from(text, 'utf16le');
      if (this.encoding === 'utf-16-be') body.swap16();
      if (this.bom) bom = this.encoding === 'utf-16-le' ? Buffer.from([0xff, 0xfe]) : Buffer.from([0xfe, 0xff]);
    }
    return Buffer.concat([bom, body]);
  }
}

const BREAK_G = /\r\n|\r|\n/g;

/** Line breaks (CRLF, CR or LF) in text[start:end]. */
function breaks(text, start, end) {
  return (text.slice(start, end).match(BREAK_G) ?? []).length;
}

function lineOf(text, pos) {
  return breaks(text, 0, pos) + 1;
}

/** Index of the first line break at or after `from`, or -1. */
function findBreak(text, from) {
  for (let i = from; i < text.length; i++) {
    const c = text[i];
    if (c === '\n' || c === '\r') return i;
  }
  return -1;
}

/** Why Python's utf-16 codec would refuse these bytes (after the BOM), or null. */
function utf16Problem(buf, le) {
  const unit = (i) => (le ? buf[i] | (buf[i + 1] << 8) : (buf[i] << 8) | buf[i + 1]);
  let i = 0;
  while (i + 1 < buf.length) {
    const u = unit(i);
    if (u >= 0xd800 && u <= 0xdbff) {
      if (i + 3 >= buf.length) return 'unexpected end of data';
      const v = unit(i + 2);
      if (!(v >= 0xdc00 && v <= 0xdfff)) return 'illegal UTF-16 surrogate';
      i += 4;
      continue;
    }
    if (u >= 0xdc00 && u <= 0xdfff) return 'illegal encoding';
    i += 2;
  }
  return i < buf.length ? 'truncated data' : null;
}

function decodeUtf16(buf, le) {
  const reason = utf16Problem(buf, le);
  if (reason !== null) {
    const err = new Error(reason);
    err.reason = reason;
    err.name = 'UnicodeDecodeError';
    throw err;
  }
  if (le) return buf.toString('utf16le');
  const swapped = Buffer.from(buf);
  swapped.swap16();
  return swapped.toString('utf16le');
}

/** [text, encoding, hasBom]. UTF-8 or UTF-16 with a BOM; a BOM-less UTF-16 is refused. */
export function decodeBytes(data, file) {
  try {
    if (data[0] === 0xef && data[1] === 0xbb && data[2] === 0xbf) {
      return [decodeUtf8(data.subarray(3)), 'utf-8', true];
    }
    if (data[0] === 0xff && data[1] === 0xfe) return [decodeUtf16(data.subarray(2), true), 'utf-16-le', true];
    if (data[0] === 0xfe && data[1] === 0xff) return [decodeUtf16(data.subarray(2), false), 'utf-16-be', true];
    if (data.includes(0)) {
      throw new ConfigError(
        `${file}: looks like UTF-16 without a byte order mark; save it as UTF-8 or ` +
          `UTF-16 with a BOM`,
      );
    }
    return [decodeUtf8(data), 'utf-8', false];
  } catch (e) {
    if (e?.name === 'UnicodeDecodeError') {
      const reason = e.reason ?? e.message.slice(e.message.lastIndexOf(': ') + 2);
      throw new ConfigError(`${file}: not valid UTF-8 or UTF-16 text (${reason})`);
    }
    throw e;
  }
}

function dominantEol(text) {
  const count = (re) => (text.match(re) ?? []).length;
  const crlf = count(/\r\n/g);
  const lf = count(/\n/g) - crlf;
  const cr = count(/\r/g) - crlf;
  if (crlf > lf && crlf >= cr) return '\r\n';
  return cr > lf ? '\r' : '\n';
}

function commentText(raw) {
  if (raw.startsWith('/*')) return pyStrip(raw.slice(2, -2));
  return pyStrip(raw.slice(2));
}

/** @returns {Doc} */
export function parse(data, file) {
  const [text, encoding, bom] = decodeBytes(data, file);
  const n = text.length;
  const entries = [];
  const seen = new Set();
  const duplicates = [];
  let pending = []; // attached-candidate comments: [start, end, text]
  let detachedEnd = null;
  let headerEnd = null;

  const fail = (pos, msg) => {
    if (pos >= n) pos = Math.max(rstrip(text).length - 1, 0); // the last line that has something on it
    return new ConfigError(`${file}: line ${lineOf(text, pos)}: ${msg}`);
  };

  /** Skip whitespace and comments from `i`; comments go to `pending` when `collect`. */
  const skip = (i, collect) => {
    while (i < n) {
      const c = text[i];
      if (isSpaceCh(c)) {
        i += 1;
      } else if (text.startsWith('/*', i)) {
        const j = text.indexOf('*/', i + 2);
        if (j < 0) throw fail(i, 'unterminated /* comment');
        if (collect) {
          if (pending.length && breaks(text, pending[pending.length - 1][1], i) >= 2) {
            detachedEnd = pending[pending.length - 1][1];
            pending = [];
          }
          pending.push([i, j + 2, commentText(text.slice(i, j + 2))]);
        }
        i = j + 2;
      } else if (text.startsWith('//', i)) {
        const m = findBreak(text, i);
        const j = m < 0 ? n : m;
        const raw = text.slice(i, j);
        if (collect) {
          if (pending.length && breaks(text, pending[pending.length - 1][1], i) >= 2) {
            detachedEnd = pending[pending.length - 1][1];
            pending = [];
          }
          pending.push([i, i + raw.length, commentText(raw)]);
        }
        i = j;
      } else {
        break;
      }
    }
    return i;
  };

  /** Read a quoted or unquoted string at `i`; return [value, end]. */
  const token = (i, what) => {
    if (i >= n) throw fail(n, `unexpected end of file, expected ${what}`);
    if (text[i] === '"') {
      let out = '';
      let j = i + 1;
      for (;;) {
        if (j >= n) throw fail(i, 'unterminated string');
        const c = text[j];
        if (c === '"') return [out, j + 1];
        if (c !== '\\') {
          out += c;
          j += 1;
          continue;
        }
        j += 1;
        if (j >= n) throw fail(i, 'unterminated string');
        const e = text[j];
        if (e === 'U') {
          HEX4.lastIndex = j + 1;
          const m = HEX4.exec(text);
          if (!m) throw fail(j - 1, '\\U needs four hex digits');
          let code = parseInt(m[0], 16);
          j += 5;
          if (code >= 0xd800 && code < 0xdc00 && text.startsWith('\\U', j)) {
            HEX4.lastIndex = j + 2;
            const m2 = HEX4.exec(text);
            const low = m2 ? parseInt(m2[0], 16) : 0;
            if (low >= 0xdc00 && low < 0xe000) {
              code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
              j += 6;
            }
          }
          if (code >= 0xd800 && code < 0xe000) code = 0xfffd; // a lone surrogate cannot be stored in UTF-8
          out += String.fromCodePoint(code);
        } else if (e >= '0' && e <= '7') {
          let k = j;
          while (k < n && k < j + 3 && text[k] >= '0' && text[k] <= '7') k++;
          out += String.fromCodePoint(parseInt(text.slice(j, k), 8));
          j = k;
        } else {
          out += SIMPLE_ESCAPES.get(e) ?? e;
          j += 1;
        }
      }
    }
    UNQUOTED.lastIndex = i;
    const m = UNQUOTED.exec(text);
    if (!m) throw fail(i, `expected ${what}, found ${pyRepr(String.fromCodePoint(text.codePointAt(i)))}`);
    return [m[0], UNQUOTED.lastIndex];
  };

  let i = 0;
  for (;;) {
    i = skip(i, true);
    if (i >= n) break;
    const start = i;
    let key;
    [key, i] = token(i, 'a key');
    i = skip(i, false);
    if (i >= n || text[i] !== '=') throw fail(i, "expected '=' after the key");
    i = skip(i + 1, false);
    const vstart = i;
    const [value, vend] = token(i, 'a value');
    i = skip(vend, false);
    if (i >= n || text[i] !== ';') throw fail(i, "expected ';' after the value");
    i += 1;
    const end = i;
    // A comment that starts on the same line as the `;` belongs to this entry.
    let t = i;
    while (t < n && (text[t] === ' ' || text[t] === '\t')) t++;
    if (text.startsWith('//', t)) {
      const m = findBreak(text, t);
      const j = m < 0 ? n : m;
      i = t + rstrip(text.slice(t, j)).length; // not the spaces before the line break
    } else if (text.startsWith('/*', t)) {
      const close = text.indexOf('*/', t + 2);
      if (close < 0) throw fail(t, 'unterminated /* comment');
      i = close + 2;
    }
    const trailing = i > end ? commentText(text.slice(t, i)) : null;
    if (pending.length && breaks(text, pending[pending.length - 1][1], start) >= 2) {
      detachedEnd = pending[pending.length - 1][1];
      pending = [];
    }
    if (!entries.length) headerEnd = detachedEnd;
    const lead = pending.length ? pending[0][0] : start;
    entries.push(new Entry(key, value, start, end, vstart, vend, lead, pending.map((c) => c[2]), i, trailing));
    if (seen.has(key) && !duplicates.includes(key)) duplicates.push(key);
    seen.add(key);
    pending = [];
  }
  return new Doc(file, text, encoding, bom, dominantEol(text), entries, headerEnd, duplicates);
}

export function load(file) {
  return parse(fs.readFileSync(file), file);
}

// --- writing values -----------------------------------------------------------

const ESCAPED_CATEGORY = /^[\p{Cc}\p{Zl}\p{Zp}]$/u;

/** A quoted string token for `text`. Non-ASCII stays literal. */
export function encodeValue(text) {
  let out = '"';
  for (const c of text) {
    if (c === '\\') out += '\\\\';
    else if (c === '"') out += '\\"';
    else if (c === '\n') out += '\\n';
    else if (c === '\t') out += '\\t';
    else if (ESCAPED_CATEGORY.test(c)) out += `\\U${c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0')}`;
    else out += c;
  }
  return `${out}"`;
}

/**
 * Replace `file` with `data` through a temp file in the same folder, keeping its mode.
 * The temp file is removed if anything fails. A new file gets the mode a plain `open` would
 * (0o666 minus the umask).
 */
export function writeAtomic(file, data) {
  // os.path.realpath: a symlink is written through, never replaced, even a dangling one.
  const real = realpath(file);
  let mode;
  try {
    mode = fs.statSync(real).mode & 0o7777;
  } catch (e) {
    // Path.exists(): only a missing path counts as absent; anything else (EACCES) is raised.
    if (!['ENOENT', 'ENOTDIR', 'EBADF', 'ELOOP'].includes(e.code)) throw e;
    const umask = process.umask(0);
    process.umask(umask);
    mode = 0o666 & ~umask;
  }
  // Like mkstemp: a fresh name opened exclusively at 0o600, retried on a collision, and only
  // a file this call created is ever removed.
  let tmp = null;
  let fd = null;
  for (let attempt = 0; tmp === null; attempt++) {
    const name = path.join(
      path.dirname(real),
      `.${path.basename(real)}.${process.pid}${Math.random().toString(36).slice(2, 10)}.tmp`,
    );
    try {
      fd = fs.openSync(name, 'wx', 0o600);
      tmp = name;
    } catch (e) {
      if (e.code !== 'EEXIST' || attempt >= 100) throw e;
    }
  }
  try {
    // written through the descriptor the exclusive open returned, as mkstemp's caller does
    try {
      fs.writeFileSync(fd, data);
    } finally {
      fs.closeSync(fd);
    }
    fs.chmodSync(tmp, mode);
    fs.renameSync(tmp, real);
  } catch (e) {
    fs.rmSync(tmp, { force: true });
    throw e;
  }
}

/** Map<string, number> of the placeholders in `text` (`%%` is not one). */
export function placeholders(text) {
  const m = new Map();
  for (const p of text.replaceAll('%%', '').matchAll(placeholderRe())) m.set(p[0], (m.get(p[0]) ?? 0) + 1);
  return m;
}

/** sorted((a - b).elements()) */
function counterDiffElements(a, c) {
  const out = [];
  for (const [k, v] of a) {
    const d = v - (c.get(k) ?? 0);
    for (let i = 0; i < d; i++) out.push(k);
  }
  return sortedCp(out);
}

function drift(source, translation) {
  const want = placeholders(source);
  const got = placeholders(translation);
  const problems = counterDiffElements(want, got).map((p) => `missing ${p}`);
  problems.push(...counterDiffElements(got, want).map((p) => `extra ${p}`));
  return problems.join(', ') || null;
}

// --- layout helpers -----------------------------------------------------------

function indentOf(doc, entry) {
  const head = doc.text.slice(0, entry.lead);
  const lineStart = Math.max(head.lastIndexOf('\n'), head.lastIndexOf('\r')) + 1;
  const leadWs = doc.text.slice(lineStart, entry.lead);
  return isBlank(leadWs) ? leadWs : '';
}

/** Whether the file's entries are mostly separated by a blank line. */
function blankLinesBetween(doc) {
  let blank = 0;
  let tight = 0;
  for (let k = 0; k + 1 < doc.entries.length; k++) {
    if (breaks(doc.text, doc.entries[k].tailEnd, doc.entries[k + 1].lead) >= 2) blank++;
    else tight++;
  }
  return blank > tight;
}

/** The source's comments above `entry`, verbatim, in the target's line ending. */
function commentBlock(source, entry, eol, indent) {
  if (entry.lead === entry.start) return '';
  let raw = rstrip(source.text.slice(entry.lead, entry.start));
  raw = raw.replaceAll('\r\n', '\n').replaceAll('\r', '\n').replaceAll('\n', eol + indent);
  return raw + eol + indent;
}

function newEntry(source, src, value, eol, indent) {
  return `${commentBlock(source, src, eol, indent)}${encodeValue(src.key)} = ${value};`;
}

/** Apply [start, end, body] edits from the back, as Python's sorted(..., reverse=True). */
function applyEdits(text, edits) {
  const sorted = [...edits].sort((a, b) => b[0] - a[0] || b[1] - a[1]);
  let out = text;
  for (const [start, end, body] of sorted) out = out.slice(0, start) + body + out.slice(end);
  return out;
}

const shown5 = (items) => items.slice(0, 5).map(pyRepr).join(', ');

export class IosStrings {
  /** The file layout one `path` pattern describes. */
  constructor(pattern, sourceLocale = 'en') {
    this.pattern = validatePattern(pattern);
    this.sourceLocale = sourceLocale;
  }

  static _norm(locale) {
    return locale.replaceAll('_', '-').toLowerCase();
  }

  _isSource(locale) {
    return IosStrings._norm(locale) === IosStrings._norm(this.sourceLocale);
  }

  _path(root, folder) {
    return joinPath(root, this.pattern.replace(LOCALE_PLACEHOLDER, () => folder));
  }

  /** The locale's file. For the source locale, `Base.lproj` when its own is missing. */
  pathForLocale(root, locale) {
    const bad = typeof locale !== 'string' || !locale;
    if (bad || locale.includes('/') || locale.includes('\\') || locale.includes('..')) {
      throw new ConfigError(`locale ${pyRepr(locale)} cannot be used as a folder name`);
    }
    const file = this._path(root, locale);
    if (this._isSource(locale) && !isFile(file)) {
      const base = this._path(root, BASE);
      if (isFile(base)) return base;
    }
    return file;
  }

  sourcePresent(root, locale) {
    return isFile(this.pathForLocale(root, locale));
  }

  hasSource(root, locale) {
    return this.sourcePresent(root, locale);
  }

  // --- push -----------------------------------------------------------------

  scanSource(root, locale) {
    const file = this.pathForLocale(root, locale);
    if (!isFile(file)) return { entries: [], skippedTheme: [] };
    const doc = load(file);
    if (doc.duplicates.length) {
      const more = doc.duplicates.length > 5 ? ` and ${doc.duplicates.length - 5} more` : '';
      eprint(
        `note: ${file}: ${doc.duplicates.length} key(s) appear more than once ` +
          `(${shown5(doc.duplicates)}${more}); the last value is sent, as iOS uses it`,
      );
    }
    const entries = [];
    for (const e of doc.unique()) {
      if (isBlank(e.value)) continue;
      entries.push({
        key: e.key,
        sourceText: e.value,
        context: e.comments.join('\n') || e.trailing || null,
        maxLength: null,
        forms: null,
      });
    }
    return { entries, skippedTheme: [] };
  }

  // --- pull -----------------------------------------------------------------

  /**
   * Set the value of each translated entry; write the file only if it changed.
   *
   * @param {string} root
   * @param {string} locale
   * @param {Map<string, any>} translations
   * @param {{sourceLocale?: string | null}} [opts]
   */
  writeTranslations(root, locale, translations, opts = {}) {
    const sourceLocale = opts.sourceLocale ?? null;
    if (
      this._isSource(locale) ||
      IosStrings._norm(locale) === IosStrings._norm(BASE) ||
      (sourceLocale !== null && locale === sourceLocale)
    ) {
      eprint(
        `warning: ${locale} is the source locale; nothing written to ` +
          `${this.pathForLocale(root, this.sourceLocale)}`,
      );
      return;
    }
    const target = this.pathForLocale(root, locale);
    const srcPath = this.pathForLocale(root, sourceLocale || this.sourceLocale);
    const source = isFile(srcPath) ? load(srcPath) : null;
    const tgt = isFile(target) && !bytesBlank(fs.readFileSync(target)) ? load(target) : null;
    if (source === null) {
      eprint(
        `warning: ${locale}: no source file (${srcPath}) to check the translations ` +
          `against; nothing written`,
      );
      return;
    }

    const srcByKey = source.byKey();
    const tgtByKey = tgt !== null ? tgt.byKey() : new Map();
    const skipped = [];
    const refused = [];
    const unwritable = [];
    const edits = [];
    const fresh = new Map();
    for (const [key, text] of translations) {
      const src = srcByKey.get(key);
      if (src === undefined || typeof text !== 'string' || isBlank(text)) {
        skipped.push(key);
        continue;
      }
      if (!text.isWellFormed()) {
        unwritable.push(key);
        continue;
      }
      const why = drift(src.value, text);
      if (why) {
        refused.push([key, why]);
        continue;
      }
      const cur = tgtByKey.get(key);
      if (cur === undefined) fresh.set(key, text);
      else if (cur.value !== text) edits.push([cur.vstart, cur.vend, encodeValue(text)]);
    }

    if (skipped.length) {
      eprint(
        `warning: ${locale}: left ${skipped.length} key(s) unwritten: no matching key in ` +
          `${srcPath}, or the translation was empty (${shown5(sortedCp(skipped))}). Fix the file, ` +
          `then run pull --full to fetch them again.`,
      );
    }
    if (unwritable.length) {
      eprint(
        `warning: ${locale}: skipped ${unwritable.length} translation(s) that contain a ` +
          `lone surrogate and cannot be stored as text: ${shown5(unwritable)}`,
      );
    }
    if (refused.length) {
      const list = refused.slice(0, 5).map(([k, why]) => `${pyRepr(k)} (${why})`).join(', ');
      const more = refused.length > 5 ? ` and ${refused.length - 5} more` : '';
      eprint(
        `warning: ${locale}: refused ${refused.length} translation(s) that drop or add ` +
          `a placeholder: ${list}${more}`,
      );
    }

    const out = tgt === null ? IosStrings._create(source, fresh) : IosStrings._edit(tgt, source, edits, fresh);
    if (out === null) return;
    fs.mkdirSync(path.dirname(target), { recursive: true });
    writeAtomic(target, out);
  }

  /** A target from the source's text: only the translated entries, values replaced. */
  static _create(source, fresh) {
    const text = source.text;
    const keep = new Set(source.unique().filter((e) => fresh.has(e.key)));
    if (!keep.size) return null;
    const edits = [];
    const removals = [];
    source.entries.forEach((e, idx) => {
      if (keep.has(e)) {
        edits.push([e.vstart, e.vend, encodeValue(fresh.get(e.key))]);
        return;
      }
      if (idx === 0 && source.headerEnd !== null) {
        // Keep the blank line after the header, or the header becomes the next
        // entry's comment: take the whitespace after the entry instead of before.
        let end = e.tailEnd;
        while (end < text.length && isSpaceCh(text[end])) end++;
        removals.push([e.lead, end]);
        return;
      }
      // Walk back over whitespace, but never into the previous entry or its comment.
      // If something else follows on this line, take only the entry and the spaces
      // after it: taking the line break would glue that remainder onto the previous
      // line, where a // comment swallows it.
      const floor = idx ? source.entries[idx - 1].tailEnd : 0;
      let eol = e.tailEnd;
      while (eol < text.length && (text[eol] === ' ' || text[eol] === '\t')) eol++;
      if (eol < text.length && text[eol] !== '\r' && text[eol] !== '\n') {
        removals.push([e.lead, eol]);
        return;
      }
      let ws = e.lead;
      while (ws > floor && isSpaceCh(text[ws - 1])) ws--;
      removals.push([ws, e.tailEnd]);
    });
    const merged = [];
    for (const [start, end] of [...removals].sort((a, b) => a[0] - b[0] || a[1] - b[1])) {
      if (merged.length && start <= merged[merged.length - 1][1]) {
        merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], end);
      } else {
        merged.push([start, end]);
      }
    }
    for (const [a, b] of merged) edits.push([a, b, '']);
    let out = applyEdits(text, edits);
    if (!isSpaceCh(text[0])) out = lstrip(out); // the first entry was dropped: its trailing gap is not a header
    return source.encode(out);
  }

  /** The target with changed values replaced and the new entries inserted. */
  static _edit(tgt, source, edits, fresh) {
    const eol = tgt.eol;
    if (fresh.size) {
      const blank = blankLinesBetween(tgt);
      const tgtByKey = tgt.byKey();
      const first = tgt.entries.length ? tgt.entries[0] : null;
      const defaultIndent = first !== null ? indentOf(tgt, first) : '';
      const groups = new Map();
      let anchor = null; // null: before the first entry (or the file's end)
      let indent = defaultIndent;
      const top = [];
      for (const s of source.unique()) {
        if (tgtByKey.has(s.key)) {
          const t = tgtByKey.get(s.key);
          anchor = t.tailEnd;
          indent = indentOf(tgt, t);
        } else if (fresh.has(s.key)) {
          const block = newEntry(source, s, encodeValue(fresh.get(s.key)), eol, indent);
          if (anchor === null) {
            top.push(block);
          } else {
            if (!groups.has(anchor)) groups.set(anchor, []);
            groups.get(anchor).push(eol + (blank ? eol : '') + indent + block);
          }
        }
      }
      if (top.length) {
        if (first === null) {
          const sep = !tgt.text || tgt.text.endsWith('\n') || tgt.text.endsWith('\r') ? '' : eol;
          const pos = tgt.text.length;
          edits.push([pos, pos, sep + top.map((t) => t + eol).join('')]);
        } else if (tgt.headerEnd !== null) {
          const pos = tgt.headerEnd;
          edits.push([pos, pos, top.map((t) => eol + eol + t).join('')]);
        } else {
          edits.push([first.lead, first.lead, top.map((t) => t + eol + (blank ? eol : '') + defaultIndent).join('')]);
        }
      }
      for (const [pos, chunks] of groups) edits.push([pos, pos, chunks.join('')]);
    }
    if (!edits.length) return null;
    const out = applyEdits(tgt.text, edits);
    if (out === tgt.text) return null;
    return tgt.encode(out);
  }
}

/** `not data.strip()` on bytes: only ASCII white space. */
function bytesBlank(buf) {
  for (const b of buf) if (!(b === 0x20 || (b >= 0x09 && b <= 0x0d))) return false;
  return true;
}
