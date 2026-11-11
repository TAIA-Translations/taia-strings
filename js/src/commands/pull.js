// `taia-strings pull`: fetch approved (or, with `--preview`, all) translations
// (port of taia_strings/commands/pull.py).
//
// Each locale is resolved and fetched independently. One locale erroring (a 404
// because its job does not exist yet, a corrupt local file, or any other failure)
// must not stop the others and must not touch that locale's own cursor either, so a
// retry starts from the last version that was actually written to disk.

import { TaiaClient } from '../api.js';
import { approvalNote, readCounts } from '../approval.js';
import { ApiError, ConfigError } from '../errors.js';
import { eprint, print } from '../io.js';
import { dumps } from '../pyjson.js';
import { excName, excText, pyRepr, sortedCp, truthy } from '../pyutil.js';
import { StateStore } from '../state.js';

const STATUS_PREVIEW = 'all'; // NEVER "draft", or every approved string vanishes from preview
const STATUS_DEFAULT = 'approved';
// The --preview warning names this many keys and counts the rest.
const PREVIEW_KEYS_SHOWN = 20;

/**
 * @param {object} args parsed arguments
 * @param {import('../config.js').Config} config
 * @param {import('../formats/index.js').Format} fmt
 */
export async function run(args, config, fmt) {
  const locales = args.locale && args.locale.length ? args.locale : config.locales;
  if (!locales.length) {
    throw new ConfigError('No locales to pull: pass --locale or set `locales` in taia-strings.toml');
  }

  const status = args.preview ? STATUS_PREVIEW : STATUS_DEFAULT;
  const client = new TaiaClient(config.baseUrl, config.apiKey);
  // The cursor is keyed by LOCALE, not by Taia language: two locales can map to the
  // same language through `locale_map`, and translation_version is per PROJECT.
  const state = new StateStore(config.dir);

  /** @type {Map<string, any>} */
  const reports = new Map();
  let hadError = false;

  for (const locale of locales) {
    const language = config.localeMap.has(locale) ? config.localeMap.get(locale) : locale;
    // --preview always asks for a full export. The stored cursor belongs to plain pulls.
    const forceFull = args.full || args.preview;
    const sinceVersion = forceFull ? null : state.getCursor(config.projectId, locale);
    let payload;
    try {
      payload = await client.exportTranslations(config.projectId, language, status, sinceVersion);
    } catch (e) {
      if (e instanceof ApiError) {
        reports.set(locale, { error: e.message });
        hadError = true;
        continue;
      }
      throw e;
    }

    let report;
    try {
      report = applyPayload(config, fmt, state, locale, language, payload, args);
    } catch (e) {
      // A corrupt local file, a disk failure mid-write, or anything else unexpected
      // must not take the other locales down with it.
      reports.set(locale, { error: `${excName(e)}: ${excText(e)}` });
      hadError = true;
      continue;
    }
    reports.set(locale, report);
  }

  // One summary call for the whole run, a read, so --dry-run and --preview make it too.
  // Skipped when no locale got as far as a report (nothing worked: the summary would only
  // add a second complaint). It never changes the exit code or a file.
  let counts = new Map();
  if ([...reports.values()].some((r) => !('error' in r))) {
    counts = await readCounts(client, config.projectId, [...reports.keys()], config.localeMap, args.json);
    for (const [locale, report] of reports) {
      if ('error' in report) continue;
      const c = counts.get(locale) ?? null;
      report.awaiting_approval = c ? c.awaiting_approval : null;
      report.untranslated = c ? c.untranslated : null;
    }
  }

  printReports(reports, args.json);
  if (!args.json) {
    const note = approvalNote(counts);
    if (note) print(note);
  }

  if (hadError) {
    const failed = [...reports.values()].filter((r) => 'error' in r).length;
    throw new ApiError(`${failed} locale(s) failed`);
  }
  return 0;
}

function shown(keys) {
  const ordered = sortedCp(keys);
  let text = ordered.slice(0, PREVIEW_KEYS_SHOWN).join(', ');
  if (ordered.length > PREVIEW_KEYS_SHOWN) text += ` and ${ordered.length - PREVIEW_KEYS_SHOWN} more`;
  return text;
}

