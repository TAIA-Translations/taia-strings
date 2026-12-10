// Gettext PO files (Django, WordPress, most Python and PHP apps): reader and writer
// (port of taia_strings/formats/po_files.py; the module docstring there is the full
// description of the behaviour, plural handling included, and applies unchanged).
//
// One file per locale, found by a `path` pattern with `{locale}`. The server key is `msgid`,
// or `msgctxt` + U+0004 + `msgid`. Pull never rewrites a file from server state: it sets
// `msgstr` on the entries Taia has a translation for and writes the file back only if
// something changed.
//
// SAFETY: a plural key whose target language needs a CLDR category the export did not send
// is never written (`plural_index_map` answers "forms"): a plural without `other` would
// crash or blank the string in the customer's app.
//
// Entry objects keep the Python field names (msgid_plural, msgstr_at, ...) so the two files
// can be read side by side.

import fs from 'node:fs';
import path from 'node:path';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import {
  PY_SPACE,
  cpLen,
  decodeUtf8,
  encodeUtf8,
  excText,
  isBlank,
  isFile,
  isOsError,
  isPrintable,
  joinPath,
  pyRepr,
  pyStrip,
  sortedCp,
} from '../pyutil.js';

export const DEFAULT_PATH = '{locale}.po';
export const LOCALE_PLACEHOLDER = '{locale}';
export const CONTEXT_SEPARATOR = '\x04';
const LOCALE_BAD = /[/\\*{}]|^\.|\.\./;

const S = PY_SPACE; // Python's \s and str.isspace()
const KEYWORD = new RegExp(`^(msgctxt|msgid_plural|msgid|msgstr(?:\\[(\\p{Nd}+)\\])?)[ \\t]+(".*)$`, 'su');
const CHARSET = new RegExp(`charset=([^${S};]+)`, 'iu');
const SIMPLE_ESCAPES = new Map([
  ['n', '\n'], ['t', '\t'], ['r', '\r'], ['a', '\x07'], ['b', '\b'], ['f', '\f'], ['v', '\v'],
  ['\\', '\\'], ['"', '"'], ["'", "'"], ['?', '?'],
]);
const ESCAPE_OUT = new Map([
  ['\\', '\\\\'], ['"', '\\"'], ['\n', '\\n'], ['\t', '\\t'], ['\r', '\\r'],
  ['\x07', '\\a'], ['\b', '\\b'], ['\f', '\\f'], ['\v', '\\v'],
]);

// --- Python helpers ---------------------------------------------------------------------

const LSTRIP = new RegExp(`^[${S}]+`, 'u');
const RSTRIP = new RegExp(`[${S}]+$`, 'u');
const lstrip = (s) => s.replace(LSTRIP, '');
const rstrip = (s) => s.replace(RSTRIP, '');
const startsWithSpace = (s) => new RegExp(`^[${S}]`, 'u').test(s);
const endsWithSpace = (s) => new RegExp(`[${S}]$`, 'u').test(s);

/** The value of a run of Unicode decimal digits, as Python's int() reads it. */
function digitValue(cp) {
  if (cp >= 48 && cp <= 57) return cp - 48;
  let start = cp;
  while (start > 0 && /^\p{Nd}$/u.test(String.fromCodePoint(start - 1))) start--;
  return (cp - start) % 10;
}

/** int(digits): a Number when it is safe, else a BigInt (a Map key stays consistent). */
function pyInt(digits) {
  let v = 0n;
  for (const ch of digits) v = v * 10n + BigInt(digitValue(ch.codePointAt(0)));
  return v <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(v) : v;
}

// --- plural rules -----------------------------------------------------------------------

export const CLDR_ORDER = ['zero', 'one', 'two', 'few', 'many', 'other'];
const RU = '(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2)';
const GERMANIC = [2, '(n != 1)', ['one', 'other']];
const NONE = [1, '0', ['other']];

/** @type {Map<string, [number, string, string[]]>} */
export const GETTEXT_PLURALS = new Map();
function addRule(tags, rule) {
  for (const t of tags) GETTEXT_PLURALS.set(t, rule);
}
addRule(['ja', 'zh', 'ko', 'vi', 'th', 'id', 'ms'], NONE);
addRule(
  ['en', 'de', 'nl', 'sv', 'da', 'nb', 'nn', 'no', 'fi', 'et', 'hu', 'el', 'it', 'es', 'pt', 'ca', 'tr', 'bg', 'eu', 'gl', 'af', 'sq'],
  GERMANIC,
);
addRule(['fr'], [2, '(n > 1)', ['one', 'other']]);
addRule(['sl'], [4, '(n%100==1 ? 0 : n%100==2 ? 1 : n%100==3 || n%100==4 ? 2 : 3)', ['one', 'two', 'few', 'other']]);
addRule(['pl'], [3, '(n==1 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2)', ['one', 'few', 'many']]);
addRule(['ru', 'uk', 'be'], [3, RU, ['one', 'few', 'many']]);
addRule(['hr', 'sr', 'bs'], [3, RU, ['one', 'few', 'other']]);
addRule(['cs', 'sk'], [3, '(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2', ['one', 'few', 'other']]);
addRule(['lt'], [3, '(n%10==1 && n%100!=11 ? 0 : n%10>=2 && (n%100<10 || n%100>=20) ? 1 : 2)', ['one', 'few', 'other']]);
addRule(['lv'], [3, '(n%10==0 || (n%100>=11 && n%100<=19) ? 0 : n%10==1 && n%100!=11 ? 1 : 2)', ['zero', 'one', 'other']]);
addRule(['ro'], [3, '(n==1 ? 0 : (n==0 || (n%100 > 0 && n%100 < 20)) ? 1 : 2)', ['one', 'few', 'other']]);
addRule(['ar'], [6, '(n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : n%100>=11 ? 4 : 5)', ['zero', 'one', 'two', 'few', 'many', 'other']]);
addRule(['ga'], [5, '(n==1 ? 0 : n==2 ? 1 : (n>2 && n<7) ? 2 : (n>6 && n<11) ? 3 : 4)', ['one', 'two', 'few', 'many', 'other']]);
addRule(['is'], [2, '(n%10!=1 || n%100==11)', ['one', 'other']]);
addRule(['mk'], [2, '(n%10==1 && n%100!=11 ? 0 : 1)', ['one', 'other']]);
addRule(['hi', 'bn', 'fa', 'gu', 'kn', 'am', 'zu', 'hy'], [2, '(n > 1)', ['one', 'other']]);
addRule(['pt-br'], [2, '(n > 1)', ['one', 'other']]);

const PLURAL_FORMS_FIELD = new RegExp(`^[${S}]*plural-forms[${S}]*:(.*)$`, 'isu');
const NPLURALS = new RegExp(`nplurals[${S}]*=[${S}]*(\\p{Nd}+)`, 'iu');
const PLURAL_EXPR = new RegExp(`(?<![A-Za-z])plural[${S}]*=([^;]*)`, 'iu');

// Further accepted rules for a language, when a file may legitimately order its forms another way.
const ALTERNATIVE_PLURALS = new Map([
  ['lv', [[3, '(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2)', ['one', 'other', 'zero']]]],
  ['ga', [[5, '(n==1 ? 0 : n==2 ? 1 : n<7 ? 2 : n<11 ? 3 : 4)', ['one', 'two', 'few', 'many', 'other']]]],
]);

