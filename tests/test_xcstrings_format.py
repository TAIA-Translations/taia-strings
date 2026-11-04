"""The Xcode String Catalog format (taia-ops#595): lossless loading, Xcode's own layout on
write, what push reads and leaves alone, byte-stable pulls, plurals, placeholder refusal, and
the CLI end to end, against the fixtures in `fixtures/xcstrings/`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from taia_strings.errors import ConfigError
from taia_strings.formats import KNOWN_FORMATS, get_format

from .conftest import PROJECT_ID

FIXTURES = Path(__file__).parent.parent / "fixtures" / "xcstrings"
CATALOG = Path("Localizable.xcstrings")
FIXTURE_FILES = sorted(FIXTURES.glob("*.xcstrings"))


def _xc():
    from taia_strings.formats import xcstrings

    return xcstrings


def _fmt(path: str | None = None, source: str = "en"):
    return get_format("xcstrings", path, source)


def _root(tmp_path: Path) -> Path:
    dest = tmp_path / "project"
    shutil.copytree(FIXTURES, dest)
    return dest


def _env(base_env, root):
    return {**base_env, "TAIA_STRINGS_DIR": str(root)}


def _write(root: Path, rel: Path | str, body: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    return path


def _data(root: Path, rel: Path = CATALOG) -> dict:
    return json.loads((root / rel).read_text("utf-8-sig"))


def _loc(root: Path, key: str, locale: str, rel: Path = CATALOG):
    return _data(root, rel)["strings"][key].get("localizations", {}).get(locale)


def _unit(state: str, value: str) -> dict:
    return {"stringUnit": {"state": state, "value": value}}


def _entries(root: Path, locale: str = "en") -> dict:
    return {e.key: e for e in _fmt().scan_source(root, locale).entries}


def _pull(root, translations=None, locale="de", plurals=None, approved=True):
    _fmt().write_translations(
        root, locale, translations or {}, approved=approved, plurals=plurals or {}
    )


def _catalog(strings: dict, source: str = "en") -> str:
    """A catalog in Xcode's layout, built independently of the module under test."""
    text = json.dumps(
        {"sourceLanguage": source, "strings": strings, "version": "1.0"},
        indent=2, ensure_ascii=False, separators=(",", " : "),
    )
    empty = r"^(\s*)(.*) : \{\}"
    text = re.sub(empty, lambda m: f"{m[1]}{m[2]} : {{\n\n{m[1]}}}", text, flags=re.M)
    return text + "\n"


# --- registry and config ---------------------------------------------------------------------


def test_registered_and_resolved():
    assert "xcstrings" in KNOWN_FORMATS
    fmt = get_format("xcstrings", None, "en")
    assert fmt.name == "xcstrings"
    assert fmt.supports_plurals is True
    assert fmt.path_for_locale("/r", "de") == Path("/r/Localizable.xcstrings")
    assert fmt.path_for_locale("/r", "pt-BR") == fmt.path_for_locale("/r", "en")


def test_path_is_allowed_for_xcstrings_but_not_for_docusaurus():
    assert get_format("xcstrings", "App/Strings.xcstrings").name == "xcstrings"
    assert _fmt("App/Strings.xcstrings").path_for_locale("/r", "de") == Path(
        "/r/App/Strings.xcstrings"
    )
    with pytest.raises(ConfigError, match="only used by formats"):
        get_format("docusaurus-code-json", "Localizable.xcstrings")


@pytest.mark.parametrize(
    "pattern",
    ["", "Localizable.strings", "{locale}.xcstrings", "values{qualifier}/x.xcstrings",
     "/abs/x.xcstrings", "../x.xcstrings", "a\\x.xcstrings", "*.xcstrings", "x.xcstrings.json"],
)
def test_bad_path_patterns_are_refused(pattern):
    with pytest.raises(ConfigError, match="path"):
        _xc().validate_pattern(pattern)
    with pytest.raises(ConfigError, match="path"):
        get_format("xcstrings", pattern)


def test_a_locale_in_the_path_is_explained():
    with pytest.raises(ConfigError, match="one file"):
        get_format("xcstrings", "{locale}.lproj/Localizable.xcstrings")


