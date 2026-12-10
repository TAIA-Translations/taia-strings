// Xcode String Catalogs, `.xcstrings`: reader and writer (port of
// taia_strings/formats/xcstrings.py; the module docstring there is the full description of the
// behaviour and applies unchanged).
//
// One JSON file holds every language: `path` is that file (`Localizable.xcstrings`) and never
// contains `{locale}` or `{qualifier}`. The catalog's `sourceLanguage` must be the configured
// source locale. Pull touches only `strings.<key>.localizations.<locale>`; the file is read
// losslessly (number tokens, key order, BOM, trailing newline, `\/`) and written back in Xcode's
// own layout, so a pull that changes one value changes only that value's lines.
//
// Objects are `Map`s (insertion order, any key) and numbers are `Raw` with their source text,
// both from pyjson.js. Python's `_Num` is `Raw` here (`verbatim`, compared by text).
//
// Names keep the Python spelling where that helps reading the two files side by side.

import fs from 'node:fs';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import { JSONDecodeError, Raw, cmpCp, loads } from '../pyjson.js';
import { decodeUtf8, isBlank, isFile, joinPath, pyRepr, sortedCp } from '../pyutil.js';
import { CLDR_ORDER } from './android_files.js';
import { placeholders, writeAtomic } from './ios_strings.js';
import { heldWarning } from './po_files.js';

export const DEFAULT_PATH = 'Localizable.xcstrings';
const BOM = Buffer.from([0xef, 0xbb, 0xbf]);
// A `\/` that is an escape: preceded by an even number of backslashes (`\\/` is not one).
const REAL_SLASH = /(?<!\\)(?:\\\\)*\\\//;

// Why a string is left alone, in the order the note lists them.
const REASONS = new Map([
  ['no_translate', 'marked shouldTranslate false'],
  ['stale', 'stale (Xcode found no use in the code)'],
  ['device', 'with device variations'],
  ['substitution', 'with substitutions'],
  ['plural_no_other', 'plural without an "other" form'],
  ['unsupported', 'in a shape taia-strings does not read'],
  ['plural_for_singular', 'sent as a plural for a singular source'],
  ['singular_for_plural', 'sent as a singular for a plural source'],
  ['has_variations', 'whose localization already has variations'],
  ['has_substitutions', 'whose localization already has substitutions'],
  ['empty', 'with an empty source text or translation'],
]);

const isMap = (v) => v instanceof Map;
/** dict.get(key) with a missing key and a JSON null both None (null). */
const pget = (map, key) => map.get(key) ?? null;

export function validatePattern(pattern) {
  const example = DEFAULT_PATH;
  if (typeof pattern !== 'string' || !pattern) {
    throw new ConfigError(`path must be a non-empty string such as ${pyRepr(example)}`);
  }
  const parts = pattern.split('/').filter((x) => x !== '' && x !== '.');
  if (pattern.startsWith('/') || parts.includes('..') || pattern.includes('\\')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must be relative to --dir, use '/' and never '..'`);
  }
  if (pattern.includes('{locale}') || pattern.includes('{qualifier}')) {
    throw new ConfigError(
      `path ${pyRepr(pattern)}: format 'xcstrings' keeps every language in one file, so the ` +
        `path names that file and has no {locale} or {qualifier}; write ${pyRepr(example)}`,
    );
  }
  if (pattern.includes('*')) {
    throw new ConfigError(`path ${pyRepr(pattern)}: format 'xcstrings' reads one file, no '*'`);
  }
  if (!pattern.endsWith('.xcstrings')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must end in .xcstrings`);
  }
  return pattern;
}

// --- reading the file ---------------------------------------------------------

export class Doc {
  constructor(file, data, bom, newline, slash, canonical) {
    this.path = file;
    this.data = data;
    this.bom = bom;
    this.newline = newline; // the file ends with a line break
    this.slash = slash; // the file escapes `/` as `\/`
    this.canonical = canonical; // writing it back unchanged gives the same bytes
  }

  get strings() {
    return this.data.get('strings');
  }

  get source() {
    return this.data.get('sourceLanguage');
  }

