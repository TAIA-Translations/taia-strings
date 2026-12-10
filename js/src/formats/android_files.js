// Android `strings.xml`: reader and writer (port of
// taia_strings/formats/android_files.py; the module docstring there is the full description
// of the behaviour, plurals included, and applies unchanged: a `<plurals>` that has a form the
// language uses and the export lacks is left untouched with a warning, never trimmed).
//
// One file per locale, found by a `path` pattern with `{qualifier}`
// (`app/src/main/res/values{qualifier}/strings.xml`). The source locale is the unqualified
// `values/`; a target maps to Android's resource qualifier by `androidQualifier`.
//
// Pull never regenerates a file from server state: it replaces only the inside of the
// `<string>` elements Taia has a translation for and writes the file only if something changed,
// so everything else stays byte-identical. That needs the byte offsets of elements and comments,
// which Python takes from expat and this port from the tokenizer in android_xml.js.
//
// SAFETY: a plural key is written only with the categories the export sent, and only when the
// export has `other` (a `<plurals>` without it breaks the app); a key whose forms are not all
// present in the export is never in `plurals` at all.
//
// Names keep the Python spelling where that helps reading the two files side by side.

import fs from 'node:fs';
import path from 'node:path';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import {
  PY_SPACE,
  decodeUtf8,
  encodeUtf8,
  excText,
  isBlank,
  isFile,
  isOsError,
  joinPath,
  pyRepr,
  pyStrip,
  sortedCp,
} from '../pyutil.js';
import { XmlError, parseXml } from './android_xml.js';
import { heldWarning, usedPluralCategories } from './po_files.js';

export const DEFAULT_PATH = 'app/src/main/res/values{qualifier}/strings.xml';
export const QUALIFIER_PLACEHOLDER = '{qualifier}';
export const CLDR_ORDER = ['zero', 'one', 'two', 'few', 'many', 'other'];
// Android still creates these old ISO 639 codes (`values-iw`), so a project may have them.
const LEGACY_LANGUAGES = new Map([['he', 'iw'], ['id', 'in'], ['yi', 'ji']]);

const S = PY_SPACE; // Python's \s and str.isspace()

// A tag with quote-aware attribute values (`>` may sit inside one). Not `<!` or `<?`.
const TAG_SRC = String.raw`<(?![!?])[^<>"']*(?:(?:"[^"]*"|'[^']*')[^<>"']*)*>`;
const tagRe = () => new RegExp(TAG_SRC, 'g');
const TOKEN_SRC =
  `(?<comment><!--.*?-->)|(?<cdata><!\\[CDATA\\[.*?\\]\\]>)|(?<pi><\\?.*?\\?>)` +
  `|(?<tag>${TAG_SRC})|(?<entity>&[^;&<${S}]*;)|(?<text>[^<&]+)|(?<stray>[<&])`;