def test_the_config_file_accepts_the_format(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    (root / "taia-strings.toml").write_text('format = "xcstrings"\n')
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--json"], _env(base_env, root), cwd=root)
    assert result.exit_code == 0, result.stderr


# --- loading and Xcode's layout --------------------------------------------------------------


@pytest.mark.parametrize("fixture", FIXTURE_FILES, ids=lambda p: p.name)
def test_every_fixture_loads_and_writes_back_byte_identical(fixture):
    doc = _xc().load(fixture)
    assert doc.canonical
    assert doc.encode() == fixture.read_bytes()


def test_the_fixtures_exercise_the_layout_corner_cases():
    raw = (FIXTURES / "Localizable.xcstrings").read_text("utf-8")
    assert '"" : {\n\n    },' in raw  # an empty object has a blank line inside
    assert "\\/" in raw and "Café" in raw and "キャンセル" in raw
    assert '"argNum" : 1,' in raw
    assert _xc().load(FIXTURES / "Localizable.xcstrings").slash


def test_a_file_in_another_layout_is_noticed_and_still_round_trips_its_content(tmp_path):
    src = FIXTURES / "Localizable.xcstrings"
    other = tmp_path / "x.xcstrings"
    other.write_text(json.dumps(json.loads(src.read_text("utf-8")), indent=4) + "\n")
    doc = _xc().load(other)
    assert not doc.canonical
    assert json.loads(doc.encode()) == json.loads(src.read_bytes())
    assert doc.encode() != other.read_bytes()


def test_numbers_are_kept_as_written():
    text = _catalog({"a": {"n": 1}}).replace('"n" : 1', '"n" : 1.50,\n      "m" : 1E3')
    doc = _xc().parse(text.encode(), "x.xcstrings")
    out = doc.encode().decode()
    assert '"n" : 1.50' in out and '"m" : 1E3' in out


def test_trailing_newline_and_bom_are_remembered():
    body = _catalog({"a": {}}).rstrip("\n")
    assert _xc().parse(body.encode(), "x").encode() == body.encode()
    bomb = b"\xef\xbb\xbf" + body.encode() + b"\n"
    doc = _xc().parse(bomb, "x")
    assert doc.bom and doc.encode() == bomb


def test_slash_escape_follows_the_file_it_was_loaded_from():
    xc = _xc()
    assert xc.dumps({"a": "x/y"}, True) == '{\n  "a" : "x\\/y"\n}'
    assert xc.dumps({"a": "x/y"}, False) == '{\n  "a" : "x/y"\n}'
    assert xc.parse(b'{"sourceLanguage":"en","strings":{"a":"x\\/y"}}', "x").slash
    assert not xc.parse(_catalog({"a": {}}).encode(), "x").slash


def test_strings_are_escaped_the_way_xcode_does():
    out = _xc().dumps({"a": 'q"\\\n\r\t\b\f\x01é'}, False)
    assert out == '{\n  "a" : "q\\"\\\\\\n\\r\\t\\b\\f\\u0001é"\n}'


def test_a_duplicate_key_anywhere_is_refused_with_file_and_key(tmp_path):
    bad = _write(
        tmp_path, "d.xcstrings",
        '{"sourceLanguage":"en","strings":{"a":{"comment":"x","comment":"y"}}}',
    )
    with pytest.raises(ConfigError) as e:
        _xc().load(bad)
    assert "d.xcstrings" in str(e.value) and "'comment'" in str(e.value)


def test_invalid_json_is_refused_with_file_and_line(tmp_path):
    bad = _write(tmp_path, "b.xcstrings", '{\n  "sourceLanguage" : "en",\n  "strings" : {\n')
    with pytest.raises(ConfigError, match=r"b\.xcstrings: line 4"):
        _xc().load(bad)


@pytest.mark.parametrize(
    "body",
    ["[]", '{"strings": {}}', '{"sourceLanguage": "en"}', '{"sourceLanguage": 1, "strings": {}}',
     '{"sourceLanguage": "en", "strings": []}'],
)
def test_something_that_is_not_a_catalog_is_refused(tmp_path, body):
    with pytest.raises(ConfigError, match="not a string catalog"):
        _xc().load(_write(tmp_path, "n.xcstrings", body))


def test_a_file_that_is_not_utf8_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="UTF-8"):
        _xc().load(_write(tmp_path, "u.xcstrings", b'{"a": "\xff"}'))


# --- push: what is read ----------------------------------------------------------------------


def test_fixture_source_entries(tmp_path, capsys):
    root = _root(tmp_path)
    entries = _entries(root)
    assert list(entries) == [
        "%lld items", "Cancel", "Café & Crème", "Save", "Welcome back, %@!", "open_docs",
    ]
    # the key is the text when the catalog has no source localization
    assert entries["Cancel"].source_text == "Cancel"
    assert entries["Welcome back, %@!"].source_text == "Welcome back, %@!"
    # an `en` stringUnit overrides the key
    assert entries["open_docs"].source_text == "See docs/help"
    assert entries["open_docs"].context == "Link label in the footer"
    assert entries["Welcome back, %@!"].context == (
        "Greeting on the home screen. %@ is the user's first name."
    )
    assert entries["Cancel"].context is None
    assert entries["Café & Crème"].source_text == "Café & Crème"
    plural = entries["%lld items"]
    assert plural.forms == {"one": "%lld item", "other": "%lld items"}
    assert plural.source_text == "%lld items" and plural.context == "Number of items in the cart"
    assert entries["Cancel"].forms is None


def test_skipped_kinds_are_counted_in_one_note(tmp_path, capsys):
    root = _root(tmp_path)
    _entries(root)
    err = capsys.readouterr().err
    assert err.count("note:") == 1
    for part in ("1 marked shouldTranslate false", "1 with device variations",
                 "1 with substitutions"):
        assert part in err
    assert "stale" not in err.split("warning:")[0]  # stale has its own warning
    assert "Localizable.xcstrings" in err


def _stale_catalog(count: int) -> str:
    strings = {"Live": {}}
    for i in range(count):
        strings[f"old_{i}"] = {"extractionState": "stale"}
    return _catalog(strings)


def _stale_scan(tmp_path, count, include_stale=False):
    root = tmp_path / "p"
    _write(root, CATALOG, _stale_catalog(count))
    fmt = get_format("xcstrings", None, "en", include_stale=include_stale)
    return fmt.scan_source(root, "en"), root


def test_push_warns_how_many_stale_keys_it_skipped_and_how_to_include_them(tmp_path, capsys):
    scan, root = _stale_scan(tmp_path, 3)
    assert [e.key for e in scan.entries] == ["Live"]
    err = capsys.readouterr().err
    assert err.count("warning:") == 1
    assert "skipped 3 string(s) Xcode marks stale: 'old_0', 'old_1', 'old_2'." in err
    assert "--include-stale" in err and "built in code" in err
    assert str(root / CATALOG) in err


