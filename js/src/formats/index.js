// Format registry (port of taia_strings/formats/__init__.py).
//
// A format bundles the read (for `push`) and write (for `pull`) sides for one
// on-disk shape. The JavaScript CLI has four: `docusaurus-code-json`, `json`, `po` and `android`.
// The others the Python CLI knows (`ios-strings`, `xcstrings`) are refused with a message that
// says so.

import { ConfigError } from '../errors.js';
import * as codeJson from './code_json.js';
import * as jsonFiles from './json_files.js';
import * as poFiles from './po_files.js';
import * as androidFiles from './android_files.js';
import { isFile } from '../pyutil.js';

/**
 * @typedef {object} Format
 * @property {string} name
 * @property {(root: string, locale: string, includeTheme?: boolean) => {entries: import('./code_json.js').SourceEntry[], skippedTheme: string[]}} scanSource
 * @property {(root: string, locale: string, translations: Map<string, any>, opts: {includeTheme?: boolean, approved?: boolean}) => void} writeTranslations
 * @property {(root: string, locale: string) => string} pathForLocale
 * @property {(translations: Map<string, any>, includeTheme: boolean) => [Map<string, any>, string[]]} splitThemeKeys
 * @property {(root: string, locale: string) => boolean} hasSource
 * @property {boolean} supportsPlurals
 */

/** The generic `json` format for one `path` pattern (see json_files.js). */
function jsonFormat(pattern, sourceLocale) {
  const files = new jsonFiles.JsonFiles(pattern);
  return {
    name: 'json',
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations) =>
      files.writeTranslations(root, locale, translations, { sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    splitThemeKeys: (translations) => [new Map(translations), []],
    hasSource: (root, locale) => files.sourcePresent(root, locale),
    supportsPlurals: false,
  };
}

/** The gettext `po` format for one `path` pattern (see po_files.js). */
function poFormat(pattern, sourceLocale, sourcePath) {
  const files = new poFiles.PoFiles(pattern, sourcePath, sourceLocale);
  return {
    name: 'po',
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations, opts) =>
      files.writeTranslations(root, locale, translations, { ...opts, sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    splitThemeKeys: (translations) => [new Map(translations), []],
    hasSource: (root, locale) => files.hasSource(root, locale),
    supportsPlurals: true,
  };
}

/** The Android `strings.xml` format for one `path` pattern (see android_files.js). */
function androidFormat(pattern, sourceLocale) {
  const files = new androidFiles.AndroidFiles(pattern, sourceLocale);
  return {
    name: 'android',
    scanSource: (root, locale) => files.scanSource(root, locale),
    writeTranslations: (root, locale, translations, opts) =>
      files.writeTranslations(root, locale, translations, { ...opts, sourceLocale }),
    pathForLocale: (root, locale) => files.pathForLocale(root, locale),
    splitThemeKeys: (translations) => [new Map(translations), []],
    hasSource: (root, locale) => files.hasSource(root, locale),
    supportsPlurals: true,
  };
}

const DOCUSAURUS = {
  name: 'docusaurus-code-json',
  scanSource: codeJson.scanSource,
  writeTranslations: codeJson.writeTranslations,
  pathForLocale: codeJson.codeJsonPath,
  splitThemeKeys: codeJson.splitThemeKeys,
  hasSource: (root, locale) => isFile(codeJson.codeJsonPath(root, locale)),
  supportsPlurals: false,
};

/** Every format the Python CLI knows, in its order. */
export const KNOWN_FORMATS = ['docusaurus-code-json', 'json', 'po', 'android', 'ios-strings', 'xcstrings'];
export const SUPPORTED_FORMATS = ['docusaurus-code-json', 'json', 'po', 'android'];

/**
 * @param {string} name
 * @param {string | null} [path]
 * @param {string} [sourceLocale]
 * @param {string | null} [sourcePath]
 * @returns {Format}
 */
export function getFormat(name, path = null, sourceLocale = 'en', sourcePath = null) {
  if (sourcePath !== null && name !== 'po') {
    throw new ConfigError(`source_path is only used by format 'po', not '${name}'`);
  }
  if (name === 'ios-strings' || name === 'xcstrings') {
    throw new ConfigError(
      `Format '${name}' is not supported by the JavaScript CLI yet; use the Python CLI. ` +
        `This CLI supports: ${SUPPORTED_FORMATS.join(', ')}`,
    );
  }
  if (name === 'po') {
    return poFormat(path === null ? poFiles.DEFAULT_PATH : path, sourceLocale, sourcePath);
  }
  if (name === 'android') {
    return androidFormat(path === null ? androidFiles.DEFAULT_PATH : path, sourceLocale);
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
