"""`--format markdown-pages` (taia-ops #683): whole Markdown pages as paragraph strings.

The fake server cuts a page into paragraphs (the real one uses Filters); what is tested here is
the CLI's side: which pages it sends, how push and archiving treat page keys, and that pull
writes a page only when Taia says it is complete.
"""

from __future__ import annotations

import pytest

from .conftest import PROJECT_ID

PAGE_A = """---
title: Page A
---

# Page A

First paragraph.

Second paragraph.
"""
PAGE_B = "# Page B\n\nOnly paragraph.\n"
OUT = "i18n/{locale}/docusaurus-plugin-content-docs/current"


@pytest.fixture(autouse=True)
def _german_job(fake_taia):
    """A push needs at least one language in the project, as on the server."""
    fake_taia.add_job(PROJECT_ID, "de")


def _docs(repo_dir):
    docs = repo_dir / "docs"
    (docs / "guides").mkdir(parents=True, exist_ok=True)
    (docs / "a.md").write_text(PAGE_A, encoding="utf-8")
    (docs / "guides" / "b.md").write_text(PAGE_B, encoding="utf-8")
    # Docusaurus partials and non-pages are not pages.
    (docs / "_partial.md").write_text("Partial text.\n", encoding="utf-8")
    (docs / "_shared").mkdir(exist_ok=True)
    (docs / "_shared" / "c.md").write_text("Shared.\n", encoding="utf-8")
    (docs / "img.png").write_bytes(b"\x89PNG")
    return docs


def _push(run_cli, env, *extra):
    return run_cli(["push", "--format", "markdown-pages", *extra], env)


def _pull(run_cli, env, *extra):
    return run_cli(["pull", "--format", "markdown-pages", *extra], env)


def _approve_all(fake_taia, language, prefix="[DE] "):
    for key, seg in fake_taia.state._project(PROJECT_ID).segments.items():
        fake_taia.set_translation(PROJECT_ID, key, language, prefix + seg.source_text)


def _out(repo_dir, locale, rel):
    return repo_dir / OUT.replace("{locale}", locale) / rel


# -- push -----------------------------------------------------------------------------------