const normTag = (language) => pyStrip(language).toLowerCase().replaceAll('_', '-');
const baseOf = (tag) => tag.split(/[-_]/)[0];

/** The `GETTEXT_PLURALS` row for a locale or language tag, or null. */
export function pluralRule(language) {
  const tag = normTag(language);
  return GETTEXT_PLURALS.get(tag) ?? GETTEXT_PLURALS.get(baseOf(tag)) ?? null;
}

/** Every accepted rule for a language: the table row first, then any alternatives. */
export function pluralRules(language) {
  const rule = pluralRule(language);
  if (rule === null) return [];
  const tag = normTag(language);
  const base = baseOf(tag);
  return [rule, ...(ALTERNATIVE_PLURALS.get(tag) ?? ALTERNATIVE_PLURALS.get(base) ?? [])];
}

// CLDR cardinal plural categories per language, from Babel 2.16.0 (CLDR 45, the version
// taia-cat pins): `Locale.parse(tag).plural_form` keys plus `other`. This is what Android's ICU
// uses at runtime, unlike the gettext rows above (which fold `many` into `other`). The same table
// is in taia_strings/formats/po_files.py; keep them identical. A language not listed has none.
export const CLDR_CATEGORIES = new Map([
  ...['id', 'ja', 'km', 'ko', 'lo', 'ms', 'my', 'th', 'vi', 'zh'].map((t) => [t, ['other']]),
  ...['af', 'am', 'az', 'bg', 'bn', 'da', 'de', 'el', 'en', 'et', 'eu', 'fa', 'fi', 'fil', 'gl', 'gu', 'hi', 'hu', 'hy', 'is', 'ka', 'kk', 'kn', 'lb', 'mk', 'ml', 'mn', 'mr', 'nb', 'ne', 'nl', 'nn', 'no', 'si', 'sq', 'sv', 'sw', 'ta', 'te', 'tr', 'ur', 'uz', 'zu'].map((t) => [t, ['one', 'other']]),
  ...['ca', 'es', 'fr', 'it', 'pt', 'pt-br', 'pt-pt'].map((t) => [t, ['one', 'many', 'other']]),
  ...['sl'].map((t) => [t, ['one', 'two', 'few', 'other']]),
  ...['be', 'cs', 'lt', 'pl', 'ru', 'sk', 'uk'].map((t) => [t, ['one', 'few', 'many', 'other']]),
  ...['bs', 'hr', 'ro', 'sr'].map((t) => [t, ['one', 'few', 'other']]),
  ...['lv'].map((t) => [t, ['zero', 'one', 'other']]),
  ...['ar', 'cy'].map((t) => [t, ['zero', 'one', 'two', 'few', 'many', 'other']]),
  ...['ga', 'mt'].map((t) => [t, ['one', 'two', 'few', 'many', 'other']]),
  ...['he'].map((t) => [t, ['one', 'two', 'other']]),
]);

/** The warning for a plural left untouched because the file has forms Taia did not send. */
export function heldWarning(locale, language, key, extra) {
  const forms = extra.map((q) => `\`${q}\``).join(', ');
  const one = extra.length === 1;
  return (
    `warning: ${locale}: left ${pyRepr(key)} untouched: the file has ${forms}, which Taia ` +
    `doesn't send for ${language}. Remove ${one ? 'that item' : 'those items'} if you don't ` +
    `need ${one ? 'it' : 'them'}, then run pull --full.`
  );
}

/** The CLDR cardinal categories the language uses at runtime, or null if the table lacks it. */
export function usedPluralCategories(locale, language) {
  const tag = normTag(ruleTag(locale, language));
  const cats = CLDR_CATEGORIES.get(tag) ?? CLDR_CATEGORIES.get(baseOf(tag));
  return cats ? new Set(cats) : null;
}

/** The tag whose rule applies (see ruleTag in po_files.py for the reasoning). */
export function ruleTag(locale, language) {
  const normLocale = normTag(locale);
  if (GETTEXT_PLURALS.has(normLocale)) {
    const normLanguage = normTag(language || '');
    if (!normLocale.includes('-') && GETTEXT_PLURALS.has(normLanguage) && normLanguage.split('-')[0] === normLocale) {
      return language || locale;
    }
    return locale;
  }
  return pluralRule(locale) !== null ? locale : language || locale;
}

export function pluralFormsHeader(rule) {
  return `nplurals=${rule[0]}; plural=${rule[1]};`;
}

function pluralFormsField(po) {
  for (const entry of po.entries()) {
    if (entry.is_header) {
      for (const line of (entry.msgstr || '').split('\n')) {
        const m = PLURAL_FORMS_FIELD.exec(line);
        if (m) return m[1];
      }
      return null;
    }
  }
  return null;
}

/** `nplurals` from the file's `Plural-Forms:` header; null if absent or a POT placeholder. */
export function headerNplurals(po) {
  const field = pluralFormsField(po);
  const n = field !== null ? NPLURALS.exec(field) : null;
  return n ? pyInt(n[1]) : null;
}

/** The `plural=` expression of the header's `Plural-Forms:`, or null. */
export function headerPluralExpr(po) {
  const field = pluralFormsField(po);
  const m = field !== null ? PLURAL_EXPR.exec(field) : null;
  return m ? pyStrip(m[1]) : null;
}

// --- gettext plural expressions ---------------------------------------------------------
//
// The header's expression comes from a customer's file: a small recursive-descent parser over
// the C subset gettext uses, evaluated on its own tree. Never eval. Integers are BigInt so a
// long constant or product behaves as Python's unbounded int does.

export const MAX_EXPR_LENGTH = 500;
const MAX_EXPR_DEPTH = 40;
const EXPR_TOKEN = new RegExp(
  `[${S}]*(?:(\\p{Nd}+)|(\\|\\||&&|==|!=|<=|>=|[-+*/%<>!?:()])|(n)(?![A-Za-z0-9_]))`,
  'uy',
);
const CHECKED_N = [...Array(1001).keys(), 10 ** 6, 10 ** 6 + 1, 2 * 10 ** 6];

export class PluralExpressionError extends Error {
  constructor(message) {
    super(message);
    this.name = 'PluralExpressionError';
  }
}

function tokenize(text) {
  if (cpLen(text) > MAX_EXPR_LENGTH) throw new PluralExpressionError(`longer than ${MAX_EXPR_LENGTH} characters`);
  const tokens = [];
  let pos = 0;
  while (pos < text.length) {
    if (isBlank(text.slice(pos))) break;
    EXPR_TOKEN.lastIndex = pos;
    const m = EXPR_TOKEN.exec(text);
    if (!m) throw new PluralExpressionError(`cannot read ${pyRepr(pyStrip(text.slice(pos, pos + 10)))}`);
    if (m[1] !== undefined) tokens.push(['num', m[1]]);
    else if (m[2] !== undefined) tokens.push(['op', m[2]]);
    else tokens.push(['n', m[3]]);
    pos = EXPR_TOKEN.lastIndex;
  }
  return tokens;
}

const LEVELS = [['||'], ['&&'], ['==', '!='], ['<', '>', '<=', '>='], ['+', '-'], ['*', '/', '%']];

