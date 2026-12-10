// A JSON reader and writer that behave like Python's `json` module.
//
// Why not JSON.parse / JSON.stringify: the files this CLI writes and the bodies
// it sends must be byte-identical to the Python CLI's. JavaScript objects reorder
// integer-like keys ("2" before "a"), JSON.stringify never escapes non-ASCII,
// cannot indent with a tab or sort by code point, and rewrites numbers such as
// 1e3. So objects are `Map`s (insertion order, any key), and numbers that must be
// written back as they were are `Raw` text.
//
// Parsing follows CPython 3.12's C scanner, including its error messages, so a
// "not valid JSON (...)" line reads the same from both CLIs.

/** Number of code points (Python len() of a str). */
export function cpLen(s) {
  let n = 0;
  for (const _ of s) n++; // eslint-disable-line no-unused-vars
  return n;
}

/** Compare two strings by code point, like Python's `<` on str. */
export function cmpCp(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    let ca = a.charCodeAt(i);
    let cb = b.charCodeAt(i);
    if (ca !== cb) {
      if (ca >= 0xd800 && cb >= 0xd800) {
        ca = ca >= 0xe000 ? ca - 0x800 : ca + 0x2000;
        cb = cb >= 0xe000 ? cb - 0x800 : cb + 0x2000;
      }
      return ca - cb;
    }
  }
  return a.length - b.length;
}

/** repr(float) */
export function floatRepr(x) {
  if (Number.isNaN(x)) return 'nan';
  if (x === Infinity) return 'inf';
  if (x === -Infinity) return '-inf';
  if (x === 0) return Object.is(x, -0) ? '-0.0' : '0.0';
  const sign = x < 0 ? '-' : '';
  const [mant, exp] = Math.abs(x).toExponential().split('e');
  const digits = mant.replace('.', '');
  const decpt = Number(exp) + 1;
  let out;
  if (decpt > -4 && decpt <= 16) {
    if (decpt <= 0) out = `0.${'0'.repeat(-decpt)}${digits}`;
    else if (decpt >= digits.length) out = `${digits}${'0'.repeat(decpt - digits.length)}.0`;
    else out = `${digits.slice(0, decpt)}.${digits.slice(decpt)}`;
  } else {
    const e = decpt - 1;
    const m = digits.length > 1 ? `${digits[0]}.${digits.slice(1)}` : digits;
    out = `${m}e${e < 0 ? '-' : '+'}${String(Math.abs(e)).padStart(2, '0')}`;
  }
  return sign + out;
}

/**
 * A number or constant (NaN, Infinity) read from JSON or TOML.
 * `verbatim` means the original text is written back as it is.
 */
export class Raw {
  /**
   * @param {string} text original text
   * @param {'int' | 'float'} kind
   * @param {boolean} [verbatim]
   */
  constructor(text, kind, verbatim = false) {
    this.text = text;
    this.kind = kind;
    this.verbatim = verbatim;
  }
}

export class JSONDecodeError extends Error {
  /**
   * @param {string} msg
   * @param {string} doc
   * @param {number} pos index into `doc` (UTF-16 units)
   */
  constructor(msg, doc, pos) {
    const before = doc.slice(0, pos);
    const nl = before.lastIndexOf('\n');
    const lineno = before.split('\n').length;
    const colno = nl < 0 ? cpLen(before) + 1 : cpLen(before.slice(nl + 1)) + 1;
    super(`${msg}: line ${lineno} column ${colno} (char ${cpLen(before)})`);
    this.name = 'JSONDecodeError';
    this.msg = msg;
    this.lineno = lineno;
  }
}

class Stop {
  constructor(idx) {
    this.idx = idx;
  }
}

const ESCAPES = { '"': '"', '\\': '\\', '/': '/', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t' };
const NUMBER = /-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][-+]?[0-9]+)?/y;
const HEX4 = /^[0-9a-fA-F]{4}$/;

/**
 * json.loads(text).
 *
 * @param {string} s
 * @param {object} [opts]
 * @param {'native' | 'raw'} [opts.numbers] native: integers are numbers (bigint when
 *   large) and floats are `Raw`; raw: every number is a verbatim `Raw`
 * @param {(key: string) => Error} [opts.onDuplicate] called for the first key that
 *   appears twice in one object; the error is thrown once that object has parsed
 */