def test_the_stale_warning_names_at_most_five_keys(tmp_path, capsys):
    _stale_scan(tmp_path, 8)
    err = capsys.readouterr().err
    assert "skipped 8 string(s)" in err
    for i in range(5):
        assert f"'old_{i}'" in err
    for i in range(5, 8):
        assert f"'old_{i}'" not in err
    assert "and 3 more" in err


def test_five_stale_keys_are_all_named_without_a_more(tmp_path, capsys):
    _stale_scan(tmp_path, 5)
    err = capsys.readouterr().err
    assert "'old_4'" in err and "more" not in err


def test_include_stale_pushes_the_stale_keys_and_says_nothing(tmp_path, capsys):
    scan, _ = _stale_scan(tmp_path, 3, include_stale=True)
    assert [e.key for e in scan.entries] == ["Live", "old_0", "old_1", "old_2"]
    assert capsys.readouterr().err == ""


def test_no_stale_warning_when_there_are_no_stale_keys(tmp_path, capsys):
    _stale_scan(tmp_path, 0)
    assert capsys.readouterr().err == ""


def test_pull_leaves_stale_keys_alone_unless_include_stale(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, CATALOG, _stale_catalog(1))
    before = (root / CATALOG).read_bytes()
    get_format("xcstrings", None, "en").write_translations(
        root, "de", {"old_0": "Alt"}, approved=True, plurals={}
    )
    assert (root / CATALOG).read_bytes() == before
    assert "1 stale" in capsys.readouterr().err
    get_format("xcstrings", None, "en", include_stale=True).write_translations(
        root, "de", {"old_0": "Alt"}, approved=True, plurals={}
    )
    assert _loc(root, "old_0", "de") == _unit("translated", "Alt")
    assert _data(root)["strings"]["old_0"]["extractionState"] == "stale"


def test_a_stale_key_that_would_be_empty_even_with_the_flag_is_not_named(tmp_path, capsys):
    root = tmp_path / "p"
    strings = {"Live": {}, "old_a": {"extractionState": "stale"},
               "old_empty": {"extractionState": "stale",
                             "localizations": {"en": _unit("new", " ")}},
               "old_sub": {"extractionState": "stale",
                           "localizations": {"en": _unit("new", "%#@x@")}}}
    _write(root, CATALOG, _catalog(strings))
    _fmt().scan_source(root, "en")
    err = capsys.readouterr().err
    assert "skipped 1 string(s) Xcode marks stale: 'old_a'." in err
    assert "old_empty" not in err and "old_sub" not in err
    assert "1 with substitutions" in err


def test_pull_note_for_stale_keys_says_how_to_get_them(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, CATALOG, _stale_catalog(1))
    _fmt().write_translations(root, "de", {"old_0": "Alt"}, approved=True, plurals={})
    err = capsys.readouterr().err
    assert "1 stale (Xcode found no use in the code)" in err
    assert "no longer in the code" not in err
    assert "pull --full --include-stale" in err
    get_format("xcstrings", None, "en", include_stale=True).write_translations(
        root, "de", {"old_0": "Alt"}, approved=True, plurals={}
    )
    assert "--include-stale" not in capsys.readouterr().err


def test_cli_archive_missing_does_not_archive_a_skipped_stale_key(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "xcstrings", "--include-stale"], env).exit_code == 0
    segments = fake_taia.state.projects[PROJECT_ID].segments
    assert "Old banner" in segments
    result = run_cli(["push", "--format", "xcstrings", "--archive-missing", "--force-archive"], env)
    assert result.exit_code == 0, result.stderr
    assert "Old banner" in segments and not getattr(segments["Old banner"], "archived", False)
    assert "no longer in your files" not in result.stdout