class ExprParser {
  constructor(tokens) {
    this.tokens = tokens;
    this.i = 0;
    this.depth = 0;
  }

  peek() {
    return this.i < this.tokens.length ? this.tokens[this.i] : null;
  }

  take(op) {
    const tok = this.peek();
    if (tok !== null && tok[0] === 'op' && tok[1] === op) {
      this.i++;
      return true;
    }
    return false;
  }

  enter() {
    this.depth++;
    if (this.depth > MAX_EXPR_DEPTH) throw new PluralExpressionError('nested too deeply');
  }

  ternary() {
    this.enter();
    const cond = this.binary(0);
    let node;
    if (this.take('?')) {
      const yes = this.ternary();
      if (!this.take(':')) throw new PluralExpressionError("'?' without ':'");
      node = ['?', cond, yes, this.ternary()];
    } else {
      node = cond;
    }
    this.depth--;
    return node;
  }

  binary(level) {
    if (level === LEVELS.length) return this.unary();
    let left = this.binary(level + 1);
    for (;;) {
      const tok = this.peek();
      if (tok === null || tok[0] !== 'op' || !LEVELS[level].includes(tok[1])) return left;
      this.i++;
      left = [tok[1], left, this.binary(level + 1)];
    }
  }

  unary() {
    this.enter();
    try {
      if (this.take('!')) return ['!', this.unary()];
      if (this.take('-')) return ['-', ['num', 0n], this.unary()];
      return this.atom();
    } finally {
      this.depth--;
    }
  }

  atom() {
    const tok = this.peek();
    if (tok === null) throw new PluralExpressionError('ends too early');
    this.i++;
    if (tok[0] === 'num') return ['num', BigInt(pyInt(tok[1]))];
    if (tok[0] === 'n') return ['n'];
    if (tok[0] === 'op' && tok[1] === '(') {
      const inner = this.ternary();
      if (!this.take(')')) throw new PluralExpressionError("missing ')'");
      return inner;
    }
    throw new PluralExpressionError(`unexpected ${pyRepr(tok[1])}`);
  }
}

const abs = (x) => (x < 0n ? -x : x);

function evaluate(node, n) {
  const kind = node[0];
  if (kind === 'num') return node[1];
  if (kind === 'n') return n;
  if (kind === '!') return evaluate(node[1], n) === 0n ? 1n : 0n;
  if (kind === '?') return evaluate(evaluate(node[1], n) !== 0n ? node[2] : node[3], n);
  if (kind === '||') return evaluate(node[1], n) !== 0n || evaluate(node[2], n) !== 0n ? 1n : 0n;
  if (kind === '&&') return evaluate(node[1], n) !== 0n && evaluate(node[2], n) !== 0n ? 1n : 0n;
  const a = evaluate(node[1], n);
  const b = evaluate(node[2], n);
  if (kind === '/' || kind === '%') {
    if (b === 0n) throw new PluralExpressionError('division by zero');
    let q = abs(a) / abs(b); // C truncates toward zero
    q = a < 0n === b < 0n ? q : -q;
    return kind === '/' ? q : a - q * b;
  }
  switch (kind) {
    case '==': return a === b ? 1n : 0n;
    case '!=': return a !== b ? 1n : 0n;
    case '<': return a < b ? 1n : 0n;
    case '>': return a > b ? 1n : 0n;
    case '<=': return a <= b ? 1n : 0n;
    case '>=': return a >= b ? 1n : 0n;
    case '+': return a + b;
    case '-': return a - b;
    default: return a * b;
  }
}

/** A function n -> msgstr index (BigInt) for a gettext `plural=` expression; throws PluralExpressionError. */
export function compilePluralExpression(text) {
  const parser = new ExprParser(tokenize(text));
  const tree = parser.ternary();
  if (parser.peek() !== null) throw new PluralExpressionError('trailing text');
  return (n) => evaluate(tree, BigInt(n));
}

const sameIndexesCache = new Map();
function sameIndexes(exprA, exprB) {
  const key = JSON.stringify([exprA, exprB]);
  if (!sameIndexesCache.has(key)) {
    let ok;
    try {
      const fa = compilePluralExpression(exprA);
      const fb = compilePluralExpression(exprB);
      ok = CHECKED_N.every((n) => fa(n) === fb(n));
    } catch (e) {
      if (!(e instanceof PluralExpressionError)) throw e;
      ok = false;
    }
    sameIndexesCache.set(key, ok);
  }
  return sameIndexesCache.get(key);
}

const germanicCache = new Map();
/** Whether an expression uses index 0 for n=1 and only the indexes 0 and 1. */
function germanicOrder(expr) {
  if (!germanicCache.has(expr)) {
    let ok;
    try {
      const f = compilePluralExpression(expr);
      ok = f(1) === 0n && CHECKED_N.every((n) => f(n) === 0n || f(n) === 1n);
    } catch (e) {
      if (!(e instanceof PluralExpressionError)) throw e;
      ok = false;
    }
    germanicCache.set(expr, ok);
  }
  return germanicCache.get(expr);
}

const indexMapCache = new Map();

/**
 * [CLDR category of each msgstr index, null], or [null, why it is refused]. `why` is
 * "header", "expr", "unknown" or "forms" (Taia did not send a category the map needs).
 * Cached on the categories: the equivalence check evaluates both expressions ~1000 times.
 *
 * @param {number | bigint | null} nplurals
 * @param {string | null} expr
 * @param {string} language
 * @param {Map<string, string>} forms
 * @returns {[string[] | null, string | null]}
 */
export function pluralIndexMap(nplurals, expr, language, forms) {
  const lang = pyStrip(language).toLowerCase();
  const formKeys = [...forms.keys()].sort();
  const key = JSON.stringify([nplurals === null ? null : String(nplurals), expr, lang, formKeys]);
  if (!indexMapCache.has(key)) indexMapCache.set(key, computeIndexMap(nplurals, expr, lang, new Set(formKeys)));
  const [cats, why] = indexMapCache.get(key);
  return [cats === null ? null : [...cats], why];
}

function computeIndexMap(nplurals, expr, language, forms) {
  const rules = pluralRules(language);
  if (nplurals === null) return [null, 'header'];
  let cats;
  if (rules.length) {
    const fitting = rules.filter((r) => r[0] == nplurals); // eslint-disable-line eqeqeq
    if (!fitting.length) return [null, 'header'];
    // nplurals alone does not say which index is which (Latvian).
    const match = fitting.find((r) => expr !== null && sameIndexes(expr, r[1]));
    if (match === undefined) return [null, 'expr'];
    cats = [...match[2]];
  } else {
    // Without the language's rule only the simplest files can be trusted.
    if (nplurals != forms.size || ![...forms].every((c) => CLDR_ORDER.includes(c))) return [null, 'header']; // eslint-disable-line eqeqeq
    if (nplurals == 1) cats = [...forms]; // eslint-disable-line eqeqeq
    else if (nplurals == 2 && forms.size === 2 && forms.has('one') && forms.has('other')) { // eslint-disable-line eqeqeq
      if (expr === null || !germanicOrder(expr)) return [null, 'expr'];
      cats = ['one', 'other'];
    } else return [null, 'unknown'];
  }
  if (cats.some((c) => !forms.has(c))) return [null, 'forms'];
  return [cats, null];
}

// --- patterns ---------------------------------------------------------------------------

