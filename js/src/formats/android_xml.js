// A small strict XML tokenizer for Android `strings.xml` (the Python side uses expat).
//
// The Python reader needs three things from expat: whether a file is well-formed, the byte
// offsets of start tags, end tags and comments (`CurrentByteIndex`), and the decoded attribute
// values. This module yields exactly those, over the UTF-8 bytes, and refuses what expat refuses
// (mismatched tags, unescaped `<`/`&`, bad attribute syntax, duplicate attributes, junk after
// the root, a misplaced XML declaration, ...). The wording of an error is expat's (`pyexpat`
// error messages), with expat's line and 0-based column.
//
// Known difference: expat's table of name characters is the XML 1.0 fourth-edition one; it was
// extracted from expat itself (NAME_START / NAME_CHAR below, ranges above 0x7f). Error positions
// for the rarest malformed inputs (a stray quote in the prolog, say) can differ in the column.

import { decodeUtf8 } from '../pyutil.js';

const NAME_START = [
  0xc0, 0xd6, 0xd8, 0xf6, 0xf8, 0x131, 0x134, 0x13e, 0x141, 0x148, 0x14a, 0x17e, 0x180, 0x1c3,
  0x1cd, 0x1f0, 0x1f4, 0x1f5, 0x1fa, 0x217, 0x250, 0x2a8, 0x2bb, 0x2c1, 0x386, 0x386, 0x388,
  0x38a, 0x38c, 0x38c, 0x38e, 0x3a1, 0x3a3, 0x3ce, 0x3d0, 0x3d6, 0x3da, 0x3da, 0x3dc, 0x3dc,
  0x3de, 0x3de, 0x3e0, 0x3e0, 0x3e2, 0x3f3, 0x401, 0x40c, 0x40e, 0x44f, 0x451, 0x45c, 0x45e,
  0x481, 0x490, 0x4c4, 0x4c7, 0x4c8, 0x4cb, 0x4cc, 0x4d0, 0x4eb, 0x4ee, 0x4f5, 0x4f8, 0x4f9,
  0x531, 0x556, 0x559, 0x559, 0x561, 0x586, 0x5d0, 0x5ea, 0x5f0, 0x5f2, 0x621, 0x63a, 0x641,
  0x64a, 0x671, 0x6b7, 0x6ba, 0x6be, 0x6c0, 0x6ce, 0x6d0, 0x6d3, 0x6d5, 0x6d5, 0x6e5, 0x6e6,
  0x905, 0x939, 0x93d, 0x93d, 0x958, 0x961, 0x985, 0x98c, 0x98f, 0x990, 0x993, 0x9a8, 0x9aa,
  0x9b0, 0x9b2, 0x9b2, 0x9b6, 0x9b9, 0x9dc, 0x9dd, 0x9df, 0x9e1, 0x9f0, 0x9f1, 0xa05, 0xa0a,
  0xa0f, 0xa10, 0xa13, 0xa28, 0xa2a, 0xa30, 0xa32, 0xa33, 0xa35, 0xa36, 0xa38, 0xa39, 0xa59,
  0xa5c, 0xa5e, 0xa5e, 0xa72, 0xa74, 0xa85, 0xa8b, 0xa8d, 0xa8d, 0xa8f, 0xa91, 0xa93, 0xaa8,
  0xaaa, 0xab0, 0xab2, 0xab3, 0xab5, 0xab9, 0xabd, 0xabd, 0xae0, 0xae0, 0xb05, 0xb0c, 0xb0f,
  0xb10, 0xb13, 0xb28, 0xb2a, 0xb30, 0xb32, 0xb33, 0xb36, 0xb39, 0xb3d, 0xb3d, 0xb5c, 0xb5d,
  0xb5f, 0xb61, 0xb85, 0xb8a, 0xb8e, 0xb90, 0xb92, 0xb95, 0xb99, 0xb9a, 0xb9c, 0xb9c, 0xb9e,
  0xb9f, 0xba3, 0xba4, 0xba8, 0xbaa, 0xbae, 0xbb5, 0xbb7, 0xbb9, 0xc05, 0xc0c, 0xc0e, 0xc10,
  0xc12, 0xc28, 0xc2a, 0xc33, 0xc35, 0xc39, 0xc60, 0xc61, 0xc85, 0xc8c, 0xc8e, 0xc90, 0xc92,
  0xca8, 0xcaa, 0xcb3, 0xcb5, 0xcb9, 0xcde, 0xcde, 0xce0, 0xce1, 0xd05, 0xd0c, 0xd0e, 0xd10,
  0xd12, 0xd28, 0xd2a, 0xd39, 0xd60, 0xd61, 0xe01, 0xe2e, 0xe30, 0xe30, 0xe32, 0xe33, 0xe40,
  0xe45, 0xe81, 0xe82, 0xe84, 0xe84, 0xe87, 0xe88, 0xe8a, 0xe8a, 0xe8d, 0xe8d, 0xe94, 0xe97,
  0xe99, 0xe9f, 0xea1, 0xea3, 0xea5, 0xea5, 0xea7, 0xea7, 0xeaa, 0xeab, 0xead, 0xeae, 0xeb0,
  0xeb0, 0xeb2, 0xeb3, 0xebd, 0xebd, 0xec0, 0xec4, 0xf40, 0xf47, 0xf49, 0xf69, 0x10a0, 0x10c5,
  0x10d0, 0x10f6, 0x1100, 0x1100, 0x1102, 0x1103, 0x1105, 0x1107, 0x1109, 0x1109, 0x110b,
  0x110c, 0x110e, 0x1112, 0x113c, 0x113c, 0x113e, 0x113e, 0x1140, 0x1140, 0x114c, 0x114c,
  0x114e, 0x114e, 0x1150, 0x1150, 0x1154, 0x1155, 0x1159, 0x1159, 0x115f, 0x1161, 0x1163,
  0x1163, 0x1165, 0x1165, 0x1167, 0x1167, 0x1169, 0x1169, 0x116d, 0x116e, 0x1172, 0x1173,
  0x1175, 0x1175, 0x119e, 0x119e, 0x11a8, 0x11a8, 0x11ab, 0x11ab, 0x11ae, 0x11af, 0x11b7,
  0x11b8, 0x11ba, 0x11ba, 0x11bc, 0x11c2, 0x11eb, 0x11eb, 0x11f0, 0x11f0, 0x11f9, 0x11f9,
  0x1e00, 0x1e9b, 0x1ea0, 0x1ef9, 0x1f00, 0x1f15, 0x1f18, 0x1f1d, 0x1f20, 0x1f45, 0x1f48,
  0x1f4d, 0x1f50, 0x1f57, 0x1f59, 0x1f59, 0x1f5b, 0x1f5b, 0x1f5d, 0x1f5d, 0x1f5f, 0x1f7d,
  0x1f80, 0x1fb4, 0x1fb6, 0x1fbc, 0x1fbe, 0x1fbe, 0x1fc2, 0x1fc4, 0x1fc6, 0x1fcc, 0x1fd0,
  0x1fd3, 0x1fd6, 0x1fdb, 0x1fe0, 0x1fec, 0x1ff2, 0x1ff4, 0x1ff6, 0x1ffc, 0x2126, 0x2126,
  0x212a, 0x212b, 0x212e, 0x212e, 0x2180, 0x2182, 0x3007, 0x3007, 0x3021, 0x3029, 0x3041,
  0x3094, 0x30a1, 0x30fa, 0x3105, 0x312c, 0x4e00, 0x9fa5, 0xac00, 0xd7a3,
];
const NAME_CHAR = [
  0xb7, 0xb7, 0xc0, 0xd6, 0xd8, 0xf6, 0xf8, 0x131, 0x134, 0x13e, 0x141, 0x148, 0x14a, 0x17e,
  0x180, 0x1c3, 0x1cd, 0x1f0, 0x1f4, 0x1f5, 0x1fa, 0x217, 0x250, 0x2a8, 0x2bb, 0x2c1, 0x2d0,
  0x2d1, 0x300, 0x345, 0x360, 0x361, 0x386, 0x38a, 0x38c, 0x38c, 0x38e, 0x3a1, 0x3a3, 0x3ce,
  0x3d0, 0x3d6, 0x3da, 0x3da, 0x3dc, 0x3dc, 0x3de, 0x3de, 0x3e0, 0x3e0, 0x3e2, 0x3f3, 0x401,
  0x40c, 0x40e, 0x44f, 0x451, 0x45c, 0x45e, 0x481, 0x483, 0x486, 0x490, 0x4c4, 0x4c7, 0x4c8,
  0x4cb, 0x4cc, 0x4d0, 0x4eb, 0x4ee, 0x4f5, 0x4f8, 0x4f9, 0x531, 0x556, 0x559, 0x559, 0x561,
  0x586, 0x591, 0x5a1, 0x5a3, 0x5b9, 0x5bb, 0x5bd, 0x5bf, 0x5bf, 0x5c1, 0x5c2, 0x5c4, 0x5c4,
  0x5d0, 0x5ea, 0x5f0, 0x5f2, 0x621, 0x63a, 0x640, 0x652, 0x660, 0x669, 0x670, 0x6b7, 0x6ba,
  0x6be, 0x6c0, 0x6ce, 0x6d0, 0x6d3, 0x6d5, 0x6e8, 0x6ea, 0x6ed, 0x6f0, 0x6f9, 0x901, 0x903,
  0x905, 0x939, 0x93c, 0x94d, 0x951, 0x954, 0x958, 0x963, 0x966, 0x96f, 0x981, 0x983, 0x985,
  0x98c, 0x98f, 0x990, 0x993, 0x9a8, 0x9aa, 0x9b0, 0x9b2, 0x9b2, 0x9b6, 0x9b9, 0x9bc, 0x9bc,
  0x9be, 0x9c4, 0x9c7, 0x9c8, 0x9cb, 0x9cd, 0x9d7, 0x9d7, 0x9dc, 0x9dd, 0x9df, 0x9e3, 0x9e6,
  0x9f1, 0xa02, 0xa02, 0xa05, 0xa0a, 0xa0f, 0xa10, 0xa13, 0xa28, 0xa2a, 0xa30, 0xa32, 0xa33,
  0xa35, 0xa36, 0xa38, 0xa39, 0xa3c, 0xa3c, 0xa3e, 0xa42, 0xa47, 0xa48, 0xa4b, 0xa4d, 0xa59,
  0xa5c, 0xa5e, 0xa5e, 0xa66, 0xa74, 0xa81, 0xa83, 0xa85, 0xa8b, 0xa8d, 0xa8d, 0xa8f, 0xa91,
  0xa93, 0xaa8, 0xaaa, 0xab0, 0xab2, 0xab3, 0xab5, 0xab9, 0xabc, 0xac5, 0xac7, 0xac9, 0xacb,
  0xacd, 0xae0, 0xae0, 0xae6, 0xaef, 0xb01, 0xb03, 0xb05, 0xb0c, 0xb0f, 0xb10, 0xb13, 0xb28,
  0xb2a, 0xb30, 0xb32, 0xb33, 0xb36, 0xb39, 0xb3c, 0xb43, 0xb47, 0xb48, 0xb4b, 0xb4d, 0xb56,
  0xb57, 0xb5c, 0xb5d, 0xb5f, 0xb61, 0xb66, 0xb6f, 0xb82, 0xb83, 0xb85, 0xb8a, 0xb8e, 0xb90,
  0xb92, 0xb95, 0xb99, 0xb9a, 0xb9c, 0xb9c, 0xb9e, 0xb9f, 0xba3, 0xba4, 0xba8, 0xbaa, 0xbae,
  0xbb5, 0xbb7, 0xbb9, 0xbbe, 0xbc2, 0xbc6, 0xbc8, 0xbca, 0xbcd, 0xbd7, 0xbd7, 0xbe7, 0xbef,
  0xc01, 0xc03, 0xc05, 0xc0c, 0xc0e, 0xc10, 0xc12, 0xc28, 0xc2a, 0xc33, 0xc35, 0xc39, 0xc3e,
  0xc44, 0xc46, 0xc48, 0xc4a, 0xc4d, 0xc55, 0xc56, 0xc60, 0xc61, 0xc66, 0xc6f, 0xc82, 0xc83,
  0xc85, 0xc8c, 0xc8e, 0xc90, 0xc92, 0xca8, 0xcaa, 0xcb3, 0xcb5, 0xcb9, 0xcbe, 0xcc4, 0xcc6,
  0xcc8, 0xcca, 0xccd, 0xcd5, 0xcd6, 0xcde, 0xcde, 0xce0, 0xce1, 0xce6, 0xcef, 0xd02, 0xd03,
  0xd05, 0xd0c, 0xd0e, 0xd10, 0xd12, 0xd28, 0xd2a, 0xd39, 0xd3e, 0xd43, 0xd46, 0xd48, 0xd4a,
  0xd4d, 0xd57, 0xd57, 0xd60, 0xd61, 0xd66, 0xd6f, 0xe01, 0xe2e, 0xe30, 0xe3a, 0xe40, 0xe4e,
  0xe50, 0xe59, 0xe81, 0xe82, 0xe84, 0xe84, 0xe87, 0xe88, 0xe8a, 0xe8a, 0xe8d, 0xe8d, 0xe94,
  0xe97, 0xe99, 0xe9f, 0xea1, 0xea3, 0xea5, 0xea5, 0xea7, 0xea7, 0xeaa, 0xeab, 0xead, 0xeae,
  0xeb0, 0xeb9, 0xebb, 0xebd, 0xec0, 0xec4, 0xec6, 0xec6, 0xec8, 0xecd, 0xed0, 0xed9, 0xf18,
  0xf19, 0xf20, 0xf29, 0xf35, 0xf35, 0xf37, 0xf37, 0xf39, 0xf39, 0xf3e, 0xf47, 0xf49, 0xf69,
  0xf71, 0xf84, 0xf86, 0xf8b, 0xf90, 0xf95, 0xf97, 0xf97, 0xf99, 0xfad, 0xfb1, 0xfb7, 0xfb9,
  0xfb9, 0x10a0, 0x10c5, 0x10d0, 0x10f6, 0x1100, 0x1100, 0x1102, 0x1103, 0x1105, 0x1107,
  0x1109, 0x1109, 0x110b, 0x110c, 0x110e, 0x1112, 0x113c, 0x113c, 0x113e, 0x113e, 0x1140,
  0x1140, 0x114c, 0x114c, 0x114e, 0x114e, 0x1150, 0x1150, 0x1154, 0x1155, 0x1159, 0x1159,
  0x115f, 0x1161, 0x1163, 0x1163, 0x1165, 0x1165, 0x1167, 0x1167, 0x1169, 0x1169, 0x116d,
  0x116e, 0x1172, 0x1173, 0x1175, 0x1175, 0x119e, 0x119e, 0x11a8, 0x11a8, 0x11ab, 0x11ab,
  0x11ae, 0x11af, 0x11b7, 0x11b8, 0x11ba, 0x11ba, 0x11bc, 0x11c2, 0x11eb, 0x11eb, 0x11f0,
  0x11f0, 0x11f9, 0x11f9, 0x1e00, 0x1e9b, 0x1ea0, 0x1ef9, 0x1f00, 0x1f15, 0x1f18, 0x1f1d,
  0x1f20, 0x1f45, 0x1f48, 0x1f4d, 0x1f50, 0x1f57, 0x1f59, 0x1f59, 0x1f5b, 0x1f5b, 0x1f5d,
  0x1f5d, 0x1f5f, 0x1f7d, 0x1f80, 0x1fb4, 0x1fb6, 0x1fbc, 0x1fbe, 0x1fbe, 0x1fc2, 0x1fc4,
  0x1fc6, 0x1fcc, 0x1fd0, 0x1fd3, 0x1fd6, 0x1fdb, 0x1fe0, 0x1fec, 0x1ff2, 0x1ff4, 0x1ff6,
  0x1ffc, 0x20d0, 0x20dc, 0x20e1, 0x20e1, 0x2126, 0x2126, 0x212a, 0x212b, 0x212e, 0x212e,
  0x2180, 0x2182, 0x3005, 0x3005, 0x3007, 0x3007, 0x3021, 0x302f, 0x3031, 0x3035, 0x3041,
  0x3094, 0x3099, 0x309a, 0x309d, 0x309e, 0x30a1, 0x30fa, 0x30fc, 0x30fe, 0x3105, 0x312c,
  0x4e00, 0x9fa5, 0xac00, 0xd7a3,
];