// printf conversions as Android's formatter reads them, date/time ones included as one
// placeholder each. No space flag, so the French "100 % de" is not a placeholder.
const placeholderRe = () =>
  /%(?:\p{Nd}+\$)?[-#+0,(]*\p{Nd}*(?:(?:\.\p{Nd}+)?[bBhHsScCdoxXeEfgGaA]|[tT][A-Za-z])/gu;
// aapt2 treats these as transparent: they do not split a whitespace run or make a string styled.
const XLIFF = /^<\/?xliff:/;
const ENTITIES = new Map([['amp', '&'], ['lt', '<'], ['gt', '>'], ['quot', '"'], ['apos', "'"]]);
const SPACE = ' \t\n\r';
const XML_DECL_ENCODING = /^(?:\xef\xbb\xbf)?[ \t\n\r\f\v]*<\?xml[^>]*?encoding[ \t\n\r\f\v]*=[ \t\n\r\f\v]*["']([^"']+)/;

// --- Python helpers -------------------------------------------------------------------------

const LSTRIP = new RegExp(`^[${S}]+`);
const lstrip = (s) => s.replace(LSTRIP, '');

/** bytes.strip() / rstrip() white space. */
const isByteWs = (b) => b === 0x20 || (b >= 0x09 && b <= 0x0d);

function bytesRstrip(buf) {
  let e = buf.length;
  while (e > 0 && isByteWs(buf[e - 1])) e--;
  return buf.subarray(0, e);
}

function bytesIsBlank(buf, from = 0, to = buf.length) {
  for (let i = from; i < to; i++) if (!isByteWs(buf[i])) return false;
  return true;
}

/** data.rfind(b"\n", 0, end) */
function rfindNl(data, end) {
  for (let i = end - 1; i >= 0; i--) if (data[i] === 0x0a) return i;
  return -1;
}

const b = (s) => Buffer.from(s, 'latin1');
const NL_AT = Buffer.from('<!--');

/** collections.Counter helpers (Map<string, number>). */
const counter = (items = []) => {
  const m = new Map();
  for (const x of items) m.set(x, (m.get(x) ?? 0) + 1);
  return m;
};
const counterPlus = (a, c) => {
  const m = new Map();
  for (const src of [a, c]) for (const [k, v] of src) if (v > 0) m.set(k, (m.get(k) ?? 0) + v);
  return m;
};
/** sorted((a - b).elements()) */
const counterDiffElements = (a, c) => {
  const out = [];
  for (const [k, v] of a) {
    const n = v - (c.get(k) ?? 0);
    for (let i = 0; i < n; i++) out.push(k);
  }
  return sortedCp(out);
};

// --- the pattern ----------------------------------------------------------------------------

export function validatePattern(pattern) {
  const example = 'app/src/main/res/values{qualifier}/strings.xml';
  if (typeof pattern !== 'string' || !pattern) {
    throw new ConfigError(`path must be a non-empty string such as ${pyRepr(example)}`);
  }
  const parts = pattern.split('/').filter((x) => x !== '' && x !== '.');
  if (pattern.startsWith('/') || parts.includes('..') || pattern.includes('\\')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must be relative to --dir, use '/' and never '..'`);
  }
  if (pattern.includes('{locale}')) {
    throw new ConfigError(
      `path ${pyRepr(pattern)}: format 'android' uses {qualifier}, not {locale}; write ${pyRepr(example)}`,
    );
  }
  if (pattern.split(QUALIFIER_PLACEHOLDER).length - 1 !== 1) {
    throw new ConfigError(
      `path ${pyRepr(pattern)} must contain {qualifier} exactly once, for example ${pyRepr(example)}`,
    );
  }
  if (!pattern.endsWith('.xml')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must end in .xml`);
  }
  if (pattern.includes('*')) {
    throw new ConfigError(`path ${pyRepr(pattern)}: format 'android' reads one file per locale, no '*'`);
  }
  return pattern;
}

/**
 * The resource-directory suffix (with its leading dash) for a Taia locale.
 *
 * `de` -> `-de`, `pt-BR` -> `-pt-rBR`, `sr-Latn` -> `-b+sr+Latn`, `es-419` -> `-b+es+419`,
 * `fil` -> `-b+fil`.
 */
export function androidQualifier(locale) {
  if (typeof locale !== 'string' || !locale) {
    throw new ConfigError("locale must be a non-empty string such as 'de' or 'pt-BR'");
  }
  const parts = locale.split(/[-_]/);
  if (!parts.every((p) => /^[A-Za-z0-9]+$/.test(p))) {
    throw new ConfigError(`locale ${pyRepr(locale)} cannot be mapped to an Android qualifier`);
  }
  let lang = parts[0];
  if (!(/^[A-Za-z]+$/.test(lang) && lang.length >= 2 && lang.length <= 3)) {
    throw new ConfigError(
      `locale ${pyRepr(locale)} cannot be mapped to an Android qualifier: the language must be 2 or 3 letters`,
    );
  }
  lang = lang.toLowerCase();
  if (parts.length === 1 && lang.length === 2) return `-${lang}`;
  if (parts.length === 2 && lang.length === 2 && parts[1].length === 2 && /^[A-Za-z]+$/.test(parts[1])) {
    return `-${lang}-r${parts[1].toUpperCase()}`;
  }
  const cased = [lang];
  for (const p of parts.slice(1)) {
    if (p.length === 4 && /^[A-Za-z]+$/.test(p)) {
      cased.push(p[0].toUpperCase() + p.slice(1).toLowerCase());
    } else if (p.length === 2 && /^[A-Za-z]+$/.test(p)) {
      cased.push(p.toUpperCase());
    } else {
      cased.push(p);
    }
  }
  return `-b+${cased.join('+')}`;
}

// --- reading the file -----------------------------------------------------------------------

/** One direct child of `<resources>`, with the byte offsets of its pieces. */
class Child {
  constructor(tag, attrs, start, cstart) {
    this.tag = tag;
    this.attrs = attrs; // Map
    this.start = start; // start of the start tag
    this.cstart = cstart; // end of the start tag (start of the content)
    this.cend = 0; // start of the end tag (== cstart for a self-closing element)
    this.end = 0; // end of the end tag
    this.selfClosing = false;
    this.lead = 0; // start of the comments attached above it (== start when there are none)
    this.comments = [];
  }

  get name() {
    return this.attrs.has('name') ? this.attrs.get('name') : null;
  }
}

/** One `<item quantity="...">` of a `<plurals>`, with its byte offsets in the file. */
class Item {
  constructor(quantity, attrs, start, cstart, cend, end) {
    this.quantity = quantity;
    this.attrs = attrs;
    this.start = start;
    this.cstart = cstart;
    this.cend = cend;
    this.end = end;
  }
}

/** What the inside of a `<string>` says. */
class Decoded {
  constructor(text, tags, onlyCdata, reference, cdataTags, hasComment) {
    this.text = text;
    // The real tag tokens, as written in the file. They are markup (a styled string).
    this.tags = tags;
    this.onlyCdata = onlyCdata;
    this.reference = reference;
    // `<...>` that sit as text inside CDATA (HTML for getString). Used for the drift check only.
    this.cdataTags = cdataTags;
    this.hasComment = hasComment;
  }

  /** A CDATA string whose point is its HTML or `&`: it is written back as CDATA. */
  get cdataSpecial() {
    return this.onlyCdata && (this.cdataTags.size > 0 || this.text.includes('&'));
  }
}

class Doc {
  constructor(file, data, rootStart, rootCstart, rootCend, rootEnd, rootSelfClosing, children, eol) {
    this.path = file;
    this.data = data;
    this.rootStart = rootStart;
    this.rootCstart = rootCstart;
    this.rootCend = rootCend;
    this.rootEnd = rootEnd;
    this.rootSelfClosing = rootSelfClosing;
    this.children = children;
    this.eol = eol;
    this._cache = new Map();
    this._items = new Map();
  }

  inner(child) {
    return decodeUtf8(this.data.subarray(child.cstart, child.cend));
  }

  /**
   * The `<item>` children of a `<plurals>`; null if it holds anything else.
   *
   * Whitespace between the items is fine; another element, text or a comment is not a plain
   * list of items, and pull leaves such a `<plurals>` alone.
   */
  items(child) {
    if (!this._items.has(child.start)) this._items.set(child.start, parseItems(this.data, child));
    return this._items.get(child.start);
  }

  itemDecoded(item) {
    if (!this._cache.has(item.start)) {
      this._cache.set(item.start, decodeInner(decodeUtf8(this.data.subarray(item.cstart, item.cend))));
    }
    return this._cache.get(item.start);
  }

  /** Why a `<plurals>` cannot be pushed, or null. Pull is more tolerant (see `kind`). */
  pluralProblem(child) {
    const items = this.items(child);
    if (!items || !items.length) return 'no items';
    const seen = new Set();
    for (const it of items) {
      if (!CLDR_ORDER.includes(it.quantity) || seen.has(it.quantity)) return 'unknown or repeated quantity';
      seen.add(it.quantity);
      const dec = this.itemDecoded(it);
      if (dec.reference) return 'resource reference';
      if (isBlank(dec.text)) return 'empty item';
    }
    if (!seen.has('other')) return "no 'other' item";
    return null;
  }

  decoded(child) {
    if (!this._cache.has(child.start)) this._cache.set(child.start, decodeInner(this.inner(child)));
    return this._cache.get(child.start);
  }

  /**
   * `ok` for a translatable string, `plural` for a `<plurals>` taia-strings handles, else why it
   * is left alone. `push` asks the stricter question: can it be sent?
   */
  kind(child, push = false) {
    if (child.tag === 'string') {
      if (child.attrs.get('translatable') === 'false') return 'translatable=false';
      if (child.attrs.has('product')) return 'product';
      if (this.decoded(child).reference) return 'reference';
      return 'ok';
    }
    if (child.tag === 'plurals') {
      if (child.attrs.get('translatable') === 'false') return 'translatable=false';
      if (child.name === null || this.items(child) === null || (push && this.pluralProblem(child))) {
        return 'plurals';
      }
      return 'plural';
    }
    if (child.tag === 'string-array') return child.tag;
    return 'other';
  }

  plurals() {
    const m = new Map();
    for (const c of this.children) if (c.tag === 'plurals' && c.name !== null) m.set(c.name, c);
    return m;
  }

  strings() {
    const m = new Map();
    for (const c of this.children) {
      if (c.tag === 'string' && c.name !== null && !c.attrs.has('product')) m.set(c.name, c);
    }
    return m;
  }
}

/** The `<item>`s of a `<plurals>` child, or null if its content is not just items. */
function parseItems(data, child) {
  if (child.selfClosing) return [];
  if (data.subarray(child.cstart, child.cend).includes(NL_AT)) return null;
  const base = child.start;
  let depth = 0;
  const items = [];
  const openItem = [];
  let plain = true;
  try {
    parseXml(data.subarray(child.start, child.end), {
      start(name, attrs, idx, tagEnd, selfClosing) {
        depth++;
        if (depth !== 2) return;
        if (name !== 'item' || selfClosing) {
          plain = false;
          return;
        }
        openItem.push(new Item(attrs.has('quantity') ? attrs.get('quantity') : null, new Map(attrs), base + idx, base + tagEnd, 0, 0));
      },
      end(name, idx, after) {
        if (depth === 2 && openItem.length) {
          const item = openItem.pop();
          item.cend = base + idx;
          item.end = base + after;
          items.push(item);
        }
        depth--;
      },
      text(t) {
        if (depth === 1 && !isBlank(t)) plain = false;
      },
    });
  } catch (e) {
    if (e instanceof XmlError) return null;
    throw e;
  }
  return plain ? items : null;
}

function checkBytes(data, file) {
  if ((data[0] === 0xff && data[1] === 0xfe) || (data[0] === 0xfe && data[1] === 0xff)) {
    throw new ConfigError(`${file}: not UTF-8 (it has a UTF-16 byte order mark)`);
  }
  try {
    decodeUtf8(data);
  } catch (e) {
    if (e?.name === 'UnicodeDecodeError') throw new ConfigError(`${file}: not UTF-8 (${e.message})`);
    throw e;
  }
  const m = XML_DECL_ENCODING.exec(data.toString('latin1'));
  if (m) {
    const enc = Buffer.from(m[1], 'latin1');
    // `.decode("ascii", "replace")`: a non-ASCII byte becomes U+FFFD.
    const shown = [...enc].map((x) => (x < 0x80 ? String.fromCharCode(x) : '�')).join('');
    // Only `utf-8` itself: expat treats `utf8` or `UTF_8` as an unknown single-byte encoding and
    // refuses any non-ASCII byte, so a pull that wrote `ü` would leave a file nothing can read.
    if (shown.toLowerCase() !== 'utf-8') {
      throw new ConfigError(
        `${file}: the XML declaration says encoding=${pyRepr(shown)}; taia-strings reads UTF-8 strings.xml files only`,
      );
    }
  }
  if (data.includes('<!DOCTYPE') || data.includes('<!ENTITY')) {
    throw new ConfigError(`${file}: DOCTYPE/entity declarations are refused (a real strings.xml has none)`);
  }
}

export function parse(data, file) {
  checkBytes(data, file);
  let depth = 0;
  const root = {};
  const children = [];
  // Direct children in file order: {comment: [start, end, text]} or {elem: Child}.
  const items = [];
  let cur = null;
  try {
    parseXml(data, {
      start(name, attrs, idx, tagEnd, selfClosing) {
        depth++;
        if (depth === 1) {
          if (name !== 'resources') {
            throw new ConfigError(`${file}: the root element is <${name}>, expected <resources>`);
          }
          root.start = idx;
          root.cstart = tagEnd;
          root.self = selfClosing;
        } else if (depth === 2) {
          cur = new Child(name, new Map(attrs), idx, tagEnd);
          cur.selfClosing = selfClosing;
          items.push({ elem: cur });
        }
      },
      end(name, idx, after) {
        if (depth === 2) {
          if (cur.selfClosing) {
            cur.cend = cur.end = cur.cstart;
          } else {
            cur.cend = idx;
            cur.end = after;
          }
          children.push(cur);
        } else if (depth === 1) {
          if (root.self) {
            root.cend = root.end = root.cstart;
          } else {
            root.cend = idx;
            root.end = after;
          }
        }
        depth--;
      },
      comment(idx, after, text) {
        if (depth === 1) items.push({ comment: [idx, after, text] });
      },
    });
  } catch (e) {
    if (e instanceof XmlError) {
      throw new ConfigError(`${file}:${e.line}: not well-formed XML (${e.message})`);
    }
    throw e;
  }

  // A comment belongs to the element after it when only whitespace lies between.
  for (let n = 0; n < items.length; n++) {
    if (!items[n].elem) continue;
    const child = items[n].elem;
    let boundary = child.start;
    let j = n - 1;
    while (j >= 0 && items[j].comment) {
      const [cs, ce, text] = items[j].comment;
      if (!bytesIsBlank(data, ce, boundary)) break;
      if (!isBlank(text)) child.comments.unshift(pyStrip(text));
      boundary = cs;
      j--;
    }
    child.lead = boundary;
  }

  const eol = data.includes('\r\n') ? '\r\n' : '\n';
  return new Doc(file, data, root.start, root.cstart, root.cend, root.end, root.self, children, eol);
}

export function load(file) {
  let data;
  try {
    data = fs.readFileSync(file);
  } catch (e) {
    if (isOsError(e)) throw new ConfigError(`${file}: could not be read (${excText(e)})`);
    throw e;
  }
  const doc = parse(data, file);
  const seen = new Set();
  for (const c of doc.children) {
    if (c.tag === 'string') {
      if (c.name === null) throw new ConfigError(`${file}: a <string> without a name attribute`);
      // `product` variants of one name are valid; the same name and product is not.
      const key = JSON.stringify([c.name, c.attrs.has('product') ? c.attrs.get('product') : null]);
      if (seen.has(key)) {
        throw new ConfigError(`${file}: duplicate <string name=${pyRepr(c.name)}>; aapt rejects this`);
      }
      seen.add(key);
    }
  }
  return doc;
}

// --- the text model -------------------------------------------------------------------------

function entityOf(ref) {
  const body = ref.slice(1, -1);
  if (body.startsWith('#x') || body.startsWith('#X')) {
    const digits = body.slice(2).replace(/^0+(?=.)/, '');
    if (!/^[0-9a-fA-F]+$/.test(digits)) return ref;
    const v = digits.length > 8 ? Infinity : parseInt(digits, 16);
    return v <= 0x10ffff ? String.fromCodePoint(v) : ref;
  }
  if (body.startsWith('#')) {
    const digits = body.slice(1).replace(/^0+(?=.)/, '');
    if (!/^[0-9]+$/.test(digits)) return ref;
    const v = digits.length > 8 ? Infinity : parseInt(digits, 10);
    return v <= 0x10ffff ? String.fromCodePoint(v) : ref;
  }
  return ENTITIES.has(body) ? ENTITIES.get(body) : ref;
}

/**
 * The Taia text of a `<string>`'s content, by aapt2's rules.
 *
 * Whitespace collapses per text run (a run ends at a tag), and the quotes split runs, so
 * `a "" b` is two spaces. A string with no markup other than `xliff:g` is trimmed on its first
 * and last raw text segment, before collapsing.
 */
export function decodeInner(inner) {
  const pieces = []; // [kind, text, from CDATA]
  const tags = new Map();
  let cdataCount = 0;
  let otherContent = false;
  let sawComment = false;
  for (const m of inner.matchAll(new RegExp(TOKEN_SRC, 'gs'))) {
    const g = m.groups;
    const s = m[0];
    if (g.comment !== undefined || g.pi !== undefined) {
      sawComment = true;
      continue;
    }
    if (g.cdata !== undefined) {
      pieces.push(['t', s.slice(9, -3), true]);
      cdataCount++;
    } else if (g.tag !== undefined) {
      pieces.push(['tag', s, false]);
      tags.set(s, (tags.get(s) ?? 0) + 1);
      otherContent = true;
    } else if (g.entity !== undefined) {
      pieces.push(['t', entityOf(s), false]);
      otherContent = true;
    } else {
      pieces.push(['t', s, false]);
      if (!isBlank(s)) otherContent = true;
    }
  }
  const onlyCdata = cdataCount === 1 && !otherContent;
  const stripped = lstrip(inner);
  const reference = (stripped[0] === '@' || stripped[0] === '?') && stripped !== '';

  // Adjacent text pieces join first: `\` + `&apos;` is the escape `\'`.
  const runs = []; // {kind: 'run', chars: [[ch, cd]]} | {kind: 'tag' | 'xtag', s}
  for (const [kind, s, cd] of pieces) {
    if (kind === 'tag') {
      runs.push({ kind: XLIFF.test(s) ? 'xtag' : 'tag', s });
      continue;
    }
    if (!runs.length || runs[runs.length - 1].kind !== 'run') runs.push({ kind: 'run', chars: [] });
    const last = runs[runs.length - 1].chars;
    for (const ch of s) last.push([ch, cd]);
  }

  // An unstyled string is trimmed on the raw text, before whitespace collapses: leading
  // whitespace of the first text segment and trailing whitespace of the last. Segments split at
  // every tag, xliff:g included. Quotes are not whitespace, but an escaped trailing space
  // (`a\ `) is trimmed, as aapt2 does. An empty CDATA is not a segment.
  if ([...tags.keys()].every((t) => XLIFF.test(t))) {
    const texts = runs.filter((r) => r.kind === 'run' && r.chars.length).map((r) => r.chars);
    if (texts.length) {
      const first = texts[0];
      while (first.length && SPACE.includes(first[0][0])) first.shift();
      const last = texts[texts.length - 1];
      while (last.length && SPACE.includes(last[last.length - 1][0])) last.pop();
    }
  }

  const out = []; // [char, from CDATA]
  let quoted = false;
  let lastSpace = false;
  for (const run of runs) {
    if (run.kind === 'tag' || run.kind === 'xtag') {
      for (const ch of run.s) out.push([ch, false]);
      if (run.kind === 'tag') {
        // A span tag ends the text run and aapt2 starts unquoted after it.
        quoted = false;
        lastSpace = false;
      }
      continue;
    }
    const chars = run.chars;
    let i = 0;
    while (i < chars.length) {
      const [ch, cd] = chars[i];
      i++;
      if (ch === '\\') {
        if (i >= chars.length) break;
        const [nxt, ncd] = chars[i];
        i++;
        lastSpace = false;
        const hexa = chars.slice(i, i + 4).map((c) => c[0]).join('');
        const hm = /^[0-9a-fA-F]{1,4}/.exec(hexa);
        if (nxt === 'n') out.push(['\n', ncd]);
        else if (nxt === 't') out.push(['\t', ncd]);
        else if (nxt === 'u' && hm) {
          out.push([String.fromCodePoint(parseInt(hm[0], 16)), ncd]);
          i += hm[0].length;
        } else out.push([nxt, ncd]);
      } else if (ch === '"') {
        quoted = !quoted;
        lastSpace = false;
      } else if (SPACE.includes(ch) && !quoted) {
        if (!lastSpace) {
          out.push([' ', cd]);
          lastSpace = true;
        }
      } else {
        out.push([ch, cd]);
        lastSpace = false;
      }
    }
  }
  const text = out.map((c) => c[0]).join('');
  // out[m.start()][1] with Python's code point index: flags per UTF-16 unit instead.
  const flags = [];
  for (const [ch, cd] of out) for (let k = 0; k < ch.length; k++) flags.push(cd);
  const cdataTags = new Map();
  for (const m of text.matchAll(tagRe())) {
    if (flags[m.index]) cdataTags.set(m[0], (cdataTags.get(m[0]) ?? 0) + 1);
  }
  return new Decoded(text, tags, onlyCdata, reference, cdataTags, sawComment);
}

/**
 * The inside of a `<string>` that `decodeInner` turns back into `text`.
 *
 * Only `realTags` (the markup of the source element) are written as tags; any other `<...>` is
 * text and is escaped. In CDATA nothing is markup.
 */
export function encodeText(text, realTags, cdata) {
  const remaining = cdata ? new Map() : new Map(realTags);
  const units = []; // [kind, text]
  let pos = 0;
  for (const m of text.matchAll(tagRe())) {
    if ((remaining.get(m[0]) ?? 0) > 0) {
      remaining.set(m[0], remaining.get(m[0]) - 1);
      if (m.index > pos) units.push(['t', text.slice(pos, m.index)]);
      units.push(['tag', m[0]]);
      pos = m.index + m[0].length;
    }
  }
  if (pos < text.length) units.push(['t', text.slice(pos)]);
  // aapt2 trims a string without tags and leaves a styled one alone.
  const styled = units.some(([kind, s]) => kind === 'tag' && !XLIFF.test(s));

  // aapt2 trims the first text segment's start and the last one's end, whichever tags
  // (xliff:g included) come before or after them.
  const tUnits = [];
  units.forEach(([kind], n) => {
    if (kind === 't') tUnits.push(n);
  });
  const firstT = tUnits.length ? tUnits[0] : -1;
  const lastT = tUnits.length ? tUnits[tUnits.length - 1] : -1;

  const out = [];
  let sp = false; // the last thing written was a plain space (it would swallow the next)
  units.forEach(([kind, s], n) => {
    if (kind === 'tag') {
      out.push(s);
      if (!XLIFF.test(s)) sp = false; // a span tag ends the run; an xliff tag does not
      return;
    }
    const chars = Array.from(s);
    chars.forEach((ch, i) => {
      if (ch === ' ') {
        const trimmed = !styled && ((n === firstT && i === 0) || (n === lastT && i === chars.length - 1));
        if (trimmed || sp) {
          out.push('\\u0020');
          sp = false;
        } else {
          out.push(' ');
          sp = true;
        }
        return;
      }
      sp = false;
      const cp = ch.codePointAt(0);
      if (ch === '\\') out.push('\\\\');
      else if (ch === "'") out.push("\\'");
      else if (ch === '"') out.push('\\"');
      else if (ch === '\n') out.push('\\n');
      else if (ch === '\t') out.push('\\t');
      else if (cp < 0x20) out.push(`\\u${cp.toString(16).padStart(4, '0')}`);
      else if (!cdata && ch === '&') out.push('&amp;');
      else if (!cdata && ch === '<') out.push('&lt;');
      else if (!cdata && ch === '>') out.push('&gt;');
      else if (!out.length && (ch === '@' || ch === '?')) out.push(`\\${ch}`);
      else out.push(ch);
    });
  });
  const body = out.join('');
  return cdata ? `<![CDATA[${body}]]>` : body;
}

const ALLOWED_PERCENT = /%%|%n|%t[A-Za-z]/g;

/** A `%` left once `%%`, `%n`, `%tY` and the recognised placeholders are removed. */
function hasStrayPercent(text) {
  return text.replace(ALLOWED_PERCENT, '').replace(placeholderRe(), '').includes('%');
}

/** Whether an element is a format string for aapt2 (`formatted="false"`, any case, is not). */
function isFormatted(attrs) {
  const v = attrs.has('formatted') ? attrs.get('formatted') : 'true';
  return pyStrip(v).toLowerCase() !== 'false';
}

/**
 * aapt2's `VerifyJavaStringFormat`: more than one substitution with at least one that is not
 * numbered (`%1$s`). A `%` that ends the string is not read, `%%` is skipped, and a `%` followed
 * (after flags) by one of `DFKMWZkmwyz` means a Time format that aapt2 does not check at all.
 */
export function aapt2RefusesFormat(text) {
  const n = text.length;
  let i = 0;
  let argCount = 0;
  let nonpositional = false;
  while (i < n) {
    if (text[i] === '%' && i + 1 < n) {
      i++;
      if ('%n'.includes(text[i])) {
        i++;
        continue;
      }
      argCount++;
      let j = i;
      while (j < n && '0123456789'.includes(text[j])) j++;
      if (j > i) {
        i = j;
        if (i < n && text[i] !== '$') nonpositional = true;
      } else if (text[i] === '<') {
        nonpositional = true;
        i++;
        if (i < n && text[i] === '$') i++;
      } else {
        nonpositional = true;
      }
      while (i < n && '-#+ ,(0123456789'.includes(text[i])) i++;
      if (i < n && 'DFKMWZkmwyz'.includes(text[i])) return false;
    }
    if (i < n) i++;
  }
  return argCount > 1 && nonpositional;
}

function stripTags(text, wanted) {
  return text.replace(tagRe(), (m) => (wanted.has(m) ? '' : m));
}

export function placeholders(text, wanted) {
  return counter(
    [...stripTags(text, wanted).replaceAll('%%', '').matchAll(placeholderRe())].map((m) => m[0]),
  );
}

/**
 * Why `translation` may not stand in for `source`, or null.
 *
 * A tag is a `<...>` that the source has as markup or as HTML inside CDATA. Any other `<...>` in
 * the translation is plain text (`Press <Enter>`) and is escaped on write. `checkPlaceholders`
 * follows the source element's `formatted`; `checkFormat` (aapt2's own non-positional rule)
 * follows the element being written. `allowDroppedPlaceholders` is for a plural form other than
 * `other` ("one file" for "%d file"): it may leave a placeholder out, never add one.
 */
function drift(source, translation, checkPlaceholders, checkFormat = true, allowDroppedPlaceholders = false) {
  const wanted = counterPlus(source.tags, source.cdataTags);
  const problems = [];
  const bare = stripTags(translation, wanted);
  let stray = false;
  if (checkPlaceholders) {
    const want = placeholders(source.text, wanted);
    const got = placeholders(translation, wanted);
    if (!allowDroppedPlaceholders) problems.push(...counterDiffElements(want, got).map((p) => `missing ${p}`));
    problems.push(...counterDiffElements(got, want).map((p) => `extra ${p}`));
    if (want.size && hasStrayPercent(bare)) {
      // aapt2 reads `% d` or `% f` as a substitution, and a second one in a format with `%1$s`
      // fails the build.
      problems.push("stray '%': write %% for a literal percent sign");
      stray = true;
    }
  }
  // A styled string (markup other than xliff:g) is not checked by aapt2.
  const styled = [...source.tags.keys()].some((t) => !XLIFF.test(t));
  if (checkFormat && !stray && !styled && aapt2RefusesFormat(bare)) {
    // Even when the source has no placeholder: `%s %d` or `% à 20 % x`.
    problems.push(
      "multiple non-positional '%' substitutions: number them (%1$s) or write %% for a literal percent sign",
    );
  }
  const gotT = counter([...translation.matchAll(tagRe())].map((m) => m[0]).filter((t) => wanted.has(t)));
  problems.push(...counterDiffElements(wanted, gotT).map((t) => `missing ${t}`));
  problems.push(...counterDiffElements(gotT, wanted).map((t) => `extra ${t}`));
  return problems.join(', ') || null;
}

/** Whether an `<xliff:g>` opens inside another one (aapt2 rejects that). */
function nestedXliff(content) {
  let depth = 0;
  for (const m of content.matchAll(tagRe())) {
    const tag = m[0];
    if (tag.startsWith('<xliff:g') && !tag.endsWith('/>')) {
      depth++;
      if (depth > 1) return true;
    } else if (tag.startsWith('</xliff:g')) {
      depth--;
    }
  }
  return false;
}

const XMLNS = () => new RegExp(`xmlns:([^${S}=/>]+)[${S}]*=[${S}]*(?:"[^"]*"|'[^']*')`, 'g');
const TAG_NAME = new RegExp(`^<[^${S}/>]*`);
const QUOTED = /"[^"]*"|'[^']*'/g;
const PREFIXED = () => /(?<![\p{L}\p{N}_.:-])([A-Za-z_][\p{L}\p{N}_.-]*):[A-Za-z_]/gu;

