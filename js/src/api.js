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

    let resp;
    let raw;
    for (let hops = 0; ; hops++) {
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
        if (hops > 0) delete headers['Content-Type'];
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
        const reason = networkReason(e) ?? e?.cause?.message ?? e?.message ?? String(e);
        throw new ApiError(`${method} ${path} failed: ${reason}`);
      } finally {
        clearTimeout(timer);
      }

      const location = resp.headers.get('location');
      const follow =
        location !== null &&
        ((verb === 'GET' && [301, 302, 303, 307, 308].includes(resp.status)) ||
          (verb === 'POST' && [301, 302, 303].includes(resp.status)));
      if (!follow) break;
      if (hops >= 9) {
        throw new ApiError(
          `${method} ${path} failed (${resp.status}): The HTTP server returned a redirect error that would lead to an ` +
            `infinite loop.\nThe last 30x error message was:\n${resp.statusText}`,
          null,
          resp.status,
        );
      }
      try {
        url = new URL(location, url).href;
      } catch (e) {
        throw new ApiError(`${method} ${path} failed: ${e.message}`);
      }
      verb = 'GET';
      payload = null;
    }

    if (!resp.ok) {
      const [message, payload] = errorFromResponse(resp, raw);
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
}

/** urllib.parse.urlencode: quote_plus on keys and values. */
export function urlencode(pairs) {
  const quotePlus = (s) =>
    encodeURIComponent(s)
      .replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`)
      .replace(/%20/g, '+');
  return pairs.map(([k, v]) => `${quotePlus(k)}=${quotePlus(v)}`).join('&');
}

/**
 * The server's `error` field (and the whole JSON body) out of an error response.
 * Anything that is not a JSON object gives the HTTP reason phrase instead.
 *
 * @returns {[string, Map<string, any> | null]}
 */
function errorFromResponse(resp, raw) {
  const reason = resp.statusText;
  try {
    const text = decodeUtf8(raw);
    const payload = loads(text);
    if (payload instanceof Map && payload.has('error')) {
      return [pyStr(payload.get('error')), payload];
    }
    return [text || reason, payload instanceof Map ? payload : null];
  } catch {
    return [reason || 'unknown error', null];
  }
}
