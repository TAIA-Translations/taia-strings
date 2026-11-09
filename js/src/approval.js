// Approval counts for `pull` and `status`, read from `GET .../summary`
// (port of taia_strings/approval.py).
//
// `pull` writes only approved strings, so a language whose strings are translated but not
// yet approved reports `written=0` and says nothing else. The summary route knows how many
// strings wait for a reviewer; this module reads it, once per run, and never lets a failure
// change what the command does or returns.

import { ApiError } from './errors.js';
import { eprint } from './io.js';
import { isPyInt } from './pyutil.js';

// A count: a non-negative integer. Anything else (string, boolean, float, negative) is unknown.
const toInt = (v) => {
  if (!isPyInt(v)) return null;
  const n = typeof v === 'object' ? Number(v.text) : Number(v);
  return n >= 0 ? n : null;
};

/**
 * The summary's `languages` list, or null when it cannot be read. One stderr line says
 * why, in text mode only. Never throws.
 */
export async function fetchLanguages(client, projectId, asJson) {
  try {
    const payload = await client.summary(projectId);
    const languages = payload instanceof Map ? payload.get('languages') : undefined;
    if (!Array.isArray(languages)) throw new SummaryShapeError('unexpected response shape');
    return languages.filter((entry) => entry instanceof Map);
  } catch (e) {
    let reason;
    if (e instanceof ApiError) reason = e.status !== null && e.status !== undefined ? `HTTP ${e.status}` : e.message;
    else if (e instanceof SummaryShapeError) reason = e.message;
    else reason = e?.constructor?.name ?? 'Error';
    if (!asJson) eprint(`note: could not read approval counts from Taia (${reason})`);
    return null;
  }
}

class SummaryShapeError extends Error {}

/**
 * awaiting_approval (draft + in_review) and untranslated for one Taia language. The match
 * ignores case. No entry, or an entry whose counts are not integers, means unknown (null).
 */
export function countsFor(languages, language) {
  if (languages === null) return null;
  const wanted = String(language).toLowerCase();
  for (const entry of languages) {
    const name = entry.get('language');
    if (typeof name !== 'string' || name.toLowerCase() !== wanted) continue;
    const draft = toInt(entry.get('draft'));
    const inReview = toInt(entry.get('in_review'));
    const untranslated = toInt(entry.get('untranslated'));
    if (draft === null || inReview === null || untranslated === null) return null;
    return { awaiting_approval: draft + inReview, untranslated };
  }
  return null;
}

/** Counts per locale from ONE summary call; every value null when unknown. */
export async function readCounts(client, projectId, locales, localeMap, asJson) {
  const languages = await fetchLanguages(client, projectId, asJson);
  const out = new Map();
  for (const locale of locales) {
    const language = localeMap.has(locale) ? localeMap.get(locale) : locale;
    out.set(locale, countsFor(languages, language));
  }
  return out;
}

/** The one-line text-mode note, or null when nothing waits for approval. */
export function approvalNote(counts) {
  const waiting = [...counts].filter(([, c]) => c !== null && c.awaiting_approval > 0);
  if (!waiting.length) return null;
  const total = waiting.reduce((sum, [, c]) => sum + c.awaiting_approval, 0);
  const detail = waiting.map(([locale, c]) => `${locale} ${c.awaiting_approval}`).join(', ');
  return (
    `note: ${total} string(s) are translated but not approved yet (${detail}). ` +
    'Approve them in Taia; a plain pull writes only approved strings.'
  );
}
