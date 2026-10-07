"""Thin HTTP client for the public Strings API.

Stdlib only (`urllib.request`), per the CLI's hard constraint of zero runtime
dependencies. Every method raises `ApiError` on anything that is not a 2xx;
never a raw `HTTPError`/`URLError`, so callers only need to catch one thing.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import __version__
from .errors import ApiError

DEFAULT_BASE_URL = "https://api.taia.io"
# `urllib.request.urlopen` with no `timeout=` blocks forever: a proxy or WAF
# that accepts the connection but never answers hangs the caller until
# GitLab's own job timeout kills it, with no output at all. 60s is generous
# for a JSON call this small, and it's overridable per-client for a caller
# that genuinely needs longer (or shorter, in a test).
DEFAULT_TIMEOUT = 60.0


class TaiaClient:
    """Talks to `/api/v1/strings/...` with a customer's own API key."""

    def __init__(
        self, base_url: str, api_key: str, timeout: float = DEFAULT_TIMEOUT
    ) -> None:
        self.base_url = base_url.rstrip("/")
        # Kept only in this instance's memory, never formatted into an error
        # message, repr or log line below: it is the customer's own secret,
        # not one of ours, but the CLI must not make it easy to leak either.
        self._api_key = api_key
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Api-Key {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": f"taia-strings/{__version__}",
        }

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            # e itself is the file-like response body; read() before it closes.
            message = _error_message_from_http_error(e)
            raise ApiError(f"{method} {path} failed ({e.code}): {message}") from e
        except urllib.error.URLError as e:
            raise ApiError(f"{method} {path} failed: {e.reason}") from e
        except TimeoutError as e:
            # socket.timeout is TimeoutError since Python 3.10. A connect
            # timeout is usually wrapped in URLError above; this catches the
            # read-timeout case, which is not.
            raise ApiError(f"{method} {path} timed out after {self.timeout}s") from e
        except http.client.IncompleteRead as e:
            raise ApiError(f"{method} {path} failed: connection dropped mid-response") from e
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as e:
            # A 200 with a non-JSON body is the normal shape of an outage in
            # front of the API (a proxy or WAF error page), not a reason to
            # let a bare JSONDecodeError turn into a traceback.
            raise ApiError(f"{method} {path} returned a non-JSON body: {e}") from e

    def push_batch(self, project_id: str, segments: list[dict[str, Any]]) -> dict[str, Any]:
        """POST one chunk (already capped at 1000) to `.../segments/batch`."""
        path = f"/api/v1/strings/{project_id}/segments/batch"
        return self._request("POST", path, {"segments": segments})

    def export(
        self,
        project_id: str,
        language: str,
        status: str | None = None,
        since_version: int | None = None,
    ) -> dict[str, Any]:
        """GET `.../export`.

        Never sends `format`: the server only supports `format=json` and the
        spec is explicit that the CLI must not send the parameter at all.
        `status` / `since_version` are only included when set, so an unset
        `status` gets the server's own default (`all`) rather than the CLI
        silently picking one for it.
        """
        params = {"language": language}
        if status is not None:
            params["status"] = status
        if since_version is not None:
            params["since_version"] = str(since_version)
        query = urllib.parse.urlencode(params)
        path = f"/api/v1/strings/{project_id}/export?{query}"
        return self._request("GET", path)


def _error_message_from_http_error(e: urllib.error.HTTPError) -> str:
    """Pull the server's `error` field out of an HTTPError's body.

    `HTTPError` is itself a file-like object over the response body, so it
    must be read here rather than discarded; the calling `except` block is
    the only place that body is ever reachable.
    """
    try:
        raw = e.read()
        payload = json.loads(raw.decode("utf-8"))
        if isinstance(payload, dict) and "error" in payload:
            return str(payload["error"])
        return raw.decode("utf-8", errors="replace") or e.reason
    except Exception:
        return e.reason or "unknown error"
