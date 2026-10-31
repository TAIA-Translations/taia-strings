"""The Android `strings.xml` format (taia-ops#582): the qualifier mapping, key and context
extraction, aapt's escaping, byte-stable pulls, placeholder/tag refusal, file creation, the
DOCTYPE refusal, and the CLI end to end, against the shared fixtures in `fixtures/android/`.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from taia_strings.errors import ConfigError
from taia_strings.formats import KNOWN_FORMATS, get_format

from .conftest import PROJECT_ID

ANDROID_FIXTURES = Path(__file__).parent.parent / "fixtures" / "android"
RES = Path("app/src/main/res")
SOURCE_REL = RES / "values" / "strings.xml"
DE_REL = RES / "values-de" / "strings.xml"

BOM = b"\xef\xbb\xbf"
NS = (
    'xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2" '
    'xmlns:tools="http://schemas.android.com/tools"'
)
BILLION_LAUGHS = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<!DOCTYPE resources [\n'
    '  <!ENTITY a "aaaaaaaaaa">\n'
    '  <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">\n'
    ']>\n'
    '<resources><string name="x">&b;</string></resources>\n'
)


def _android():
    # Imported lazily so that, without the module, each test fails on its own.
    from taia_strings.formats import android_files

    return android_files


def _fmt(path: str | None = None):
    return get_format("android", path, "en")


def _root(tmp_path: Path) -> Path:
    dest = tmp_path / "project"
    shutil.copytree(ANDROID_FIXTURES, dest)
    return dest


def _env(base_env: dict[str, str], root: Path) -> dict[str, str]:
    return {**base_env, "TAIA_STRINGS_DIR": str(root)}


def _write(root: Path, rel: Path | str, body: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    return path


def _resources(body: str, eol: str = "\n") -> str:
    return (
        f'<?xml version="1.0" encoding="utf-8"?>{eol}<resources {NS}>{eol}'
        f"{body}{eol}</resources>{eol}"
    )


def _source(tmp_path: Path, body: str) -> Path:
    """A project whose values/strings.xml holds `body`."""
    root = tmp_path / "proj"
    _write(root, SOURCE_REL, _resources(body))
    return root


def _entries(root: Path) -> dict:
    return {e.key: e for e in _fmt().scan_source(root, "en").entries}


def _texts(path: Path) -> dict[str, str]:
    """Decoded Taia text of every translatable `<string>` in a file."""
    android = _android()
    doc = android.load(path)
    return {n: doc.decoded(c).text for n, c in doc.strings().items() if doc.kind(c) == "ok"}


def _pull(root: Path, translations: dict[str, str], locale: str = "de") -> None:
    _fmt().write_translations(root, locale, translations)


def _de(root: Path) -> Path:
    return root / DE_REL


def _lines(path_or_bytes: Path | bytes) -> list[bytes]:
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else path_or_bytes.read_bytes()
    return data.split(b"\n")


def _own_texts(root: Path) -> dict[str, str]:
    """de's current text for each of its translatable strings."""
    return _texts(_de(root))


# --- the qualifier mapping -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("locale", "qualifier"),
    [
        ("de", "-de"),
        ("DE", "-de"),
        ("pt-BR", "-pt-rBR"),
        ("pt_BR", "-pt-rBR"),
        ("pt-br", "-pt-rBR"),
        ("sr-Latn", "-b+sr+Latn"),
        ("sr_latn", "-b+sr+Latn"),
        ("zh-Hant-TW", "-b+zh+Hant+TW"),
        ("es-419", "-b+es+419"),
        ("fil", "-b+fil"),
    ],
)
def test_qualifier_mapping(locale, qualifier):
    assert _android().android_qualifier(locale) == qualifier


@pytest.mark.parametrize(
    "locale", ["", "e", "english", "de-", "-de", "d3", "1de", "de-r€", "de/x", "../x", "de--BR"]
)
def test_bad_locales_are_refused_and_named(locale):
    with pytest.raises(ConfigError) as err:
        _android().android_qualifier(locale)
    assert repr(locale) in str(err.value) or not locale


def test_paths_follow_the_default_pattern(tmp_path):
    fmt = _fmt()
    assert fmt.path_for_locale(tmp_path, "en") == tmp_path / SOURCE_REL
    assert fmt.path_for_locale(tmp_path, "de") == tmp_path / DE_REL
    assert fmt.path_for_locale(tmp_path, "pt-BR") == tmp_path / RES / "values-pt-rBR/strings.xml"
    assert fmt.path_for_locale(tmp_path, "sr-Latn") == (
        tmp_path / RES / "values-b+sr+Latn/strings.xml"
    )
    assert _android().DEFAULT_PATH == "app/src/main/res/values{qualifier}/strings.xml"


def test_a_custom_pattern_is_used(tmp_path):
    fmt = _fmt("res/values{qualifier}/strings.xml")
    assert fmt.path_for_locale(tmp_path, "en") == tmp_path / "res/values/strings.xml"
    assert fmt.path_for_locale(tmp_path, "fr") == tmp_path / "res/values-fr/strings.xml"


@pytest.mark.parametrize(
    ("locale", "legacy_dir"), [("he", "values-iw"), ("id", "values-in"), ("yi", "values-ji")]
)
def test_legacy_iso_folder_is_used_when_only_it_exists(tmp_path, locale, legacy_dir):
    _write(tmp_path, RES / legacy_dir / "strings.xml", _resources(""))
    assert _fmt().path_for_locale(tmp_path, locale) == tmp_path / RES / legacy_dir / "strings.xml"


def test_legacy_fallback_keeps_the_region_and_only_applies_when_the_modern_file_is_missing(
    tmp_path,
):
    _write(tmp_path, RES / "values-iw-rIL" / "strings.xml", _resources(""))
    assert _fmt().path_for_locale(tmp_path, "he-IL") == (
        tmp_path / RES / "values-iw-rIL" / "strings.xml"
    )
    # with no legacy folder, the modern one is the answer, existing or not
    assert _fmt().path_for_locale(tmp_path, "id") == tmp_path / RES / "values-id" / "strings.xml"
    # both exist: the modern one wins
    _write(tmp_path, RES / "values-he" / "strings.xml", _resources(""))
    _write(tmp_path, RES / "values-iw" / "strings.xml", _resources(""))
    assert _fmt().path_for_locale(tmp_path, "he") == tmp_path / RES / "values-he" / "strings.xml"


def test_pull_writes_into_the_legacy_folder(tmp_path):
    root = _source(tmp_path, '    <string name="cancel">Cancel</string>')
    legacy = _write(root, RES / "values-iw" / "strings.xml", _resources(
        '    <string name="cancel">x</string>'))
    _pull(root, {"cancel": "ביטול"}, locale="he")
    assert _texts(legacy) == {"cancel": "ביטול"}
    assert not (root / RES / "values-he").exists()


# --- registry and pattern validation --------------------------------------------------------


def test_android_is_a_known_format_with_the_default_path():
    assert "android" in KNOWN_FORMATS
    assert get_format("android").name == "android"
    with pytest.raises(ConfigError) as err:
        get_format("nonsense")
    assert "android" in str(err.value)


@pytest.mark.parametrize(
    "pattern",
    [
        "",
        "values/strings.xml",  # no {qualifier}
        "values{qualifier}/{qualifier}.xml",  # twice
        "values{qualifier}/strings.{locale}.xml",
        "{locale}/strings.xml",
        "/abs/values{qualifier}/strings.xml",
        "../values{qualifier}/strings.xml",
        "res\\values{qualifier}\\strings.xml",
        "res/values{qualifier}/*.xml",
        "res/values{qualifier}/strings.json",
    ],
)
def test_bad_patterns_are_refused_naming_the_pattern(pattern):
    with pytest.raises(ConfigError) as err:
        get_format("android", pattern, "en")
    assert "Unknown format" not in str(err.value)
    assert (repr(pattern) in str(err.value)) if pattern else ("path must be" in str(err.value))


def test_locale_pattern_error_says_what_to_write():
    with pytest.raises(ConfigError) as err:
        get_format("android", "res/values-{locale}/strings.xml", "en")
    assert "{qualifier}" in str(err.value)


def test_source_path_is_still_po_only():
    with pytest.raises(ConfigError) as err:
        get_format("android", None, "en", "x.pot")
    assert "source_path is only used by format 'po'" in str(err.value)


def test_path_error_for_other_formats_mentions_android():
    with pytest.raises(ConfigError) as err:
        get_format("docusaurus-code-json", "x/{locale}.json", "en")
    assert "android" in str(err.value)


# --- push: keys and context -----------------------------------------------------------------


def test_scan_reads_every_translatable_string_in_file_order(tmp_path):
    entries = _fmt().scan_source(_root(tmp_path), "en").entries
    assert [e.key for e in entries] == [
        "welcome", "cancel", "empty_state", "quoted", "escapes", "at_sign", "markup",
        "html_cdata", "entities", "price", "seats_left", "multiline", "cart_items", "trip_days",
        "logout",
    ]


