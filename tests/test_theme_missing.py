"""#666: `theme = "missing"`, Docusaurus plurals, and the config spellings around them.

`fixtures/docusaurus-theme` has German and Slovenian locale files the way `write-translations`
leaves them: some theme keys translated by Docusaurus, some still English, one absent, one
made only of placeholders, and a pipe plural.

German (de), against the English source:
  translated:      skipToMainContent, CodeBlock.copy, SearchBar.label,
                   blog.paginator.navAriaLabel, blog.post.plurals
  still English:   docs.breadcrumbs.navAriaLabel, tags.tagsPageTitle,
                   SearchPage.documentsFound.plurals
  placeholders:    blog.author.pageTitle (never missing)
Slovenian (sl):
  translated:      skipToMainContent, CodeBlock.copy, docs.breadcrumbs.navAriaLabel,
                   tags.tagsPageTitle, blog.post.plurals
  still English:   SearchBar.label, SearchPage.documentsFound.plurals
  absent:          blog.paginator.navAriaLabel (Docusaurus fills it in itself: never a gap)
  placeholders:    blog.author.pageTitle
"""

from __future__ import annotations

import json
import shutil
from argparse import Namespace
from pathlib import Path

import pytest

from taia_strings.config import resolve_config
from taia_strings.errors import ConfigError
from taia_strings.formats import code_json
from taia_strings.state import StateStore

from .conftest import API_KEY, PROJECT_ID

THEME_FIXTURE = Path(__file__).parent.parent / "fixtures" / "docusaurus-theme"

GAP_KEYS = {  # present and still English in at least one of de, sl
    "theme.docs.breadcrumbs.navAriaLabel",
    "theme.SearchBar.label",
    "theme.tags.tagsPageTitle",
    "theme.SearchPage.documentsFound.plurals",
}
LEFT_OUT = {
    "theme.blog.paginator.navAriaLabel",
    "theme.common.skipToMainContent",
    "theme.CodeBlock.copy",
    "theme.blog.author.pageTitle",
    "theme.blog.post.plurals",
}
USER_KEYS = {
    "homepage.title",
    "nav.pricing",
    "footer.links",
    "blog.postCount.plurals",
    "catalog.itemCount.plurals",
}

KEY_BREADCRUMBS = "theme.docs.breadcrumbs.navAriaLabel"
KEY_TAGS = "theme.tags.tagsPageTitle"
KEY_SEARCH_LABEL = "theme.SearchBar.label"
KEY_DOCS_FOUND = "theme.SearchPage.documentsFound.plurals"


@pytest.fixture
def theme_dir(tmp_path):
    dest = tmp_path / "repo"
    shutil.copytree(THEME_FIXTURE, dest)
    return dest


@pytest.fixture
def env(fake_taia, theme_dir):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.add_job(PROJECT_ID, "sl")
    return {
        "TAIA_API_KEY": API_KEY,
        "TAIA_PROJECT_ID": PROJECT_ID,
        "TAIA_BASE_URL": fake_taia.base_url,
        "TAIA_STRINGS_DIR": str(theme_dir),
    }


@pytest.fixture
def cwd(tmp_path):
    d = tmp_path / "cwd"
    d.mkdir()
    return d


def _segments(fake_taia):
    return {
        s["key"]: s
        for m, _, b in fake_taia.request_log
        if m == "POST" and b and "segments" in b
        for s in b["segments"]
    }


def _file(root, locale):
    return json.loads((root / "i18n" / locale / "code.json").read_text(encoding="utf-8"))


def _message(root, locale, key):
    return _file(root, locale)[key]["message"]


# --- config: the three modes and the old spelling ---------------------------------------


