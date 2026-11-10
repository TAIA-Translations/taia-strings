// A fake Taia Strings API, a port of tests/fake_taia.py (node:http).
//
// Same routes, statuses, response bodies and request log as the Python fake, so
// the JavaScript CLI is exercised over real HTTP exactly as the Python CLI is. It
// enforces the auth header, the 1000-entry cap, the "no jobs on this project"
// refusal, upsert-by-key (counted per key AND per target language) and the
// source-text-clears-translations rule, and the delta / removed / not_ready /
// unchanged semantics of `GET .../export`.
//
// Plural keys are only modelled as far as a push goes (a plural cannot become singular and
// back, as on the real server); there are no plural translations or exports. Left out: the
// `translate` route (the JavaScript CLI has no `translate`; the route answers 404).

import http from 'node:http';

import { dumps, loads } from '../src/pyjson.js';
import { cmpCp } from '../src/pyjson.js';
import { pyStrip, truthy } from '../src/pyutil.js';

const MAX_BATCH = 1000;

const statusMatches = (actual, requested) => requested === 'all' || actual === requested;

class Project {
  constructor() {
    this.version = 0;
    /** @type {Set<string>} */
    this.jobs = new Set();
    /** @type {Map<string, any>} */
    this.segments = new Map();
  }

  bump() {
    this.version += 1;
    return this.version;
  }
}

export class FakeTaiaState {
  constructor(apiKey) {
    this.apiKey = apiKey;
    /** @type {Map<string, Project>} */
    this.projects = new Map();
    // False models a server that predates key archiving: its /keys routes 404.
    this.archiveSupported = true;
    // Archive calls (1-based) to answer with a 500.
    this.failArchiveCalls = new Set();
    this.archiveCallCount = 0;
    // `archived_keys` in the archive reply: newer servers send it, older ones don't.
    this.archiveReplyNamesKeys = true;
    // Keys a misbehaving server archives on top of the ones it was asked for.
    this.archiveAlso = [];
  }

  project(id) {
    if (!this.projects.has(id)) this.projects.set(id, new Project());
    return this.projects.get(id);
  }

  // -- test-side helpers --------------------------------------------------

  addJob(projectId, language) {
    this.project(projectId).jobs.add(language);
  }

  /** Set a key's translation for one language, as a reviewer would. */
  setTranslation(projectId, key, language, text, status = 'approved') {
    const project = this.project(projectId);
    if (!project.segments.has(key)) {
      project.segments.set(key, {
        key,
        sourceText: key,
        context: null,
        targetLanguages: new Set(),
        translations: new Map(),
        events: [],
        archived: false,
      });
    }
    const segment = project.segments.get(key);
    segment.targetLanguages.add(language);
    segment.translations.set(language, { text, status });
    segment.events.push([project.bump(), language, 'changed']);
  }

  approve(projectId, key, language) {
    const project = this.project(projectId);
    const segment = project.segments.get(key);
    segment.translations.get(language).status = 'approved';
    segment.events.push([project.bump(), language, 'changed']);
  }

  /** Send an approved string back to draft without touching its text. */
  reopen(projectId, key, language) {
    const project = this.project(projectId);
    const segment = project.segments.get(key);
    segment.translations.get(language).status = 'draft';
    segment.events.push([project.bump(), language, 'changed']);
  }

  /** The one row shape that lands a key in a delta's `removed[]` (a fabricated anomaly). */
  orphanTranslationUnit(projectId, key, language) {
    const project = this.project(projectId);
    const segment = project.segments.get(key);
    segment.translations.delete(language);
    segment.targetLanguages.delete(language);
    segment.events.push([project.bump(), language, 'removed']);
  }

  /** Delete a key entirely: no row, no event, nothing to stamp. */
  hardDelete(projectId, key) {
    const project = this.project(projectId);
    project.segments.delete(key);
    project.bump();
  }

  archiveKey(projectId, key) {
    const project = this.project(projectId);
    archiveSegment(project, project.segments.get(key));
  }

  isArchived(projectId, key) {
    return this.project(projectId).segments.get(key).archived;
  }

  currentVersion(projectId) {
    return this.project(projectId).version;
  }

