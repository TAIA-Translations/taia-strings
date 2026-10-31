// Generic JSON translation files (i18next, react-intl, vue-i18n): reader and writer
// (port of taia_strings/formats/json_files.py).
//
// One file per locale (`locales/{locale}.json`), or a folder of files per locale
// (`locales/{locale}/*.json`, i18next namespaces), chosen by the `path` pattern.
// `{locale}` is required; one `*` is allowed, in the file name only.
//
// Nested objects are flattened to dot keys on push (`nav.home`) and rebuilt on pull.
// A key that itself contains a dot is escaped (`v1.2` -> `v1\.2`, a backslash becomes
// `\\`). With a `*` in the pattern, the server key starts with what the `*` matched:
// `common#nav.home` for `locales/en/common.json`.
//
// Pull reads the locale's existing file, sets the translated values in it and writes
// it back only if something changed, keeping key order, indentation, number spellings,
// BOM and line endings. Keys the server does not know are kept.

import fs from 'node:fs';
import path from 'node:path';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import { JSONDecodeError, dumps, loads } from '../pyjson.js';
import {
  decodeUtf8,
  encodeUtf8,
  excText,
  isBlank,
  isFile,
  isDir,
  isOsError,
  isPrintable,
  joinPath,
  pyRepr,
  pyTypeName,
  sortedCp,
} from '../pyutil.js';

export const LOCALE_PLACEHOLDER = '{locale}';
export const DEFAULT_PATH = '{locale}.json';
// What the `*` in a pattern may match: one plain file-name fragment.
const NAME_BAD = /[/\\#:<>"|?*]/;
// A locale lands in a path, so it may not carry path syntax or pattern syntax.
const LOCALE_BAD = /[/\\*{}]|^\.|\.\./;

function nameOk(name) {
  return Boolean(name) && isPrintable(name) && !name.startsWith('.') && !NAME_BAD.test(name);
}

/** PurePosixPath(...).parts, without the root. */
function posixParts(p) {
  return p.split('/').filter((x) => x !== '' && x !== '.');
}

/** Check a `path` pattern from the config; return it unchanged, or throw. */
export function validatePattern(pattern) {
  if (typeof pattern !== 'string' || !pattern) {
    throw new ConfigError("path must be a non-empty string such as 'locales/{locale}.json'");
  }
  const parts = posixParts(pattern);
  if (pattern.startsWith('/') || parts.includes('..') || pattern.includes('\\')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must be relative to --dir, use '/' and never '..'`);
  }
  if (!pattern.includes(LOCALE_PLACEHOLDER)) {
    throw new ConfigError(`path ${pyRepr(pattern)} must contain {locale}`);
  }
  if (!pattern.endsWith('.json')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must end in .json`);
  }
  const parent = parts.length > 1 ? parts.slice(0, -1).join('/') : '.';
  if (pattern.split('*').length - 1 > 1 || parent.includes('*')) {
    throw new ConfigError(
      `path ${pyRepr(pattern)}: one '*' at most, and only in the file name ` +
        `(e.g. 'locales/{locale}/*.json')`,
    );
  }
  return pattern;
}

// --- key escaping -----------------------------------------------------------

function escapePart(part) {
  return part.replaceAll('\\', '\\\\').replaceAll('.', '\\.');
}

export function joinKey(parts) {
  return parts.map(escapePart).join('.');
}

/** Inverse of `joinKey`. A backslash before anything else is taken literally. */
export function splitFlatKey(key) {
  const parts = [];
  let cur = '';
  let i = 0;
  while (i < key.length) {
    const ch = key[i];
    if (ch === '\\' && i + 1 < key.length && (key[i + 1] === '\\' || key[i + 1] === '.')) {
      cur += key[i + 1];
      i += 2;
      continue;
    }
    if (ch === '.') {
      parts.push(cur);
      cur = '';
    } else {
      cur += ch;
    }
    i++;
  }
  parts.push(cur);
  return parts;
}

