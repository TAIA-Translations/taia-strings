// Per-(project, locale) pull state, persisted at `<dir>/.taia-strings/state.json`
// (port of taia_strings/state.py; same schema, byte-identical file).
//
// Schema version 2, keyed by locale (the directory name), not by Taia language code:
//   {"version": 2, "projects": {"<project_id>": {"<locale>": {"cursor": 412}}}}
//
// `theme_written` (optional, #666) is, per Docusaurus `theme.*` key, the last text a pull wrote
// into that locale's file; see taia_strings/state.py.
//
// A bad file never crashes the run: "no cursors" is always a safe state, it just
// costs the next pull a full download.

import fs from 'node:fs';
import path from 'node:path';

import { eprint } from './io.js';
import { JSONDecodeError, dumps, loads, Raw } from './pyjson.js';
import { isFile, isOsError, joinPath, pyRepr, readTextUniversal } from './pyutil.js';

export const STATE_DIRNAME = '.taia-strings';
export const STATE_FILENAME = 'state.json';
export const SCHEMA_VERSION = 2;

/** `isinstance(x, int) and not isinstance(x, bool)` */
function isInt(v) {
  return typeof v === 'bigint' || (typeof v === 'number' && Number.isInteger(v)) || (v instanceof Raw && v.kind === 'int');
}

export class StateStore {
  /** @param {string} root the `--dir` */
  constructor(root) {
    this.root = root;
    this.stateDir = joinPath(root, STATE_DIRNAME);
    this.path = joinPath(root, STATE_DIRNAME, STATE_FILENAME);
    /** @type {Map<string, Map<string, {cursor: any}>>} */
    this._projects = this._load();
  }

  _load() {
    if (!isFile(this.path)) return new Map();
    let data;
    try {
      data = loads(readTextUniversal(this.path));
    } catch (e) {
      if (e instanceof JSONDecodeError || isOsError(e)) {
        eprint(
          `warning: could not read ${this.path}, starting with no state ` +
            `(the next pull will be a full download)`,
        );
        return new Map();
      }
      throw e;
    }

    const version = data instanceof Map ? (data.get('version') ?? null) : null;
    const is2 = version === SCHEMA_VERSION || (version instanceof Raw && Number(version.text) === SCHEMA_VERSION);
    if (!is2) {
      eprint(
        `warning: ${this.path} is version ${pyRepr(version)}, not ${SCHEMA_VERSION}; ` +
          `discarding it (the next pull will be a full download)`,
      );
      return new Map();
    }
    const projects = data.get('projects');
    if (!(projects instanceof Map)) return new Map();
    return this._sanitise(projects);
  }

  /** Validate cursor values, dropping only the bad ones. */
  _sanitise(projects) {
    const clean = new Map();
    for (const [projectId, locales] of projects) {
      if (!(locales instanceof Map)) continue;
      const cleanLocales = new Map();
      for (const [locale, entry] of locales) {
        if (!(entry instanceof Map)) continue;
        let cursor = entry.has('cursor') ? entry.get('cursor') : null;
        if (cursor !== null && !isInt(cursor)) {
          eprint(
            `warning: ${this.path}: cursor for project ${pyRepr(projectId)} ` +
              `locale ${pyRepr(locale)} is not a number (${pyRepr(cursor)}); discarding it`,
          );
          cursor = null;
        }
        const cleanEntry = { cursor };
        const themeWritten = entry.get('theme_written');
        if (themeWritten instanceof Map) {
          const good = new Map([...themeWritten].filter(([k, v]) => typeof k === 'string' && typeof v === 'string'));
          if (good.size) cleanEntry.themeWritten = good;
        }
        cleanLocales.set(locale, cleanEntry);
      }
      clean.set(projectId, cleanLocales);
    }
    return clean;
  }

  _entry(projectId, locale) {
    const key = String(projectId);
    if (!this._projects.has(key)) this._projects.set(key, new Map());
    const locales = this._projects.get(key);
    if (!locales.has(locale)) locales.set(locale, { cursor: null });
    return locales.get(locale);
  }

  /** @returns {number | bigint | Raw | null} */
  getCursor(projectId, locale) {
    return this._projects.get(String(projectId))?.get(locale)?.cursor ?? null;
  }

  setCursor(projectId, locale, version) {
    this._entry(projectId, locale).cursor = version;
  }

  /** @returns {Map<string, string>} */
  getThemeWritten(projectId, locale) {
    return new Map(this._projects.get(String(projectId))?.get(locale)?.themeWritten ?? []);
  }

  /** @param {Map<string, string>} texts */
  setThemeWritten(projectId, locale, texts) {
    if (!texts.size) return;
    const entry = this._entry(projectId, locale);
    entry.themeWritten = new Map([...(entry.themeWritten ?? []), ...texts]);
  }

  /** Write the state file atomically (temp file + rename). */
  save() {
    fs.mkdirSync(this.stateDir, { recursive: true });
    const payload = new Map([
      ['version', SCHEMA_VERSION],
      ['projects', this._projects],
    ]);
    const tmp = path.join(this.stateDir, `.${STATE_FILENAME}.tmp`);
    const body = `${dumps(toDumpable(payload), { indent: 2, sortKeys: true })}\n`;
    fs.writeFileSync(tmp, body, 'utf-8');
    fs.renameSync(tmp, this.path);
  }
}

/** The per-locale entries are plain `{cursor}` objects; turn them into Maps for dumps. */
function toDumpable(payload) {
  const projects = new Map();
  for (const [pid, locales] of payload.get('projects')) {
    const l = new Map();
    for (const [loc, entry] of locales) {
      const m = new Map([['cursor', entry.cursor]]);
      if (entry.themeWritten && entry.themeWritten.size) m.set('theme_written', entry.themeWritten);
      l.set(loc, m);
    }
    projects.set(pid, l);
  }
  return new Map([
    ['version', payload.get('version')],
    ['projects', projects],
  ]);
}
