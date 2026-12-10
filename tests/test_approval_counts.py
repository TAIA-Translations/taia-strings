"""`pull` and `status` say how many strings wait for approval (taia-ops #665).

`pull` writes only approved strings, so a language full of translated-but-unapproved
strings used to print `written=0 ...` and nothing else. The counts come from
`GET .../summary`, read once per run, and a failure of that read never changes
the exit code or a file.
"""

from __future__ import annotations

import json

from .conftest import PROJECT_ID

NOTE_55 = (
    "note: 55 string(s) are translated but not approved yet (de 55). "
    "Approve them in Taia; a plain pull writes only approved strings.\n"
)


def _summary_requests(fake):
    return [p for m, p, _ in fake.request_log if m == "GET" and p.endswith("/summary")]


def _seed(fake, language="de", *, approved=1):
    fake.add_job(PROJECT_ID, language)
    for i in range(approved):
        fake.set_translation(PROJECT_ID, f"ok.{i}", language, f"Ja {i}", status="approved")


def test_pull_text_shows_counts_and_the_note(base_env, repo_dir, run_cli, fake_taia):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {
        "de": {"draft": 50, "in_review": 5, "approved": 1, "untranslated": 2}
    }

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.exit_code == 0
    assert result.stdout == (
        "de: written=1 reported_removed=0 not_ready=0 awaiting_approval=55 untranslated=2\n"
        + NOTE_55
    )
    assert result.stderr == ""


def test_pull_json_carries_the_counts(base_env, repo_dir, run_cli, fake_taia):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {
        "de": {"draft": 50, "in_review": 5, "approved": 1, "untranslated": 2}
    }

    result = run_cli(["pull", "--locale", "de", "--json"], base_env)

    report = result.json()["de"]
    assert report["awaiting_approval"] == 55
    assert report["untranslated"] == 2
    assert result.stderr == ""


def test_the_note_appears_only_when_something_awaits_approval(
    base_env, repo_dir, run_cli, fake_taia
):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {"de": {"approved": 1}}

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.stdout == (
        "de: written=1 reported_removed=0 not_ready=0 awaiting_approval=0 untranslated=0\n"
    )


def test_the_note_lists_only_locales_with_waiting_strings_in_config_order(
    base_env, repo_dir, run_cli, fake_taia
):
    for lang in ("sl", "de", "fr"):
        _seed(fake_taia, lang)
    fake_taia.state.summary_counts = {
        "fr": {"draft": 4},
        "de": {"draft": 0},
        "sl": {"draft": 1, "in_review": 2},
    }

    result = run_cli(
        ["pull", "--locale", "sl", "--locale", "de", "--locale", "fr"], base_env
    )

    lines = result.stdout.splitlines()
    assert lines[-1] == (
        "note: 7 string(s) are translated but not approved yet (sl 3, fr 4). "
        "Approve them in Taia; a plain pull writes only approved strings."
    )
    assert len(lines) == 4
    assert len(_summary_requests(fake_taia)) == 1


def test_unchanged_locales_still_show_the_counts(base_env, repo_dir, run_cli, fake_taia):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {"de": {"draft": 3, "approved": 1}}
    run_cli(["pull", "--locale", "de"], base_env)

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.stdout.splitlines()[0] == "de: unchanged awaiting_approval=3 untranslated=0"


def test_locale_map_and_case_insensitive_matching(
    base_env, repo_dir, run_cli, fake_taia, tmp_path
):
    _seed(fake_taia, "de-DE")
    # the server spells the language differently from the config
    fake_taia.state.summary_counts = {"de-de": {"draft": 55, "approved": 1}}
    (tmp_path / "taia-strings.toml").write_text(
        '[locale_map]\nde = "de-DE"\n', encoding="utf-8"
    )

    result = run_cli(["pull", "--locale", "de", "--json"], base_env, cwd=tmp_path)

    assert result.exit_code == 0
    assert result.json()["de"]["awaiting_approval"] == 55


def test_a_language_with_no_summary_entry_has_unknown_counts(
    base_env, repo_dir, run_cli, fake_taia
):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {"fr": {"draft": 9}}

    text = run_cli(["pull", "--locale", "de"], base_env)
    as_json = run_cli(["pull", "--locale", "de", "--full", "--json"], base_env)

    assert text.stdout == "de: written=1 reported_removed=0 not_ready=0\n"
    assert text.stderr == ""
    assert as_json.json()["de"]["awaiting_approval"] is None
    assert as_json.json()["de"]["untranslated"] is None


def test_dry_run_still_reports_counts_and_writes_nothing(base_env, repo_dir, run_cli, fake_taia):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {"de": {"draft": 55}}
    before = (repo_dir / "i18n" / "de").exists()

    result = run_cli(["pull", "--locale", "de", "--dry-run"], base_env)

    assert "awaiting_approval=55" in result.stdout
    assert result.stdout.endswith(NOTE_55)
    assert (repo_dir / "i18n" / "de").exists() == before
    assert not (repo_dir / ".taia-strings").exists()


