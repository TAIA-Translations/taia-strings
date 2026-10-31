// `taia-strings status`: show the stored cursors and what the next `pull` would do
// (port of taia_strings/commands/status.py). Reads local state only, no network call.

import { ConfigError } from '../errors.js';
import { print } from '../io.js';
import { dumps } from '../pyjson.js';
import { StateStore } from '../state.js';

/**
 * @param {object} args parsed arguments
 * @param {import('../config.js').Config} config
 */
export async function run(args, config) {
  const locales = args.locale && args.locale.length ? args.locale : config.locales;
  if (!locales.length) {
    // `pull` with no locales is a config error (exit 1); `status` reporting on
    // nothing is the same mistake and must fail the same way.
    throw new ConfigError('No locales to report on: pass --locale or set `locales` in taia-strings.toml');
  }
  const state = new StateStore(config.dir);

  const rows = [];
  for (const locale of locales) {
    const language = config.localeMap.has(locale) ? config.localeMap.get(locale) : locale;
    const cursor = state.getCursor(config.projectId, locale);
    const nextPull = cursor === null ? 'full export' : `delta since ${cursor}`;
    rows.push({ locale, language, cursor, next_pull: nextPull });
  }

  if (args.json) {
    print(dumps({ project_id: config.projectId, locales: rows }));
    return 0;
  }

  print(`project ${config.projectId}`);
  for (const row of rows) print(`  ${row.locale} (${row.language}): ${row.next_pull}`);
  return 0;
}