const XML_URI = 'http://www.w3.org/XML/1998/namespace';
const XMLNS_URI = 'http://www.w3.org/2000/xmlns/';

const MSG = {
  syntax: 'syntax error',
  noElements: 'no element found',
  invalidToken: 'not well-formed (invalid token)',
  unclosedToken: 'unclosed token',
  mismatched: 'mismatched tag',
  duplicate: 'duplicate attribute',
  junk: 'junk after document element',
  undefinedEntity: 'undefined entity',
  badCharRef: 'reference to invalid character number',
  misplacedXml: 'XML or text declaration not at start of entity',
  unclosedCdata: 'unclosed CDATA section',
  xmlDecl: 'XML declaration not well-formed',
  unboundPrefix: 'unbound prefix',
  undeclaringPrefix: 'must not undeclare prefix',
  reservedXml: 'reserved prefix (xml) must not be undeclared or bound to another namespace name',
  reservedXmlns: 'reserved prefix (xmlns) must not be declared or undeclared',
  reservedUri: 'prefix must not be bound to one of the reserved namespace names',
};

/** A well-formedness error, worded like pyexpat's `ExpatError` (`e.lineno` is `line`). */
export class XmlError extends Error {
  constructor(kind, line, column) {
    super(`${MSG[kind]}: line ${line}, column ${column}`);
    this.name = 'XmlError';
    this.kind = kind;
    this.line = line;
    this.column = column;
  }
}