  /** @returns {Buffer} */
  encode() {
    const text = dumps(this.data, this.slash) + (this.newline ? '\n' : '');
    return Buffer.concat([this.bom ? BOM : Buffer.alloc(0), Buffer.from(text, 'utf-8')]);
  }
}

/** @returns {Doc} */
export function parse(data, file) {
  const bom = data.length >= 3 && data[0] === 0xef && data[1] === 0xbb && data[2] === 0xbf;
  let text;
  try {
    text = decodeUtf8(bom ? data.subarray(3) : data);
  } catch (e) {
    if (e?.name === 'UnicodeDecodeError') {
      const reason = e.message.slice(e.message.lastIndexOf(': ') + 2);
      throw new ConfigError(`${file}: not valid UTF-8 text (${reason})`);
    }
    throw e;
  }
  let root;
  try {
    root = loads(text, {
      numbers: 'raw',
      onDuplicate: (k) => new ConfigError(`${file}: the key ${pyRepr(k)} appears twice in one object`),
    });
  } catch (e) {
    if (e instanceof JSONDecodeError) {
      throw new ConfigError(`${file}: line ${e.lineno}: not valid JSON (${e.msg})`);
    }
    if (e instanceof RangeError) throw new ConfigError(`${file}: nested too deeply to read`);
    throw e;
  }
  if (!isMap(root)) {
    throw new ConfigError(`${file}: not a string catalog: the top level is not an object`);
  }
  if (typeof root.get('sourceLanguage') !== 'string') {
    throw new ConfigError(`${file}: not a string catalog: no \`sourceLanguage\``);
  }
  if (!isMap(root.get('strings'))) {
    throw new ConfigError(`${file}: not a string catalog: no \`strings\` object`);
  }
  const newline = text.endsWith('\n');
  const slash = REAL_SLASH.test(text);
  const canonical = dumps(root, slash) + (newline ? '\n' : '') === text;
  return new Doc(file, root, bom, newline, slash, canonical);
}

export function load(file) {
  return parse(fs.readFileSync(file), file);
}

// --- writing in Xcode's layout ------------------------------------------------

const ESCAPES = new Map([
  ['"', '\\"'], ['\\', '\\\\'], ['\n', '\\n'], ['\r', '\\r'], ['\t', '\\t'], ['\b', '\\b'], ['\f', '\\f'],
]);

function str(text, slash) {
  let out = '"';
  for (const c of text) {
    const cp = c.codePointAt(0);
    if (ESCAPES.has(c)) out += ESCAPES.get(c);
    else if (c === '/' && slash) out += '\\/';
    else if (cp < 0x20 || (cp >= 0xd800 && cp <= 0xdfff)) out += `\\u${cp.toString(16).padStart(4, '0')}`;
    else out += c;
  }
  return `${out}"`;
}

/** `node` as Xcode writes JSON: `"key" : value`, and a blank line inside an empty object. */
export function dumps(node, slash, depth = 0) {
  const pad = '  '.repeat(depth);
  if (isMap(node)) {
    if (!node.size) return `{\n\n${pad}}`;
    const body = [...node].map(([k, v]) => `${pad}  ${str(k, slash)} : ${dumps(v, slash, depth + 1)}`).join(',\n');
    return `{\n${body}\n${pad}}`;
  }
  if (Array.isArray(node)) {
    if (!node.length) return `[\n\n${pad}]`;
    return `[\n${node.map((v) => `${pad}  ${dumps(v, slash, depth + 1)}`).join(',\n')}\n${pad}]`;
  }
  if (typeof node === 'string') return str(node, slash);
  if (node === true) return 'true';
  if (node === false) return 'false';
  if (node === null || node === undefined) return 'null';
  return node instanceof Raw ? node.text : String(node);
}

/** Python `==` on parsed JSON: dicts compare without regard to order, numbers by their token. */
function deepEq(a, b) {
  if (a instanceof Raw || b instanceof Raw) return a instanceof Raw && b instanceof Raw && a.text === b.text;
  if (isMap(a) || isMap(b)) {
    if (!isMap(a) || !isMap(b) || a.size !== b.size) return false;
    for (const [k, v] of a) if (!b.has(k) || !deepEq(v, b.get(k))) return false;
    return true;
  }
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((x, i) => deepEq(x, b[i]));
  }
  return a === b;
}