def test_cli_a_never_pushed_stale_key_neither_warns_nor_blocks_archiving(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    plain = run_cli(["push", "--format", "xcstrings"], env)
    assert plain.exit_code == 0, plain.stderr
    assert "does not contain" not in plain.stderr
    # a key that really left the catalog
    data = _data(root)
    data["strings"]["Gone"] = {}
    _write(root, "Other.xcstrings", json.dumps(data))
    result = run_cli(["push", "--format", "xcstrings", "--path", "Other.xcstrings"], env)
    assert result.exit_code == 0
    segments = fake_taia.state.projects[PROJECT_ID].segments
    assert "Gone" in segments
    result = run_cli(["push", "--format", "xcstrings", "--archive-missing", "--force-archive"], env)
    assert result.exit_code == 0, result.stderr
    assert "does not contain" not in result.stderr
    assert segments["Gone"].archived and not segments["Cancel"].archived
    assert "Old banner" not in segments  # never pushed, so nothing to archive


def test_a_clean_catalog_prints_no_note(tmp_path, capsys):
    root = _root(tmp_path)
    _fmt("InfoPlist.xcstrings").scan_source(root, "en")
    assert capsys.readouterr().err == ""


def test_a_plural_without_other_is_left_alone_and_counted(tmp_path, capsys):
    plural = {"variations": {"plural": {"one": _unit("new", "%lld file")}}}
    root = tmp_path / "p"
    _write(root, CATALOG, _catalog({"%lld files": {"localizations": {"en": plural}}}))
    assert _entries(root) == {}
    assert 'plural without an "other" form' in capsys.readouterr().err


def test_a_substitution_in_a_key_used_as_text_is_left_alone(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, CATALOG, _catalog({"%#@n@ left": {}, "Plain": {}}))
    assert list(_entries(root)) == ["Plain"]
    assert "1 with substitutions" in capsys.readouterr().err


def test_an_empty_source_text_is_skipped_silently(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, CATALOG, _catalog({"": {}, "blank": {"localizations": {"en": _unit("new", " ")}}}))
    assert _entries(root) == {}
    assert capsys.readouterr().err == ""


def test_a_missing_catalog_has_nothing_to_push(tmp_path):
    assert _fmt().scan_source(tmp_path, "en").entries == []
    assert not _fmt().has_source(tmp_path, "en")
    assert _fmt().has_source(_root(tmp_path), "en")


def test_a_source_language_mismatch_is_refused_naming_both(tmp_path):
    root = _root(tmp_path)
    with pytest.raises(ConfigError) as e:
        _fmt(source="de").scan_source(root, "de")
    assert "'en'" in str(e.value) and "'de'" in str(e.value)


# --- pull: byte stability --------------------------------------------------------------------


def test_a_pull_that_changes_nothing_never_writes(tmp_path, capsys):
    root = _root(tmp_path)
    path = root / CATALOG
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    before = path.read_bytes()
    _pull(
        root,
        {"Welcome back, %@!": "Willkommen zurück, %@!"},
        plurals={"%lld items": {"one": "%lld Artikel", "other": "%lld Artikel"}},
    )
    # a preview of the same text keeps `needs_review`; a preview never downgrades `translated`
    _pull(root, {"Save": "Speichern", "Welcome back, %@!": "Willkommen zurück, %@!"},
          approved=False)
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == 1_000_000_000
    assert not (root / ".Localizable.xcstrings.tmp").exists()


def test_a_non_canonical_file_that_needs_no_change_is_not_rewritten(tmp_path, capsys):
    root = _root(tmp_path)
    path = root / CATALOG
    path.write_text(json.dumps(_data(root), indent=4))
    before = path.read_bytes()
    _pull(root, {"Welcome back, %@!": "Willkommen zurück, %@!"})
    assert path.read_bytes() == before
    assert "Xcode's own layout" not in capsys.readouterr().err


def test_pulling_de_changes_only_the_de_lines_and_no_other_locale(tmp_path):
    root = _root(tmp_path)
    before = (root / CATALOG).read_text("utf-8").splitlines()
    original = _data(root)
    _pull(root, {"Cancel": "Abbrechen", "open_docs": "Siehe Doku/Hilfe"})
    after = (root / CATALOG).read_text("utf-8").splitlines()
    removed = [line for line in before if line not in after]
    added = [line for line in after if line not in before]
    assert removed == []
    assert any('"value" : "Abbrechen"' in line for line in added)
    assert any("Siehe Doku\\/Hilfe" in line for line in added)  # the file's own `\/` style
    new = _data(root)
    assert new["strings"]["Cancel"]["localizations"]["ja"] == _unit("translated", "キャンセル")
    assert new["strings"]["Cancel"]["localizations"]["de"] == _unit("translated", "Abbrechen")
    # every locale and every untouched string is exactly as it was
    assert new["strings"]["Save"] == original["strings"]["Save"]
    assert new["strings"]["%lld items"] == original["strings"]["%lld items"]


def test_the_diff_of_a_pull_is_exactly_the_new_localization(tmp_path):
    root = _root(tmp_path)
    before = (root / CATALOG).read_text("utf-8")
    _pull(root, {"Café & Crème": "Café & Crème (de)"})
    after = (root / CATALOG).read_text("utf-8")
    block = (
        '      "comment" : "Name of the coffee shop section",\n'
        '      "localizations" : {\n'
        '        "de" : {\n'
        '          "stringUnit" : {\n'
        '            "state" : "translated",\n'
        '            "value" : "Café & Crème (de)"\n'
        "          }\n"
        "        }\n"
        "      }\n"
    )
    old = '      "comment" : "Name of the coffee shop section"\n'
    assert before.count(old) == 1 and after == before.replace(old, block)


def test_a_non_canonical_file_that_changes_is_rewritten_with_one_note(tmp_path, capsys):
    root = _root(tmp_path)
    path = root / CATALOG
    original = _data(root)
    path.write_text(json.dumps(original, indent=4, ensure_ascii=False) + "\n")
    _pull(root, {"Cancel": "Abbrechen"})
    err = capsys.readouterr().err
    assert err.count("Xcode's own layout") == 1 and "larger than the changed values" in err
    assert _xc().load(path).canonical
    assert _loc(root, "Cancel", "de") == _unit("translated", "Abbrechen")


def test_bom_and_missing_trailing_newline_survive_a_pull(tmp_path):
    root = tmp_path / "p"
    body = _catalog({"Hello": {}}).rstrip("\n").encode()
    _write(root, CATALOG, b"\xef\xbb\xbf" + body)
    _pull(root, {"Hello": "Hallo"})
    data = (root / CATALOG).read_bytes()
    assert data.startswith(b"\xef\xbb\xbf") and not data.endswith(b"\n")
    assert _loc(root, "Hello", "de") == _unit("translated", "Hallo")


# --- pull: states and singular values --------------------------------------------------------


def test_approved_is_translated_and_preview_is_needs_review(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"Cancel": "Abbrechen"})
    _pull(root, {"Café & Crème": "Café"}, approved=False)
    assert _loc(root, "Cancel", "de") == _unit("translated", "Abbrechen")
    assert _loc(root, "Café & Crème", "de") == _unit("needs_review", "Café")


def test_preview_does_not_downgrade_an_equal_translated_value(tmp_path):
    root = _root(tmp_path)
    before = (root / CATALOG).read_bytes()
    _pull(root, {"Welcome back, %@!": "Willkommen zurück, %@!"}, approved=False)
    assert (root / CATALOG).read_bytes() == before
    _pull(root, {"Welcome back, %@!": "Willkommen!!! %@"}, approved=False)
    assert _loc(root, "Welcome back, %@!", "de") == _unit("needs_review", "Willkommen!!! %@")


