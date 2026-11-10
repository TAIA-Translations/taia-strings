"""Key archiving: `push` reports keys that left the files, `--archive-missing` archives them.

The CLI never deletes. A key that is in Taia but not in the files is archived
(kept for the record and for reuse) and comes back on its own when a later push
sends it again.
"""

from __future__ import annotations

import json

import pytest

from .conftest import PROJECT_ID


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _en(repo_dir):
    return repo_dir / "i18n" / "en" / "code.json"


def _local_keys(repo_dir):
    return set(_read(_en(repo_dir)))


def _seed_server(fake_taia, keys):
    """Keys that exist in Taia, as an earlier push would have left them."""
    fake_taia.add_job(PROJECT_ID, "de")
    for k in keys:
        fake_taia.set_translation(PROJECT_ID, k, "de", f"de:{k}")


def _archive_posts(fake_taia):
    return [b for m, p, b in fake_taia.request_log if m == "POST" and p.endswith("/keys/archive")]


def _key_gets(fake_taia):
    return [p for m, p, _ in fake_taia.request_log if m == "GET" and "/keys" in p]


def test_push_reports_missing_keys_and_archives_nothing(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one", "old.two"])

    result = run_cli(["push"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "2 keys in Taia are no longer in your files." in result.stdout
    assert "Run push --archive-missing to archive them." in result.stdout
    assert "  old.one" in result.stdout and "  old.two" in result.stdout
    assert _archive_posts(fake_taia) == []
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_push_with_nothing_missing_prints_no_notice(repo_dir, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")

    result = run_cli(["push"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "no longer in your files" not in result.stdout
    assert len(_key_gets(fake_taia)) == 1


def test_missing_list_is_capped_at_ten_with_and_n_more(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, [f"gone.{i:02d}" for i in range(12)])

    result = run_cli(["push"], base_env)

    assert "12 keys in Taia are no longer in your files." in result.stdout
    assert "  gone.00" in result.stdout and "  gone.09" in result.stdout
    assert "gone.10" not in result.stdout
    assert "  and 2 more" in result.stdout


def test_archive_missing_archives_and_prints_count(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one", "old.two"])

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=2" in result.stdout
    assert "Run push --archive-missing" not in result.stdout
    assert fake_taia.is_archived(PROJECT_ID, "old.one")
    assert fake_taia.is_archived(PROJECT_ID, "old.two")
    assert _archive_posts(fake_taia) == [
        {"keys": ["old.one", "old.two"], "reason": "removed_from_source"}
    ]
    # Nothing that is still in the files was touched.
    for key in _local_keys(repo_dir):
        assert not fake_taia.is_archived(PROJECT_ID, key)


def test_archive_missing_prints_translation_version_from_archive_call(
    repo_dir, base_env, run_cli, fake_taia
):
    _seed_server(fake_taia, ["old.one"])

    result = run_cli(["push", "--archive-missing"], base_env)

    assert f"translation_version={fake_taia.current_version(PROJECT_ID)}" in result.stdout


def test_archive_missing_from_toml(repo_dir, base_env, run_cli, fake_taia, tmp_path):
    _seed_server(fake_taia, ["old.one"])
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text("archive_missing = true\n", encoding="utf-8")

    result = run_cli(["push"], base_env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    assert "archived=1" in result.stdout
    assert fake_taia.is_archived(PROJECT_ID, "old.one")


def test_archive_missing_in_toml_must_be_a_bool(repo_dir, base_env, run_cli, fake_taia, tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text('archive_missing = "yes"\n', encoding="utf-8")

    result = run_cli(["push"], base_env, cwd=cwd)

    assert result.exit_code == 1
    assert "archive_missing" in result.stderr


def test_archive_batches_of_1000(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, [f"gone.{i:04d}" for i in range(2300)])

    result = run_cli(["push", "--archive-missing", "--force-archive"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=2300" in result.stdout
    assert [len(b["keys"]) for b in _archive_posts(fake_taia)] == [1000, 1000, 300]
    assert "  and 2290 more" in result.stdout


def test_dry_run_without_archive_flag_makes_no_request(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one"])
    fake_taia.request_log.clear()

    result = run_cli(["push", "--dry-run"], base_env)

    assert result.exit_code == 0, result.stderr
    assert fake_taia.request_log == []


def test_dry_run_with_archive_missing_only_reports(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one", "old.two"])
    fake_taia.request_log.clear()

    result = run_cli(["push", "--dry-run", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "Would archive 2 key(s) that are no longer in your files:" in result.stdout
    assert [m for m, _, _ in fake_taia.request_log] == ["GET"]
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_dry_run_json_lists_missing_keys(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one"])

    result = run_cli(["push", "--dry-run", "--archive-missing", "--json"], base_env)

    payload = result.json()
    assert payload["dry_run"] is True
    assert payload["missing_keys"] == ["old.one"]
    assert payload["would_archive"] == 1


def test_old_server_404_continues_with_one_line_and_exit_0(repo_dir, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.state.archive_supported = False

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert result.stderr.count("does not support archiving keys yet") == 1
    assert "created=" in result.stdout
    assert _archive_posts(fake_taia) == []


def test_old_server_json_says_so(repo_dir, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.state.archive_supported = False

    result = run_cli(["push", "--json"], base_env)

    assert result.exit_code == 0
    payload = result.json()
    assert payload["archive_supported"] is False
    assert payload["missing_keys"] is None


def test_theme_keys_left_out_of_push_count_as_missing_and_say_so(
    repo_dir, base_env, run_cli, fake_taia
):
    en = _read(_en(repo_dir))
    _write(
        _en(repo_dir),
        {**en, "theme.CodeBlock.copy": {"message": "Copy"}, "theme.Other.x": {"message": "X"}},
    )
    _seed_server(fake_taia, ["theme.CodeBlock.copy", "theme.Other.x", "old.one"])

    result = run_cli(["push", "--theme", "skip"], base_env)

    assert "3 keys in Taia are no longer in your files." in result.stdout
    assert "2 of them are theme.* keys this push leaves out" in result.stdout
    assert "--include-theme" in result.stdout


def test_include_theme_keeps_theme_keys_out_of_the_missing_list(
    repo_dir, base_env, run_cli, fake_taia
):
    en = _read(_en(repo_dir))
    _write(_en(repo_dir), {**en, "theme.CodeBlock.copy": {"message": "Copy"}})
    _seed_server(fake_taia, ["theme.CodeBlock.copy"])

    result = run_cli(["push", "--include-theme", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert not fake_taia.is_archived(PROJECT_ID, "theme.CodeBlock.copy")
    assert _archive_posts(fake_taia) == []


def test_archive_missing_archives_theme_keys_a_default_push_leaves_out(
    repo_dir, base_env, run_cli, fake_taia
):
    en = _read(_en(repo_dir))
    _write(_en(repo_dir), {**en, "theme.CodeBlock.copy": {"message": "Copy"}})
    _seed_server(fake_taia, ["theme.CodeBlock.copy"])

    result = run_cli(["push", "--theme", "skip", "--archive-missing"], base_env)

    assert "archived=1" in result.stdout
    assert fake_taia.is_archived(PROJECT_ID, "theme.CodeBlock.copy")


NAVBAR = "docusaurus-theme-classic/navbar.json"
FOOTER = "docusaurus-theme-classic/footer.json"


def test_multi_file_keys_use_push_identity(repo_dir, base_env, run_cli, fake_taia):
    en = repo_dir / "i18n" / "en"
    _write(en / NAVBAR, {"title": {"message": "Volta Air"}, "item.a": {"message": "A"}})
    _write(en / FOOTER, {"title": {"message": "Footer"}})
    _seed_server(
        fake_taia,
        [
            f"{NAVBAR}#title",  # still in the files
            f"{FOOTER}#title",  # still in the files
            f"{NAVBAR}#item.gone",  # key left a file that still exists
            "docusaurus-plugin-content-docs/current.json#version.label",  # file left
            "title",  # a bare `title` is a code.json key; only navbar's `title` is local
        ],
    )

    result = run_cli(["push", "--archive-missing", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    archived = _archive_posts(fake_taia)[0]["keys"]
    assert sorted(archived) == sorted(
        [
            f"{NAVBAR}#item.gone",
            "docusaurus-plugin-content-docs/current.json#version.label",
            "title",
        ]
    )
    assert result.json()["archived"] == 3
    assert not fake_taia.is_archived(PROJECT_ID, f"{NAVBAR}#title")
    assert not fake_taia.is_archived(PROJECT_ID, f"{FOOTER}#title")


def test_push_failure_means_no_archive(repo_dir, base_env, run_cli, fake_taia, monkeypatch):
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Failing(real):
        def push_batch(self, project_id, segments):
            raise ApiError("POST failed (500): boom", None, 500)

    monkeypatch.setattr(push_mod, "TaiaClient", _Failing)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    # Only the read taken before the upload (project size for the archive cap).
    assert len(_key_gets(fake_taia)) == 1
    assert _archive_posts(fake_taia) == []
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_partial_push_failure_on_a_later_chunk_means_no_archive(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient
    calls = []

    class _FailSecond(real):
        def push_batch(self, project_id, segments):
            calls.append(1)
            if len(calls) == 2:
                raise ApiError("POST failed (500): boom", None, 500)
            return super().push_batch(project_id, segments)

    monkeypatch.setattr(push_mod, "TaiaClient", _FailSecond)

    result = run_cli(["push", "--archive-missing", "--chunk-size", "1"], base_env)

    assert result.exit_code == 2
    assert _archive_posts(fake_taia) == []
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_skipped_entries_mean_no_check_and_no_archive(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Skipping(real):
        def push_batch(self, project_id, segments):
            resp = super().push_batch(project_id, segments)
            resp["skipped"] = [{"key": "x", "reason": "nope"}]
            return resp

    monkeypatch.setattr(push_mod, "TaiaClient", _Skipping)

    result = run_cli(["push", "--archive-missing", "--allow-skipped", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "nothing was archived" in result.stderr
    assert result.json()["missing_keys"] is None
    assert _archive_posts(fake_taia) == []
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_archive_failure_midway_reports_partial_count_and_exits_2(
    repo_dir, base_env, run_cli, fake_taia
):
    _seed_server(fake_taia, [f"gone.{i:04d}" for i in range(1500)])
    fake_taia.state.fail_archive_calls = {2}

    result = run_cli(["push", "--archive-missing", "--force-archive"], base_env)

    assert result.exit_code == 2
    assert "archiving failed after 1000 of 1500 key(s)" in result.stderr
    assert "archived=1000" in result.stdout


def test_listing_failure_after_clean_push_exits_2(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    fake_taia.add_job(PROJECT_ID, "de")
    real = push_mod.TaiaClient

    class _NoList(real):
        def list_keys(self, project_id, state="active"):
            raise ApiError("GET failed (500): boom", None, 500)

    monkeypatch.setattr(push_mod, "TaiaClient", _NoList)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "created=" in result.stdout
    assert "listing the keys in Taia failed" in result.stderr


def test_json_output_has_missing_keys_and_archived(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one", "old.two"])

    report_only = run_cli(["push", "--json"], base_env).json()
    assert report_only["missing_keys"] == ["old.one", "old.two"]
    assert report_only["archived"] == 0
    assert report_only["archive_supported"] is True

    archived = run_cli(["push", "--archive-missing", "--json"], base_env).json()
    assert archived["missing_keys"] == ["old.one", "old.two"]
    assert archived["archived"] == 2


def test_second_archive_run_finds_nothing_left(repo_dir, base_env, run_cli, fake_taia):
    _seed_server(fake_taia, ["old.one"])
    run_cli(["push", "--archive-missing"], base_env)

    again = run_cli(["push", "--archive-missing"], base_env)

    assert again.exit_code == 0
    assert "archived=0" in again.stdout
    assert len(_archive_posts(fake_taia)) == 1


# -- round trip with pull ----------------------------------------------------


def test_archived_key_returns_when_it_comes_back_in_the_files(
    repo_dir, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")
    run_cli(["push"], base_env)
    en = _read(_en(repo_dir))
    removed = dict(en)
    gone = next(iter(removed))
    del removed[gone]
    _write(_en(repo_dir), removed)

    run_cli(["push", "--archive-missing"], base_env)
    assert fake_taia.is_archived(PROJECT_ID, gone)

    _write(_en(repo_dir), en)
    again = run_cli(["push"], base_env)

    assert again.exit_code == 0, again.stderr
    assert not fake_taia.is_archived(PROJECT_ID, gone)
    assert "no longer in your files" not in again.stdout


def test_pull_reports_archived_key_like_a_removal_and_keeps_the_local_translation(
    repo_dir, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "kept.key", "sl", "Ostane", status="approved")
    first = run_cli(["pull", "--locale", "sl"], base_env)
    assert first.exit_code == 0, first.stderr
    sl = repo_dir / "i18n" / "sl" / "code.json"
    assert _read(sl)["kept.key"]["message"] == "Ostane"

    fake_taia.archive_key(PROJECT_ID, "kept.key")
    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    assert result.json()["sl"]["reported_removed"] == 1
    assert "kept.key" in result.stderr
    assert "archived in Taia" in result.stderr
    # The user still has this translation in their file; pull must not touch it.
    assert _read(sl)["kept.key"]["message"] == "Ostane"


def test_full_pull_leaves_archived_keys_out_but_does_not_delete_them_locally(
    repo_dir, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "kept.key", "sl", "Ostane", status="approved")
    run_cli(["pull", "--locale", "sl"], base_env)
    fake_taia.archive_key(PROJECT_ID, "kept.key")

    result = run_cli(["pull", "--locale", "sl", "--full"], base_env)

    assert result.exit_code == 0, result.stderr
    sl = repo_dir / "i18n" / "sl" / "code.json"
    assert _read(sl)["kept.key"]["message"] == "Ostane"


# -- review round 1 ----------------------------------------------------------


def test_key_list_in_another_shape_archives_nothing(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Prefixed(real):
        def list_keys(self, project_id, state="active"):
            resp = super().list_keys(project_id, state)
            for item in resp["keys"]:
                item["key"] = "job1:" + item["key"]
            return resp

    monkeypatch.setattr(push_mod, "TaiaClient", _Prefixed)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 2
    assert "nothing was archived" in result.stderr
    assert _archive_posts(fake_taia) == []
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_key_list_in_another_shape_is_only_a_warning_without_the_flag(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Prefixed(real):
        def list_keys(self, project_id, state="active"):
            resp = super().list_keys(project_id, state)
            resp["keys"] = [{**i, "key": "job1:" + i["key"]} for i in resp["keys"]]
            return resp

    monkeypatch.setattr(push_mod, "TaiaClient", _Prefixed)

    result = run_cli(["push", "--json"], base_env)

    assert result.exit_code == 0
    assert result.json()["missing_keys"] is None
    assert "cannot be compared" in result.stderr


def test_listing_failure_without_the_flag_does_not_fail_the_push(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    fake_taia.add_job(PROJECT_ID, "de")
    real = push_mod.TaiaClient

    class _NoList(real):
        def list_keys(self, project_id, state="active"):
            raise ApiError("GET failed (403): no", None, 403)

    monkeypatch.setattr(push_mod, "TaiaClient", _NoList)

    result = run_cli(["push"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "created=" in result.stdout
    assert "check for keys that left your files was skipped" in result.stderr


def test_no_archive_missing_overrides_the_toml(repo_dir, base_env, run_cli, fake_taia, tmp_path):
    _seed_server(fake_taia, ["old.one"])
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text("archive_missing = true\n", encoding="utf-8")

    result = run_cli(["push", "--no-archive-missing"], base_env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    assert "Run push --archive-missing to archive them." in result.stdout
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_already_archived_and_not_found_are_reported(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one", "old.two"])
    real = push_mod.TaiaClient

    class _Reply(real):
        def archive_keys(self, project_id, keys, reason="removed_from_source"):
            super().archive_keys(project_id, keys, reason)
            return {
                "archived": 1,
                "already_archived": 1,
                "not_found": ["old.two"],
                "translation_version": 99,
            }

    monkeypatch.setattr(push_mod, "TaiaClient", _Reply)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert "archived=1" in result.stdout
    assert "already_archived=1" in result.stdout
    assert "translation_version=99" in result.stdout
    assert "not found in Taia when archiving: old.two" in result.stderr


def test_malformed_archive_reply_still_reports(repo_dir, base_env, run_cli, fake_taia, monkeypatch):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Odd(real):
        def archive_keys(self, project_id, keys, reason="removed_from_source"):
            super().archive_keys(project_id, keys, reason)
            return {"archived": ["old.one"], "not_found": "x"}

    monkeypatch.setattr(push_mod, "TaiaClient", _Odd)

    result = run_cli(["push", "--archive-missing"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "archived=1" in result.stdout


def test_json_on_the_failed_check_paths_still_carries_the_archive_fields(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _Down(real):
        def list_keys(self, project_id, state="active"):
            raise ApiError("GET failed (500): boom", None, 500)

    monkeypatch.setattr(push_mod, "TaiaClient", _Down)
    result = run_cli(["push", "--archive-missing", "--json"], base_env)
    assert result.exit_code == 2
    payload = result.json()
    assert payload["missing_keys"] is None and payload["archived"] == 0

    class _Mangled(real):
        def list_keys(self, project_id, state="active"):
            resp = super().list_keys(project_id, state)
            resp["keys"] = []
            return resp

    monkeypatch.setattr(push_mod, "TaiaClient", _Mangled)
    result = run_cli(["push", "--archive-missing", "--json"], base_env)
    assert result.exit_code == 2
    assert result.json()["missing_keys"] is None


@pytest.mark.parametrize("flag", [[], ["--archive-missing"]])
def test_non_object_key_list_never_crashes_the_cli(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch, flag
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _List(real):
        def list_keys(self, project_id, state="active"):
            return []

    monkeypatch.setattr(push_mod, "TaiaClient", _List)
    result = run_cli(["push", *flag], base_env)
    assert result.exit_code == (2 if flag else 0), result.stderr
    assert "created=" in result.stdout
    assert not fake_taia.is_archived(PROJECT_ID, "old.one")


def test_non_object_archive_reply_exits_2_with_a_report(
    repo_dir, base_env, run_cli, fake_taia, monkeypatch
):
    import taia_strings.commands.push as push_mod

    _seed_server(fake_taia, ["old.one"])
    real = push_mod.TaiaClient

    class _List(real):
        def archive_keys(self, project_id, keys, reason="removed_from_source"):
            super().archive_keys(project_id, keys, reason)
            return []

    monkeypatch.setattr(push_mod, "TaiaClient", _List)
    result = run_cli(["push", "--archive-missing", "--json"], base_env)
    assert result.exit_code == 2
    assert result.json()["archived"] == 0
