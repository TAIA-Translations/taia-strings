// `taia-strings push`: send the source-locale file to the Strings API
// (port of taia_strings/commands/push.py).
//
// Reads the source locale only. The server decides what is new versus already
// present (upsert by key per job); this command's own job is chunking,
// aggregating the per-chunk responses, and turning "the server skipped
// something" into the exit-3 contract.

import { TaiaClient } from '../api.js';
import { ApiError, ArchiveBlockedError, ConfigError, SkippedError } from '../errors.js';
import { eprint, print } from '../io.js';
import { dumps } from '../pyjson.js';
import { StateStore } from '../state.js';
import { pyRepr, pyStr, sortedCp, truthy } from '../pyutil.js';

export const MAX_CHUNK_SIZE = 1000;
// `push` lists this many missing keys and counts the rest.
const MISSING_KEYS_SHOWN = 10;
const ARCHIVE_REASON = 'removed_from_source';
// Safety cap for --archive-missing: refuse when the keys to archive are more than this
// fraction of the project's active keys AND more than the minimum. A wrong --dir,
// source_locale or folder layout makes every key look like it left the files.
const ARCHIVE_CAP_FRACTION = 0.5;
const ARCHIVE_CAP_MIN_KEYS = 20;

/** `active` null (project size unknown) fails closed: only the minimum applies. */
function exceedsArchiveCap(missing, active) {
  if (missing <= ARCHIVE_CAP_MIN_KEYS) return false;
  return active === null || missing > active * ARCHIVE_CAP_FRACTION;
}

/**
 * @param {import('../formats/code_json.js').SourceEntry} entry
 * @param {string} format the config's format name, sent on every key (#937)
 */
function entryToSegment(entry, format) {
  // `format` goes on every key, `po` included: the server keeps a key's marker until a later
  // push replaces it and matches keys by name alone, so a PO push that sent nothing would
  // leave another format's marker in place. Only some non-PO formats let a single-number
  // plural form drop its count (taia-cat COUNT_OPTIONAL_FORMATS); PO stays strict because
  // `ngettext(...) % n` raises on an unused argument.
  const segment = { key: entry.key, format };
  if (entry.forms && Object.keys(entry.forms).length) {
    // A plural key sends its forms and no source_text (the server's contract).
    segment.forms = { ...entry.forms };
  } else {
    segment.source_text = entry.sourceText;
  }
  if (truthy(entry.context)) segment.context = entry.context;
  if (truthy(entry.maxLength)) segment.max_length = entry.maxLength;
  return segment;
}

function chunks(items, size) {
  const out = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}

function plural(n, one, many) {
  return n === 1 ? one : many;
}

/** @returns {{supported: boolean, checked: boolean, missing: string[], leftOutTheme: string[], archived: number, alreadyArchived: number, notFound: string[], active: number | null, blocked: boolean, unexpected: string[]}} */
function newMissingKeys(supported, checked = true) {
  return {
    supported,
    checked,
    missing: [],
    leftOutTheme: [],
    archived: 0,
    alreadyArchived: 0,
    notFound: [],
    // Active keys in Taia before this push (the cap compares against it); null if unreadable.
    active: null,
    blocked: false,
    // Keys the server says it archived that this run did not ask for.
    unexpected: [],
  };
}

class UntrustedListing extends Error {
  constructor(absent) {
    super(`${absent} key(s) just pushed are not in the key list`);
    this.absent = absent;
  }
}

class PartialArchive extends Error {
  constructor(archived, error, unexpected) {
    super(error.message);
    this.archived = archived;
    this.error = error;
    this.unexpected = unexpected;
  }
}

/**
 * @param {object} args parsed arguments
 * @param {import('../config.js').Config} config
 * @param {import('../formats/index.js').Format} fmt
 */
