// Thin HTTP client for the public Strings API (port of taia_strings/api.py).
//
// Node's built-in fetch, no dependencies. Every method throws `ApiError` on
// anything that is not a 2xx; never a raw fetch error, so callers only need to
// catch one thing.

import fs from 'node:fs';

import { ApiError } from './errors.js';
import { dumps, loads } from './pyjson.js';
import { decodeUtf8, fmtFloat, pyStr } from './pyutil.js';

export const VERSION = JSON.parse(
  fs.readFileSync(new URL('../package.json', import.meta.url), 'utf-8'),
).version;

export const DEFAULT_BASE_URL = 'https://api.taia.io';
// A proxy or WAF that accepts the connection but never answers must not hang the
// caller until the CI job's own timeout kills it with no output at all.
export const DEFAULT_TIMEOUT = 60.0;
// `translate` runs the MT engine inside one request; api.taia.io sits behind nginx
// with a 300s read timeout, so 290s is the most a request can usefully wait.
export const TRANSLATE_TIMEOUT = 290.0;
// A page is converted (and on pull also rebuilt) by the Filters service inside the request.
export const PAGE_TIMEOUT = 180.0;

// What Python's urllib would put in URLError.reason for the connection failures
// that matter, so the two CLIs print the same line.
const NETWORK_ERRORS = {
  ECONNREFUSED: '[Errno 111] Connection refused',
  ECONNRESET: '[Errno 104] Connection reset by peer',
  EHOSTUNREACH: '[Errno 113] No route to host',
  ENETUNREACH: '[Errno 101] Network is unreachable',
  ETIMEDOUT: '[Errno 110] Connection timed out',
  ENOTFOUND: '[Errno -2] Name or service not known',
  EAI_AGAIN: '[Errno -3] Temporary failure in name resolution',
};

function networkReason(e) {
  const cause = e?.cause;
  const code = cause?.code ?? cause?.errors?.[0]?.code;
  if (typeof code === 'string' && code in NETWORK_ERRORS) return NETWORK_ERRORS[code];
  return null;
}