// --- reading a string ---------------------------------------------------------

const info = (reason, text = '', forms = null, context = null) => ({ reason, text, forms, context });

function unitValue(node) {
  const unit = isMap(node) ? pget(node, 'stringUnit') : null;
  const value = isMap(unit) ? pget(unit, 'value') : null;
  return typeof value === 'string' ? value : null;
}

function classify(key, node, source, includeStale = false) {
  if (!isMap(node)) return info('unsupported');
  if (node.get('shouldTranslate') === false) return info('no_translate');
  if (node.get('extractionState') === 'stale' && !includeStale) return info('stale');
  const comment = pget(node, 'comment');
  const context = typeof comment === 'string' && comment ? comment : null;
  const locs = pget(node, 'localizations');
  if (locs !== null && !isMap(locs)) return info('unsupported');
  const src = locs && locs.size ? pget(locs, source) : null;
  let forms = null;
  let text;
  if (src === null) {
    text = key;
  } else if (!isMap(src)) {
    return info('unsupported');
  } else if (src.has('substitutions')) {
    return info('substitution');
  } else if (src.has('variations')) {
    const variation = src.get('variations');
    if (!isMap(variation)) return info('unsupported');
    if (variation.has('device')) return info('device');
    const plural = pget(variation, 'plural');
    if (!isMap(plural) || !plural.size) return info('unsupported');
    forms = {};
    for (const [cat, form] of plural) {
      const value = unitValue(form);
      if (!CLDR_ORDER.includes(cat) || value === null) return info('unsupported');
      forms[cat] = value;
    }
    if (Object.values(forms).some((v) => v.includes('%#@'))) return info('substitution');
    if (!('other' in forms)) return info('plural_no_other');
    text = forms.other;
  } else {
    const value = unitValue(src);
    if (value === null) return info('unsupported');
    text = value;
  }
  if (forms === null && text.includes('%#@')) return info('substitution');
  if (isBlank(text)) return info('empty');
  return info(null, text, forms, context);
}

/** sorted((a - b).elements()) for two Maps of counts. */
function counterDiffElements(a, c) {
  const out = [];
  for (const [k, v] of a) {
    const d = v - (c.get(k) ?? 0);
    for (let i = 0; i < d; i++) out.push(k);
  }
  return sortedCp(out);
}

function drift(source, translation, mayDrop = false) {
  const want = placeholders(source);
  const got = placeholders(translation);
  const problems = mayDrop ? [] : counterDiffElements(want, got).map((p) => `missing ${p}`);
  problems.push(...counterDiffElements(got, want).map((p) => `extra ${p}`));
  return problems.join(', ') || null;
}

function shown(keys, limit = 5) {
  const text = sortedCp(keys).slice(0, limit).map(pyRepr).join(', ');
  return text + (keys.length > limit ? ` and ${keys.length - limit} more` : '');
}

function counts(counter) {
  return [...REASONS]
    .filter(([r]) => counter.get(r))
    .map(([r, label]) => `${counter.get(r)} ${label}`)
    .join(', ');
}

const bump = (counter, reason) => counter.set(reason, (counter.get(reason) ?? 0) + 1);
const total = (counter) => [...counter.values()].reduce((a, b) => a + b, 0);

// --- editing ------------------------------------------------------------------

/** Add `key` at its sorted place if the existing keys are sorted, else at the end. */
function insert(node, key, value) {
  const keys = [...node.keys()];
  const items = [...node];
  let at = items.length;
  if (keys.every((k, i) => i === 0 || cmpCp(keys[i - 1], k) <= 0)) {
    // bisect.bisect: after any equal key
    let lo = 0;
    let hi = keys.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (cmpCp(key, keys[mid]) < 0) hi = mid;
      else lo = mid + 1;
    }
    at = lo;
  }
  items.splice(at, 0, [key, value]);
  node.clear();
  for (const [k, v] of items) node.set(k, v);
}