/** The root start tag without its closing `>` (and without a self-closing `/`). */
function rootTag(doc) {
  const tag = doc.data.subarray(doc.rootStart, doc.rootCstart);
  return doc.rootSelfClosing ? bytesRstrip(tag.subarray(0, tag.length - 2)) : tag.subarray(0, tag.length - 1);
}

/** prefix -> the `xmlns:prefix="..."` text, as written in a start tag. */
function decls(tag) {
  const m = new Map();
  for (const x of tag.replace(TAG_NAME, '').matchAll(XMLNS())) m.set(x[1], x[0]);
  return m;
}

/** The namespace declarations on the root. */
const declared = (doc) => decls(decodeUtf8(rootTag(doc)));

/** The namespace declarations on a child's own start tag. */
const elementDecls = (doc, child) => decls(decodeUtf8(doc.data.subarray(child.start, child.cstart)));

/** Prefixes the tags inside `content` declare themselves (`<q:b xmlns:q="u">`). */
function localPrefixes(content) {
  const out = new Set();
  for (const m of content.matchAll(tagRe())) for (const p of decls(m[0]).keys()) out.add(p);
  return out;
}

/** Namespace prefixes the markup in `content` uses (element and attribute names). */
function usedPrefixes(content) {
  const used = new Set();
  for (const m of content.matchAll(tagRe())) {
    for (const x of m[0].replace(QUOTED, '""').matchAll(PREFIXED())) used.add(x[1]);
  }
  used.delete('xml');
  used.delete('xmlns');
  return used;
}

