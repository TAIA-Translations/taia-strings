// Config resolution: flag > env var > `taia-strings.toml` > default
// (port of taia_strings/config.py).

import fs from 'node:fs';

import { DEFAULT_BASE_URL } from './api.js';
import { ConfigError } from './errors.js';
import { eprint } from './io.js';
import { decodeUtf8, isFile, pyRepr, truthy } from './pyutil.js';
import { parseToml } from './toml.js';

export const TOML_FILENAME = 'taia-strings.toml';

/**
 * @typedef {object} Config
 * @property {string} apiKey
 * @property {string} projectId
 * @property {string} baseUrl
 * @property {string} dir
 * @property {string} sourceLocale
 * @property {string[]} locales
 * @property {Map<string, string>} localeMap
 * @property {'skip' | 'missing' | 'all'} theme
 * @property {boolean} includeStale
 * @property {boolean} archiveMissing
 * @property {string} format
 * @property {string | null} path
 * @property {string | null} sourcePath
 * @property {string | null} pagesOutput markdown-pages only
 * @property {string[] | null} frontmatterKeys markdown-pages only
 * @property {boolean} completeLocalesOnly markdown-pages only
 */

/** The TOML file lives in the working directory, not in `--dir`. */
function loadToml() {
  if (!isFile(TOML_FILENAME)) return new Map();
  const text = decodeUtf8(fs.readFileSync(TOML_FILENAME));
  return parseToml(text, TOML_FILENAME);
}

/**
 * Build a `Config` from the parsed arguments and the environment.
 *
 * @param {Record<string, any>} args camelCase names of the global flags
 * @param {Record<string, string | undefined>} env
 * @returns {Config}
 */
const THEME_MODES = ['skip', 'missing', 'all'];

function checkTheme(value, where) {
  if (typeof value !== 'string' || !THEME_MODES.includes(value)) {
    throw new ConfigError(`${where} must be one of ${THEME_MODES.map(pyRepr).join(', ')}, got ${pyRepr(value)}`);
  }
  return value;
}

/**
 * `--theme` / `theme` (#666), with `include_theme` kept as the old spelling: true means "all",
 * an explicit false means "skip". A flag beats the TOML file; a disagreement is an error.
 */
function resolveTheme(args, toml) {
  let flagTheme = args.theme ?? null;
  if (flagTheme !== null) flagTheme = checkTheme(flagTheme, '--theme');
  if (args.includeTheme) {
    if (flagTheme !== null && flagTheme !== 'all') {
      throw new ConfigError(`--theme ${flagTheme} conflicts with --include-theme (which means --theme all)`);
    }
    return 'all';
  }
  if (flagTheme !== null) return flagTheme;

  const tomlTheme = toml.has('theme') ? checkTheme(toml.get('theme'), `theme in ${TOML_FILENAME}`) : null;
  const tomlInclude = toml.has('include_theme') ? toml.get('include_theme') : null;
  if (tomlInclude !== null && typeof tomlInclude !== 'boolean') {
    throw new ConfigError(
      `include_theme in ${TOML_FILENAME} must be true or false, got ${pyRepr(tomlInclude)}`,
    );
  }
  if (tomlInclude === null) return tomlTheme ?? 'missing';
  const implied = tomlInclude ? 'all' : 'skip';
  if (tomlTheme !== null && tomlTheme !== implied) {
    throw new ConfigError(
      `${TOML_FILENAME}: theme = ${pyRepr(tomlTheme)} conflicts with ` +
        `include_theme = ${tomlInclude ? 'true' : 'false'}; drop include_theme and keep theme`,
    );
  }
  return implied;
}