def test_context_is_the_comment_directly_before_the_string(tmp_path, capsys):
    entries = _entries(_root(tmp_path))
    assert entries["welcome"].context == (
        "Greeting on the home screen. %1$s is the user's first name."
    )
    # two comments in a row are joined with a newline, stripped
    assert entries["empty_state"].context == (
        "Shown when the user has no flights.\nKeep it short, it sits in a card."
    )
    assert entries["cancel"].context is None
    assert entries["logout"].context is None


def test_a_comment_followed_by_another_element_is_not_carried_over(tmp_path):
    root = _source(tmp_path, (
        '    <!-- Items in the cart. -->\n'
        '    <plurals name="p"><item quantity="one">%d</item></plurals>\n'
        '    <!-- About the integer. -->\n'
        '    <integer name="n">1</integer>\n'
        '    <!-- Detached -->\n\n\n'
        '    <string name="after">After</string>\n'
        '    <string name="plain">Plain</string>'
    ))
    entries = _entries(root)
    assert entries["after"].context == "Detached"  # only whitespace between: attached
    assert entries["plain"].context is None


def test_a_comment_before_a_skipped_element_does_not_land_on_the_next_string(tmp_path):
    root = _source(tmp_path, (
        '    <!-- Only for the plural. -->\n'
        '    <plurals name="p"><item quantity="one">%d</item></plurals>\n'
        '    <string name="next">Next</string>'
    ))
    assert _entries(root)["next"].context is None


def test_every_skipped_kind_is_counted_and_named_on_stderr(tmp_path, capsys):
    _fmt().scan_source(_root(tmp_path), "en")
    err = capsys.readouterr().err
    assert str(Path("values") / "strings.xml") in err
    for label in (
        "1 <string-array>", '1 translatable="false"', "1 resource reference",
        "2 other resources",
    ):
        assert label in err, err
    # the fixture's plural is pushed, so it is not "left alone"
    assert "<plurals>" not in err
    assert "'app_name'" in err  # names are shown, up to three
    assert err.count("note:") == 1


def test_skipped_kinds_never_reach_the_keys(tmp_path):
    keys = set(_entries(_root(tmp_path)))
    assert not keys & {
        "app_name", "app_alias", "colors", "max_passengers", "brand",
    }


def test_resource_references_are_skipped_but_an_escaped_at_sign_is_text(tmp_path, capsys):
    root = _source(tmp_path, (
        '    <string name="ref">@string/other</string>\n'
        '    <string name="attr">?attr/colorPrimary</string>\n'
        '    <string name="spaced">  @string/other</string>\n'
        '    <string name="mail">\\@handle</string>\n'
        '    <string name="mid">write to me@example.com</string>'
    ))
    entries = _entries(root)
    assert set(entries) == {"mail", "mid"}
    assert entries["mail"].source_text == "@handle"
    assert "3 resource reference" in capsys.readouterr().err


def test_empty_strings_are_not_pushed(tmp_path):
    root = _source(tmp_path, (
        '    <string name="blank"></string>\n'
        '    <string name="selfclosing"/>\n'
        '    <string name="spaces">   </string>\n'
        '    <string name="real">Real</string>'
    ))
    assert set(_entries(root)) == {"real"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (r"It\'s", "It's"),
        (r"Say \"hi\"", 'Say "hi"'),
        (r"a\nb", "a\nb"),
        (r"a\tb", "a\tb"),
        (r"back \\ slash", "back \\ slash"),
        (r"\@home", "@home"),
        (r"\?what", "?what"),
        (r"\u00e9\u20AC", "é€"),
        (r"\u0041BC", "ABC"),
        (r"drop the \x backslash", "drop the x backslash"),
        ("&lt;&gt;&amp;&apos;&#65;&#x42;", "<>&'AB"),
        (r"\&quot;quoted\&quot;", '"quoted"'),
        ("&quot;  kept  &quot;", "  kept  "),  # a bare quote starts quoted mode, as in aapt
        (r"It&apos;s and It\&apos;s", "It's and It's"),
        ('"  a   b  "', "  a   b  "),
        ('"It\'s quoted"', "It's quoted"),
        (
            "  leading and   inner\t\n  whitespace  collapses ",
            "leading and inner whitespace collapses",
        ),
        ("\n        Wrapped\n        over lines.\n    ", "Wrapped over lines."),
        ("a<!-- note -->b", "ab"),
        ("<![CDATA[<b>x</b> & y]]>", "<b>x</b> & y"),
        ("<![CDATA[a &amp; b]]>", "a &amp; b"),
        (r"<![CDATA[it\'s <i>fine</i>]]>", "it's <i>fine</i>"),
        (
            'Hi <b>there</b> <xliff:g id="n"  example="3">%1$s</xliff:g>',
            'Hi <b>there</b> <xliff:g id="n"  example="3">%1$s</xliff:g>',
        ),
        ('<a href="x?a=1&amp;b=2">link</a>', '<a href="x?a=1&amp;b=2">link</a>'),
    ],
)
def test_text_is_decoded_by_aapts_rules(tmp_path, raw, expected):
    root = _source(tmp_path, f'    <string name="k">{raw}</string>')
    assert _entries(root)["k"].source_text == expected


def test_tags_text_is_still_processed_like_other_text(tmp_path):
    root = _source(tmp_path, '    <string name="k">Don\\\'t <b>stop\\n</b> now</string>')
    assert _entries(root)["k"].source_text == "Don't <b>stop\n</b> now"


def test_fixture_texts_for_the_trickiest_strings(tmp_path):
    entries = _entries(_root(tmp_path))
    assert entries["quoted"].source_text == "  Keep   these  spaces  "
    assert entries["empty_state"].source_text == "You haven't booked anything yet."
    assert entries["escapes"].source_text == (
        'Line one\nLine two\tTabbed "quoted" \\ back @home ?what é'
    )
    assert entries["entities"].source_text == "Fish & chips <3 © €"
    assert entries["multiline"].source_text == "This text is wrapped over several lines."
    assert entries["html_cdata"].source_text == (
        '<b>Bold</b> and <a href="https://example.com/a?b=1&c=2">a link</a>'
    )
    assert entries["welcome"].source_text == (
        'Welcome back, <xliff:g id="name" example="Ana">%1$s</xliff:g>!'
    )
    assert entries["markup"].source_text == (
        "Read the <b>terms</b> and <i>privacy</i> notice, <u>now</u>."
    )


def test_a_crlf_bom_source_reads_the_same(tmp_path):
    root = _root(tmp_path)
    src = root / SOURCE_REL
    plain = _entries(root)
    src.write_bytes(BOM + src.read_bytes().replace(b"\n", b"\r\n"))
    crlf = _entries(root)
    assert {k: e.source_text for k, e in crlf.items()} == {
        k: e.source_text for k, e in plain.items()
    }
    assert {k: e.context for k, e in crlf.items()} == {k: e.context for k, e in plain.items()}


def test_a_missing_source_file_is_an_empty_scan(tmp_path):
    scan = _fmt().scan_source(tmp_path, "en")
    assert scan.entries == []


# --- pull: byte stability -------------------------------------------------------------------


def test_pull_of_unchanged_texts_leaves_the_file_byte_identical(tmp_path):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    os.utime(_de(root), ns=(1_000_000_000, 1_000_000_000))
    _pull(root, _own_texts(root))
    assert _de(root).read_bytes() == before
    assert _de(root).stat().st_mtime_ns == 1_000_000_000  # not even rewritten
    assert not list(_de(root).parent.glob(".*tmp"))


def test_unchanged_texts_are_byte_identical_with_crlf_and_a_bom(tmp_path):
    root = _root(tmp_path)
    data = BOM + _de(root).read_bytes().replace(b"\n", b"\r\n")
    _de(root).write_bytes(data)
    _pull(root, _own_texts(root))
    assert _de(root).read_bytes() == data


def test_a_different_encoding_of_the_same_text_is_not_rewritten(tmp_path):
    # `Wei&#223;` and `Weiß` decode to the same text: nothing to change, nothing rewritten.
    root = _root(tmp_path)
    _write(root, DE_REL, _resources(
        '    <string name="cancel">Wei&#223;</string>\n'
        '    <string name="logout">Abmelden</string>'))
    before = _de(root).read_bytes()
    _pull(root, {"cancel": "Weiß"})
    assert _de(root).read_bytes() == before


def test_changing_one_string_changes_exactly_one_line(tmp_path):
    root = _root(tmp_path)
    before = _lines(_de(root))
    texts = _own_texts(root)
    texts["cancel"] = "Stornieren"
    _pull(root, texts)
    after = _lines(_de(root))
    assert len(after) == len(before)
    changed = [(b, a) for b, a in zip(before, after, strict=True) if b != a]
    assert changed == [(
        b'  <string name="cancel" >Abbrechen</string >',
        b'  <string name="cancel" >Stornieren</string >',
    )]