export async function run(args, config, fmt) {
  if (args.chunkSize < 1) {
    throw new ConfigError(`--chunk-size must be at least 1 (got ${args.chunkSize})`);
  }

  const sourceLocale = args.sourceLocale || config.sourceLocale;
  // A typo'd --dir, a moved i18n/, or a wrong --source-locale must not be allowed to
  // silently push nothing: zero HTTP requests and exit 0 is the exact CI failure the
  // exit-code contract exists to prevent.
  const sourcePath = fmt.pathForLocale(config.dir, sourceLocale);
  if (fmt.pages) {
    // The layout first: `path = "."` must not walk the whole --dir (node_modules) first.
    fmt.pages.checkLayout(config.dir);
    // Said before "not found": a docs folder whose only pages were left out must say why.
    fmt.pages.pages(config.dir);
    fmt.pages.warnUnusable();
  }
  if (!fmt.hasSource(config.dir, sourceLocale)) {
    throw new ConfigError(
      `Source locale file not found: ${sourcePath} ` +
        `(checked --source-locale '${sourceLocale}' under --dir '${config.dir}')`,
    );
  }
  const client = new TaiaClient(config.baseUrl, config.apiKey);
  const state = fmt.themeAware ? new StateStore(config.dir) : null;
  // Pages are cut into strings by Taia (read-only), so even a dry run asks it.
  const scan = fmt.pages
    ? await fmt.pages.scan(client, config.projectId, config.dir)
    : fmt.themeAware
      ? fmt.scanSource(config.dir, sourceLocale, false, {
          theme: config.theme,
          targets: config.locales,
          written: (loc) => state.getThemeWritten(config.projectId, loc),
        })
      : fmt.scanSource(config.dir, sourceLocale, config.theme === 'all');
  const entries = scan.entries;
  if (config.theme === 'missing' && fmt.themeAware) {
    if (scan.sentTheme || scan.skippedTheme.length) {
      // stderr, so `--json` output stays one object on stdout.
      eprint(
        `note: theme.* keys: sent ${scan.sentTheme} that Docusaurus leaves ` +
          `untranslated in at least one language, left out ${scan.skippedTheme.length} ` +
          `it already translates. (set theme = "skip" in taia-strings.toml to send none)`,
      );
    }
  } else if (scan.skippedTheme.length) {
    eprint(
      `note: left out ${scan.skippedTheme.length} theme.* key(s): Docusaurus ` +
        `translates those itself. Pass --include-theme (or set include_theme = ` +
        `true in taia-strings.toml) to send them.`,
    );
  }
  if (!entries.length) {
    const hint = scan.skippedTheme.length
      ? ` (the ${scan.skippedTheme.length} theme.* key(s) in it were left out; see --include-theme)`
      : '';
    throw new ConfigError(
      `${sourcePath} exists but has no translatable entries${hint}; check --source-locale and --dir`,
    );
  }
  const chunkSize = Math.min(args.chunkSize, MAX_CHUNK_SIZE);
  const chunked = chunks(entries, chunkSize);

  const localKeys = new Set(entries.map((e) => e.key));
  // Keys the format left out on purpose (xcstrings: stale) but which are still in the files.
  const keepKeys = new Set(scan.skippedKeys ?? []);
  const leftOutTheme = new Set(scan.skippedTheme);

  if (args.dryRun) {
    // No mutating call at all. Only when archiving was asked for does a dry run make
    // one read-only GET, to say what --archive-missing would archive.
    let foundDry = [[], 0];
    let supported = true;
    if (config.archiveMissing) {
      foundDry = await findMissing(client, config.projectId, localKeys, false, keepKeys, fmt.ownsKey);
      supported = foundDry !== null;
    }
    const [missing, active] = foundDry ?? [[], 0];
    reportDryRun(entries, chunked, missing, leftOutTheme, {
      wouldArchive: config.archiveMissing && supported,
      supported,
      blocked:
        config.archiveMissing && supported && !args.forceArchive && exceedsArchiveCap(missing.length, active),
      active,
      asJson: args.json,
    });
    return 0;
  }

  let activeBefore = null;
  if (config.archiveMissing && !args.forceArchive) {
    // Only the cap needs the size, and --force-archive skips the cap.
    activeBefore = await activeBeforePush(client, config.projectId, fmt.ownsKey);
  }

  let created = 0;
  let updated = 0;
  const skipped = [];
  let translationVersion = null;
  const resentPlain = [];
  // Only Docusaurus' pipe-joined plurals can go back as the plain strings they were.
  const pluralKeys = new Set(
    (fmt.themeAware ? entries : []).filter((e) => e.forms && Object.keys(e.forms).length).map((e) => e.key));
  for (const [index, chunk] of chunked.entries()) {
    const payload = chunk.map((e) => entryToSegment(e, fmt.name));
    let resp;
    try {
      resp = await client.pushBatch(config.projectId, payload);
    } catch (e) {
      if (e instanceof ApiError) {
        // Whatever chunk(s) before this one already landed must not vanish from the
        // operator's view just because a later chunk blew up.
        eprint(
          `push failed on chunk ${index + 1}/${chunked.length}: ${created} created, ` +
            `${updated} updated, ${skipped.length} skipped before the failure`,
        );
        report(created, updated, skipped, translationVersion, { asJson: args.json });
      }
      throw e;
    }
    created += resp.has('created') ? resp.get('created') : 0;
    updated += resp.has('updated') ? resp.get('updated') : 0;
    // A key Taia holds as a single string cannot become a plural: the server skips it per
    // item. Send those as the plain strings they always were in a follow-up request, and
    // do not count them as skipped.
    const chunkSkipped = resp.has('skipped') ? resp.get('skipped') : [];
    const rejected = chunkSkipped.filter(
      (item) => item instanceof Map && pluralKeys.has(item.get('key')) && String(item.get('reason')).includes('this key is singular'),
    );
    skipped.push(...chunkSkipped.filter((i) => !rejected.includes(i)));
    translationVersion = resp.has('translation_version') ? resp.get('translation_version') : translationVersion;
    if (rejected.length) {
      const names = [...new Set(rejected.map((item) => item.get('key')))];
      const plain = chunk
        .filter((e) => names.includes(e.key) && e.forms && Object.keys(e.forms).length)
        .map((e) => ({ ...e, sourceText: Object.values(e.forms).join('|'), forms: null }));
      let again;
      try {
        again = await client.pushBatch(config.projectId, plain.map((e) => entryToSegment(e, fmt.name)));
      } catch (e) {
        if (e instanceof ApiError) {
          eprint(`push failed re-sending ${plain.length} plural key(s) as plain strings`);
          report(created, updated, skipped, translationVersion, { asJson: args.json });
        }
        throw e;
      }
      created += again.has('created') ? again.get('created') : 0;
      updated += again.has('updated') ? again.get('updated') : 0;
      const againSkipped = again.has('skipped') ? again.get('skipped') : [];
      skipped.push(...againSkipped);
      translationVersion = again.has('translation_version') ? again.get('translation_version') : translationVersion;
      // A key the server skipped on the re-send too was not sent: its `skipped:` line says so.
      const notSent = new Set(againSkipped.filter((i) => i instanceof Map).map((i) => i.get('key')));
      for (const n of names) if (!notSent.has(n) && !resentPlain.includes(n)) resentPlain.push(n);
    }
  }

  if (resentPlain.length) {
    const shown = resentPlain.slice(0, MISSING_KEYS_SHOWN).map(pyRepr).join(', ');
    const more = resentPlain.length - MISSING_KEYS_SHOWN;
    eprint(
      `note: ${resentPlain.length} key(s) are plurals in your files but single strings in ` +
        `Taia, which cannot convert them: ${shown}` +
        (more > 0 ? ` and ${more} more` : '') +
        '. They were sent as plain strings and stay single strings; to translate them ' +
        'form by form, push them under a new key.',
    );
  }

  // The upload ran to the end without an API failure. Only a *clean* upload is a
  // complete picture of the source: if the server skipped entries, this run neither
  // checks for departed keys nor archives anything.
  const archive = newMissingKeys(true, skipped.length === 0);
  if (skipped.length) {
    eprint(
      'note: not checking for keys that left your files, because the server ' +
        'skipped some entries; nothing was archived.',
    );
  } else {
    let found;
    try {
      found = await findMissing(client, config.projectId, localKeys, true, keepKeys, fmt.ownsKey);
    } catch (e) {
      if (e instanceof UntrustedListing) {
        found = null;
        archive.checked = false;
        eprint(
          `warning: Taia's key list does not contain ${e.absent} key(s) this push ` +
            `just sent, so it cannot be compared with your files; nothing was archived.`,
        );
        if (config.archiveMissing) {
          report(created, updated, skipped, translationVersion, {
            archive,
            requested: true,
            asJson: args.json,
          });
          throw new ApiError('key list from Taia is inconsistent with the push');
        }
      } else if (e instanceof ApiError) {
        if (config.archiveMissing) {
          archive.checked = false;
          report(created, updated, skipped, translationVersion, {
            archive,
            requested: true,
            asJson: args.json,
          });
          eprint('push succeeded, but listing the keys in Taia failed');
          throw e;
        }
        // Not asked to archive: a failing read-only check must not fail a push that worked.
        eprint(
          'note: could not list the keys in Taia, so the check for keys that left ' +
            'your files was skipped.',
        );
        found = null;
        archive.checked = false;
      } else {
        throw e;
      }
    }
    if (found === null) {
      if (archive.checked) archive.supported = false; // not a failed check: the server has no /keys
    } else {
      archive.missing = found[0];
      archive.active = activeBefore;
      archive.leftOutTheme = sortedCp(archive.missing.filter((k) => leftOutTheme.has(k)));
    }
  }

  if (config.archiveMissing && archive.missing.length) {
    if (!args.forceArchive && exceedsArchiveCap(archive.missing.length, archive.active)) {
      archive.blocked = true;
      report(created, updated, skipped, translationVersion, { archive, requested: true, asJson: args.json });
      throw new ArchiveBlockedError(
        blockedMessage(archive.missing.length, archive.active, archive.leftOutTheme.length),
      );
    }
    let version;
    try {
      [archive.archived, archive.alreadyArchived, archive.notFound, version, archive.unexpected] =
        await archiveKeys(client, config.projectId, archive.missing);
    } catch (e) {
      if (e instanceof PartialArchive) {
        archive.archived = e.archived;
        archive.unexpected = e.unexpected;
        report(created, updated, skipped, translationVersion, { archive, requested: true, asJson: args.json });
        eprint(`archiving failed after ${e.archived} of ${archive.missing.length} key(s)`);
        throw e.error;
      }
      throw e;
    }
    if (version !== null) translationVersion = version;
  }

  report(created, updated, skipped, translationVersion, {
    archive,
    requested: config.archiveMissing,
    asJson: args.json,
  });

  if (skipped.length && !args.allowSkipped) {
    throw new SkippedError(`${skipped.length} ${plural(skipped.length, 'entry', 'entries')} skipped by the server`);
  }
  return 0;
}