def test_approving_an_equal_needs_review_value_updates_the_state_in_place(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"Save": "Speichern"})
    assert _loc(root, "Save", "de") == _unit("translated", "Speichern")
    assert _xc().load(root / CATALOG).canonical


def test_an_existing_unit_keeps_its_own_key_order_and_extra_keys(tmp_path):
    root = tmp_path / "p"
    node = {"localizations": {"de": {"stringUnit": {"value": "Alt", "state": "new"}, "x": 1}}}
    _write(root, CATALOG, _catalog({"Hello": node}))
    _pull(root, {"Hello": "Hallo"})
    text = (root / CATALOG).read_text("utf-8")
    assert text.index('"value" : "Hallo"') < text.index('"state" : "translated"')
    assert '"x" : 1' in text


def test_a_localization_with_variations_is_left_alone(tmp_path, capsys):
    root = tmp_path / "p"
    de = {"variations": {"device": {"iphone": _unit("translated", "Tippen")}}}
    _write(root, CATALOG, _catalog({"Tap": {"localizations": {"de": de}}}))
    before = (root / CATALOG).read_bytes()
    _pull(root, {"Tap": "Tippe"})
    assert (root / CATALOG).read_bytes() == before
    assert "whose localization already has variations" in capsys.readouterr().err


def test_keys_skipped_on_push_are_not_written_and_missing_keys_are_not_added(tmp_path, capsys):
    root = _root(tmp_path)
    before = (root / CATALOG).read_bytes()
    _pull(
        root,
        {"Debug menu": "x", "Old banner": "x", "Tap to continue": "x", "%#@files@": "%#@files@",
         "Not in the catalog": "x"},
    )
    assert (root / CATALOG).read_bytes() == before
    err = capsys.readouterr().err
    assert "1 key(s) from Taia are not in" in err and "'Not in the catalog'" in err
    assert "left alone" in err and "shouldTranslate" in err and "stale" in err
    assert "device variations" in err and "substitutions" in err


def test_pull_never_writes_the_source_language(tmp_path, capsys):
    root = _root(tmp_path)
    before = (root / CATALOG).read_bytes()
    _pull(root, {"Cancel": "Cancel!"}, locale="en")
    assert (root / CATALOG).read_bytes() == before
    assert "source locale" in capsys.readouterr().err


def test_pull_into_a_missing_catalog_writes_nothing(tmp_path, capsys):
    _pull(tmp_path, {"Cancel": "Abbrechen"})
    assert list(tmp_path.iterdir()) == []
    assert "no catalog" in capsys.readouterr().err


def test_pull_with_a_source_language_mismatch_is_refused(tmp_path):
    root = _root(tmp_path)
    with pytest.raises(ConfigError, match="sourceLanguage"):
        _fmt(source="fr").write_translations(root, "de", {"Cancel": "x"})


# --- pull: placement -------------------------------------------------------------------------


def test_a_new_localization_goes_in_its_sorted_place(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"Save": "Enregistrer"}, locale="fr")
    assert list(_data(root)["strings"]["Save"]["localizations"]) == ["de", "fr", "ja"]
    _pull(root, {"Save": "Aaa"}, locale="af")
    assert list(_data(root)["strings"]["Save"]["localizations"]) == ["af", "de", "fr", "ja"]
    _pull(root, {"Save": "Zzz"}, locale="zh-Hans")
    assert list(_data(root)["strings"]["Save"]["localizations"])[-1] == "zh-Hans"


def test_unsorted_localizations_get_the_new_one_at_the_end(tmp_path):
    root = tmp_path / "p"
    locs = {"ja": _unit("translated", "x"), "de": _unit("translated", "y")}
    _write(root, CATALOG, _catalog({"Hello": {"localizations": locs}}))
    _pull(root, {"Hello": "Salut"}, locale="fr")
    assert list(_data(root)["strings"]["Hello"]["localizations"]) == ["ja", "de", "fr"]


def test_a_new_localizations_object_goes_among_the_members_in_xcode_order(tmp_path):
    root = tmp_path / "p"
    node = {"comment": "c", "extractionState": "manual"}
    _write(root, CATALOG, _catalog({"Hello": node, "Bye": {"shouldTranslate": True}}))
    _pull(root, {"Hello": "Hallo", "Bye": "Tschüss"})
    data = _data(root)["strings"]
    assert list(data["Hello"]) == ["comment", "extractionState", "localizations"]
    assert list(data["Bye"]) == ["localizations", "shouldTranslate"]


def test_a_new_file_layout_is_xcode_s_and_slash_escaping_follows_the_file(tmp_path):
    plain = tmp_path / "plain"
    _write(plain, CATALOG, _catalog({"Docs": {}}))
    _pull(plain, {"Docs": "Hilfe/Doku"})
    assert "Hilfe/Doku" in (plain / CATALOG).read_text("utf-8")
    assert _xc().load(plain / CATALOG).canonical

    escaped = _root(tmp_path)
    _pull(escaped, {"Cancel": "Hilfe/Doku"})
    text = (escaped / CATALOG).read_text("utf-8")
    assert "Hilfe\\/Doku" in text and "Hilfe/Doku" not in text
    assert _xc().load(escaped / CATALOG).canonical


# --- pull: placeholders ----------------------------------------------------------------------


def test_a_translation_that_drops_a_placeholder_is_refused_and_named(tmp_path, capsys):
    root = _root(tmp_path)
    before = (root / CATALOG).read_bytes()
    _pull(root, {"Welcome back, %@!": "Willkommen!"})
    assert (root / CATALOG).read_bytes() == before
    err = capsys.readouterr().err
    assert "refused" in err and "'Welcome back, %@!'" in err and "missing %@" in err