def test_comments_attribute_order_and_untouched_elements_survive(tmp_path):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    _pull(root, {"logout": "Ausloggen"})
    after = _de(root).read_bytes()
    assert after == before.replace(b">Abmelden<", b">Ausloggen<")


def test_a_self_closing_string_gets_its_text(tmp_path):
    root = _source(tmp_path, '    <string name="cancel">Cancel</string>')
    _write(root, DE_REL, _resources('    <string name="cancel" />'))
    _pull(root, {"cancel": "Abbrechen"})
    assert b'<string name="cancel">Abbrechen</string>' in _de(root).read_bytes()
    assert _texts(_de(root)) == {"cancel": "Abbrechen"}


def test_an_empty_translation_or_a_non_string_is_skipped_and_counted(tmp_path, capsys):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    _pull(root, {"cancel": "", "logout": None, "welcome": "   "})
    assert _de(root).read_bytes() == before
    assert "left 3 key(s) unwritten" in capsys.readouterr().err


def test_translations_for_non_strings_are_skipped_and_counted(tmp_path, capsys):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    _pull(root, {
        "app_name": "X", "cart_items": "y", "app_alias": "z", "colors": "c", "nowhere": "n",
    })
    assert _de(root).read_bytes() == before
    err = capsys.readouterr().err
    assert "left 5 key(s) unwritten" in err


def test_pull_notes_what_the_target_leaves_alone(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, {"cancel": "Stornieren"})
    err = capsys.readouterr().err
    assert '1 translatable="false"' in err and "<plurals>" not in err


def test_writing_to_the_source_locale_is_refused_with_a_warning(tmp_path, capsys):
    root = _root(tmp_path)
    before = (root / SOURCE_REL).read_bytes()
    _fmt().write_translations(root, "en", {"cancel": "Abort"})
    assert (root / SOURCE_REL).read_bytes() == before
    assert "source locale" in capsys.readouterr().err
    assert sorted(p.name for p in (root / RES).iterdir()) == [
        "values", "values-de", "values-pl", "values-sl",
    ]


# --- pull: escaping on the way out ----------------------------------------------------------


def test_a_french_apostrophe_is_written_escaped(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"empty_state": "Vous n'avez encore rien réservé."}, locale="fr")
    data = (root / RES / "values-fr" / "strings.xml").read_text(encoding="utf-8")
    assert "Vous n\\'avez encore rien réservé." in data
    assert "n'avez" not in data
    assert _texts(root / RES / "values-fr" / "strings.xml")["empty_state"] == (
        "Vous n'avez encore rien réservé."
    )


@pytest.mark.parametrize(
    "text",
    [
        "It's",
        'Say "hi"',
        "Line\nbreak\tand tab",
        "back \\ slash",
        "@mention first",
        "?question first",
        "Fish & chips <3",
        "5 > 3 and a < b",
        "  leading and trailing  ",
        "two  spaces   inside",
        "trailing space ",
        "ünïcödé € and 😀",
        "Read the <b>terms</b> now",
    ],
)
def test_written_text_decodes_back_to_the_same_text(tmp_path, text):
    root = _source(tmp_path, (
        '    <string name="k">Read the <b>terms</b> now</string>'
        if "<b>" in text else '    <string name="k">Source</string>'))
    _pull(root, {"k": text}, locale="fr")
    assert _texts(root / RES / "values-fr" / "strings.xml") == {"k": text}


def test_xml_special_characters_are_escaped_and_the_file_stays_well_formed(tmp_path):
    root = _source(tmp_path, '    <string name="k">Source</string>')
    _pull(root, {"k": "A & B <3"}, locale="fr")
    data = (root / RES / "values-fr" / "strings.xml").read_text(encoding="utf-8")
    assert "A &amp; B &lt;3" in data
    _android().load(root / RES / "values-fr" / "strings.xml")  # parses


def test_a_leading_at_sign_is_written_escaped(tmp_path):
    root = _source(tmp_path, '    <string name="k">Source</string>')
    _pull(root, {"k": "@home"}, locale="fr")
    data = (root / RES / "values-fr" / "strings.xml").read_text(encoding="utf-8")
    assert ">\\@home<" in data


def test_cdata_stays_cdata(tmp_path):
    root = _root(tmp_path)
    _write(root, DE_REL, _resources(
        '    <string name="html_cdata"><![CDATA[<b>Alt</b>]]></string>\n'
        '    <string name="cancel">Abbrechen</string>'))
    new = '<b>Fett</b> und <a href="https://example.com/a?b=1&c=2">ein Link</a> it\'s'
    _pull(root, {"html_cdata": new})
    data = _de(root).read_text(encoding="utf-8")
    assert '<string name="html_cdata"><![CDATA[<b>Fett</b> und <a href=\\"https://example.com/a?b=1&c=2\\">ein Link</a> it\\\'s]]></string>' in data  # noqa: E501
    assert "&amp;" not in data
    assert _texts(_de(root))["html_cdata"] == new


def test_a_cdata_translation_containing_the_terminator_is_refused(tmp_path, capsys):
    root = _root(tmp_path)
    _write(root, DE_REL, _resources(
        '    <string name="html_cdata"><![CDATA[<b>Alt</b>]]></string>'))
    before = _de(root).read_bytes()
    _pull(root, {"html_cdata": '<b>x ]]> y</b> and <a href="https://example.com/a?b=1&c=2">l</a>'})
    assert _de(root).read_bytes() == before
    assert "'html_cdata'" in capsys.readouterr().err


def test_inline_tags_are_written_verbatim_not_escaped(tmp_path):
    root = _root(tmp_path)
    text = 'Willkommen zurück, <xliff:g id="name" example="Ana">%1$s</xliff:g>, schön!'
    _pull(root, {"welcome": text})
    data = _de(root).read_text(encoding="utf-8")
    assert (
        'tools:ignore="PluralsCandidate"   name="welcome">Willkommen zurück, '
        '<xliff:g id="name" example="Ana">%1$s</xliff:g>, schön!</string>' in data
    )


# --- pull: refusal --------------------------------------------------------------------------


def test_a_dropped_placeholder_is_refused_with_the_key_named_and_others_are_written(
    tmp_path, capsys
):
    root = _root(tmp_path)
    before = _lines(_de(root))
    _pull(root, {
        "welcome": 'Willkommen zurück, <xliff:g id="name" example="Ana"></xliff:g>!',
        "cancel": "Stornieren",
    })
    err = capsys.readouterr().err
    assert "refused 1 translation(s)" in err
    assert "'welcome'" in err and "%1$s" in err
    after = _lines(_de(root))
    changed = [a for b, a in zip(before, after, strict=True) if b != a]
    assert changed == [b'  <string name="cancel" >Stornieren</string >']


def test_a_dropped_xliff_g_is_refused_with_the_key_named(tmp_path, capsys):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    _pull(root, {"welcome": "Willkommen zurück, %1$s!", "logout": "Ausloggen"})
    err = capsys.readouterr().err
    assert "'welcome'" in err and "xliff:g" in err
    after = _de(root).read_bytes()
    assert after == before.replace(b">Abmelden<", b">Ausloggen<")


def test_an_extra_placeholder_is_refused(tmp_path, capsys):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    _pull(root, {"cancel": "Abbrechen %s"})
    assert _de(root).read_bytes() == before
    assert "'cancel'" in capsys.readouterr().err


def test_reordered_placeholders_are_fine(tmp_path):
    root = _root(tmp_path)
    text = '<xliff:g id="flight" example="VA 123">%2$s</xliff:g> hat %1$d Plätze'
    _pull(root, {"seats_left": text})
    assert _own_texts(root)["seats_left"] == text


def test_formatted_false_skips_the_placeholder_check(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, {"price": "Nur 100%s davon", "cancel": "Abbrechen %s"})
    err = capsys.readouterr().err
    assert _own_texts(root)["price"] == "Nur 100%s davon"
    assert "'price'" not in err
    assert "'cancel'" in err  # the same text on a formatted string is refused


def test_a_french_percent_with_a_space_is_not_a_placeholder(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, {"cancel": "Annuler 100 % de la réservation"})
    assert _own_texts(root)["cancel"] == "Annuler 100 % de la réservation"
    assert "refused" not in capsys.readouterr().err