def _resolve(tmp_path, monkeypatch, toml=None, **flags):
    if toml is not None:
        (tmp_path / "taia-strings.toml").write_text(toml, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    args = Namespace(api_key="k", project="p", **flags)
    return resolve_config(args, {}).theme


def test_theme_defaults_to_missing(tmp_path, monkeypatch):
    assert _resolve(tmp_path, monkeypatch) == "missing"


@pytest.mark.parametrize("mode", ["skip", "missing", "all"])
def test_theme_from_toml_and_flag(mode, tmp_path, monkeypatch):
    assert _resolve(tmp_path, monkeypatch, f'theme = "{mode}"\n') == mode
    assert _resolve(tmp_path, monkeypatch, 'theme = "skip"\n', theme=mode) == mode


def test_include_theme_keeps_meaning_all_and_explicit_false_means_skip(tmp_path, monkeypatch):
    assert _resolve(tmp_path, monkeypatch, "include_theme = true\n") == "all"
    assert _resolve(tmp_path, monkeypatch, "include_theme = false\n") == "skip"
    assert _resolve(tmp_path, monkeypatch, include_theme=True) == "all"
    assert _resolve(tmp_path, monkeypatch, "include_theme = false\n", include_theme=True) == "all"


def test_theme_and_include_theme_that_disagree_are_an_error_naming_the_file(
    tmp_path, monkeypatch
):
    with pytest.raises(ConfigError) as e:
        _resolve(tmp_path, monkeypatch, 'theme = "missing"\ninclude_theme = false\n')
    assert "taia-strings.toml" in str(e.value) and "include_theme" in str(e.value)
    with pytest.raises(ConfigError, match="taia-strings.toml"):
        _resolve(tmp_path, monkeypatch, 'theme = "skip"\ninclude_theme = true\n')
    # agreeing spellings are fine
    assert _resolve(tmp_path, monkeypatch, 'theme = "all"\ninclude_theme = true\n') == "all"


def test_conflicting_flags_and_a_bad_value_are_errors(tmp_path, monkeypatch):
    with pytest.raises(ConfigError, match="--include-theme"):
        _resolve(tmp_path, monkeypatch, theme="skip", include_theme=True)
    with pytest.raises(ConfigError, match="theme in taia-strings.toml"):
        _resolve(tmp_path, monkeypatch, 'theme = "everything"\n')


def test_the_theme_flag_rejects_an_unknown_mode(env, run_cli):
    with pytest.raises(SystemExit) as e:
        run_cli(["push", "--theme", "everything"], env)
    assert e.value.code == 2  # argparse; the cross-implementation test compares the message
    assert run_cli(["push", "--theme", "skip"], env).exit_code == 0


# --- push --------------------------------------------------------------------------------


def test_push_missing_sends_exactly_the_gap_keys_and_counts_them(
    env, run_cli, fake_taia, cwd
):
    (cwd / "taia-strings.toml").write_text('locales = ["de", "sl"]\n', encoding="utf-8")

    result = run_cli(["push"], env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    assert set(_segments(fake_taia)) == USER_KEYS | GAP_KEYS
    assert (
        "note: theme.* keys: sent 4 that Docusaurus leaves untranslated in at least "
        "one language, left out 5 it already translates. "
        '(set theme = "skip" in taia-strings.toml to send none)'
    ) in result.stderr
    assert "--include-theme" not in result.stderr


def test_push_missing_looks_only_at_the_configured_locales(env, run_cli, fake_taia, cwd):
    # German alone: the sl-only gaps (SearchBar.label, the paginator) are not gaps.
    (cwd / "taia-strings.toml").write_text('locales = ["de"]\n', encoding="utf-8")

    result = run_cli(["push"], env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    sent = set(_segments(fake_taia)) - USER_KEYS
    assert sent == {KEY_BREADCRUMBS, KEY_TAGS, KEY_DOCS_FOUND}
    assert "sent 3 that" in result.stderr and "left out 6 it" in result.stderr


def test_push_missing_without_configured_locales_uses_the_locale_folders(
    env, run_cli, fake_taia
):
    result = run_cli(["push"], env)

    assert result.exit_code == 0, result.stderr
    assert set(_segments(fake_taia)) == USER_KEYS | GAP_KEYS


def test_push_a_theme_key_absent_from_the_target_file_is_not_a_gap(
    env, run_cli, fake_taia, cwd
):
    # Docusaurus fills an absent key from the translations it ships; the file only overrides.
    (cwd / "taia-strings.toml").write_text('locales = ["sl"]\n', encoding="utf-8")

    run_cli(["push"], env, cwd=cwd)

    sent = set(_segments(fake_taia)) - USER_KEYS
    assert sent == {KEY_SEARCH_LABEL, KEY_DOCS_FOUND}


def test_push_notes_a_locale_with_no_theme_keys_and_sends_nothing_for_it(
    env, run_cli, fake_taia, theme_dir, cwd
):
    (theme_dir / "i18n" / "sl" / "code.json").write_text(
        json.dumps({"homepage.title": {"message": "Prevedi karkoli"}}), encoding="utf-8"
    )
    (cwd / "taia-strings.toml").write_text('locales = ["sl", "fr"]\n', encoding="utf-8")

    result = run_cli(["push"], env, cwd=cwd)

    assert result.exit_code == 0, result.stderr
    assert set(_segments(fake_taia)) - USER_KEYS == set()
    for locale in ("sl", "fr"):
        assert (
            f"note: {locale}: i18n/{locale}/code.json is missing or has no theme.* keys"
            in result.stderr
        )
        assert (
            f"npm run write-translations -- --locale {locale}`, then `taia-strings pull --full`"
            in result.stderr
        )
    assert result.stderr.count("write-translations") == 2


def test_push_with_a_corrupt_target_file_warns_that_it_is_treated_as_having_no_theme_keys(
    env, run_cli, theme_dir
):
    (theme_dir / "i18n" / "sl" / "code.json").write_text("{not json", encoding="utf-8")

    result = run_cli(["push"], env)

    assert result.exit_code == 0, result.stderr
    assert "treating it as having no theme.* keys" in result.stderr


def test_push_keeps_sending_a_key_pull_filled_and_follows_a_changed_source(
    env, run_cli, fake_taia, theme_dir, cwd
):
    (cwd / "taia-strings.toml").write_text('locales = ["sl"]\n', encoding="utf-8")
    run_cli(["push"], env, cwd=cwd)
    fake_taia.set_translation(PROJECT_ID, KEY_SEARCH_LABEL, "sl", "Iskanje")
    pull = run_cli(["pull", "--locale", "sl", "--json"], env, cwd=cwd)
    assert _message(theme_dir, "sl", KEY_SEARCH_LABEL) == "Iskanje", pull.stderr

    # the file no longer equals English, but the key is still ours: it is still sent
    fake_taia.request_log.clear()
    result = run_cli(["push", "--archive-missing"], env, cwd=cwd)
    assert result.exit_code == 0, result.stderr
    assert KEY_SEARCH_LABEL in _segments(fake_taia)
    assert not fake_taia.is_archived(PROJECT_ID, KEY_SEARCH_LABEL)

    # the English changes: the new source goes up and the next pull writes the new translation
    en = theme_dir / "i18n" / "en" / "code.json"
    data = json.loads(en.read_text(encoding="utf-8"))
    data[KEY_SEARCH_LABEL]["message"] = "Search the docs"
    en.write_text(json.dumps(data), encoding="utf-8")
    fake_taia.request_log.clear()
    run_cli(["push"], env, cwd=cwd)
    assert _segments(fake_taia)[KEY_SEARCH_LABEL]["source_text"] == "Search the docs"
    fake_taia.set_translation(PROJECT_ID, KEY_SEARCH_LABEL, "sl", "Iskanje po dokumentih")
    run_cli(["pull", "--locale", "sl"], env, cwd=cwd)
    assert _message(theme_dir, "sl", KEY_SEARCH_LABEL) == "Iskanje po dokumentih"


def test_push_theme_note_says_how_to_opt_out(env, run_cli):
    result = run_cli(["push"], env)

    assert result.exit_code == 0, result.stderr
    assert 'set theme = "skip" in taia-strings.toml to send none' in result.stderr


def test_a_plural_taia_holds_as_a_single_string_is_resent_plain_and_not_skipped(
    env, run_cli, fake_taia
):
    # Taia holds the key as a single string already (an older push, before plurals).
    fake_taia.set_translation(PROJECT_ID, KEY_DOCS_FOUND, "de", "x")
    fake_taia.set_translation(PROJECT_ID, "old.gone", "de", "weg")

    result = run_cli(["push", "--archive-missing"], env)

    assert result.exit_code == 0, result.stderr  # no exit 3
    assert "skipped=0" in result.stdout
    posts = [b for m, _, b in fake_taia.request_log if m == "POST" and b and "segments" in b]
    assert len(posts) == 2  # the batch, then the follow-up
    first = {s["key"]: s for s in posts[0]["segments"]}
    assert "forms" in first[KEY_DOCS_FOUND]
    assert posts[1]["segments"] == [
        {"key": KEY_DOCS_FOUND, "format": "docusaurus-code-json",
         "source_text": "1 document found|{count} documents found",
         "context": "Pluralized label for the number of documents found"}
    ]
    assert fake_taia.is_archived(PROJECT_ID, "old.gone")  # the archive step still ran
    assert (
        f"note: 1 key(s) are plurals in your files but single strings in Taia, which cannot "
        f"convert them: {KEY_DOCS_FOUND!r}." in result.stderr
    )
    assert "push them under a new key" in result.stderr
    assert "Taia editor" not in result.stderr


def test_a_plural_the_server_also_skips_as_a_plain_string_is_not_named_as_sent(
    env, run_cli, fake_taia
):
    # #666 round 3: the re-send is skipped too, so the key was not sent at all.
    fake_taia.set_translation(PROJECT_ID, KEY_DOCS_FOUND, "de", "x")
    fake_taia.state.refuse_plain_keys.add(KEY_DOCS_FOUND)

    result = run_cli(["push"], env)

    assert result.exit_code == 3, result.stderr
    assert "skipped=1" in result.stdout
    assert f"skipped: {KEY_DOCS_FOUND}" in result.stdout + result.stderr
    assert "plurals in your files but single strings" not in result.stderr


def test_push_skip_and_all_are_what_they_were(env, run_cli, fake_taia):
    result = run_cli(["push", "--theme", "skip"], env)
    assert result.exit_code == 0, result.stderr
    assert set(_segments(fake_taia)) == USER_KEYS
    assert "note: left out 9 theme.* key(s): Docusaurus translates those itself." in result.stderr

    result = run_cli(["push", "--theme", "all"], env)
    assert result.exit_code == 0, result.stderr
    assert set(_segments(fake_taia)) == USER_KEYS | GAP_KEYS | LEFT_OUT
    assert "theme.*" not in result.stderr


def test_push_a_message_with_no_letters_is_never_missing(env, run_cli, fake_taia, theme_dir):
    # Even where the locale has no such key at all.
    de = _file(theme_dir, "de")
    del de["theme.blog.author.pageTitle"]
    (theme_dir / "i18n" / "de" / "code.json").write_text(json.dumps(de), encoding="utf-8")

    run_cli(["push"], env)

    assert KEY_BREADCRUMBS in _segments(fake_taia)  # the missing mode is on
    assert "theme.blog.author.pageTitle" not in _segments(fake_taia)


def test_push_sends_a_pipe_plural_as_forms_and_a_mismatch_as_a_plain_string_with_a_warning(
    env, run_cli, fake_taia
):
    result = run_cli(["push"], env)

    segments = _segments(fake_taia)
    docs = segments[KEY_DOCS_FOUND]
    assert docs["forms"] == {"one": "1 document found", "other": "{count} documents found"}
    assert "source_text" not in docs
    assert segments["blog.postCount.plurals"]["forms"] == {
        "one": "{count} post",
        "other": "{count} posts",
    }
    # three parts for a two-category locale: plain string, and a warning that names the key
    mismatch = segments["catalog.itemCount.plurals"]
    assert mismatch["source_text"] == "{count} item|{count} items|{count} many items"
    assert "forms" not in mismatch
    assert "'catalog.itemCount.plurals'" in result.stderr
    assert "3 forms" in result.stderr
    # a pipe in a key that does not end in `.plurals` is just text
    assert segments["footer.links"]["source_text"] == "Terms|Privacy"
    assert "footer.links" not in result.stderr


def test_push_maps_plural_forms_to_the_source_locales_categories(
    env, run_cli, fake_taia, theme_dir
):
    # A Slovenian source has four categories, in the order one, two, few, other.
    shutil.copytree(theme_dir / "i18n" / "en", theme_dir / "i18n" / "sl-src")
    src = theme_dir / "i18n" / "sl-src" / "code.json"
    data = json.loads(src.read_text(encoding="utf-8"))
    data["blog.postCount.plurals"] = {"message": "a|b|c|d"}
    src.write_text(json.dumps(data), encoding="utf-8")

    run_cli(["push", "--source-locale", "sl-src", "--theme", "skip"], env)

    assert _segments(fake_taia)["blog.postCount.plurals"]["forms"] == {
        "one": "a",
        "two": "b",
        "few": "c",
        "other": "d",
    }


# --- pull --------------------------------------------------------------------------------


def _seed_de(fake_taia):
    fake_taia.set_translation(PROJECT_ID, "nav.pricing", "de", "Preise")
    fake_taia.set_translation(PROJECT_ID, KEY_BREADCRUMBS, "de", "Brotkrümelnavigation")
    fake_taia.set_translation(PROJECT_ID, KEY_TAGS, "de", "Schlagwörter")
    fake_taia.set_translation(PROJECT_ID, KEY_SEARCH_LABEL, "de", "OURS")
    fake_taia.set_translation(PROJECT_ID, "theme.common.skipToMainContent", "de", "OURS")
    fake_taia.set_translation(PROJECT_ID, "theme.blog.author.pageTitle", "de", "OURS {authorName}")
    fake_taia.set_plural_translation(
        PROJECT_ID,
        KEY_DOCS_FOUND,
        "de",
        {"one": "1 Dokument gefunden", "other": "{count} Dokumente gefunden"},
    )


def test_pull_writes_theme_keys_only_where_the_locale_still_lacks_them(
    env, run_cli, fake_taia, theme_dir
):
    _seed_de(fake_taia)

    result = run_cli(["pull", "--locale", "de", "--json"], env)

    assert result.exit_code == 0, result.stderr
    report = result.json()["de"]
    assert report["written"] == 4  # nav.pricing, the breadcrumbs, the tags, the plural
    assert report["skipped_theme"] == 3
    assert _message(theme_dir, "de", "nav.pricing") == "Preise"
    assert _message(theme_dir, "de", KEY_BREADCRUMBS) == "Brotkrümelnavigation"
    assert _message(theme_dir, "de", KEY_TAGS) == "Schlagwörter"
    assert _message(theme_dir, "de", KEY_DOCS_FOUND) == (
        "1 Dokument gefunden|{count} Dokumente gefunden"
    )
    # Docusaurus' own translations stay, and so does the sibling description
    assert _message(theme_dir, "de", KEY_SEARCH_LABEL) == "Suche"
    assert _message(theme_dir, "de", "theme.common.skipToMainContent") == (
        "Zum Hauptinhalt springen"
    )
    assert _message(theme_dir, "de", "theme.blog.author.pageTitle") == "{authorName} - {nPosts}"


def test_pull_skip_writes_no_theme_key_and_all_writes_every_one(
    env, run_cli, fake_taia, theme_dir
):
    _seed_de(fake_taia)

    skipped = run_cli(["pull", "--locale", "de", "--theme", "skip", "--json"], env)
    assert skipped.json()["de"]["written"] == 1
    assert skipped.json()["de"]["skipped_theme"] == 6
    assert _message(theme_dir, "de", KEY_BREADCRUMBS) == "Breadcrumbs"

    everything = run_cli(["pull", "--locale", "de", "--theme", "all", "--full", "--json"], env)
    assert everything.json()["de"]["written"] == 7
    assert _message(theme_dir, "de", KEY_SEARCH_LABEL) == "OURS"


def test_pull_never_overwrites_a_docusaurus_translation_even_one_that_changed(
    env, run_cli, fake_taia, theme_dir
):
    _seed_de(fake_taia)
    run_cli(["pull", "--locale", "de"], env)
    assert _message(theme_dir, "de", KEY_TAGS) == "Schlagwörter"
    # Docusaurus (or a person) later puts its own text on a key we had filled in
    path = theme_dir / "i18n" / "de" / "code.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data[KEY_TAGS]["message"] = "Docusaurus-Text"
    path.write_text(json.dumps(data), encoding="utf-8")
    fake_taia.set_translation(PROJECT_ID, KEY_TAGS, "de", "Etiketten")

    result = run_cli(["pull", "--locale", "de", "--json"], env)

    assert result.json()["de"]["skipped_theme"] == 1
    assert _message(theme_dir, "de", KEY_TAGS) == "Docusaurus-Text"


def test_pull_writes_an_updated_translation_of_a_key_it_wrote_earlier(
    env, run_cli, fake_taia, theme_dir
):
    _seed_de(fake_taia)
    run_cli(["pull", "--locale", "de"], env)
    assert _message(theme_dir, "de", KEY_BREADCRUMBS) == "Brotkrümelnavigation"
    state = json.loads((theme_dir / ".taia-strings" / "state.json").read_text(encoding="utf-8"))
    written = state["projects"][PROJECT_ID]["de"]["theme_written"]
    assert written[KEY_BREADCRUMBS] == "Brotkrümelnavigation"
    assert KEY_SEARCH_LABEL not in written

    fake_taia.set_translation(PROJECT_ID, KEY_BREADCRUMBS, "de", "Brotkrumen")
    fake_taia.set_plural_translation(
        PROJECT_ID, KEY_DOCS_FOUND, "de", {"one": "Ein Dokument", "other": "{count} Dokumente"}
    )
    result = run_cli(["pull", "--locale", "de", "--json"], env)

    assert result.json()["de"]["written"] == 2
    assert _message(theme_dir, "de", KEY_BREADCRUMBS) == "Brotkrumen"
    assert _message(theme_dir, "de", KEY_DOCS_FOUND) == "Ein Dokument|{count} Dokumente"


def test_old_state_files_still_load_and_keep_their_shape(theme_dir):
    state_dir = theme_dir / ".taia-strings"
    state_dir.mkdir()
    old = {"version": 2, "projects": {PROJECT_ID: {"de": {"cursor": 7}, "sl": {"cursor": None}}}}
    (state_dir / "state.json").write_text(json.dumps(old), encoding="utf-8")

    store = StateStore(theme_dir)

    assert store.get_cursor(PROJECT_ID, "de") == 7
    assert store.get_theme_written(PROJECT_ID, "de") == {}
    store.save()
    assert json.loads((state_dir / "state.json").read_text(encoding="utf-8")) == old


def test_state_keeps_theme_written_and_drops_malformed_values(theme_dir):
    state_dir = theme_dir / ".taia-strings"
    state_dir.mkdir()
    data = {
        "version": 2,
        "projects": {
            PROJECT_ID: {
                "de": {"cursor": 3, "theme_written": {"theme.a": "A", "theme.b": 5}},
                "sl": {"cursor": 1, "theme_written": "nope"},
            }
        },
    }
    (state_dir / "state.json").write_text(json.dumps(data), encoding="utf-8")

    store = StateStore(theme_dir)

    assert store.get_theme_written(PROJECT_ID, "de") == {"theme.a": "A"}
    assert store.get_theme_written(PROJECT_ID, "sl") == {}


def test_pull_with_an_old_state_file_is_a_delta_that_still_works(
    env, run_cli, fake_taia, theme_dir
):
    _seed_de(fake_taia)
    state_dir = theme_dir / ".taia-strings"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps({"version": 2, "projects": {PROJECT_ID: {"de": {"cursor": 0}}}}),
        encoding="utf-8",
    )

    result = run_cli(["pull", "--locale", "de", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert _message(theme_dir, "de", KEY_BREADCRUMBS) == "Brotkrümelnavigation"


# --- plurals -----------------------------------------------------------------------------


def test_pull_joins_slovenian_forms_in_one_two_few_other_order(
    env, run_cli, fake_taia, theme_dir
):
    fake_taia.set_plural_translation(
        PROJECT_ID,
        KEY_DOCS_FOUND,
        "sl",
        {"other": "{count} dokumentov", "few": "{count} dokumenti", "two": "2 dokumenta",
         "one": "1 dokument"},
    )
    fake_taia.set_translation(PROJECT_ID, KEY_SEARCH_LABEL, "sl", "Iskanje")

    result = run_cli(["pull", "--locale", "sl", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert result.json()["sl"]["written"] == 2
    assert _message(theme_dir, "sl", KEY_DOCS_FOUND) == (
        "1 dokument|2 dokumenta|{count} dokumenti|{count} dokumentov"
    )
    assert _message(theme_dir, "sl", KEY_SEARCH_LABEL) == "Iskanje"


def test_pull_writes_a_user_plural_whatever_the_theme_setting(
    env, run_cli, fake_taia, theme_dir
):
    fake_taia.set_plural_translation(
        PROJECT_ID,
        "blog.postCount.plurals",
        "de",
        {"one": "{count} Beitrag", "other": "{count} Beiträge"},
    )

    run_cli(["pull", "--locale", "de", "--theme", "skip"], env)

    assert _message(theme_dir, "de", "blog.postCount.plurals") == "{count} Beitrag|{count} Beiträge"


def test_pull_never_writes_a_plural_that_lacks_a_category_and_says_which_key(
    env, run_cli, fake_taia, theme_dir
):
    # Direct call: the server only exports complete plurals, the writer still refuses.
    path = theme_dir / "i18n" / "sl" / "code.json"
    before = path.read_text(encoding="utf-8")

    held = code_json.write_translations(
        theme_dir,
        "sl",
        {},
        include_theme=True,
        plurals={KEY_DOCS_FOUND: {"one": "1 dokument", "other": "{count} dokumentov"}},
    )

    assert held == [KEY_DOCS_FOUND]
    assert path.read_text(encoding="utf-8") == before


def test_pull_reports_an_incomplete_plural_and_does_not_count_it(
    env, run_cli, fake_taia, theme_dir, capsys
):
    from taia_strings.commands import pull
    from taia_strings.formats import get_format

    class _State:
        def get_theme_written(self, project, loc):
            return {}

        def set_theme_written(self, project, loc, texts):
            pass

        def set_cursor(self, project, loc, version):
            pass

        def save(self):
            pass

    config = Namespace(
        dir=str(theme_dir), theme="missing", source_locale="en", project_id=PROJECT_ID
    )
    payload = {
        "translation_version": 2,
        "translations": {},
        "plurals": {KEY_DOCS_FOUND: {"one": "1 dokument", "few": "x", "other": "y"}},
    }
    report = pull._apply_payload(
        config, get_format("docusaurus-code-json"), _State(), "sl", "sl", payload,
        Namespace(dry_run=False, preview=False),
    )

    assert report["written"] == 0
    assert _message(theme_dir, "sl", KEY_DOCS_FOUND) == "1 document found|{count} documents found"
    err = capsys.readouterr().err
    assert repr(KEY_DOCS_FOUND) in err and "two" in err


def test_plural_categories_follow_docusaurus_order():
    assert code_json.plural_categories("sl") == ("one", "two", "few", "other")
    assert code_json.plural_categories("de") == ("one", "other")
    assert code_json.plural_categories("en") == ("one", "other")
    assert code_json.plural_categories("ja") == ("other",)
    assert code_json.plural_categories("ar") == ("zero", "one", "two", "few", "many", "other")
    assert code_json.plural_categories("ru") == ("one", "few", "many", "other")
    assert code_json.plural_categories("pl") == ("one", "few", "many", "other")
    assert code_json.plural_categories("fr") == ("one", "many", "other")
    assert code_json.plural_categories("pt-BR") == ("one", "many", "other")
    assert code_json.plural_categories("xx") is None


def test_a_locale_with_no_code_json_is_not_written_and_gets_one_note(
    env, run_cli, fake_taia, theme_dir
):
    """Docusaurus fills an absent key from its own translations; the file only overrides."""
    fake_taia.add_job(PROJECT_ID, "fr")
    fake_taia.set_translation(PROJECT_ID, "theme.CodeBlock.copy", "fr", "Copier")
    fake_taia.set_translation(PROJECT_ID, "nav.pricing", "fr", "Tarifs")

    result = run_cli(["pull", "--locale", "fr", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert result.json()["fr"]["written"] == 1  # only the ordinary key
    assert result.json()["fr"]["skipped_theme"] == 1
    assert "theme.CodeBlock.copy" not in _file(theme_dir, "fr")
    assert result.stderr.count("note: fr: i18n/fr/code.json is missing or has no theme.* keys") == 1
    assert "npm run write-translations -- --locale fr" in result.stderr


def test_pull_records_theme_written_even_without_a_translation_version(theme_dir):
    from taia_strings.commands import pull
    from taia_strings.formats import get_format

    class _State:
        saved = 0
        written: dict = {}

        def get_theme_written(self, project, loc):
            return {}

        def set_theme_written(self, project, loc, texts):
            self.written = dict(texts)

        def set_cursor(self, project, loc, version):
            raise AssertionError("no version, no cursor")

        def save(self):
            self.saved += 1

    state = _State()
    config = Namespace(
        dir=str(theme_dir), theme="missing", source_locale="en", project_id=PROJECT_ID
    )
    pull._apply_payload(
        config, get_format("docusaurus-code-json"), state, "de", "de",
        {"translations": {KEY_TAGS: "Schlagwörter"}},
        Namespace(dry_run=False, preview=False),
    )

    assert state.written == {KEY_TAGS: "Schlagwörter"}
    assert state.saved == 1


def test_preview_warning_says_theme_keys_it_wrote_will_not_be_updated(
    env, run_cli, fake_taia
):
    fake_taia.set_translation(PROJECT_ID, KEY_TAGS, "de", "Entwurf", status="draft")

    result = run_cli(["pull", "--locale", "de", "--preview"], env)

    assert "--preview wrote 1 key(s)" in result.stderr
    assert "Theme keys it wrote will not be updated by later pulls in this checkout." in (
        result.stderr
    )