function blockedMessage(missing, active, themeMissing = 0) {
  const what =
    active !== null
      ? `${missing} of ${active} active keys in Taia: that is more than half of the project`
      : `${missing} keys in Taia: the project's size could not be read to check whether that is most of it`;
  return (
    `refusing to archive ${what}. This usually means --dir, --source-locale or the ` +
    `locale folder ` +
    `points at the wrong place, not that most strings were removed. Nothing was archived ` +
    `(the upload itself went through).\n` +
    `Check the list with a plain \`push\` (without --archive-missing). If you do want these ` +
    `keys archived, run again with --force-archive.` +
    (themeMissing ? `\n${themeNote(themeMissing)}` : '')
  );
}

/** @returns {Set<string>} */
function remoteKeys(resp) {
  if (!(resp instanceof Map)) throw new ApiError('GET /keys returned an unexpected body');
  const keys = new Set();
  const items = truthy(resp.get('keys')) ? resp.get('keys') : [];
  for (const item of items) {
    if (item instanceof Map && typeof item.get('key') === 'string' && !truthy(item.get('archived'))) {
      keys.add(item.get('key'));
    }
  }
  return keys;
}

/**
 * Active keys in Taia before this push added anything; null when unknown. The archive
 * cap needs this number: after the upload every local key is active too.
 */