def test_a_translation_that_adds_a_placeholder_is_refused_but_the_rest_is_written(
    tmp_path, capsys
):
    root = _root(tmp_path)
    _pull(root, {"Welcome back, %@!": "Hallo %@ %d", "Cancel": "Abbrechen"})
    assert "extra %d" in capsys.readouterr().err
    assert _loc(root, "Cancel", "de") == _unit("translated", "Abbrechen")
    assert _loc(root, "Welcome back, %@!", "de") == _unit("translated", "Willkommen zurück, %@!")


def test_a_literal_percent_is_not_a_placeholder(tmp_path):
    root = tmp_path / "p"
    _write(root, CATALOG, _catalog({"Save 50%% now": {}}))
    _pull(root, {"Save 50%% now": "50 %% sparen"})
    assert _loc(root, "Save 50%% now", "de") == _unit("translated", "50 %% sparen")


# --- pull: plurals ---------------------------------------------------------------------------


RU = {"one": "%lld предмет", "few": "%lld предмета", "many": "%lld предметов",
      "other": "%lld предмета"}


def test_a_plural_is_written_with_the_servers_categories_sorted(tmp_path):
    root = _root(tmp_path)
    _pull(root, plurals={"%lld items": RU}, locale="ru")
    ru = _loc(root, "%lld items", "ru")
    assert list(ru["variations"]["plural"]) == ["few", "many", "one", "other"]
    assert ru["variations"]["plural"]["many"] == _unit("translated", RU["many"])
    assert _loc(root, "%lld items", "de")["variations"]["plural"]["one"] == _unit(
        "translated", "%lld Artikel"
    )
    assert list(_data(root)["strings"]["%lld items"]["localizations"]) == ["de", "en", "ru"]
    assert _xc().load(root / CATALOG).canonical


def test_a_plural_with_more_forms_than_the_export_is_refused_not_trimmed(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, plurals={"%lld items": RU}, locale="ru")
    before = (root / CATALOG).read_bytes()
    held = _fmt().write_translations(
        root, "ru", {}, plurals={"%lld items": {"one": "%lld a", "other": "%lld b"}},
        language="ru",
    )
    assert held == ["%lld items"]
    assert (root / CATALOG).read_bytes() == before
    assert list(_loc(root, "%lld items", "ru")["variations"]["plural"]) == [
        "few", "many", "one", "other"
    ]
    err = capsys.readouterr().err
    assert (
        "warning: ru: left '%lld items' untouched: the file has `few`, `many`, which Taia "
        "doesn't send for ru. Remove those items if you don't need them, then run pull --full."
    ) in err


def test_a_plural_becomes_exactly_what_the_server_sent(tmp_path):
    root = _root(tmp_path)
    # A locale the catalog has no entry for yet; an existing one with more forms is refused.
    _pull(root, plurals={"%lld items": {"other": "%lld Dinge"}}, locale="ja")
    assert _loc(root, "%lld items", "ja") == {
        "variations": {"plural": {"other": _unit("translated", "%lld Dinge")}}
    }


def test_a_plural_form_may_drop_the_placeholder_but_never_add_one(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, plurals={"%lld items": {"one": "ein Artikel", "other": "%lld Artikel"}},
          locale="fr")
    assert _loc(root, "%lld items", "fr")["variations"]["plural"]["one"]["stringUnit"][
        "value"
    ] == "ein Artikel"
    assert capsys.readouterr().err == ""
    _pull(root, plurals={"%lld items": {"one": "%lld %d", "other": "%lld Artikel"}}, locale="es")
    assert "'%lld items' (one: extra %d)" in capsys.readouterr().err
    assert _loc(root, "%lld items", "es") is None
    # `other` may not drop it
    _pull(root, plurals={"%lld items": {"one": "x", "other": "Artikel"}}, locale="es")
    assert "other: missing %lld" in capsys.readouterr().err
    assert _loc(root, "%lld items", "es") is None


def test_a_form_is_checked_against_the_source_form_of_its_category(tmp_path, capsys):
    root = tmp_path / "p"
    src = {"variations": {"plural": {
        "one": _unit("new", "One file"), "other": _unit("new", "%lld files")}}}
    _write(root, CATALOG, _catalog({"files": {"localizations": {"en": src}}}))
    # `one` has no placeholder in the source: adding one is refused
    _pull(root, plurals={"files": {"one": "%lld Datei", "other": "%lld Dateien"}})
    assert "one: extra %lld" in capsys.readouterr().err
    _pull(root, plurals={"files": {"one": "Eine Datei", "other": "%lld Dateien"}})
    assert _loc(root, "files", "de")["variations"]["plural"]["one"]["stringUnit"]["value"] == (
        "Eine Datei"
    )


def test_an_equal_plural_is_a_no_op_but_a_changed_form_updates_only_it(tmp_path):
    root = _root(tmp_path)
    before = (root / CATALOG).read_bytes()
    _pull(root, plurals={"%lld items": {"one": "%lld Artikel", "other": "%lld Artikel"}})
    assert (root / CATALOG).read_bytes() == before
    _pull(root, plurals={"%lld items": {"one": "%lld Stück", "other": "%lld Artikel"}},
          approved=False)
    plural = _loc(root, "%lld items", "de")["variations"]["plural"]
    assert plural["one"] == _unit("needs_review", "%lld Stück")
    assert plural["other"] == _unit("translated", "%lld Artikel")  # equal: not downgraded


