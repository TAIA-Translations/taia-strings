"""The safety cap on `push --archive-missing`.

A wrong --dir, source_locale or folder layout makes every key look like it left
the files. The cap refuses to archive more than half of a project's active keys
(when that is also more than 20 keys) unless --force-archive says it is meant.
"""

from __future__ import annotations

import pytest

from .conftest import PROJECT_ID
from .test_archive import _archive_posts, _en, _seed_server, _write


def _local(repo_dir, n):
    """Make the source file hold exactly n keys."""
    _write(_en(repo_dir), {f"keep.{i:02d}": {"message": f"Keep {i}"} for i in range(n)})


def _gone(n):
    return [f"gone.{i:02d}" for i in range(n)]


def _keep(n):
    return [f"keep.{i:02d}" for i in range(n)]


def test_blocked_above_the_cap_archives_nothing_and_exits_2(
    repo_dir, base_env, run_cli, fake_taia
):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert _archive_posts(fake_taia) == []
    assert not fake_taia.is_archived(PROJECT_ID, "gone.00")
    assert "refusing to archive 30 of 30 active keys" in result.stderr
    assert "--dir" in result.stderr and "--source-locale" in result.stderr
    assert "--force-archive" in result.stderr
    assert "plain `push`" in result.stderr
    # The upload itself ran and is reported; the missing keys are listed.
    assert "created=5" in result.stdout
    assert "archived=0" in result.stdout
    assert "30 keys in Taia are no longer in your files. Nothing was archived." in result.stdout


def test_small_projects_are_never_blocked(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 1)
    _seed_server(fake_taia, _gone(20))  # 20 of 20: everything, but only 20

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=20" in result.stdout
    assert fake_taia.is_archived(PROJECT_ID, "gone.00")


def test_exactly_half_is_allowed(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 21)
    _seed_server(fake_taia, _gone(21) + _keep(21))  # 21 of 42

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=21" in result.stdout


def test_one_over_half_is_blocked(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 22)
    _seed_server(fake_taia, _gone(23) + _keep(22))  # 23 of 45

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "refusing to archive 23 of 45 active keys" in result.stderr
    assert _archive_posts(fake_taia) == []


def test_twenty_one_missing_is_over_the_minimum(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(21))  # 21 of 21

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "refusing to archive 21 of 21" in result.stderr


def test_renamed_keys_are_caught_even_though_the_push_added_as_many(
    repo_dir, base_env, run_cli, fake_taia
):
    # Every key renamed: after the upload Taia holds 100 old and 100 new keys, so
    # "half" is only visible against the project as it was before the push.
    _local(repo_dir, 100)
    _seed_server(fake_taia, _gone(100))

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "refusing to archive 100 of 100 active keys" in result.stderr
    assert _archive_posts(fake_taia) == []


def test_wrong_dir_with_more_keys_than_the_project_is_caught(
    repo_dir, base_env, run_cli, fake_taia
):
    _local(repo_dir, 150)
    _seed_server(fake_taia, _gone(100))

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert _archive_posts(fake_taia) == []


