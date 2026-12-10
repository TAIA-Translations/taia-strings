"""Plurals in the `po` and `android` formats (taia-ops #593), push and pull, against
`fixtures/po/plurals/` and `fixtures/android/`, and through the CLI against the fake server.

The fake server speaks the real contract: a plural item carries `forms` and no `source_text`,
an export carries plural keys in a separate `plurals` object (only when every form is ready),
and a key that changes between singular and plural comes back in `skipped`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from taia_strings.formats import android_files as android
from taia_strings.formats import get_format
from taia_strings.formats import po_files as po

from .conftest import PROJECT_ID

PO_PLURALS = Path(__file__).parent.parent / "fixtures" / "po" / "plurals"
ANDROID_FIXTURES = Path(__file__).parent.parent / "fixtures" / "android"
RES = Path("app/src/main/res")
SOURCE_REL = RES / "values" / "strings.xml"
FILE_KEY = "%d file"
CART_KEY = "cart\x04%d item"


# --- helpers ---------------------------------------------------------------------------------


def _po_root(tmp_path: Path) -> Path:
    dest = tmp_path / "po"
    shutil.copytree(PO_PLURALS, dest)
    return dest


def _po_fmt():
    return get_format("po", "{locale}.po", "en")


def _po_pull(root, locale, plurals, translations=None, language=None, approved=True):
    _po_fmt().write_translations(
        root, locale, translations or {}, approved=approved, plurals=plurals, language=language
    )


def _entry(root: Path, locale: str, key: str):
    return {e.key: e for e in po.load(root / f"{locale}.po").entries() if not e.is_header}[key]


def _msgstrs(root: Path, locale: str, key: str) -> list[str]:
    plural = _entry(root, locale, key).msgstr_plural
    return [plural[i] for i in sorted(plural)]


def _and_root(tmp_path: Path) -> Path:
    dest = tmp_path / "project"
    shutil.copytree(ANDROID_FIXTURES, dest)
    return dest


def _and_fmt():
    return get_format("android", None, "en")


def _and_pull(root, locale, plurals, translations=None):
    _and_fmt().write_translations(
        root, locale, translations or {}, plurals=plurals, language=locale
    )


def _items(path: Path, name: str) -> dict[str, str]:
    doc = android.load(path)
    child = doc.plurals()[name]
    return {it.quantity: doc.item_decoded(it).text for it in doc.items(child) or []}


def _env(base_env, root):
    return {**base_env, "TAIA_STRINGS_DIR": str(root)}


# --- PO push ---------------------------------------------------------------------------------


def test_po_push_sends_forms_and_no_source_text(tmp_path, base_env, run_cli, fake_taia):
    root = _po_root(tmp_path)
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "po"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    assert "plural" not in result.stderr
    pushes = [b for m, p, b in fake_taia.request_log if m == "POST" and "segments" in p]
    items = {i["key"]: i for body in pushes for i in body["segments"]}
    assert items[FILE_KEY]["forms"] == {"one": "%d file", "other": "%d files"}
    assert "source_text" not in items[FILE_KEY]
    assert items[CART_KEY]["forms"] == {"one": "%d item", "other": "%d items"}
    assert items[CART_KEY]["context"] == "msgctxt: cart\nTranslators: items in the shopping cart."
    assert items["Save"]["source_text"] == "Save" and "forms" not in items["Save"]
    stored = fake_taia.state.projects[PROJECT_ID].segments[FILE_KEY]
    assert stored.forms == {"one": "%d file", "other": "%d files"}


def test_scan_matches_the_plurals_expected_keys(tmp_path):
    import json

    expected = json.loads((PO_PLURALS / "expected-keys.json").read_text(encoding="utf-8"))
    entries = _po_fmt().scan_source(_po_root(tmp_path), "en").entries
    assert [[e.key, e.source_text] for e in entries] == expected


# --- PO pull: in place -----------------------------------------------------------------------


def test_po_de_plural_is_written_in_place_and_the_rest_is_byte_identical(tmp_path):
    root = _po_root(tmp_path)
    before = (root / "de.po").read_text(encoding="utf-8")
    _po_pull(root, "de", {CART_KEY: {"one": "%d Artikel", "other": "%d Artikel (mehrere)"}})
    after = (root / "de.po").read_text(encoding="utf-8")
    assert _msgstrs(root, "de", CART_KEY) == ["%d Artikel", "%d Artikel (mehrere)"]
    expected = before.replace(
        'msgstr[0] ""\nmsgstr[1] ""\n',
        'msgstr[0] "%d Artikel"\nmsgstr[1] "%d Artikel (mehrere)"\n',
    )
    assert expected != before and after == expected


def test_po_sl_has_four_forms_in_gettext_order(tmp_path):
    root = _po_root(tmp_path)
    forms = {"one": "%d datoteka", "two": "%d datoteki", "few": "%d datoteke",
             "other": "%d datotek"}
    _po_pull(root, "sl", {FILE_KEY: forms})
    assert _msgstrs(root, "sl", FILE_KEY) == [
        "%d datoteka", "%d datoteki", "%d datoteke", "%d datotek",
    ]


def test_po_pl_takes_one_few_many_from_the_servers_four_categories(tmp_path):
    root = _po_root(tmp_path)
    forms = {"one": "%d plik", "few": "%d pliki", "many": "%d plikow", "other": "%d pliku"}
    _po_pull(root, "pl", {FILE_KEY: forms}, approved=True)
    # `other` is Polish fractions, which gettext's three forms have no index for
    assert _msgstrs(root, "pl", FILE_KEY) == ["%d plik", "%d pliki", "%d plikow"]


def test_po_a_regional_locale_uses_the_base_language_rule(tmp_path):
    root = _po_root(tmp_path)
    shutil.copy(root / "de.po", root / "de-AT.po")
    _po_pull(root, "de-AT", {CART_KEY: {"one": "a", "other": "b"}}, language="de-AT")
    assert _msgstrs(root, "de-AT", CART_KEY) == ["a", "b"]


def test_po_an_unchanged_plural_is_not_rewritten(tmp_path):
    root = _po_root(tmp_path)
    path = root / "de.po"
    before = path.read_bytes()
    _po_pull(root, "de", {FILE_KEY: {"one": "%d Datei", "other": "%d Dateien"}})
    assert path.read_bytes() == before


def test_po_extra_msgstr_indexes_are_removed(tmp_path):
    root = _po_root(tmp_path)
    path = root / "de.po"
    text = path.read_text(encoding="utf-8").replace(
        'msgstr[1] "%d Dateien"\n', 'msgstr[1] "%d Dateien"\nmsgstr[2] "zu viel"\n'
    )
    path.write_text(text, encoding="utf-8")
    _po_pull(root, "de", {FILE_KEY: {"one": "%d Datei", "other": "%d Dateien!"}})
    assert _msgstrs(root, "de", FILE_KEY) == ["%d Datei", "%d Dateien!"]
    assert "zu viel" not in path.read_text(encoding="utf-8")


def test_po_a_plural_key_whose_target_entry_is_singular_is_skipped(tmp_path, capsys):
    root = _po_root(tmp_path)
    before = (root / "de.po").read_bytes()
    _po_pull(root, "de", {"Save": {"one": "a", "other": "b"}})
    assert (root / "de.po").read_bytes() == before
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


def test_po_a_singular_translation_for_a_plural_entry_is_still_skipped(tmp_path, capsys):
    root = _po_root(tmp_path)
    before = (root / "de.po").read_bytes()
    _po_pull(root, "de", {}, translations={FILE_KEY: "nope"})
    assert (root / "de.po").read_bytes() == before
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


def test_po_an_empty_form_is_not_written(tmp_path, capsys):
    root = _po_root(tmp_path)
    before = (root / "de.po").read_bytes()
    _po_pull(root, "de", {CART_KEY: {"one": "x", "other": ""}})
    assert (root / "de.po").read_bytes() == before
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


# --- PO pull: refusal ------------------------------------------------------------------------


def test_po_a_header_that_disagrees_with_the_language_is_refused_and_named(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = root / "sl.po"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            po.plural_forms_header(po.GETTEXT_PLURALS["sl"]), "nplurals=2; plural=(n != 1);"
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    forms = {"one": "a", "two": "b", "few": "c", "other": "d"}
    _po_pull(root, "sl", {FILE_KEY: forms})
    assert path.read_bytes() == before
    err = capsys.readouterr().err
    assert "nplurals=2" in err and "4 plural forms" in err and "'%d file'" in err
    assert 'Set its Plural-Forms header to "nplurals=4; plural=(n%100==1' in err
    assert "pull --full" in err


def test_po_a_header_without_plural_forms_is_refused(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = root / "de.po"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n', ""
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    _po_pull(root, "de", {CART_KEY: {"one": "a", "other": "b"}})
    assert path.read_bytes() == before
    err = capsys.readouterr().err
    assert "no usable Plural-Forms header" in err and "'cart\\x04%d item'" in err


def test_po_a_pot_placeholder_header_counts_as_absent(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = root / "de.po"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "nplurals=2; plural=(n != 1);", "nplurals=INTEGER; plural=EXPRESSION;"
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    _po_pull(root, "de", {CART_KEY: {"one": "a", "other": "b"}})
    assert path.read_bytes() == before
    assert "no usable Plural-Forms header" in capsys.readouterr().err


def _write_xx(root: Path, header: str, forms: int) -> Path:
    path = root / "xx.po"
    path.write_text(
        'msgid ""\nmsgstr ""\n"Language: xx\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        f'"Plural-Forms: {header}\\n"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\n'
        + "".join(f'msgstr[{i}] ""\n' for i in range(forms)),
        encoding="utf-8",
    )
    return path


def test_po_an_unknown_language_with_two_forms_and_n_not_1_is_accepted(tmp_path):
    root = _po_root(tmp_path)
    _write_xx(root, "nplurals=2; plural=(n != 1);", 2)
    _po_pull(root, "xx", {FILE_KEY: {"other": "b", "one": "a"}})
    assert _msgstrs(root, "xx", FILE_KEY) == ["a", "b"]


def test_po_an_unknown_language_with_three_forms_is_refused_even_when_the_counts_agree(
    tmp_path, capsys
):
    root = _po_root(tmp_path)
    path = _write_xx(root, "nplurals=3; plural=(n > 2 ? 2 : n);", 3)
    before = path.read_bytes()
    _po_pull(root, "xx", {FILE_KEY: {"other": "c", "one": "a", "few": "b"}})
    assert path.read_bytes() == before
    err = capsys.readouterr().err
    assert "nplurals=3" in err and "not in taia-strings' gettext table" in err


def test_po_an_unknown_language_whose_expression_puts_n_1_elsewhere_is_refused(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = _write_xx(root, "nplurals=2; plural=(n == 1);", 2)  # index 1 is the singular
    before = path.read_bytes()
    _po_pull(root, "xx", {FILE_KEY: {"one": "a", "other": "b"}})
    assert path.read_bytes() == before
    assert "does not give n=1 the first form" in capsys.readouterr().err


def test_po_an_unknown_language_with_one_form_is_accepted(tmp_path):
    root = _po_root(tmp_path)
    _write_xx(root, "nplurals=1; plural=0;", 1)
    _po_pull(root, "xx", {FILE_KEY: {"other": "a"}})
    assert _msgstrs(root, "xx", FILE_KEY) == ["a"]


def test_po_an_unknown_language_with_another_count_is_refused(tmp_path, capsys):
    root = _po_root(tmp_path)
    text = (
        'msgid ""\nmsgstr ""\n"Language: xx\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n'
    )
    (root / "xx.po").write_text(text, encoding="utf-8")
    _po_pull(root, "xx", {FILE_KEY: {"one": "a", "few": "b", "other": "c"}})
    assert (root / "xx.po").read_text(encoding="utf-8") == text
    err = capsys.readouterr().err
    assert "nplurals=2" in err and "3 plural forms" in err


def test_po_a_category_the_map_needs_but_taia_did_not_send_is_refused(tmp_path, capsys):
    root = _po_root(tmp_path)
    before = (root / "sl.po").read_bytes()
    _po_pull(root, "sl", {FILE_KEY: {"one": "a", "other": "d"}})
    assert (root / "sl.po").read_bytes() == before
    assert "did not send every plural form" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("tag", "nplurals"),
    [("ja", 1), ("de", 2), ("fr", 2), ("pt-BR", 2), ("sl", 4), ("pl", 3), ("ru", 3), ("hr", 3),
     ("cs", 3), ("ar", 6), ("ga", 5), ("sr-Latn", 3), ("zh-Hans", 1), ("lv", 3)],
)
def test_the_gettext_table_covers_the_language_with_the_right_count(tag, nplurals):
    rule = po.plural_rule(tag)
    assert rule is not None and rule[0] == nplurals == len(rule[2])
    assert all(c in po.CLDR_ORDER for c in rule[2])


def test_the_table_does_not_guess_hebrew():
    assert po.plural_rule("he") is None


# --- PO pull: fuzzy --------------------------------------------------------------------------


def test_po_preview_keeps_a_fuzzy_plural_and_an_approved_pull_clears_it(tmp_path, capsys):
    root = _po_root(tmp_path)
    forms = {"one": "%d plik", "few": "%d pliki", "many": "%d plikow", "other": "x"}
    before = (root / "pl.po").read_bytes()
    _po_pull(root, "pl", {FILE_KEY: {**forms, "one": "NEW"}}, approved=False)
    assert (root / "pl.po").read_bytes() == before
    assert "--preview left 1 fuzzy entry" in capsys.readouterr().err

    _po_pull(root, "pl", {FILE_KEY: {**forms, "one": "NEW"}}, approved=True)
    text = (root / "pl.po").read_text(encoding="utf-8")
    block = [b for b in text.split("\n\n") if 'msgid_plural "%d files"' in b][0]
    assert "fuzzy" not in block and "#|" not in block
    assert "#, c-format" in block
    assert 'msgstr[0] "NEW"' in block and 'msgstr[2] "%d plikow"' in block


# --- PO pull: new entries and files ----------------------------------------------------------


def test_po_a_missing_plural_is_inserted_after_its_nearest_preceding_source_entry(tmp_path):
    root = _po_root(tmp_path)
    forms = {"one": "a", "two": "b", "few": "c", "other": "d"}
    _po_pull(root, "sl", {CART_KEY: forms})
    keys = [e.key for e in po.load(root / "sl.po").entries() if not e.is_header]
    assert keys == ["Save", FILE_KEY, CART_KEY, "Cancel"]
    assert _msgstrs(root, "sl", CART_KEY) == ["a", "b", "c", "d"]
    block = [b for b in (root / "sl.po").read_text(encoding="utf-8").split("\n\n")
             if "msgctxt" in b][0]
    assert block.startswith("#. Translators: items in the shopping cart.")
    assert "fuzzy" not in block


def test_po_a_new_target_file_gets_the_languages_plural_forms_and_filled_entries(tmp_path):
    root = _po_root(tmp_path)
    _po_pull(root, "hr", {FILE_KEY: {"one": "a", "few": "b", "other": "c"}})
    text = (root / "hr.po").read_text(encoding="utf-8")
    assert '"Plural-Forms: nplurals=3; plural=(n%10==1 && n%100!=11' in text
    assert "(n != 1)" not in text
    assert "Language: hr" in text
    assert _msgstrs(root, "hr", FILE_KEY) == ["a", "b", "c"]
    # entries Taia has no translation for get as many empty forms as the new header says
    assert _msgstrs(root, "hr", CART_KEY) == ["", "", ""]

    cats = ("zero", "one", "two", "few", "many", "other")
    _po_pull(root, "ar", {FILE_KEY: {c: c for c in cats}})
    assert _msgstrs(root, "ar", FILE_KEY) == list(cats)


def test_po_a_new_file_for_an_unknown_language_drops_the_sources_plural_forms(tmp_path, capsys):
    root = _po_root(tmp_path)
    _po_pull(root, "xx", {FILE_KEY: {"one": "a", "other": "b"}}, translations={"Save": "S"})
    text = (root / "xx.po").read_text(encoding="utf-8")
    assert "Plural-Forms" not in text
    # no rule for xx, so its plural entry is left empty
    assert _msgstrs(root, "xx", FILE_KEY) == ["", ""]
    assert "xx is not in taia-strings' gettext table" in capsys.readouterr().err
    # and a pull that only has plurals creates no file at all
    _po_pull(root, "yy", {FILE_KEY: {"one": "a", "few": "b", "other": "c"}})
    assert not (root / "yy.po").exists()


def test_po_a_plural_absent_from_the_export_never_blanks_existing_forms(tmp_path):
    root = _po_root(tmp_path)
    path = root / "de.po"
    before = path.read_bytes()
    _po_pull(root, "de", {}, translations={"Save": "Speichern"})
    assert path.read_bytes() == before
    _po_pull(root, "de", {CART_KEY: {"one": "x", "other": "y"}})
    after = path.read_bytes()
    # the other plural, which this export did not carry, is exactly as it was
    assert _msgstrs(root, "de", FILE_KEY) == ["%d Datei", "%d Dateien"]
    assert after != before


# --- PO through the CLI ----------------------------------------------------------------------


def test_cli_po_pull_writes_plurals_from_the_export(tmp_path, base_env, run_cli, fake_taia):
    root = _po_root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "sl")
    assert run_cli(["push", "--format", "po"], env).exit_code == 0
    fake_taia.set_plural_translation(
        PROJECT_ID, FILE_KEY, "sl",
        {"one": "%d datoteka", "two": "%d datoteki", "few": "%d datoteke", "other": "%d datotek"},
    )
    fake_taia.set_translation(PROJECT_ID, "Save", "sl", "Shrani!")
    result = run_cli(["pull", "--format", "po", "--locale", "sl", "--json"], env)
    assert result.exit_code == 0, result.stderr
    assert result.json()["sl"]["written"] == 2
    assert _msgstrs(root, "sl", FILE_KEY)[3] == "%d datotek"
    assert _entry(root, "sl", "Save").msgstr == "Shrani!"


def test_cli_po_a_plural_that_is_not_fully_approved_is_not_exported_and_keeps_its_forms(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _po_root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "po"], env).exit_code == 0
    fake_taia.set_plural_translation(
        PROJECT_ID, FILE_KEY, "de", {"one": "DRAFT", "other": "DRAFT"}, status="draft"
    )
    before = (root / "de.po").read_bytes()
    result = run_cli(["pull", "--format", "po", "--locale", "de", "--full"], env)
    assert result.exit_code == 0, result.stderr
    assert (root / "de.po").read_bytes() == before
    # a delta that reports it as not ready does not touch it either
    result = run_cli(["pull", "--format", "po", "--locale", "de", "--json"], env)
    assert (root / "de.po").read_bytes() == before


def test_cli_a_key_that_changes_plurality_is_skipped_with_the_reason_and_exits_3(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _po_root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "po"], env).exit_code == 0
    # the plural `%d file` becomes a plain string, and the plain `Save` becomes a plural
    en = root / "en.po"
    text = en.read_text(encoding="utf-8")
    text = text.replace('msgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n', 'msgstr ""\n')
    text = text.replace(
        'msgid "Save"\nmsgstr ""\n',
        'msgid "Save"\nmsgid_plural "Saves"\nmsgstr[0] ""\nmsgstr[1] ""\n',
    )
    en.write_text(text, encoding="utf-8")
    result = run_cli(["push", "--format", "po"], env)
    assert result.exit_code == 3, result.stderr
    assert (
        "skipped: %d file: this key is plural; converting a key between singular and "
        "plural is not supported, so push it under a new key"
    ) in result.stderr
    assert "skipped: Save: this key is singular;" in result.stderr


# --- Android push ----------------------------------------------------------------------------


def test_android_scan_reads_plurals_as_forms(tmp_path):
    entries = {e.key: e for e in _and_fmt().scan_source(_and_root(tmp_path), "en").entries}
    cart = entries["cart_items"]
    assert cart.forms == {"one": "%d item", "other": "%d items"}
    assert cart.source_text == "%d items"
    assert entries["trip_days"].context == "Length of a trip, shown in the booking summary."


def test_android_push_sends_forms_and_skips_translatable_false_plurals(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _and_root(tmp_path)
    src = root / SOURCE_REL
    src.write_text(
        src.read_text(encoding="utf-8").replace(
            "</resources>",
            '    <plurals name="hidden" translatable="false">\n'
            '        <item quantity="one">%d x</item>\n'
            '        <item quantity="other">%d xs</item>\n'
            "    </plurals>\n</resources>",
        ),
        encoding="utf-8",
    )
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "android"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    pushes = [b for m, p, b in fake_taia.request_log if m == "POST" and "segments" in p]
    items = {i["key"]: i for body in pushes for i in body["segments"]}
    assert items["cart_items"]["forms"] == {"one": "%d item", "other": "%d items"}
    assert "source_text" not in items["cart_items"]
    assert "hidden" not in items
    assert 'translatable="false"' in result.stderr
    assert "<plurals>" not in result.stderr.replace('translatable="false"', "")


@pytest.mark.parametrize(
    "body",
    [
        '<item quantity="one">%d</item>',  # no `other`
        '<item quantity="other">%d</item><item quantity="lots">x</item>',
        '<item quantity="other">%d</item><item quantity="one"></item>',
        '<item quantity="other">%d</item><item quantity="one">@string/x</item>',
        '<item quantity="other">%d</item><item quantity="other">%d</item>',
    ],
)
def test_android_a_plural_that_cannot_be_pushed_is_left_alone_and_counted(
    tmp_path, capsys, body
):
    root = tmp_path / "proj"
    path = root / SOURCE_REL
    path.parent.mkdir(parents=True)
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <plurals name="p">{body}</plurals>\n    <string name="s">S</string>\n</resources>\n',
        encoding="utf-8",
    )
    assert [e.key for e in _and_fmt().scan_source(root, "en").entries] == ["s"]
    assert "left alone 1 <plurals>" in capsys.readouterr().err


# --- Android pull ----------------------------------------------------------------------------


def test_android_items_are_replaced_in_cldr_order_with_escaping_and_the_rest_is_identical(
    tmp_path,
):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    before = path.read_text(encoding="utf-8")
    _and_pull(root, "de", {"cart_items": {"other": "%d Artikel's", "one": "%d Artikel"}})
    after = path.read_text(encoding="utf-8")
    expected = before.replace(
        '<item quantity="one">%d Artikel</item>\n    <item quantity="other">%d Artikel</item>',
        '<item quantity="one">%d Artikel</item>\n    <item quantity="other">%d Artikel\\\'s</item>',
    )
    assert expected != before and after == expected
    assert _items(path, "cart_items") == {"one": "%d Artikel", "other": "%d Artikel's"}


def test_android_four_forms_and_the_start_tag_attributes_are_kept(tmp_path):
    root = _and_root(tmp_path)
    sl = root / RES / "values-sl" / "strings.xml"
    pl = root / RES / "values-pl" / "strings.xml"
    pl_before = pl.read_text(encoding="utf-8")
    _and_pull(root, "sl", {"cart_items": {
        "other": "%d izdelkov!", "few": "%d izdelki!", "two": "%d izdelka!", "one": "%d izdelek!",
    }})
    assert list(_items(sl, "cart_items")) == ["one", "two", "few", "other"]
    assert _items(sl, "cart_items")["other"] == "%d izdelkov!"
    _and_pull(root, "pl", {"cart_items": {
        "one": "%d a", "few": "%d b", "many": "%d c", "other": "%d d",
    }})
    after = pl.read_text(encoding="utf-8")
    assert '<plurals name="cart_items" tools:ignore="MissingQuantity">' in after
    assert after == pl_before.replace("produkt<", "a<").replace(
        "%d produkty", "%d b").replace("%d produktow", "%d c").replace(
        "%d produktu", "%d d").replace("%d a", "%d a")  # only item text changed


def test_android_a_plural_with_more_forms_than_the_export_is_refused_not_trimmed(
    tmp_path, capsys
):
    root = _and_root(tmp_path)
    pl = root / RES / "values-pl" / "strings.xml"
    before = pl.read_bytes()
    held = _and_fmt().write_translations(
        root, "pl", {"cancel": "Przerwij"},
        plurals={"cart_items": {"one": "%d a", "other": "%d b"}}, language="pl",
    )
    assert held == ["cart_items"]
    # All four forms stay; the key that loses nothing is still pulled.
    assert list(_items(pl, "cart_items")) == ["one", "few", "many", "other"]
    assert pl.read_bytes() == before.replace(b"Anuluj", b"Przerwij")
    err = capsys.readouterr().err
    assert (
        "warning: pl: left 'cart_items' untouched: the file has `few`, `many`, which Taia "
        "doesn't send for pl. Remove those items if you don't need them, then run pull --full."
    ) in err


def test_android_a_plural_with_other_categories_gets_exactly_those_items(tmp_path):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    _and_pull(root, "de", {"cart_items": {
        "one": "%d a", "two": "%d b", "other": "%d c",
    }})
    assert list(_items(path, "cart_items")) == ["one", "two", "other"]


def test_android_equal_forms_leave_the_file_byte_identical(tmp_path):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    before = path.read_bytes()
    _and_pull(root, "de", {"cart_items": {"one": "%d Artikel", "other": "%d Artikel"}})
    assert path.read_bytes() == before


def test_android_a_missing_plural_is_inserted_after_the_nearest_preceding_source_entry(
    tmp_path,
):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    _and_pull(root, "de", {"trip_days": {"one": "%d Tag", "other": "%d Tage"}})
    text = path.read_text(encoding="utf-8")
    cart_end = text.index("</plurals>") + len("</plurals>")
    # right after cart_items, laid out like the source's plurals, indented like the file's own
    assert text[cart_end:].startswith(
        '\n  <plurals name="trip_days">\n    <item quantity="one">%d Tag</item>\n'
        '    <item quantity="other">%d Tage</item>\n  </plurals>\n  <string name="logout">'
    )


def test_android_a_missing_plural_after_a_string_anchor_and_before_one(tmp_path):
    root = tmp_path / "proj"
    src = root / SOURCE_REL
    src.parent.mkdir(parents=True)
    src.write_text(
        '<resources>\n    <string name="a">A</string>\n'
        '    <plurals name="p">\n        <item quantity="one">%d</item>\n'
        '        <item quantity="other">%d s</item>\n    </plurals>\n'
        '    <string name="b">B</string>\n</resources>\n',
        encoding="utf-8",
    )
    tgt = root / RES / "values-de" / "strings.xml"
    tgt.parent.mkdir(parents=True)
    tgt.write_text('<resources>\n    <string name="a">A-de</string>\n</resources>\n',
                   encoding="utf-8")
    _and_pull(root, "de", {"p": {"one": "%d eins", "other": "%d viele"}},
              translations={"b": "B-de"})
    text = tgt.read_text(encoding="utf-8")
    assert [text.index(n) for n in ('name="a"', 'name="p"', 'name="b"')] == sorted(
        text.index(n) for n in ('name="a"', 'name="p"', 'name="b"')
    )


def test_android_a_new_file_includes_the_translated_plurals_at_their_source_position(tmp_path):
    root = _and_root(tmp_path)
    _and_pull(
        root, "fr", {"cart_items": {"one": "%d article", "other": "%d articles"}},
        translations={"cancel": "Annuler", "logout": "Quitter"},
    )
    path = root / RES / "values-fr" / "strings.xml"
    text = path.read_text(encoding="utf-8")
    assert text.index('name="cancel"') < text.index('name="cart_items"') < text.index(
        'name="logout"'
    )
    assert _items(path, "cart_items") == {"one": "%d article", "other": "%d articles"}
    assert "trip_days" not in text  # nothing translated for it
    android.load(path)  # well-formed


def test_android_a_form_that_adds_a_placeholder_is_refused_and_nothing_is_written(
    tmp_path, capsys
):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    before = path.read_bytes()
    _and_pull(root, "de", {"cart_items": {"one": "%d Artikel", "other": "%d von %s"}})
    assert path.read_bytes() == before
    err = capsys.readouterr().err
    assert "refused 1 translation(s)" in err and "'cart_items'" in err and "extra %s" in err


def test_android_a_form_that_drops_a_tag_the_source_has_is_refused(tmp_path, capsys):
    root = tmp_path / "proj"
    src = root / SOURCE_REL
    src.parent.mkdir(parents=True)
    src.write_text(
        '<resources>\n    <plurals name="p">\n        <item quantity="one">%d day</item>\n'
        '        <item quantity="other"><b>%d</b> days</item>\n    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    tgt = root / RES / "values-de" / "strings.xml"
    tgt.parent.mkdir(parents=True)
    tgt.write_text(
        '<resources>\n    <plurals name="p">\n        <item quantity="one">%d Tag</item>\n'
        '        <item quantity="other"><b>%d</b> Tage</item>\n    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    before = tgt.read_bytes()
    _and_pull(root, "de", {"p": {"one": "%d Tag", "other": "%d Tage"}})
    assert tgt.read_bytes() == before
    assert "missing <b>" in capsys.readouterr().err
    _and_pull(root, "de", {"p": {"one": "<b>%d</b> Tag", "other": "<b>%d</b> Tage!"}})
    assert b"Tage!" in tgt.read_bytes()


def test_android_dropping_a_placeholder_is_fine_in_one_but_not_in_other(tmp_path, capsys):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    _and_pull(root, "de", {"cart_items": {"one": "Ein Artikel", "other": "%d Artikel"}})
    assert _items(path, "cart_items")["one"] == "Ein Artikel"
    assert "refused" not in capsys.readouterr().err

    before = path.read_bytes()
    _and_pull(root, "de", {"cart_items": {"one": "Ein Artikel", "other": "viele Artikel"}})
    assert path.read_bytes() == before
    assert "missing %d" in capsys.readouterr().err


def test_android_a_category_without_a_source_form_is_checked_against_other(tmp_path, capsys):
    root = _and_root(tmp_path)
    path = root / RES / "values-sl" / "strings.xml"
    _and_pull(root, "sl", {"cart_items": {
        "one": "%d a", "two": "%d b", "few": "%d c %d", "other": "%d d",
    }})
    assert "extra %d" in capsys.readouterr().err
    assert _items(path, "cart_items")["few"] == "%d izdelki"


def test_android_a_plural_with_a_comment_inside_is_left_and_named(tmp_path, capsys):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            '<item quantity="other">%d Artikel</item>',
            '<!-- keep -->\n    <item quantity="other">%d Artikel</item>',
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    _and_pull(root, "de", {"cart_items": {"one": "%d A", "other": "%d B"}})
    assert path.read_bytes() == before
    assert "cart_items" in capsys.readouterr().err


def test_android_a_plural_absent_from_the_export_is_never_touched(tmp_path):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    before = path.read_bytes()
    _and_pull(root, "de", {}, translations={"cancel": "Abbrechen"})
    assert path.read_bytes() == before
    _and_pull(root, "de", {"trip_days": {"one": "%d Tag", "other": "%d Tage"}})
    assert _items(path, "cart_items") == {"one": "%d Artikel", "other": "%d Artikel"}


def test_android_a_plural_key_that_is_a_string_in_the_target_is_skipped(tmp_path, capsys):
    root = _and_root(tmp_path)
    path = root / RES / "values-de" / "strings.xml"
    before = path.read_bytes()
    _and_pull(root, "de", {"cancel": {"one": "a", "other": "b"}})
    assert path.read_bytes() == before
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


def test_cli_android_round_trip_with_plurals(tmp_path, base_env, run_cli, fake_taia):
    root = _and_root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "sl")
    assert run_cli(["push", "--format", "android"], env).exit_code == 0
    fake_taia.set_plural_translation(
        PROJECT_ID, "cart_items", "sl",
        {"one": "%d a", "two": "%d b", "few": "%d c", "other": "%d d"},
    )
    result = run_cli(["pull", "--format", "android", "--locale", "sl"], env)
    assert result.exit_code == 0, result.stderr
    sl = root / RES / "values-sl" / "strings.xml"
    assert _items(sl, "cart_items") == {
        "one": "%d a", "two": "%d b", "few": "%d c", "other": "%d d",
    }


# --- formats without plural support ----------------------------------------------------------


def test_cli_a_format_without_plurals_says_so_writes_nothing_for_them_and_exits_0(
    tmp_path, base_env, run_cli, fake_taia
):
    root = tmp_path / "json"
    root.mkdir()
    (root / "en.json").write_text('{"a": "A"}', encoding="utf-8")
    (root / "de.json").write_text('{"a": "alt"}', encoding="utf-8")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "json", "--path", "{locale}.json"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "a", "de", "neu")
    fake_taia.set_plural_translation(
        PROJECT_ID, "n", "de", {"one": "%d x", "other": "%d y"}
    )
    result = run_cli(
        ["pull", "--format", "json", "--path", "{locale}.json", "--locale", "de", "--json"], env
    )
    assert result.exit_code == 0, result.stderr
    assert "note: de: 1 plural key(s) left out: format 'json' does not write plurals yet" in (
        result.stderr
    )
    assert (root / "de.json").read_text(encoding="utf-8").count("neu") == 1
    assert "%d x" not in (root / "de.json").read_text(encoding="utf-8")
    assert result.json()["de"]["written"] == 1


def test_cli_dry_run_counts_plural_keys(tmp_path, base_env, run_cli, fake_taia):
    root = _po_root(tmp_path)
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "po"], env).exit_code == 0
    fake_taia.set_plural_translation(PROJECT_ID, FILE_KEY, "de", {"one": "a", "other": "b"})
    before = (root / "de.po").read_bytes()
    result = run_cli(["pull", "--format", "po", "--locale", "de", "--dry-run", "--json"], env)
    assert result.exit_code == 0, result.stderr
    assert result.json()["de"]["written"] == 1
    assert (root / "de.po").read_bytes() == before


def test_po_plural_forms_is_added_to_a_new_file_when_the_source_header_has_none(tmp_path):
    root = _po_root(tmp_path)
    src = root / "en.po"
    header = '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n'
    src.write_text(src.read_text(encoding="utf-8").replace(header, ""), encoding="utf-8")
    _po_pull(root, "fr", {FILE_KEY: {"one": "%d fichier", "other": "%d fichiers"}})
    text = (root / "fr.po").read_text(encoding="utf-8")
    assert '"Plural-Forms: nplurals=2; plural=(n > 1);\\n"' in text
    assert _msgstrs(root, "fr", FILE_KEY) == ["%d fichier", "%d fichiers"]


def test_po_a_crlf_file_stays_crlf_when_a_plural_is_written(tmp_path):
    root = _po_root(tmp_path)
    path = root / "de.po"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    _po_pull(root, "de", {CART_KEY: {"one": "%d Artikel", "other": "%d Artikel!"}})
    data = path.read_bytes()
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert b'msgstr[1] "%d Artikel!"\r\n' in data


# --- the plural= expression ---------------------------------------------------------------


def _set_header(root: Path, locale: str, old: str, new: str) -> Path:
    path = root / f"{locale}.po"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    return path


def test_po_an_equivalent_expression_with_other_spacing_is_accepted_for_de_and_sl(tmp_path):
    root = _po_root(tmp_path)
    _set_header(root, "de", "plural=(n != 1);", "plural = n!=1 ;")
    _po_pull(root, "de", {CART_KEY: {"one": "a", "other": "b"}})
    assert _msgstrs(root, "de", CART_KEY) == ["a", "b"]

    _set_header(
        root, "sl", "plural=(n%100==1 ? 0 : n%100==2 ? 1 : n%100==3 || n%100==4 ? 2 : 3);",
        "plural= n % 100 == 1 ? 0 : (n % 100 == 2 ? 1 : "
        "((n % 100 == 3) || (n % 100 == 4)) ? 2 : 3)",
    )
    _po_pull(root, "sl", {FILE_KEY: {"one": "a", "two": "b", "few": "c", "other": "d"}})
    assert _msgstrs(root, "sl", FILE_KEY) == ["a", "b", "c", "d"]


_LV_HEAD = (
    'msgid ""\nmsgstr ""\n"Language: lv\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
    '"Plural-Forms: nplurals=3; plural={expr};\\n"\n\n'
    'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\nmsgstr[2] ""\n'
)
_LV_CLASSIC = "n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2"
_LV_CLDR = "(n%10==0 || (n%100>=11 && n%100<=19) ? 0 : n%10==1 && n%100!=11 ? 1 : 2)"
_LV_FORMS = {"zero": "z", "one": "o", "other": "x"}


def test_the_latvian_cldr_expression_matches_cldr_semantics():
    f = po.compile_plural_expression(_LV_CLDR)
    for n in range(2000):
        zero = n % 10 == 0 or 11 <= n % 100 <= 19
        one = n % 10 == 1 and n % 100 != 11
        assert f(n) == (0 if zero else 1 if one else 2), n


def test_po_a_latvian_file_in_either_accepted_order_is_written_by_category(tmp_path):
    root = _po_root(tmp_path)
    path = root / "lv.po"
    path.write_text(_LV_HEAD.format(expr=_LV_CLASSIC), encoding="utf-8")
    _po_pull(root, "lv", {FILE_KEY: _LV_FORMS})
    assert _msgstrs(root, "lv", FILE_KEY) == ["o", "x", "z"]  # one, other, zero

    path.write_text(_LV_HEAD.format(expr=_LV_CLDR), encoding="utf-8")
    _po_pull(root, "lv", {FILE_KEY: _LV_FORMS})
    assert _msgstrs(root, "lv", FILE_KEY) == ["z", "o", "x"]  # zero, one, other


def test_po_a_different_latvian_expression_is_refused_and_both_headers_are_listed(
    tmp_path, capsys
):
    root = _po_root(tmp_path)
    path = root / "lv.po"
    text = _LV_HEAD.format(expr="(n==0 ? 0 : n%10==1 && n%100!=11 ? 1 : 2)")
    path.write_text(text, encoding="utf-8")
    _po_pull(root, "lv", {FILE_KEY: _LV_FORMS})
    assert path.read_text(encoding="utf-8") == text
    err = capsys.readouterr().err
    assert "differs from the standard one for lv" in err
    assert '"nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2);"' in err
    assert f'"nplurals=3; plural={_LV_CLDR};"' in err


def _sparse_target(root: Path) -> Path:
    path = root / "de.po"
    path.write_text(
        'msgid ""\nmsgstr ""\n"Language: de\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'
        'msgid "Save"\nmsgstr "Speichern"\n',
        encoding="utf-8",
    )
    return path


def test_po_a_singular_translation_for_a_plural_source_entry_is_not_inserted(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = _sparse_target(root)
    # FILE_KEY is plural in the source; Cancel is a placeable missing singular
    _po_pull(root, "de", {}, translations={FILE_KEY: "wrong shape", "Cancel": "Abbrechen"})
    keys = [e.key for e in po.load(path).entries() if not e.is_header]
    assert keys == ["Save", "Cancel"]
    assert "msgid_plural" not in path.read_text(encoding="utf-8")
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


def test_po_plural_forms_for_a_singular_source_entry_are_not_inserted(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = _sparse_target(root)
    # Cancel is singular in the source; FILE_KEY is a placeable missing plural
    _po_pull(root, "de", {
        "Cancel": {"one": "a", "other": "b"}, FILE_KEY: {"one": "%d Datei", "other": "%d Dateien"},
    })
    entries = {e.key: e for e in po.load(path).entries() if not e.is_header}
    assert list(entries) == ["Save", FILE_KEY]
    assert entries[FILE_KEY].msgid_plural == "%d files"
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


def test_android_a_one_form_without_the_placeholder_is_fine_when_other_has_it(tmp_path):
    root = tmp_path / "proj"
    src = root / SOURCE_REL
    src.parent.mkdir(parents=True)
    src.write_text(
        '<resources>\n    <plurals name="p">\n        <item quantity="one">One item</item>\n'
        '        <item quantity="other">%d items</item>\n    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    forms = {"one": "%d элемент", "few": "%d элемента", "many": "%d элементов",
             "other": "%d элемента"}
    _and_pull(root, "ru", {"p": forms})
    assert _items(root / RES / "values-ru" / "strings.xml", "p") == forms


def test_android_a_non_other_form_may_not_add_a_placeholder_the_source_other_lacks(
    tmp_path, capsys
):
    root = tmp_path / "proj"
    src = root / SOURCE_REL
    src.parent.mkdir(parents=True)
    src.write_text(
        '<resources>\n    <plurals name="p">\n        <item quantity="one">One item</item>\n'
        '        <item quantity="other">Items</item>\n    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    _and_pull(root, "de", {"p": {"one": "%d Artikel", "other": "Artikel"}})
    assert not (root / RES / "values-de" / "strings.xml").exists()
    assert "extra %d" in capsys.readouterr().err


@pytest.mark.parametrize("tag", ["fil", "tl"])
def test_po_a_file_created_for_a_language_outside_the_table_refuses_plurals_on_every_pull(
    tmp_path, capsys, tag
):
    root = _po_root(tmp_path)
    forms = {"one": "a", "other": "b"}
    _po_pull(root, tag, {FILE_KEY: forms}, translations={"Save": "I-save"})
    path = root / f"{tag}.po"
    assert _entry(root, tag, "Save").msgstr == "I-save"
    assert _entry(root, tag, FILE_KEY).msgstr_plural == {0: "", 1: ""}
    err = capsys.readouterr().err
    assert f"{tag} is not in taia-strings' gettext table" in err and "pull --full" in err
    assert "Plural-Forms" not in path.read_text(encoding="utf-8")

    # the next pull must not trust a rule that was never the language's own
    before = path.read_bytes()
    _po_pull(root, tag, {FILE_KEY: forms})
    assert path.read_bytes() == before
    assert "no usable Plural-Forms header" in capsys.readouterr().err


def test_po_a_broken_plural_entry_without_msgid_plural_is_skipped_not_fatal(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = root / "de.po"
    text = path.read_text(encoding="utf-8").replace('msgid_plural "%d files"\n', "")
    path.write_text(text, encoding="utf-8")
    _po_pull(root, "de", {
        FILE_KEY: {"one": "x", "other": "y"}, CART_KEY: {"one": "%d Artikel", "other": "%d Art."},
    })
    assert _msgstrs(root, "de", CART_KEY) == ["%d Artikel", "%d Art."]
    assert _msgstrs(root, "de", FILE_KEY) == ["%d Datei", "%d Dateien"]
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


@pytest.mark.parametrize("expr", ["", "nonsense", "n >> 1", "(n != 1", "n ? 1", "__import__('os')"])
def test_po_an_unreadable_or_missing_expression_is_refused(tmp_path, capsys, expr):
    root = _po_root(tmp_path)
    path = _set_header(root, "de", "plural=(n != 1);", f"plural={expr};")
    before = path.read_bytes()
    _po_pull(root, "de", {CART_KEY: {"one": "a", "other": "b"}})
    assert path.read_bytes() == before
    assert "differs from the standard one for de" in capsys.readouterr().err


def test_po_a_header_with_nplurals_but_no_expression_is_refused(tmp_path, capsys):
    root = _po_root(tmp_path)
    path = _set_header(root, "de", "nplurals=2; plural=(n != 1);", "nplurals=2;")
    before = path.read_bytes()
    _po_pull(root, "de", {CART_KEY: {"one": "a", "other": "b"}})
    assert path.read_bytes() == before
    assert "differs from the standard one for de" in capsys.readouterr().err


def test_po_an_expression_that_agrees_only_for_small_n_is_refused(tmp_path):
    root = _po_root(tmp_path)
    path = _set_header(root, "de", "plural=(n != 1);", "plural=(n > 1000 ? 0 : n != 1);")
    before = path.read_bytes()
    _po_pull(root, "de", {CART_KEY: {"one": "a", "other": "b"}})
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("expr", "n", "expected"),
    [
        ("n != 1", 3, 1), ("n == 1 ? 0 : 1", 1, 0), ("!n", 0, 1), ("-n + 5", 2, 3),
        ("n % 10 == 1 && n % 100 != 11 ? 0 : 1", 21, 0), ("7 / 2", 0, 3), ("n * 2 + 1", 4, 9),
        ("(n >= 2 && n <= 4) || n == 9", 9, 1), ("n < 2 ? n : n > 5 ? 5 : 2", 8, 5),
    ],
)
def test_the_plural_expression_evaluator_follows_c(expr, n, expected):
    assert po.compile_plural_expression(expr)(n) == expected


@pytest.mark.parametrize(
    "junk",
    ["__import__('os').system('x')", "n.real", "n ** 2", "n << 1", "lambda: 1", "n; 1", "",
     "1 +", "(n", "n ? 1", "1 2", "nn", "x"],
)
def test_the_plural_expression_evaluator_rejects_anything_else(junk):
    with pytest.raises(po.PluralExpressionError):
        po.compile_plural_expression(junk)


def test_the_plural_expression_evaluator_rejects_overlong_and_deeply_nested_input():
    with pytest.raises(po.PluralExpressionError, match="500"):
        po.compile_plural_expression("1+" * 300 + "1")
    with pytest.raises(po.PluralExpressionError, match="deeply"):
        po.compile_plural_expression("(" * 200 + "n" + ")" * 200)
    with pytest.raises(po.PluralExpressionError, match="deeply"):
        po.compile_plural_expression("!" * 400 + "n")
    with pytest.raises(po.PluralExpressionError):
        po.compile_plural_expression("1 ? " * 100 + "1" + " : 1" * 100)


def test_the_plural_expression_evaluator_reports_division_by_zero_as_an_error():
    f = po.compile_plural_expression("1 / (n - 1)")
    with pytest.raises(po.PluralExpressionError):
        f(1)


def test_every_table_expression_is_readable_and_stays_within_its_forms():
    for tag, (count, expr, cats) in po.GETTEXT_PLURALS.items():
        f = po.compile_plural_expression(expr)
        seen = {f(n) for n in range(2000)}
        assert seen <= set(range(count)) and count == len(cats), tag


# --- review round 2 ----------------------------------------------------------------------


def test_the_table_has_the_cldr_checked_rows_for_icelandic_macedonian_and_hindi_style_languages():
    assert po.plural_rule("is")[1] == "(n%10!=1 || n%100==11)"
    assert po.plural_rule("mk")[1] == "(n%10==1 && n%100!=11 ? 0 : 1)"
    for tag in ("hi", "bn", "fa", "gu", "kn", "am", "zu", "hy"):
        assert po.plural_rule(tag)[1] == "(n > 1)", tag


def _is_semantics(n: int) -> int:
    return 0 if n % 10 == 1 and n % 100 != 11 else 1


def test_icelandic_and_macedonian_follow_cldr_one_for_every_checked_n():
    for tag in ("is", "mk"):
        f = po.compile_plural_expression(po.plural_rule(tag)[1])
        assert all(f(n) == _is_semantics(n) for n in range(2001)), tag


def test_po_an_icelandic_file_written_by_the_table_rule(tmp_path):
    root = _po_root(tmp_path)
    (root / "is.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: is\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n%10!=1 || n%100==11);\\n"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n',
        encoding="utf-8",
    )
    _po_pull(root, "is", {FILE_KEY: {"one": "a", "other": "b"}})
    assert _msgstrs(root, "is", FILE_KEY) == ["a", "b"]
    # the Germanic rule is a different rule for Icelandic
    (root / "is.po").write_text(
        (root / "is.po").read_text(encoding="utf-8").replace(
            "(n%10!=1 || n%100==11)", "(n != 1)"), encoding="utf-8")
    before = (root / "is.po").read_bytes()
    _po_pull(root, "is", {FILE_KEY: {"one": "x", "other": "y"}})
    assert (root / "is.po").read_bytes() == before


def test_a_new_icelandic_file_gets_its_own_rule_and_a_later_pull_trusts_it(tmp_path):
    root = _po_root(tmp_path)
    _po_pull(root, "is", {FILE_KEY: {"one": "a", "other": "b"}})
    text = (root / "is.po").read_text(encoding="utf-8")
    assert "plural=(n%10!=1 || n%100==11);" in text
    _po_pull(root, "is", {FILE_KEY: {"one": "c", "other": "d"}})
    assert _msgstrs(root, "is", FILE_KEY) == ["c", "d"]


def test_new_latvian_and_irish_files_get_the_cldr_faithful_rules(tmp_path):
    root = _po_root(tmp_path)
    _po_pull(root, "lv", {FILE_KEY: {"zero": "z", "one": "o", "other": "x"}})
    assert _msgstrs(root, "lv", FILE_KEY) == ["z", "o", "x"]
    assert f"plural={_LV_CLDR};" in (root / "lv.po").read_text(encoding="utf-8")

    cats = ("one", "two", "few", "many", "other")
    _po_pull(root, "ga", {FILE_KEY: {c: c for c in cats}})
    assert _msgstrs(root, "ga", FILE_KEY) == list(cats)
    assert "plural=(n==1 ? 0 : n==2 ? 1 : (n>2 && n<7) ? 2 : (n>6 && n<11) ? 3 : 4);" in (
        root / "ga.po"
    ).read_text(encoding="utf-8")


def test_the_classic_irish_expression_is_still_accepted(tmp_path):
    root = _po_root(tmp_path)
    _po_pull(root, "ga", {FILE_KEY: {c: c for c in ("one", "two", "few", "many", "other")}})
    path = root / "ga.po"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "(n==1 ? 0 : n==2 ? 1 : (n>2 && n<7) ? 2 : (n>6 && n<11) ? 3 : 4)",
            "(n==1 ? 0 : n==2 ? 1 : n<7 ? 2 : n<11 ? 3 : 4)"),
        encoding="utf-8",
    )
    _po_pull(root, "ga", {FILE_KEY: {c: c.upper() for c in
                                     ("one", "two", "few", "many", "other")}})
    assert _msgstrs(root, "ga", FILE_KEY) == ["ONE", "TWO", "FEW", "MANY", "OTHER"]


def test_the_rule_lookup_tries_the_locale_before_the_taia_language():
    assert po.rule_tag("pt-BR", "pt") == "pt-BR"
    assert po.plural_rule(po.rule_tag("pt-BR", "pt")) == po.GETTEXT_PLURALS["pt-br"]
    assert po.plural_rule(po.rule_tag("de-AT", "de")) == po.GETTEXT_PLURALS["de"]
    # An exact language row beats the locale's base row: `pt` mapped to Taia `pt-BR`.
    assert po.rule_tag("pt", "pt-BR") == "pt-BR"
    assert po.rule_tag("pt_BR", "pt") == "pt_BR"
    # A region-tagged locale keeps its own base row, even mapped to Taia `pt-BR`.
    for locale in ("pt-PT", "pt_PT", "pt-AO"):
        assert po.plural_rule(po.rule_tag(locale, "pt-BR")) == po.GETTEXT_PLURALS["pt"], locale
    assert po.rule_tag("de-AT", "de") == "de-AT"
    assert po.rule_tag("custom", "fr") == "fr"  # a locale the table does not know
    assert po.rule_tag("xx", None) == "xx"


def test_po_a_brazilian_locale_mapped_to_pt_uses_the_pt_br_rule(tmp_path):
    root = _po_root(tmp_path)
    (root / "pt-BR.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: pt_BR\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n > 1);\\n"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n',
        encoding="utf-8",
    )
    _po_pull(root, "pt-BR", {FILE_KEY: {"one": "a", "other": "b"}}, language="pt")
    assert _msgstrs(root, "pt-BR", FILE_KEY) == ["a", "b"]  # (n > 1) is not the `pt` row


def test_po_a_pt_locale_mapped_to_taia_pt_br_uses_the_pt_br_rule(tmp_path):
    root = _po_root(tmp_path)
    (root / "pt.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: pt\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n > 1);\\n"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n',
        encoding="utf-8",
    )
    _po_pull(root, "pt", {FILE_KEY: {"one": "a", "other": "b"}}, language="pt-BR")
    assert _msgstrs(root, "pt", FILE_KEY) == ["a", "b"]


def test_po_a_new_pt_file_for_taia_pt_br_gets_the_pt_br_header(tmp_path):
    root = _po_root(tmp_path)
    _po_pull(root, "pt", {FILE_KEY: {"one": "a", "other": "b"}}, language="pt-BR")
    assert '"Plural-Forms: nplurals=2; plural=(n > 1);\\n"' in (root / "pt.po").read_text("utf-8")


def test_po_header_refusal_outside_the_table_never_advises_more_than_two_forms(tmp_path, capsys):
    root = _po_root(tmp_path)
    (root / "xx.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: xx\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n',
        encoding="utf-8",
    )
    _po_pull(root, "xx", {FILE_KEY: {"one": "a", "few": "b", "other": "c"}}, language="xx")
    err = capsys.readouterr().err
    assert "untouched" in err
    assert "nplurals=3" not in err
    assert "one form, or two (n != 1)" in err


def test_po_a_source_plural_without_msgid_plural_is_not_inserted_into_a_target(tmp_path, capsys):
    root = _po_root(tmp_path)
    src = root / "en.po"
    src.write_text(
        src.read_text(encoding="utf-8").replace('msgid_plural "%d files"\n', ""), encoding="utf-8"
    )
    path = _sparse_target(root)
    _po_pull(root, "de", {
        FILE_KEY: {"one": "a", "other": "b"}, CART_KEY: {"one": "%d A", "other": "%d As"},
    })
    keys = [e.key for e in po.load(path).entries() if not e.is_header]
    assert keys == ["Save", CART_KEY]
    assert "msgstr[0] \"a\"" not in path.read_text(encoding="utf-8")
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


def test_po_a_source_plural_without_msgid_plural_is_named_on_push(tmp_path, capsys):
    root = _po_root(tmp_path)
    src = root / "en.po"
    src.write_text(
        src.read_text(encoding="utf-8").replace('msgid_plural "%d files"\n', ""), encoding="utf-8"
    )
    keys = [e.key for e in _po_fmt().scan_source(root, "en").entries]
    assert FILE_KEY not in keys and "Save" in keys
    err = capsys.readouterr().err
    assert "left alone 1 plural entry without a msgid_plural" in err and "'%d file'" in err


def test_the_index_map_is_computed_once_per_set_of_categories(monkeypatch):
    po._index_map.cache_clear()
    po._same_indexes.cache_clear()
    forms = {"one": "a", "other": "b"}
    for _ in range(50):
        assert po.plural_index_map(2, "(n != 1)", "de", forms)[0] == ["one", "other"]
    assert po._index_map.cache_info().misses == 1
    assert po._same_indexes.cache_info().misses == 1
    # a returned list can be changed without poisoning the cache
    cats, _ = po.plural_index_map(2, "(n != 1)", "de", forms)
    cats.append("x")
    assert po.plural_index_map(2, "(n != 1)", "de", forms)[0] == ["one", "other"]


def test_android_a_new_plurals_element_copies_the_sources_formatted_attribute(tmp_path):
    root = tmp_path / "proj"
    src = root / SOURCE_REL
    src.parent.mkdir(parents=True)
    src.write_text(
        '<resources>\n    <string name="a">A</string>\n'
        '    <plurals name="p" formatted="false">\n        <item quantity="one">%d x</item>\n'
        '        <item quantity="other">%d xs</item>\n    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    tgt = root / RES / "values-de" / "strings.xml"
    tgt.parent.mkdir(parents=True)
    tgt.write_text('<resources>\n    <string name="a">A-de</string>\n</resources>\n',
                   encoding="utf-8")
    _and_pull(root, "de", {"p": {"one": "%d y", "other": "%d ys"}})
    assert '<plurals name="p" formatted="false">' in tgt.read_text(encoding="utf-8")
    assert _items(tgt, "p") == {"one": "%d y", "other": "%d ys"}


# --- a refused plural is not marked as pulled -------------------------------------------------


def _apply(root, fmt_name, locale, language, plurals, cursor_log):
    from argparse import Namespace
    from types import SimpleNamespace

    from taia_strings.commands import pull

    class _State:
        def set_cursor(self, project, loc, version):
            cursor_log.append((loc, version))

        def get_theme_written(self, project, loc):
            return {}

        def set_theme_written(self, project, loc, texts):
            pass

        def save(self):
            pass

    config = SimpleNamespace(dir=root, theme="missing", source_locale="en", project_id="p")
    fmt = get_format(fmt_name, "{locale}.po" if fmt_name == "po" else None, "en")
    args = Namespace(dry_run=False, preview=False)
    payload = {"translation_version": 7, "translations": {}, "plurals": plurals}
    return pull._apply_payload(config, fmt, _State(), locale, language, payload, args)


def _ru_target(root, items):
    path = root / RES / "values-ru" / "strings.xml"
    body = "".join(f'        <item quantity="{q}">%d {q}</item>\n' for q in items)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <plurals name="cart_items">\n{body}    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    return path


RU_FULL = {"one": "%d a", "few": "%d b", "many": "%d c", "other": "%d d"}


def test_android_a_form_the_language_never_uses_is_replaced(tmp_path, capsys):
    root = _and_root(tmp_path)
    path = _ru_target(root, ["zero", "one", "few", "many", "other"])
    held = _and_fmt().write_translations(
        root, "ru", {}, plurals={"cart_items": RU_FULL}, language="ru"
    )
    assert held == []
    assert list(_items(path, "cart_items")) == ["one", "few", "many", "other"]
    assert capsys.readouterr().err == (
        "note: ru: 'cart_items': dropped `zero`, which ru never uses\n"
    )


@pytest.mark.parametrize(
    ("loc", "on_disk", "export"),
    [
        ("fr", ["one", "many", "other"], {"one": "%d a", "other": "%d b"}),
        ("cs", ["one", "few", "many", "other"], {"one": "%d a", "few": "%d b", "other": "%d c"}),
    ],
)
def test_android_cldr_many_is_used_so_the_key_is_held(tmp_path, capsys, loc, on_disk, export):
    root = _and_root(tmp_path)
    path = root / RES / f"values-{loc}" / "strings.xml"
    path.parent.mkdir(parents=True)
    body = "".join(f'        <item quantity="{q}">%d {q}</item>\n' for q in on_disk)
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <plurals name="cart_items">\n{body}    </plurals>\n</resources>\n',
        encoding="utf-8",
    )
    before = path.read_bytes()
    held = _and_fmt().write_translations(
        root, loc, {}, plurals={"cart_items": export}, language=loc
    )
    assert held == ["cart_items"] and path.read_bytes() == before
    assert "the file has `many`" in capsys.readouterr().err


def test_android_a_copied_english_one_in_japanese_is_replaced(tmp_path):
    root = _and_root(tmp_path)
    path = root / RES / "values-ja" / "strings.xml"
    path.parent.mkdir(parents=True)
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <plurals name="cart_items">\n'
        '        <item quantity="one">%d</item>\n        <item quantity="other">%d</item>\n'
        "    </plurals>\n</resources>\n",
        encoding="utf-8",
    )
    held = _and_fmt().write_translations(
        root, "ja", {}, plurals={"cart_items": {"other": "%d 件"}}, language="ja"
    )
    assert held == [] and _items(path, "cart_items") == {"other": "%d 件"}


def test_android_a_used_form_is_held_a_dead_one_beside_it_is_not_the_reason(tmp_path, capsys):
    root = _and_root(tmp_path)
    path = _ru_target(root, ["zero", "one", "many", "other"])
    before = path.read_bytes()
    held = _and_fmt().write_translations(
        root, "ru", {}, plurals={"cart_items": {"one": "%d a", "other": "%d d"}}, language="ru"
    )
    assert held == ["cart_items"] and path.read_bytes() == before
    err = capsys.readouterr().err
    assert (
        "left 'cart_items' untouched: the file has `zero`, `many`, which Taia doesn't send" in err
    )


def test_android_a_language_outside_the_table_holds_on_any_extra_form(tmp_path):
    root = _and_root(tmp_path)
    path = root / RES / "values-xx" / "strings.xml"
    path.parent.mkdir(parents=True)
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <plurals name="cart_items">\n'
        '        <item quantity="zero">%d</item>\n        <item quantity="other">%d</item>\n'
        "    </plurals>\n</resources>\n",
        encoding="utf-8",
    )
    held = _and_fmt().write_translations(
        root, "xx", {}, plurals={"cart_items": {"other": "%d x"}}, language="xx"
    )
    assert held == ["cart_items"]


def test_pull_advances_the_cursor_past_a_held_android_plural_but_does_not_count_it(
    tmp_path, capsys
):
    root = _and_root(tmp_path)
    log: list = []
    held = {"cart_items": {"one": "%d a", "other": "%d b"}}
    report = _apply(root, "android", "pl", "pl", held, log)
    assert log == [("pl", 7)] and report["written"] == 0
    assert "left 'cart_items' untouched" in capsys.readouterr().err


def test_pull_writes_the_accepted_key_beside_a_held_one(tmp_path, capsys):
    root = _and_root(tmp_path)
    pl = root / RES / "values-pl" / "strings.xml"
    log: list = []
    from argparse import Namespace
    from types import SimpleNamespace

    from taia_strings.commands import pull

    class _State:
        def set_cursor(self, project, loc, version):
            log.append((loc, version))

        def get_theme_written(self, project, loc):
            return {}

        def set_theme_written(self, project, loc, texts):
            pass

        def save(self):
            pass

    payload = {
        "translation_version": 3,
        "translations": {"cancel": "Przerwij"},
        "plurals": {"cart_items": {"one": "%d a", "other": "%d b"}},
    }
    report = pull._apply_payload(
        SimpleNamespace(dir=root, theme="missing", source_locale="en", project_id="p"),
        _and_fmt(), _State(),
        "pl", "pl", payload, Namespace(dry_run=False, preview=False),
    )
    assert report["written"] == 1 and log == [("pl", 3)]
    assert "Przerwij" in pl.read_text(encoding="utf-8")
    assert list(_items(pl, "cart_items")) == ["one", "few", "many", "other"]


def test_pull_preview_does_not_list_a_held_plural_as_written(tmp_path, capsys):
    root = _and_root(tmp_path)
    from argparse import Namespace
    from types import SimpleNamespace

    from taia_strings.commands import pull

    class _State:
        def set_cursor(self, *a):
            raise AssertionError("preview must not move the cursor")

        def get_theme_written(self, project, loc):
            return {}

        def set_theme_written(self, project, loc, texts):
            pass

        def save(self):
            pass

    payload = {"translations": {}, "plurals": {"cart_items": {"one": "%d a", "other": "%d b"}}}
    pull._apply_payload(
        SimpleNamespace(dir=root, theme="missing", source_locale="en", project_id="p"),
        _and_fmt(), _State(),
        "pl", "pl", payload, Namespace(dry_run=False, preview=True),
    )
    err = capsys.readouterr().err
    assert "left 'cart_items' untouched" in err and "--preview wrote" not in err


def test_pull_advances_the_cursor_past_a_refused_po_plural(tmp_path, capsys):
    root = _po_root(tmp_path)
    log: list = []
    report = _apply(root, "po", "sl", "sl", {FILE_KEY: {"one": "a", "other": "d"}}, log)
    assert log == [("sl", 7)] and report["written"] == 0
    assert "did not send every plural form" in capsys.readouterr().err
