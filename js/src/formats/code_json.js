// Docusaurus `i18n/<locale>/` JSON translation files: reader and writer
// (port of taia_strings/formats/code_json.py).
//
// Which files count: `code.json`, plus every `*.json` sitting directly inside
// a plugin or theme folder. Keys from `code.json` stay bare; keys from any other
// file are sent as `<path relative to i18n/<locale>/>#<key>`.
//
// Keys starting `theme.` are Docusaurus' own labels. It translates some of them, not all
// (#666), so the `theme` setting has three modes: `skip`, `missing` (the default: only the
// keys Docusaurus leaves untranslated in a locale) and `all`.
//
// Docusaurus plurals (#666): a key whose last segment is `plurals` and whose message is
// pipe-joined is one plural key, its forms in the order zero, one, two, few, many, other
// cut down to the locale's `Intl.PluralRules` categories.

import fs from 'node:fs';
import path from 'node:path';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import { CLDR_CATEGORIES } from './po_files.js';
import { JSONDecodeError, Raw, dumps, loads } from '../pyjson.js';
import {
  encodeUtf8,
  exists,
  isDir,
  isFile,
  isBlank,
  isOsError,
  isPrintable,
  joinPath,
  pyRepr,
  pyTypeName,
  readTextUniversal,
  excText,
  sortedCp,
  truthy,
} from '../pyutil.js';

/** Python's RuntimeError, named so `pull` reports it as `RuntimeError: ...`. */
export class RuntimeError extends Error {}