/**
 * Whether `content` parses, namespaces resolved, as the inside of a `<string>` under this file's
 * root (plus the `extra` declarations that would be added to it).
 */
export function wellFormed(doc, content, extra = '', stringAttrs = '') {
  const rt = decodeUtf8(rootTag(doc)) + (extra ? ` ${extra}` : '') + '>';
  const open = '<string' + (stringAttrs ? ` ${stringAttrs}` : '') + '>';
  const xml = `${rt}${open}${content}</string></resources>`;
  try {
    parseXml(xml, {}, { ns: true });
  } catch (e) {
    if (e instanceof XmlError) return false;
    throw e;
  }
  return true;
}

// --- notes ----------------------------------------------------------------------------------

const NOTE_LABELS = [
  ['plurals', '<plurals>'],
  ['string-array', '<string-array>'],
  ['translatable=false', 'translatable="false"'],
  ['product', 'product="..."'],
  ['reference', 'resource reference'],
  ['other', 'other resources'],
];

function leftAloneNote(file, doc, verb, push = false) {
  const counts = new Map();
  const names = [];
  for (const c of doc.children) {
    const kind = doc.kind(c, push);
    if (kind === 'ok' || kind === 'plural') continue;
    counts.set(kind, (counts.get(kind) ?? 0) + 1);
    names.push(c.name || c.tag);
  }
  if (!counts.size) return;
  const parts = NOTE_LABELS.filter(([k]) => counts.get(k)).map(([k, label]) => `${counts.get(k)} ${label}`).join(', ');
  const shown = names.slice(0, 3).map(pyRepr).join(', ');
  const more = names.length > 3 ? ` and ${names.length - 3} more` : '';
  eprint(`note: ${file}: ${verb} ${parts}: ${shown}${more}`);
}

