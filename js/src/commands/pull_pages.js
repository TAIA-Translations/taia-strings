// `taia-strings pull` for the `markdown-pages` format (port of
// taia_strings/commands/pull_pages.py, taia-ops #683). A page is written only when Taia says
// every one of its strings is approved; `--complete-locales-only` holds a whole locale back
// until all its pages are, and exits 3 so CI can refuse to publish it.

import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

import { TaiaClient } from '../api.js';
import { ApiError, ConfigError, SkippedError } from '../errors.js';
import { eprint, print } from '../io.js';
import { dumps } from '../pyjson.js';
import { RuntimeError } from '../formats/code_json.js';
import { decodeUtf8, encodeUtf8, excName, excText, isFile, isOsError, joinPath, sortedCp } from '../pyutil.js';

const PAGES_SHOWN = 10;

export async function run(args, config, fmt) {
  if (args.preview) {
    throw new ConfigError(
      '--preview is not available for markdown-pages: a page is only ever built ' +
        'from approved strings',
    );
  }
  const locales = args.locale && args.locale.length ? args.locale : config.locales;
  if (!locales.length) {
    throw new ConfigError('No locales to pull: pass --locale or set `locales` in taia-strings.toml');
  }
  for (const locale of locales) fmt.pages.checkLocale(locale);
  fmt.pages.checkLayout(config.dir, locales);
  const pages = fmt.pages.pages(config.dir);
  fmt.pages.warnUnusable();
  if (!pages.length) {
    throw new ConfigError(
      `No Markdown pages found under ${fmt.pages.sourceDir(config.dir)}; check --dir and --path`,
    );
  }

  const client = new TaiaClient(config.baseUrl, config.apiKey);
  const reports = new Map();
  let hadError = false;
  for (const locale of locales) {
    const language = config.localeMap.has(locale) ? config.localeMap.get(locale) : locale;
    try {
      reports.set(locale, await pullLocale(client, config, fmt, pages, locale, language, args));
    } catch (e) {
      if (e instanceof ApiError) {
        reports.set(locale, { error: e.message });
      } else if (isOsError(e) || e instanceof RuntimeError) {
        // RuntimeError: a symbolic link loop under the output folder.
        reports.set(locale, { error: `${excName(e)}: ${excText(e)}` });
      } else {
        throw e;
      }
      hadError = true;
    }
  }

  printReports(reports, args.json);
  const all = [...reports.values()];
  if (hadError) throw new ApiError(`${all.filter((r) => 'error' in r).length} locale(s) failed`);
  if (all.some((r) => r.refused && r.refused.length)) {
    throw new ConfigError(
      'some pages were not written because their path leads outside the output folder (a symbolic link?)',
    );
  }
  const held = [...reports].filter(([, r]) => r.held_back).map(([loc]) => loc);
  if (held.length) {
    throw new SkippedError(
      `${held.length} locale(s) not written because some of their pages are not complete ` +
        `(${held.join(', ')})`,
    );
  }
  return 0;
}