// --- files ------------------------------------------------------------------

/**
 * [parsed object, raw text] of a file, or [empty Map, null] if it does not exist.
 * With `rawNumbers`, numbers are kept as their original text for `dump` to put back,
 * and a key that appears twice in one object is an error (rewriting would drop one).
 *
 * @param {string} file
 * @param {boolean} [rawNumbers]
 * @returns {[Map<string, any>, string | null]}
 */
function load(file, rawNumbers = false) {
  if (!isFile(file)) return [new Map(), null];
  const opts = rawNumbers
    ? {
        numbers: 'raw',
        onDuplicate: (dup) =>
          new ConfigError(
            `${file}: key ${pyRepr(dup)} appears twice in one object; rewriting the ` +
              `file would drop one of them, so it was left alone`,
          ),
      }
    : {};
  let text;
  let data;
  try {
    // Bytes, not read_text: universal newlines would hide a CRLF file. A BOM is
    // read past here and written back by `dump`.
    text = decodeUtf8(fs.readFileSync(file));
    data = loads(text.startsWith('\ufeff') ? text.slice(1) : text, opts);
  } catch (e) {
    if (e instanceof JSONDecodeError) throw new ConfigError(`${file}: not valid JSON (${e.message})`);
    if (isOsError(e) || e?.name === 'UnicodeDecodeError') {
      throw new ConfigError(`${file}: could not be read (${excText(e)})`);
    }
    throw e;
  }
  if (!(data instanceof Map)) {
    throw new ConfigError(`${file}: expected a JSON object at the top level, got ${pyTypeName(data)}`);
  }
  return [data, text];
}

/** str.splitlines() */
function splitlines(text) {
  const out = text.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/);
  if (out.length && out[out.length - 1] === '') out.pop();
  return out;
}

/** The indent the file already uses: its first indented line. Default 2 spaces. */
function indentOf(text) {
  if (text) {
    for (const line of splitlines(text).slice(1)) {
      const stripped = line.replace(/^[ \t]+/, '');
      if (stripped && stripped.length < line.length) return line.slice(0, line.length - stripped.length);
    }
  }
  return 2;
}

function dump(data, original) {
  let out = dumps(data, { indent: indentOf(original), ensureAscii: false });
  if (original !== null && original.startsWith('\ufeff')) out = `\ufeff${out}`;
  if (original === null || original.endsWith('\n')) out += '\n';
  if (original !== null && original.includes('\r\n')) out = out.replaceAll('\n', '\r\n');
  return out;
}

function flatten(obj, prefix, out) {
  for (const [k, v] of obj) {
    if (v instanceof Map && v.size > 0) flatten(v, [...prefix, k], out);
    else out.push([joinKey([...prefix, k]), v]);
  }
}

function deepClone(v) {
  if (v instanceof Map) return new Map([...v].map(([k, x]) => [k, deepClone(x)]));
  if (Array.isArray(v)) return v.map(deepClone);
  return v;
}

/** Python `==` on parsed JSON (dict comparison ignores order). */
function deepEqual(a, b) {
  if (a instanceof Map) {
    if (!(b instanceof Map) || a.size !== b.size) return false;
    for (const [k, x] of a) if (!b.has(k) || !deepEqual(x, b.get(k))) return false;
    return true;
  }
  if (Array.isArray(a)) {
    return Array.isArray(b) && a.length === b.length && a.every((x, i) => deepEqual(x, b[i]));
  }
  return a === b;
}

function parentOf(p) {
  const i = p.lastIndexOf('/');
  if (i < 0) return '.';
  return i === 0 ? '/' : p.slice(0, i);
}

export class JsonFiles {
  /** @param {string} pattern */
  constructor(pattern) {
    this.pattern = validatePattern(pattern);
    this.multi = pattern.includes('*');
  }

