"""API key resolution: every source is trimmed, then chosen (taia-ops #665 review)."""

from __future__ import annotations

import pytest

from .conftest import API_KEY, PROJECT_ID


def _toml(tmp_path, body):
    (tmp_path / "taia-strings.toml").write_text(body, encoding="utf-8")
    return tmp_path


def _no_env_key(base_env):
    return {**base_env, "TAIA_API_KEY": ""}


@pytest.mark.parametrize("value", ["12345", "true", "1.5", "[1]"])
def test_a_non_string_toml_api_key_is_a_config_error(base_env, run_cli, tmp_path, value):
    cwd = _toml(tmp_path, f"api_key = {value}\n")

    result = run_cli(["status", "--locale", "de"], base_env, cwd=cwd)

    assert result.exit_code == 1
    assert "api_key in taia-strings.toml must be a string" in result.stderr


@pytest.mark.parametrize(
    "literal",
    [f'"  {API_KEY}\\n"', f'"""{API_KEY}\n"""', f"'''\n{API_KEY}\n'''"],
    ids=["padded", "multiline-basic", "multiline-literal"],
)
def test_a_toml_key_is_trimmed(base_env, run_cli, tmp_path, fake_taia, literal):
    cwd = _toml(tmp_path, f"api_key = {literal}\n")

    result = run_cli(["status", "--locale", "de"], _no_env_key(base_env), cwd=cwd)

    assert result.exit_code == 0, result.stderr
    assert "api_key found in taia-strings.toml" in result.stderr
    assert API_KEY not in result.stdout + result.stderr
    assert fake_taia.request_log  # sent with the trimmed key: auth passed


def test_a_whitespace_only_flag_falls_through_to_the_env_key(base_env, run_cli, fake_taia):
    result = run_cli(["status", "--locale", "de", "--api-key", " \n"], base_env)

    assert result.exit_code == 0, result.stderr
    assert fake_taia.request_log


def test_a_padded_flag_key_is_trimmed_and_wins_over_env(base_env, run_cli, fake_taia):
    env = {**base_env, "TAIA_API_KEY": "wrong-key"}

    result = run_cli(["status", "--locale", "de", "--api-key", f"  {API_KEY}\r\n"], env)

    assert result.exit_code == 0, result.stderr
    assert fake_taia.request_log


def test_a_whitespace_only_toml_key_is_missing(base_env, run_cli, tmp_path):
    cwd = _toml(tmp_path, 'api_key = "  "\n')

    result = run_cli(["status", "--locale", "de"], _no_env_key(base_env), cwd=cwd)

    assert result.exit_code == 1
    assert "Missing API key" in result.stderr


def test_a_nul_in_a_toml_key_is_refused_and_never_printed(
    base_env, run_cli, tmp_path, fake_taia
):
    cwd = _toml(tmp_path, 'api_key = "tk_live_\\u0000X"\n')

    result = run_cli(["status", "--locale", "de"], _no_env_key(base_env), cwd=cwd)

    out = result.stdout + result.stderr
    assert "cannot be sent in a header" in out
    assert "tk_live" not in out
    assert fake_taia.request_log == []


def test_translate_with_an_interior_newline_key_is_refused_and_never_printed(
    base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")
    env = {**base_env, "TAIA_API_KEY": "tk_live_A\nB"}

    result = run_cli(["translate", "--locale", "de"], env)

    out = result.stdout + result.stderr
    assert result.exit_code == 2
    assert "cannot be sent in a header" in out
    assert "tk_live" not in out
    assert fake_taia.request_log == []