export class TaiaClient {
  /**
   * @param {string} baseUrl
   * @param {string} apiKey
   * @param {number} [timeout] seconds
   */
  constructor(baseUrl, apiKey, timeout = DEFAULT_TIMEOUT) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    // Kept only in this instance's memory, never formatted into an error message.
    this._apiKey = apiKey;
    this.timeout = timeout;
  }

  _headers() {
    return {
      Authorization: `Api-Key ${this._apiKey}`,
      'Content-Type': 'application/json',
      // Same shape as the Python CLI's `taia-strings/<version>`, plus a marker.
      'User-Agent': `taia-strings/${VERSION} (js)`,
      Connection: 'close',
    };
  }

  /**
   * One request, with urllib's redirect rules and urllib's kind of timeout.
   *
   * Timeout: like a socket timeout in Python, it limits waiting, not the whole transfer.
   * `timeout` seconds to connect and get the response headers, then `timeout` seconds of
   * silence between chunks of the body. A large export over a slow link therefore does not
   * fail just for taking longer than 60 seconds in total.
   *
   * Redirects: fetch's own would differ from urllib's, so they are followed here. A GET
   * follows 301, 302, 303, 307 and 308; a POST follows 301, 302 and 303 as a GET without a
   * body, and a POST that gets a 307 or 308 is an error (the body cannot be replayed),
   * reported like any other HTTP error: "failed (308): Permanent Redirect".
   *
   * @param {string} method
   * @param {string} path
   * @param {any} [body]
   * @param {number | null} [timeout] seconds
   */
  async _request(method, path, body = null, timeout = null) {
    const seconds = timeout === null ? this.timeout : timeout;
    let verb = method;
    let payload = body === null ? null : Buffer.from(dumps(body), 'utf-8');
    let url = `${this.baseUrl}${path}`;
    const origin = (() => {
      try {
        return new URL(url).origin;
      } catch {
        return null;
      }
    })();

    // Built once, in a try of its own: undici's complaint about a bad header value quotes the
    // value, and the value here is the API key. Never echo it.
    // Refused up front for the characters Python's http.client refuses, so both CLIs agree
    // (config resolution has already trimmed the ends).
    try {
      if (/[\r\n\0]|[^\x00-\xff]/.test(this._apiKey)) throw new Error('bad header');
      new Headers(this._headers());
    } catch {
      throw new ApiError(`${method} ${path} failed: the API key contains characters that cannot be sent in a header`);
    }

    // urllib's loop detection: a URL may be redirected to 4 times, and 10 redirects in all.
    const MAX_REPEATS = 4;
    const MAX_REDIRECTIONS = 10;
    const visited = new Map();
    // Set when a redirect is refused: what urllib puts in the HTTPError's reason.
    let reason = null;
    let resp;
    let raw;
    for (;;) {
      const ctl = new AbortController();
      let timedOut = false;
      let timer = null;
      const arm = () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          timedOut = true;
          ctl.abort();
        }, seconds * 1000);
      };
      resp = undefined;
      try {
        arm();
        const headers = this._headers();
        // urllib drops the entity headers when it turns a redirected POST into a GET.
        if (visited.size > 0) delete headers['Content-Type'];
        // urllib keeps the Authorization header on a redirect; sending the key to a
        // different host is not something to copy.
        if (new URL(url).origin !== origin) delete headers.Authorization;
        resp = await fetch(url, { method: verb, headers, body: payload, redirect: 'manual', signal: ctl.signal });
        const chunks = [];
        arm();
        if (resp.body) {
          for await (const chunk of resp.body) {
            chunks.push(chunk);
            arm();
          }
        }
        raw = Buffer.concat(chunks);
      } catch (e) {
        if (timedOut) throw new ApiError(`${method} ${path} timed out after ${fmtFloat(seconds)}s`);
        if (resp !== undefined) {
          throw new ApiError(`${method} ${path} failed: connection dropped mid-response`);
        }
        // Anything that stops a request before a response arrives (refused, DNS, TLS,
        // a malformed URL) is an API failure, exit 2, as in Python.
        let why = networkReason(e) ?? e?.cause?.message ?? e?.message ?? String(e);
        if (this._apiKey) why = why.split(this._apiKey).join('***');
        throw new ApiError(`${method} ${path} failed: ${why}`);
      } finally {
        clearTimeout(timer);
      }

      // urllib's HTTPRedirectHandler.http_error_302, for 301, 302, 303, 307 and 308.
      const location = [301, 302, 303, 307, 308].includes(resp.status)
        ? (resp.headers.get('location') ?? resp.headers.get('uri'))
        : null;
      if (location === null) break;
      // urllib only follows http, https and ftp (and a URL with no scheme), reading the
      // scheme as urlsplit does: leading C0 and spaces stripped, tabs and newlines removed,
      // no validation of the rest. That check comes before the POST refusal below.
      const scheme = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(
        location.replace(/^[\x00-\x20]+/, '').replace(/[\t\r\n]/g, ''),
      )?.[1];
      const notAllowed = `${resp.statusText} - Redirection to url '${location}' is not allowed`;
      if (scheme !== undefined && !['http', 'https', 'ftp'].includes(scheme.toLowerCase())) {
        reason = notAllowed;
        break;
      }
      // A POST can be repeated as a GET after 301, 302 and 303, not after 307 or 308.
      if (!(verb === 'GET' || [301, 302, 303].includes(resp.status))) break;
      let next;
      try {
        next = new URL(location, url);
      } catch (e) {
        throw new ApiError(`${method} ${path} failed: ${e.message}`);
      }
      // fetch cannot do ftp, so that one is refused here with the same message instead of
      // attempted; and only the parsed URL is fetched, so nothing but http(s) ever is.
      if (!['http:', 'https:'].includes(next.protocol)) {
        reason = notAllowed;
        break;
      }
      next = next.href;
      if ((visited.get(next) ?? 0) >= MAX_REPEATS || visited.size >= MAX_REDIRECTIONS) {
        reason =
          'The HTTP server returned a redirect error that would lead to an infinite loop.\n' +
          `The last 30x error message was:\n${resp.statusText}`;
        break;
      }
      visited.set(next, (visited.get(next) ?? 0) + 1);
      url = next;
      verb = 'GET';
      payload = null;
    }

    if (!resp.ok) {
      const [message, payload] = errorFromResponse(resp, raw, reason ?? resp.statusText);
      throw new ApiError(`${method} ${path} failed (${resp.status}): ${message}`, payload, resp.status);
    }
    if (raw.length === 0) return new Map();
    // A body that is not UTF-8 raises UnicodeDecodeError here, as in Python (exit 4).
    const text = decodeUtf8(raw);
    try {
      return loads(text);
    } catch (e) {
      if (e?.name === 'JSONDecodeError') {
        // A 200 with a non-JSON body is the normal shape of an outage in front of
        // the API (a proxy or WAF error page).
        throw new ApiError(`${method} ${path} returned a non-JSON body: ${e.message}`);
      }
      throw e;
    }
  }

  /** POST one chunk (already capped at 1000) to `.../segments/batch`. */
  pushBatch(projectId, segments) {
    const path = `/api/v1/strings/${projectId}/segments/batch`;
    return this._request('POST', path, { segments });
  }

  /**
   * POST `.../translate`: machine-translate everything still pending. `target_languages` and
   * `engine` are only sent when set, so the server's own defaults apply otherwise.
   */
  translate(projectId, languages = null, engine = null) {
    const body = {};
    if (languages && languages.length) body.target_languages = languages;
    if (engine) body.engine = engine;
    return this._request('POST', `/api/v1/strings/${projectId}/translate`, body, TRANSLATE_TIMEOUT);
  }

  /**
   * GET `.../keys?state=active|archived|all`. Throws `ApiError` with status 404 on
   * a server that predates key archiving.
   */
  listKeys(projectId, state = 'active') {
    return this._request('GET', `/api/v1/strings/${projectId}/keys?${urlencode([['state', state]])}`);
  }

  /** POST one batch (already capped at 1000) to `.../keys/archive`. */
  archiveKeys(projectId, keys, reason = 'removed_from_source') {
    const path = `/api/v1/strings/${projectId}/keys/archive`;
    return this._request('POST', path, { keys, reason });
  }

  /**
   * GET `.../export`. Never sends `format`; `status` / `sinceVersion` are only
   * included when set.
   */
  exportTranslations(projectId, language, status = null, sinceVersion = null) {
    const params = [['language', language]];
    if (status !== null) params.push(['status', status]);
    if (sinceVersion !== null) params.push(['since_version', String(sinceVersion)]);
    return this._request('GET', `/api/v1/strings/${projectId}/export?${urlencode(params)}`);
  }

  /** POST `.../pages/strings`: the strings Taia cuts one Markdown page into (#683). */
  pageStrings(projectId, body) {
    return this._request('POST', `/api/v1/strings/${projectId}/pages/strings`, body, PAGE_TIMEOUT);
  }

  /** POST `.../pages/build`: the page in one language, or which strings it still lacks. */
  pageBuild(projectId, body) {
    return this._request('POST', `/api/v1/strings/${projectId}/pages/build`, body, PAGE_TIMEOUT);
  }

  /**
   * GET `.../summary`: per-language counts of strings by review state. Throws `ApiError`
   * with status 404 on a server that predates the summary route.
   */
  summary(projectId) {
    return this._request('GET', `/api/v1/strings/${projectId}/summary`);
  }
}