const unit = (state, value) => new Map([['state', state], ['value', value]]);
const unitNode = (state, value) => new Map([['stringUnit', unit(state, value)]]);

/** Whether a stringUnit already is `value`, so writing it would only touch the state. */
function sameUnit(u, state, value) {
  if (!isMap(u) || u.get('value') !== value) return false;
  const cur = u.get('state');
  return cur === state || (state === 'needs_review' && cur === 'translated');
}

/** Put `value` in the localization's stringUnit, in place. False if nothing changed. */
function setUnit(loc, state, value) {
  const u = pget(loc, 'stringUnit');
  if (u === null) {
    insert(loc, 'stringUnit', unit(state, value));
    return true;
  }
  if (sameUnit(u, state, value)) return false;
  if (u.has('state')) {
    u.set('state', state);
  } else {
    const items = [['state', state], ...u];
    u.clear();
    for (const [k, v] of items) u.set(k, v);
  }
  u.set('value', value);
  return true;
}

export class XcStrings {
  /** The one catalog file a `path` names. */
  constructor(pattern, sourceLocale = 'en', includeStale = false) {
    this.pattern = validatePattern(pattern);
    this.sourceLocale = sourceLocale;
    this.includeStale = includeStale;
  }

  static _norm(locale) {
    return locale.replaceAll('_', '-').toLowerCase();
  }

  /** The catalog: the same file for every locale. */
  pathForLocale(root, locale) {
    const bad = typeof locale !== 'string' || !locale;
    if (bad || locale.includes('/') || locale.includes('\\') || locale.includes('..')) {
      throw new ConfigError(`locale ${pyRepr(locale)} cannot be used as a folder name`);
    }
    return joinPath(root, this.pattern);
  }

  sourcePresent(root, locale) {
    return isFile(this.pathForLocale(root, locale));
  }

  _checkSource(doc, sourceLocale) {
    if (XcStrings._norm(doc.source) !== XcStrings._norm(sourceLocale)) {
      throw new ConfigError(
        `${doc.path}: the catalog's sourceLanguage is ${pyRepr(doc.source)} but the source ` +
          `locale is ${pyRepr(sourceLocale)}; set \`source_locale\` to ${pyRepr(doc.source)} or fix the ` +
          `catalog`,
      );
    }
  }

  // --- push -----------------------------------------------------------------

  scanSource(root, locale) {
    const file = this.pathForLocale(root, locale);
    if (!isFile(file)) return { entries: [], skippedTheme: [], skippedKeys: [] };
    const doc = load(file);
    this._checkSource(doc, locale);
    const entries = [];
    const left = new Map();
    const stale = [];
    for (const [key, node] of doc.strings) {
      const got = classify(key, node, doc.source, this.includeStale);
      if (got.reason === 'empty') continue;
      if (got.reason === 'stale') {
        // Name it only if --include-stale would really push it.
        const again = classify(key, node, doc.source, true);
        if (again.reason === null) stale.push(key);
        else if (again.reason !== 'empty') bump(left, again.reason);
        continue;
      }
      if (got.reason) {
        bump(left, got.reason);
        continue;
      }
      entries.push({ key, sourceText: got.text, context: got.context, maxLength: null, forms: got.forms });
    }
    if (left.size) {
      eprint(`note: ${file}: left ${total(left)} string(s) out: ${counts(left)}`);
    }
    if (stale.length) {
      // Stale is Xcode's guess that the code no longer uses the key. A key built at
      // run time looks the same, and would never be translated.
      eprint(
        `warning: ${file}: skipped ${stale.length} string(s) Xcode marks stale: ` +
          `${shown(stale)}. A key built in code can look stale to Xcode; if any of ` +
          `these are still in use, pass --include-stale to push them.`,
      );
    }
    return { entries, skippedTheme: [], skippedKeys: stale };
  }

  // --- pull -----------------------------------------------------------------