export const CODE_JSON = 'code.json';
export const THEME_PREFIX = 'theme.';
// `<relative/path.json>#<key>`. The `.json` anchor keeps a bare code.json key that
// happens to contain a `#` from being read as a path.
const PATHED_KEY = /^([^#]+\.json)#([\s\S]*)$/;

/**
 * @typedef {object} SourceEntry
 * @property {string} key
 * @property {string} sourceText
 * @property {any} context anything the file held under `description`
 * @property {number | bigint | null} [maxLength]
 * @property {Record<string, string> | null} [forms]
 */

/** @param {string} root @param {string} locale */
export function codeJsonPath(root, locale) {
  return joinPath(root, 'i18n', locale, 'code.json');
}

/** Python `int(str)` for the cases that matter: optional sign, digits, underscores, spaces. */
function pyIntFromString(s) {
  const t = s.replace(/^[\s\x1c-\x1f\x85]+|[\s\x1c-\x1f\x85]+$/g, '');
  if (!/^[+-]?[0-9]+(?:_[0-9]+)*$/.test(t)) return null;
  return BigInt(t.replace(/_/g, ''));
}

/**
 * A hand-written annotation, so it can be anything. Only take a usable int.
 * @returns {number | bigint | null}
 */
function coerceMaxLength(value) {
  let n;
  if (typeof value === 'number') n = value;
  else if (typeof value === 'bigint') n = value;
  else if (value instanceof Raw && value.kind === 'int') n = BigInt(value.text);
  else if (typeof value === 'string') {
    n = pyIntFromString(value);
    if (n === null) return null;
  } else return null; // bool, float, list, dict, null
  return n > 0 ? n : null;
}

/**
 * Read and parse a `code.json` file, or an empty Map if it doesn't exist yet.
 * Every failure here is the customer's own file, so each one names the path.
 * @returns {Map<string, any>}
 */
function loadRaw(file) {
  if (!isFile(file)) return new Map();
  let data;
  try {
    data = loads(readTextUniversal(file));
  } catch (e) {
    if (e instanceof JSONDecodeError) throw new ConfigError(`${file}: not valid JSON (${e.message})`);
    if (isOsError(e)) throw new ConfigError(`${file}: could not be read (${excText(e)})`);
    throw e;
  }
  if (!(data instanceof Map)) {
    throw new ConfigError(`${file}: expected a JSON object at the top level, got ${pyTypeName(data)}`);
  }
  return data;
}

/** Relative paths (posix, under `i18n/<locale>/`) of every translation file there. */
export function translationFiles(root, locale) {
  const base = joinPath(root, 'i18n', locale);
  const found = [];
  if (isFile(path.join(base, CODE_JSON))) found.push(CODE_JSON);
  if (isDir(base)) {
    for (const sub of sortedCp(fs.readdirSync(base))) {
      if (!isDir(path.join(base, sub)) || sub.startsWith('.')) continue;
      const names = sortedCp(fs.readdirSync(path.join(base, sub)).filter((n) => n.endsWith('.json')));
      for (const name of names) {
        if (!isFile(path.join(base, sub, name)) || name.startsWith('.')) continue;
        const rel = `${sub}/${name}`;
        // Push and pull must agree on which files exist.
        if (rel.includes('#') || safeTarget(root, locale, rel) === null) {
          eprint(`warning: i18n/${locale}/${rel}: file name not supported, skipped`);
          continue;
        }
        found.push(rel);
      }
    }
  }
  return found;
}

/** The key the server knows: bare for code.json, `<path>#<key>` otherwise. */
export function makeKey(relPath, key) {
  return relPath === CODE_JSON ? key : `${relPath}#${key}`;
}

/** Inverse of `makeKey`: [relative path, key in that file]. */
export function splitKey(serverKey) {
  const m = PATHED_KEY.exec(serverKey);
  if (m) return [m[1], m[2]];
  return [CODE_JSON, serverKey];
}

function isThemeKey(key) {
  return key.startsWith(THEME_PREFIX);
}

/**
 * Drop `theme.*` keys unless asked to keep them (the writer's last line of defence).
 * @param {Map<string, any>} translations
 * @returns {[Map<string, any>, string[]]} kept, dropped keys
 */
export function splitThemeKeys(translations, includeTheme) {
  if (includeTheme) return [new Map(translations), []];
  const kept = new Map();
  const dropped = [];
  for (const [serverKey, text] of translations) {
    if (isThemeKey(splitKey(serverKey)[1])) dropped.push(serverKey);
    else kept.set(serverKey, text);
  }
  return [kept, dropped];
}

const CANONICAL_CATEGORIES = ['zero', 'one', 'two', 'few', 'many', 'other'];
const PLACEHOLDER = /\{[^{}]*\}/g;

/**
 * The locale's plural categories in Docusaurus' order, or null if the table lacks it.
 * @param {string} locale
 * @returns {string[] | null}
 */
export function pluralCategories(locale) {
  const tag = locale.replace(/^[\s\x1c-\x1f\x85]+|[\s\x1c-\x1f\x85]+$/g, '').toLowerCase().replace(/_/g, '-');
  const cats = CLDR_CATEGORIES.get(tag) ?? CLDR_CATEGORIES.get(tag.split(/[-_]/)[0]);
  if (!cats) return null;
  return CANONICAL_CATEGORIES.filter((c) => cats.includes(c));
}

/**
 * The pipe-joined message and no missing categories, or null and the categories the export
 * lacks (an empty list for a locale the table does not know).
 * @param {string} locale
 * @param {Map<string, any>} forms
 * @returns {[string | null, string[]]}
 */
export function joinPlural(locale, forms) {
  const cats = pluralCategories(locale);
  if (cats === null) return [null, []];
  const absent = cats.filter((c) => typeof forms.get(c) !== 'string' || !forms.get(c));
  if (absent.length) return [null, absent];
  return [cats.map((c) => forms.get(c)).join('|'), []];
}

/** A Docusaurus plural: the key's last segment is `plurals` and the message has a `|`. */
export function isPluralKey(key, message) {
  return key.split('.').pop() === 'plurals' && message.includes('|');
}

/** False for a message that is only placeholders and punctuation: nothing to translate. */
function hasLetters(message) {
  return /\p{L}/u.test(message.replace(PLACEHOLDER, ''));
}

function messageOf(value) {
  if (value instanceof Map) value = value.has('message') ? value.get('message') : null;
  return typeof value === 'string' ? value : null;
}

/**
 * Is this theme key still a gap in the locale's file? Only a key that is PRESENT can be: an
 * absent key (or a locale with no file) is filled in by Docusaurus from the translations it
 * ships, and the file only overrides them. A present message is a gap when it is
 * byte-identical to the source's, or equals the text this tool wrote into it last time
 * (`written`, from the state file). A message with no letters is never a gap.
 * @param {string | null} sourceMessage
 * @param {string | null} [written]
 */
export function themeKeyMissing(targetRaw, key, sourceMessage, written = null) {
  if (sourceMessage !== null && !hasLetters(sourceMessage)) return false;
  const current = messageOf(targetRaw.has(key) ? targetRaw.get(key) : null);
  if (!current) return false;
  return current === sourceMessage || (written !== null && current === written);
}

/** The note for a locale whose file has no theme.* keys to judge Docusaurus by. */
export function lacksThemeNote(locale) {
  return (
    `note: ${locale}: i18n/${locale}/code.json is missing or has no theme.* keys, so what ` +
    `Docusaurus already translates cannot be told; no theme.* keys are sent or written ` +
    `for it. Run \`npm run write-translations -- --locale ${locale}\`, then ` +
    `\`taia-strings pull --full\` (a delta pull will not fetch the keys left out now).`
  );
}

function lacksThemeKeys(raw) {
  return ![...raw.keys()].some(isThemeKey);
}

/** Locale folders under `i18n/` other than the source, for a project with no `locales`. */
export function discoverLocales(root, sourceLocale) {
  const base = joinPath(root, 'i18n');
  if (!isDir(base)) return [];
  return sortedCp(
    fs.readdirSync(base).filter((n) => !n.startsWith('.') && n !== sourceLocale && isDir(path.join(base, n))),
  );
}

/**
 * Pull side of the `theme` setting: which theme keys may be written into this locale.
 *
 * `all` keeps everything, `skip` drops every theme key, `missing` keeps a theme key only if
 * the locale still lacks Docusaurus' translation of it, or if the text in the file is the one
 * an earlier pull wrote (`written`, from the state file).
 *
 * @param {Map<string, string>} written server key -> last text written
 * @returns {{translations: Map<string, any>, plurals: Map<string, any>, dropped: string[], texts: Map<string, string>}}
 */
export function filterTheme(root, locale, sourceLocale, translations, plurals, theme, written) {
  const cache = new Map();
  const rawOf = (loc, rel) => {
    const ck = `${loc}\0${rel}`;
    if (!cache.has(ck)) {
      const target = safeTarget(root, loc, rel);
      cache.set(ck, target === null ? new Map() : loadRaw(target));
    }
    return cache.get(ck);
  };
  const keep = (serverKey) => {
    const [rel, key] = splitKey(serverKey);
    if (!isThemeKey(key)) return true;
    if (theme === 'skip') return false;
    if (theme === 'all' || safeTarget(root, locale, rel) === null) return true;
    const targetRaw = rawOf(locale, rel);
    const sourceRaw = rawOf(sourceLocale, rel);
    const source = messageOf(sourceRaw.has(key) ? sourceRaw.get(key) : null);
    return themeKeyMissing(targetRaw, key, source, written.has(serverKey) ? written.get(serverKey) : null);
  };
  if (theme === 'missing' && [...translations.keys(), ...plurals.keys()].some((k) => isThemeKey(splitKey(k)[1]))) {
    const code = safeTarget(root, locale, CODE_JSON);
    if (code !== null && lacksThemeKeys(loadRaw(code))) eprint(lacksThemeNote(locale));
  }
  const dropped = [...translations.keys(), ...plurals.keys()].filter((k) => !keep(k));
  const drop = new Set(dropped);
  const keptT = new Map([...translations].filter(([k]) => !drop.has(k)));
  const keptP = new Map([...plurals].filter(([k]) => !drop.has(k)));
  const texts = new Map();
  if (theme !== 'skip') {
    for (const [k, v] of keptT) {
      if (isThemeKey(splitKey(k)[1]) && typeof v === 'string' && v) texts.set(k, v);
    }
    for (const [k, forms] of keptP) {
      if (!isThemeKey(splitKey(k)[1])) continue;
      const [joined] = joinPlural(locale, forms);
      if (joined) texts.set(k, joined);
    }
  }
  return { translations: keptT, plurals: keptP, dropped, texts };
}

/**
 * Python's Path.resolve() (non-strict, 3.11 and 3.12): every symlink on the way is followed,
 * including one that points at something that does not exist (a dangling link resolves to
 * where it points), and `..` is applied after the link before it, not lexically.
 *
 * A port of posixpath._joinrealpath. A link met again once it has been resolved reuses the
 * result (a repo under a symlinked directory, with a link back through it, is not a loop);
 * only a link met while it is still being resolved stops the walk, unresolved. Path.resolve()
 * then stats the result and raises RuntimeError on ELOOP, which fails the locale before any
 * file of it is written (and ends a push); so does this.
 */
export function resolveNonStrict(p) {
  const resolved = realpath(p);
  try {
    fs.statSync(resolved);
  } catch (e) {
    if (!isFsError(e)) throw e;
    if (e.code === 'ELOOP') throw new RuntimeError(`Symlink loop from ${pyRepr(resolved)}`);
  }
  return resolved;
}

/**
 * os.path.realpath(p) (non-strict): links are followed as far as they exist, a dangling link
 * resolves to where it points, and a loop is left unresolved rather than raised.
 */
export function realpath(p) {
  const absolute = p.startsWith('/') ? p : `${process.cwd()}/${p}`;
  // realpath() ends with abspath(), so a walk stopped at a loop comes back normalised.
  let [resolved] = joinRealpath('', absolute, new Map());
  // normpath keeps exactly two leading slashes (POSIX leaves `//` implementation-defined).
  const twoSlashes = /^\/\/(?!\/)/.test(resolved);
  resolved = path.posix.normalize(resolved);
  if (resolved.length > 1 && resolved.endsWith('/')) resolved = resolved.slice(0, -1);
  if (twoSlashes) resolved = `/${resolved}`;
  return resolved;
}

/**
 * Any error from a filesystem call (Python catches every OSError there, ENAMETOOLONG
 * included), but not a RangeError from running out of stack, which must not be taken for
 * a missing file.
 */
function isFsError(e) {
  return e instanceof Error && typeof e.syscall === 'string';
}

/** @returns {[string, boolean]} */
function joinRealpath(start, rest, seen) {
  let resolved = start;
  if (rest.startsWith('/')) {
    rest = rest.slice(1);
    resolved = '/';
  }
  // posixpath.join for two parts.
  const join = (a, b) => (b.startsWith('/') ? b : a === '' || a.endsWith('/') ? a + b : `${a}/${b}`);
  const parts = rest.split('/');
  while (parts.length) {
    const name = parts.shift();
    if (name === '' || name === '.') continue;
    if (name === '..') {
      resolved = path.dirname(resolved); // always absolute here: realpath sees to it
      continue;
    }
    const next = join(resolved, name);
    let isLink = false;
    try {
      isLink = fs.lstatSync(next).isSymbolicLink();
    } catch (e) {
      if (!isFsError(e)) throw e;
      // does not exist: taken as it is, and the walk goes on
    }
    if (!isLink) {
      resolved = next;
      continue;
    }
    if (seen.has(next)) {
      const known = seen.get(next);
      if (known !== null) {
        resolved = known;
        continue;
      }
      return [join(next, parts.join('/')), false]; // still being resolved: a loop
    }
    seen.set(next, null);
    const [target, ok] = joinRealpath(resolved, fs.readlinkSync(next), seen);
    if (!ok) return [join(target, parts.join('/')), false];
    resolved = target;
    seen.set(next, resolved);
  }
  return [resolved, true];
}

/**
 * The file `relPath` names under `i18n/<locale>/`, or null if it names anything else.
 * The key comes from the server: a pull must never be turned into a write outside the
 * locale folder (`../../x.json#k`), nor to a file `translationFiles` would not read back.
 * @returns {string | null}
 */
export function safeTarget(root, locale, relPath) {
  const parts = relPath.split('/');
  if (relPath === CODE_JSON) {
    // fine
  } else if (
    parts.length === 2 &&
    parts.every(
      (p) => p && p !== '.' && p !== '..' && !p.startsWith('.') && !/[\\:]/.test(p) && isPrintable(p),
    ) &&
    parts[1].endsWith('.json')
  ) {
    // fine
  } else {
    return null;
  }
  const base = joinPath(root, 'i18n', locale);
  const target = joinPath(base, ...parts);
  // Belt and braces: whatever the part checks let through, the file must resolve to
  // somewhere inside the locale folder.
  // Target first, as Python's target.resolve().relative_to(base.resolve()): when both loop,
  // the error names the target.
  const realTarget = resolveNonStrict(target);
  const realBase = resolveNonStrict(base);
  if (realTarget !== realBase && !realTarget.startsWith(realBase.endsWith('/') ? realBase : `${realBase}/`)) {
    return null;
  }
  // A key like `code.json/x.json#k` would need a file to act as a folder.
  const parent = path.dirname(target);
  if (exists(parent) && !isDir(parent)) return null;
  return target;
}

/**
 * Read every translation file of the source locale for `push`.
 *
 * `opts.theme` (`skip`, `missing` or `all`) takes over from `includeTheme` when given. In
 * `missing` mode a theme key is kept if at least one of `opts.targets` (default: the other
 * locale folders under `i18n/`) still has it as a gap (see `themeKeyMissing`);
 * `opts.written(locale)` gives the texts an earlier pull wrote for that locale.
 *
 * @returns {{entries: SourceEntry[], skippedTheme: string[], sentTheme: number}}
 */
export function scanSource(root, locale, includeTheme = false, opts = {}) {
  const theme = opts.theme ?? (includeTheme ? 'all' : 'skip');
  const given = opts.targets ?? [];
  const targetLocales = (given.length ? given : discoverLocales(root, locale)).filter((t) => t !== locale);
  const sourceCats = pluralCategories(locale);
  const entries = [];
  const skippedTheme = [];
  let sentTheme = 0;
  const targetCache = new Map();
  const writtenCache = new Map();
  const writtenTexts = (loc) => {
    if (!writtenCache.has(loc)) writtenCache.set(loc, opts.written ? opts.written(loc) : new Map());
    return writtenCache.get(loc);
  };
  const targetRaw = (loc, relPath) => {
    const ck = `${loc}\0${relPath}`;
    if (!targetCache.has(ck)) {
      let raw;
      try {
        raw = loadRaw(joinPath(root, 'i18n', loc, relPath));
      } catch (e) {
        if (!(e instanceof ConfigError)) throw e;
        eprint(`warning: ${e.message}; treating it as having no theme.* keys`);
        raw = new Map();
      }
      targetCache.set(ck, raw);
    }
    return targetCache.get(ck);
  };
  for (const relPath of translationFiles(root, locale)) {
    for (let entry of readFileEntries(joinPath(root, 'i18n', locale, relPath))) {
      const serverKey = makeKey(relPath, entry.key);
      if (relPath === CODE_JSON && PATHED_KEY.test(entry.key)) {
        // Bare keys and path keys share one namespace; this one would be read back
        // as a path on pull and never land in code.json.
        eprint(
          `warning: ${CODE_JSON}: key ${pyRepr(entry.key)} looks like ` +
            `'<file>.json#<key>' and cannot be told apart from a key in ` +
            `another file; left out. Rename the key.`,
        );
        continue;
      }
      if (isThemeKey(entry.key)) {
        if (
          theme === 'skip' ||
          (theme === 'missing' &&
            !targetLocales.some((t) =>
              themeKeyMissing(
                targetRaw(t, relPath),
                entry.key,
                entry.sourceText,
                writtenTexts(t).has(serverKey) ? writtenTexts(t).get(serverKey) : null,
              ),
            ))
        ) {
          skippedTheme.push(serverKey);
          continue;
        }
        sentTheme++;
      }
      if (isPluralKey(entry.key, entry.sourceText)) {
        const parts = entry.sourceText.split('|');
        if (sourceCats !== null && parts.length === sourceCats.length) {
          const forms = {};
          sourceCats.forEach((c, i) => {
            forms[c] = parts[i];
          });
          entry = { ...entry, sourceText: forms.other, forms };
        } else {
          const expected =
            sourceCats !== null
              ? `${sourceCats.length} (${sourceCats.join(', ')})`
              : `an unknown number for ${locale}`;
          eprint(
            `warning: ${pyRepr(serverKey)} looks like a Docusaurus plural but has ` +
              `${parts.length} forms and ${locale} has ${expected}; sent as a plain string`,
          );
        }
      }
      entries.push({ ...entry, key: serverKey });
    }
  }
  if (theme === 'missing' && (sentTheme || skippedTheme.length)) {
    for (const loc of targetLocales) {
      if (lacksThemeKeys(targetRaw(loc, CODE_JSON))) eprint(lacksThemeNote(loc));
    }
  }
  return { entries, skippedTheme, sentTheme };
}

/**
 * Parse one translation file into entries with their file-local keys. Tolerates
 * `{"k": {"message": ...}}` and `{"k": "..."}`; skips `@@` metadata keys, empty
 * messages and entries that are neither shape.
 * @returns {SourceEntry[]}
 */
function readFileEntries(file) {
  const raw = loadRaw(file);
  const entries = [];
  for (const [key, value] of raw) {
    if (key.startsWith('@@')) continue;
    let message;
    let context;
    let maxLength;
    if (value instanceof Map) {
      message = value.has('message') ? value.get('message') : null;
      if (message !== null && typeof message !== 'string') continue;
      message = truthy(message) ? message : '';
      context = value.has('description') ? value.get('description') : null;
      maxLength = coerceMaxLength(value.has('max_length') ? value.get('max_length') : null);
    } else if (typeof value === 'string') {
      message = value;
      context = null;
      maxLength = null;
    } else {
      continue; // neither an object nor a string: not a translatable entry
    }
    // Match the real server's `(entry.get('source_text') or '').strip()`.
    if (isBlank(message)) continue;
    entries.push({ key, sourceText: message, context, maxLength, forms: null });
  }
  return entries;
}

/**
 * Merge `translations` into the locale's JSON files and write each atomically.
 *
 * Server keys are routed to their file by `splitKey`; a missing file (and its folder)
 * is created. Existing sibling fields (`description` and anything else) on a key are
 * preserved. Keys not mentioned are left exactly alone: this tool never deletes a key.
 *
 * @param {string} root
 * @param {string} locale
 * @param {Map<string, any>} translations
 * `opts.plurals` is `{key: {cldr_category: text}}` from the export. Each is written as one
 * pipe-joined message in the locale's category order; one that lacks a category the locale
 * needs is not written, and the keys left alone are returned.
 *
 * @param {{includeTheme?: boolean, approved?: boolean, plurals?: Map<string, any>, language?: string}} [opts]
 * @returns {string[]}
 */
export function writeTranslations(root, locale, translations, opts = {}) {
  const includeTheme = opts.includeTheme ?? false;
  [translations] = splitThemeKeys(translations, includeTheme);
  translations = new Map(translations);
  const held = [];
  for (const [key, forms] of splitThemeKeys(opts.plurals ?? new Map(), includeTheme)[0]) {
    const [joined, absent] = joinPlural(locale, forms);
    if (joined === null) {
      const reason = absent.length
        ? `Taia sent no text for ${absent.join(', ')}, which ${locale} needs`
        : `no plural categories known for ${locale}`;
      eprint(`warning: ${locale}: left ${pyRepr(key)} untouched: ${reason}`);
      held.push(key);
      continue;
    }
    translations.set(key, joined);
  }

  /** @type {Map<string, Map<string, any>>} */
  const byFile = new Map();
  let unsafe = 0;
  for (const [serverKey, text] of translations) {
    const [relPath, key] = splitKey(serverKey);
    const target = safeTarget(root, locale, relPath);
    if (target === null) {
      unsafe++;
      continue;
    }
    if (!byFile.has(target)) byFile.set(target, new Map());
    byFile.get(target).set(key, text);
  }
  if (unsafe) {
    eprint(
      `warning: ${locale}: ignored ${unsafe} key(s) that name a file outside ` +
        `i18n/${locale}/ or not a Docusaurus translation file`,
    );
  }

  let skipped = 0;
  // Read and merge every file before writing any, so a corrupt file fails the locale
  // before it has half-written the others.
  const merged = new Map();
  for (const [file, fileTranslations] of byFile) {
    const raw = loadRaw(file);
    for (const [key, text] of fileTranslations) {
      if (typeof text !== 'string' || !text) {
        skipped++;
        continue;
      }
      const existing = raw.get(key);
      if (existing instanceof Map) {
        const copy = new Map(existing);
        copy.set('message', text);
        raw.set(key, copy);
      } else {
        raw.set(key, new Map([['message', text]]));
      }
    }
    merged.set(file, raw);
  }
  if (skipped) {
    eprint(`warning: ${locale}: skipped ${skipped} translation(s) with an empty or non-string value`);
  }

  for (const [file, raw] of merged) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const tmp = path.join(path.dirname(file), `.${path.basename(file)}.tmp`);
    const body = `${dumps(raw, { indent: 2, ensureAscii: false, sortKeys: true })}\n`;
    fs.writeFileSync(tmp, encodeUtf8(body));
    fs.renameSync(tmp, file);
  }
  return held;
}
