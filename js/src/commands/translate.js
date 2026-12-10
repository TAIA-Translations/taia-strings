// `taia-strings translate`: machine-translate everything still pending (port of
// taia_strings/commands/translate.py).
//
// The middle step of push -> translate -> approve -> pull. It spends the customer's credits,
// so the report leads with what was done and what it cost, and anything the server could not
// do is printed, not hidden in a count.
//
// With known locales it makes one request per language. A request that outlives the proxy's
// 300s limit is answered 504 while the server keeps working, and a blind retry of one big
// request could pay for the same strings twice; one language per request keeps each call
// short and a retry small.

import { TaiaClient, isPlanLimit } from '../api.js';
import { ApiError } from '../errors.js';
import { serverEngine } from '../engines.js';
import { eprint, print } from '../io.js';
import { dumps } from '../pyjson.js';
import { pyStr, sortedCp, truthy } from '../pyutil.js';

/**
 * @param {object} args parsed arguments
 * @param {import('../config.js').Config} config
 */
export async function run(args, config) {
  const locales = args.locale && args.locale.length ? args.locale : config.locales;
  // Docusaurus locale dir -> Taia language, same mapping push/pull use.
  // Order kept, duplicates dropped (pt-BR and pt-PT can both mean "pt").
  const languages = [
    ...new Set(locales.map((loc) => (config.localeMap.has(loc) ? config.localeMap.get(loc) : loc))),
  ];

  if (!languages.length) {
    eprint(
      'warning: no locales given, so every language of the project goes in one ' +
        "request; with many languages that can outlast the proxy's 5 minute limit. " +
        'Pass --locale or set `locales` in taia-strings.toml.',
    );
  }

  const engine = serverEngine(args.engine ?? null); // refuses an unknown level before any request
  const client = new TaiaClient(config.baseUrl, config.apiKey);
  const calls = languages.length ? languages.map((lang) => [lang]) : [null];

  const total = new Map([
    ['translated', new Map()],
    ['unusable', new Map()],
    ['failed', new Map()],
    ['credits_deducted', 0],
    ['credits_refunded', 0],
    ['translation_version', null],
  ]);
  const errors = [];
  let gotReport = false;
  for (const call of calls) {
    let result;
    try {
      result = await client.translate(config.projectId, call, engine);
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      // The server answers 402 (out of credits) and 500 (engine down) with a body that
      // still says what was charged and refunded. Show it.
      const p = e.payload;
      if (!truthy(p) || !(p.has('failed') || p.has('credits_deducted'))) {
        errors.push(e.message);
        eprint(`error: ${e.message}`);
        if (truthy(p) && truthy(p.get('message')) && !isPlanLimit(p)) {
          eprint(`  ${pyStr(p.get('message'))}`);
        }
        if (p === null) {
          eprint(
            '  The server may still be translating. Wait a few minutes ' +
              'before running translate again, or strings can be charged twice.',
          );
        }
        if (e.status !== null && e.status >= 400 && e.status < 500 && e.status !== 402) {
          break; // auth or request problem: the next language would fail the same way
        }
        continue;
      }
      errors.push(e.message);
      eprint(`error: ${e.message}`);
      result = new Map(p);
    }
    merge(total, result);
    gotReport = true;
  }

  if (languages.length) {
    const seen = total.get('translated').size + total.get('unusable').size + total.get('failed').size;
    if (!seen && !errors.length) {
      eprint(
        `warning: nothing came back for ${languages.join(', ')}: either nothing was ` +
          'pending, or the project has no job for that language code ' +
          '(check `locale_map`)',
      );
    }
  }

  printReport(total, args.json, gotReport);

  if (errors.length || total.get('failed').size) {
    const n = total.get('failed').size;
    throw new ApiError(n ? `${n} language(s) failed` : 'translate failed');
  }
  return 0;
}

function merge(total, result) {
  for (const field of ['translated', 'unusable', 'failed']) {
    const v = result.get(field);
    if (v instanceof Map) for (const [k, x] of v) total.get(field).set(k, x);
  }
  total.set('credits_deducted', total.get('credits_deducted') + number(result.get('credits_deducted') || 0));
  total.set('credits_refunded', total.get('credits_refunded') + number(result.get('credits_refunded') || 0));
  const version = result.get('translation_version');
  if (version !== null && version !== undefined) {
    total.set('translation_version', Math.max(number(version), total.get('translation_version') || 0));
  }
}

// The server sends these as integers. Anything else (a float, which pyjson keeps as a raw
// object, or a string) must never be concatenated into the money line: it is a bug, exit 4.
function number(v) {
  if (typeof v === 'boolean') return Number(v);
  if (typeof v !== 'number') throw new TypeError('expected a number in the translate report');
  return v;
}

function printReport(result, asJson, showCredits) {
  if (asJson) {
    let out = result;
    if (!showCredits) {
      // No call returned a report: what was charged is unknown, not zero.
      out = new Map(result);
      out.set('credits_deducted', null);
      out.set('credits_refunded', null);
    }
    print(dumps(out));
    return;
  }
  const translated = result.get('translated');
  const unusable = result.get('unusable');
  const failed = result.get('failed');
  if (translated.size) {
    for (const language of sortedCp(translated.keys())) {
      print(`${language}: translated ${pyStr(translated.get(language))}`);
    }
  } else {
    print('Nothing was translated.');
  }
  if (showCredits) {
    print(`credits: ${pyStr(result.get('credits_deducted'))} charged, ${pyStr(result.get('credits_refunded'))} refunded`);
  }
  if (result.get('translation_version') !== null) {
    print(`translation_version=${pyStr(result.get('translation_version'))}`);
  }
  for (const language of sortedCp(unusable.keys())) {
    eprint(
      `  unusable: ${language}: ${pyStr(unusable.get(language))} string(s) came back empty; ` +
        'refunded, still untranslated, run translate again',
    );
  }
  for (const language of sortedCp(failed.keys())) {
    const reason = failed.get(language);
    eprint(
      reason === 'already_running'
        ? `  failed: ${language}: already_running; another translate is still running for it, wait for it to finish (nothing charged)`
        : `  failed: ${language}: ${pyStr(reason)}; nothing stored, safe to retry`,
    );
  }
}