// --- the layout -----------------------------------------------------------------------------

const xmlAttr = (value) => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');

/** The start tag of a self-closing `<string .../>`, turned into an opening tag. */
function expand(doc, child) {
  return Buffer.concat([bytesRstrip(doc.data.subarray(child.start, child.cstart - 2)), b('>')]);
}

function indentOf(data, child) {
  const nl = rfindNl(data, child.start);
  const seg = data.subarray(nl + 1, child.start);
  return nl >= 0 && bytesIsBlank(seg) ? seg : b('    ');
}

function atLineStart(data, pos) {
  const nl = rfindNl(data, pos);
  return nl >= 0 && bytesIsBlank(data, nl + 1, pos);
}

const itemXml = (quantity, content) => encodeUtf8(`<item quantity="${quantity}">${content}</item>`);

/** What sits between two `<item>`s of this `<plurals>`: the file's own, else a new line. */
function itemsSeparator(doc, plurals, items) {
  if (items.length >= 2) return doc.data.subarray(items[0].end, items[1].start);
  if (atLineStart(doc.data, items[0].start)) {
    return Buffer.concat([b(doc.eol), indentOf(doc.data, items[0])]);
  }
  return Buffer.concat([b(doc.eol), indentOf(doc.data, plurals), b('    ')]);
}

const joinBuffers = (parts, sep) => {
  const out = [];
  parts.forEach((p, i) => {
    if (i) out.push(sep);
    out.push(p);
  });
  return Buffer.concat(out);
};

/**
 * The byte range of a target `<plurals>`'s items and what replaces it.
 *
 * Everything outside the first and last `<item>` (the start tag with its attributes, the
 * indentation, the end tag) is left as the file has it.
 */
function pluralEdit(tgt, tp, written, sp, source) {
  const xml = written.map(([q, c]) => itemXml(q, c));
  const items = tgt.items(tp) || [];
  if (items.length) {
    return [items[0].start, items[items.length - 1].end, joinBuffers(xml, itemsSeparator(tgt, tp, items))];
  }
  const eol = b(tgt.eol);
  const base = indentOf(tgt.data, tp);
  const srcItems = (source !== null && sp !== null ? source.items(sp) : null) || [];
  const ind = srcItems.length && source !== null ? indentOf(source.data, srcItems[0]) : Buffer.concat([base, b('    ')]);
  const body = Buffer.concat([...xml.map((x) => Buffer.concat([eol, ind, x])), eol, base]);
  if (tp.selfClosing) {
    return [tp.start, tp.end, Buffer.concat([expand(tgt, tp), body, b('</plurals>')])];
  }
  return [tp.cstart, tp.cend, body];
}