def test_a_literal_double_percent_is_not_a_placeholder(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k">100%% sure</string>')
    _pull(root, {"k": "100%% sicher"}, locale="de")
    assert _texts(root / DE_REL) == {"k": "100%% sicher"}
    assert "refused" not in capsys.readouterr().err


def test_tags_that_cross_are_refused_with_the_key_named(tmp_path, capsys):
    root = _root(tmp_path)
    _write(root, DE_REL, _resources(
        '    <string name="markup">Lies die <b>Bedingungen</b> und <i>Datenschutz</i> '
        '<u>jetzt</u>.</string>'))
    before = _de(root).read_bytes()
    crossed = "Lies die <b>Bedingungen und <i>Datenschutz</b> hinweis</i> <u>jetzt</u>."
    _pull(root, {"markup": crossed})
    assert _de(root).read_bytes() == before
    err = capsys.readouterr().err
    assert "'markup'" in err and "refused" in err


def test_a_dropped_or_added_html_tag_is_refused(tmp_path, capsys):
    root = _root(tmp_path)
    _write(root, DE_REL, _resources(
        '    <string name="markup">Lies die <b>Bedingungen</b> und <i>Datenschutz</i> '
        '<u>jetzt</u>.</string>'))
    before = _de(root).read_bytes()
    _pull(root, {"markup": "Lies die Bedingungen und <i>Datenschutz</i> <u>jetzt</u>."})
    assert _de(root).read_bytes() == before
    assert "'markup'" in capsys.readouterr().err


def test_a_refused_key_is_not_created_in_a_new_file(tmp_path, capsys):
    root = _root(tmp_path)
    _pull(root, {"welcome": "Bonjour !", "cancel": "Annuler"}, locale="fr")
    fr = _texts(root / RES / "values-fr" / "strings.xml")
    assert fr == {"cancel": "Annuler"}
    assert "'welcome'" in capsys.readouterr().err


# --- pull: placement and file creation --------------------------------------------------------


def test_a_missing_key_goes_after_the_nearest_preceding_source_key_with_its_indent(tmp_path):
    root = _root(tmp_path)
    before = _de(root).read_bytes()
    _pull(root, {"empty_state": "Du hast noch nichts gebucht."})
    after = _de(root).read_bytes()
    anchor = b'  <string name="cancel" >Abbrechen</string >'
    assert after == before.replace(
        anchor, anchor + b'\n  <string name="empty_state">Du hast noch nichts gebucht.</string>'
    )


def test_several_missing_keys_keep_the_source_order(tmp_path):
    root = _root(tmp_path)
    _pull(root, {
        "markup": "Lies die <b>Bedingungen</b> und <i>Datenschutz</i>, <u>jetzt</u>.",
        "empty_state": "Noch nichts.",
        "quoted": '"  Behalte   das  "',
    })
    names = [n for n in _android().load(_de(root)).strings()]
    assert names.index("cancel") + 1 == names.index("empty_state")
    assert names.index("empty_state") < names.index("quoted") < names.index("markup")
    assert names.index("markup") < names.index("seats_left")


def test_a_key_with_no_preceding_key_in_the_target_goes_after_the_resources_tag(tmp_path):
    root = _source(tmp_path, (
        '    <string name="first">First</string>\n'
        '    <string name="second">Second</string>'))
    _write(root, DE_REL, _resources('      <string name="second">Zweite</string>'))
    _pull(root, {"first": "Erste"})
    data = _de(root).read_text(encoding="utf-8")
    assert data.index('name="first"') < data.index('name="second"')
    assert "\n      <string name=\"first\">Erste</string>\n      <string name=\"second\">" in data


def test_an_inserted_key_uses_crlf_and_keeps_the_bom(tmp_path):
    root = _root(tmp_path)
    _de(root).write_bytes(BOM + _de(root).read_bytes().replace(b"\n", b"\r\n"))
    _pull(root, {"empty_state": "Noch nichts."})
    data = _de(root).read_bytes()
    assert data.startswith(BOM)
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert b'>Abbrechen</string >\r\n  <string name="empty_state">Noch nichts.</string>\r\n' in data


def test_an_inserted_key_carries_only_the_formatted_attribute(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"price": "Nur 100% davon"})
    data = _de(root).read_text(encoding="utf-8")
    assert '<string name="price" formatted="false">Nur 100% davon</string>' in data
    _pull(root, {"welcome": 'Hallo <xliff:g id="name" example="Ana">%1$s</xliff:g>'})
    assert "tools:" not in data.split('name="price"')[1].split("\n")[0]


def test_a_missing_target_is_created_from_the_source_with_untranslated_strings_omitted(
    tmp_path,
):
    root = _root(tmp_path)
    src = (root / SOURCE_REL).read_bytes()
    _pull(root, {
        "welcome": 'Bienvenue, <xliff:g id="name" example="Ana">%1$s</xliff:g> !',
        "cancel": "Annuler",
        "logout": "Se déconnecter",
        "app_name": "Voltair FR",
        "cart_items": "x",
        "max_passengers": "y",
    }, locale="fr")
    fr = root / RES / "values-fr" / "strings.xml"
    data = fr.read_bytes()
    text = data.decode("utf-8")
    # the prolog and the root start tag, namespaces included, are the source's
    prolog = src[: src.index(b"\n\n    <!--")]
    assert data.startswith(prolog)
    assert text.startswith('<?xml version="1.0" encoding="utf-8"?>')
    assert 'xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2"' in text
    assert 'xmlns:tools="http://schemas.android.com/tools"' in text
    # translated strings keep their start tag (tools: attribute) and attached comment
    assert (
        '<!-- Greeting on the home screen. %1$s is the user\'s first name. -->\n'
        '    <string name="welcome" tools:ignore="PluralsCandidate">Bienvenue, '
        '<xliff:g id="name" example="Ana">%1$s</xliff:g> !</string>'
    ) in text
    assert text.endswith("</string>\n</resources>\n")
    assert list(_texts(fr)) == ["welcome", "cancel", "logout"]
    # nothing untranslated, nothing that is not a string
    for gone in (
        "app_name", "app_alias", "cart_items", "colors", "max_passengers", "brand", "empty_state",
        "Shown when the user has no flights", "<plurals", "<string-array", "<integer", "<color",
    ):
        assert gone not in text, gone


def test_a_created_target_with_crlf_source_keeps_crlf(tmp_path):
    root = _root(tmp_path)
    src = root / SOURCE_REL
    src.write_bytes(BOM + src.read_bytes().replace(b"\n", b"\r\n"))
    _pull(root, {"cancel": "Annuler"}, locale="fr")
    data = (root / RES / "values-fr" / "strings.xml").read_bytes()
    assert data.startswith(BOM)
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert _texts(root / RES / "values-fr" / "strings.xml") == {"cancel": "Annuler"}


def test_a_created_target_keeps_cdata_as_cdata(tmp_path):
    root = _root(tmp_path)
    _pull(root, {
        "html_cdata": '<b>Gras</b> et <a href="https://example.com/a?b=1&c=2">lien</a> l\'ami',
    }, locale="fr")
    data = (root / RES / "values-fr" / "strings.xml").read_text(encoding="utf-8")
    assert "<![CDATA[<b>Gras</b> et <a href=\\\"https://example.com/a?b=1&c=2\\\">lien</a> l\\'ami]]>" in data  # noqa: E501


def test_nothing_translated_creates_no_file_and_no_directory(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"app_name": "x", "cart_items": "y", "unknown": "z", "cancel": ""}, locale="fr")
    assert not (root / RES / "values-fr").exists()


def test_an_empty_target_file_is_created_from_the_source(tmp_path):
    root = _root(tmp_path)
    _write(root, RES / "values-fr" / "strings.xml", b"")
    _pull(root, {"cancel": "Annuler"}, locale="fr")
    assert _texts(root / RES / "values-fr" / "strings.xml") == {"cancel": "Annuler"}


def test_a_region_locale_creates_the_right_folder(tmp_path):
    root = _root(tmp_path)
    _pull(root, {"cancel": "Cancelar"}, locale="pt-BR")
    _pull(root, {"cancel": "Otkazi"}, locale="sr-Latn")
    assert _texts(root / RES / "values-pt-rBR" / "strings.xml") == {"cancel": "Cancelar"}
    assert _texts(root / RES / "values-b+sr+Latn" / "strings.xml") == {"cancel": "Otkazi"}


def test_no_source_and_no_target_writes_nothing(tmp_path, capsys):
    _pull(tmp_path, {"cancel": "Annuler"}, locale="fr")
    assert not any(tmp_path.iterdir())
    assert "nothing written" in capsys.readouterr().err


# --- DOCTYPE, encoding, malformed ---------------------------------------------------------------


def test_a_doctype_in_the_source_is_refused_on_push(tmp_path):
    root = tmp_path / "p"
    _write(root, SOURCE_REL, BILLION_LAUGHS)
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert "DOCTYPE" in str(err.value) and "strings.xml" in str(err.value)