function posixParts(p) {
  return p.split('/').filter((x) => x !== '' && x !== '.');
}

export function validatePattern(pattern) {
  if (typeof pattern !== 'string' || !pattern) {
    throw new ConfigError("path must be a non-empty string such as 'locale/{locale}.po'");
  }
  if (pattern.startsWith('/') || posixParts(pattern).includes('..') || pattern.includes('\\')) {
    throw new ConfigError(`path ${pyRepr(pattern)} must be relative to --dir, use '/' and never '..'`);
  }
  if (!pattern.includes(LOCALE_PLACEHOLDER)) throw new ConfigError(`path ${pyRepr(pattern)} must contain {locale}`);
  if (!pattern.endsWith('.po')) throw new ConfigError(`path ${pyRepr(pattern)} must end in .po`);
  if (pattern.includes('*')) {
    throw new ConfigError(`path ${pyRepr(pattern)}: format 'po' reads one file per locale, no '*'`);
  }
  return pattern;
}

export function validateSourcePath(sourcePath) {
  if (typeof sourcePath !== 'string' || !sourcePath) {
    throw new ConfigError("source_path must be a non-empty string such as 'languages/plugin.pot'");
  }
  if (sourcePath.startsWith('/') || posixParts(sourcePath).includes('..') || sourcePath.includes('\\')) {
    throw new ConfigError(`source_path ${pyRepr(sourcePath)} must be relative to --dir, use '/' and never '..'`);
  }
  if (!(sourcePath.endsWith('.po') || sourcePath.endsWith('.pot'))) {
    throw new ConfigError(`source_path ${pyRepr(sourcePath)} must end in .po or .pot`);
  }
  if (sourcePath.includes('*') || sourcePath.includes('{')) {
    throw new ConfigError(`source_path ${pyRepr(sourcePath)} names one file: no '*' or '{...}'`);
  }
  return sourcePath;
}

// --- strings ----------------------------------------------------------------------------

/** The bytes of one `"..."` token (C escapes resolved); throws if malformed. */
function unquote(rawToken, where) {
  const token = pyStrip(rawToken);
  if (token.length < 2 || token[0] !== '"' || token[token.length - 1] !== '"') {
    throw new ConfigError(`${where}: expected a quoted string, got ${pyRepr(token)}`);
  }
  const body = Array.from(token.slice(1, -1));
  const out = [];
  let i = 0;
  while (i < body.length) {
    const ch = body[i];
    if (ch === '"') throw new ConfigError(`${where}: unescaped '"' inside a string`);
    if (ch !== '\\') {
      out.push(...Buffer.from(ch, 'utf-8'));
      i++;
      continue;
    }
    if (i + 1 >= body.length) throw new ConfigError(`${where}: string ends in a lone backslash`);
    const nxt = body[i + 1];
    if (SIMPLE_ESCAPES.has(nxt)) {
      out.push(SIMPLE_ESCAPES.get(nxt).charCodeAt(0));
      i += 2;
      continue;
    }
    let value;
    if (nxt.length === 1 && nxt >= '0' && nxt <= '7') {
      let j = i + 1;
      let digits = '';
      while (j < body.length && digits.length < 3 && body[j] >= '0' && body[j] <= '7' && body[j].length === 1) {
        digits += body[j];
        j++;
      }
      value = parseInt(digits, 8);
      i = j;
    } else if (nxt === 'x') {
      let j = i + 2;
      let digits = '';
      while (j < body.length && /^[0-9a-fA-F]$/.test(body[j])) {
        digits += body[j];
        j++;
      }
      if (!digits) throw new ConfigError(`${where}: '\\x' without hex digits`);
      value = BigInt(`0x${digits}`);
      i = j;
    } else {
      throw new ConfigError(`${where}: unknown escape '\\${nxt}'`);
    }
    if (!(value > 0 && value <= 0xff)) throw new ConfigError(`${where}: escape is not a byte from 1 to 255`);
    out.push(Number(value));
  }
  return out;
}

function decode(bytes, where) {
  let text;
  try {
    text = decodeUtf8(Uint8Array.from(bytes));
  } catch (e) {
    if (e?.name === 'UnicodeDecodeError') throw new ConfigError(`${where}: the string is not valid UTF-8 (${e.message})`);
    throw e;
  }
  if (text.includes('\x00')) throw new ConfigError(`${where}: NUL character in a string`);
  return text;
}

function escape(text) {
  let out = '';
  for (const ch of text) {
    const cp = ch.codePointAt(0);
    if (ESCAPE_OUT.has(ch)) out += ESCAPE_OUT.get(ch);
    else if (cp < 0x20 || cp === 0x7f) out += `\\${cp.toString(8).padStart(3, '0')}`;
    else out += ch;
  }
  return out;
}

/** `keyword "text"` lines, gettext style (a newline before the end splits the string, as msgmerge does). */
function render(keyword, text) {
  if (!text.slice(0, -1).includes('\n')) return [`${keyword} "${escape(text)}"`];
  const pieces = text.split('\n');
  const lines = [`${keyword} ""`];
  for (let i = 0; i < pieces.length; i++) {
    const last = i === pieces.length - 1;
    if (last && pieces[i] === '') break;
    lines.push(`"${escape(last ? pieces[i] : `${pieces[i]}\n`)}"`);
  }
  return lines;
}

// --- parsing ----------------------------------------------------------------------------

/** One PO entry: its raw lines (no line endings) and what they say. */
export class Entry {
  constructor(eol = '') {
    this.lines = [];
    this.first_line = 0;
    this.msgctxt = null;
    this.msgid = null;
    this.msgid_plural = null;
    this.msgstr = null;
    this.msgstr_plural = new Map();
    this.flags = [];
    this.extracted = [];
    this.msgstr_at = null;
    this.eol = eol;
  }

  get is_header() {
    return this.msgctxt === null && this.msgid === '';
  }

  get is_plural() {
    return this.msgid_plural !== null || this.msgstr_plural.size > 0;
  }

  get key() {
    return this.msgctxt === null ? this.msgid : `${this.msgctxt}${CONTEXT_SEPARATOR}${this.msgid}`;
  }

  get fuzzy() {
    return this.flags.includes('fuzzy');
  }

  clone(over = {}) {
    return Object.assign(new Entry(), this, over);
  }
}

class PoFile {
  /** @param {(Entry | string)[]} items */
  constructor(items, eol, bom, endsWithNewline) {
    this.items = items;
    this.eol = eol;
    this.bom = bom;
    this.ends_with_newline = endsWithNewline;
  }

  entries() {
    return this.items.filter((i) => i instanceof Entry);
  }

  dump() {
    const lines = [];
    for (const item of this.items) {
      if (item instanceof Entry) lines.push(...item.lines);
      else lines.push(item);
    }
    let text = lines.join('\n');
    if (this.ends_with_newline) text += '\n';
    return (this.bom ? '﻿' : '') + text;
  }
}

const countOf = (text, needle) => text.split(needle).length - 1;