  // -- request handling -----------------------------------------------------

  handlePush(projectId, body) {
    const segments = body instanceof Map ? body.get('segments') : undefined;
    if (!Array.isArray(segments)) return [400, { error: 'segments must be a list' }];
    if (segments.length > MAX_BATCH) return [400, { error: `at most ${MAX_BATCH} segments per call` }];

    const project = this.project(projectId);
    if (!project.jobs.size) return [400, { error: 'Project has no jobs' }];

    let created = 0;
    let updated = 0;
    const skipped = [];
    let changed = false;
    const restored = [];

    for (const entry of segments) {
      if (!(entry instanceof Map)) {
        skipped.push({ reason: 'not an object' });
        continue;
      }
      const key = entry.has('key') ? entry.get('key') : null;
      const forms = entry.get('forms');
      const raw = forms instanceof Map ? forms.get('other') : entry.get('source_text');
      const sourceText = truthy(raw) ? pyStrip(raw) : '';
      if (!sourceText || !truthy(key)) {
        skipped.push({ key, reason: 'source_text and key required' });
        continue;
      }
      const context = entry.has('context') ? entry.get('context') : null;
      const requested = entry.get('target_languages');
      const targetLanguages = new Set(truthy(requested) ? requested : project.jobs);
      const existing = project.segments.get(key);
      const isPlural = forms instanceof Map;
      if (existing !== undefined && Boolean(existing.plural) !== isPlural) {
        skipped.push({
          key,
          reason:
            `this key is ${existing.plural ? 'plural' : 'singular'}; converting a key between ` +
            `singular and plural is not supported, so push it under a new key`,
        });
        continue;
      }

      if (existing === undefined) {
        project.segments.set(key, {
          plural: isPlural,
          key,
          sourceText,
          context,
          targetLanguages: new Set(targetLanguages),
          translations: new Map(),
          events: [],
          archived: false,
        });
        created += targetLanguages.size;
        changed = true;
        continue;
      }

      if (existing.archived) {
        // Pushing an archived key brings it back, with its translations.
        existing.archived = false;
        restored.push(existing);
        changed = true;
      }

      const newLanguages = [...targetLanguages].filter((l) => !existing.targetLanguages.has(l));
      const oldLanguages = [...targetLanguages].filter((l) => existing.targetLanguages.has(l));
      created += newLanguages.length;
      updated += oldLanguages.length;
      if (newLanguages.length) {
        for (const l of newLanguages) existing.targetLanguages.add(l);
        changed = true;
      }
      if (existing.sourceText !== sourceText) {
        existing.sourceText = sourceText;
        existing.translations.clear(); // source edit clears translations
        changed = true;
      }
      if (context !== null && dumps(existing.context) !== dumps(context)) {
        existing.context = context;
        changed = true;
      }
    }

    const version = changed ? project.bump() : project.version;
    for (const seg of restored) seg.events.push([version, null, 'changed']);
    return [200, { created, updated, skipped, translation_version: version }];
  }

  handleKeys(projectId, query) {
    if (!this.archiveSupported) return [404, { error: 'not found' }];
    const state = query.get('state')?.[0] ?? 'active';
    if (!['active', 'archived', 'all'].includes(state)) {
      return [400, { error: 'state must be active, archived or all' }];
    }
    const project = this.project(projectId);
    const items = [...project.segments.entries()]
      .sort((a, b) => cmpCp(a[0], b[0]))
      .filter(([, seg]) => state === 'all' || seg.archived === (state === 'archived'))
      .map(([k, seg]) => ({ key: k, archived: seg.archived }));
    const all = [...project.segments.values()];
    return [
      200,
      {
        keys: items,
        active: all.filter((s) => !s.archived).length,
        archived: all.filter((s) => s.archived).length,
      },
    ];
  }