function inRanges(table, cp) {
  let lo = 0;
  let hi = table.length / 2 - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (cp < table[mid * 2]) hi = mid - 1;
    else if (cp > table[mid * 2 + 1]) lo = mid + 1;
    else return true;
  }
  return false;
}

function isNameStart(cp) {
  if (cp < 0x80) return (cp >= 0x61 && cp <= 0x7a) || (cp >= 0x41 && cp <= 0x5a) || cp === 0x5f || cp === 0x3a;
  return inRanges(NAME_START, cp);
}

function isNameChar(cp) {
  if (cp < 0x80) {
    return (
      (cp >= 0x61 && cp <= 0x7a) || (cp >= 0x41 && cp <= 0x5a) || (cp >= 0x30 && cp <= 0x39) ||
      cp === 0x5f || cp === 0x3a || cp === 0x2d || cp === 0x2e
    );
  }
  return inRanges(NAME_CHAR, cp);
}

function isXmlChar(cp) {
  return (
    cp === 9 || cp === 10 || cp === 13 || (cp >= 0x20 && cp <= 0xd7ff) ||
    (cp >= 0xe000 && cp <= 0xfffd) || (cp >= 0x10000 && cp <= 0x10ffff)
  );
}

const isWs = (c) => c === 0x20 || c === 0x09 || c === 0x0a || c === 0x0d;
const isDigit = (c) => c >= 0x30 && c <= 0x39;
const isHex = (c) => isDigit(c) || (c >= 0x41 && c <= 0x46) || (c >= 0x61 && c <= 0x66);
const PREDEFINED = new Map([['amp', '&'], ['lt', '<'], ['gt', '>'], ['quot', '"'], ['apos', "'"]]);
// What may follow a name or name token in a prolog or epilog for it to be a (misplaced) token.
const NAME_FOLLOWERS = new Set(['>', ')', ',', '|', '[', '%', '+', '*', '?']);
const PROLOG_TOKEN_CHARS = new Set(['(', ',', '|', '>', '[']);