export function parse(input, filePath) {
  const bom = input.startsWith('﻿');
  const text = bom ? input.slice(1) : input;
  // Each line keeps its own "\r"; lines this module writes follow the majority.
  const eol = countOf(text, '\r\n') * 2 > countOf(text, '\n') ? '\r' : '';
  const endsWithNewline = text.endsWith('\n');
  const rawLines = text.split('\n');
  if (endsWithNewline) rawLines.pop();

  const items = [];
  let cur = new Entry(eol);
  // Which string the next `"..."` continuation line extends: [field, plural index | null].
  let last = null;
  const seenKeys = new Map();
  // "field|index" -> {bytes, started, name, idx}; decoded in finish().
  const pending = new Map();
  const pend = (name, idx, bytes, started) => {
    last = [name, idx];
    pending.set(`${name}|${idx}`, { name, idx, bytes, started });
  };

  const finish = () => {
    for (const { name, idx, bytes, started } of pending.values()) {
      const value = decode(bytes, started);
      if (name === 'msgstr' && idx !== null) cur.msgstr_plural.set(idx, value);
      else cur[name] = value;
    }
    pending.clear();
    if (cur.msgid === null) {
      if (cur.msgstr !== null || cur.msgctxt !== null) {
        throw new ConfigError(`${filePath}:${cur.first_line}: entry without msgid; is the file truncated?`);
      }
      items.push(...cur.lines);
    } else {
      if (cur.msgstr === null && cur.msgstr_plural.size === 0) {
        throw new ConfigError(`${filePath}:${cur.first_line}: msgid without msgstr`);
      }
      if (!cur.is_header) {
        if (seenKeys.has(cur.key)) {
          throw new ConfigError(
            `${filePath}:${cur.first_line}: duplicate entry (also at line ${seenKeys.get(cur.key)}); ` +
              `msgfmt rejects this file too`,
          );
        }
        seenKeys.set(cur.key, cur.first_line);
      }
      items.push(cur);
    }
    cur = new Entry(eol);
    last = null;
  };

  rawLines.forEach((line, i) => {
    const n = i + 1;
    const where = `${filePath}:${n}`;
    const stripped = pyStrip(line);
    if (cur.lines.length === 0) cur.first_line = n;
    if (!stripped) {
      finish();
      items.push(line);
      return;
    }
    if (stripped.startsWith('#')) {
      if (cur.msgid !== null || cur.msgctxt !== null) {
        finish();
        cur.first_line = n;
      }
      if (stripped.startsWith('#~')) {
        // An obsolete line ends the comments above it.
        items.push(...cur.lines);
        items.push(line);
        cur = new Entry(eol);
        last = null;
        return;
      }
      cur.lines.push(line);
      last = null;
      if (stripped.startsWith('#,')) {
        cur.flags.push(...stripped.slice(2).split(',').map(pyStrip).filter(Boolean));
      } else if (stripped.startsWith('#.')) {
        cur.extracted.push(pyStrip(stripped.slice(2)));
      }
      return;
    }
    if (stripped.startsWith('"')) {
      if (last === null) throw new ConfigError(`${where}: string continuation with nothing to continue`);
      pending.get(`${last[0]}|${last[1]}`).bytes.push(...unquote(stripped, where));
      cur.lines.push(line);
      return;
    }
    const m = KEYWORD.exec(stripped);
    if (!m) {
      throw new ConfigError(`${where}: cannot read this line: ${pyRepr(Array.from(stripped).slice(0, 60).join(''))}`);
    }
    const [, keyword, index, token] = m;
    const valueBytes = unquote(token, where);
    if (
      (keyword === 'msgctxt' || keyword === 'msgid') &&
      (cur.msgstr !== null ||
        cur.msgstr_plural.size > 0 ||
        (keyword === 'msgid' && cur.msgid !== null) ||
        (keyword === 'msgctxt' && (cur.msgctxt !== null || cur.msgid !== null)))
    ) {
      // A new entry with no blank line or comment before it.
      finish();
      cur.first_line = n;
    }
    if (keyword === 'msgid_plural') {
      if (cur.msgid === null) throw new ConfigError(`${where}: msgid_plural before msgid`);
      if (cur.msgstr_at !== null) throw new ConfigError(`${where}: msgid_plural after msgstr`);
      cur.msgid_plural = '';
      pend('msgid_plural', null, valueBytes, where);
    } else if (keyword.startsWith('msgstr')) {
      if (cur.msgid === null) throw new ConfigError(`${where}: msgstr before msgid`);
      if (cur.msgstr_at === null) cur.msgstr_at = cur.lines.length;
      if (index !== undefined) {
        const idx = pyInt(index);
        cur.msgstr_plural.set(idx, '');
        pend('msgstr', idx, valueBytes, where);
      } else {
        if (cur.msgstr !== null) throw new ConfigError(`${where}: second msgstr in one entry`);
        cur.msgstr = '';
        pend('msgstr', null, valueBytes, where);
      }
    } else {
      if (cur.msgstr_at !== null) throw new ConfigError(`${where}: ${keyword} after msgstr`);
      cur[keyword] = '';
      pend(keyword, null, valueBytes, where);
    }
    cur.lines.push(line);
  });
  finish();
  return new PoFile(items, eol, bom, endsWithNewline);
}

function checkCharset(po, filePath) {
  for (const entry of po.entries()) {
    if (entry.is_header) {
      const m = CHARSET.exec(entry.msgstr || '');
      if (m && !['UTF-8', 'UTF8', 'CHARSET', 'ASCII', 'US-ASCII'].includes(m[1].toUpperCase())) {
        throw new ConfigError(
          `${filePath}: declares charset=${m[1]}; taia-strings reads UTF-8 PO files only. ` +
            `Convert it with: msgconv --to-code=UTF-8`,
        );
      }
      return;
    }
  }
}

export function load(filePath) {
  let text;
  try {
    // Bytes, not a text read: universal newlines would hide a CRLF file.
    text = decodeUtf8(fs.readFileSync(filePath));
  } catch (e) {
    if (e?.name === 'UnicodeDecodeError') {
      throw new ConfigError(`${filePath}: not UTF-8 (${e.message}). Convert it with: msgconv --to-code=UTF-8`);
    }
    if (isOsError(e)) throw new ConfigError(`${filePath}: could not be read (${excText(e)})`);
    throw e;
  }
  const po = parse(text, filePath);
  checkCharset(po, filePath);
  return po;
}

// --- rewriting entries ------------------------------------------------------------------

/** The entry's lines above its msgstr, with the fuzzy flag and `#|` lines dropped if asked. */
function headLines(entry, clearFuzzy) {
  const head = entry.lines.slice(0, entry.msgstr_at);
  const out = [];
  for (const line of head) {
    const s = pyStrip(line);
    if (clearFuzzy && s.startsWith('#|')) continue;
    if (clearFuzzy && s.startsWith('#,')) {
      const flags = s.slice(2).split(',').map(pyStrip).filter((f) => f && f !== 'fuzzy');
      if (flags.length) out.push(`#, ${flags.join(', ')}${entry.eol}`);
      continue;
    }
    out.push(line);
  }
  return out;
}

/** Rewrite `entry` in place with msgstr `text`, keeping its parsed fields in step. */
function setMsgstr(entry, text, clearFuzzy) {
  const rendered = render('msgstr', text);
  const lines = [...headLines(entry, clearFuzzy), ...rendered.map((ln) => ln + entry.eol)];
  entry.msgstr_at = lines.length - rendered.length;
  entry.lines = lines;
  entry.msgstr = text;
  if (clearFuzzy) entry.flags = entry.flags.filter((f) => f !== 'fuzzy');
}

