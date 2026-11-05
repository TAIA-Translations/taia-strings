"""A plan-limit refusal (taia-ops #629) reaches a CI log as one readable line.

The server answers 402 with `{error: "strings_limit" | "languages_limit",
message, limit, used, requested, plan}`. The code alone ("strings_limit")
tells a customer whose pipeline just went red nothing; the line must carry the
server's sentence naming the plan and the limit, exit 2, and no traceback.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

import taia_strings.api as api_mod

_BODY = {
    "error": "strings_limit",
    "message": ("This push adds 12 new string(s), and the free plan allows 1,000 across "
                "your Strings projects (995 in use). Archive keys you no longer use or "
                "upgrade your plan."),
    "limit": 1000,
    "used": 995,
    "requested": 12,
    "plan": "free",
}


def _refuse(body: dict):
    def _urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url, 402, "Payment Required", {}, io.BytesIO(json.dumps(body).encode()))
    return _urlopen


def test_push_refused_by_the_strings_limit_prints_the_servers_sentence(
        base_env, repo_dir, run_cli, monkeypatch):
    (repo_dir / "i18n" / "en" / "code.json").write_text(
        json.dumps({"a": {"message": "A"}}), encoding="utf-8")
    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _refuse(_BODY))

    result = run_cli(["push"], base_env)

    assert result.exit_code == 2
    assert "Traceback" not in result.stderr
    error_lines = [ln for ln in result.stderr.splitlines() if ln.startswith("error:")]
    assert len(error_lines) == 1, result.stderr
    assert "(402)" in error_lines[0]
    assert "strings_limit: This push adds 12 new string(s), and the free plan allows 1,000" \
        in error_lines[0]


@pytest.mark.parametrize("code", ["strings_limit", "languages_limit"])
def test_both_limit_codes_carry_the_message(code):
    body = {**_BODY, "error": code, "message": "The free plan allows 3 target language(s)."}
    e = urllib.error.HTTPError("http://x/y", 402, "Payment Required", {},
                               io.BytesIO(json.dumps(body).encode()))
    message, payload = api_mod._error_from_http_error(e)
    assert message == f"{code}: The free plan allows 3 target language(s)."
    assert payload["plan"] == "free"


def test_other_errors_keep_the_bare_code():
    body = {"error": "Invalid language code: xx", "message": "see /api/v1/languages"}
    e = urllib.error.HTTPError("http://x/y", 400, "Bad Request", {},
                               io.BytesIO(json.dumps(body).encode()))
    message, _ = api_mod._error_from_http_error(e)
    assert message == "Invalid language code: xx"


@pytest.mark.parametrize("message", ["", "   ", None, 42])
def test_a_limit_code_without_a_usable_message_keeps_the_bare_code(message):
    body = {**_BODY, "message": message}
    e = urllib.error.HTTPError("http://x/y", 402, "Payment Required", {},
                               io.BytesIO(json.dumps(body).encode()))
    text, _ = api_mod._error_from_http_error(e)
    assert text == "strings_limit"


def test_is_plan_limit_only_for_a_limit_code_with_its_sentence():
    assert api_mod.is_plan_limit(_BODY)
    assert not api_mod.is_plan_limit({**_BODY, "message": ""})
    assert not api_mod.is_plan_limit({"error": "Insufficient credits", "message": "x"})
    assert not api_mod.is_plan_limit(None)