/** urllib.parse.urlencode: quote_plus on keys and values. */
export function urlencode(pairs) {
  const quotePlus = (s) =>
    encodeURIComponent(s)
      .replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`)
      .replace(/%20/g, '+');
  return pairs.map(([k, v]) => `${quotePlus(k)}=${quotePlus(v)}`).join('&');
}

const PLAN_LIMIT_ERRORS = ['strings_limit', 'languages_limit'];

/** A plan-limit refusal whose sentence is already in the error line. */
export function isPlanLimit(payload) {
  if (!(payload instanceof Map) || payload.size === 0) return false;
  const message = payload.get('message');
  return (
    PLAN_LIMIT_ERRORS.includes(payload.get('error')) && typeof message === 'string' && message.trim() !== ''
  );
}

/**
 * The server's `error` field (and the whole JSON body) out of an error response.
 * Anything that is not a JSON object gives the HTTP reason phrase instead.
 *
 * @returns {[string, Map<string, any> | null]}
 */
function errorFromResponse(resp, raw, reason) {
  try {
    const text = decodeUtf8(raw);
    const payload = loads(text);
    if (payload instanceof Map && payload.has('error')) {
      // A plan limit (taia-ops #629): the code alone tells a CI log nothing,
      // the server's sentence names the plan and the limit. Same as Python.
      const code = payload.get('error');
      const message = payload.get('message');
      if (PLAN_LIMIT_ERRORS.includes(code) && typeof message === 'string' && message.trim()) {
        return [`${code}: ${message}`, payload];
      }
      return [pyStr(code), payload];
    }
    return [text || reason, payload instanceof Map ? payload : null];
  } catch {
    return [reason || 'unknown error', null];
  }
}