def _tree(root):
    files = (p for p in sorted(root.rglob("*")) if p.is_file())
    return {str(p.relative_to(root)): p.read_bytes() for p in files}


def test_a_failing_summary_changes_neither_files_nor_exit_code(
    base_env, repo_dir, run_cli, fake_taia, tmp_path
):
    import shutil

    from .conftest import FIXTURES_DIR

    _seed(fake_taia)
    twin = tmp_path / "twin"
    shutil.copytree(FIXTURES_DIR, twin)
    good = run_cli(["pull", "--locale", "de"], base_env)

    fake_taia.state.summary_mode = 500
    failing_env = {**base_env, "TAIA_STRINGS_DIR": str(twin)}
    bad = run_cli(["pull", "--locale", "de"], failing_env)

    assert bad.exit_code == good.exit_code == 0
    assert bad.stdout == "de: written=1 reported_removed=0 not_ready=0\n"
    assert bad.stderr == "note: could not read approval counts from Taia (HTTP 500)\n"
    assert (repo_dir / "i18n" / "de" / "code.json").read_bytes() == (
        twin / "i18n" / "de" / "code.json"
    ).read_bytes()
    assert _tree(repo_dir) == _tree(twin)


def test_summary_failures_give_nulls_and_no_stderr_in_json_mode(
    base_env, repo_dir, run_cli, fake_taia
):
    _seed(fake_taia)
    cases = (
        (500, "HTTP 500"),
        (404, "HTTP 404"),
        ("bad_shape", "unexpected response shape"),
    )
    for mode, reason in cases:
        fake_taia.state.summary_mode = mode

        as_json = run_cli(["pull", "--locale", "de", "--full", "--json"], base_env)
        as_text = run_cli(["pull", "--locale", "de", "--full"], base_env)

        report = as_json.json()["de"]
        assert (report["awaiting_approval"], report["untranslated"]) == (None, None)
        assert as_json.stderr == ""
        assert as_json.exit_code == as_text.exit_code == 0
        assert as_text.stderr == f"note: could not read approval counts from Taia ({reason})\n"
        assert "awaiting_approval" not in as_text.stdout


def test_a_failed_pull_keeps_its_exit_code_and_makes_no_summary_call_when_nothing_worked(
    base_env, repo_dir, run_cli, fake_taia
):
    # no job for "sl": the export 404s, so no locale reaches a report
    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 2
    assert "error" in result.json()["sl"]
    assert _summary_requests(fake_taia) == []


def test_a_failed_locale_still_exits_2_and_the_good_one_gets_counts(
    base_env, repo_dir, run_cli, fake_taia
):
    _seed(fake_taia, "de")
    fake_taia.state.summary_counts = {"de": {"draft": 2}}

    result = run_cli(["pull", "--locale", "sl", "--locale", "de", "--json"], base_env)

    assert result.exit_code == 2
    payload = result.json()
    assert "awaiting_approval" not in payload["sl"]
    assert payload["de"]["awaiting_approval"] == 2
    assert len(_summary_requests(fake_taia)) == 1


def test_summary_is_called_once_per_pull_run(base_env, repo_dir, run_cli, fake_taia):
    for lang in ("sl", "de"):
        _seed(fake_taia, lang)

    run_cli(["pull", "--locale", "sl", "--locale", "de"], base_env)

    assert len(_summary_requests(fake_taia)) == 1


# -- status ----------------------------------------------------------------------


def test_status_with_a_key_shows_counts(base_env, repo_dir, run_cli, fake_taia):
    _seed(fake_taia)
    fake_taia.state.summary_counts = {"de": {"draft": 50, "in_review": 5, "untranslated": 2}}

    text = run_cli(["status", "--locale", "de"], base_env)
    as_json = run_cli(["status", "--locale", "de", "--json"], base_env)

    assert text.stdout == (
        f"project {PROJECT_ID}\n"
        "  de (de): full export, awaiting approval 55, untranslated 2\n" + NOTE_55
    )
    row = as_json.json()["locales"][0]
    assert (row["awaiting_approval"], row["untranslated"]) == (55, 2)
    assert list(row) == [
        "locale", "language", "cursor", "next_pull", "awaiting_approval", "untranslated",
    ]


