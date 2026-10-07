"""`taia-strings status`: no locales is a config error, same as `pull` (C6),
and the happy path reports what `pull` would do next.
"""

from __future__ import annotations

from .conftest import PROJECT_ID


def test_status_with_no_locales_is_a_config_error_like_pull(base_env, repo_dir, run_cli):
    """`status` used to print an empty table and exit 0 with no locales at
    all, while `pull` already raised a `ConfigError`. Same mistake, same
    failure: exit 1, not a silent empty success.
    """
    result = run_cli(["status"], base_env)

    assert result.exit_code == 1
    assert "No locales" in result.stderr


def test_status_reports_full_export_before_any_pull(base_env, repo_dir, run_cli):
    result = run_cli(["status", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 0
    payload = result.json()
    row = next(r for r in payload["locales"] if r["locale"] == "sl")
    assert row["cursor"] is None
    assert "full export" in row["next_pull"]


def test_status_reports_delta_after_a_real_cursor_is_stored(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0

    result = run_cli(["status", "--locale", "sl", "--json"], base_env)
    assert result.exit_code == 0
    row = next(r for r in result.json()["locales"] if r["locale"] == "sl")
    assert row["cursor"] is not None
    assert "delta" in row["next_pull"]