/** Rewrite a plural `entry` in place with msgstr[0..len(texts)-1] set to `texts`. */
function setMsgstrPlural(entry, texts, clearFuzzy) {
  const head = headLines(entry, clearFuzzy);
  entry.lines = [...head, ...texts.flatMap((t, i) => render(`msgstr[${i}]`, t).map((ln) => ln + entry.eol))];
  entry.msgstr_at = head.length;
  entry.msgstr = null;
  entry.msgstr_plural = new Map(texts.map((t, i) => [i, t]));
  if (clearFuzzy) entry.flags = entry.flags.filter((f) => f !== 'fuzzy');
}

/** The source header's lines with `Language:` set to `locale` (added if absent). */
function headerWithLanguage(header, locale, rule = null) {
  const fields = (header.msgstr || '').split('\n');
  const at = fields.findIndex((f) => f.toLowerCase().startsWith('language:'));
  if (at >= 0) {
    fields[at] = `Language: ${locale}`;
  } else {
    // After Language-Team, where msginit puts it; else first.
    const team = fields.findIndex((f) => f.startsWith('Language-Team:'));
    fields.splice(team >= 0 ? team + 1 : 0, 0, `Language: ${locale}`);
  }
  // A POT's `Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;` is a placeholder.
  let kept = fields.filter(
    (f) => !(pyStrip(f).toLowerCase().startsWith('plural-forms:') && (f.includes('INTEGER') || f.includes('EXPRESSION'))),
  );
  if (rule === null) {
    // Not in the table: the source's rule is for another language.
    kept = kept.filter((f) => !PLURAL_FORMS_FIELD.test(f));
  } else {
    const field = `Plural-Forms: ${pluralFormsHeader(rule)}`;
    const pos = kept.findIndex((f) => PLURAL_FORMS_FIELD.test(f));
    if (pos >= 0) kept[pos] = field;
    else {
      // Before the trailing empty piece the final "\n" leaves, as msginit writes it.
      const end = kept.length && kept[kept.length - 1] === '' ? kept.length - 1 : kept.length;
      kept.splice(end, 0, field);
    }
  }
  const newMsgstr = kept.join('\n').replaceAll('charset=CHARSET', 'charset=UTF-8');
  // A new file is not fuzzy any more than msginit's output is: drop the POT's flag.
  const head = [];
  for (const line of header.lines.slice(0, header.msgstr_at)) {
    const s = pyStrip(line);
    if (s.startsWith('#,')) {
      const flags = s.slice(2).split(',').map(pyStrip).filter((f) => f && f !== 'fuzzy');
      if (flags.length) head.push(`#, ${flags.join(', ')}${header.eol}`);
      continue;
    }
    head.push(line);
  }
  return [[...head, ...render('msgstr', newMsgstr).map((ln) => ln + header.eol)], newMsgstr];
}

/** `text` with the leading and trailing whitespace of `msgid` put back (see po_files.py). */
function withMsgidEdges(msgid, text) {
  if (isBlank(msgid) || isBlank(text)) return text;
  const lead = msgid.slice(0, msgid.length - lstrip(msgid).length);
  const trail = msgid.slice(rstrip(msgid).length);
  if (!startsWithSpace(text)) text = lead + text;
  if (!endsWithSpace(text)) text += trail;
  if (msgid.startsWith('\n') !== text.startsWith('\n')) {
    text = msgid.startsWith('\n') ? `\n${text}` : text.replace(/^\n+/, '');
  }
  if (msgid.endsWith('\n') !== text.endsWith('\n')) {
    text = msgid.endsWith('\n') ? `${text}\n` : text.replace(/\n+$/, '');
  }
  return text;
}

const OBSOLETE_START = /^(msgctxt|msgid)[ \t]/;

/** Key -> [start, end] item range of each obsolete `#~` entry kept as raw lines. */
function obsoleteBlocks(items) {
  const raw = (item) => (typeof item === 'string' ? pyStrip(item) : null);
  const obsolete = (item) => (raw(item) || '').startsWith('#~');
  const comment = (item) => {
    const t = raw(item) || '';
    return t.startsWith('#') && !t.startsWith('#~');
  };

  const blocks = new Map();
  let i = 0;
  while (i < items.length) {
    if (!obsolete(items[i])) {
      i++;
      continue;
    }
    let j = i;
    while (j < items.length && obsolete(items[j])) j++;
    // Entries with no blank line between them are split where a new msgctxt, msgid, `#~|`
    // or `#~ #` comment starts after a msgstr.
    const starts = [i];
    let afterMsgstr = false;
    for (let k = i; k < j; k++) {
      const body = pyStrip(pyStrip(String(items[k])).slice(2));
      if (afterMsgstr && (OBSOLETE_START.test(body) || body.startsWith('|') || body.startsWith('#'))) {
        starts.push(k);
        afterMsgstr = false;
      }
      if (body.startsWith('msgstr')) afterMsgstr = true;
    }
    const ends = [...starts.slice(1), j];
    starts.forEach((start, idx) => {
      const end = ends[idx];
      const body = items
        .slice(start, end)
        .filter((ln) => !pyStrip(String(ln)).startsWith('#~|'))
        .map((ln) => pyStrip(pyStrip(String(ln)).slice(2)));
      let entries;
      try {
        entries = parse(`${body.join('\n')}\n`, 'obsolete').entries();
      } catch (e) {
        if (!(e instanceof ConfigError)) throw e;
        entries = [];
      }
      let first = start;
      if (start === i) {
        while (first > 0 && comment(items[first - 1])) first--;
      }
      for (const e of entries) if (!e.is_header) blocks.set(e.key, [first, end]);
    });
    i = j;
  }
  return blocks;
}

// --- the layout -------------------------------------------------------------------------

function parentOf(p) {
  const i = p.lastIndexOf('/');
  if (i < 0) return '.';
  return i === 0 ? '/' : p.slice(0, i);
}

const shownKeys = (keys, n) => sortedCp(keys).slice(0, n).map(pyRepr).join(', ');

export class PoFiles {
  /**
   * @param {string} pattern
   * @param {string | null} [sourcePath]
   * @param {string} [sourceLocale]
   */
  constructor(pattern, sourcePath = null, sourceLocale = 'en') {
    this.pattern = validatePattern(pattern);
    this.sourcePath = sourcePath === null ? null : validateSourcePath(sourcePath);
    this.sourceLocale = sourceLocale;
  }

  /** The locale's file; the source locale's is `source_path` when that is set. */
  pathForLocale(root, locale) {
    if (this.sourcePath !== null && locale === this.sourceLocale) return joinPath(root, this.sourcePath);
    if (!locale || LOCALE_BAD.test(locale) || !isPrintable(locale)) {
      throw new ConfigError(`locale ${pyRepr(locale)} cannot be used in a file path`);
    }
    return joinPath(root, this.pattern.replaceAll(LOCALE_PLACEHOLDER, () => locale));
  }

  hasSource(root, locale) {
    return isFile(this.pathForLocale(root, locale));
  }

  // --- push ---------------------------------------------------------------------------

