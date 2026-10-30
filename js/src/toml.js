// A small TOML reader for `taia-strings.toml`.
//
// Python reads the file with `tomllib` (all of TOML 1.0). This reader supports
// the part a config file actually uses:
//
//   - comments, blank lines, LF or CRLF line endings
//   - `key = value` with bare, "basic" and 'literal' keys, and dotted keys
//   - `[table]` and `[dotted.table]` headers
//   - basic strings ("..." with escapes) and literal strings ('...'), one line
//   - decimal integers and floats, `true` / `false`
//   - arrays (multi-line, comments, trailing comma) and inline tables
//
// Anything else that TOML allows (multi-line strings, hex/octal/binary integers,
// inf/nan, dates and times, `[[array of tables]]`) is refused with an error that
// says so. The rule is: where tomllib accepts something this reader cannot,
// this reader errors; it never reads the same file differently.
//
// Values: string, number (bigint when large), boolean, Array, Map (a table),
// and `Raw` for floats.

import { ConfigError } from './errors.js';
import { Raw } from './pyjson.js';

const BARE_KEY = /[A-Za-z0-9_-]/;
const INT = /^[+-]?(?:0|[1-9](?:_?[0-9])*)$/;
const FLOAT = /^[+-]?(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*)?(?:[eE][+-]?[0-9](?:_?[0-9])*)?$/;
const ESC = { b: '\b', t: '\t', n: '\n', f: '\f', r: '\r', '"': '"', '\\': '\\' };

/**
 * Parse TOML text into a Map.
 * @param {string} source
 * @param {string} file name used in error messages
 */