/** How far this `<plurals>`'s first item is indented beyond the element, or null. */
function itemStep(doc, plurals) {
  const items = doc.items(plurals) || [];
  if (!items.length || !atLineStart(doc.data, items[0].start)) return null;
  const own = indentOf(doc.data, plurals);
  const step = indentOf(doc.data, items[0]);
  return step.subarray(0, own.length).equals(own) && step.length > own.length ? step.subarray(own.length) : null;
}

/**
 * A fresh `<plurals name="...">` for a target that lacks it. Its items are indented like the
 * target's own plurals (`step`), else like the source's.
 */
function newPluralElement(source, c, written, eol, indent, step = null) {
  const st = (step && step.length ? step : null) || itemStep(source, c) || b('    ');
  const name = xmlAttr(c.name || '');
  const formatted = c.attrs.has('formatted') ? c.attrs.get('formatted') : null;
  const extra = formatted !== null ? ` formatted="${xmlAttr(formatted)}"` : '';
  const parts = [encodeUtf8(`<plurals name="${name}"${extra}>`)];
  for (const [q, content] of written) parts.push(eol, indent, st, itemXml(q, content));
  parts.push(eol, indent, b('</plurals>'));
  return Buffer.concat(parts);
}

export class AndroidFiles {
  /** The file layout one `path` pattern describes. */
  constructor(pattern, sourceLocale = 'en') {
    this.pattern = validatePattern(pattern);
    this.sourceLocale = sourceLocale;
  }

  static _norm(locale) {
    return locale.replaceAll('_', '-').toLowerCase();
  }

  _isSource(locale) {
    return AndroidFiles._norm(locale) === AndroidFiles._norm(this.sourceLocale);
  }

  _path(root, qualifier) {
    return joinPath(root, this.pattern.replaceAll(QUALIFIER_PLACEHOLDER, () => qualifier));
  }

  /** The locale's file: `values/` for the source locale, else its qualifier's. */
  pathForLocale(root, locale) {
    if (this._isSource(locale)) return this._path(root, '');
    const file = this._path(root, androidQualifier(locale));
    if (!isFile(file)) {
      const parts = locale.split(/[-_]/);
      const legacy = LEGACY_LANGUAGES.get(parts[0].toLowerCase());
      if (legacy !== undefined) {
        const old = this._path(root, androidQualifier([legacy, ...parts.slice(1)].join('-')));
        if (isFile(old)) return old;
      }
    }
    return file;
  }

  hasSource(root, locale) {
    return isFile(this.pathForLocale(root, locale));
  }

  // --- push ---------------------------------------------------------------------------------

  scanSource(root, locale) {
    const file = this.pathForLocale(root, locale);
    if (!isFile(file)) return { entries: [], skippedTheme: [] };
    const doc = load(file);
    const entries = [];
    for (const c of doc.children) {
      const kind = doc.kind(c, true);
      if (kind === 'plural' && c.name !== null) {
        const items = doc.items(c);
        const byQ = new Map();
        for (const it of items) if (it.quantity) byQ.set(it.quantity, doc.itemDecoded(it).text);
        const forms = {};
        for (const q of CLDR_ORDER) if (byQ.has(q)) forms[q] = byQ.get(q);
        entries.push({
          key: c.name,
          sourceText: forms.other,
          context: c.comments.join('\n') || null,
          maxLength: null,
          forms,
        });
        continue;
      }
      if (kind !== 'ok') continue;
      const text = doc.decoded(c).text;
      if (isBlank(text)) continue;
      entries.push({
        key: c.name,
        sourceText: text,
        context: c.comments.join('\n') || null,
        maxLength: null,
        forms: null,
      });
    }
    leftAloneNote(file, doc, 'left alone', true);
    return { entries, skippedTheme: [] };
  }

  // --- pull ---------------------------------------------------------------------------------