  _fill(root, locale, name = null) {
    if (!locale || LOCALE_BAD.test(locale) || !isPrintable(locale)) {
      throw new ConfigError(`locale ${pyRepr(locale)} cannot be used in a file path`);
    }
    let rel = this.pattern.replaceAll(LOCALE_PLACEHOLDER, () => locale);
    if (name !== null) rel = rel.split('*').join(name);
    return joinPath(root, rel);
  }

  /** The file (or, with a `*`, the folder) for a locale. Used in messages. */
  pathForLocale(root, locale) {
    const p = this._fill(root, locale);
    return this.multi ? parentOf(p) : p;
  }

  sourcePresent(root, locale) {
    return this.files(root, locale).length > 0;
  }

  hasSource(root, locale) {
    return this.sourcePresent(root, locale);
  }

  /** [name the `*` matched, path] per file of a locale, sorted. Name is null single-file. */
  files(root, locale) {
    if (!this.multi) {
      const p = this._fill(root, locale);
      return isFile(p) ? [[null, p]] : [];
    }
    const fileGlob = this._fill(root, locale);
    const folder = parentOf(fileGlob);
    if (!isDir(folder)) return [];
    const base = fileGlob.slice(fileGlob.lastIndexOf('/') + 1);
    const star = base.indexOf('*');
    const head = base.slice(0, star);
    const tail = base.slice(star + 1);
    const found = [];
    for (const n of sortedCp(fs.readdirSync(folder))) {
      const f = joinPath(folder, n);
      if (!isFile(f) || n.startsWith('.') || n.length < head.length + tail.length + 1) continue;
      if (!(n.startsWith(head) && n.endsWith(tail))) continue;
      const name = n.slice(head.length, n.length - tail.length);
      if (!nameOk(name)) {
        eprint(`warning: ${f}: file name not supported, skipped`);
        continue;
      }
      found.push([name, f]);
    }
    return found;
  }

  _target(root, locale, name) {
    if (!this.multi) return this._fill(root, locale);
    if (!nameOk(name)) return null;
    return this._fill(root, locale, name);
  }

  _serverKey(name, flat) {
    return name === null ? flat : `${name}#${flat}`;
  }

  _route(serverKey) {
    if (!this.multi) return [null, serverKey];
    const i = serverKey.indexOf('#');
    return i < 0 ? null : [serverKey.slice(0, i), serverKey.slice(i + 1)];
  }

  // --- push -----------------------------------------------------------------

  scanSource(root, locale) {
    const entries = [];
    for (const [name, file] of this.files(root, locale)) {
      const [data] = load(file);
      const flat = [];
      flatten(data, [], flat);
      const leftAlone = [];
      for (const [key, value] of flat) {
        if (typeof value !== 'string') {
          leftAlone.push(key);
          continue;
        }
        if (isBlank(value)) continue;
        if (splitFlatKey(key).includes('')) {
          // An empty key at any level: no i18n library looks one up.
          leftAlone.push(key || '""');
          continue;
        }
        entries.push({
          key: this._serverKey(name, key),
          sourceText: value,
          context: null,
          maxLength: null,
          forms: null,
        });
      }
      if (leftAlone.length) {
        const shown = leftAlone.slice(0, 5).join(', ');
        const more = leftAlone.length > 5 ? ` and ${leftAlone.length - 5} more` : '';
        eprint(
          `note: ${file}: left ${leftAlone.length} value(s) alone that are not ` +
            `text (arrays, numbers, true/false/null, empty objects): ${shown}${more}`,
        );
      }
    }
    return { entries, skippedTheme: [] };
  }

  // --- pull -----------------------------------------------------------------