  /**
   * Set the `<locale>` localization of each translated string; write only on a change.
   * A plural that has a form the export lacks is left as it is, with a warning: replacing the
   * set would delete a translated form. Returns those keys, so pull does not count them as
   * written.
   *
   * @param {string} root
   * @param {string} locale
   * @param {Map<string, any>} translations
   * @param {{sourceLocale?: string | null, approved?: boolean, plurals?: Map<string, any>, language?: string | null}} [opts]
   * @returns {string[]}
   */
  writeTranslations(root, locale, translations, opts = {}) {
    const plurals = opts.plurals ?? new Map();
    const file = this.pathForLocale(root, locale);
    const sourceLocale = opts.sourceLocale || this.sourceLocale;
    const norm = XcStrings._norm;
    if ([norm(this.sourceLocale), norm(sourceLocale)].includes(norm(locale))) {
      eprint(`warning: ${locale} is the source locale; nothing written to ${file}`);
      return [];
    }
    if (!isFile(file)) {
      eprint(`warning: ${locale}: no catalog (${file}) to write into; nothing written`);
      return [];
    }
    const doc = load(file);
    this._checkSource(doc, sourceLocale);
    if (norm(locale) === norm(doc.source)) {
      eprint(`warning: ${locale} is the catalog's sourceLanguage; nothing written to ${file}`);
      return [];
    }

    const state = (opts.approved ?? true) ? 'translated' : 'needs_review';
    const missing = [];
    const left = new Map();
    const refused = [];
    const held = []; // [plural, its on-disk forms the export lacks]
    let changed = 0;
    // The spelling the catalog already uses for this locale, found across every string
    // once, so a key with no localization yet is written the same way.
    const spellings = new Set();
    for (const node of doc.strings.values()) {
      if (isMap(node) && isMap(node.get('localizations'))) {
        for (const k of node.get('localizations').keys()) if (norm(k) === norm(locale)) spellings.add(k);
      }
    }
    if (spellings.size > 1) {
      const [first, second] = sortedCp(spellings);
      throw new ConfigError(
        `${file}: the localizations ${pyRepr(first)} and ${pyRepr(second)} are both ${pyRepr(locale)}; ` +
          `use one spelling before pulling`,
      );
    }
    if (spellings.size) locale = [...spellings][0];
    const counted = new Set(); // a key sent as both singular and plural is counted once

    const leave = (key, reason) => {
      if (!counted.has(key)) {
        counted.add(key);
        bump(left, reason);
      }
    };

    const target = (key) => {
      const node = pget(doc.strings, key);
      if (node === null) {
        if (!missing.includes(key)) missing.push(key);
        return null;
      }
      const got = classify(key, node, doc.source, this.includeStale);
      if (got.reason) {
        leave(key, got.reason);
        return null;
      }
      return [node, got];
    };

    const localizations = (node) => {
      let locs = pget(node, 'localizations');
      if (locs === null) {
        locs = new Map();
        insert(node, 'localizations', locs);
      }
      return isMap(locs) ? locs : null;
    };

    for (const [key, text] of translations) {
      const found = target(key);
      if (found === null) continue;
      const [node, got] = found;
      if (got.forms !== null) {
        leave(key, 'singular_for_plural');
        continue;
      }
      if (typeof text !== 'string' || isBlank(text)) {
        leave(key, 'empty');
        continue;
      }
      const why = drift(got.text, text);
      if (why) {
        refused.push([key, why]);
        continue;
      }
      const locs = localizations(node); // `target` already refused a malformed one
      const cur = pget(locs, locale);
      if (cur === null) {
        insert(locs, locale, unitNode(state, text));
        changed += 1;
      } else if (isMap(cur) && cur.has('substitutions')) {
        leave(key, 'has_substitutions');
      } else if (!isMap(cur) || cur.has('variations')) {
        leave(key, isMap(cur) ? 'has_variations' : 'unsupported');
      } else if (!isMap(cur.has('stringUnit') ? cur.get('stringUnit') : new Map())) {
        leave(key, 'unsupported');
      } else if (setUnit(cur, state, text)) {
        changed += 1;
      }
    }

    for (const [key, forms] of plurals) {
      const found = target(key);
      if (found === null) continue;
      const [node, got] = found;
      if (got.forms === null) {
        leave(key, 'plural_for_singular');
        continue;
      }
      if (
        !isMap(forms) ||
        !forms.has('other') ||
        [...forms].some(([c, t]) => !CLDR_ORDER.includes(c) || typeof t !== 'string' || isBlank(t))
      ) {
        leave(key, 'empty');
        continue;
      }
      let bad = null;
      for (const [cat, text] of forms) {
        const ref = cat in got.forms ? got.forms[cat] : got.forms.other;
        const why = drift(ref, text, cat !== 'other');
        if (why) {
          bad = `${cat}: ${why}`;
          break;
        }
      }
      if (bad) {
        refused.push([key, bad]);
        continue;
      }
      const locs = localizations(node);
      const cur = pget(locs, locale);
      if (cur === null) {
        const fresh = new Map(sortedCp(forms.keys()).map((c) => [c, unitNode(state, forms.get(c))]));
        insert(locs, locale, new Map([['variations', new Map([['plural', fresh]])]]));
        changed += 1;
        continue;
      }
      if (isMap(cur) && cur.has('substitutions')) {
        leave(key, 'has_substitutions');
        continue;
      }
      const variation = isMap(cur) ? pget(cur, 'variations') : null;
      if (
        !isMap(cur) ||
        cur.has('stringUnit') ||
        (variation !== null && (!isMap(variation) || variation.has('device')))
      ) {
        leave(key, variation !== null ? 'has_variations' : 'unsupported');
        continue;
      }
      let old = variation !== null ? pget(variation, 'plural') : null;
      if (old !== null && !isMap(old)) {
        leave(key, 'unsupported');
        continue;
      }
      old = old ?? new Map();
      const extra = CLDR_ORDER.filter((c) => old.has(c) && !forms.has(c));
      if (extra.length) {
        // Apple may use any category (`zero`) in any language, so any extra form holds.
        held.push([key, extra]);
        continue;
      }
      const next = new Map();
      for (const c of sortedCp(forms.keys())) {
        const o = old.get(c);
        const u = isMap(o) ? pget(o, 'stringUnit') : null;
        next.set(c, sameUnit(u, state, forms.get(c)) ? o : unitNode(state, forms.get(c)));
      }
      if (deepEq(next, old)) continue;
      if (variation === null) insert(cur, 'variations', new Map([['plural', next]]));
      else variation.set('plural', next);
      changed += 1;
    }

    if (missing.length) {
      eprint(
        `note: ${locale}: ${missing.length} key(s) from Taia are not in ${file} and were ` +
          `not added (${shown(missing)})`,
      );
    }
    if (left.size) eprint(`note: ${locale}: left alone: ${counts(left)}`);
    if (left.get('stale')) {
      eprint(
        `note: ${locale}: ${left.get('stale')} stale string(s) were skipped; pass ` +
          `--include-stale to write them. Taia won't send these again in a normal ` +
          `pull, so run \`pull --full --include-stale\` once.`,
      );
    }
    for (const [key, extra] of held.slice(0, 5)) {
      eprint(heldWarning(locale, opts.language || locale, key, extra));
    }
    if (held.length > 5) eprint(`warning: ${locale}: and ${held.length - 5} more plural(s) left untouched`);
    if (refused.length) {
      const list = refused.slice(0, 5).map(([k, why]) => `${pyRepr(k)} (${why})`).join(', ');
      const more = refused.length > 5 ? ` and ${refused.length - 5} more` : '';
      eprint(
        `warning: ${locale}: refused ${refused.length} translation(s) that drop or add ` +
          `a placeholder: ${list}${more}`,
      );
    }
    const heldKeys = held.map(([k]) => k);
    if (!changed) return heldKeys;
    if (!doc.canonical) {
      eprint(
        `note: ${file}: was not in Xcode's own layout, so the diff is larger than the ` +
          `changed values; Xcode rewrites it the same way on save`,
      );
    }
    writeAtomic(file, doc.encode());
    return heldKeys;
  }
}