async function activeBeforePush(client, projectId, owns = () => true) {
  try {
    // Only this format's keys (see findMissing).
    return [...remoteKeys(await client.listKeys(projectId, 'active'))].filter((k) => owns(k)).length;
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    // A server without /keys is reported by the listing after the upload. A failing
    // read is not: without this number the cap fails closed.
    if (e.status !== 404) {
      eprint(
        "note: could not read the project's key count before the upload; " +
          `--archive-missing will refuse more than ${ARCHIVE_CAP_MIN_KEYS} keys unless --force-archive is given.`,
      );
    }
    return null;
  }
}

/**
 * Active keys in Taia that `localKeys` lacks: [missing keys, number of active keys].
 * `keep` are keys push left out on purpose (stale) but which are still in the files: never
 * candidates. `owns` says which of Taia's keys this format answers for: a push of a site's
 * interface strings never archives its pages' keys, and the other way round. null means the
 * server predates key archiving (404 on `/keys`). Any other API
 * failure propagates.
 *
 * @returns {Promise<[string[], number] | null>}
 */
async function findMissing(client, projectId, localKeys, pushed = true, keep = new Set(), owns = () => true) {
  let resp;
  try {
    resp = await client.listKeys(projectId, 'active');
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      eprint(
        'note: this Taia server does not support archiving keys yet; ' +
          'skipping the check for keys that left your files.',
      );
      return null;
    }
    throw e;
  }
  const remote = remoteKeys(resp);
  const absent = [...localKeys].filter((k) => !remote.has(k));
  if (absent.length && pushed) {
    // Push just upserted every one of these, and an upsert leaves a key active.
    // Finding some of them absent means the listing is not in the same key shape as
    // push, or is truncated, or is another project's.
    throw new UntrustedListing(absent.length);
  }
  return [
    sortedCp([...remote].filter((k) => !localKeys.has(k) && !keep.has(k) && owns(k))),
    [...remote].filter((k) => owns(k)).length,
  ];
}

