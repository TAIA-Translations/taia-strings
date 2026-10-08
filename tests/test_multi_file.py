"""#407: every JSON translation file under `i18n/<locale>/`, not just code.json.

Key identity on the server: code.json keys stay bare (existing projects keep
their keys), every other file's keys are `<relative path>#<key>`.
"""

from __future__ import annotations

import json

from taia_strings.formats import code_json

from .conftest import PROJECT_ID

NAVBAR = "docusaurus-theme-classic/navbar.json"
FOOTER = "docusaurus-theme-classic/footer.json"
DOCS = "docusaurus-plugin-content-docs/current.json"


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _source_files(repo_dir):
    en = repo_dir / "i18n" / "en"
    _write(
        en / NAVBAR,
        {
            "title": {"message": "Volta Air", "description": "The title in the navbar"},
            "item.label.About us": {"message": "About us", "description": "Navbar item"},
        },
    )
    _write(en / FOOTER, {"title": {"message": "Footer title"}})
    _write(en / DOCS, {"version.label": {"message": "Next", "description": "Version label"}})
    # Docs content, not UI strings: must not be read.
    _write(en / "docusaurus-plugin-content-docs" / "current" / "intro" / "_category_.json",
           {"label": "Getting started"})
    # Not a translation file at all.
    (en / "notes.txt").write_text("hello", encoding="utf-8")


def _pushed(fake_taia):
    return {
        s["key"]: s for m, _, b in fake_taia.request_log if m == "POST" for s in b["segments"]
    }