@pytest.mark.parametrize(
    "prolog",
    [
        "<!DOCTYPE resources>\n",
        '<!DOCTYPE resources [<!ENTITY a "b">]>\n',
        '<!ENTITY a "b">\n',
    ],
)
def test_any_doctype_or_entity_declaration_is_refused(tmp_path, prolog):
    root = tmp_path / "p"
    _write(root, SOURCE_REL, prolog + "<resources><string name='a'>A</string></resources>\n")
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert "DOCTYPE" in str(err.value) or "ENTITY" in str(err.value)


def test_a_doctype_in_the_target_is_refused_on_pull_and_the_file_is_left_alone(tmp_path):
    root = _root(tmp_path)
    _write(root, DE_REL, BILLION_LAUGHS)
    with pytest.raises(ConfigError) as err:
        _pull(root, {"cancel": "Abbrechen"})
    assert "DOCTYPE" in str(err.value)
    assert _de(root).read_text(encoding="utf-8") == BILLION_LAUGHS


def test_a_doctype_in_the_source_is_refused_on_pull(tmp_path):
    root = tmp_path / "p"
    _write(root, SOURCE_REL, BILLION_LAUGHS)
    with pytest.raises(ConfigError) as err:
        _pull(root, {"x": "y"}, locale="fr")
    assert "DOCTYPE" in str(err.value)
    assert not (root / RES / "values-fr").exists()


def test_a_non_utf8_declared_encoding_is_refused_naming_the_file(tmp_path):
    root = tmp_path / "p"
    _write(root, SOURCE_REL,
           '<?xml version="1.0" encoding="ISO-8859-1"?>\n<resources>'
           '<string name="a">A</string></resources>\n')
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert "strings.xml" in str(err.value) and "ISO-8859-1" in str(err.value)


def test_utf8_declared_in_any_case_is_accepted(tmp_path):
    root = tmp_path / "p"
    _write(root, SOURCE_REL,
           "<?xml version='1.0' encoding='UTF-8'?>\n<resources>"
           "<string name='a'>A</string></resources>\n")
    assert [e.key for e in _fmt().scan_source(root, "en").entries] == ["a"]


@pytest.mark.parametrize("enc", ["utf8", "UTF_8"])
def test_a_utf8_spelling_expat_does_not_read_as_utf8_is_refused(tmp_path, enc):
    # expat treats these as an unknown single-byte encoding and refuses any non-ASCII byte,
    # so the first pull that wrote one would leave a file neither CLI could read again.
    root = tmp_path / "p"
    _write(root, SOURCE_REL,
           f'<?xml version="1.0" encoding="{enc}"?>\n<resources>'
           '<string name="a">A</string></resources>\n')
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert f"encoding={enc!r}" in str(err.value)


@pytest.mark.parametrize(
    "data",
    [
        b'<?xml version="1.0" encoding="utf-8"?><resources><string name="a">\xe9</string>'
        b"</resources>",
        b"\xff\xfe<\x00r\x00/\x00>\x00",
    ],
)
def test_bytes_that_are_not_utf8_are_refused(tmp_path, data):
    root = tmp_path / "p"
    _write(root, SOURCE_REL, data)
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert "strings.xml" in str(err.value) and "UTF-8" in str(err.value)


def test_malformed_xml_is_refused_naming_the_file_and_line(tmp_path):
    root = tmp_path / "p"
    _write(root, SOURCE_REL,
           '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
           '<string name="a">A</resources>\n')
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    msg = str(err.value)
    assert str(root / SOURCE_REL) in msg and ":3" in msg


def test_a_malformed_target_is_refused_on_pull_and_left_alone(tmp_path):
    root = _root(tmp_path)
    _write(root, DE_REL, '<resources><string name="cancel">Abbrechen</resources>')
    before = _de(root).read_bytes()
    with pytest.raises(ConfigError) as err:
        _pull(root, {"cancel": "Stornieren"})
    assert str(_de(root)) in str(err.value)
    assert _de(root).read_bytes() == before


def test_the_root_must_be_resources(tmp_path):
    root = tmp_path / "p"
    _write(root, SOURCE_REL, '<?xml version="1.0"?><manifest/>')
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert "resources" in str(err.value)


def test_a_duplicate_string_name_is_refused(tmp_path):
    root = _source(tmp_path, (
        '    <string name="a">A</string>\n    <string name="a">B</string>'))
    with pytest.raises(ConfigError) as err:
        _fmt().scan_source(root, "en")
    assert "'a'" in str(err.value)


# --- the CLI end to end ---------------------------------------------------------------------


def _server_keys(fake_taia) -> list[str]:
    return sorted(fake_taia.state.projects[PROJECT_ID].segments)


def test_cli_push_sends_the_keys_with_context_and_names_the_skipped_kinds(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "android", "--json"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    assert _server_keys(fake_taia) == sorted(_entries(root))
    segments = fake_taia.state.projects[PROJECT_ID].segments
    assert segments["welcome"].source_text == (
        'Welcome back, <xliff:g id="name" example="Ana">%1$s</xliff:g>!'
    )
    assert segments["welcome"].context == (
        "Greeting on the home screen. %1$s is the user's first name."
    )
    assert segments["empty_state"].source_text == "You haven't booked anything yet."
    for label in ("<string-array>", 'translatable="false"', "resource reference",
                  "other resources"):
        assert label in result.stderr, result.stderr
    assert "<plurals>" not in result.stderr


def test_pushing_twice_creates_nothing_new(tmp_path, base_env, run_cli, fake_taia):
    root = _root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    env = _env(base_env, root)
    assert run_cli(["push", "--format", "android", "--json"], env).exit_code == 0
    second = run_cli(["push", "--format", "android", "--json"], env)
    assert second.exit_code == 0, second.stderr
    assert second.json()["created"] == 0


def test_cli_round_trip_push_then_pull_every_key_back_unchanged(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    # a copy of values/ is the German file, every string "translated" with its own source
    _write(root, DE_REL, (root / SOURCE_REL).read_bytes())
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "android"], env).exit_code == 0
    source_texts = {
        e.key: e.source_text for e in _fmt().scan_source(root, "en").entries if e.forms is None
    }
    for key, text in source_texts.items():
        fake_taia.set_translation(PROJECT_ID, key, "de", text, status="approved")
    before = _de(root).read_bytes()
    result = run_cli(["pull", "--format", "android", "--locale", "de", "--full"], env)
    assert result.exit_code == 0, result.stderr
    assert "refused" not in result.stderr
    assert _texts(_de(root)) == source_texts
    assert _de(root).read_bytes() == before


def test_cli_round_trip_of_changed_texts_into_a_new_locale(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "fr")
    assert run_cli(["push", "--format", "android"], env).exit_code == 0
    source_texts = {
        e.key: e.source_text for e in _fmt().scan_source(root, "en").entries if e.forms is None
    }
    for key, text in source_texts.items():
        fake_taia.set_translation(PROJECT_ID, key, "fr", f"T:{text}", status="approved")
    result = run_cli(["pull", "--format", "android", "--locale", "fr"], env)
    assert result.exit_code == 0, result.stderr
    assert "refused" not in result.stderr, result.stderr
    fr = root / RES / "values-fr" / "strings.xml"
    assert _texts(fr) == {k: f"T:{t}" for k, t in source_texts.items()}
    # the apostrophe is written escaped, never raw
    assert "T:You haven\\'t booked" in fr.read_text(encoding="utf-8")


def test_cli_pull_refuses_a_bad_translation_and_still_writes_the_rest(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "android"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "welcome", "de", "Willkommen!", status="approved")
    fake_taia.set_translation(PROJECT_ID, "cancel", "de", "Stornieren", status="approved")
    result = run_cli(["pull", "--format", "android", "--locale", "de"], env)
    assert result.exit_code == 0, result.stderr
    assert "'welcome'" in result.stderr and "refused" in result.stderr
    texts = _own_texts(root)
    assert texts["cancel"] == "Stornieren"
    assert texts["welcome"].startswith("Willkommen zurück")