  scanSource(root, locale) {
    const file = this.pathForLocale(root, locale);
    if (!isFile(file)) return { entries: [], skippedTheme: [] };
    const po = load(file);
    const entries = [];
    const broken = [];
    for (const e of po.entries()) {
      if (e.is_header) continue;
      if (isBlank(e.msgid)) continue;
      const notes = [...e.extracted];
      if (e.msgctxt !== null) notes.unshift(`msgctxt: ${e.msgctxt}`);
      const context = notes.join('\n') || null;
      if (e.is_plural) {
        // Not pushed: a plural entry without a usable singular and plural msgid.
        if (e.msgid_plural === null || isBlank(e.msgid_plural)) {
          broken.push(e.msgid);
          continue;
        }
        entries.push({
          key: e.key,
          sourceText: e.msgid_plural,
          context,
          maxLength: null,
          forms: { one: e.msgid, other: e.msgid_plural },
        });
        continue;
      }
      entries.push({ key: e.key, sourceText: e.msgid, context, maxLength: null, forms: null });
    }
    if (broken.length) {
      const shown = broken.slice(0, 3).map(pyRepr).join(', ');
      const more = broken.length > 3 ? ` and ${broken.length - 3} more` : '';
      const noun = broken.length === 1 ? 'entry' : 'entries';
      eprint(`note: ${file}: left alone ${broken.length} plural ${noun} without a msgid_plural: ${shown}${more}`);
    }
    return { entries, skippedTheme: [] };
  }

  // --- pull ---------------------------------------------------------------------------

  /**
   * Set msgstr for each translated key; write the file only if something changed.
   *
   * @param {string} root
   * @param {string} locale
   * @param {Map<string, any>} translations
   * @param {{sourceLocale?: string | null, approved?: boolean, plurals?: Map<string, Map<string, any>>, language?: string | null}} [opts]
   */
  writeTranslations(root, locale, translations, opts = {}) {
    const sourceLocale = opts.sourceLocale ?? null;
    const approved = opts.approved ?? true;
    const plurals = opts.plurals ?? new Map();
    const lang = ruleTag(locale, opts.language ?? null);
    if (this.sourcePath !== null && locale === this.sourceLocale) {
      // That path is the template (`source_path`), never a translation.
      eprint(`warning: ${locale} is the source locale; nothing written to ${this.sourcePath}`);
      return [];
    }
    const target = this.pathForLocale(root, locale);
    let source = null;
    if (sourceLocale !== null && sourceLocale !== locale) {
      const srcPath = this.pathForLocale(root, sourceLocale);
      if (isFile(srcPath)) source = load(srcPath);
    }

    const poExisting = isFile(target) ? load(target) : null;
    // A file created in this pull for a language outside the table still carries the
    // source's Plural-Forms, which say nothing about this language.
    let copiedRule = false;
    let po;
    if (poExisting !== null && (source === null || poExisting.entries().length)) {
      po = poExisting;
    } else if (source !== null) {
      po = newFromSource(source, locale, lang);
      copiedRule = pluralRule(lang) === null;
    } else {
      eprint(
        `warning: ${locale}: ${target} does not exist and there is no source file to create it from; nothing written`,
      );
      return [];
    }

    const byKey = new Map(po.entries().filter((e) => !e.is_header).map((e) => [e.key, e]));
    let changed = false;
    const keptFuzzy = [];
    const skipped = [];
    const missing = new Map();
    const refused = { header: [], expr: [], unknown: [], newfile: [], forms: [] };
    const nplurals = headerNplurals(po);
    const expr = headerPluralExpr(po);
    for (const [key, rawText] of translations) {
      if (typeof rawText !== 'string' || !rawText) {
        skipped.push(key);
        continue;
      }
      const entry = byKey.get(key);
      if (entry === undefined) {
        missing.set(key, rawText);
        continue;
      }
      if (entry.is_plural) {
        skipped.push(key);
        continue;
      }
      if (entry.fuzzy && !approved) {
        keptFuzzy.push(key);
        continue;
      }
      const text = withMsgidEdges(entry.msgid, rawText);
      if (entry.msgstr === text && !entry.fuzzy) continue;
      setMsgstr(entry, text, entry.fuzzy);
      changed = true;
    }

    for (const [key, forms] of plurals) {
      if (!forms.size || ![...forms].every(([c, t]) => typeof c === 'string' && typeof t === 'string' && t)) {
        skipped.push(key);
        continue;
      }
      const entry = byKey.get(key);
      if (entry !== undefined && !entry.is_plural) {
        skipped.push(key);
        continue;
      }
      let [cats, why] = pluralIndexMap(nplurals, expr, lang, forms);
      if (copiedRule) [cats, why] = [null, 'newfile'];
      if (cats === null) {
        refused[why || 'header'].push(key);
        continue;
      }
      if (entry === undefined) {
        missing.set(key, cats.map((c) => forms.get(c)));
        continue;
      }
      if (entry.msgid === null || entry.msgid_plural === null) {
        // msgstr[n] without msgid_plural: a broken entry, left as it is.
        skipped.push(key);
        continue;
      }
      if (entry.fuzzy && !approved) {
        keptFuzzy.push(key);
        continue;
      }
      const texts = cats.map((c, i) => withMsgidEdges(i === 0 ? entry.msgid : entry.msgid_plural, forms.get(c)));
      if (
        texts.every((t, i) => entry.msgstr_plural.get(i) === t) &&
        entry.msgstr_plural.size === texts.length &&
        !entry.fuzzy
      ) {
        continue;
      }
      setMsgstrPlural(entry, texts, entry.fuzzy);
      changed = true;
    }

    if (missing.size) {
      const srcEntries = new Map(source === null ? [] : source.entries().filter((e) => !e.is_header).map((e) => [e.key, e]));
      const unplaced = [...missing]
        .filter(
          ([k, v]) =>
            !srcEntries.has(k) ||
            srcEntries.get(k).is_plural !== Array.isArray(v) ||
            // msgstr[n] with no msgid_plural: inserting it would not compile
            (srcEntries.get(k).is_plural && srcEntries.get(k).msgid_plural === null),
        )
        .map(([k]) => k);
      skipped.push(...unplaced);
      const unplacedSet = new Set(unplaced);
      const placeable = new Map([...missing].filter(([k]) => !unplacedSet.has(k)));
      if (srcEntries.size && placeable.size) {
        changed = insertNew(po, source, srcEntries, placeable) || changed;
      }
    }

    if (skipped.length) {
      eprint(
        `warning: ${locale}: left ${skipped.length} key(s) unwritten: no matching entry of the same kind ` +
          `(singular or plural) in ${target} or the source file, or the translation was empty ` +
          `(${shownKeys(skipped, 5)}). Fix the file, then run pull --full to fetch them again.`,
      );
    }
    if (Object.values(refused).some((v) => v.length)) {
      refusalWarning(locale, lang, target, nplurals, expr, refused, plurals);
    }
    if (keptFuzzy.length) {
      eprint(
        `note: ${locale}: --preview left ${keptFuzzy.length} fuzzy entr${keptFuzzy.length === 1 ? 'y' : 'ies'} ` +
          `as they were; a plain pull overwrites them with the approved translation`,
      );
    }
    const held = Object.values(refused).flat();
    if (!changed) return held;
    fs.mkdirSync(parentOf(target), { recursive: true });
    const tmp = path.join(path.dirname(target), `.${path.basename(target)}.tmp`);
    // Bytes, so the line endings are exactly the file's own.
    fs.writeFileSync(tmp, encodeUtf8(po.dump()));
    fs.renameSync(tmp, target);
    return held;
  }
}