export function loads(s, opts = {}) {
  const raw = opts.numbers === 'raw';
  const len = s.length;
  if (s.startsWith('\ufeff')) {
    throw new JSONDecodeError('Unexpected UTF-8 BOM (decode using utf-8-sig)', s, 0);
  }

  const skipWs = (i) => {
    while (i < len) {
      const c = s[i];
      if (c === ' ' || c === '\t' || c === '\n' || c === '\r') i++;
      else break;
    }
    return i;
  };

  function scanString(end) {
    const begin = end - 1;
    let out = '';
    for (;;) {
      let next = end;
      let c = '';
      for (; next < len; next++) {
        c = s[next];
        if (c === '"' || c === '\\') break;
        if (c.charCodeAt(0) <= 0x1f) throw new JSONDecodeError('Invalid control character at', s, next);
      }
      if (next >= len) throw new JSONDecodeError('Unterminated string starting at', s, begin);
      out += s.slice(end, next);
      next++;
      if (c === '"') return [out, next];
      if (next === len) throw new JSONDecodeError('Unterminated string starting at', s, begin);
      c = s[next];
      if (c !== 'u') {
        if (!(c in ESCAPES)) throw new JSONDecodeError('Invalid \\escape', s, next - 1);
        out += ESCAPES[c];
        end = next + 1;
        continue;
      }
      // \uXXXX
      next++;
      end = next + 4;
      if (end >= len) throw new JSONDecodeError('Invalid \\uXXXX escape', s, next - 1);
      if (!HEX4.test(s.slice(next, end))) throw new JSONDecodeError('Invalid \\uXXXX escape', s, end - 5);
      let code = parseInt(s.slice(next, end), 16);
      if (code >= 0xd800 && code <= 0xdbff && end + 6 < len && s[end] === '\\' && s[end + 1] === 'u') {
        const hex = s.slice(end + 2, end + 6);
        if (!HEX4.test(hex)) throw new JSONDecodeError('Invalid \\uXXXX escape', s, end + 1);
        const code2 = parseInt(hex, 16);
        if (code2 >= 0xdc00 && code2 <= 0xdfff) {
          out += String.fromCharCode(code, code2);
          end += 6;
          continue;
        }
      }
      out += String.fromCharCode(code);
    }
  }

  function scanObject(start) {
    const obj = new Map();
    let dup = null;
    let i = skipWs(start);
    if (i < len && s[i] !== '}') {
      for (;;) {
        if (i >= len || s[i] !== '"') {
          throw new JSONDecodeError('Expecting property name enclosed in double quotes', s, i);
        }
        let key;
        [key, i] = scanString(i + 1);
        i = skipWs(i);
        if (i >= len || s[i] !== ':') throw new JSONDecodeError("Expecting ':' delimiter", s, i);
        i = skipWs(i + 1);
        let value;
        [value, i] = scanValue(i);
        if (obj.has(key) && dup === null) dup = key;
        obj.set(key, value);
        i = skipWs(i);
        if (i < len && s[i] === '}') break;
        if (i >= len || s[i] !== ',') throw new JSONDecodeError("Expecting ',' delimiter", s, i);
        i = skipWs(i + 1);
      }
    } else if (i >= len) {
      throw new JSONDecodeError('Expecting property name enclosed in double quotes', s, i);
    }
    if (dup !== null && opts.onDuplicate) throw opts.onDuplicate(dup);
    return [obj, i + 1];
  }

  function scanArray(start) {
    const arr = [];
    let i = skipWs(start);
    if (i >= len || s[i] !== ']') {
      for (;;) {
        let value;
        [value, i] = scanValue(i);
        arr.push(value);
        i = skipWs(i);
        if (i < len && s[i] === ']') break;
        if (i >= len || s[i] !== ',') throw new JSONDecodeError("Expecting ',' delimiter", s, i);
        i = skipWs(i + 1);
      }
    }
    return [arr, i + 1];
  }

  function number(text, kind) {
    if (raw) return new Raw(text, kind, true);
    if (kind === 'float') return new Raw(text, 'float');
    const n = Number(text);
    return Number.isSafeInteger(n) ? n : BigInt(text);
  }

  // Returns [value, end]. Throws `Stop` when there is no value at `idx`.
  function scanOnce(idx) {
    if (idx >= len) throw new Stop(idx);
    const c = s[idx];
    if (c === '"') return scanString(idx + 1);
    if (c === '{') return scanObject(idx + 1);
    if (c === '[') return scanArray(idx + 1);
    if (c === 'n' && s.startsWith('null', idx)) return [null, idx + 4];
    if (c === 't' && s.startsWith('true', idx)) return [true, idx + 4];
    if (c === 'f' && s.startsWith('false', idx)) return [false, idx + 5];
    NUMBER.lastIndex = idx;
    const m = NUMBER.exec(s);
    if (m) {
      const kind = m[1] !== undefined || m[2] !== undefined ? 'float' : 'int';
      return [number(m[0], kind), idx + m[0].length];
    }
    if (c === 'N' && s.startsWith('NaN', idx)) return [new Raw('NaN', 'float', raw), idx + 3];
    if (c === 'I' && s.startsWith('Infinity', idx)) return [new Raw('Infinity', 'float', raw), idx + 8];
    if (c === '-' && s.startsWith('-Infinity', idx)) return [new Raw('-Infinity', 'float', raw), idx + 9];
    throw new Stop(idx);
  }

  function scanValue(idx) {
    try {
      return scanOnce(idx);
    } catch (e) {
      if (e instanceof Stop) throw new JSONDecodeError('Expecting value', s, e.idx);
      throw e;
    }
  }

  const [value, end] = scanValue(skipWs(0));
  const rest = skipWs(end);
  if (rest !== len) throw new JSONDecodeError('Extra data', s, rest);
  return value;
}

