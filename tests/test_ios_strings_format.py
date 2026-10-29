"""The Apple `.strings` format (taia-ops#594): parsing, escapes, encodings, byte-stable pulls,
insertion, file creation, placeholder refusal, and the CLI end to end, against the fixtures in
`fixtures/ios-strings/`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from taia_strings.errors import ConfigError
from taia_strings.formats import KNOWN_FORMATS, get_format

from .conftest import PROJECT_ID

FIXTURES = Path(__file__).parent.parent / "fixtures" / "ios-strings"
SRC = Path("en.lproj/Localizable.strings")
DE = Path("de.lproj/Localizable.strings")
FR = Path("fr.lproj/Localizable.strings")
BASE = Path("Base.lproj/Localizable.strings")


def _ios():
    from taia_strings.formats import ios_strings

    return ios_strings


def _fmt(path: str | None = None):
    return get_format("ios-strings", path, "en")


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


def _values(path: Path) -> dict[str, str]:
    return {e.key: e.value for e in _ios().load(path).unique()}


def _parse(text: str):
    return _ios().parse(text.encode("utf-8"), "x.strings")


def _entries(root: Path, locale: str = "en") -> dict:
    return {e.key: e for e in _fmt().scan_source(root, locale).entries}


def _pull(root: Path, translations: dict[str, str], locale: str = "de") -> None:
    _fmt().write_translations(root, locale, translations)


# --- registry and config ---------------------------------------------------------------------


def test_registered_and_resolved():
    assert "ios-strings" in KNOWN_FORMATS
    fmt = get_format("ios-strings", None, "en")
    assert fmt.name == "ios-strings"
    assert fmt.supports_plurals is False
    assert fmt.path_for_locale("/r", "de") == Path("/r/de.lproj/Localizable.strings")


def test_path_is_allowed_for_ios_strings_but_not_for_docusaurus():
    assert get_format("ios-strings", "Res/{locale}.lproj/App.strings").name == "ios-strings"
    with pytest.raises(ConfigError, match="only used by formats"):
        get_format("docusaurus-code-json", "{locale}.json")


@pytest.mark.parametrize(
    "pattern",
    ["", "de.lproj/Localizable.strings", "{locale}/{locale}.strings", "/abs/{locale}.strings",
     "../{locale}.strings", "{locale}.lproj/Localizable.xml", "a\\{locale}.strings",
     "{locale}*/x.strings", "values{qualifier}/x.strings"],
)
def test_bad_path_patterns_are_refused(pattern):
    with pytest.raises(ConfigError):
        get_format("ios-strings", pattern)


def test_the_config_file_accepts_the_format(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    (root / "taia-strings.toml").write_text('format = "ios-strings"\n')
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--json"], _env(base_env, root), cwd=root)
    assert result.exit_code == 0, result.stderr


def test_locale_folders_are_used_as_given():
    fmt = _fmt()
    for loc in ("de", "pt-BR", "zh-Hans", "sr-Latn"):
        assert fmt.path_for_locale("/r", loc) == Path(f"/r/{loc}.lproj/Localizable.strings")


# --- parsing -----------------------------------------------------------------------------------


def test_fixture_source_keys_and_context(tmp_path):
    root = _root(tmp_path)
    entries = _entries(root)
    assert list(entries) == [
        "welcome", "cancel", "empty_state", "quote", "order_summary", "cafe", "smile",
        "items_count",
    ]
    assert entries["welcome"].source_text == "Welcome back, %@!"
    assert entries["welcome"].context == "Greeting on the home screen. %@ is the user's first name."
    assert entries["cancel"].context == "Button label"
    assert entries["empty_state"].context == "Shown when the list is empty"
    assert entries["items_count"].context is None
    assert entries["order_summary"].source_text == "%1$@: %2$lld items, total %3$.2f (100%% secure)"


def test_a_header_comment_separated_by_a_blank_line_is_not_context(tmp_path):
    doc = _parse('/* header */\n\n"a" = "b";\n')
    assert doc.entries[0].comments == []
    assert doc.header_end == len("/* header */")


def test_several_comments_are_joined_and_markers_stripped():
    doc = _parse('/* one */\n// two\n  /*\n three\n */\n"a" = "b";')
    assert doc.entries[0].comments == ["one", "two", "three"]


def test_comments_anywhere_between_entries_and_tokens():
    doc = _parse('"a" /* x */ = // y\n "b" /* z */ ;\n/* tail */')
    assert [(e.key, e.value, e.comments) for e in doc.entries] == [("a", "b", [])]


def test_escapes_decode(tmp_path):
    values = _values(_root(tmp_path) / SRC)
    assert values["quote"] == 'She said "hi" and left.\nSecond line\twith a tab and a back\\slash.'
    assert values["smile"] == "Happy ☺ and \U0001F600"
    assert values["cafe"] == "Café ☕ – crème brûlée"


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (r"a\nb", "a\nb"), (r"a\tb", "a\tb"), (r"a\rb", "a\rb"), (r"\0", "\x00"),
        (r"it\'s", "it's"), (r"\\", "\\"), (r"\"", '"'), (r"\U00e9", "é"),
        (r"\UD83D\UDE00", "\U0001F600"), (r"\x", "x"), ("\\" + "u00e9", "u00e9"),
    ],
)
def test_escape_table(raw, text):
    assert _parse(f'"k" = "{raw}";').entries[0].value == text


def test_unquoted_keys_and_values():
    doc = _parse("foo.bar-1 = baz_2;\n")
    assert (doc.entries[0].key, doc.entries[0].value) == ("foo.bar-1", "baz_2")


def test_a_string_may_span_lines():
    assert _parse('"a" = "one\ntwo";').entries[0].value == "one\ntwo"


@pytest.mark.parametrize(
    ("body", "line"),
    [
        ('"a" = "b";\n"c" "d";\n', 2),
        ('"a" = "b";\n\n"c" = "d"\n', 3),
        ('"a" = "unterminated;\n', 1),
        ('/* open\n"a" = "b";', 1),
        ('"a" = "\\U12";', 1),
        ('\n\n"a" = ;', 3),
    ],
)
def test_syntax_errors_name_the_file_and_line(body, line):
    with pytest.raises(ConfigError, match=rf"x\.strings: line {line}:"):
        _ios().parse(body.encode(), "x.strings")


def test_value_spans_cover_the_value_token():
    doc = _parse('"a" = "b c";\n')
    e = doc.entries[0]
    assert doc.text[e.vstart : e.vend] == '"b c"'


# --- duplicates and Base ---------------------------------------------------------------------


def test_duplicate_keys_send_the_last_value_and_say_so(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "first";\n"b" = "x";\n"a" = "last";\n')
    entries = _entries(root)
    assert entries["a"].source_text == "last"
    assert list(entries) == ["a", "b"]
    err = capsys.readouterr().err
    assert "'a'" in err and "en.lproj" in err and "more than once" in err


def test_base_lproj_is_the_source_when_the_source_locale_has_no_file(tmp_path):
    root = tmp_path / "p"
    _write(root, BASE, '"a" = "From base";\n')
    fmt = _fmt()
    assert fmt.has_source(root, "en")
    assert fmt.path_for_locale(root, "en") == root / BASE
    assert [e.source_text for e in fmt.scan_source(root, "en").entries] == ["From base"]


def test_the_source_locale_file_wins_over_base(tmp_path):
    root = tmp_path / "p"
    _write(root, BASE, '"a" = "From base";\n')
    _write(root, SRC, '"a" = "From en";\n')
    assert _fmt().path_for_locale(root, "en") == root / SRC


def test_no_source_at_all(tmp_path):
    assert not _fmt().has_source(tmp_path, "en")


def test_pull_never_writes_base_or_the_source(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, BASE, '"a" = "From base";\n')
    _write(root, SRC, '"a" = "From en";\n')
    before = {p: p.read_bytes() for p in root.rglob("*.strings")}
    _pull(root, {"a": "X"}, locale="en")
    _pull(root, {"a": "X"}, locale="Base")
    assert {p: p.read_bytes() for p in root.rglob("*.strings")} == before
    assert capsys.readouterr().err.count("source locale") == 2


def test_pull_into_a_project_with_only_base_creates_the_target_from_base(tmp_path):
    root = tmp_path / "p"
    _write(root, BASE, '/* c */\n"a" = "A";\n"b" = "B";\n')
    _pull(root, {"a": "Ä"})
    assert (root / DE).read_text(encoding="utf-8") == '/* c */\n"a" = "Ä";\n'
    assert (root / BASE).read_text(encoding="utf-8") == '/* c */\n"a" = "A";\n"b" = "B";\n'


# --- encodings -------------------------------------------------------------------------------


def test_utf16_fixture_is_read():
    doc = _ios().load(FIXTURES / FR)
    assert (doc.encoding, doc.bom, doc.eol) == ("utf-16-le", True, "\r\n")
    assert {e.key: e.value for e in doc.entries} == {"cancel": "Annuler", "cafe": "Café ☕"}


def test_utf8_bom_is_remembered(tmp_path):
    p = _write(tmp_path, "x.strings", b"\xef\xbb\xbf" + '"a" = "é";\n'.encode())
    doc = _ios().load(p)
    assert (doc.encoding, doc.bom) == ("utf-8", True)
    assert doc.entries[0].value == "é"


def test_utf16_be_bom(tmp_path):
    p = _write(tmp_path, "x.strings", b"\xfe\xff" + '"a" = "é";\n'.encode("utf-16-be"))
    doc = _ios().load(p)
    assert (doc.encoding, doc.bom) == ("utf-16-be", True)


def test_utf16_without_a_bom_is_refused(tmp_path):
    p = _write(tmp_path, "x.strings", '"a" = "b";\n'.encode("utf-16-le"))
    with pytest.raises(ConfigError, match="UTF-16 without a byte order mark"):
        _ios().load(p)


def test_invalid_utf8_is_refused(tmp_path):
    p = _write(tmp_path, "x.strings", b'"a" = "\xff\xfe\xfa";\n')
    with pytest.raises(ConfigError, match="not valid UTF-8"):
        _ios().load(p)


def test_pull_into_utf16_keeps_encoding_bom_and_crlf(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"cancel": "Annulez", "welcome": "Bon retour, %@!"}, locale="fr")
    data = (root / FR).read_bytes()
    assert data.startswith(b"\xff\xfe")
    text = data[2:].decode("utf-16-le")
    assert "\n" not in text.replace("\r\n", "")
    assert '"cancel" = "Annulez";' in text
    # no source key precedes it in fr, so it goes after the header, CRLF intact
    assert text.startswith("/* Localizable.strings */\r\n\r\n/* Greeting")
    assert text.index('"welcome"') < text.index('"cancel"')
    assert '/* Greeting on the home screen. %@ is the user\'s first name. */\r\n"welcome"' in text


def test_new_file_copies_the_sources_encoding_bom_and_eol(tmp_path):
    root = tmp_path / "p"
    body = '/* c */\r\n"a" = "A";\r\n"b" = "B";\r\n'
    _write(root, SRC, b"\xff\xfe" + body.encode("utf-16-le"))
    _pull(root, {"b": "Bé"})
    data = (root / DE).read_bytes()
    assert data == b"\xff\xfe" + '"b" = "Bé";\r\n'.encode("utf-16-le")


# --- byte-stable pulls -----------------------------------------------------------------------


def test_a_pull_with_nothing_new_leaves_the_file_byte_identical(tmp_path):
    root = _root(tmp_path)
    before = (root / DE).read_bytes()
    mtime = (root / DE).stat().st_mtime_ns
    _pull(root, _values(root / DE))
    assert (root / DE).read_bytes() == before
    assert (root / DE).stat().st_mtime_ns == mtime


def test_a_pull_with_nothing_new_leaves_a_utf16_file_byte_identical(tmp_path):
    root = _root(tmp_path)
    before = (root / FR).read_bytes()
    mtime = (root / FR).stat().st_mtime_ns
    _pull(root, _values(root / FR), locale="fr")
    assert (root / FR).read_bytes() == before
    assert (root / FR).stat().st_mtime_ns == mtime


def test_equal_text_written_with_other_escapes_is_not_rewritten(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "x";\n')
    _write(root, DE, '"a" = "caf\\U00e9";\n')
    before = (root / DE).read_bytes()
    _pull(root, {"a": "café"})
    assert (root / DE).read_bytes() == before


def test_an_edit_changes_only_the_value_token(tmp_path):
    root = _root(tmp_path)
    before = (root / DE).read_bytes()
    _pull(root, {"cancel": "Zurück"})
    after = (root / DE).read_bytes()
    assert after == before.replace(b'"Abbrechen"', '"Zurück"'.encode())
    assert _values(root / DE)["cancel"] == "Zurück"


def test_values_are_written_escaped_with_non_ascii_literal(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "x";\n')
    _write(root, DE, '"a" = "y";\n')
    text = 'Ä "q" \\ line\none\ttab \x01 \U0001F600 ☕'
    _pull(root, {"a": text})
    raw = (root / DE).read_text(encoding="utf-8")
    assert raw == '"a" = "Ä \\"q\\" \\\\ line\\none\\ttab \\U0001 \U0001F600 ☕";\n'
    assert _values(root / DE)["a"] == text


def test_an_unquoted_value_is_replaced_by_a_quoted_one(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, "a = x;\n")
    _write(root, DE, "a = y; // keep\n")
    _pull(root, {"a": "z z"})
    assert (root / DE).read_text(encoding="utf-8") == 'a = "z z"; // keep\n'


def test_duplicate_keys_in_the_target_edit_the_last_one(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "x";\n')
    _write(root, DE, '"a" = "one";\n"a" = "two";\n')
    _pull(root, {"a": "new"})
    assert (root / DE).read_text(encoding="utf-8") == '"a" = "one";\n"a" = "new";\n'


def test_keys_the_source_no_longer_has_are_left_alone(tmp_path, capsys):
    root = _root(tmp_path)
    before = (root / DE).read_bytes()
    _pull(root, {"only_german": "Geändert", "ghost": "Boo"})
    assert (root / DE).read_bytes() == before
    assert "'ghost'" in capsys.readouterr().err


# --- insertion -------------------------------------------------------------------------------


def test_a_missing_key_goes_after_the_nearest_preceding_source_key(tmp_path):
    root = _root(tmp_path)
    before = (root / DE).read_text(encoding="utf-8")
    _pull(root, {"empty_state": "Noch nichts gebucht."})
    after = (root / DE).read_text(encoding="utf-8")
    assert after == before.replace(
        '"Abbrechen";\n',
        '"Abbrechen";\n\n/* Shown when the list is empty */\n'
        '"empty_state" = "Noch nichts gebucht.";\n',
    )


def test_several_missing_keys_keep_the_source_order(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"smile": "Lächeln ☺", "quote": "Zitat", "empty_state": "Leer"})
    keys = [e.key for e in _ios().load(root / DE).entries]
    assert keys == ["welcome", "cancel", "empty_state", "quote", "cafe", "smile", "only_german"]


def test_a_missing_first_key_goes_after_the_header(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n')
    _write(root, DE, '/* header */\n\n"b" = "Bb";\n')
    _pull(root, {"a": "Aa"})
    assert (root / DE).read_text(encoding="utf-8") == (
        '/* header */\n\n"a" = "Aa";\n\n"b" = "Bb";\n'
    )


def test_a_missing_first_key_without_a_header_goes_on_top(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n')
    _write(root, DE, '"b" = "Bb";\n')
    _pull(root, {"a": "Aa"})
    assert (root / DE).read_text(encoding="utf-8") == '"a" = "Aa";\n"b" = "Bb";\n'


def test_insertion_matches_indent_and_tight_spacing(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n"c" = "C";\n')
    _write(root, DE, '  "a" = "Aa";\n  "c" = "Cc";\n')
    _pull(root, {"b": "Bb"})
    expected = '  "a" = "Aa";\n  "b" = "Bb";\n  "c" = "Cc";\n'
    assert (root / DE).read_text(encoding="utf-8") == expected


def test_insertion_into_a_crlf_file_uses_crlf(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n')
    _write(root, DE, '"a" = "Aa";\r\n')
    _pull(root, {"b": "Bb"})
    assert (root / DE).read_bytes() == b'"a" = "Aa";\r\n"b" = "Bb";\r\n'


def test_insertion_into_a_file_without_entries(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n')
    _write(root, DE, "/* nothing yet */\n")
    _pull(root, {"a": "Aa"})
    assert (root / DE).read_text(encoding="utf-8") == '/* nothing yet */\n"a" = "Aa";\n'


# --- creating a file -------------------------------------------------------------------------


def test_a_missing_file_is_created_from_the_source_without_untranslated_entries(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"cancel": "Cancelar", "welcome": "Bem-vindo, %@!"}, locale="pt-BR")
    out = (root / "pt-BR.lproj/Localizable.strings").read_text(encoding="utf-8")
    assert out == (
        "/* Localizable.strings\n   Sample app */\n\n"
        "/* Greeting on the home screen. %@ is the user's first name. */\n"
        '"welcome" = "Bem-vindo, %@!";\n\n'
        '// Button label\n"cancel" = "Cancelar";\n'
    )
    assert set(_values(root / "pt-BR.lproj/Localizable.strings")) == {"welcome", "cancel"}


def test_nothing_translated_creates_no_file(tmp_path):
    root = _root(tmp_path)
    _pull(root, {}, locale="it")
    assert not (root / "it.lproj").exists()


def test_a_blank_target_file_is_treated_as_missing(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n')
    _write(root, DE, "")
    _pull(root, {"b": "Bb"})
    assert (root / DE).read_text(encoding="utf-8") == '"b" = "Bb";\n'


# --- placeholders ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("welcome", "Willkommen!"),
        ("welcome", "Willkommen, %@ und %@!"),
        ("welcome", "Willkommen, %d!"),
        ("items_count", "%lld Elemente"),
        ("order_summary", "%1$@: %2$lld Artikel, Summe %3$.1f"),
    ],
)
def test_placeholder_drift_is_refused_and_the_rest_is_written(tmp_path, capsys, key, bad):
    root = _root(tmp_path)
    _pull(root, {key: bad, "cancel": "Nein"})
    values = _values(root / DE)
    assert key not in values or values[key] != bad
    assert values["cancel"] == "Nein"
    err = capsys.readouterr().err
    assert f"'{key}'" in err and "refused" in err


def test_reordered_positional_placeholders_and_literal_percent_are_fine(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, {"order_summary": "%3$.2f für %2$lld Artikel bei %1$@ (100%% sicher)"})
    assert "refused" not in capsys.readouterr().err
    assert "order_summary" in _values(root / DE)


def test_a_percent_sign_with_a_space_is_not_a_placeholder(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "Save 50 % today";\n')
    _write(root, DE, '"a" = "x";\n')
    _pull(root, {"a": "Économisez 50 % aujourd'hui"})
    assert "refused" not in capsys.readouterr().err


def test_placeholders_function():
    ph = _ios().placeholders("%@ %1$@ %d %lld %ld %.2f %% %5.1f")
    assert sorted(ph) == sorted(["%@", "%1$@", "%d", "%lld", "%ld", "%.2f", "%5.1f"])


# --- the CLI end to end ----------------------------------------------------------------------


def test_cli_push_sends_keys_and_context(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "ios-strings", "--json"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    segments = fake_taia.state.projects[PROJECT_ID].segments
    assert sorted(segments) == sorted(_entries(root))
    assert segments["welcome"].source_text == "Welcome back, %@!"
    assert segments["welcome"].context == (
        "Greeting on the home screen. %@ is the user's first name."
    )
    assert segments["smile"].source_text == "Happy ☺ and \U0001F600"


def test_cli_push_from_base_lproj(tmp_path, base_env, run_cli, fake_taia):
    root = tmp_path / "p"
    _write(root, BASE, '"hello" = "Hello";\n')
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "ios-strings", "--json"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    assert sorted(fake_taia.state.projects[PROJECT_ID].segments) == ["hello"]


def test_cli_push_without_any_source_is_an_error(tmp_path, base_env, run_cli, fake_taia):
    root = tmp_path / "p"
    root.mkdir()
    result = run_cli(["push", "--format", "ios-strings"], _env(base_env, root))
    assert result.exit_code != 0
    assert "Source locale file not found" in result.stderr


def test_pushing_twice_creates_nothing_new(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    env = _env(base_env, root)
    assert run_cli(["push", "--format", "ios-strings", "--json"], env).exit_code == 0
    second = run_cli(["push", "--format", "ios-strings", "--json"], env)
    assert second.json()["created"] == 0


def test_cli_round_trip_into_a_new_locale(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "es")
    assert run_cli(["push", "--format", "ios-strings"], env).exit_code == 0
    source = {k: e.source_text for k, e in _entries(root).items()}
    for key, text in source.items():
        fake_taia.set_translation(PROJECT_ID, key, "es", f"T:{text}", status="approved")
    result = run_cli(["pull", "--format", "ios-strings", "--locale", "es"], env)
    assert result.exit_code == 0, result.stderr
    assert "refused" not in result.stderr, result.stderr
    expected = {k: f"T:{t}" for k, t in source.items()}
    assert _values(root / "es.lproj/Localizable.strings") == expected
    assert not (root / BASE).exists()


def test_cli_pull_of_a_utf16_target_stays_utf16(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "fr")
    assert run_cli(["push", "--format", "ios-strings"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "cancel", "fr", "Fermer", status="approved")
    fake_taia.set_translation(PROJECT_ID, "empty_state", "fr", "Rien ici.", status="approved")
    result = run_cli(["pull", "--format", "ios-strings", "--locale", "fr"], env)
    assert result.exit_code == 0, result.stderr
    data = (root / FR).read_bytes()
    assert data[:2] == b"\xff\xfe"
    text = data[2:].decode("utf-16-le")
    assert '"cancel" = "Fermer";' in text and '"empty_state" = "Rien ici.";' in text
    assert text.count("\r\n") == text.count("\n")


def test_cli_pull_refuses_a_bad_translation_and_still_writes_the_rest(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "ios-strings"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "welcome", "de", "Willkommen!", status="approved")
    fake_taia.set_translation(PROJECT_ID, "cancel", "de", "Stornieren", status="approved")
    result = run_cli(["pull", "--format", "ios-strings", "--locale", "de"], env)
    assert result.exit_code == 0, result.stderr
    assert "'welcome'" in result.stderr and "refused" in result.stderr
    values = _values(root / DE)
    assert values["cancel"] == "Stornieren"
    assert values["welcome"].startswith("Willkommen zurück")


# --- a comment on the same line as the entry --------------------------------------------------


TRAILING_SRC = (
    '/* ca */\n"a" = "A"; // about a\n/* cb */\n"b" = "B"; // about b\n"c" = "C"; // about c\n'
)


def test_a_same_line_comment_is_not_context_for_the_next_key(tmp_path):
    root = tmp_path / "p"
    _write(
        root,
        SRC,
        '"a" = "A"; // about a\n"b" = "B";\n/* x */ "c" = "C"; /* tail */\n"d" = "D";\n',
    )
    entries = _entries(root)
    assert entries["a"].context == "about a"  # nothing above it, so the trailing comment
    assert entries["b"].context is None
    assert entries["c"].context == "x"  # a leading comment wins
    assert entries["d"].context is None


def test_insertion_goes_after_the_anchors_same_line_comment(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, TRAILING_SRC)
    _write(root, DE, '"a" = "Aa"; // mein a\n"c" = "Cc";\n')
    _pull(root, {"b": "Bb"})
    assert (root / DE).read_text(encoding="utf-8") == (
        '"a" = "Aa"; // mein a\n/* cb */\n"b" = "Bb";\n"c" = "Cc";\n'
    )


def test_an_edit_keeps_the_same_line_comment(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, TRAILING_SRC)
    _write(root, DE, '"a" = "Aa"; // mein a\n')
    _pull(root, {"a": "Neu"})
    assert (root / DE).read_text(encoding="utf-8") == '"a" = "Neu"; // mein a\n'


def test_creating_a_file_drops_an_untranslated_entrys_comments_but_nobody_elses(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, TRAILING_SRC)
    _pull(root, {"c": "Cc"})
    assert (root / DE).read_text(encoding="utf-8") == '"c" = "Cc"; // about c\n'
    _pull(root, {"b": "Bb"}, locale="fr")
    assert (root / "fr.lproj/Localizable.strings").read_text(encoding="utf-8") == (
        '/* cb */\n"b" = "Bb"; // about b\n'
    )


def test_creating_a_file_never_glues_a_kept_entry_into_the_previous_lines_comment(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A"; // note a\n"b" = "B"; "c" = "C";\n')
    _pull(root, {"a": "Aa", "c": "Cc"})
    assert (root / DE).read_text(encoding="utf-8") == '"a" = "Aa"; // note a\n"c" = "Cc";\n'
    assert _values(root / DE) == {"a": "Aa", "c": "Cc"}


def test_creating_a_file_drops_a_same_line_trailing_comment_without_gluing(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A"; /* a\n spans */\n"b" = "B"; /* cc */ "c" = "C";\n')
    _pull(root, {"a": "Aa", "c": "Cc"})
    assert (root / DE).read_text(encoding="utf-8") == '"a" = "Aa"; /* a\n spans */\n"c" = "Cc";\n'


def test_creating_a_file_stays_parseable_when_a_kept_entry_ends_its_line_in_a_comment(tmp_path):
    # The old walk-back put "c" behind a's // comment and left the /* */ dangling.
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A"; // x\n"b" = "B"; "c" = "C"; /* m\n n */\n')
    _pull(root, {"a": "Aa", "c": "Cc"})
    assert (root / DE).read_text(encoding="utf-8") == '"a" = "Aa"; // x\n"c" = "Cc"; /* m\n n */\n'
    assert _values(root / DE) == {"a": "Aa", "c": "Cc"}


def test_creating_a_file_drops_two_entries_sharing_a_line(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A"; // a\n"b" = "B"; "c" = "C";\n"d" = "D";\n')
    _pull(root, {"a": "Aa", "d": "Dd"})
    out = (root / DE).read_text(encoding="utf-8")
    assert out.startswith('"a" = "Aa"; // a\n')
    assert _values(root / DE) == {"a": "Aa", "d": "Dd"}


# --- CR-only line endings ---------------------------------------------------------------------


CR_SRC = '"a" = "A";\r// note\r"b" = "B";\r"c" = "C";\r'


def test_cr_only_files_push_every_key_and_the_comment_is_context(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, CR_SRC)
    entries = _entries(root)
    assert list(entries) == ["a", "b", "c"]
    assert entries["b"].context == "note"
    assert entries["a"].context is None


def test_cr_only_pull_keeps_cr_endings_and_makes_no_duplicates(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, CR_SRC)
    _write(root, DE, '"a" = "Aa";\r"c" = "Cc";\r')
    _pull(root, {"a": "A2", "b": "Bb"})
    assert (root / DE).read_bytes() == b'"a" = "A2";\r// note\r"b" = "Bb";\r"c" = "Cc";\r'
    assert [e.key for e in _ios().load(root / DE).entries] == ["a", "b", "c"]


def test_cr_only_syntax_error_line_numbers():
    with pytest.raises(ConfigError, match="line 2:"):
        _ios().parse(b'"a" = "b";\r"c" "d";\r', "x.strings")


# --- every encoding, line ending and final newline ---------------------------------------------

ENCODINGS = {
    "utf-8": ("utf-8", b""),
    "utf-8-bom": ("utf-8", b"\xef\xbb\xbf"),
    "utf-16-le": ("utf-16-le", b"\xff\xfe"),
    "utf-16-be": ("utf-16-be", b"\xfe\xff"),
}


def _enc(text: str, kind: str, eol: str) -> bytes:
    codec, bom = ENCODINGS[kind]
    return bom + text.replace("\n", eol).encode(codec)


@pytest.mark.parametrize("final_newline", [True, False])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("kind", list(ENCODINGS))
def test_every_encoding_and_line_ending_round_trips_byte_exact(tmp_path, kind, eol, final_newline):
    root = tmp_path / "p"
    tail = "\n" if final_newline else ""
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n"c" = "C";\n')
    original = f'/* h */\n\n"a" = "Aé";\n\n"c" = "Cc";{tail}'
    target = _write(root, DE, _enc(original, kind, eol))
    before = target.read_bytes()

    _pull(root, {"a": "Aé", "c": "Cc"})  # nothing new
    assert target.read_bytes() == before

    _pull(root, {"a": "Ä2", "b": "Bb"})  # one edit, one insertion
    expected = f'/* h */\n\n"a" = "Ä2";\n\n"b" = "Bb";\n\n"c" = "Cc";{tail}'
    assert target.read_bytes() == _enc(expected, kind, eol)


def test_the_utf16_le_fixture_edit_matches_exact_bytes(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"cancel": "Fermer"}, locale="fr")
    expected = (
        '/* Localizable.strings */\n\n/* Button label */\n"cancel" = "Fermer";\n\n'
        '"cafe" = "Café ☕";\n'
    ).replace("\n", "\r\n")
    assert (root / FR).read_bytes() == b"\xff\xfe" + expected.encode("utf-16-le")


# --- bad translation values -------------------------------------------------------------------


def test_non_string_and_blank_values_are_skipped_without_blocking_the_rest(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n"c" = "C";\n')
    _write(root, DE, '"a" = "Aa";\n')
    _fmt().write_translations(root, "de", {"a": None, "b": "   ", "c": "Cc"})
    assert _values(root / DE) == {"a": "Aa", "c": "Cc"}
    err = capsys.readouterr().err
    assert "'a'" in err and "'b'" in err


def test_a_lone_surrogate_is_skipped_with_the_key_named(tmp_path, capsys):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A";\n"b" = "B";\n')
    _fmt().write_translations(root, "de", {"a": "bad \ud83d", "b": "Bb"})
    assert _values(root / DE) == {"b": "Bb"}
    err = capsys.readouterr().err
    assert "'a'" in err and "surrogate" in err


# --- unquoted tokens --------------------------------------------------------------------------


def test_unquoted_tokens_allow_dollar_slash_and_colon():
    doc = _parse("a$b:c/d = x/y:z$;\nk = v; // note\nk2 = http://x.io/a;\n")
    assert [(e.key, e.value) for e in doc.entries] == [
        ("a$b:c/d", "x/y:z$"), ("k", "v"), ("k2", "http://x.io/a"),
    ]


# --- creating a file: removal ranges ----------------------------------------------------------


@pytest.mark.parametrize("kind", ["utf-8", "utf-16-le"])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_adjacent_dropped_entries_with_trailing_space_comments(tmp_path, kind, eol):
    root = tmp_path / "p"
    src = '"a" = "A"; // ca   \n"b" = "B"; // cb\n"c" = "C";\n'
    _write(root, SRC, _enc(src, kind, eol))
    _pull(root, {"c": "CC"})
    assert (root / DE).read_bytes() == _enc('"c" = "CC";\n', kind, eol)
    assert _values(root / DE) == {"c": "CC"}


def test_adjacent_dropped_entries_around_a_kept_one(tmp_path):
    root = tmp_path / "p"
    _write(root, SRC, '"a" = "A"; // ca   \n"b" = "B"; // cb  \n"c" = "C"; // cc \n"d" = "D";\n')
    _pull(root, {"c": "CC"})
    assert (root / DE).read_text(encoding="utf-8") == '"c" = "CC"; // cc\n'


def test_dropping_the_first_entry_keeps_the_header_gap(tmp_path):
    root = tmp_path / "p"
    _write(
        root,
        SRC,
        '/* Localizable.strings\n   Copyright */\n\n"a" = "A";\n"b" = "B";\n',
    )
    _pull(root, {"b": "BB"})
    assert (root / DE).read_text(encoding="utf-8") == (
        '/* Localizable.strings\n   Copyright */\n\n"b" = "BB";\n'
    )
    assert _ios().load(root / DE).entries[0].comments == []
    _pull(root, {"a": "AA"})
    assert (root / DE).read_text(encoding="utf-8") == (
        '/* Localizable.strings\n   Copyright */\n\n"a" = "AA";\n\n"b" = "BB";\n'
    )