async function pullLocale(client, config, fmt, pages, locale, language, args) {
  const built = new Map();
  const incomplete = new Map();
  for (const page of pages) {
    const resp = await fmt.pages.build(client, config.projectId, page, language);
    const content = resp.get('content');
    if (resp.get('complete') === true && typeof content === 'string') {
      built.set(page.rel, content);
    } else {
      const missing = resp.get('missing');
      incomplete.set(page.rel, Array.isArray(missing) ? missing : []);
    }
  }

  const heldBack = Boolean(config.completeLocalesOnly && incomplete.size);
  const outDir = fmt.pages.outputDir(config.dir, locale);
  let written = 0;
  let unchanged = 0;
  const refused = [];
  if (!heldBack) {
    // Every target is resolved before the first write (a link loop fails the locale first).
    const targets = new Map([...built.keys()].map((rel) => [rel, fmt.pages.safeOutput(config.dir, locale, rel)]));
    for (const [rel, content] of built) {
      const target = targets.get(rel);
      if (target === null) {
        refused.push(rel);
        continue;
      }
      if (isFile(target) && readText(target) === content) {
        unchanged += 1;
        continue;
      }
      written += 1;
      if (!args.dryRun) {
        fs.mkdirSync(path.dirname(target), { recursive: true });
        // Through a temporary file, so an interrupted pull never leaves half a page.
        // A new, randomly named file opened exclusively ('wx': O_EXCL), so a link planted
        // where a fixed temp name would be cannot redirect the write.
        const mode = pageMode(target);
        const tmp = path.join(
          path.dirname(target), `.${path.basename(target)}.${crypto.randomBytes(6).toString('hex')}.tmp`,
        );
        try {
          fs.writeFileSync(tmp, encodeUtf8(content), { flag: 'wx', mode });
          // The exact mode, as Python's fchmod sets it (the create above is masked by umask).
          fs.chmodSync(tmp, mode);
          fs.renameSync(tmp, target);
        } catch (e) {
          fs.rmSync(tmp, { force: true });
          throw e;
        }
      }
    }
  }

  const outdated = sortedCp([...incomplete.keys()].filter((rel) => isFile(joinPath(outDir, rel))));
  const reasons = new Map();
  for (const ms of incomplete.values()) {
    for (const m of ms) {
      if (!(m instanceof Map)) continue;
      const reason = typeof m.get('reason') === 'string' ? m.get('reason') : 'unknown';
      reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
    }
  }
  return {
    pages: pages.length,
    complete: built.size,
    incomplete: incomplete.size,
    written,
    unchanged,
    held_back: heldBack,
    incomplete_pages: sortedCp([...incomplete.keys()]),
    missing_strings: new Map(sortedCp([...reasons.keys()]).map((k) => [k, reasons.get(k)])),
    outdated,
    refused: sortedCp(refused),
    dry_run: Boolean(args.dryRun),
  };
}

/** The existing page's permissions, or 0666 less the umask (see pull_pages.py). */
function pageMode(target) {
  try {
    const st = fs.lstatSync(target);
    if (st.isFile()) return st.mode & 0o7777;
  } catch (e) {
    if (e.code !== 'ENOENT') throw e;
  }
  return 0o666 & ~process.umask();
}

/** open(encoding="utf-8", newline="").read(), or null when it cannot be read. */
function readText(p) {
  try {
    return decodeUtf8(fs.readFileSync(p));
  } catch {
    return null;
  }
}

function shown(items) {
  let text = items.slice(0, PAGES_SHOWN).join(', ');
  if (items.length > PAGES_SHOWN) text += ` and ${items.length - PAGES_SHOWN} more`;
  return text;
}

function printReports(reports, asJson) {
  if (asJson) {
    print(dumps(reports));
    return;
  }
  for (const [locale, r] of reports) {
    if ('error' in r) {
      print(`${locale}: error: ${r.error}`);
      continue;
    }
    const verb = r.dry_run ? 'would write' : 'written';
    print(
      `${locale}: pages=${r.pages} complete=${r.complete} ` +
        `incomplete=${r.incomplete} ${verb}=${r.written} unchanged=${r.unchanged}`,
    );
    if (r.incomplete) {
      const why = [...r.missing_strings].map(([reason, n]) => `${n} ${reason.replaceAll('_', ' ')}`).join(', ');
      eprint(`  not complete: ${shown(r.incomplete_pages)}` + (why ? ` (strings: ${why})` : ''));
    }
    if (r.held_back) {
      eprint(
        `  nothing written for ${locale}: ${r.incomplete} of ${r.pages} page(s) ` +
          'are not complete and complete_locales_only is set',
      );
    }
    if (r.refused.length) {
      eprint(
        `  error: ${r.refused.length} page(s) not written because their path leads ` +
          `outside ${locale}'s output folder: ${shown(r.refused)}`,
      );
    }
    if (r.outdated.length) {
      eprint(
        `  warning: ${r.outdated.length} page(s) keep an older translation that is no ` +
          'longer complete (the page changed, or one of its strings was reopened or ' +
          `removed): ${shown(r.outdated)}`,
      );
    }
  }
}