def test_push_reads_every_json_file_with_path_prefixed_keys(
    repo_dir, base_env, run_cli, fake_taia
):
    _source_files(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")

    result = run_cli(["push"], base_env)

    assert result.exit_code == 0, result.stderr
    pushed = _pushed(fake_taia)
    # code.json keys are bare, unchanged from before
    assert "homepage.title" in pushed
    assert f"{NAVBAR}#title" in pushed
    assert f"{NAVBAR}#item.label.About us" in pushed
    assert f"{FOOTER}#title" in pushed
    assert f"{DOCS}#version.label" in pushed
    # the same key name in two files does not collide
    assert pushed[f"{NAVBAR}#title"]["source_text"] == "Volta Air"
    assert pushed[f"{FOOTER}#title"]["source_text"] == "Footer title"
    # context travels with the entry
    assert pushed[f"{NAVBAR}#item.label.About us"]["context"] == "Navbar item"
    # docs markdown folder and non-json files stay out
    assert not any("_category_" in k or "notes" in k for k in pushed)
    assert not any(k.startswith("current/") for k in pushed)


def test_push_dry_run_lists_the_prefixed_keys(repo_dir, base_env, run_cli, fake_taia):
    _source_files(repo_dir)

    result = run_cli(["push", "--dry-run"], base_env)

    assert result.exit_code == 0
    assert f"  {NAVBAR}#title" in result.stdout
    assert fake_taia.request_log == []


def test_existing_code_json_keys_stay_updates_when_other_files_are_added(
    repo_dir, base_env, run_cli, fake_taia
):
    """An existing project pushed code.json only: its keys must stay `updated`, not become new."""
    fake_taia.add_job(PROJECT_ID, "de")
    first = run_cli(["push", "--json"], base_env)
    assert first.json()["created"] > 0
    _source_files(repo_dir)

    second = run_cli(["push", "--json"], base_env)

    # only the 4 new keys are created; every code.json key is an update of itself
    assert second.json()["created"] == 4
    assert second.json()["updated"] == 12


def test_pull_writes_each_key_to_its_own_file_and_creates_missing_ones(
    repo_dir, base_env, run_cli, fake_taia
):
    _source_files(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    for key, text in {
        "homepage.title": "Uebersetze alles",
        f"{NAVBAR}#title": "Volta Luft",
        f"{NAVBAR}#item.label.About us": "Ueber uns",
        f"{FOOTER}#title": "Fusszeile",
        f"{DOCS}#version.label": "Naechste",
    }.items():
        fake_taia.set_translation(PROJECT_ID, key, "de", text)

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.exit_code == 0, result.stderr
    de = repo_dir / "i18n" / "de"
    assert _read(de / "code.json")["homepage.title"]["message"] == "Uebersetze alles"
    assert _read(de / NAVBAR) == {
        "item.label.About us": {"message": "Ueber uns"},
        "title": {"message": "Volta Luft"},
    }
    assert _read(de / FOOTER) == {"title": {"message": "Fusszeile"}}
    assert _read(de / DOCS) == {"version.label": {"message": "Naechste"}}
    # the file with no path prefix did not leak into the others
    assert "homepage.title" not in _read(de / NAVBAR)


def test_pull_preserves_other_entries_descriptions_and_format(
    repo_dir, base_env, run_cli, fake_taia
):
    de_navbar = repo_dir / "i18n" / "de" / NAVBAR
    de_navbar.parent.mkdir(parents=True)
    de_navbar.write_text(
        json.dumps(
            {
                "title": {"message": "alt", "description": "The title in the navbar"},
                "untouched": {"message": "bleibt"},
            }
        ),
        encoding="utf-8",
    )
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, f"{NAVBAR}#title", "de", "neu")

    run_cli(["pull", "--locale", "de"], base_env)

    assert _read(de_navbar) == {
        "title": {"message": "neu", "description": "The title in the navbar"},
        "untouched": {"message": "bleibt"},
    }
    # same conventions as code.json: 2-space indent, sorted keys, trailing newline
    text = de_navbar.read_text(encoding="utf-8")
    assert text == json.dumps(_read(de_navbar), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def test_pull_never_writes_outside_the_locale_folder(repo_dir, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")
    for key in (
        "../../evil.json#k",
        "docusaurus-theme-classic/../../evil.json#k",
        "/etc/evil.json#k",
        "a/b/c.json#k",  # deeper than a plugin folder: not a file we read either
        "docusaurus-plugin-content-docs/current/_category_.json#label",
    ):
        fake_taia.set_translation(PROJECT_ID, key, "de", "pwned")

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.exit_code == 0, result.stderr
    assert "ignored 5 key(s)" in result.stderr
    assert not (repo_dir / "evil.json").exists()
    assert not (repo_dir.parent / "evil.json").exists()
    assert not (repo_dir / "i18n" / "de" / "a").exists()
    assert not (repo_dir / "i18n" / "de" / "docusaurus-plugin-content-docs").exists()


def test_pull_cursor_delta_picks_up_newly_pushed_file_keys(
    repo_dir, base_env, run_cli, fake_taia
):
    """State needs no change: a new key bumps the project version like any other."""
    fake_taia.add_job(PROJECT_ID, "de")
    run_cli(["push"], base_env)
    run_cli(["pull", "--locale", "de"], base_env)  # stores a cursor
    cursor = _read(repo_dir / ".taia-strings" / "state.json")["projects"][PROJECT_ID]["de"]
    assert cursor["cursor"] is not None

    _source_files(repo_dir)
    run_cli(["push"], base_env)
    fake_taia.set_translation(PROJECT_ID, f"{NAVBAR}#title", "de", "Volta Luft")
    result = run_cli(["pull", "--locale", "de", "--json"], base_env)

    assert result.json()["de"]["delta"] is True
    assert _read(repo_dir / "i18n" / "de" / NAVBAR) == {"title": {"message": "Volta Luft"}}


def test_key_helpers_round_trip():
    assert code_json.make_key("code.json", "a.b") == "a.b"
    assert code_json.make_key(NAVBAR, "title") == f"{NAVBAR}#title"
    assert code_json.split_key("a.b") == ("code.json", "a.b")
    assert code_json.split_key(f"{NAVBAR}#title") == (NAVBAR, "title")
    # a key containing '#' survives, in either position
    assert code_json.split_key(f"{NAVBAR}#a#b") == (NAVBAR, "a#b")
    assert code_json.split_key("see #1") == ("code.json", "see #1")


def test_translation_files_order_and_scope(tmp_path):
    en = tmp_path / "i18n" / "en"
    for rel in (
        "code.json",
        "docusaurus-theme-classic/navbar.json",
        "docusaurus-theme-classic/footer.json",
        "docusaurus-plugin-content-docs/current.json",
        "docusaurus-plugin-content-docs/current/deep/_category_.json",
        "docusaurus-theme-classic/.footer.json.tmp",
        "stray.json",
    ):
        _write(en / rel, {})

    assert code_json.translation_files(tmp_path, "en") == [
        "code.json",
        "docusaurus-plugin-content-docs/current.json",
        "docusaurus-theme-classic/footer.json",
        "docusaurus-theme-classic/navbar.json",
    ]


def test_a_corrupt_navbar_file_is_a_config_error_naming_it(repo_dir, base_env, run_cli):
    bad = repo_dir / "i18n" / "en" / NAVBAR
    bad.parent.mkdir(parents=True)
    bad.write_text("{nope", encoding="utf-8")

    result = run_cli(["push"], base_env)

    assert result.exit_code == 1
    assert "navbar.json" in result.stderr


def test_unsafe_keys_are_each_rejected_by_the_path_checks(tmp_path):
    from taia_strings.formats.code_json import _safe_target

    bad = [
        "../evil.json",  # the two-part traversal: only the per-part check stops it
        ".hidden/x.json",
        "a\\..\\..\\x/b.json",
        "C:/x.json",
        "plugin/x.txt",
        "plugin/x\u0000.json",
        "",
    ]
    for rel in bad:
        assert _safe_target(tmp_path, "de", rel) is None, rel
    assert _safe_target(tmp_path, "de", "docusaurus-theme-classic/navbar.json") is not None
    assert _safe_target(tmp_path, "de", "code.json") is not None


def test_a_file_standing_where_a_folder_is_needed_is_ignored_not_a_crash(
    repo_dir, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "code.json/x.json#k", "de", "boom")
    fake_taia.set_translation(PROJECT_ID, "homepage.title", "de", "Hallo")

    result = run_cli(["pull", "--locale", "de"], base_env)

    assert result.exit_code == 0, result.stderr
    assert _read(repo_dir / "i18n" / "de" / "code.json")["homepage.title"]["message"] == "Hallo"


def test_a_code_json_key_that_looks_like_a_path_key_is_left_out_with_a_warning(
    repo_dir, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")
    _write(
        repo_dir / "i18n" / "en" / "code.json",
        {"See config.json#section": {"message": "x"}, "ok": {"message": "y"}},
    )

    result = run_cli(["push"], base_env)

    assert "See config.json#section" in result.stderr
    assert set(_pushed(fake_taia)) == {"ok"}


def test_files_whose_names_push_and_pull_would_disagree_on_are_not_pushed(tmp_path, capsys):
    en = tmp_path / "i18n" / "en"
    _write(en / "plug/a#b.json", {"k": {"message": "x"}})
    _write(en / "plug/ok.json", {"k": {"message": "y"}})

    assert code_json.translation_files(tmp_path, "en") == ["plug/ok.json"]
    assert "a#b.json" in capsys.readouterr().err