  handleArchive(projectId, body, restore) {
    if (!this.archiveSupported) return [404, { error: 'not found' }];
    const keys = body instanceof Map ? body.get('keys') : undefined;
    if (!Array.isArray(keys) || !keys.length) return [400, { error: 'keys must be a non-empty list' }];
    if (keys.length > MAX_BATCH) return [400, { error: `at most ${MAX_BATCH} keys per call` }];
    if (!restore) {
      this.archiveCallCount += 1;
      if (this.failArchiveCalls.has(this.archiveCallCount)) return [500, { error: 'archive failed' }];
    }
    const project = this.project(projectId);
    let done = 0;
    let already = 0;
    const notFound = [];
    const archivedKeys = [];
    for (const key of [...keys, ...(restore ? [] : this.archiveAlso)]) {
      const seg = project.segments.get(key);
      if (seg === undefined) notFound.push(key);
      else if (seg.archived === !restore) already += 1;
      else if (restore) {
        seg.archived = false;
        seg.events.push([project.bump(), null, 'changed']);
        done += 1;
      } else {
        archiveSegment(project, seg);
        archivedKeys.push(key);
        done += 1;
      }
    }
    if (restore) return [200, { restored: done }];
    const reply = {
      archived: done,
      already_archived: already,
      not_found: notFound,
      translation_version: project.version,
    };
    if (this.archiveReplyNamesKeys) reply.archived_keys = archivedKeys;
    return [200, reply];
  }

  handleExport(projectId, query) {
    if (!query.has('language')) return [400, { error: 'language is required' }];
    const language = query.get('language')[0];
    const status = query.get('status')?.[0] ?? 'all';
    const sinceRaw = query.get('since_version');
    let sinceVersion = null;
    if (sinceRaw && sinceRaw.length) {
      if (!/^\s*[+-]?\d+\s*$/.test(sinceRaw[0])) {
        return [400, { error: 'since_version must be an integer' }];
      }
      sinceVersion = Number(sinceRaw[0]);
    }

    const project = this.project(projectId);

    // The real server checks "is the caller already caught up" BEFORE it looks for a
    // job on this language, so a locale whose job was removed still answers
    // `200 unchanged` until something moves the project version.
    if (sinceVersion !== null && sinceVersion >= project.version) {
      return [
        200,
        {
          language,
          status,
          translation_version: project.version,
          translations: new Map(),
          unchanged: true,
        },
      ];
    }

    if (!project.jobs.has(language)) return [404, { error: `No job for target language ${language}` }];

    if (sinceVersion === null) {
      const translations = new Map();
      for (const [key, seg] of project.segments) {
        if (seg.archived || !seg.targetLanguages.has(language)) continue;
        const tr = seg.translations.get(language);
        if (tr && statusMatches(tr.status, status)) translations.set(key, tr.text);
      }
      return [200, { language, status, translation_version: project.version, translations }];
    }

    // Every other case falls through to a delta envelope, even when it carries nothing
    // for this language.
    const translations = new Map();
    const removed = [];
    const notReady = [];
    for (const [key, seg] of project.segments) {
      const relevant = seg.events.filter((e) => e[0] > sinceVersion && (e[1] === null || e[1] === language));
      if (!relevant.length) continue;
      if (relevant[relevant.length - 1][2] === 'removed') {
        removed.push(key);
        continue;
      }
      if (!seg.targetLanguages.has(language)) continue;
      const tr = seg.translations.get(language);
      if (tr && statusMatches(tr.status, status)) translations.set(key, tr.text);
      else notReady.push(key);
    }
    return [
      200,
      {
        language,
        status,
        translation_version: project.version,
        translations,
        delta: true,
        removed: removed.sort(cmpCp),
        not_ready: notReady.sort(cmpCp),
      },
    ];
  }
}

function archiveSegment(project, seg) {
  seg.archived = true;
  seg.events.push([project.bump(), null, 'removed']);
}

function parseQuery(search) {
  const query = new Map();
  for (const [k, v] of new URLSearchParams(search)) {
    if (v === '') continue; // parse_qs drops blank values
    if (!query.has(k)) query.set(k, []);
    query.get(k).push(v);
  }
  return query;
}

