"""`TaiaClient._request`: the HTTP timeout, and every non-2xx-but-not-HTTPError
failure shape turned into `ApiError` instead of a bare traceback.

`http.server`-backed `FakeTaia` proves the wire contract for well-formed
responses elsewhere; these are all about malformed or absent ones, which are
easiest to force by monkeypatching `urllib.request.urlopen` directly rather
than teaching the fake server to misbehave on purpose.
"""

from __future__ import annotations

import http.client

import pytest

import taia_strings.api as api_mod
from taia_strings.api import TaiaClient
from taia_strings.errors import ApiError


class _FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _client(timeout: float | None = None) -> TaiaClient:
    if timeout is None:
        return TaiaClient("http://example.invalid", "test-key")
    return TaiaClient("http://example.invalid", "test-key", timeout=timeout)


def test_default_timeout_is_60_seconds_and_is_passed_to_urlopen(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_urlopen(req, timeout=None):
        captured["timeout"] = timeout
        return _FakeResponse(b"{}")

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _fake_urlopen)

    _client().export("proj", language="sl")

    assert captured["timeout"] == 60.0


def test_timeout_is_overridable(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_urlopen(req, timeout=None):
        captured["timeout"] = timeout
        return _FakeResponse(b"{}")

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _fake_urlopen)

    _client(timeout=5).export("proj", language="sl")

    assert captured["timeout"] == 5


def test_timeout_error_is_surfaced_as_api_error(monkeypatch):
    def _boom(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _boom)

    with pytest.raises(ApiError):
        _client().export("proj", language="sl")


def test_incomplete_read_is_surfaced_as_api_error(monkeypatch):
    def _boom(req, timeout=None):
        raise http.client.IncompleteRead(b"partial")

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _boom)

    with pytest.raises(ApiError):
        _client().export("proj", language="sl")


def test_non_json_200_body_is_an_api_error_not_a_json_decode_error(monkeypatch):
    """A 200 with a non-JSON body is the normal shape of an outage in front
    of the API: a proxy or WAF error page. A bare `JSONDecodeError` would
    give the customer a traceback and exit 1 instead of the exit-2 contract
    for an API failure."""

    def _fake_urlopen(req, timeout=None):
        return _FakeResponse(b"<html>Service Unavailable</html>")

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _fake_urlopen)

    with pytest.raises(ApiError):
        _client().export("proj", language="sl")