/** A count from the server; anything else than an int falls back instead of crashing. */
function count(value, fallback) {
  return typeof value === 'number' && Number.isInteger(value) ? value : fallback;
}

/** @returns {Promise<[number, number, string[], any, string[]]>} */
async function archiveKeys(client, projectId, keys) {
  let archived = 0;
  const unexpected = [];
  let already = 0;
  const notFound = [];
  let version = null;
  for (const batch of chunks(keys, MAX_CHUNK_SIZE)) {
    let resp;
    try {
      resp = await client.archiveKeys(projectId, batch, ARCHIVE_REASON);
    } catch (e) {
      if (e instanceof ApiError) throw new PartialArchive(archived, e, unexpected);
      throw e;
    }
    if (!(resp instanceof Map)) {
      throw new PartialArchive(archived, new ApiError('POST /keys/archive returned an unexpected body'), unexpected);
    }
    archived += count(resp.get('archived'), batch.length);
    already += count(resp.get('already_archived'), 0);
    const nf = resp.get('not_found');
    if (Array.isArray(nf)) notFound.push(...nf.map(String));
    if (resp.has('translation_version')) version = resp.get('translation_version');
    // Newer servers name the keys they archived. Servers without the field (or with
    // something else in it) are simply not checked.
    const named = resp.get('archived_keys');
    if (Array.isArray(named)) {
      const asked = new Set(batch);
      unexpected.push(...sortedCp(new Set(named.filter((k) => typeof k === 'string' && !asked.has(k)))));
    }
  }
  return [archived, already, notFound, version, unexpected];
}

function missingLines(keys) {
  const lines = keys.slice(0, MISSING_KEYS_SHOWN).map((k) => `  ${k}`);
  if (keys.length > MISSING_KEYS_SHOWN) lines.push(`  and ${keys.length - MISSING_KEYS_SHOWN} more`);
  return lines;
}

function missingHeadline(n) {
  return n === 1 ? '1 key in Taia is no longer in your files.' : `${n} keys in Taia are no longer in your files.`;
}

function themeNote(n) {
  return (
    `${n} of them ${n === 1 ? 'is a' : 'are'} theme.* key${n === 1 ? '' : 's'} ` +
    `this push leaves out; pass --include-theme to keep ${n === 1 ? 'it' : 'them'} instead.`
  );
}

