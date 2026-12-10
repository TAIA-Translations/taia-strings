// AI levels for `translate --engine`, and the server ids they stand for (port of
// taia_strings/engines.py).
//
// Users pick a level (standard, advanced, premium). The server's own ids name the AI model
// behind a level, which users never see. The server's legacy `advanced` id bills the Premium
// rate, so the levels map to explicit ids here instead of passing through. `basic` is a hidden
// synonym for `standard`: earlier docs and pipelines used it.

import { UsageError } from './errors.js';

export const TIER_TO_SERVER_ID = new Map([
  ['standard', 'basic'],
  ['advanced', 'claude-sonnet'],
  ['premium', 'claude-opus'],
]);

/** The server id for a user-facing level; null (send no engine) when not given. */
export function serverEngine(value) {
  if (value === null || value === undefined) return null;
  const lower = value.toLowerCase();
  const tier = lower === 'basic' ? 'standard' : lower;
  if (!TIER_TO_SERVER_ID.has(tier)) {
    throw new UsageError(`Unknown engine '${value}'. Use standard, advanced or premium.`);
  }
  return TIER_TO_SERVER_ID.get(tier);
}