def test_push_sends_every_page_and_its_strings(base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    result = _push(run_cli, base_env, "--json")
    assert result.exit_code == 0, result.stderr
    sent = [b["path"] for route, b in fake_taia.state.page_calls if route == "strings"]
    assert sent == ["a.md", "guides/b.md"]
    keys = set(fake_taia.state._project(PROJECT_ID).segments)
    # Page A: its heading and two paragraphs; page B: its heading and one paragraph.
    assert len(keys) == 5
    assert all(k.startswith(("a.md#", "guides/b.md#")) for k in keys)
    assert result.json()["created"] == len(keys)


def test_push_sends_the_page_text_and_frontmatter_keys(
        base_env, repo_dir, run_cli, fake_taia, tmp_path):
    _docs(repo_dir)
    (tmp_path / "taia-strings.toml").write_text(
        'format = "markdown-pages"\nfrontmatter_keys = ["title", "description"]\n')
    result = run_cli(["push"], base_env, cwd=tmp_path)
    assert result.exit_code == 0, result.stderr
    route, body = fake_taia.state.page_calls[0]
    assert body == {"path": "a.md", "content": PAGE_A,
                    "frontmatter_keys": ["title", "description"]}


def test_dry_run_push_asks_for_the_strings_but_uploads_nothing(
        base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    result = _push(run_cli, base_env, "--dry-run")
    assert result.exit_code == 0, result.stderr
    assert not any("segments/batch" in p for p in fake_taia.request_paths)
    assert fake_taia.state._project(PROJECT_ID).segments == {}


def test_no_pages_is_a_config_error(base_env, repo_dir, run_cli, fake_taia):
    result = _push(run_cli, base_env)
    assert result.exit_code == 1
    assert "docs" in result.stderr


def test_editing_one_paragraph_pushes_one_new_key_and_archives_only_the_old_one(
        base_env, repo_dir, run_cli, fake_taia):
    docs = _docs(repo_dir)
    assert _push(run_cli, base_env).exit_code == 0
    before = set(fake_taia.state._project(PROJECT_ID).segments)
    (docs / "a.md").write_text(PAGE_A.replace("First paragraph.", "First paragraph, edited."))
    result = _push(run_cli, base_env, "--archive-missing", "--json")
    assert result.exit_code == 0, result.stderr
    after = set(fake_taia.state._project(PROJECT_ID).segments)
    new = after - before
    assert len(new) == 1
    archived = [k for k in after if fake_taia.is_archived(PROJECT_ID, k)]
    assert len(archived) == 1 and archived[0] in before


def test_a_pages_push_never_archives_the_sites_other_keys(
        base_env, repo_dir, run_cli, fake_taia):
    """One project holds the interface strings (code.json) and the pages."""
    _docs(repo_dir)
    assert run_cli(["push"], base_env).exit_code == 0          # code.json keys
    ui_keys = set(fake_taia.state._project(PROJECT_ID).segments)
    result = _push(run_cli, base_env, "--archive-missing", "--json")
    assert result.exit_code == 0, result.stderr
    assert not any(fake_taia.is_archived(PROJECT_ID, k) for k in ui_keys)


def test_a_key_file_push_never_archives_page_keys(base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    assert _push(run_cli, base_env).exit_code == 0
    page_keys = set(fake_taia.state._project(PROJECT_ID).segments)
    result = run_cli(["push", "--archive-missing", "--json"], base_env)
    assert result.exit_code == 0, result.stderr
    assert not any(fake_taia.is_archived(PROJECT_ID, k) for k in page_keys)


# -- pull -----------------------------------------------------------------------------------


def test_pull_writes_a_page_only_when_all_its_strings_are_approved(
        base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    assert _push(run_cli, base_env).exit_code == 0
    # Approve page B only, and all but one string of page A.
    segs = fake_taia.state._project(PROJECT_ID).segments
    a_keys = sorted(k for k in segs if k.startswith("a.md#"))
    for key, seg in segs.items():
        if key != a_keys[0]:
            fake_taia.set_translation(PROJECT_ID, key, "de", "[DE] " + seg.source_text)
    fake_taia.set_translation(PROJECT_ID, a_keys[0], "de", "Entwurf", status="draft")

    result = _pull(run_cli, base_env, "--locale", "de", "--json")
    assert result.exit_code == 0, result.stderr
    report = result.json()["de"]
    assert report["pages"] == 2 and report["complete"] == 1 and report["incomplete"] == 1
    assert report["incomplete_pages"] == ["a.md"]
    assert report["missing_strings"] == {"not_approved": 1}
    assert report["written"] == 1 and report["held_back"] is False
    assert _out(repo_dir, "de", "guides/b.md").read_text() == (
        "[DE] # Page B\n\n[DE] Only paragraph.\n")
    assert not _out(repo_dir, "de", "a.md").exists()


def test_pull_twice_rewrites_nothing(base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    _push(run_cli, base_env)
    _approve_all(fake_taia, "de")
    first = _pull(run_cli, base_env, "--locale", "de", "--json").json()["de"]
    assert (first["written"], first["unchanged"]) == (2, 0)
    second = _pull(run_cli, base_env, "--locale", "de", "--json").json()["de"]
    assert (second["written"], second["unchanged"]) == (0, 2)


def test_complete_locales_only_holds_the_whole_locale_back_and_exits_3(
        base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.add_job(PROJECT_ID, "sl")
    _push(run_cli, base_env)
    _approve_all(fake_taia, "sl", prefix="[SL] ")
    segs = fake_taia.state._project(PROJECT_ID).segments
    for key, seg in segs.items():
        if key.startswith("guides/"):
            fake_taia.set_translation(PROJECT_ID, key, "de", "[DE] " + seg.source_text)

    result = _pull(run_cli, base_env, "--locale", "de", "--locale", "sl",
                   "--complete-locales-only")
    assert result.exit_code == 3
    assert "nothing written for de" in result.stderr
    assert not _out(repo_dir, "de", "guides/b.md").exists()      # complete, but held back
    assert _out(repo_dir, "sl", "a.md").exists()                # sl is whole: written
    assert _out(repo_dir, "sl", "guides/b.md").exists()


def test_complete_locales_only_from_the_toml(base_env, repo_dir, run_cli, fake_taia, tmp_path):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    (tmp_path / "taia-strings.toml").write_text(
        'format = "markdown-pages"\ncomplete_locales_only = true\nlocales = ["de"]\n')
    run_cli(["push"], base_env, cwd=tmp_path)
    result = run_cli(["pull"], base_env, cwd=tmp_path)
    assert result.exit_code == 3


def test_an_older_translation_of_a_changed_page_is_kept_and_reported(
        base_env, repo_dir, run_cli, fake_taia):
    docs = _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    _push(run_cli, base_env)
    _approve_all(fake_taia, "de")
    assert _pull(run_cli, base_env, "--locale", "de").exit_code == 0
    old = _out(repo_dir, "de", "guides/b.md").read_text()

    (docs / "guides" / "b.md").write_text(PAGE_B + "\nA new paragraph.\n")
    _push(run_cli, base_env)
    result = _pull(run_cli, base_env, "--locale", "de", "--json")
    report = result.json()["de"]
    assert report["outdated"] == ["guides/b.md"]
    assert _out(repo_dir, "de", "guides/b.md").read_text() == old
    human = _pull(run_cli, base_env, "--locale", "de")
    assert "keep an older translation" in human.stderr


def test_dry_run_pull_writes_nothing(base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    _push(run_cli, base_env)
    _approve_all(fake_taia, "de")
    result = _pull(run_cli, base_env, "--locale", "de", "--dry-run")
    assert result.exit_code == 0, result.stderr
    assert "would write=2" in result.stdout
    assert not _out(repo_dir, "de", "a.md").exists()


def test_preview_is_refused(base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    result = _pull(run_cli, base_env, "--locale", "de", "--preview")
    assert result.exit_code == 1
    assert "approved strings" in result.stderr


def test_a_locale_without_a_job_fails_alone(base_env, repo_dir, run_cli, fake_taia):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    _push(run_cli, base_env)
    _approve_all(fake_taia, "de")
    result = _pull(run_cli, base_env, "--locale", "fr", "--locale", "de", "--json")
    assert result.exit_code == 2
    body = result.json()
    assert "error" in body["fr"] and body["de"]["written"] == 2


def test_pages_output_is_configurable(base_env, repo_dir, run_cli, fake_taia, tmp_path):
    _docs(repo_dir)
    fake_taia.add_job(PROJECT_ID, "de")
    (tmp_path / "taia-strings.toml").write_text(
        'format = "markdown-pages"\npath = "docs"\npages_output = "site/{locale}/docs"\n')
    run_cli(["push"], base_env, cwd=tmp_path)
    _approve_all(fake_taia, "de")
    assert run_cli(["pull", "--locale", "de"], base_env, cwd=tmp_path).exit_code == 0
    assert (repo_dir / "site" / "de" / "docs" / "guides" / "b.md").is_file()


def test_config_errors(base_env, repo_dir, run_cli, fake_taia, tmp_path):
    _docs(repo_dir)
    for toml, needle in (
        ('format = "markdown-pages"\npages_output = "out"\n', "{locale}"),
        ('format = "markdown-pages"\npages_output = "../{locale}"\n', "inside --dir"),
        ('format = "markdown-pages"\npages_output = "docs/{locale}"\n', "overlaps the source"),
        ('format = "markdown-pages"\npath = "."\n', "not the whole --dir"),
        ('format = "markdown-pages"\nfrontmatter_keys = "title"\n', "list of key names"),
        ('format = "markdown-pages"\ncomplete_locales_only = "yes"\n', "true or false"),
        ('format = "markdown-pages"\npath = "../docs"\n', "inside --dir"),
    ):
        (tmp_path / "taia-strings.toml").write_text(toml)
        result = run_cli(["push"], base_env, cwd=tmp_path)
        assert result.exit_code == 1, toml
        assert needle in result.stderr, (toml, result.stderr)


def test_page_options_in_the_toml_do_not_stop_the_sites_other_push(
        base_env, repo_dir, run_cli, fake_taia, tmp_path):
    """One taia-strings.toml for a site's interface strings and its pages."""
    _docs(repo_dir)
    (tmp_path / "taia-strings.toml").write_text(
        'frontmatter_keys = ["title"]\npages_output = "i18n/{locale}/x"\n'
        'complete_locales_only = true\n')
    assert run_cli(["push"], base_env, cwd=tmp_path).exit_code == 0
    result = run_cli(["push", "--format", "markdown-pages", "--path", "docs"], base_env,
                     cwd=tmp_path)
    assert result.exit_code == 0, result.stderr


def test_the_archive_cap_counts_only_page_keys_in_a_mixed_project(
        base_env, repo_dir, run_cli, fake_taia):
    """A pages push run with the wrong --path re-keys every page. Diluted by the site's
    interface strings, that used to slip under the cap and archive every page key."""
    docs = _docs(repo_dir)
    for i in range(30):
        (docs / "guides" / f"p{i}.md").write_text(f"# Page {i}\n\nText {i}.\n")
    assert run_cli(["push"], base_env).exit_code == 0                 # interface strings
    for i in range(200):
        fake_taia.set_translation(PROJECT_ID, f"ui.extra.{i}", "de", "x")  # a big UI
    assert _push(run_cli, base_env).exit_code == 0
    result = _push(run_cli, base_env, "--path", "docs/guides", "--archive-missing")
    assert result.exit_code == 2, result.stderr
    page_keys = [k for k in fake_taia.state._project(PROJECT_ID).segments if "#" in k]
    assert not any(fake_taia.is_archived(PROJECT_ID, k) for k in page_keys)


def test_upper_case_page_keys_belong_to_the_pages_format(base_env, repo_dir, run_cli, fake_taia):
    docs = _docs(repo_dir)
    (docs / "README.MD").write_text("# Read me\n\nHello.\n")
    assert _push(run_cli, base_env).exit_code == 0
    upper = [k for k in fake_taia.state._project(PROJECT_ID).segments if k.startswith("README.MD#")]
    assert len(upper) == 2
    assert run_cli(["push", "--archive-missing"], base_env).exit_code == 0
    assert not any(fake_taia.is_archived(PROJECT_ID, k) for k in upper)


def test_a_page_whose_name_has_a_hash_is_left_out_with_a_warning(
        base_env, repo_dir, run_cli, fake_taia):
    docs = _docs(repo_dir)
    (docs / "c#-intro.md").write_text("C sharp.\n")
    result = _push(run_cli, base_env)
    assert result.exit_code == 0, result.stderr
    assert "left out 1 page(s)" in result.stderr and "c#-intro.md" in result.stderr


@pytest.mark.parametrize("locale", ["../../x", ".hidden", "a/b", ""])
def test_a_locale_that_is_not_a_folder_name_is_refused(
        base_env, repo_dir, run_cli, fake_taia, locale):
    _docs(repo_dir)
    result = _pull(run_cli, base_env, "--locale", locale)
    assert result.exit_code == 1
    assert "cannot be used in a file path" in result.stderr
    assert not any(c == "pages/build" for c, _ in fake_taia.state.page_calls)


def test_pulling_into_the_source_folder_is_refused(base_env, repo_dir, run_cli, fake_taia,
                                                   tmp_path):
    """Hugo-style layout: docs/en is the source and docs/{locale} the output; pulling 'en'
    would overwrite the source pages."""
    (repo_dir / "docs" / "en").mkdir(parents=True)
    (repo_dir / "docs" / "en" / "p.md").write_text("Hello.\n")
    (tmp_path / "taia-strings.toml").write_text(
        'format = "markdown-pages"\npath = "docs/en"\npages_output = "docs/{locale}"\n')
    assert run_cli(["push"], base_env, cwd=tmp_path).exit_code == 0
    result = run_cli(["pull", "--locale", "en"], base_env, cwd=tmp_path)
    assert result.exit_code == 1 and "overlaps the source folder" in result.stderr
    assert (repo_dir / "docs" / "en" / "p.md").read_text() == "Hello.\n"


def test_a_link_where_the_temporary_file_would_go_is_not_followed(
        base_env, repo_dir, run_cli, fake_taia, tmp_path):
    _docs(repo_dir)
    _push(run_cli, base_env)
    _approve_all(fake_taia, "de")
    out = _out(repo_dir, "de", "a.md").parent
    out.mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    (out / ".a.md.tmp").symlink_to(victim)
    assert _pull(run_cli, base_env, "--locale", "de").exit_code == 0
    assert victim.read_text() == "untouched"
    assert not _out(repo_dir, "de", "a.md").is_symlink()
    assert _out(repo_dir, "de", "a.md").read_text().startswith("[DE] ")
    assert not [p for p in out.iterdir() if p.name.endswith(".tmp") and not p.is_symlink()]


def test_a_push_whose_only_pages_were_left_out_says_why(base_env, repo_dir, run_cli, fake_taia):
    (repo_dir / "docs").mkdir()
    (repo_dir / "docs" / "c#.md").write_text("C sharp.\n")
    result = _push(run_cli, base_env)
    assert result.exit_code == 1
    assert "left out 1 page(s)" in result.stderr


def test_a_pulled_page_is_readable_like_any_other_file(base_env, repo_dir, run_cli, fake_taia):
    """mkstemp creates 0600; a build running as another user must still read the page."""
    import os
    import stat
    _docs(repo_dir)
    _push(run_cli, base_env)
    _approve_all(fake_taia, "de")
    old = os.umask(0o022)
    try:
        b = _out(repo_dir, "de", "guides/b.md")
        b.parent.mkdir(parents=True)
        b.write_text("old")
        os.chmod(b, 0o664)                      # an existing page keeps its own mode
        assert _pull(run_cli, base_env, "--locale", "de").exit_code == 0
    finally:
        os.umask(old)
    assert stat.S_IMODE(_out(repo_dir, "de", "a.md").stat().st_mode) == 0o644
    assert stat.S_IMODE(b.stat().st_mode) == 0o664


def test_push_checks_the_layout_before_walking(base_env, repo_dir, run_cli, fake_taia, tmp_path):
    (repo_dir / "node_modules" / "x").mkdir(parents=True)
    (repo_dir / "node_modules" / "x" / "c#.md").write_text("Not a page.\n")
    (tmp_path / "taia-strings.toml").write_text('format = "markdown-pages"\npath = "."\n')
    result = run_cli(["push"], base_env, cwd=tmp_path)
    assert result.exit_code == 1 and "not the whole --dir" in result.stderr
    assert "left out" not in result.stderr
