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
# `translate` runs the MT engine inside one request, and the server allows a
# single engine call up to two minutes. api.taia.io sits behind nginx with a 300s
# read timeout, so 290s is the most a request can usefully wait; `translate`
# therefore asks for one language per request.
TRANSLATE_TIMEOUT = 290.0
# A page is converted (and on pull also rebuilt) by the Filters service inside the request.
PAGE_TIMEOUT = 180.0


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
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        timeout = self.timeout if timeout is None else timeout
        # http.client's own complaint about a bad header value quotes the value, and the
        # value here is the API key. Refuse it first, with a message that never does.
        if any(c in "\r\n\0" or ord(c) > 255 for c in self._api_key):
            raise ApiError(
                f"{method} {path} failed: the API key contains characters "
                "that cannot be sent in a header"
            )
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            # e itself is the file-like response body; read() before it closes.
            message, payload = _error_from_http_error(e)
            raise ApiError(
                f"{method} {path} failed ({e.code}): {message}", payload, e.code
            ) from e
        except urllib.error.URLError as e:
            raise ApiError(f"{method} {path} failed: {e.reason}") from e
        except TimeoutError as e:
            # socket.timeout is TimeoutError since Python 3.10. A connect
            # timeout is usually wrapped in URLError above; this catches the
            # read-timeout case, which is not.
            raise ApiError(f"{method} {path} timed out after {timeout}s") from e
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

    def list_keys(self, project_id: str, state: str = "active") -> dict[str, Any]:
        """GET `.../keys?state=active|archived|all`.

        Raises `ApiError` with `status == 404` on a server that predates key
        archiving; callers that can live without it check for that.
        """
        query = urllib.parse.urlencode({"state": state})
        return self._request("GET", f"/api/v1/strings/{project_id}/keys?{query}")

    def archive_keys(
        self, project_id: str, keys: list[str], reason: str = "removed_from_source"
    ) -> dict[str, Any]:
        """POST one batch (already capped at 1000) to `.../keys/archive`."""
        path = f"/api/v1/strings/{project_id}/keys/archive"
        return self._request("POST", path, {"keys": keys, "reason": reason})

    def translate(
        self,
        project_id: str,
        languages: list[str] | None = None,
        engine: str | None = None,
    ) -> dict[str, Any]:
        """POST `.../translate`: machine-translate everything still pending.

        `target_languages` and `engine` are only sent when set, so the server's
        own defaults (every language of the project, the `basic` engine) apply
        otherwise, same as `curl -d '{}'`.
        """
        body: dict[str, Any] = {}
        if languages:
            body["target_languages"] = languages
        if engine:
            body["engine"] = engine
        path = f"/api/v1/strings/{project_id}/translate"
        return self._request("POST", path, body, timeout=TRANSLATE_TIMEOUT)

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
        `status` gets the server's own default rather than the CLI silently
        picking one for it. That default is `approved` since taia-ops#733
        (it was `all` before); `pull` always sends a status explicitly.
        """
        params = {"language": language}
        if status is not None:
            params["status"] = status
        if since_version is not None:
            params["since_version"] = str(since_version)
        query = urllib.parse.urlencode(params)
        path = f"/api/v1/strings/{project_id}/export?{query}"
        return self._request("GET", path)

    def page_strings(self, project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST `.../pages/strings`: the strings Taia cuts one Markdown page into (#683).

        Read-only on the server: pushing them is the ordinary `push_batch`.
        """
        path = f"/api/v1/strings/{project_id}/pages/strings"
        return self._request("POST", path, body, timeout=PAGE_TIMEOUT)

    def page_build(self, project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST `.../pages/build`: the page in one language, or which strings it still lacks."""
        path = f"/api/v1/strings/{project_id}/pages/build"
        return self._request("POST", path, body, timeout=PAGE_TIMEOUT)

    def summary(self, project_id: str) -> dict[str, Any]:
        """GET `.../summary`: per-language counts of strings by review state.

        Raises `ApiError` with `status == 404` on a server that predates the
        summary route; callers that can live without it check for that.
        """
        return self._request("GET", f"/api/v1/strings/{project_id}/summary")


_PLAN_LIMIT_ERRORS = ("strings_limit", "languages_limit")


def _plan_limit_message(payload: dict) -> str | None:
    message = payload.get("message")
    return message if isinstance(message, str) and message.strip() else None


def is_plan_limit(payload: dict[str, Any] | None) -> bool:
    """A plan-limit refusal whose sentence is already in the error line."""
    return bool(payload) and payload.get("error") in _PLAN_LIMIT_ERRORS \
        and _plan_limit_message(payload) is not None


def _error_from_http_error(e: urllib.error.HTTPError) -> tuple[str, dict[str, Any] | None]:
    """Pull the server's `error` field (and the whole JSON body) out of an HTTPError.

    `HTTPError` is itself a file-like object over the response body, so it
    must be read here rather than discarded; the calling `except` block is
    the only place that body is ever reachable.
    """
    try:
        raw = e.read()
        payload = json.loads(raw.decode("utf-8"))
        if isinstance(payload, dict) and "error" in payload:
            if payload["error"] in _PLAN_LIMIT_ERRORS and _plan_limit_message(payload):
                # A plan limit (taia-ops #629): the code alone tells a CI log
                # nothing, the server's sentence names the plan and the limit.
                return f'{payload["error"]}: {payload["message"]}', payload
            return str(payload["error"]), payload
        return raw.decode("utf-8", errors="replace") or e.reason, (
            payload if isinstance(payload, dict) else None
        )
    except Exception:
        return e.reason or "unknown error", None