def test_cli_pull_to_a_regional_locale_uses_the_qualifier_folder(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "pt-BR")
    assert run_cli(["push", "--format", "android"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "cancel", "pt-BR", "Cancelar", status="approved")
    result = run_cli(["pull", "--format", "android", "--locale", "pt-BR"], env)
    assert result.exit_code == 0, result.stderr
    assert _texts(root / RES / "values-pt-rBR" / "strings.xml") == {"cancel": "Cancelar"}


def test_cli_with_a_custom_path_from_toml(tmp_path, base_env, run_cli, fake_taia):
    root = tmp_path / "proj"
    _write(root, "res/values/strings.xml", _resources('    <string name="cancel">Cancel</string>'))
    (root / "taia-strings.toml").write_text(
        'format = "android"\npath = "res/values{qualifier}/strings.xml"\n', encoding="utf-8")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    push = run_cli(["push", "--json"], env, cwd=root)
    assert push.exit_code == 0, push.stderr
    assert _server_keys(fake_taia) == ["cancel"]
    fake_taia.set_translation(PROJECT_ID, "cancel", "de", "Abbrechen", status="approved")
    pull = run_cli(["pull", "--locale", "de"], env, cwd=root)
    assert pull.exit_code == 0, pull.stderr
    assert _texts(root / "res/values-de/strings.xml") == {"cancel": "Abbrechen"}


def test_cli_a_bad_path_pattern_in_toml_is_an_error(tmp_path, base_env, run_cli, fake_taia):
    (tmp_path / "taia-strings.toml").write_text(
        'format = "android"\npath = "res/values/strings.xml"\n', encoding="utf-8")
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push"], _env(base_env, tmp_path), cwd=tmp_path)
    assert result.exit_code != 0
    assert "{qualifier}" in result.stderr
    assert _server_keys(fake_taia) == []


def test_cli_a_doctype_source_fails_push_and_sends_nothing(
    tmp_path, base_env, run_cli, fake_taia
):
    root = tmp_path / "p"
    _write(root, SOURCE_REL, BILLION_LAUGHS)
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "android"], _env(base_env, root))
    assert result.exit_code != 0
    assert "DOCTYPE" in result.stderr
    assert _server_keys(fake_taia) == []


def test_cli_a_non_utf8_source_fails_push_naming_the_file(tmp_path, base_env, run_cli, fake_taia):
    root = tmp_path / "p"
    _write(root, SOURCE_REL,
           '<?xml version="1.0" encoding="ISO-8859-1"?><resources>'
           '<string name="a">A</string></resources>')
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "android"], _env(base_env, root))
    assert result.exit_code != 0
    assert "strings.xml" in result.stderr and "ISO-8859-1" in result.stderr
    assert _server_keys(fake_taia) == []


# --- review round 1 -------------------------------------------------------------------------

CDATA_LINK = (
    '    <string name="html"><![CDATA[<b>Bold</b> and '
    '<a href=\\"https://example.com/?a=1&b=2\\">a link</a> %d]]></string>'
)


def test_cdata_html_is_not_written_as_markup_into_a_plain_target(tmp_path):
    root = _source(tmp_path, '    <string name="html"><![CDATA[<b>Bold</b> %d]]></string>')
    _write(root, DE_REL, _resources('    <string name="html">Alt %d</string>'))
    _pull(root, {"html": "<b>Fett</b> %d"})
    data = _de(root).read_text(encoding="utf-8")
    assert '<string name="html"><![CDATA[<b>Fett</b> %d]]></string>' in data
    assert '<string name="html"><b>' not in data


def test_a_cdata_link_with_an_ampersand_is_written_not_refused(tmp_path, capsys):
    root = _source(tmp_path, CDATA_LINK)
    _write(root, DE_REL, _resources('    <string name="html">Alt %d</string>'))
    text = '<b>Fett</b> und <a href="https://example.com/?a=1&b=2">ein Link</a> %d'
    _pull(root, {"html": text})
    assert "refused" not in capsys.readouterr().err
    assert "<![CDATA[<b>Fett</b>" in _de(root).read_text(encoding="utf-8")
    assert _texts(_de(root))["html"] == text


def test_product_variants_are_skipped_and_named_not_a_duplicate(tmp_path, capsys):
    root = _source(
        tmp_path,
        '    <string name="x" product="tablet">Tablet</string>\n'
        '    <string name="x" product="default">Phone</string>\n'
        '    <string name="y">Why</string>',
    )
    assert [e.key for e in _fmt().scan_source(root, "en").entries] == ["y"]
    assert 'product="..."' in capsys.readouterr().err
    _pull(root, {"x": "Telefon", "y": "Warum"}, locale="fr")
    fr = (root / RES / "values-fr" / "strings.xml").read_text(encoding="utf-8")
    assert "Warum" in fr and "Telefon" not in fr
    assert "'x'" in capsys.readouterr().err


def test_the_same_name_without_a_product_is_still_a_duplicate(tmp_path):
    root = _source(
        tmp_path,
        '    <string name="x">One</string>\n    <string name="x">Two</string>',
    )
    with pytest.raises(ConfigError, match="duplicate"):
        _fmt().scan_source(root, "en")


@pytest.mark.parametrize("target", ["cdata", "plain"])
def test_a_translation_with_a_doctype_or_entity_is_refused(tmp_path, capsys, target):
    root = _source(tmp_path, '    <string name="html"><![CDATA[<b>Bold</b>]]></string>')
    old = "<![CDATA[<b>Alt</b>]]>" if target == "cdata" else "Alt"
    _write(root, DE_REL, _resources(f'    <string name="html">{old}</string>'))
    before = _de(root).read_bytes()
    _pull(root, {"html": "<b>Fett</b> <!DOCTYPE x [<!ENTITY a 'b'>]>"})
    assert _de(root).read_bytes() == before
    assert "'html'" in capsys.readouterr().err
    _fmt().scan_source(root, "de")  # still readable


def test_a_self_closing_target_root_is_opened_in_place(tmp_path):
    root = _root(tmp_path)
    head = (
        '<?xml version="1.0" encoding="utf-8"?>\n<!-- Mein Kopf -->\n'
        '<resources xmlns:tools="http://schemas.android.com/tools" />\n'
    )
    _write(root, DE_REL, head)
    _pull(root, {"cancel": "Abbrechen"})
    data = _de(root).read_text(encoding="utf-8")
    assert data.startswith(
        '<?xml version="1.0" encoding="utf-8"?>\n<!-- Mein Kopf -->\n'
        '<resources xmlns:tools="http://schemas.android.com/tools">\n'
    )
    assert data.endswith('<string name="cancel">Abbrechen</string>\n</resources>\n')
    assert _texts(_de(root)) == {"cancel": "Abbrechen"}


def test_angle_brackets_that_are_text_in_the_source_stay_text(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k">Press &lt;Enter&gt; to go</string>')
    assert _entries(root)["k"].source_text == "Press <Enter> to go"
    _pull(root, {"k": "Drücke <Eingabe>"}, locale="de")
    assert "refused" not in capsys.readouterr().err
    data = (root / DE_REL).read_text(encoding="utf-8")
    assert ">Drücke &lt;Eingabe&gt;<" in data
    assert _texts(root / DE_REL)["k"] == "Drücke <Eingabe>"


def test_an_element_with_a_comment_inside_is_left_alone_and_reported(tmp_path, capsys):
    root = _root(tmp_path)
    _write(root, DE_REL, _resources(
        '    <string name="cancel">Abbr<!-- keep -->echen</string>\n'
        '    <string name="logout">Abmelden</string>'))
    before = _de(root).read_bytes()
    _pull(root, {"cancel": "Stornieren", "logout": "Abmelden"})
    assert _de(root).read_bytes() == before
    err = capsys.readouterr().err
    assert "left 1 key(s) unwritten" in err and "'cancel'" in err and "comment inside" in err


@pytest.mark.parametrize(
    ("inner", "text"),
    [
        (" <b>x</b> ", " <b>x</b> "),
        ("x <b> </b> y", "x <b> </b> y"),
        ('a "" b', "a  b"),
        ("  a   b  ", "a b"),
        ('"  a  "', "  a  "),
    ],
)
def test_the_decoder_follows_aapt2_whitespace_and_it_round_trips(inner, text):
    android = _android()
    decoded = android.decode_inner(inner)
    assert decoded.text == text
    again = android.decode_inner(android.encode_text(decoded.text, decoded.tags, False))
    assert again.text == text


def test_the_encoder_escapes_a_space_only_where_aapt2_would_drop_it():
    from collections import Counter

    android = _android()
    assert android.encode_text(" x ", Counter(), False) == "\\u0020x\\u0020"
    assert android.encode_text("a  b", Counter(), False) == "a \\u0020b"
    tags = Counter({"<b>": 1, "</b>": 1})
    assert android.encode_text(" <b>x</b> ", tags, False) == " <b>x</b> "


def test_a_translation_for_a_self_closing_source_string_creates_the_element(tmp_path):
    root = _source(tmp_path, '    <string name="x"/>\n    <string name="y">Why</string>')
    _pull(root, {"x": "Übersetzt"}, locale="fr")
    fr = (root / RES / "values-fr" / "strings.xml").read_text(encoding="utf-8")
    assert '<string name="x">Übersetzt</string>' in fr
    assert "Why" not in fr


# --- review round 2 (checked against aapt2) --------------------------------------------------


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("%1$s of %2$s", "%1$s sur %2$s, 100 % fini"),
        ("%s of 100", "%s à 100 % fait"),
        ("%1$s of 10", "%1$s 10 % de"),
        ("all %1$s", "100 % les %1$s"),
        ("%d files", "%d fichiers, 100 % de"),
    ],
)
def test_a_stray_percent_in_a_string_with_placeholders_is_refused(
    tmp_path, capsys, source, translation
):
    root = _source(tmp_path, f'    <string name="k">{source}</string>')
    _pull(root, {"k": translation}, locale="fr")
    assert not (root / RES / "values-fr" / "strings.xml").exists()
    err = capsys.readouterr().err
    assert "'k'" in err and "%%" in err