function applyPayload(config, fmt, state, locale, language, payload, args) {
  const translationVersion = payload.has('translation_version') ? payload.get('translation_version') : null;

  if (truthy(payload.get('unchanged'))) {
    return { unchanged: true, written: 0, reported_removed: 0, not_ready: 0, delta: false };
  }

  const rawTranslations = truthy(payload.get('translations')) ? payload.get('translations') : new Map();
  // Plural keys come in their own object; a malformed value for one key is ignored.
  const rawPlurals = payload.get('plurals');
  /** @type {Map<string, any>} */
  let rawPluralMap = new Map();
  if (rawPlurals instanceof Map) {
    rawPluralMap = new Map([...rawPlurals].filter(([k, v]) => typeof k === 'string' && v instanceof Map));
  }
  // Docusaurus' own theme.* labels (#666): never written in `skip`; in `missing` only where
  // this locale still lacks Docusaurus' translation (or holds what an earlier pull wrote).
  const filtered = fmt.filterTheme(
    config.dir,
    locale,
    config.sourceLocale,
    rawTranslations,
    rawPluralMap,
    config.theme,
    state.getThemeWritten(config.projectId, locale),
  );
  const translations = filtered.translations;
  let plurals = filtered.plurals;
  const skippedTheme = filtered.dropped;
  const isDelta = truthy(payload.get('delta'));
  const removed = isDelta && truthy(payload.get('removed')) ? payload.get('removed') : [];
  const notReady = isDelta && truthy(payload.get('not_ready')) ? payload.get('not_ready') : [];

  if (isDelta && removed.length) {
    // A delta's `removed` is NOT a confirmed deletion: report it, never delete on it.
    // Since key archiving, the usual reason is a key archived in Taia; same handling.
    eprint(
      `warning: ${locale}: delta reported ${removed.length} key(s) as removed ` +
        `or archived in Taia (${shown(removed)}); keeping them locally ` +
        `-- a delta never deletes.`,
    );
  }

  if (args.dryRun) {
    return {
      unchanged: false,
      written: translations.size + (fmt.supportsPlurals ? plurals.size : 0),
      reported_removed: removed.length,
      not_ready: notReady.length,
      delta: isDelta,
      skipped_theme: skippedTheme.length,
    };
  }

  if (plurals.size && !fmt.supportsPlurals) {
    eprint(
      `note: ${locale}: ${plurals.size} plural key(s) left out: format ` +
        `'${fmt.name}' does not write plurals yet`,
    );
    plurals = new Map();
  }

  // Plural keys the format refused to write: the warning names them and they are not counted
  // as written. The cursor still advances (holding it back would re-download everything and
  // overwrite hand edits); the warning says to run `pull --full`.
  let held = [];
  if (translations.size || plurals.size) {
    const refusedKeys = fmt.writeTranslations(config.dir, locale, translations, {
      includeTheme: true, // filterTheme already applied the `theme` setting
      approved: !args.preview,
      ...(fmt.supportsPlurals ? { plurals, language } : {}),
    });
    if (Array.isArray(refusedKeys)) held = refusedKeys;
  }

  if (args.preview) {
    // --preview never deletes anything, now or later, and never
    // advances the cursor a plain pull relies on.
    const written = sortedCp([
      ...[...translations].filter(([, v]) => typeof v === 'string' && v).map(([k]) => k),
      ...[...plurals].filter(([k, v]) => truthy(v) && !held.includes(k)).map(([k]) => k),
    ]);
    if (written.length) {
      let list = written.slice(0, PREVIEW_KEYS_SHOWN).map(pyRepr).join(', ');
      const more = written.length - PREVIEW_KEYS_SHOWN;
      if (more > 0) list += ` and ${more} more (\`git diff\` on the file shows them all)`;
      eprint(
        `warning: ${locale}: --preview wrote ${written.length} key(s) at every ` +
          `review status, approved or not: ${list}. A later pull will not ` +
          `remove them; discard this checkout or revert the file before ` +
          `publishing.` +
          (written.some((k) => filtered.texts.has(k))
            ? ' Theme keys it wrote will not be updated by later pulls in this checkout.'
            : ''),
      );
    }
  } else {
    if (translationVersion !== null) state.setCursor(config.projectId, locale, translationVersion);
    // What this pull put into theme keys, so a later pull still updates them (#666).
    const texts = new Map([...filtered.texts].filter(([k]) => !held.includes(k)));
    state.setThemeWritten(config.projectId, locale, texts);
    if (translationVersion !== null || texts.size) state.save();
  }

  return {
    unchanged: false,
    written: translations.size + plurals.size - held.filter((k) => plurals.has(k)).length,
    reported_removed: removed.length,
    not_ready: notReady.length,
    delta: isDelta,
    skipped_theme: skippedTheme.length,
  };
}

function printReports(reports, asJson) {
  if (asJson) {
    print(dumps(reports));
    return;
  }
  for (const [locale, report] of reports) {
    if ('error' in report) {
      print(`${locale}: error: ${report.error}`);
      continue;
    }
    if (report.unchanged) {
      print(`${locale}: unchanged${countsSuffix(report)}`);
      continue;
    }
    let line =
      `${locale}: written=${report.written} ` +
      `reported_removed=${report.reported_removed} not_ready=${report.not_ready}`;
    if (report.skipped_theme) line += ` skipped_theme=${report.skipped_theme}`;
    print(line + countsSuffix(report));
  }
}

function countsSuffix(report) {
  if (report.awaiting_approval == null || report.untranslated == null) return '';
  return ` awaiting_approval=${report.awaiting_approval} untranslated=${report.untranslated}`;
}