function reportDryRun(entries, chunked, missing, leftOutTheme, o) {
  const themeMissing = sortedCp(missing.filter((k) => leftOutTheme.has(k)));
  if (o.asJson) {
    const payload = { dry_run: true, entries: entries.length, chunks: chunked.length };
    if (o.wouldArchive || !o.supported) {
      payload.missing_keys = o.supported ? missing : null;
      payload.would_archive = missing.length;
      payload.archive_supported = o.supported;
      payload.archive_blocked = o.blocked;
      payload.active_keys = o.supported ? o.active : null;
    }
    print(dumps(payload));
    return;
  }
  print(`Would push ${entries.length} ${plural(entries.length, 'entry', 'entries')} in ${chunked.length} chunk(s).`);
  for (const entry of entries) print(`  ${entry.key}`);
  if (o.wouldArchive && missing.length && o.blocked) {
    print(
      `Would refuse to archive ${missing.length} of ${o.active} active keys: that is more ` +
        `than half of the project. Check --dir and --source-locale, or pass ` +
        `--force-archive if it is intended.`,
    );
    for (const line of missingLines(missing)) print(line);
    if (themeMissing.length) print(themeNote(themeMissing.length));
  } else if (o.wouldArchive && missing.length) {
    print(`Would archive ${missing.length} key(s) that are no longer in your files:`);
    for (const line of missingLines(missing)) print(line);
    if (themeMissing.length) print(themeNote(themeMissing.length));
  }
}

function report(created, updated, skipped, translationVersion, o) {
  const archive = o.archive ?? null;
  const requested = o.requested ?? false;
  if (archive !== null && archive.unexpected.length) {
    eprint(
      `warning: Taia says it archived ${archive.unexpected.length} key(s) this push did ` +
        `not ask for: ${archive.unexpected.slice(0, MISSING_KEYS_SHOWN).join(', ')}. Check them ` +
        `in Taia; a key that is in your files comes back on the next push.`,
    );
  }
  if (o.asJson) {
    const payload = { created, updated, skipped, translation_version: translationVersion };
    if (archive !== null) {
      payload.missing_keys = archive.checked && archive.supported ? archive.missing : null;
      payload.archived = archive.archived;
      payload.archive_supported = archive.supported;
      payload.archive_blocked = archive.blocked;
      const known = archive.checked && archive.supported && requested;
      payload.active_keys = known ? archive.active : null;
      payload.unexpected_archived_keys = archive.unexpected;
    }
    print(dumps(payload));
    return;
  }
  print(`created=${created} updated=${updated} skipped=${skipped.length}`);
  if (translationVersion !== null) print(`translation_version=${translationVersion}`);
  for (const entry of skipped) {
    const key = entry.has('key') ? entry.get('key') : null;
    const language = entry.has('language') ? entry.get('language') : null;
    const reason = entry.has('reason') ? entry.get('reason') : null;
    // The server can skip an entry before it ever gets a key at all.
    let where;
    if (key === null) where = '(entry with no key)';
    else if (truthy(language)) where = `${pyStr(key)} (${pyStr(language)})`;
    else where = pyStr(key);
    eprint(`  skipped: ${where}: ${pyStr(reason)}`);
  }
  if (archive !== null && (archive.missing.length || (requested && archive.supported && archive.checked))) {
    printMissing(archive, requested);
  }
}

function printMissing(archive, requested) {
  const n = archive.missing.length;
  if (!n) {
    print('archived=0');
    return;
  }
  if (archive.blocked) {
    print('archived=0');
    print(`${missingHeadline(n)} Nothing was archived.`);
  } else if (requested) {
    print(`archived=${archive.archived}`);
    if (archive.alreadyArchived) print(`already_archived=${archive.alreadyArchived}`);
    if (archive.notFound.length) {
      eprint(
        `warning: ${archive.notFound.length} key(s) were not found in Taia when ` +
          `archiving: ${archive.notFound.slice(0, MISSING_KEYS_SHOWN).join(', ')}`,
      );
    }
    print('Archived keys are kept in Taia and come back if they return to your files.');
  } else {
    print(`${missingHeadline(n)} Run push --archive-missing to archive them.`);
  }
  for (const line of missingLines(archive.missing)) print(line);
  if (archive.leftOutTheme.length) print(themeNote(archive.leftOutTheme.length));
}
