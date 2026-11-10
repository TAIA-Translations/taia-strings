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

  const flagOrEnvKey = args.apiKey || env.TAIA_API_KEY;
  const tomlKey = toml.get('api_key');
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
  };
}