def test_plural_and_singular_mismatches_are_left_alone_and_counted(tmp_path, capsys):
    root = _root(tmp_path)
    before = (root / CATALOG).read_bytes()
    _pull(root, {"%lld items": "%lld Dinge"}, plurals={"Cancel": {"other": "x"}})
    assert (root / CATALOG).read_bytes() == before
    err = capsys.readouterr().err
    assert "sent as a plural for a singular source" in err
    assert "sent as a singular for a plural source" in err


# --- the CLI end to end ----------------------------------------------------------------------


def test_cli_push_sends_keys_forms_and_context(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "xcstrings", "--json"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    segments = fake_taia.state.projects[PROJECT_ID].segments
    assert sorted(segments) == sorted(_entries(root))
    assert segments["Cancel"].source_text == "Cancel"
    assert segments["open_docs"].source_text == "See docs/help"
    assert segments["open_docs"].context == "Link label in the footer"
    assert segments["%lld items"].forms == {"one": "%lld item", "other": "%lld items"}
    assert "shouldTranslate" in result.stderr


def test_cli_push_skips_stale_keys_with_a_warning_and_include_stale_sends_them(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "xcstrings"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    assert "Old banner" not in fake_taia.state.projects[PROJECT_ID].segments
    assert "warning:" in result.stderr
    assert "skipped 1 string(s) Xcode marks stale: 'Old banner'" in result.stderr
    assert "--include-stale" in result.stderr
    result = run_cli(["push", "--format", "xcstrings", "--include-stale"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    assert "Old banner" in fake_taia.state.projects[PROJECT_ID].segments
    assert "warning:" not in result.stderr and "--include-stale" not in result.stderr


def test_cli_pull_writes_stale_keys_only_with_include_stale(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "es")
    fake_taia.set_translation(PROJECT_ID, "Old banner", "es", "Cartel viejo", status="approved")
    assert run_cli(["pull", "--format", "xcstrings", "--locale", "es"], env).exit_code == 0
    assert _loc(root, "Old banner", "es") is None
    result = run_cli(
        ["pull", "--format", "xcstrings", "--locale", "es", "--full", "--include-stale"], env
    )
    assert result.exit_code == 0, result.stderr
    assert _loc(root, "Old banner", "es") == _unit("translated", "Cartel viejo")


def test_cli_push_with_a_different_source_language_is_an_error(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "en")
    env = {**_env(base_env, root), "TAIA_SOURCE_LOCALE": "de"}
    result = run_cli(["push", "--format", "xcstrings", "--source-locale", "de"], env)
    assert result.exit_code != 0 and "sourceLanguage" in result.stderr
    assert fake_taia.state.projects[PROJECT_ID].segments == {}


def test_cli_round_trip_pulls_singular_and_plural_into_one_file(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "es")
    assert run_cli(["push", "--format", "xcstrings"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "Cancel", "es", "Cancelar", status="approved")
    fake_taia.set_plural_translation(
        PROJECT_ID, "%lld items", "es",
        {"one": "%lld artículo", "many": "%lld de artículos", "other": "%lld artículos"},
    )
    result = run_cli(["pull", "--format", "xcstrings", "--locale", "es"], env)
    assert result.exit_code == 0, result.stderr
    assert "written=2" in result.stdout
    assert _loc(root, "Cancel", "es") == _unit("translated", "Cancelar")
    plural = _loc(root, "%lld items", "es")["variations"]["plural"]
    assert list(plural) == ["many", "one", "other"]
    assert _loc(root, "Cancel", "ja") == _unit("translated", "キャンセル")
    assert _xc().load(root / CATALOG).canonical
    assert not (root / "es.lproj").exists()


def test_cli_pull_preview_writes_needs_review(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "xcstrings"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "Cancel", "de", "Abbrechen", status="draft")
    result = run_cli(["pull", "--format", "xcstrings", "--locale", "de", "--preview"], env)
    assert result.exit_code == 0, result.stderr
    assert _loc(root, "Cancel", "de") == _unit("needs_review", "Abbrechen")


def test_cli_pull_with_nothing_new_leaves_the_catalog_untouched(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "xcstrings"], env).exit_code == 0
    fake_taia.set_translation(
        PROJECT_ID, "Welcome back, %@!", "de", "Willkommen zurück, %@!", status="approved"
    )
    path = root / CATALOG
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    before = path.read_bytes()
    result = run_cli(["pull", "--format", "xcstrings", "--locale", "de"], env)
    assert result.exit_code == 0, result.stderr
    assert path.read_bytes() == before and path.stat().st_mtime_ns == 1_000_000_000


# --- review round 1 --------------------------------------------------------------------------


def test_the_locale_is_found_under_the_files_own_spelling(tmp_path):
    root = tmp_path / "p"
    locs = {"pt-BR": _unit("needs_review", "Salvar"), "zh-Hans": _unit("new", "x")}
    _write(root, CATALOG, _catalog({"Save": {"localizations": locs}}))
    _pull(root, {"Save": "Guardar"}, locale="pt_BR")
    _pull(root, {"Save": "保存"}, locale="zh-hans")
    assert _loc(root, "Save", "pt-BR") == _unit("translated", "Guardar")
    assert _loc(root, "Save", "zh-Hans") == _unit("translated", "保存")
    assert list(_data(root)["strings"]["Save"]["localizations"]) == ["pt-BR", "zh-Hans"]


def test_a_new_locale_uses_the_spelling_as_configured(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"Cancel": "Cancelar"}, locale="pt_BR")
    assert "pt_BR" in _data(root)["strings"]["Cancel"]["localizations"]


def test_two_spellings_of_one_locale_are_refused_naming_both(tmp_path):
    root = tmp_path / "p"
    locs = {"pt-BR": _unit("new", "a"), "pt_br": _unit("new", "b")}
    _write(root, CATALOG, _catalog({"Save": {"localizations": locs}}))
    before = (root / CATALOG).read_bytes()
    with pytest.raises(ConfigError) as e:
        _pull(root, {"Save": "Guardar"}, locale="pt-BR")
    assert "'pt-BR'" in str(e.value) and "'pt_br'" in str(e.value)
    assert (root / CATALOG).read_bytes() == before


def test_a_localization_with_substitutions_is_left_alone(tmp_path, capsys):
    root = tmp_path / "p"
    subs = {"substitutions": {"n": {"argNum": 1}}}
    de_one = {"stringUnit": {"state": "new", "value": "a %#@n@"}, **subs}
    plural = {"variations": {"plural": {"one": _unit("new", "%lld x"),
                                        "other": _unit("new", "%lld xs")}}}
    strings = {
        "One": {"localizations": {"de": de_one}},
        "Many": {"localizations": {"en": plural, "de": dict(subs)}},
    }
    _write(root, CATALOG, _catalog(strings))
    before = (root / CATALOG).read_bytes()
    _pull(root, {"One": "Eins"}, plurals={"Many": {"other": "%lld y"}})
    assert (root / CATALOG).read_bytes() == before
    assert "2 whose localization already has substitutions" in capsys.readouterr().err


def test_only_a_real_escaped_slash_turns_slash_escaping_on():
    xc = _xc()
    body = b'{"sourceLanguage":"en","strings":{"a\\\\/b":{},"x/y":{}}}'
    assert not xc.parse(body, "x").slash
    assert xc.parse(body.replace(b'"x/y"', b'"x\\/y"'), "x").slash
    assert xc.parse(b'{"sourceLanguage":"en","strings":{"a\\\\\\/b":{}}}', "x").slash


def test_a_key_sent_as_singular_and_plural_is_counted_once(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, {"%lld items": "%lld a"}, plurals={"%lld items": {"other": "%lld b"}})
    err = capsys.readouterr().err
    assert "1 sent as a singular for a plural source" in err
    assert "plural for a singular" not in err
    _pull(root, {"Not here": "x"}, plurals={"Not here": {"other": "x"}})
    assert "1 key(s) from Taia are not in" in capsys.readouterr().err


@pytest.mark.parametrize("which", ["xcstrings", "ios-strings"])
def test_a_changed_pull_keeps_the_files_mode(tmp_path, which):
    old = os.umask(0o077)
    try:
        root = tmp_path / "p"
        if which == "xcstrings":
            path = _write(root, CATALOG, _catalog({"Hello": {}}))
            fmt = _fmt()
        else:
            path = _write(root, "de.lproj/Localizable.strings", '"Hello" = "Hi";\n')
            _write(root, "en.lproj/Localizable.strings", '"Hello" = "Hello";\n')
            fmt = get_format("ios-strings", None, "en")
        path.chmod(0o664)
        fmt.write_translations(root, "de", {"Hello": "Hallo"})
        assert path.stat().st_mode & 0o777 == 0o664
        assert "Hallo" in path.read_text("utf-8")
        assert [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        os.umask(old)


def test_the_spelling_is_resolved_catalog_wide(tmp_path):
    root = tmp_path / "p"
    strings = {
        "Save": {"localizations": {"pt-BR": _unit("new", "Salvar")}},
        "Cancel": {},
        "Open": {"localizations": {"fr": _unit("new", "Ouvrir")}},
    }
    _write(root, CATALOG, _catalog(strings))
    _pull(root, {"Save": "Guardar", "Cancel": "Cancelar", "Open": "Abrir"}, locale="pt_BR")
    data = _data(root)["strings"]
    for key in ("Save", "Cancel", "Open"):
        assert "pt_BR" not in data[key]["localizations"]
        assert data[key]["localizations"]["pt-BR"]["stringUnit"]["state"] == "translated"


def test_two_spellings_in_different_strings_are_refused_before_anything_is_written(tmp_path):
    root = tmp_path / "p"
    strings = {
        "First": {},
        "Save": {"localizations": {"pt-BR": _unit("new", "a")}},
        "Open": {"localizations": {"pt_br": _unit("new", "b")}},
    }
    _write(root, CATALOG, _catalog(strings))
    before = (root / CATALOG).read_bytes()
    with pytest.raises(ConfigError) as e:
        _pull(root, {"First": "Erste", "Save": "x"}, locale="pt-BR")
    assert "'pt-BR'" in str(e.value) and "'pt_br'" in str(e.value)
    assert (root / CATALOG).read_bytes() == before


@pytest.mark.parametrize("which", ["xcstrings", "ios-strings"])
def test_a_symlinked_file_is_written_through(tmp_path, which):
    real = tmp_path / "real"
    root = tmp_path / "p"
    if which == "xcstrings":
        target = _write(real, "c.xcstrings", _catalog({"Hello": {}}))
        link = root / CATALOG
        fmt = _fmt()
    else:
        target = _write(real, "de.strings", '"Hello" = "Hi";\n')
        _write(root, "en.lproj/Localizable.strings", '"Hello" = "Hello";\n')
        link = root / "de.lproj/Localizable.strings"
        fmt = get_format("ios-strings", None, "en")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    fmt.write_translations(root, "de", {"Hello": "Hallo"})
    assert link.is_symlink() and link.resolve() == target.resolve()
    assert "Hallo" in target.read_text("utf-8")
    assert [p.name for p in target.parent.iterdir()] == [target.name]
