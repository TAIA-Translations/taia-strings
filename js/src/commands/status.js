// `taia-strings status`: show the stored cursors and what the next `pull` would do
// (port of taia_strings/commands/status.py). Reads the local state first, so a customer can
// check it before deciding whether to run a real `pull`. With an API key it also makes one
// read-only call to the summary route and shows how many strings wait for approval; that call
// is optional, and a failure of it changes neither the output's shape nor the exit code.

import { TaiaClient } from '../api.js';
import { approvalNote, readCounts } from '../approval.js';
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

  let counts = new Map(rows.map((row) => [row.locale, null]));
  if (config.apiKey) {
    const client = new TaiaClient(config.baseUrl, config.apiKey);
    counts = await readCounts(client, config.projectId, rows.map((r) => r.locale), config.localeMap, args.json);
  }
  for (const row of rows) {
    const c = counts.get(row.locale) ?? null;
    row.awaiting_approval = c ? c.awaiting_approval : null;
    row.untranslated = c ? c.untranslated : null;
  }

  if (args.json) {
    print(dumps({ project_id: config.projectId, locales: rows }));
    return 0;
  }

  print(`project ${config.projectId}`);
  for (const row of rows) {
    let line = `  ${row.locale} (${row.language}): ${row.next_pull}`;
    if (row.awaiting_approval !== null) {
      line += `, awaiting approval ${row.awaiting_approval}, untranslated ${row.untranslated}`;
    }
    print(line);
  }
  const note = approvalNote(counts);
  if (note) print(note);
  return 0;
}