export class FakeTaia {
  constructor(apiKey = 'test-api-key') {
    this.state = new FakeTaiaState(apiKey);
    /** every request received: [method, path-with-query, body-or-null] */
    this.requestLog = [];
    this.baseUrl = '';
    // Test hooks, by route name (push, keys, archive, export). `before(req)` may return
    // [status, payload] to answer instead of the normal handler; `after(payload)` may
    // change the normal reply in place. The Python tests do the same by subclassing the
    // client; here the server misbehaves instead, which the client cannot tell apart.
    this.before = {};
    this.after = {};
    this._server = http.createServer((req, res) => this._handle(req, res));
  }

  async start() {
    await new Promise((resolve) => this._server.listen(0, '127.0.0.1', resolve));
    this.baseUrl = `http://127.0.0.1:${this._server.address().port}`;
  }

  async stop() {
    this._server.closeAllConnections();
    await new Promise((resolve) => this._server.close(resolve));
  }

  get requestPaths() {
    return this.requestLog.map(([, p]) => p);
  }

  _send(res, status, payload) {
    const body = Buffer.from(dumps(payload), 'utf-8');
    res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': body.length });
    res.end(body);
  }

  _authOk(req) {
    return req.headers.authorization === `Api-Key ${this.state.apiKey}`;
  }

  async _handle(req, res) {
    const url = new URL(req.url, 'http://localhost');
    const parts = url.pathname.replace(/^\/+|\/+$/g, '').split('/');
    if (req.method === 'POST') {
      const chunks = [];
      for await (const c of req) chunks.push(c);
      const raw = Buffer.concat(chunks);
      if (parts.length < 5 || parts.slice(0, 3).join('/') !== 'api/v1/strings') {
        return this._send(res, 404, { error: 'not found' });
      }
      const routes = { 'segments/batch': 'push', translate: 'translate', 'keys/archive': 'archive', 'keys/unarchive': 'unarchive' };
      const route = routes[parts.slice(4).join('/')];
      if (route === undefined) return this._send(res, 404, { error: 'not found' });
      if (!this._authOk(req)) return this._send(res, 401, { error: 'invalid or missing API key' });
      let body;
      try {
        body = loads(raw.length ? raw.toString('utf-8') : '{}');
      } catch {
        return this._send(res, 400, { error: 'invalid JSON' });
      }
      this.requestLog.push(['POST', req.url, body]);
      const projectId = parts[3];
      let result = this.before[route]?.(body);
      if (result === undefined) {
        if (route === 'archive') result = this.state.handleArchive(projectId, body, false);
        else if (route === 'unarchive') result = this.state.handleArchive(projectId, body, true);
        else if (route === 'translate') result = [404, { error: 'not found' }];
        else result = this.state.handlePush(projectId, body);
        this.after[route]?.(result[1]);
      }
      return this._send(res, result[0], result[1]);
    }
    if (req.method === 'GET') {
      if (parts.length !== 5 || parts.slice(0, 3).join('/') !== 'api/v1/strings' || !['export', 'keys'].includes(parts[4])) {
        return this._send(res, 404, { error: 'not found' });
      }
      if (!this._authOk(req)) return this._send(res, 401, { error: 'invalid or missing API key' });
      const query = parseQuery(url.search);
      this.requestLog.push(['GET', req.url, null]);
      const projectId = parts[3];
      const name = parts[4];
      let result = this.before[name]?.(query);
      if (result === undefined) {
        result = name === 'keys' ? this.state.handleKeys(projectId, query) : this.state.handleExport(projectId, query);
        this.after[name]?.(result[1]);
      }
      return this._send(res, result[0], result[1]);
    }
    return this._send(res, 501, { error: 'not implemented' });
  }

  // convenience passthroughs onto the state
  addJob(...a) {
    this.state.addJob(...a);
  }

  setTranslation(...a) {
    this.state.setTranslation(...a);
  }

  approve(...a) {
    this.state.approve(...a);
  }

  reopen(...a) {
    this.state.reopen(...a);
  }

  orphanTranslationUnit(...a) {
    this.state.orphanTranslationUnit(...a);
  }

  hardDelete(...a) {
    this.state.hardDelete(...a);
  }

  archiveKey(...a) {
    this.state.archiveKey(...a);
  }

  isArchived(...a) {
    return this.state.isArchived(...a);
  }

  currentVersion(...a) {
    return this.state.currentVersion(...a);
  }
}