// --- writing ----------------------------------------------------------------

const SIMPLE = { '"': '\\"', '\\': '\\\\', '\b': '\\b', '\f': '\\f', '\n': '\\n', '\r': '\\r', '\t': '\\t' };

/** The JSON string literal Python's encoder produces. */
export function encodeString(str, ensureAscii) {
  let out = '"';
  for (let i = 0; i < str.length; i++) {
    const ch = str[i];
    const code = str.charCodeAt(i);
    if (ch in SIMPLE) out += SIMPLE[ch];
    else if (code < 0x20 || (ensureAscii && code > 0x7e)) out += `\\u${code.toString(16).padStart(4, '0')}`;
    else out += ch;
  }
  return `${out}"`;
}

function dumpRaw(v) {
  if (v.verbatim) return v.text;
  if (v.kind === 'int') return BigInt(v.text).toString();
  const x = Number(v.text);
  if (Number.isNaN(x)) return 'NaN';
  if (x === Infinity) return 'Infinity';
  if (x === -Infinity) return '-Infinity';
  return floatRepr(x);
}

/**
 * json.dumps(value, indent=..., ensure_ascii=..., sort_keys=...).
 * Objects may be `Map`s or plain objects (plain objects only where the keys are
 * fixed names, never user data: JavaScript reorders integer-like keys).
 *
 * @param {any} value
 * @param {{indent?: number | string | null, ensureAscii?: boolean, sortKeys?: boolean}} [opts]
 */
export function dumps(value, opts = {}) {
  const ensureAscii = opts.ensureAscii ?? true;
  const sortKeys = opts.sortKeys ?? false;
  const unit = typeof opts.indent === 'number' ? ' '.repeat(opts.indent) : (opts.indent ?? null);
  const itemSep = unit === null ? ', ' : ',';

  function enc(v, level) {
    if (v === null || v === undefined) return 'null';
    if (v === true) return 'true';
    if (v === false) return 'false';
    if (typeof v === 'string') return encodeString(v, ensureAscii);
    if (typeof v === 'bigint') return v.toString();
    if (typeof v === 'number') {
      if (Number.isNaN(v)) return 'NaN';
      if (v === Infinity) return 'Infinity';
      if (v === -Infinity) return '-Infinity';
      return Number.isInteger(v) ? String(v === 0 ? 0 : v) : floatRepr(v);
    }
    if (v instanceof Raw) return dumpRaw(v);
    let open;
    let close;
    let items;
    if (Array.isArray(v)) {
      [open, close] = ['[', ']'];
      items = v.map((x) => enc(x, level + 1));
    } else {
      [open, close] = ['{', '}'];
      let entries = v instanceof Map ? [...v] : Object.entries(v);
      if (sortKeys) entries = entries.sort((a, b) => cmpCp(a[0], b[0]));
      items = entries.map(([k, x]) => `${encodeString(k, ensureAscii)}: ${enc(x, level + 1)}`);
    }
    if (items.length === 0) return open + close;
    if (unit === null) return open + items.join(itemSep) + close;
    const inner = `\n${unit.repeat(level + 1)}`;
    return `${open}${inner}${items.join(`,${inner}`)}\n${unit.repeat(level)}${close}`;
  }

  return enc(value, 0);
}

/** A tiny helper: build a Map from [key, value] pairs. */
export function mapOf(pairs) {
  return new Map(pairs);
}
