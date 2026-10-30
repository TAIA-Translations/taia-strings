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
   * @param {string} method
   * @param {string} path
   * @param {any} [body]
   * @param {number | null} [timeout] seconds
   */
  async _request(method, path, body = null, timeout = null) {
    const seconds = timeout === null ? this.timeout : timeout;
    const url = `${this.baseUrl}${path}`;
    const init = {
      method,
      headers: this._headers(),
      signal: AbortSignal.timeout(seconds * 1000),
    };
    if (body !== null) init.body = Buffer.from(dumps(body), 'utf-8');

    let resp;
    let raw;
    try {
      resp = await fetch(url, init);
      raw = Buffer.from(await resp.arrayBuffer());
    } catch (e) {
      if (e?.name === 'TimeoutError' || e?.name === 'AbortError') {
        throw new ApiError(`${method} ${path} timed out after ${fmtFloat(seconds)}s`);
      }
      const reason = networkReason(e);
      if (reason !== null) throw new ApiError(`${method} ${path} failed: ${reason}`);
      if (resp !== undefined) {
        throw new ApiError(`${method} ${path} failed: connection dropped mid-response`);
      }
      throw e;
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