def test_force_archive_overrides_the_cap(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", "--archive-missing", "--force-archive"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=30" in result.stdout
    assert fake_taia.is_archived(PROJECT_ID, "gone.29")
    assert "refusing" not in result.stderr


def test_blocked_from_toml_is_still_blocked(repo_dir, base_env, run_cli, fake_taia, tmp_path):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text("archive_missing = true\n", encoding="utf-8")

    result = run_cli(["push"], base_env, cwd=cwd)

    assert result.exit_code == 2
    assert _archive_posts(fake_taia) == []


def test_without_archive_flag_nothing_is_blocked_and_nothing_archived(
    repo_dir, base_env, run_cli, fake_taia
):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "30 keys in Taia are no longer in your files. Run push --archive" in result.stdout
    assert _archive_posts(fake_taia) == []


def test_dry_run_reports_blocked_and_changes_nothing(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))
    fake_taia.request_log.clear()

    result = run_cli(["push", "--dry-run", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "Would refuse to archive 30 of 30 active keys" in result.stdout
    assert "--force-archive" in result.stdout
    assert "Would archive 30" not in result.stdout
    assert [m for m, _, _ in fake_taia.request_log] == ["GET"]


def test_dry_run_with_force_archive_reports_it_would_archive(
    repo_dir, base_env, run_cli, fake_taia
):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", "--dry-run", "--archive-missing", "--force-archive"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "Would archive 30 key(s)" in result.stdout
    assert "refuse" not in result.stdout


def test_dry_run_json_when_blocked(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 21)
    _seed_server(fake_taia, _gone(22))

    result = run_cli(["push", "--dry-run", "--archive-missing", "--json"], base_env)

    payload = result.json()
    assert payload["archive_blocked"] is True
    assert payload["active_keys"] == 22
    assert payload["would_archive"] == 22


def test_dry_run_json_when_old_server(repo_dir, base_env, run_cli, fake_taia):
    fake_taia.state.archive_supported = False

    payload = run_cli(["push", "--dry-run", "--archive-missing", "--json"], base_env).json()

    assert payload["archive_blocked"] is False
    assert payload["active_keys"] is None


def test_json_when_blocked(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", "--archive-missing", "--json"], base_env)

    assert result.exit_code == 2
    payload = result.json()
    assert payload["archive_blocked"] is True
    assert payload["archived"] == 0
    assert payload["active_keys"] == 30
    assert payload["missing_keys"] == _gone(30)
    assert "refusing to archive" in result.stderr


def test_json_when_not_blocked(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(3))

    result = run_cli(["push", "--archive-missing", "--json"], base_env)

    payload = result.json()
    assert result.exit_code == 0
    assert payload["archive_blocked"] is False
    assert payload["archived"] == 3
    assert payload["active_keys"] == 3
    assert payload["unexpected_archived_keys"] == []


def test_json_when_forced(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", "--archive-missing", "--force-archive", "--json"], base_env)

    payload = result.json()
    assert result.exit_code == 0
    assert payload["archive_blocked"] is False
    assert payload["archived"] == 30


def test_server_archiving_keys_we_did_not_ask_for_warns(
    repo_dir, base_env, run_cli, fake_taia
):
    _seed_server(fake_taia, ["old.one"])
    # A key that is still in the files, archived by the server on its own.
    fake_taia.state.archive_also = ["homepage.title"]

    result = run_cli(["push", "--archive-missing", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "did not ask for: homepage.title" in result.stderr
    payload = result.json()
    assert payload["unexpected_archived_keys"] == ["homepage.title"]
    assert payload["archived"] == 2


def test_unexpected_archived_keys_warning_text(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one"])
    fake_taia.state.archive_also = ["homepage.title"]

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "warning: Taia says it archived 1 key(s) this push did not ask for: homepage.title" in (
        result.stderr
    )


def test_matching_archived_keys_raise_no_warning(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one", "old.two"])

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "did not ask for" not in result.stderr


def test_older_server_without_archived_keys_is_tolerated(
    repo_dir, base_env, run_cli, fake_taia
):
    _seed_server(fake_taia, ["old.one", "old.two"])
    fake_taia.state.archive_reply_names_keys = False
    fake_taia.state.archive_also = ["homepage.title"]  # cannot be detected without the field

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "did not ask for" not in result.stderr
    assert "archived=3" in result.stdout


def test_malformed_archived_keys_field_is_ignored(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Odd(real):
        def archive_keys(self, project_id, keys, reason):
            resp = super().archive_keys(project_id, keys, reason)
            resp["archived_keys"] = "old.one"
            return resp

    monkeypatch.setattr(push_mod, "TaiaClient", _Odd)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=1" in result.stdout


@pytest.mark.parametrize("flag", [[], ["--force-archive"]])
def test_force_archive_without_archive_missing_does_nothing(
    repo_dir, base_env, run_cli, fake_taia, flag
):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", *flag], base_env)

    assert result.exit_code == 0, result.stderr
    assert _archive_posts(fake_taia) == []


def test_non_string_entries_in_archived_keys_are_ignored(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Odd(real):
        def archive_keys(self, project_id, keys, reason):
            resp = super().archive_keys(project_id, keys, reason)
            resp["archived_keys"] = [{"key": "old.one"}, ["x"], 7, "old.one"]
            return resp

    monkeypatch.setattr(push_mod, "TaiaClient", _Odd)

    result = run_cli(["push", "--archive-missing", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    assert result.json()["archived"] == 1
    assert result.json()["unexpected_archived_keys"] == []


def test_unexpected_keys_survive_a_partial_archive_failure(
    repo_dir, base_env, run_cli, fake_taia
):
    _seed_server(fake_taia, [f"gone.{i:04d}" for i in range(1500)])
    fake_taia.state.fail_archive_calls = {2}
    fake_taia.state.archive_also = ["homepage.title"]

    result = run_cli(["push", "--archive-missing", "--force-archive"], base_env)

    assert result.exit_code == 2
    assert "did not ask for: homepage.title" in result.stderr


def test_old_server_without_keys_route_reports_no_active_count(
    repo_dir, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.state.archive_supported = False

    result = run_cli(["push", "--archive-missing", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    assert result.json()["active_keys"] is None
    assert result.json()["archive_blocked"] is False


def _fail_first_listing(monkeypatch):
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    real = push_mod.TaiaClient
    calls = []

    class _Flaky(real):
        def list_keys(self, project_id, state="active"):
            calls.append(1)
            if len(calls) == 1:
                raise ApiError("GET failed (503)", None, 503)
            return super().list_keys(project_id, state=state)

    monkeypatch.setattr(push_mod, "TaiaClient", _Flaky)


def test_failed_read_before_upload_fails_closed_on_renamed_keys(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    _local(repo_dir, 100)
    _seed_server(fake_taia, _gone(100))
    _fail_first_listing(monkeypatch)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "could not be read" in result.stderr
    assert "could not read the project's key count" in result.stderr
    assert _archive_posts(fake_taia) == []


def test_failed_read_before_upload_still_allows_a_small_archive(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(20))
    _fail_first_listing(monkeypatch)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=20" in result.stdout


def test_active_keys_is_only_reported_when_archiving_was_asked_for(
    repo_dir, base_env, run_cli, fake_taia
):
    _local(repo_dir, 10)
    _seed_server(fake_taia, _gone(3))

    plain = run_cli(["push", "--json"], base_env).json()
    asked = run_cli(["push", "--archive-missing", "--json"], base_env).json()

    assert plain["active_keys"] is None
    assert asked["active_keys"] == 13  # second run: the first push already added the 10


def test_force_archive_skips_the_pre_upload_read(repo_dir, base_env, run_cli, fake_taia):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))
    fake_taia.request_log.clear()

    result = run_cli(["push", "--archive-missing", "--force-archive"], base_env)

    assert result.exit_code == 0, result.stderr
    # One listing, after the upload; none before it.
    gets = [i for i, (m, p, _) in enumerate(fake_taia.request_log) if m == "GET"]
    posts = [i for i, (m, p, _) in enumerate(fake_taia.request_log) if "segments/batch" in p]
    assert len(gets) == 1 and gets[0] > posts[0]
    assert "could not read" not in result.stderr


def _theme_project(repo_dir, fake_taia):
    theme = [f"theme.Key{i:02d}" for i in range(25)]
    _write(
        _en(repo_dir),
        {**{k: {"message": k} for k in _keep(2)}, **{k: {"message": k} for k in theme}},
    )
    _seed_server(fake_taia, theme)


def test_blocked_error_mentions_include_theme_when_theme_keys_are_missing(
    repo_dir, base_env, run_cli, fake_taia
):
    _theme_project(repo_dir, fake_taia)

    result = run_cli(["push", "--theme", "skip", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "25 of them are theme.* keys this push leaves out" in result.stderr
    assert "--include-theme" in result.stderr


def test_blocked_dry_run_mentions_include_theme(repo_dir, base_env, run_cli, fake_taia):
    _theme_project(repo_dir, fake_taia)

    result = run_cli(["push", "--theme", "skip", "--dry-run", "--archive-missing"], base_env)

    assert "Would refuse to archive 25" in result.stdout
    assert "25 of them are theme.* keys this push leaves out" in result.stdout


def test_blocked_error_has_no_theme_hint_without_theme_keys(
    repo_dir, base_env, run_cli, fake_taia
):
    _local(repo_dir, 5)
    _seed_server(fake_taia, _gone(30))

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "theme" not in result.stderr
