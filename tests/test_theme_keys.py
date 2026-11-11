"""#406: Docusaurus' own `theme.*` labels are skipped by default, on push and on pull.

`npm run write-translations` writes ~80 of them into code.json and pre-fills the
target locales from Docusaurus' bundled translations. Sending them costs the
customer credits for strings that are already translated, and pulling an
approved one back would overwrite the translation Docusaurus maintains.
"""

from __future__ import annotations

import json

import pytest

from taia_strings.formats import code_json

from .conftest import PROJECT_ID

THEME_EN = {
    "theme.common.skipToMainContent": {"message": "Skip to main content", "description": "a11y"},
    "theme.CodeBlock.copy": {"message": "Copy"},
}
DOCUSAURUS_DE = "Zum Hauptinhalt springen"


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def themed_repo(repo_dir):
    en = _read(repo_dir / "i18n" / "en" / "code.json")
    _write(repo_dir / "i18n" / "en" / "code.json", {**en, **THEME_EN})
    _write(
        repo_dir / "i18n" / "de" / "code.json",
        {"theme.common.skipToMainContent": {"message": DOCUSAURUS_DE}},
    )
    return repo_dir


def _pushed_keys(fake_taia):
    return {
        s["key"] for m, _, b in fake_taia.request_log if m == "POST" for s in b["segments"]
    }


def test_push_theme_skip_skips_theme_keys_and_says_so(themed_repo, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")

    result = run_cli(["push", "--theme", "skip"], base_env)

    assert result.exit_code == 0, result.stderr
    keys = _pushed_keys(fake_taia)
    assert "homepage.title" in keys
    assert not any(k.startswith("theme.") for k in keys)
    assert "2 theme.* key(s)" in result.stderr
    assert "--include-theme" in result.stderr


def test_push_include_theme_flag_sends_them(themed_repo, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")

    result = run_cli(["push", "--include-theme"], base_env)

    assert result.exit_code == 0, result.stderr
    assert {"theme.common.skipToMainContent", "theme.CodeBlock.copy"} <= _pushed_keys(fake_taia)
    assert "theme.*" not in result.stderr


def test_push_include_theme_from_toml(themed_repo, base_env, run_cli, fake_taia, tmp_path):
    fake_taia.add_job(PROJECT_ID, "de")
    cwd = tmp_path / "cwd"
    cwd.mkdir()

    run_cli(["push", "--theme", "skip"], base_env, cwd=cwd)
    assert "theme.CodeBlock.copy" not in _pushed_keys(fake_taia)

    (cwd / "taia-strings.toml").write_text("include_theme = true\n", encoding="utf-8")
    result = run_cli(["push"], base_env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    assert "theme.CodeBlock.copy" in _pushed_keys(fake_taia)


def test_include_theme_in_toml_must_be_a_bool(themed_repo, base_env, run_cli, tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text('include_theme = "yes"\n', encoding="utf-8")

    result = run_cli(["push"], base_env, cwd=cwd)

    assert result.exit_code == 1
    assert "include_theme" in result.stderr


def test_push_of_a_file_with_only_theme_keys_explains_itself(
    repo_dir, base_env, run_cli, fake_taia
):
    _write(repo_dir / "i18n" / "en" / "code.json", THEME_EN)
    fake_taia.add_job(PROJECT_ID, "de")

    result = run_cli(["push", "--theme", "skip"], base_env)

    assert result.exit_code == 1
    assert "no translatable entries" in result.stderr
    assert "--include-theme" in result.stderr


def test_pull_never_overwrites_a_theme_translation(themed_repo, base_env, run_cli, fake_taia):
    """The server may still hold theme keys pushed by an older version of the CLI."""
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "theme.common.skipToMainContent", "de", "OURS")
    fake_taia.set_translation(PROJECT_ID, "homepage.title", "de", "Uebersetze alles")

    result = run_cli(["pull", "--locale", "de", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    de = _read(themed_repo / "i18n" / "de" / "code.json")
    assert de["theme.common.skipToMainContent"]["message"] == DOCUSAURUS_DE
    assert de["homepage.title"]["message"] == "Uebersetze alles"
    assert result.json()["de"]["written"] == 1
    assert result.json()["de"]["skipped_theme"] == 1


def test_pull_include_theme_writes_them(themed_repo, base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "theme.common.skipToMainContent", "de", "OURS")

    result = run_cli(["pull", "--locale", "de", "--include-theme"], base_env)

    assert result.exit_code == 0, result.stderr
    de = _read(themed_repo / "i18n" / "de" / "code.json")
    assert de["theme.common.skipToMainContent"]["message"] == "OURS"


def test_pull_dry_run_does_not_count_skipped_theme_keys(
    themed_repo, base_env, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "theme.CodeBlock.copy", "de", "Kopieren")

    result = run_cli(["pull", "--locale", "de", "--theme", "skip", "--dry-run", "--json"], base_env)

    assert result.json()["de"]["written"] == 0


def test_write_translations_itself_refuses_theme_keys(tmp_path):
    """The writer is the last line of defence, whatever the caller filtered."""
    path = tmp_path / "i18n" / "de" / "code.json"
    _write(path, {"theme.CodeBlock.copy": {"message": "Kopieren"}})

    code_json.write_translations(tmp_path, "de", {"theme.CodeBlock.copy": "X", "a": "b"})

    data = _read(path)
    assert data["theme.CodeBlock.copy"]["message"] == "Kopieren"
    assert data["a"]["message"] == "b"
