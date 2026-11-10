// Format registry (port of taia_strings/formats/__init__.py).
//
// A format bundles the read (for `push`) and write (for `pull`) sides for one
// on-disk shape. The JavaScript CLI has the same six as the Python CLI: `docusaurus-code-json`,
// `json`, `po`, `android`, `ios-strings` and `xcstrings`. Only the `translate` command is still
// Python-only.

import { ConfigError } from '../errors.js';
import * as codeJson from './code_json.js';
import * as jsonFiles from './json_files.js';
import * as poFiles from './po_files.js';
import * as androidFiles from './android_files.js';
import * as iosStrings from './ios_strings.js';
import * as xcstrings from './xcstrings.js';
import { isFile } from '../pyutil.js';

/**
 * @typedef {object} Format
 * @property {string} name
 * @property {(root: string, locale: string, includeTheme?: boolean, opts?: {theme?: string, targets?: string[]}) => {entries: import('./code_json.js').SourceEntry[], skippedTheme: string[], sentTheme?: number}} scanSource
 * @property {(root: string, locale: string, translations: Map<string, any>, opts: {includeTheme?: boolean, approved?: boolean}) => string[] | void} writeTranslations (returns the plural keys it left untouched)
 * @property {(root: string, locale: string) => string} pathForLocale
 * @property {(root: string, locale: string, sourceLocale: string, translations: Map<string, any>, plurals: Map<string, any>, theme: string, written: Map<string, string>) => {translations: Map<string, any>, plurals: Map<string, any>, dropped: string[], texts: Map<string, string>}} filterTheme pull side of the `theme` setting
 * @property {boolean} themeAware whether scanSource takes `opts.theme` and `opts.targets` (Docusaurus)
 * @property {(root: string, locale: string) => boolean} hasSource
 * @property {boolean} supportsPlurals
 */

/** Formats without theme keys: nothing to filter. */
function noFilterTheme(root, locale, sourceLocale, translations, plurals) {
  return { translations: new Map(translations), plurals: new Map(plurals), dropped: [], texts: new Map() };
}

/** The generic `json` format for one `path` pattern (see json_files.js). */
function jsonFormat(pattern, sourceLocale) {
  const files = new jsonFiles.JsonFiles(pattern);
  return {
    name: 'json',
    filterTheme: noFilterTheme,
    themeAware: false,
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations) =>
      files.writeTranslations(root, locale, translations, { sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    hasSource: (root, locale) => files.sourcePresent(root, locale),
    supportsPlurals: false,
  };
}

/** The gettext `po` format for one `path` pattern (see po_files.js). */
function poFormat(pattern, sourceLocale, sourcePath) {
  const files = new poFiles.PoFiles(pattern, sourcePath, sourceLocale);
  return {
    name: 'po',
    filterTheme: noFilterTheme,
    themeAware: false,
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations, opts) =>
      files.writeTranslations(root, locale, translations, { ...opts, sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    hasSource: (root, locale) => files.hasSource(root, locale),
    supportsPlurals: true,
  };
}

/** The Android `strings.xml` format for one `path` pattern (see android_files.js). */
function androidFormat(pattern, sourceLocale) {
  const files = new androidFiles.AndroidFiles(pattern, sourceLocale);
  return {
    name: 'android',
    filterTheme: noFilterTheme,
    themeAware: false,
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations, opts) =>
      files.writeTranslations(root, locale, translations, { ...opts, sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    hasSource: (root, locale) => files.hasSource(root, locale),
    supportsPlurals: true,
  };
}

/** The Apple `.strings` format for one `path` pattern (see ios_strings.js). No plurals. */
function iosStringsFormat(pattern, sourceLocale) {
  const files = new iosStrings.IosStrings(pattern, sourceLocale);
  return {
    name: 'ios-strings',
    filterTheme: noFilterTheme,
    themeAware: false,
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations, opts) =>
      files.writeTranslations(root, locale, translations, { ...opts, sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    hasSource: (root, locale) => files.sourcePresent(root, locale),
    supportsPlurals: false,
  };
}

/** The Xcode String Catalog format for one `path` (see xcstrings.js). */
function xcstringsFormat(pattern, sourceLocale, includeStale) {
  const files = new xcstrings.XcStrings(pattern, sourceLocale, includeStale);
  return {
    name: 'xcstrings',
    filterTheme: noFilterTheme,
    themeAware: false,
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations, opts) =>
      files.writeTranslations(root, locale, translations, { ...opts, sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    hasSource: (root, locale) => files.sourcePresent(root, locale),
    supportsPlurals: true,
  };
}

const DOCUSAURUS = {
  name: 'docusaurus-code-json',
  scanSource: codeJson.scanSource,
  writeTranslations: codeJson.writeTranslations,
  pathForLocale: codeJson.codeJsonPath,
  filterTheme: codeJson.filterTheme,
  themeAware: true,
  hasSource: (root, locale) => isFile(codeJson.codeJsonPath(root, locale)),
  supportsPlurals: true,
};

/** Every format the Python CLI knows, in its order. */
export const KNOWN_FORMATS = ['docusaurus-code-json', 'json', 'po', 'android', 'ios-strings', 'xcstrings'];
export const SUPPORTED_FORMATS = ['docusaurus-code-json', 'json', 'po', 'android', 'ios-strings', 'xcstrings'];

/**
 * @param {string} name
 * @param {string | null} [path]
 * @param {string} [sourceLocale]
 * @param {string | null} [sourcePath]
 * @param {boolean} [includeStale] xcstrings only: also handle strings Xcode marks stale
 * @returns {Format}
 */
export function getFormat(name, path = null, sourceLocale = 'en', sourcePath = null, includeStale = false) {
  if (sourcePath !== null && name !== 'po') {
    throw new ConfigError(`source_path is only used by format 'po', not '${name}'`);
  }
  if (name === 'po') {
    return poFormat(path === null ? poFiles.DEFAULT_PATH : path, sourceLocale, sourcePath);
  }
  if (name === 'android') {
    return androidFormat(path === null ? androidFiles.DEFAULT_PATH : path, sourceLocale);
  }
  if (name === 'ios-strings') {
    return iosStringsFormat(path === null ? iosStrings.DEFAULT_PATH : path, sourceLocale);
  }
  if (name === 'xcstrings') {
    return xcstringsFormat(path === null ? xcstrings.DEFAULT_PATH : path, sourceLocale, includeStale);
  }
  if (name === 'json') {
    return jsonFormat(path === null ? jsonFiles.DEFAULT_PATH : path, sourceLocale);
  }
  if (path !== null) {
    throw new ConfigError(
      `path is only used by formats 'json' and 'po' (and 'android', 'ios-strings' and ` +
        `'xcstrings'); format '${name}' always reads i18n/<locale>/`,
    );
  }
  if (name === DOCUSAURUS.name) return DOCUSAURUS;
  throw new ConfigError(`Unknown format '${name}'; known formats: ${KNOWN_FORMATS.join(', ')}`);
}