  /**
   * Merge `translations` into the locale's files; write each changed one atomically.
   * New keys go where the source file has them, relative to the keys the target
   * already holds; nothing already in the target moves.
   *
   * @param {string} root
   * @param {string} locale
   * @param {Map<string, any>} translations
   * @param {{sourceLocale?: string | null}} [opts]
   */
  writeTranslations(root, locale, translations, opts = {}) {
    const sourceLocale = opts.sourceLocale ?? null;
    /** @type {Map<string, [string | null, Map<string, any>]>} */
    const byTarget = new Map();
    let unroutable = 0;
    for (const [serverKey, text] of translations) {
      const routed = this._route(serverKey);
      const target = routed === null ? null : this._target(root, locale, routed[0]);
      if (routed === null || target === null) {
        unroutable++;
        continue;
      }
      if (!byTarget.has(target)) byTarget.set(target, [routed[0], new Map()]);
      byTarget.get(target)[1].set(routed[1], text);
    }
    if (unroutable) {
      eprint(
        `warning: ${locale}: ignored ${unroutable} key(s) that name no file ` +
          `matching '${this.pattern}'`,
      );
    }

    const skipped = [];
    const planned = [];
    // Read and merge every file before writing any, so a corrupt file fails the
    // locale before it has half-written the others.
    for (const [target, [name, items]] of byTarget) {
      const [data, original] = load(target, true);
      const before = deepClone(data);
      let orderHint = new Map();
      if (sourceLocale !== null && sourceLocale !== locale) {
        const src = this._target(root, sourceLocale, name);
        if (src !== null) [orderHint] = load(src);
      }
      for (const [flat, text] of items) {
        if (typeof text !== 'string' || !text) {
          skipped.push(flat);
          continue;
        }
        const parts = splitFlatKey(flat);
        // Push never sends a key with an empty segment; writing one would leave the
        // file holding a key the next push rejects.
        if (parts.includes('') || !setPath(data, parts, text, orderHint)) skipped.push(flat);
      }
      // Untouched files are never rewritten: that keeps a file whose spacing the
      // writer would lay out differently byte-identical when nothing in it changed.
      if (deepEqual(data, before)) continue;
      planned.push([target, dump(data, original)]);
    }
    if (skipped.length) {
      const shown = sortedCp(skipped).slice(0, 5).join(', ');
      eprint(
        `warning: ${locale}: left ${skipped.length} key(s) unwritten: the local file ` +
          `holds something other than text there, or the translation was empty ` +
          `(${shown}). Fix the file, then run pull --full to fetch them again.`,
      );
    }

    for (const [target, newText] of planned) {
      fs.mkdirSync(path.dirname(target), { recursive: true });
      const tmp = path.join(path.dirname(target), `.${path.basename(target)}.tmp`);
      // Bytes, so the line endings are exactly the ones `dump` chose.
      fs.writeFileSync(tmp, encodeUtf8(newText));
      fs.renameSync(tmp, target);
    }
  }
}

/** Add a new `key` to `obj` in place, after the nearest key that precedes it in `hint`. */
function insertOrdered(obj, key, value, hint) {
  if (!(hint instanceof Map) || !hint.has(key)) {
    obj.set(key, value);
    return;
  }
  const hintKeys = [...hint.keys()];
  const before = new Set(hintKeys.slice(0, hintKeys.indexOf(key)));
  const items = [...obj];
  let pos = 0;
  items.forEach(([k], i) => {
    if (before.has(k)) pos = i + 1;
  });
  items.splice(pos, 0, [key, value]);
  obj.clear();
  for (const [k, v] of items) obj.set(k, v);
}

/** Set the string at `parts`; false (nothing changed) if the file has a non-string there. */
function setPath(data, parts, text, hint) {
  let node = data;
  for (const part of parts.slice(0, -1)) {
    let child = node.has(part) ? node.get(part) : null;
    const subHint = hint instanceof Map ? (hint.get(part) ?? null) : null;
    if (child === null && !node.has(part)) {
      child = new Map();
      insertOrdered(node, part, child, hint);
    } else if (!(child instanceof Map)) {
      return false;
    }
    node = child;
    hint = subHint;
  }
  const last = parts[parts.length - 1];
  if (node.has(last)) {
    if (typeof node.get(last) !== 'string') return false;
    node.set(last, text);
  } else {
    insertOrdered(node, last, text, hint);
  }
  return true;
}
