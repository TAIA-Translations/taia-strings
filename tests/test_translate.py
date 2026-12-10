"""#408: `taia-strings translate`, the middle step of push -> translate -> approve -> pull."""

from __future__ import annotations

import json

import pytest

from .conftest import API_KEY, PROJECT_ID


def _setup(base_env, run_cli, fake_taia, languages=("de", "sl")):
    for lang in languages:
        fake_taia.add_job(PROJECT_ID, lang)
    assert run_cli(["push"], base_env).exit_code == 0


def _translate_requests(fake_taia):
    return [(p, b) for m, p, b in fake_taia.request_log if m == "POST" and p.endswith("/translate")]


def test_translate_reports_per_language_counts_and_credits(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate"], base_env)

    assert result.exit_code == 0, result.stderr
    out = result.stdout
    assert "de: translated 12" in out
    assert "sl: translated 12" in out
    assert "credits: 240 charged, 0 refunded" in out
    assert "translation_version=" in out


def test_translate_calls_the_route_with_the_api_key_header_and_empty_body(
    base_env, run_cli, fake_taia
):
    """The fake rejects anything but `Authorization: Api-Key <key>` with 401."""
    _setup(base_env, run_cli, fake_taia)

    run_cli(["translate"], base_env)

    [(path, body)] = _translate_requests(fake_taia)
    assert path == f"/api/v1/strings/{PROJECT_ID}/translate"
    assert body == {}


def test_translate_sends_the_locale_filter_and_engine(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate", "--locale", "sl", "--engine", "advanced"], base_env)

    assert result.exit_code == 0, result.stderr
    [(_, body)] = _translate_requests(fake_taia)
    assert body == {"target_languages": ["sl"], "engine": "claude-sonnet"}
    assert "de:" not in result.stdout
    assert "sl: translated 12" in result.stdout


def test_translate_maps_docusaurus_locales_through_locale_map(
    base_env, run_cli, fake_taia, tmp_path
):
    _setup(base_env, run_cli, fake_taia, languages=("pt",))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text(
        'locales = ["pt-BR", "pt-PT"]\n[locale_map]\n"pt-BR" = "pt"\n"pt-PT" = "pt"\n',
        encoding="utf-8",
    )

    result = run_cli(["translate"], base_env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    [(_, body)] = _translate_requests(fake_taia)
    assert body == {"target_languages": ["pt"]}
    assert "pt: translated 12" in result.stdout


def test_translate_with_nothing_pending_is_a_clean_zero(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)
    run_cli(["translate"], base_env)

    result = run_cli(["translate"], base_env)

    assert result.exit_code == 0
    assert "Nothing was translated." in result.stdout
    assert "credits: 0 charged" in result.stdout


def test_translate_json_prints_the_server_object(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia, languages=("de",))

    result = run_cli(["translate", "--json"], base_env)

    data = result.json()
    assert data["translated"] == {"de": 12}
    assert data["credits_deducted"] == 120
    assert data["failed"] == {}


def test_partial_failure_prints_everything_and_exits_2(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)
    fake_taia.state.engine_fails.add("sl")

    result = run_cli(["translate"], base_env)

    assert result.exit_code == 2
    assert "de: translated 12" in result.stdout
    assert "credits: 120 charged" in result.stdout
    assert "failed: sl: engine_error" in result.stderr
    assert "1 language(s) failed" in result.stderr


def test_total_failure_402_still_reports_credits_and_exits_2(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)
    fake_taia.state.out_of_credits = True

    result = run_cli(["translate"], base_env)

    assert result.exit_code == 2
    assert "Insufficient credits" in result.stderr
    assert "Nothing was translated." in result.stdout
    assert "credits: 0 charged, 0 refunded" in result.stdout
    assert "failed: de: insufficient_credits" in result.stderr


def test_unusable_is_reported_but_is_not_a_failure(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia, languages=("de",))
    fake_taia.state.unusable.add("de")

    result = run_cli(["translate"], base_env)

    assert result.exit_code == 0
    assert "unusable: de: 12 string(s)" in result.stderr
    assert "credits: 0 charged, 120 refunded" in result.stdout


@pytest.mark.parametrize(
    "given,sent",
    [
        ("standard", "basic"),
        ("advanced", "claude-sonnet"),
        ("premium", "claude-opus"),
        ("Premium", "claude-opus"),
        ("ADVANCED", "claude-sonnet"),
        ("basic", "basic"),
    ],
)
def test_engine_levels_map_to_server_ids(given, sent, base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate", "--locale", "sl", "--engine", given], base_env)

    assert result.exit_code == 0
    [(_, body)] = _translate_requests(fake_taia)
    assert body["engine"] == sent


@pytest.mark.parametrize("value", ["bogus", "claude-sonnet", "claude-opus", "standard "])
def test_unknown_engine_is_refused_before_any_request(value, base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate", "--engine", value], base_env)

    assert result.exit_code == 2
    assert f"Unknown engine '{value}'. Use standard, advanced or premium." in result.stderr
    assert _translate_requests(fake_taia) == []


def test_no_engine_sends_none(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)

    run_cli(["translate", "--locale", "sl"], base_env)

    [(_, body)] = _translate_requests(fake_taia)
    assert "engine" not in body


def test_translate_with_a_wrong_key_exits_2_without_leaking_it(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)
    env = {**base_env, "TAIA_API_KEY": "wrong-key-xyz"}

    result = run_cli(["translate"], env)

    assert result.exit_code == 2
    assert "wrong-key-xyz" not in result.stdout + result.stderr
    assert API_KEY not in result.stdout + result.stderr


def test_the_whole_loop_push_translate_approve_pull(base_env, repo_dir, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia, languages=("de",))
    run_cli(["translate"], base_env)
    fake_taia.approve(PROJECT_ID, "homepage.title", "de")

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.exit_code == 0, result.stderr
    de = json.loads((repo_dir / "i18n" / "de" / "code.json").read_text(encoding="utf-8"))
    assert de == {"homepage.title": {"message": "[de] Translate anything"}}


def test_one_request_per_language_so_each_stays_under_the_proxy_limit(
    base_env, run_cli, fake_taia
):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate", "--locale", "de", "--locale", "sl"], base_env)

    bodies = [b for _, b in _translate_requests(fake_taia)]
    assert bodies == [{"target_languages": ["de"]}, {"target_languages": ["sl"]}]
    assert "credits: 240 charged, 0 refunded" in result.stdout


def test_a_failed_language_does_not_stop_the_next_one(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)
    fake_taia.state.engine_fails.add("de")

    result = run_cli(["translate", "--locale", "de", "--locale", "sl"], base_env)

    assert result.exit_code == 2
    assert "sl: translated 12" in result.stdout
    assert "failed: de: engine_error" in result.stderr


def test_a_locale_with_no_job_warns_instead_of_looking_like_a_clean_run(
    base_env, run_cli, fake_taia
):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate", "--locale", "fr-FR"], base_env)

    assert "nothing came back for fr-FR" in result.stderr
    assert "locale_map" in result.stderr


def test_a_gateway_timeout_without_a_body_says_not_to_retry_blindly(
    base_env, run_cli, fake_taia, monkeypatch
):
    import urllib.error

    import taia_strings.api as api_mod

    def _504(req, *a, **kw):
        raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, None)

    _setup(base_env, run_cli, fake_taia)
    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _504)

    result = run_cli(["translate", "--locale", "de"], base_env)

    assert result.exit_code == 2
    assert "may still be translating" in result.stderr


def test_translate_waits_up_to_290s_but_other_calls_keep_the_default(
    base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.api as api_mod

    timeouts = []
    real = api_mod.urllib.request.urlopen

    def _spy(req, *a, **kw):
        timeouts.append((req.full_url.rsplit("/", 1)[-1], kw.get("timeout")))
        return real(req, *a, **kw)

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _spy)
    _setup(base_env, run_cli, fake_taia, languages=("de",))
    run_cli(["translate", "--locale", "de"], base_env)

    assert ("translate", 290.0) in timeouts
    assert ("batch", 60.0) in timeouts


def test_no_locales_warns_about_the_single_big_request(base_env, run_cli, fake_taia):
    _setup(base_env, run_cli, fake_taia)

    result = run_cli(["translate"], base_env)

    assert "one request" in result.stderr


def test_a_4xx_stops_the_loop_instead_of_repeating_the_error_per_language(
    base_env, run_cli, fake_taia
):
    _setup(base_env, run_cli, fake_taia)

    fake_taia.state.known_engines = {"nothing"}  # the server answers 400 to every engine
    argv = ["translate", "--locale", "de", "--locale", "sl", "--engine", "standard"]
    result = run_cli(argv, base_env)

    assert result.exit_code == 2
    assert len(_translate_requests(fake_taia)) == 1


def test_json_credits_are_null_when_no_call_returned_a_report(
    base_env, run_cli, fake_taia, monkeypatch
):
    import urllib.error

    import taia_strings.api as api_mod

    _setup(base_env, run_cli, fake_taia)

    def _504(req, *a, **kw):
        raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, None)

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _504)
    result = run_cli(["translate", "--locale", "de", "--json"], base_env)

    assert result.exit_code == 2
    assert result.json()["credits_deducted"] is None


def test_409_already_running_is_printed_once_per_language_and_exits_2(
    base_env, run_cli, fake_taia
):
    """taia-ops #416: another run holds the language. Report it, do not retry, go on."""
    _setup(base_env, run_cli, fake_taia)
    fake_taia.state.already_running.add("de")

    result = run_cli(["translate", "--locale", "de", "--locale", "sl"], base_env)

    assert result.exit_code == 2
    assert "failed (409): translate_in_progress" in result.stderr
    assert (
        "failed: de: already_running; another translate is still running for it, "
        "wait for it to finish (nothing charged)"
    ) in result.stderr
    assert "1 language(s) failed" in result.stderr
    assert "may still be translating" not in result.stderr
    assert "sl: translated 12" in result.stdout
    bodies = [b for _, b in _translate_requests(fake_taia)]
    assert bodies == [{"target_languages": ["de"]}, {"target_languages": ["sl"]}]