export function resolveConfig(args, env) {
  const toml = loadToml();

  // A CI variable often ends in a newline; spaces, tabs and line breaks around the key are
  // never part of it. Each source is trimmed before they are compared, so a whitespace-only
  // flag counts as not given.
  const trimKey = (v) => (v || '').replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, '');
  const rawTomlKey = toml.get('api_key');
  if (rawTomlKey !== undefined && rawTomlKey !== null && typeof rawTomlKey !== 'string') {
    throw new ConfigError(`api_key in ${TOML_FILENAME} must be a string`);
  }
  const flagOrEnvKey = trimKey(args.apiKey) || trimKey(env.TAIA_API_KEY);
  const tomlKey = trimKey(rawTomlKey);
  const apiKey = flagOrEnvKey || tomlKey;
  if (!truthy(apiKey)) {
    throw new ConfigError('Missing API key: pass --api-key or set TAIA_API_KEY');
  }
  if (!flagOrEnvKey && truthy(tomlKey)) {
    // Read, but flagged: a key in git is a leak waiting to happen.
    eprint(`warning: api_key found in ${TOML_FILENAME}; put it in a CI variable, not in git`);
  }

  const projectId = args.project || env.TAIA_PROJECT_ID || toml.get('project_id');
  if (!truthy(projectId)) {
    throw new ConfigError('Missing project id: pass --project or set TAIA_PROJECT_ID');
  }

  const baseUrl = args.baseUrl || env.TAIA_BASE_URL || toml.get('base_url') || DEFAULT_BASE_URL;
  const dir = args.dir || env.TAIA_STRINGS_DIR || '.';
  const sourceLocale = args.sourceLocale || toml.get('source_locale') || 'en';

  const tomlLocales = toml.get('locales');
  const locales = args.locale && args.locale.length ? [...args.locale] : tomlLocales ?? [];
  if (!Array.isArray(locales)) {
    throw new ConfigError(`locales in ${TOML_FILENAME} must be a list of strings, got ${pyRepr(locales)}`);
  }

  const tomlMap = toml.get('locale_map');
  if (tomlMap !== undefined && !(tomlMap instanceof Map)) {
    throw new ConfigError(`locale_map in ${TOML_FILENAME} must be a table, got ${pyRepr(tomlMap)}`);
  }
  const localeMap = new Map(tomlMap ?? []);

  const theme = resolveTheme(args, toml);

  const tomlArchive = toml.has('archive_missing') ? toml.get('archive_missing') : false;
  if (typeof tomlArchive !== 'boolean') {
    throw new ConfigError(
      `archive_missing in ${TOML_FILENAME} must be true or false, got ${pyRepr(tomlArchive)}`,
    );
  }
  let archiveMissing = Boolean(args.archiveMissing) || tomlArchive;
  if (args.noArchiveMissing) archiveMissing = false;

  const format = args.format || toml.get('format') || 'docusaurus-code-json';
  if (typeof format !== 'string') {
    throw new ConfigError(`format in ${TOML_FILENAME} must be a string, got ${pyRepr(format)}`);
  }
  let path = args.path ?? null;
  if (path === null) path = toml.has('path') ? toml.get('path') : null;
  if (path !== null && typeof path !== 'string') {
    throw new ConfigError(`path in ${TOML_FILENAME} must be a string, got ${pyRepr(path)}`);
  }
  const sourcePath = toml.has('source_path') ? toml.get('source_path') : null;
  if (sourcePath !== null && typeof sourcePath !== 'string') {
    throw new ConfigError(`source_path in ${TOML_FILENAME} must be a string, got ${pyRepr(sourcePath)}`);
  }

  const pagesOutput = toml.has('pages_output') ? toml.get('pages_output') : null;
  if (pagesOutput !== null && typeof pagesOutput !== 'string') {
    throw new ConfigError(`pages_output in ${TOML_FILENAME} must be a string, got ${pyRepr(pagesOutput)}`);
  }
  const frontmatterKeys = toml.has('frontmatter_keys') ? toml.get('frontmatter_keys') : null;
  if (
    frontmatterKeys !== null &&
    !(Array.isArray(frontmatterKeys) && frontmatterKeys.every((k) => typeof k === 'string'))
  ) {
    throw new ConfigError(
      `frontmatter_keys in ${TOML_FILENAME} must be a list of key names, got ${pyRepr(frontmatterKeys)}`,
    );
  }
  const tomlComplete = toml.has('complete_locales_only') ? toml.get('complete_locales_only') : false;
  if (typeof tomlComplete !== 'boolean') {
    throw new ConfigError(
      `complete_locales_only in ${TOML_FILENAME} must be true or false, got ${pyRepr(tomlComplete)}`,
    );
  }
  const completeLocalesOnly = Boolean(args.completeLocalesOnly) || tomlComplete;

  return {
    apiKey,
    projectId,
    baseUrl,
    dir,
    sourceLocale,
    locales,
    localeMap,
    theme,
    includeStale: Boolean(args.includeStale),
    archiveMissing,
    format,
    path,
    sourcePath,
    pagesOutput,
    frontmatterKeys: frontmatterKeys === null ? null : [...frontmatterKeys],
    completeLocalesOnly,
  };
}