export function parseToml(source, file) {
  const text = source.replace(/\r\n/g, '\n');
  let pos = 0;
  let line = 1;

  const fail = (msg) => {
    throw new ConfigError(`${file}: line ${line}: ${msg}`);
  };

  const root = new Map();
  /** tables created by a [header] */
  const explicit = new WeakSet();
  /** tables created implicitly by a dotted header or dotted key */
  const implicitHeader = new WeakSet();
  const implicitDotted = new WeakSet();
  const inline = new WeakSet();

  const peek = () => text[pos];
  const eof = () => pos >= text.length;

  function skipSpaces() {
    while (!eof() && (peek() === ' ' || peek() === '\t')) pos++;
  }

  function checkControl(ch, where) {
    const c = ch.charCodeAt(0);
    if ((c < 0x20 && ch !== '\t' && ch !== '\n') || c === 0x7f) fail(`invalid control character in ${where}`);
  }

  function skipComment() {
    if (peek() !== '#') return;
    while (!eof() && peek() !== '\n') {
      checkControl(peek(), 'a comment');
      pos++;
    }
  }

  /** whitespace, newlines and comments (inside arrays) */
  function skipBlank() {
    for (;;) {
      skipSpaces();
      if (eof()) return;
      if (peek() === '#') skipComment();
      else if (peek() === '\n') {
        pos++;
        line++;
      } else return;
    }
  }

  function parseBasicString() {
    pos++; // opening quote
    let out = '';
    for (;;) {
      if (eof() || peek() === '\n') fail('unterminated string');
      const ch = peek();
      if (ch === '"') {
        pos++;
        return out;
      }
      if (ch === '\\') {
        pos++;
        const e = peek();
        if (e === 'u' || e === 'U') {
          const n = e === 'u' ? 4 : 8;
          const hex = text.slice(pos + 1, pos + 1 + n);
          if (hex.length !== n || !/^[0-9a-fA-F]+$/.test(hex)) fail('invalid unicode escape in string');
          const cp = parseInt(hex, 16);
          if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) fail('invalid unicode escape in string');
          out += String.fromCodePoint(cp);
          pos += 1 + n;
        } else if (e !== undefined && e in ESC) {
          out += ESC[e];
          pos++;
        } else {
          fail('invalid escape in string');
        }
        continue;
      }
      checkControl(ch, 'a string');
      out += ch;
      pos++;
    }
  }

  function parseLiteralString() {
    pos++;
    let out = '';
    for (;;) {
      if (eof() || peek() === '\n') fail('unterminated string');
      const ch = peek();
      if (ch === "'") {
        pos++;
        return out;
      }
      checkControl(ch, 'a string');
      out += ch;
      pos++;
    }
  }

  function parseString() {
    const q = peek();
    if (text.startsWith(q.repeat(3), pos)) fail('multi-line strings are not supported by the JavaScript CLI; use a single-line string');
    return q === '"' ? parseBasicString() : parseLiteralString();
  }

  function parseKeyPart() {
    const ch = peek();
    if (ch === '"') {
      if (text.startsWith('"""', pos)) fail('invalid key');
      return parseBasicString();
    }
    if (ch === "'") {
      if (text.startsWith("'''", pos)) fail('invalid key');
      return parseLiteralString();
    }
    const start = pos;
    while (!eof() && BARE_KEY.test(peek())) pos++;
    if (pos === start) fail('expected a key');
    return text.slice(start, pos);
  }

  function parseKey() {
    const parts = [];
    for (;;) {
      skipSpaces();
      parts.push(parseKeyPart());
      skipSpaces();
      if (peek() === '.') {
        pos++;
        continue;
      }
      return parts;
    }
  }

  function parseValue() {
    skipSpaces();
    if (eof() || peek() === '\n' || peek() === '#') fail('expected a value');
    const ch = peek();
    if (ch === '"' || ch === "'") return parseString();
    if (ch === '[') return parseArray();
    if (ch === '{') return parseInlineTable();
    const start = pos;
    while (!eof() && !' \t\n#,]}'.includes(peek())) pos++;
    const word = text.slice(start, pos);
    if (word === 'true') return true;
    if (word === 'false') return false;
    if (INT.test(word)) {
      const clean = word.replace(/_/g, '');
      const n = Number(clean);
      return Number.isSafeInteger(n) ? n : BigInt(clean);
    }
    if (FLOAT.test(word)) return new Raw(word.replace(/_/g, ''), 'float');
    if (/^[+-]?(inf|nan)$/.test(word)) fail(`'${word}' is not supported by the JavaScript CLI`);
    if (/^0[xob]/.test(word)) fail(`'${word}': hex, octal and binary integers are not supported by the JavaScript CLI`);
    if (/^\d{4}-\d\d-\d\d|^\d\d:\d\d/.test(word)) fail('dates and times are not supported by the JavaScript CLI');
    return fail(`invalid value '${word}'`);
  }

  function parseArray() {
    pos++;
    const out = [];
    for (;;) {
      skipBlank();
      if (eof()) fail('unterminated array');
      if (peek() === ']') {
        pos++;
        return out;
      }
      out.push(parseValue());
      skipBlank();
      if (peek() === ',') {
        pos++;
        continue;
      }
      if (peek() === ']') {
        pos++;
        return out;
      }
      fail('expected "," or "]" in an array');
    }
  }

  function parseInlineTable() {
    pos++;
    const table = new Map();
    inline.add(table);
    skipSpaces();
    if (peek() === '}') {
      pos++;
      return table;
    }
    for (;;) {
      skipSpaces();
      const key = parseKey();
      skipSpaces();
      if (peek() !== '=') fail('expected "=" after a key');
      pos++;
      const value = parseValue();
      assign(table, key, value, true);
      skipSpaces();
      if (peek() === ',') {
        pos++;
        skipSpaces();
        if (peek() === '}') fail('a trailing comma is not allowed in an inline table');
        continue;
      }
      if (peek() === '}') {
        pos++;
        return table;
      }
      fail('expected "," or "}" in an inline table');
    }
  }

  /** Set `key` (a list of parts) in `table`, creating dotted-key tables on the way. */
  function assign(table, key, value, insideInline = false) {
    let t = table;
    for (const part of key.slice(0, -1)) {
      let next = t.get(part);
      if (next === undefined) {
        next = new Map();
        implicitDotted.add(next);
        if (insideInline) inline.add(next);
        t.set(part, next);
      } else if (!(next instanceof Map) || !implicitDotted.has(next) || (inline.has(next) && !insideInline)) {
        fail(`cannot add to '${part}': it is already defined`);
      }
      t = next;
    }
    const last = key[key.length - 1];
    if (t.has(last)) fail(`duplicate key '${last}'`);
    t.set(last, value);
  }

  /** The table a [header] names, creating the ones on the way. */
  function openTable(key) {
    let t = root;
    key.forEach((part, i) => {
      const final = i === key.length - 1;
      let next = t.get(part);
      if (next === undefined) {
        next = new Map();
        if (final) explicit.add(next);
        else implicitHeader.add(next);
        t.set(part, next);
      } else if (!(next instanceof Map) || inline.has(next) || implicitDotted.has(next)) {
        fail(`cannot define table '${part}': it is already defined`);
      } else if (final) {
        if (!implicitHeader.has(next)) fail(`table '${part}' is defined twice`);
        implicitHeader.delete(next);
        explicit.add(next);
      }
      t = next;
    });
    return t;
  }

  let current = root;
  while (!eof()) {
    skipSpaces();
    if (eof()) break;
    const ch = peek();
    if (ch === '\n') {
      pos++;
      line++;
      continue;
    }
    if (ch === '#') {
      skipComment();
      continue;
    }
    if (ch === '[') {
      if (text[pos + 1] === '[') fail('arrays of tables ([[...]]) are not supported by the JavaScript CLI');
      pos++;
      const key = parseKey();
      skipSpaces();
      if (peek() !== ']') fail('expected "]" to close the table header');
      pos++;
      current = openTable(key);
    } else {
      const key = parseKey();
      skipSpaces();
      if (peek() !== '=') fail('expected "=" after a key');
      pos++;
      const value = parseValue();
      assign(current, key, value);
    }
    skipSpaces();
    skipComment();
    if (!eof() && peek() !== '\n') fail('unexpected characters after a value');
  }
  return root;
}