def test_a_literal_percent_is_fine_in_a_string_without_placeholders(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k">Cancel the booking</string>')
    _pull(root, {"k": "Annuler 100 % de la réservation"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert _texts(root / RES / "values-fr" / "strings.xml")["k"] == (
        "Annuler 100 % de la réservation"
    )


def test_an_escaped_percent_next_to_a_placeholder_is_accepted(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k">%1$s of 100%%</string>')
    _pull(root, {"k": "%1$s sur 100%%"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert _texts(root / RES / "values-fr" / "strings.xml")["k"] == "%1$s sur 100%%"


def test_nested_xliff_g_is_refused_with_the_key_named(tmp_path, capsys):
    source = (
        '<xliff:g id="a" example="x">%1$s</xliff:g> has '
        '<xliff:g id="b" example="3">%2$d</xliff:g> files'
    )
    root = _source(tmp_path, f'    <string name="k">{source}</string>')
    nested = (
        '<xliff:g id="a" example="x">%1$s <xliff:g id="b" example="3">%2$d</xliff:g>'
        "</xliff:g> Dateien"
    )
    _pull(root, {"k": nested}, locale="fr")
    assert not (root / RES / "values-fr" / "strings.xml").exists()
    assert "'k'" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("inner", "text"),
    [
        ('"<xliff:g id="b" example="3">%1$d</xliff:g> "',
         '<xliff:g id="b" example="3">%1$d</xliff:g> '),
        ('a <xliff:g id="x"> b</xliff:g>', 'a <xliff:g id="x">b</xliff:g>'),
        ('<xliff:g id="x">%1$s</xliff:g>\n    items\n', '<xliff:g id="x">%1$s</xliff:g> items'),
        ('"Tap <b>Next</b>  to go"', "Tap <b>Next</b> to go"),
        ('x ""', "x "),
        ('x "', "x "),
        ("\\u12b", "ī"),
        ("\\u00e9t\\u00e9", "été"),
    ],
)
def test_the_decoder_matches_aapt2_for_xliff_quotes_and_short_unicode_escapes(inner, text):
    assert _android().decode_inner(inner).text == text


@pytest.mark.parametrize(
    "text",
    [
        '<xliff:g id="b" example="3">%1$d</xliff:g> ',
        ' <xliff:g id="b" example="3">%1$d</xliff:g>',
        'a  <xliff:g id="b" example="3">%1$d</xliff:g>  b',
        '<xliff:g id="b" example="3">%1$d</xliff:g> items ',
        "x ",
    ],
)
def test_xliff_translations_round_trip_with_their_spaces(text):
    android = _android()
    tags = android.decode_inner(
        '<xliff:g id="b" example="3">%1$d</xliff:g>'
    ).tags
    content = android.encode_text(text, tags, False)
    assert android.decode_inner(content).text == text
    if text.endswith("</xliff:g> "):
        assert content.endswith("\\u0020")


# --- review round 3 ---------------------------------------------------------------------------

XLIFF_URI = "urn:oasis:names:tc:xliff:document:1.2"
BARE_ROOT = '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n{body}\n</resources>\n'


def _fr(root: Path) -> Path:
    return root / RES / "values-fr" / "strings.xml"


def test_a_target_root_without_the_xliff_namespace_gets_it_added(tmp_path, capsys):
    root = _source(
        tmp_path, '    <string name="k">Hi <xliff:g id="n" example="Ana">%1$s</xliff:g></string>'
    )
    existing = (
        '<?xml version="1.0" encoding="utf-8"?>\n<resources\n    xmlns:tools="x"\n    >\n'
        '    <!-- keep -->\n    <string name="k" tools:ignore="a">Salut</string>\n'
        '    <string name="other">Autre</string>\n</resources>\n'
    )
    _write(root, "app/src/main/res/values-fr/strings.xml", existing)
    _pull(root, {"k": 'Salut <xliff:g id="n" example="Ana">%1$s</xliff:g>'}, locale="fr")
    data = _fr(root).read_text(encoding="utf-8")
    assert "refused" not in capsys.readouterr().err
    assert f'xmlns:xliff="{XLIFF_URI}"' in data
    expected = existing.replace(
        '    xmlns:tools="x"\n    >', f'    xmlns:tools="x" xmlns:xliff="{XLIFF_URI}"\n    >'
    ).replace("Salut</string>", 'Salut <xliff:g id="n" example="Ana">%1$s</xliff:g></string>')
    assert data == expected
    import xml.dom.minidom as md

    md.parseString(data.encode())  # a namespace-aware parse: no unbound prefix


def test_a_new_element_into_a_bare_root_adds_the_namespace_too(tmp_path):
    root = _source(
        tmp_path,
        '    <string name="a">A</string>\n'
        '    <string name="k"><xliff:g id="n">%1$s</xliff:g> items</string>',
    )
    _write(root, "app/src/main/res/values-fr/strings.xml",
           BARE_ROOT.format(body='    <string name="a">A</string>'))
    _pull(root, {"k": '<xliff:g id="n">%1$s</xliff:g> objets'}, locale="fr")
    data = _fr(root).read_text(encoding="utf-8")
    assert data.startswith(
        f'<?xml version="1.0" encoding="utf-8"?>\n<resources xmlns:xliff="{XLIFF_URI}">\n'
    )
    assert "objets</string>" in data


def test_well_formed_is_namespace_aware():
    android = _android()
    doc = android.parse(BARE_ROOT.format(body="").encode(), "x.xml")
    assert not android._well_formed(doc, '<xliff:g id="n">%1$s</xliff:g>')
    assert android._well_formed(
        doc, '<xliff:g id="n">%1$s</xliff:g>', f'xmlns:xliff="{XLIFF_URI}"'
    )


@pytest.mark.parametrize(
    "translation",
    ["%s et %d", "10 % à 20 % x", "%tY und %tB", "%s % fini", "%1$s et %d", "%d % x"],
)
def test_two_non_positional_substitutions_are_refused_without_a_source_placeholder(
    tmp_path, capsys, translation
):
    root = _source(tmp_path, '    <string name="k">Plain text</string>')
    _pull(root, {"k": translation}, locale="fr")
    assert not _fr(root).exists()
    err = capsys.readouterr().err
    assert "'k'" in err and "%%" in err


def test_two_non_positional_substitutions_are_fine_when_the_target_is_formatted_false(
    tmp_path, capsys
):
    root = _source(tmp_path, '    <string name="k">Plain text</string>')
    _write(root, "app/src/main/res/values-fr/strings.xml", _resources(
        '    <string name="k" formatted="false">Texte</string>'))
    _pull(root, {"k": "10 % à 20 % x"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert _texts(_fr(root))["k"] == "10 % à 20 % x"


def test_formatted_false_on_the_target_only_lifts_the_non_positional_rule(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k">Plain text</string>')
    _write(root, "app/src/main/res/values-fr/strings.xml", _resources(
        '    <string name="k" formatted="False">Texte</string>'))
    _pull(root, {"k": "10 % à 20 % x"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert _texts(_fr(root))["k"] == "10 % à 20 % x"


@pytest.mark.parametrize("translation", ["Seulement %1$s et %2$s", "100 % sûr", "Seulement"])
def test_a_formatted_false_target_still_keeps_the_sources_placeholders(
    tmp_path, capsys, translation
):
    root = _source(tmp_path, '    <string name="k">Only %1$s</string>')
    _write(root, "app/src/main/res/values-fr/strings.xml", _resources(
        '    <string name="k" formatted="false">Texte</string>'))
    _pull(root, {"k": translation}, locale="fr")
    assert "'k'" in capsys.readouterr().err
    assert _texts(_fr(root))["k"] == "Texte"


def test_formatted_true_on_the_target_is_checked_even_if_the_source_says_false(
    tmp_path, capsys
):
    root = _source(tmp_path, '    <string name="k" formatted="false">Only 100% sure</string>')
    _write(root, "app/src/main/res/values-fr/strings.xml", _resources(
        '    <string name="k">Seulement</string>'))
    _pull(root, {"k": "10 % à 20 % x"}, locale="fr")
    assert "'k'" in capsys.readouterr().err
    assert _texts(_fr(root))["k"] == "Seulement"


@pytest.mark.parametrize(
    ("source", "translation", "ok"),
    [
        ("Today is %1$tB", "Heute ist %1$tB", True),
        ("Today is %1$tB", "Heute ist", False),
        ("Year %tY", "Jahr", False),
        ("Year %1$tY", "Jahr %1$tY und %2$tH", False),
        ("At %1$tH:%1$tM", "Um %1$tH:%1$tM", True),
        ("At %1$tH:%1$tM", "Um %1$tH", False),
    ],
)
def test_date_time_conversions_count_as_placeholders(tmp_path, capsys, source, translation, ok):
    root = _source(tmp_path, f'    <string name="k">{source}</string>')
    _pull(root, {"k": translation}, locale="fr")
    assert _fr(root).exists() == ok
    if not ok:
        assert "'k'" in capsys.readouterr().err


def test_date_time_placeholders_are_counted():
    android = _android()
    from collections import Counter

    assert android._placeholders("%1$tB %tY %TH %%", Counter()) == Counter(
        ["%1$tB", "%tY", "%TH"]
    )


@pytest.mark.parametrize(
    ("inner", "text"),
    [
        (' "a"', "a"),
        ('  "  a  "  ', "  a  "),
        (' "a"  "b" ', "a b"),
        ('  "a b"  x', "a b x"),
        ('x  "  a "  ', "x   a "),
        ('"a"  b', "a b"),
        ('x ""', "x "),
    ],
)
def test_leading_whitespace_around_quotes_follows_aapt2(inner, text):
    assert _android().decode_inner(inner).text == text


@pytest.mark.parametrize(
    ("inner", "text"),
    [
        # Measured with aapt2 2.19.
        (' <xliff:g id="x"> %1$s</xliff:g> items', '<xliff:g id="x"> %1$s</xliff:g> items'),
        ('<xliff:g id="n"> %1$s</xliff:g> items', '<xliff:g id="n">%1$s</xliff:g> items'),
        ("Total: <xliff:g>%d </xliff:g>", "Total: <xliff:g>%d</xliff:g>"),
        ('<xliff:g id="n">%1$s </xliff:g>', '<xliff:g id="n">%1$s</xliff:g>'),
        ('<xliff:g id="n"/> b', '<xliff:g id="n"/>b'),
        ("  <xliff:g>a </xliff:g> b  ", "<xliff:g>a </xliff:g>b"),
    ],
)
def test_xliff_g_splits_the_raw_segments_that_aapt2_trims(inner, text):
    android = _android()
    decoded = android.decode_inner(inner)
    assert decoded.text == text
    again = android.decode_inner(android.encode_text(decoded.text, decoded.tags, False))
    assert again.text == text


@pytest.mark.parametrize(
    "text",
    [
        '<xliff:g id="n"> %1$s</xliff:g> items',
        "Total: <xliff:g>%d </xliff:g>",
        ' <xliff:g id="n">%1$s</xliff:g>',
        '<xliff:g id="n">%1$s </xliff:g>',
        '<xliff:g id="n"/> b',
        "<xliff:g>a </xliff:g> b",
    ],
)
def test_a_meaningful_space_at_a_segment_end_is_written_so_it_survives(text):
    android = _android()
    tags = android.decode_inner(
        '<xliff:g id="n">%1$s</xliff:g><xliff:g>x</xliff:g><xliff:g id="n"/>'
    ).tags
    import re
    from collections import Counter

    found = set(tags) | set(re.findall(r"</?xliff:[^>]*>", text))
    tags = Counter({t: 1 for t in found})
    content = android.encode_text(text, tags, False)
    assert android.decode_inner(content).text == text


# --- review round 3, cold review (aapt2 2.19) ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("50 % à 70 %", False),  # the last % is not read
        ("% %", False),
        ("10 % m", False),  # `% m`: a Time format, aapt2 skips the whole check
        ("Heute %tY, 5 % d", True),
        ("%s %d", True),
        ("%1$s et %d", True),
        ("%1$s et %2$s", False),
        ("%% et %%", False),
        ("10 % à 20 % x", True),
        ("100%", False),
        ("%1$s%n%2$s", False),  # %n is a line separator, not a substitution
        ("%n %1$s", False),
        ("%s%n", False),
        ("a%nb %s", False),
        ("%n%n", False),
    ],
)
def test_the_aapt2_non_positional_rule_is_matched_exactly(text, refused):
    assert _android()._aapt2_refuses_format(text) is refused


def test_a_styled_string_is_not_checked_for_non_positional_substitutions(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k"><b>Plain</b> text</string>')
    _pull(root, {"k": "<b>10 %</b> à 20 % x"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert _fr(root).exists()


@pytest.mark.parametrize("value", ["False", "FALSE"])
def test_formatted_is_compared_case_insensitively(tmp_path, capsys, value):
    root = _source(tmp_path, f'    <string name="k" formatted="{value}">Plain</string>')
    _pull(root, {"k": "10 % à 20 % x"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert _fr(root).exists()


def test_a_prefix_declared_on_the_target_string_element_is_bound(tmp_path, capsys):
    root = _source(
        tmp_path, '    <string name="k">Hi <xliff:g id="n">%1$s</xliff:g></string>'
    )
    _write(root, "app/src/main/res/values-fr/strings.xml", BARE_ROOT.format(
        body=f'    <string name="k" xmlns:xliff="{XLIFF_URI}">Salut</string>'))
    _pull(root, {"k": 'Salut <xliff:g id="n">%1$s</xliff:g>'}, locale="fr")
    data = _fr(root).read_text(encoding="utf-8")
    assert "refused" not in capsys.readouterr().err
    assert data.startswith('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n')
    assert 'Salut <xliff:g id="n">%1$s</xliff:g></string>' in data


def test_a_prefix_declared_inside_the_content_is_bound(tmp_path, capsys):
    root = _source(
        tmp_path,
        '    <string name="k">Hi <q:b xmlns:q="urn:q">there</q:b></string>',
    )
    _write(root, "app/src/main/res/values-fr/strings.xml", BARE_ROOT.format(
        body='    <string name="k">Salut</string>'))
    _pull(root, {"k": 'Salut <q:b xmlns:q="urn:q">la</q:b>'}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert 'Salut <q:b xmlns:q="urn:q">la</q:b>' in _fr(root).read_text(encoding="utf-8")


def test_a_prefix_declared_on_the_source_element_is_copied_when_creating(tmp_path, capsys):
    root = tmp_path / "proj"
    _write(root, SOURCE_REL, BARE_ROOT.format(
        body=f'    <string name="k" xmlns:xliff="{XLIFF_URI}">Hi <xliff:g id="n">%1$s</xliff:g>'
        "</string>"))
    _pull(root, {"k": 'Salut <xliff:g id="n">%1$s</xliff:g>'}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    data = _fr(root).read_text(encoding="utf-8")
    assert f'<string name="k" xmlns:xliff="{XLIFF_URI}">Salut' in data


def test_a_prefix_declared_only_on_the_source_element_goes_to_the_target_root(tmp_path, capsys):
    root = tmp_path / "proj"
    _write(root, SOURCE_REL, BARE_ROOT.format(
        body='    <string name="a">A</string>\n'
        f'    <string name="k" xmlns:xliff="{XLIFF_URI}">Hi <xliff:g id="n">%1$s</xliff:g>'
        "</string>"))
    _write(root, "app/src/main/res/values-fr/strings.xml", BARE_ROOT.format(
        body='    <string name="a">A</string>'))
    _pull(root, {"k": 'Salut <xliff:g id="n">%1$s</xliff:g>'}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert f'<resources xmlns:xliff="{XLIFF_URI}">' in _fr(root).read_text(encoding="utf-8")


def test_namespace_declarations_are_added_in_a_stable_order(tmp_path):
    root = tmp_path / "proj"
    _write(root, SOURCE_REL, BARE_ROOT.replace(
        "<resources>", '<resources xmlns:b="urn:b" xmlns:a="urn:a">'
    ).format(body='    <string name="k"><a:x>1</a:x><b:y>2</b:y></string>'))
    _write(root, "app/src/main/res/values-fr/strings.xml", BARE_ROOT.format(
        body='    <string name="k">x</string>'))
    _pull(root, {"k": "<a:x>1</a:x><b:y>2</b:y>"}, locale="fr")
    assert '<resources xmlns:a="urn:a" xmlns:b="urn:b">' in _fr(root).read_text(encoding="utf-8")


def test_a_newline_specifier_does_not_block_a_pull(tmp_path, capsys):
    root = _source(tmp_path, '    <string name="k">Line%n%1$s</string>')
    _pull(root, {"k": "Ligne%n%1$s"}, locale="fr")
    assert "refused" not in capsys.readouterr().err
    assert "Ligne%n%1$s" in _fr(root).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("inner", "text"),
    [
        ("a\\ ", "a"),  # aapt2 trims raw whitespace without looking at escapes
        ("a\\  ", "a"),
        ("<![CDATA[]]><xliff:g> a</xliff:g>", "<xliff:g>a</xliff:g>"),
        ("<xliff:g>a </xliff:g><![CDATA[]]>", "<xliff:g>a</xliff:g>"),
    ],
)
def test_trim_matches_aapt2_for_escaped_spaces_and_empty_cdata(inner, text):
    assert _android().decode_inner(inner).text == text