  /**
   * Set the text of each translated `<string>` and `<plurals>` (`plurals` is the export's
   * `{key: {cldr category: text}}`); write the file only if it changed. `language` is accepted for
   * symmetry with the other formats: the categories come from the export itself, so Android
   * needs no plural rule table.
   *
   * @param {string} root
   * @param {string} locale
   * @param {Map<string, any>} translations
   * @param {{sourceLocale?: string | null, approved?: boolean, plurals?: Map<string, Map<string, any>>, language?: string | null}} [opts]
   */
  writeTranslations(root, locale, translations, opts = {}) {
    const sourceLocale = opts.sourceLocale ?? null;
    const plurals = opts.plurals ?? new Map();
    if (this._isSource(locale) || (sourceLocale !== null && locale === sourceLocale)) {
      eprint(`warning: ${locale} is the source locale; nothing written to ${this.pathForLocale(root, this.sourceLocale)}`);
      return [];
    }
    const target = this.pathForLocale(root, locale);
    let source = null;
    if (sourceLocale !== null) {
      const srcPath = this.pathForLocale(root, sourceLocale);
      if (isFile(srcPath)) source = load(srcPath);
    }

    let tgt = null;
    if (isFile(target) && !bytesIsBlank(fs.readFileSync(target))) tgt = load(target);
    if (tgt === null && source === null) {
      eprint(
        `warning: ${locale}: ${target} does not exist and there is no source file to create it from; nothing written`,
      );
      return [];
    }
    // The document the strings are read against and the one whose root is used.
    const base = tgt !== null ? tgt : source;
    const tgtStrings = tgt !== null ? tgt.strings() : new Map();
    // Names the target has only as something else: a plural, an array, a product variant.
    const tgtOther = new Set();
    if (tgt !== null) {
      for (const c of tgt.children) {
        if (c.name && (c.tag !== 'string' || c.attrs.has('product'))) tgtOther.add(c.name);
      }
    }
    const srcStrings = source !== null ? source.strings() : new Map();
    const tgtPlurals = tgt !== null ? tgt.plurals() : new Map();
    const srcPlurals = source !== null ? source.plurals() : new Map();
    // Names the target has as something other than a plural.
    const used = usedPluralCategories(locale, opts.language ?? null);
    const tgtNotPlural = new Set();
    if (tgt !== null) for (const c of tgt.children) if (c.name && c.tag !== 'plurals') tgtNotPlural.add(c.name);

    const skipped = [];
    const commented = [];
    const refused = [];
    const dropped = new Map(); // plural -> dead forms its rewrite removes
    const held = []; // [plural key, its on-disk forms the export lacks]
    const unwritable = [];
    const edits = [];
    const fresh = new Map();
    const newPlurals = new Map();
    const nsAdd = new Map(); // prefix -> declaration to add to the target root
    const haveNs = declared(base);
    const sourceNs = source !== null ? declared(source) : new Map();

    /**
     * The element content for `text`, or null (and `unwritable` says why).
     *
     * `own` are the declarations the written element's start tag already has, `avail` the ones
     * that can be copied from the source when the content needs more. The prefixes it needs are
     * added to `nsAdd`.
     */
    const build = (key, text, refDec, cdata, own, avail) => {
      if (text.includes('<!DOCTYPE') || text.includes('<!ENTITY')) {
        // The file would be refused on every later read.
        unwritable.push([key, 'contains a DOCTYPE or entity declaration']);
        return null;
      }
      if (cdata && text.includes(']]>')) {
        unwritable.push([key, 'contains ]]>, which cannot sit in CDATA']);
        return null;
      }
      const content = encodeText(text, refDec.tags, cdata);
      // Prefixes the written element can see: the target root, the element's own start tag (the
      // copied source element's, when the file is created from the source) and the tags in the
      // content. Anything else is taken from the source and put on the target root.
      let missing = new Set();
      if (!cdata) {
        const local = localPrefixes(content);
        missing = new Set(
          [...usedPrefixes(content)].filter((p) => !haveNs.has(p) && !nsAdd.has(p) && !own.has(p) && !local.has(p)),
        );
      }
      const unbound = sortedCp([...missing].filter((p) => !avail.has(p)));
      if (unbound.length) {
        unwritable.push([key, `uses the namespace prefix ${pyRepr(unbound[0])}, which no file declares`]);
        return null;
      }
      const sortedMissing = sortedCp(missing);
      const extra = [...nsAdd.values(), ...sortedMissing.map((p) => avail.get(p))].join(' ');
      if (decodeInner(content).text !== text || !wellFormed(base, content, extra, [...own.values()].join(' '))) {
        unwritable.push([key, 'tags are not properly nested']);
        return null;
      }
      if (!cdata && nestedXliff(content)) {
        unwritable.push([key, 'xliff:g tags are nested, which aapt2 rejects']);
        return null;
      }
      for (const p of sortedMissing) nsAdd.set(p, avail.get(p));
      return content;
    };

    for (const [key, text] of translations) {
      if (typeof text !== 'string' || isBlank(text)) {
        skipped.push(key);
        continue;
      }
      const t = tgtStrings.get(key) ?? null;
      const s = srcStrings.get(key) ?? null;
      if (s !== null && source !== null && source.kind(s) !== 'ok') {
        skipped.push(key);
        continue;
      }
      if (t !== null) {
        if (tgt.kind(t) !== 'ok') {
          skipped.push(key);
          continue;
        }
      } else if (tgtOther.has(key) || s === null) {
        skipped.push(key);
        continue;
      }
      // What the translation is checked against, and how it is written.
      const [refDoc, ref] = s !== null && source !== null ? [source, s] : [tgt, t];
      const refDec = refDoc.decoded(ref);
      let cdata;
      if (t !== null) {
        const cur = tgt.decoded(t);
        if (text === cur.text) continue;
        if (cur.hasComment) {
          // Rewriting the content would drop the comment.
          commented.push(key);
          continue;
        }
        cdata = cur.onlyCdata || (refDoc === source && refDec.cdataSpecial);
      } else {
        cdata = refDec.onlyCdata;
      }
      // Placeholders are checked when the source is a format string; aapt2's own non-positional
      // rule follows the element being written (the target's attribute, else the source's).
      const why = drift(refDec, text, isFormatted(ref.attrs), isFormatted((t !== null ? t : ref).attrs));
      if (why) {
        refused.push([key, why]);
        continue;
      }
      let own = new Map();
      if (t !== null) own = elementDecls(tgt, t);
      else if (tgt === null && s !== null && source !== null) own = elementDecls(source, s);
      const avail = new Map(sourceNs);
      if (s !== null && source !== null) for (const [k, v] of elementDecls(source, s)) avail.set(k, v);
      const content = build(key, text, refDec, cdata, own, avail);
      if (content === null) continue;
      if (t !== null) {
        const body = encodeUtf8(content);
        if (t.selfClosing) {
          edits.push([t.start, t.end, Buffer.concat([expand(tgt, t), body, b('</string>')])]);
        } else {
          edits.push([t.cstart, t.cend, body]);
        }
      } else {
        fresh.set(key, content);
      }
    }

    for (const [key, forms] of plurals) {
      if (
        !(forms instanceof Map) ||
        !forms.has('other') ||
        [...forms].some(([c, t]) => !CLDR_ORDER.includes(c) || typeof t !== 'string' || isBlank(t))
      ) {
        skipped.push(key);
        continue;
      }
      const tp = tgtPlurals.get(key) ?? null;
      const sp = srcPlurals.get(key) ?? null;
      if (sp !== null && source !== null && source.kind(sp, true) !== 'plural') {
        skipped.push(key);
        continue;
      }
      if (tp !== null) {
        if (tgt.kind(tp) !== 'plural') {
          skipped.push(key);
          continue;
        }
      } else if (tgtNotPlural.has(key) || sp === null) {
        skipped.push(key);
        continue;
      }
      const [refDoc, ref] = sp !== null && source !== null ? [source, sp] : [tgt, tp];
      const refItems = refDoc.items(ref) || [];
      const refForms = new Map(refItems.map((it) => [it.quantity, refDoc.itemDecoded(it)]));
      if (!refForms.has('other') || [...refForms.values()].some((d) => d.reference)) {
        skipped.push(key);
        continue;
      }
      const cats = CLDR_ORDER.filter((c) => forms.has(c));
      let curItems = new Map();
      if (tp !== null) {
        const tpItems = tgt.items(tp) || [];
        curItems = new Map(tpItems.map((it) => [it.quantity, it]));
        const extraAttrs = tpItems.some((it) => [...it.attrs.keys()].some((k) => k !== 'quantity'));
        if (extraAttrs || curItems.size !== tpItems.length) {
          // Replacing the items would drop an attribute, or merge repeated ones.
          unwritable.push([
            key,
            extraAttrs ? 'an <item> has attributes other than quantity' : 'a quantity is repeated',
          ]);
          continue;
        }
        let same = curItems.size === forms.size;
        if (same) {
          for (const [q, it] of curItems) {
            if (!forms.has(q) || tgt.itemDecoded(it).text !== forms.get(q)) {
              same = false;
              break;
            }
          }
        }
        if (same) continue;
        const extra = CLDR_ORDER.filter((q) => curItems.has(q) && !forms.has(q));
        // A form the language never uses is dead weight and is replaced as before; one it
        // does use would be lost, so the key is held.
        if (extra.length && (used === null || extra.some((q) => used.has(q)))) {
          held.push([key, extra]);
          continue;
        }
        if (extra.length) dropped.set(key, extra);
        if (tgt.data.subarray(tp.cstart, tp.cend).includes(NL_AT)) {
          commented.push(key);
          continue;
        }
      }
      const refFormatted = isFormatted(ref.attrs);
      const targetFormatted = isFormatted((tp !== null ? tp : ref).attrs);
      let own = tp !== null && tgt !== null ? elementDecls(tgt, tp) : new Map();
      if (tp === null && tgt === null && sp !== null && source !== null) own = elementDecls(source, sp);
      const avail = new Map(sourceNs);
      if (sp !== null && source !== null) for (const [k, v] of elementDecls(source, sp)) avail.set(k, v);
      const written = [];
      let failed = false;
      for (const cat of cats) {
        // `other` is held to the source's `other`. Any other category is too: the source
        // language's `one` ("One file") says nothing about a language whose `one` covers more
        // numbers, so only an added placeholder or tag is refused.
        const refDec = refForms.get('other');
        const text = forms.get(cat);
        const why = drift(refDec, text, refFormatted, targetFormatted, cat !== 'other');
        if (why) {
          refused.push([key, `${cat}: ${why}`]);
          failed = true;
          break;
        }
        const curItem = curItems.get(cat) ?? null;
        const cdata =
          (curItem !== null && tgt !== null ? tgt.itemDecoded(curItem).onlyCdata : refDec.onlyCdata) ||
          (refDoc === source && refDec.cdataSpecial);
        const content = build(`${key}[${cat}]`, text, refDec, cdata, own, avail);
        if (content === null) {
          failed = true;
          break;
        }
        written.push([cat, content]);
      }
      if (failed) continue;
      if (tp !== null) {
        edits.push(pluralEdit(tgt, tp, written, sp, source));
        if (dropped.has(key)) {
          const list = dropped.get(key).map((q) => `\`${q}\``).join(', ');
          eprint(`note: ${locale}: ${pyRepr(key)}: dropped ${list}, which ${opts.language ?? locale} never uses`);
        }
      } else newPlurals.set(key, written);
    }

    if (skipped.length || commented.length) {
      const reasons = [];
      if (skipped.length) {
        const shown = sortedCp(skipped).slice(0, 5).map(pyRepr).join(', ');
        reasons.push(
          `no matching translatable <string> or <plurals> in ${target} or the source file, ` +
            `or the translation was empty (${shown})`,
        );
      }
      if (commented.length) {
        const shown = sortedCp(commented).slice(0, 5).map(pyRepr).join(', ');
        reasons.push(`${shown}: the element has a comment inside`);
      }
      eprint(
        `warning: ${locale}: left ${skipped.length + commented.length} key(s) unwritten: ` +
          `${reasons.join('; ')}. Fix the file, then run pull --full to fetch them again.`,
      );
    }
    for (const [key, extra] of held.slice(0, 5)) {
      eprint(heldWarning(locale, opts.language ?? locale, key, extra));
    }
    if (held.length > 5) eprint(`warning: ${locale}: and ${held.length - 5} more plural(s) left untouched`);
    for (const [items, lead] of [
      [refused, 'that drop or add a placeholder or tag'],
      [unwritable, 'that cannot be written as valid Android XML'],
    ]) {
      if (items.length) {
        const shown = items.slice(0, 5).map(([k, why]) => `${pyRepr(k)} (${why})`).join(', ');
        const more = items.length > 5 ? ` and ${items.length - 5} more` : '';
        eprint(`warning: ${locale}: refused ${items.length} translation(s) ${lead}: ${shown}${more}`);
      }
    }
    if (tgt !== null) leftAloneNote(target, tgt, 'left alone');

    let out;
    if (tgt === null) {
      out = this._create(source, fresh, newPlurals);
      if (out === null) return held.map(([k]) => k);
      leftAloneNote(target, source, 'left out');
    } else {
      out = this._edit(tgt, source, edits, fresh, [...nsAdd.values()], newPlurals);
      if (out === null) return held.map(([k]) => k);
    }
    fs.mkdirSync(path.dirname(target), { recursive: true });
    const tmp = path.join(path.dirname(target), `.${path.basename(target)}.tmp`);
    fs.writeFileSync(tmp, out);
    fs.renameSync(tmp, target);
    return held.map(([k]) => k);
  }