def test_status_summary_failure_gives_nulls_a_note_and_the_same_exit_code(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.state.summary_mode = 404

    text = run_cli(["status", "--locale", "sl"], base_env)
    as_json = run_cli(["status", "--locale", "sl", "--json"], base_env)

    assert text.exit_code == as_json.exit_code == 0
    assert text.stdout == f"project {PROJECT_ID}\n  sl (sl): full export\n"
    assert text.stderr == "note: could not read approval counts from Taia (HTTP 404)\n"
    row = as_json.json()["locales"][0]
    assert (row["awaiting_approval"], row["untranslated"]) == (None, None)
    assert as_json.stderr == ""


def test_status_without_an_api_key_makes_no_request(fake_taia, repo_dir, capsys):
    """Config resolution requires a key today; this pins the command's own behaviour
    for a Config that has none: nulls, and no request reaches the server."""
    from argparse import Namespace

    from taia_strings.commands import status as status_cmd
    from taia_strings.config import Config

    config = Config(
        api_key="",
        project_id=PROJECT_ID,
        base_url=fake_taia.base_url,
        dir=str(repo_dir),
        source_locale="en",
        locales=("sl",),
    )

    code = status_cmd.run(Namespace(locale=None, json=True), config)

    assert code == 0
    row = json.loads(capsys.readouterr().out)["locales"][0]
    assert (row["awaiting_approval"], row["untranslated"]) == (None, None)
    assert fake_taia.request_log == []


# -- malformed summary entries, odd keys, odd locale_map values -------------------

GOOD = {"untranslated": 0, "draft": 3, "in_review": 0, "approved": 1}
BAD_ENTRIES = {
    "string-count": {**GOOD, "draft": "5"},
    "bool-count": {**GOOD, "draft": True},
    "float-count": {**GOOD, "draft": 5.0},
    "negative-count": {**GOOD, "draft": -1},
    "missing-key": {k: v for k, v in GOOD.items() if k != "in_review"},
}


def test_malformed_counts_are_unknown_not_guessed(base_env, repo_dir, run_cli, fake_taia):
    _seed(fake_taia)
    for label, bad in BAD_ENTRIES.items():
        fake_taia.state.summary_raw_languages = [{"language": "de", **bad}]

        text = run_cli(["pull", "--locale", "de", "--full"], base_env)
        as_json = run_cli(["pull", "--locale", "de", "--full", "--json"], base_env)

        assert text.stdout == "de: written=1 reported_removed=0 not_ready=0\n", label
        assert text.stderr == "", label
        report = as_json.json()["de"]
        assert (report["awaiting_approval"], report["untranslated"]) == (None, None), label


def test_non_dict_entries_and_non_string_languages_are_skipped(
    base_env, repo_dir, run_cli, fake_taia
):
    _seed(fake_taia)
    fake_taia.state.summary_raw_languages = [
        "de",
        5,
        None,
        {"language": 5, **GOOD},
        {"language": None, **GOOD},
        {"language": "de", **GOOD},
    ]

    result = run_cli(["pull", "--locale", "de", "--json"], base_env)

    assert result.exit_code == 0
    assert result.json()["de"]["awaiting_approval"] == 3

    fake_taia.state.summary_raw_languages = ["de", 5, None, {"language": 5, **GOOD}]
    result = run_cli(["pull", "--locale", "de", "--full", "--json"], base_env)
    assert result.exit_code == 0
    assert result.json()["de"]["awaiting_approval"] is None


def test_a_non_string_locale_map_value_does_not_break_the_counts(
    base_env, repo_dir, run_cli, fake_taia, tmp_path
):
    _seed(fake_taia, "5")
    fake_taia.state.summary_counts = {"5": {"draft": 4}}
    (tmp_path / "taia-strings.toml").write_text("[locale_map]\nde = 5\n", encoding="utf-8")

    result = run_cli(["pull", "--locale", "de", "--json"], base_env, cwd=tmp_path)

    assert result.exit_code == 0
    assert result.json()["de"]["awaiting_approval"] == 4


def test_a_key_with_surrounding_whitespace_is_trimmed_and_works(
    base_env, repo_dir, run_cli, fake_taia
):
    from .conftest import API_KEY

    _seed(fake_taia)
    fake_taia.state.summary_counts = {"de": {"draft": 2}}
    for padded in (f"{API_KEY}\n", f"{API_KEY}\r\n", f" \t{API_KEY} \n"):
        env = {**base_env, "TAIA_API_KEY": padded}
        for argv in (["status", "--locale", "de"], ["pull", "--locale", "de", "--full"]):
            result = run_cli(argv, env)
            assert result.exit_code == 0, (padded, result.stderr)
            assert "awaiting" in result.stdout
            assert API_KEY not in result.stdout + result.stderr
    assert fake_taia.request_log  # requests were sent, with the trimmed key (auth passed)


def test_a_key_that_is_only_whitespace_is_missing(base_env, repo_dir, run_cli):
    result = run_cli(["status", "--locale", "de"], {**base_env, "TAIA_API_KEY": " \n"})
    assert result.exit_code == 1
    assert "Missing API key" in result.stderr


def test_an_api_key_with_an_interior_line_break_is_refused_and_never_printed(
    base_env, repo_dir, run_cli, fake_taia
):
    _seed(fake_taia)
    env = {**base_env, "TAIA_API_KEY": "tk_live_A\nB"}
    for argv in (
        ["status", "--locale", "de"],
        ["pull", "--locale", "de"],
        ["status", "--locale", "de", "--json"],
    ):
        result = run_cli(argv, env)
        assert "tk_live" not in result.stdout + result.stderr, argv
        if "--json" not in argv:  # JSON mode prints no note, only nulls
            assert "cannot be sent in a header" in result.stdout + result.stderr, argv
    assert fake_taia.request_log == []