/** Normalise line ends the way expat does (CRLF and CR become LF). */
const normNl = (t) => t.replace(/\r\n?/g, '\n');

/**
 * Tokenize `source` (UTF-8 bytes or a string), calling the handlers in document order.
 *
 * Handlers (all optional; byte offsets are into the UTF-8 bytes, BOM included):
 *   start(name, attrs: Map, idx, tagEnd, selfClosing)   idx: the `<`, tagEnd: just past the `>`
 *   end(name, idx, after)                                idx: the `</` (the `<` of a self-closing tag), after: just past the `>`
 *   comment(idx, after, text)
 *   text(str)                                            character data, CDATA included, entities decoded
 * A handler may throw; that propagates unchanged, as it does out of expat.
 *
 * @param {Buffer | string} source
 * @param {{start?: Function, end?: Function, comment?: Function, text?: Function}} [h]
 * @param {{ns?: boolean}} [opts]  ns: namespace processing, like `ParserCreate(namespace_separator=" ")`
 */
export function parseXml(source, h = {}, opts = {}) {
  const isBuf = typeof source !== 'string';
  const s = isBuf ? decodeUtf8(source) : source;
  const n = s.length;
  const ns = opts.ns === true;
  const start0 = s.charCodeAt(0) === 0xfeff ? 1 : 0;

  // Byte offset of a UTF-16 index (the identity for pure ASCII input).
  let offs = null;
  if (isBuf && n !== source.length) {
    offs = new Uint32Array(n + 1);
    let b = 0;
    for (let k = 0; k < n; k++) {
      offs[k] = b;
      const c = s.charCodeAt(k);
      if (c < 0x80) b += 1;
      else if (c < 0x800) b += 2;
      else if (c >= 0xd800 && c <= 0xdbff) b += 4;
      else if (c >= 0xdc00 && c <= 0xdfff) b += 0;
      else b += 3;
    }
    offs[n] = b;
  }
  const off = (k) => (offs === null ? k : offs[k]);

  function fail(kind, at) {
    let line = 1;
    let col = 0;
    for (let k = 0; k < at && k < n; ) {
      const c = s.charCodeAt(k);
      if (c === 0x0a) {
        line++;
        col = 0;
        k++;
      } else if (c === 0x0d) {
        line++;
        col = 0;
        k += s.charCodeAt(k + 1) === 0x0a ? 2 : 1;
      } else {
        col++;
        k += c >= 0xd800 && c <= 0xdbff ? 2 : 1;
      }
    }
    throw new XmlError(kind, line, col);
  }

  // `encoding="utf8"` (not expat's own "UTF-8") makes pyexpat read the rest as a single-byte
  // charset in which every byte above 0x7f is invalid.
  let byteMode = false;
  const legal = (cp) => isXmlChar(cp) && !(byteMode && cp > 0x7f);
  const cpAt = (k) => s.codePointAt(k);
  const wid = (cp) => (cp > 0xffff ? 2 : 1);

  /** End of the name starting at k (k itself when there is none). */
  function nameEnd(k) {
    let j = k;
    while (j < n) {
      const cp = cpAt(j);
      if (!(j === k ? isNameStart(cp) : isNameChar(cp)) || (byteMode && cp > 0x7f)) break;
      j += wid(cp);
    }
    return j;
  }
  const nameStartAt = (k) => k < n && isNameStart(cpAt(k)) && !(byteMode && cpAt(k) > 0x7f);
  function skipWs(k) {
    while (k < n && isWs(s.charCodeAt(k))) k++;
    return k;
  }

  let textBuf = [];
  const addText = (t) => {
    if (h.text && t) textBuf.push(t);
  };
  const flushText = () => {
    if (textBuf.length) {
      const t = textBuf.join('');
      textBuf = [];
      h.text(t);
    }
  };

  /** A reference at j (an `&`): lexical errors throw; `bad`/`undef` are for the caller to place. */
  function readRef(j, tok) {
    let k = j + 1;
    if (k >= n) fail('unclosedToken', tok);
    if (s[k] === '#') {
      k++;
      if (k >= n) fail('unclosedToken', tok);
      const hex = s[k] === 'x';
      if (hex) k++;
      const ds = k;
      while (k < n && (hex ? isHex(s.charCodeAt(k)) : isDigit(s.charCodeAt(k)))) k++;
      if (k >= n) fail('unclosedToken', tok);
      if (k === ds || s[k] !== ';') fail('invalidToken', k);
      // Leading zeros do not count towards the length cap: expat reads `&#00000000065;` as `A`.
      const digits = s.slice(ds, k).replace(/^0+(?=.)/, '');
      const v = digits.length > 8 ? Infinity : parseInt(digits, hex ? 16 : 10);
      if (!(v <= 0x10ffff) || !isXmlChar(v)) return { end: k + 1, text: '', bad: true, undef: false };
      return { end: k + 1, text: String.fromCodePoint(v), bad: false, undef: false };
    }
    if (!nameStartAt(k)) fail('invalidToken', k);
    const e = nameEnd(k);
    if (e >= n) fail('unclosedToken', tok);
    if (s[e] !== ';') fail('invalidToken', e);
    const name = s.slice(k, e);
    if (PREDEFINED.has(name)) return { end: e + 1, text: PREDEFINED.get(name), bad: false, undef: false };
    return { end: e + 1, text: '', bad: false, undef: true };
  }

  /** A comment starting at `at` (the `<`); returns the index just past `-->`. */
  function scanComment(at) {
    let j = at + 2;
    if (j + 1 >= n) fail('unclosedToken', at);
    if (s[j + 1] !== '-') fail('invalidToken', j + 1);
    j = at + 4;
    for (;;) {
      if (j >= n) fail('unclosedToken', at);
      const c = s.charCodeAt(j);
      if (c === 0x2d) {
        if (j + 1 >= n) fail('unclosedToken', at);
        if (s[j + 1] === '-') {
          if (j + 2 >= n) fail('unclosedToken', at);
          if (s[j + 2] === '>') return j + 3;
          fail('invalidToken', j + 2);
        }
        j++;
      } else {
        const cp = cpAt(j);
        if (!legal(cp)) fail('invalidToken', j);
        j += wid(cp);
      }
    }
  }

  /** A processing instruction at `at` (`<?`): { end, target, dataStart, dataEnd }. */
  function scanPi(at) {
    const j = at + 2;
    if (j >= n) fail('unclosedToken', at);
    if (!nameStartAt(j)) fail('invalidToken', j);
    const te = nameEnd(j);
    if (te >= n) fail('unclosedToken', at);
    const target = s.slice(j, te);
    if (ns && target.includes(':')) fail('invalidToken', j);
    const checkTarget = () => {
      if (target.length === 3 && target.toLowerCase() === 'xml' && target !== 'xml') {
        fail('invalidToken', te);
      }
    };
    const c = s.charCodeAt(te);
    if (c === 0x3f) {
      checkTarget();
      if (te + 1 >= n) fail('unclosedToken', at);
      if (s[te + 1] !== '>') fail('invalidToken', te + 1);
      return { end: te + 2, target, dataStart: te, dataEnd: te };
    }
    if (!isWs(c)) fail('invalidToken', te);
    checkTarget();
    let k = te;
    for (;;) {
      if (k >= n) fail('unclosedToken', at);
      if (s[k] === '?') {
        if (k + 1 >= n) fail('unclosedToken', at);
        if (s[k + 1] === '>') return { end: k + 2, target, dataStart: te, dataEnd: k };
        k++;
        continue;
      }
      const cp = cpAt(k);
      if (!legal(cp)) fail('invalidToken', k);
      k += wid(cp);
    }
  }

  /** Check the XML declaration whose body (after `<?xml`) is s[from, to); returns the encoding or null. */
  function checkDecl(from, to) {
    const bad = (k) => fail('xmlDecl', k);
    let p = from;
    // parsePseudoAttribute: returns null (nothing left), or {name, nameIdx, val, valIdx}
    let from0 = p;
    const pseudo = () => {
      from0 = p;
      if (p === to) return null;
      if (!isWs(s.charCodeAt(p))) bad(p);
      while (p < to && isWs(s.charCodeAt(p))) p++;
      if (p === to) {
        p = from0;
        return null;
      }
      const nameIdx = p;
      let nameStop = -1;
      for (;;) {
        if (p >= to) bad(p);
        const c = s.charCodeAt(p);
        if (c > 0x7f) bad(p);
        if (c === 0x3d) {
          nameStop = p;
          break;
        }
        if (isWs(c)) {
          nameStop = p;
          while (p < to && isWs(s.charCodeAt(p))) p++;
          if (s[p] !== '=') bad(p);
          break;
        }
        p++;
      }
      if (p === nameIdx) bad(p);
      p++;
      while (p < to && isWs(s.charCodeAt(p))) p++;
      const q = s[p];
      if (q !== '"' && q !== "'") bad(p);
      p++;
      const valIdx = p;
      for (;;) {
        if (p >= to) bad(p);
        if (s[p] === q) break;
        const c = s.charCodeAt(p);
        const okc = (c >= 0x61 && c <= 0x7a) || (c >= 0x41 && c <= 0x5a) || isDigit(c) || c === 0x2e || c === 0x2d || c === 0x5f;
        if (!okc) bad(p);
        p++;
      }
      const val = s.slice(valIdx, p);
      p++;
      return { name: s.slice(nameIdx, nameStop), nameIdx, val, valIdx };
    };
    let a = pseudo();
    if (a === null) bad(p);
    if (a.name !== 'version') bad(a.nameIdx);
    a = pseudo();
    if (a === null) return null;
    let encoding = null;
    if (a.name === 'encoding') {
      const c = a.val.charCodeAt(0);
      if (!((c >= 0x61 && c <= 0x7a) || (c >= 0x41 && c <= 0x5a))) bad(a.valIdx);
      encoding = a.val;
      a = pseudo();
      if (a === null) return encoding;
    }
    if (a.name !== 'standalone') bad(a.nameIdx);
    if (a.val !== 'yes' && a.val !== 'no') bad(a.valIdx);
    while (p < to && isWs(s.charCodeAt(p))) p++;
    if (p !== to) bad(p);
    return encoding;
  }

  // --- namespaces ---------------------------------------------------------------------
  const frames = [new Map([['xml', XML_URI]])];

  function colonCheck(name, at) {
    const first = name.indexOf(':');
    if (first === -1) return;
    if (first === 0 || name.endsWith(':') || name.indexOf(':', first + 1) !== -1) fail('invalidToken', at);
    if (!isNameStart(name.codePointAt(first + 1))) fail('invalidToken', at);
  }

  function bindNamespaces(name, nameIdx, attrs) {
    colonCheck(name, nameIdx + 1);
    const frame = new Map(frames[frames.length - 1]);
    for (const a of attrs) {
      colonCheck(a.name, a.nameIdx);
      if (a.name !== 'xmlns' && !a.name.startsWith('xmlns:')) continue;
      const uri = a.value;
      // The separator pyexpat is given (" ") cannot appear in a namespace URI.
      if (uri.includes(' ')) fail('syntax', nameIdx);
      if (a.name === 'xmlns') {
        if (uri === XML_URI || uri === XMLNS_URI) fail('reservedUri', nameIdx);
        frame.set('', uri);
        continue;
      }
      const prefix = a.name.slice(6);
      if (prefix === 'xml') {
        if (uri !== XML_URI) fail('reservedXml', nameIdx);
        continue;
      }
      if (prefix === 'xmlns') fail('reservedXmlns', nameIdx);
      if (uri === XML_URI || uri === XMLNS_URI) fail('reservedUri', nameIdx);
      if (uri === '') fail('undeclaringPrefix', nameIdx);
      frame.set(prefix, uri);
    }
    const colon = name.indexOf(':');
    if (colon !== -1 && !frame.has(name.slice(0, colon))) fail('unboundPrefix', nameIdx);
    const seen = new Set();
    for (const a of attrs) {
      if (a.name === 'xmlns' || a.name.startsWith('xmlns:')) continue;
      const c = a.name.indexOf(':');
      let key = a.name;
      if (c !== -1) {
        const uri = frame.get(a.name.slice(0, c));
        if (uri === undefined) fail('unboundPrefix', a.nameIdx);
        key = `${uri} ${a.name.slice(c + 1)}`;
      }
      if (seen.has(key)) fail('duplicate', nameIdx);
      seen.add(key);
    }
    frames.push(frame);
  }

  // --- elements -----------------------------------------------------------------------
  const stack = [];
  let rootClosed = false;

  /** A start tag at `at` (`<` followed by a name start). */
  function startTag(at) {
    const ne = nameEnd(at + 1);
    const name = s.slice(at + 1, ne);
    const raw = [];
    let j = ne;
    let selfClosing = false;
    let spaced = false;
    for (;;) {
      const before = j;
      j = skipWs(j);
      spaced = j > before;
      if (j >= n) fail('unclosedToken', at);
      const c = s.charCodeAt(j);
      if (c === 0x3e) {
        j++;
        break;
      }
      if (c === 0x2f) {
        if (j + 1 >= n) fail('unclosedToken', at);
        if (s[j + 1] !== '>') fail('invalidToken', j + 1);
        selfClosing = true;
        j += 2;
        break;
      }
      if (!nameStartAt(j) || !spaced) fail('invalidToken', j);
      const an = nameEnd(j);
      const aname = s.slice(j, an);
      let k = skipWs(an);
      if (k >= n) fail('unclosedToken', at);
      if (s[k] !== '=') fail('invalidToken', k);
      k = skipWs(k + 1);
      if (k >= n) fail('unclosedToken', at);
      const q = s[k];
      if (q !== '"' && q !== "'") fail('invalidToken', k);
      const vs = k + 1;
      k = vs;
      for (;;) {
        if (k >= n) fail('unclosedToken', at);
        const ch = s[k];
        if (ch === q) break;
        if (ch === '<') fail('invalidToken', k);
        if (ch === '&') {
          k = readRef(k, at).end;
          continue;
        }
        const cp = cpAt(k);
        if (!legal(cp)) fail('invalidToken', k);
        k += wid(cp);
      }
      raw.push({ name: aname, nameIdx: j, vs, ve: k });
      j = k + 1;
      // The next thing must be white space, `/` or `>` (checked by the loop head).
      if (j < n && !isWs(s.charCodeAt(j)) && s[j] !== '/' && s[j] !== '>') fail('invalidToken', j);
    }
    // The tag is whole: now the per-attribute work expat does in storeAtts.
    const attrs = new Map();
    const list = [];
    for (const a of raw) {
      if (attrs.has(a.name)) fail('duplicate', a.nameIdx);
      let value = '';
      for (let k = a.vs; k < a.ve; ) {
        const ch = s[k];
        if (ch === '&') {
          const r = readRef(k, at);
          if (r.bad) fail('badCharRef', k);
          if (r.undef) fail('undefinedEntity', at);
          value += r.text;
          k = r.end;
        } else if (ch === '\n' || ch === '\t') {
          value += ' ';
          k++;
        } else if (ch === '\r') {
          value += ' ';
          k += s[k + 1] === '\n' ? 2 : 1;
        } else {
          value += ch;
          k++;
        }
      }
      attrs.set(a.name, value);
      list.push({ name: a.name, nameIdx: a.nameIdx, value });
    }
    if (ns) bindNamespaces(name, at, list);
    stack.push(name);
    if (h.start) h.start(name, attrs, off(at), off(j), selfClosing);
    if (selfClosing) {
      stack.pop();
      if (ns) frames.pop();
      if (h.end) h.end(name, off(at), off(j));
      if (stack.length === 0) rootClosed = true;
    }
    return j;
  }

  /** An end tag at `at` (`</`); returns the index just past its `>`. */
  function endTag(at) {
    const ns0 = at + 2;
    if (ns0 >= n) fail('unclosedToken', at);
    if (!nameStartAt(ns0)) fail('invalidToken', ns0);
    const ne = nameEnd(ns0);
    const gt = skipWs(ne);
    if (gt >= n) fail('unclosedToken', at);
    if (s[gt] !== '>') fail('invalidToken', gt);
    const name = s.slice(ns0, ne);
    if (stack[stack.length - 1] !== name) fail('mismatched', ns0);
    stack.pop();
    if (ns) frames.pop();
    if (h.end) h.end(name, off(at), off(gt + 1));
    if (stack.length === 0) rootClosed = true;
    return gt + 1;
  }

  /** `<![CDATA[` at `at`; returns the index just past `]]>`. */
  function cdata(at) {
    const open = '<![CDATA[';
    for (let k = 3; k < open.length; k++) {
      if (at + k >= n) fail('unclosedToken', at);
      if (s[at + k] !== open[k]) fail('invalidToken', at + k);
    }
    let j = at + open.length;
    const from = j;
    let buf = '';
    for (;;) {
      if (j >= n) {
        let pos = n;
        if (s.endsWith(']]') && n - 2 >= from) pos = n - 2;
        else if (s.endsWith(']') && n - 1 >= from) pos = n - 1;
        flushPending();
        fail('unclosedCdata', pos);
      }
      const c = s.charCodeAt(j);
      if (c === 0x5d && s[j + 1] === ']' && s[j + 2] === '>') {
        addText(normNl(buf));
        return j + 3;
      }
      if (c === 0x5d || c === 0x0a || c === 0x0d) {
        buf += s[j];
        j++;
        continue;
      }
      const cp = cpAt(j);
      if (!legal(cp)) fail('invalidToken', j);
      buf += String.fromCodePoint(cp);
      j += wid(cp);
    }
    function flushPending() {
      addText(normNl(buf));
    }
  }

  /** A `<!` / `<?` / `<` token in a prolog or epilog; returns true when an element starts here. */
  function miscMarkup(at, epilog) {
    if (at + 1 >= n) fail('unclosedToken', at);
    const d = s[at + 1];
    if (d === '?') {
      const pi = scanPi(at);
      if (pi.target === 'xml') {
        if (epilog) fail('junk', at);
        if (at !== start0) fail('misplacedXml', at);
        const enc = checkDecl(pi.dataStart, pi.dataEnd);
        if (enc !== null && enc.toLowerCase() !== 'utf-8') byteMode = true;
      }
      return { end: pi.end, element: false };
    }
    if (d === '!') {
      if (at + 2 >= n) fail('unclosedToken', at);
      const e = s[at + 2];
      if (e === '-') {
        const end = scanComment(at);
        if (h.comment) h.comment(off(at), off(end), normNl(s.slice(at + 4, end - 3)));
        return { end, element: false };
      }
      if (e === '[') fail(epilog ? 'junk' : 'syntax', at);
      if (nameStartAt(at + 2)) {
        let ne = at + 2;
        while (ne < n && isNameStart(cpAt(ne)) && cpAt(ne) < 0x80) ne++;
        if (ne >= n) fail('unclosedToken', at);
        const f = s.charCodeAt(ne);
        if (isWs(f) || f === 0x25) fail(epilog ? 'junk' : 'syntax', at);
        fail('invalidToken', ne);
      }
      fail('invalidToken', at + 2);
    }
    if (nameStartAt(at + 1)) {
      if (epilog) fail('junk', at);
      return { end: at, element: true };
    }
    return fail('invalidToken', at + 1);
  }

  /** Text that is not markup in a prolog or epilog (white space is skipped by the caller). */
  function strayText(at, epilog) {
    const place = epilog ? 'junk' : 'syntax';
    const c = s[at];
    if (c === '&') fail('invalidToken', at);
    if (c === '"' || c === "'") {
      const close = s.indexOf(c, at + 1);
      if (close === -1) fail('unclosedToken', at);
      if (close + 1 < n && !isWs(s.charCodeAt(close + 1)) && !'>%['.includes(s[close + 1])) {
        fail('invalidToken', close + 1);
      }
      fail(place, at);
    }
    const cp = cpAt(at);
    if (isNameChar(cp) && !(byteMode && cp > 0x7f)) {
      let j = at;
      while (j < n && isNameChar(cpAt(j)) && !(byteMode && cpAt(j) > 0x7f)) j += wid(cpAt(j));
      if (j >= n) fail(place, at);
      const f = s[j];
      // `?`, `+` and `*` may follow a name, not a name token that cannot start a name.
      const nameLike = isNameStart(cp);
      if (isWs(s.charCodeAt(j)) || (NAME_FOLLOWERS.has(f) && (nameLike || !'?+*'.includes(f)))) {
        fail(place, at);
      }
      fail('invalidToken', j);
    }
    if (c === ']') {
      if (s[at + 1] !== ']') fail(place, at);
      if (at + 2 >= n) fail('unclosedToken', at);
      fail(place, at);
    }
    if (c === '#') {
      if (at + 1 >= n) fail('unclosedToken', at);
      fail('invalidToken', at + 1);
    }
    if (c === ')') {
      const f = s[at + 1];
      if (f === undefined || isWs(s.charCodeAt(at + 1)) || '*+?>,|)'.includes(f)) fail(place, at);
      fail('invalidToken', at + 1);
    }
    if (c === '%') {
      if (nameStartAt(at + 1)) {
        const e = nameEnd(at + 1);
        if (e >= n) fail('unclosedToken', at);
        if (s[e] !== ';') fail('invalidToken', e);
      }
      fail(place, at);
    }
    if (PROLOG_TOKEN_CHARS.has(c)) fail(place, at);
    fail('invalidToken', at);
  }

  // --- the document -------------------------------------------------------------------
  let i = start0;
  // Prolog.
  for (;;) {
    i = skipWs(i);
    if (i >= n) fail('noElements', n);
    if (s[i] !== '<') strayText(i, false);
    const r = miscMarkup(i, false);
    i = r.end;
    if (r.element) break;
  }
  // The root element and its content.
  i = startTag(i);
  while (!rootClosed) {
    if (i >= n) {
      flushText();
      fail('noElements', n);
    }
    const c = s.charCodeAt(i);
    if (c === 0x3c) {
      flushText();
      if (i + 1 >= n) fail('unclosedToken', i);
      const d = s[i + 1];
      if (d === '/') i = endTag(i);
      else if (d === '!') {
        if (i + 2 >= n) fail('unclosedToken', i);
        const e = s[i + 2];
        if (e === '-') {
          const end = scanComment(i);
          if (h.comment) h.comment(off(i), off(end), normNl(s.slice(i + 4, end - 3)));
          i = end;
        } else if (e === '[') {
          i = cdata(i);
        } else {
          fail('invalidToken', i + 2);
        }
      } else if (d === '?') {
        const pi = scanPi(i);
        if (pi.target === 'xml') fail('misplacedXml', i);
        i = pi.end;
      } else if (nameStartAt(i + 1)) {
        i = startTag(i);
      } else {
        fail('invalidToken', i + 1);
      }
    } else if (c === 0x26) {
      const r = readRef(i, i);
      if (r.bad) fail('badCharRef', i);
      if (r.undef) fail('undefinedEntity', i);
      addText(r.text);
      i = r.end;
    } else {
      let j = i;
      let buf = '';
      while (j < n) {
        const ch = s.charCodeAt(j);
        if (ch === 0x3c || ch === 0x26) break;
        if (ch === 0x5d && s[j + 1] === ']' && s[j + 2] === '>') fail('invalidToken', j + 2);
        const cp = cpAt(j);
        if (!legal(cp)) fail('invalidToken', j);
        buf += String.fromCodePoint(cp);
        j += wid(cp);
      }
      addText(normNl(buf));
      i = j;
    }
  }
  flushText();
  // Epilog.
  for (;;) {
    i = skipWs(i);
    if (i >= n) return;
    if (s[i] !== '<') strayText(i, true);
    const r = miscMarkup(i, true);
    i = r.end;
  }
}