  static _newElement(srcChild, name, content) {
    const formatted = srcChild.attrs.has('formatted') ? srcChild.attrs.get('formatted') : null;
    const extra = formatted !== null ? ` formatted="${xmlAttr(formatted)}"` : '';
    return encodeUtf8(`<string name="${xmlAttr(name)}"${extra}>${content}</string>`);
  }

  /** A target from the source's bytes: only the translated strings and plurals, tags verbatim. */
  _create(source, fresh, newPlurals) {
    const data = source.data;
    const out = [data.subarray(0, source.rootCstart)];
    let count = 0;
    for (const c of source.children) {
      const isPlural = c.tag === 'plurals' && newPlurals.has(c.name);
      if (!isPlural && (c.tag !== 'string' || !fresh.has(c.name) || c.attrs.has('product'))) continue;
      let wsStart = c.lead;
      while (wsStart > 0 && [0x20, 0x09, 0x0d, 0x0a].includes(data[wsStart - 1])) wsStart--;
      if (isPlural) {
        const items = source.items(c) || [];
        const xml = newPlurals.get(c.name || '').map(([q, t]) => itemXml(q, t));
        out.push(
          data.subarray(wsStart, items[0].start),
          joinBuffers(xml, itemsSeparator(source, c, items)),
          data.subarray(items[items.length - 1].end, c.end),
        );
        count++;
        continue;
      }
      const body = encodeUtf8(fresh.get(c.name));
      if (c.selfClosing) {
        out.push(data.subarray(wsStart, c.start), expand(source, c), body, b('</string>'));
      } else {
        out.push(data.subarray(wsStart, c.cstart), body, data.subarray(c.cend, c.end));
      }
      count++;
    }
    if (!count) return null;
    const body = data.subarray(source.rootCstart, source.rootCend);
    out.push(body.subarray(bytesRstrip(body).length), data.subarray(source.rootCend));
    return Buffer.concat(out);
  }

  /** The target's bytes with the changed strings replaced and the new ones inserted. */
  _edit(tgt, source, edits, fresh, nsDecls = [], newPlurals = new Map()) {
    const eol = b(tgt.eol);
    const decl = Buffer.concat(nsDecls.map((d) => Buffer.concat([b(' '), encodeUtf8(d)])));
    if (decl.length && !tgt.rootSelfClosing) {
      // Only the start tag of `<resources>` changes: the declarations go in before `>`.
      let pos = tgt.rootCstart - 1;
      while (isWsByteAt(tgt.data, pos - 1)) pos--;
      edits.push([pos, pos, decl]);
    }
    if (fresh.size || newPlurals.size) {
      const tgtStrings = tgt.strings();
      const tgtPlurals = tgt.plurals();
      let step = null;
      for (const p of tgtPlurals.values()) {
        const st = itemStep(tgt, p);
        if (st !== null) {
          step = st;
          break;
        }
      }
      const groups = new Map();
      const indents = new Map();
      const first = tgt.children.length ? tgt.children[0] : null;
      const rootIndent = first !== null ? indentOf(tgt.data, first) : b('    ');
      let anchor = tgt.rootCstart;
      indents.set(anchor, rootIndent);
      const group = (pos) => {
        if (!groups.has(pos)) groups.set(pos, []);
        return groups.get(pos);
      };
      for (const c of source.children) {
        if (c.tag === 'plurals' && c.name !== null) {
          // Plurals are anchors too: a new string can follow one, and the other way.
          if (tgtPlurals.has(c.name)) {
            anchor = tgtPlurals.get(c.name).end;
            if (!indents.has(anchor)) indents.set(anchor, indentOf(tgt.data, tgtPlurals.get(c.name)));
          } else if (newPlurals.has(c.name)) {
            group(anchor).push(newPluralElement(source, c, newPlurals.get(c.name), eol, indents.get(anchor), step));
          }
          continue;
        }
        if (c.tag !== 'string' || c.name === null || c.attrs.has('product')) continue;
        if (tgtStrings.has(c.name)) {
          const t = tgtStrings.get(c.name);
          anchor = t.end;
          if (!indents.has(anchor)) indents.set(anchor, indentOf(tgt.data, t));
        } else if (fresh.has(c.name)) {
          group(anchor).push(AndroidFiles._newElement(c, c.name, fresh.get(c.name)));
        }
      }
      for (const [pos, elements] of groups) {
        const inserted = Buffer.concat(elements.map((e) => Buffer.concat([eol, indents.get(pos), e])));
        if (tgt.rootSelfClosing) {
          // `<resources .../>`: open it in place, keeping its attributes.
          const head = Buffer.concat([rootTag(tgt), decl, b('>')]);
          edits.push([tgt.rootStart, tgt.rootCstart, Buffer.concat([head, inserted, eol, b('</resources>')])]);
        } else {
          edits.push([pos, pos, inserted]);
        }
      }
    }
    if (!edits.length) return null;
    let out = tgt.data;
    // Highest position first; equal keys keep their order (Python's stable reverse sort).
    const ordered = edits.map((e, i) => [e, i]).sort((x, y) => y[0][0] - x[0][0] || y[0][1] - x[0][1] || x[1] - y[1]);
    for (const [[start, end, body]] of ordered) {
      out = Buffer.concat([out.subarray(0, start), body, out.subarray(end)]);
    }
    return out;
  }
}

function isWsByteAt(data, i) {
  return i >= 0 && [0x20, 0x09, 0x0d, 0x0a].includes(data[i]);
}