/** One warning for the plural entries pull left untouched, and why. */
function refusalWarning(locale, language, target, nplurals, expr, refused, plurals) {
  const rule = pluralRule(language);
  const parts = [];
  const lead = (keys) => {
    const shown = shownKeys(keys, 5);
    const more = keys.length > 5 ? ` and ${keys.length - 5} more` : '';
    const noun = keys.length === 1 ? 'entry' : 'entries';
    return [`left ${keys.length} plural ${noun} untouched: ${target}`, `(${shown}${more})`];
  };

  if (refused.header.length) {
    const [head, keys] = lead(refused.header);
    const have = plurals.get(sortedCp(refused.header)[0]).size;
    const forms = rule !== null ? rule[0] : have;
    const says = nplurals !== null ? `says nplurals=${nplurals}` : 'has no usable Plural-Forms header (no nplurals)';
    let header = null;
    if (rule !== null) header = pluralFormsHeader(rule);
    else if (have === 1) header = 'nplurals=1; plural=0;';
    else if (have === 2) header = 'nplurals=2; plural=(n != 1);';
    const fix =
      header !== null
        ? `Set its Plural-Forms header to "${header}", then run pull --full.`
        : // Outside the table only one or two forms are accepted, so no header would do.
          `${language} is not in taia-strings' gettext table, and outside it only ` +
          `languages with one form, or two (n != 1), are accepted.`;
    parts.push(`${head} ${says}${nplurals !== null ? ' but' : ' and'} ${language} has ${forms} plural forms ${keys}. ${fix}`);
  }
  if (refused.expr.length) {
    const [head, keys] = lead(refused.expr);
    if (rule !== null) {
      const accepted = pluralRules(language).map((r) => `"${pluralFormsHeader(r)}"`).join(' or ');
      parts.push(
        `${head} has a plural= expression (${expr || 'none'}) that is missing, unreadable or differs from ` +
          `the standard one for ${language} ${keys}. Set its Plural-Forms header to ${accepted}, then run pull --full.`,
      );
    } else {
      parts.push(
        `${head} has a plural= expression (${expr || 'none'}) that is missing, unreadable or does not give ` +
          `n=1 the first form ${keys}. Set its Plural-Forms header to "nplurals=2; plural=(n != 1);", then run pull --full.`,
      );
    }
  }
  if (refused.unknown.length) {
    const [head, keys] = lead(refused.unknown);
    parts.push(
      `${head} says nplurals=${nplurals}, and ${language} is not in taia-strings' gettext table, so the ` +
        `order of its forms cannot be checked ${keys}. Only languages with one form, or two (n != 1), ` +
        `are accepted outside the table.`,
    );
  }
  if (refused.newfile.length) {
    const [head, keys] = lead(refused.newfile);
    parts.push(
      `${head} was created from the source without a Plural-Forms header, because ${language} is not in ` +
        `taia-strings' gettext table ${keys}. Add its Plural-Forms header, then run pull --full.`,
    );
  }
  if (refused.forms.length) {
    const [head, keys] = lead(refused.forms);
    parts.push(`${head.split(': ')[0]}: Taia did not send every plural form ${language} needs ${keys}`);
  }
  eprint(`warning: ${locale}: ${parts.join('; ')}`);
}

/** A target file for `locale`: the source's header and entries, every msgstr empty. */
function newFromSource(source, locale, language = null) {
  const rule = pluralRule(language || locale);
  // How many msgstr[] a plural entry gets: the new header's nplurals.
  const nplurals = rule !== null ? rule[0] : null;
  const items = [];
  // Obsolete `#~` entries, and the comments above them, belong to the source's own history.
  const history = new Set();
  for (const [start, end] of obsoleteBlocks(source.items).values()) {
    for (let k = start; k < end; k++) history.add(k);
  }
  source.items.forEach((item, n) => {
    if (!(item instanceof Entry)) {
      if (!history.has(n) && !lstrip(item).startsWith('#~')) items.push(item);
      return;
    }
    const clone = item.clone({ lines: [...item.lines], msgstr_plural: new Map(item.msgstr_plural) });
    if (item.is_header) {
      [clone.lines, clone.msgstr] = headerWithLanguage(item, locale, rule);
    } else if (!item.is_plural) {
      setMsgstr(clone, '', true);
    } else if (item.msgstr_at !== null) {
      // The source's own plural msgstr (an English en.po) is not a translation.
      const count = nplurals || Math.max(item.msgstr_plural.size, 1);
      setMsgstrPlural(clone, Array(count).fill(''), true);
    }
    items.push(clone);
  });
  // Dropping `#~` blocks leaves their blank separators behind: one blank line between
  // entries, none at the end.
  const tidy = [];
  const isBlankItem = (x) => typeof x === 'string' && isBlank(x);
  for (const item of items) {
    if (isBlankItem(item) && (!tidy.length || isBlankItem(tidy[tidy.length - 1]))) continue;
    tidy.push(item);
  }
  while (tidy.length && isBlankItem(tidy[tidy.length - 1])) tidy.pop();
  return new PoFile(tidy, source.eol, source.bom, true);
}

/** Add entries the target lacks, each after the nearest one preceding it in the source. */
function insertNew(po, source, srcEntries, missing) {
  const order = source.entries().filter((e) => !e.is_header).map((e) => e.key);
  let changed = false;
  for (const key of order) {
    if (!missing.has(key) || !srcEntries.has(key)) continue;
    // msgmerge would revive an obsolete `#~` entry for this key; leaving it beside the new
    // one is a duplicate msgfmt refuses.
    const obsolete = obsoleteBlocks(po.items).get(key);
    if (obsolete !== undefined) {
      const [start] = obsolete;
      let [, end] = obsolete;
      while (end < po.items.length && isBlank(String(po.items[end]))) end++;
      po.items.splice(start, end - start);
    }
    const src = srcEntries.get(key);
    // The source's lines, with this file's line ending.
    const lines = src.lines.map((ln) => ln.replace(/\r+$/, '') + po.eol);
    const added = src.clone({ lines });
    const present = new Map();
    po.items.forEach((e, i) => {
      if (e instanceof Entry && !e.is_header) present.set(e.key, i);
    });
    const before = order.slice(0, order.indexOf(key)).reverse();
    const prev = before.find((k) => present.has(k));
    let at;
    if (prev !== undefined) {
      at = present.get(prev) + 1;
    } else {
      // Nothing precedes it: first, right after the header if there is one.
      const header = po.items.findIndex((e) => e instanceof Entry && e.is_header);
      at = header < 0 ? 0 : header + 1;
    }
    added.eol = po.eol;
    const value = missing.get(key);
    if (Array.isArray(value)) {
      setMsgstrPlural(
        added,
        value.map((t, i) => withMsgidEdges((i === 0 ? src.msgid : src.msgid_plural) || '', t)),
        true,
      );
    } else {
      setMsgstr(added, withMsgidEdges(src.msgid || '', value), true);
    }
    po.items.splice(at, 0, ...(at > 0 ? [po.eol, added] : [added, po.eol]));
    changed = true;
  }
  return changed;
}
