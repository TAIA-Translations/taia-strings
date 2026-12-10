"""The gettext `po` format (taia-ops#456): key and context extraction, byte-stable pulls,
fuzzy handling, POT sources, CRLF/BOM, and the CLI end to end,
against the shared fixtures in `fixtures/po/`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from argparse import Namespace
from pathlib import Path

import pytest

from taia_strings.config import resolve_config
from taia_strings.errors import ConfigError
from taia_strings.formats import get_format

from .conftest import PROJECT_ID

PO_FIXTURES = Path(__file__).parent.parent / "fixtures" / "po"

SEP = "\x04"
LONG = 'Quote "this", tab\there, backslash \\ and a newline\nsecond line of the same message'
OUT_OF_MEMORY = "Error: Out of memory.\n"
BASEDIR = "Error: basedir %s is not a directory, skipping.\n"
MENU_OPEN = f"menu{SEP}Open"
STATE_OPEN = f"state{SEP}Open"


def _po():
    # Imported lazily so that, without the module, each test fails on its own.
    from taia_strings.formats import po_files

    return po_files


def _case(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(PO_FIXTURES / name, dest)
    return dest


def _expected(name: str) -> list[list[str]]:
    return json.loads((PO_FIXTURES / name / "expected-keys.json").read_text(encoding="utf-8"))


def _env(base_env: dict[str, str], root: Path) -> dict[str, str]:
    return {**base_env, "TAIA_STRINGS_DIR": str(root)}


def _server_keys(fake_taia) -> list[str]:
    return sorted(fake_taia.state.projects[PROJECT_ID].segments)


def _fmt(path: str = "{locale}.po", source_path: str | None = None):
    return get_format("po", path, "en", source_path)


def _pull(root: Path, translations: dict[str, str], locale: str = "de", approved: bool = True,
          fmt=None) -> None:
    (fmt or _fmt()).write_translations(root, locale, translations, approved=approved)


def _blocks(data: bytes | str) -> list:
    """The file split into entries at blank lines (CRLF or LF)."""
    if isinstance(data, bytes):
        return data.replace(b"\r\n", b"\n").split(b"\n\n")
    return data.replace("\r\n", "\n").split("\n\n")


def _parse(path: Path):
    return _po().load(path)


def _keys_in_file(path: Path) -> list[str]:
    return [e.key for e in _parse(path).entries() if not e.is_header]


def _block_with(text: str, needle: str) -> str:
    found = [b for b in _blocks(text) if needle in b]
    assert len(found) == 1, found
    return found[0]


# --- push: keys and context ------------------------------------------------------


@pytest.mark.parametrize("case", ["basic", "crlf"])
def test_scan_matches_the_shared_expected_keys(tmp_path, case):
    root = _case(tmp_path, case)
    entries = _fmt().scan_source(root, "en").entries
    assert [[e.key, e.source_text] for e in entries] == _expected("basic")


def test_pot_source_is_read_through_source_path(tmp_path):
    root = _case(tmp_path, "pot")
    fmt = _fmt("languages/plugin-{locale}.po", "languages/plugin.pot")
    assert fmt.path_for_locale(root, "en") == root / "languages" / "plugin.pot"
    assert fmt.path_for_locale(root, "de") == root / "languages" / "plugin-de.po"
    assert fmt.has_source(root, "en")
    entries = fmt.scan_source(root, "en").entries
    assert [[e.key, e.source_text] for e in entries] == _expected("pot")


def test_context_key_is_msgctxt_u0004_msgid_and_a_bare_msgid_otherwise(tmp_path):
    root = _case(tmp_path, "basic")
    keys = [e.key for e in _fmt().scan_source(root, "en").entries]
    assert MENU_OPEN in keys and STATE_OPEN in keys
    assert "Open" not in keys
    assert "Save" in keys


def test_the_source_text_is_msgid_even_when_the_source_msgstr_is_filled(tmp_path):
    root = _case(tmp_path, "basic")
    entries = {e.key: e for e in _fmt().scan_source(root, "en").entries}
    # the fuzzy entry in en.po carries msgstr "Error: Out of Memory\n"
    assert entries[OUT_OF_MEMORY].source_text == OUT_OF_MEMORY


def test_extracted_comments_become_context_with_msgctxt_first(tmp_path):
    root = _case(tmp_path, "basic")
    entries = {e.key: e for e in _fmt().scan_source(root, "en").entries}
    assert entries[MENU_OPEN].context == "msgctxt: menu\nTranslators: the verb, as on a button."
    assert entries[STATE_OPEN].context == (
        "msgctxt: state\nTranslators: the adjective, as in \"the door is open\"."
    )
    assert entries["Cancel"].context == "Translators: keep it short.\nShown on a button."
    # `#:` references and `#,` flags are not context
    assert entries["Save"].context is None
    assert entries[BASEDIR].context is None


def test_header_and_obsolete_entries_are_never_pushed(tmp_path):
    root = _case(tmp_path, "basic")
    entries = _fmt().scan_source(root, "en").entries
    keys = [e.key for e in entries]
    assert "" not in keys
    assert "Old string" not in keys


def test_a_plural_entry_is_pushed_as_one_key_with_its_forms_and_no_left_alone_note(
    tmp_path, capsys
):
    root = _case(tmp_path, "basic")
    entries = {e.key: e for e in _fmt().scan_source(root, "en").entries}
    plural = entries["%d file"]
    assert plural.forms == {"one": "%d file", "other": "%d files"}
    assert plural.source_text == "%d files"
    assert entries["Save"].forms is None
    assert "plural" not in capsys.readouterr().err


def test_a_plural_entry_keeps_its_context_in_key_and_notes(tmp_path):
    _write(
        tmp_path / "en.po",
        'msgid ""\nmsgstr ""\n\n#. Count on the cart.\nmsgctxt "cart"\nmsgid "%d item"\n'
        'msgid_plural "%d items"\nmsgstr[0] ""\nmsgstr[1] ""\n',
    )
    (entry,) = _fmt().scan_source(tmp_path, "en").entries
    assert entry.key == "cart\x04%d item"
    assert entry.forms == {"one": "%d item", "other": "%d items"}
    assert entry.context == "msgctxt: cart\nCount on the cart."


@pytest.mark.parametrize("one,other", [("", "%d items"), ("%d item", ""), ("  ", "x")])
def test_a_plural_entry_with_a_blank_form_is_not_pushed(tmp_path, one, other):
    _write(
        tmp_path / "en.po",
        'msgid ""\nmsgstr ""\n\n'
        f'msgid "{one}"\nmsgid_plural "{other}"\nmsgstr[0] ""\nmsgstr[1] ""\n\n'
        'msgid "Keep"\nmsgstr ""\n',
    )
    assert [e.key for e in _fmt().scan_source(tmp_path, "en").entries] == ["Keep"]


def test_a_pot_with_a_plural_sends_it_with_the_rest(tmp_path, capsys):
    root = _case(tmp_path, "pot")
    entries = _fmt("languages/plugin-{locale}.po", "languages/plugin.pot").scan_source(
        root, "en"
    ).entries
    assert [e.key for e in entries][-1] == "%d item"
    assert entries[-1].forms == {"one": "%d item", "other": "%d items"}
    assert capsys.readouterr().err == ""


# --- the named failure mode: a mis-joined multi-line msgid -------------------------


def test_the_multi_line_msgid_gives_the_same_key_from_source_and_target(tmp_path):
    """A mis-joined msgid would make every such string look new on the next push
    (created, and the old key archived) and make pull add a duplicate."""
    root = _case(tmp_path, "basic")
    en_keys = {e.key: e.source_text for e in _fmt().scan_source(root, "en").entries}
    de_keys = {e.key: e.source_text for e in _fmt().scan_source(root, "de").entries}
    assert LONG in en_keys and en_keys[LONG] == LONG
    # the fixture wraps the same msgid at a different place in de.po
    assert LONG in de_keys
    assert "\"newline\\n\"" in (root / "de.po").read_text(encoding="utf-8")
    assert "a newline\\n\"\n\"second" in (root / "en.po").read_text(encoding="utf-8")


def test_pull_updates_the_multi_line_entry_in_place_without_adding_a_duplicate(tmp_path):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_text(encoding="utf-8")
    keys_before = _keys_in_file(root / "de.po")
    _pull(root, {LONG: "Neuer Text\nzweite Zeile"})
    after = (root / "de.po").read_text(encoding="utf-8")
    keys_after = _keys_in_file(root / "de.po")
    assert keys_after == keys_before
    assert keys_after.count(LONG) == 1
    old = _block_with(before, "Quote")
    new = _block_with(after, "Quote")
    # msgid lines, comment and wrapping untouched; only msgstr is new
    old_head = old[: old.index("msgstr")]
    assert new.startswith(old_head)
    assert _parse(root / "de.po").entries()[4].msgstr == "Neuer Text\nzweite Zeile"
    assert _blocks(after).count(new) == 1
    # every other block is byte-identical
    assert [b for b in _blocks(after) if b != new] == [b for b in _blocks(before) if b != old]


def test_msgid_escapes_are_resolved_once_in_the_key(tmp_path):
    root = _case(tmp_path, "basic")
    entry = next(e for e in _parse(root / "en.po").entries() if e.key == LONG)
    assert '"' in entry.key and "\t" in entry.key and "\\" in entry.key and "\n" in entry.key
    assert "\\" not in entry.key.replace("\\ and", "")  # no leftover escape sequences


# --- pull: byte stability -----------------------------------------------------------


def test_pull_changes_only_the_entries_it_has_text_for(tmp_path):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_bytes()
    _pull(root, {MENU_OPEN: "Aufmachen"})
    after = (root / "de.po").read_bytes()
    assert after != before
    old, new = _blocks(before), _blocks(after)
    assert len(old) == len(new)
    changed = [i for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b]
    assert len(changed) == 1
    assert b'msgstr "Aufmachen"' in new[changed[0]]
    # comments of the changed entry kept
    assert b"#. Translators: the verb, as on a button." in new[changed[0]]
    assert b"#: ../ui.c:10" in new[changed[0]]


def test_a_file_pull_has_nothing_to_change_in_is_not_rewritten(tmp_path, capsys):
    root = _case(tmp_path, "basic")
    path = root / "de.po"
    before = path.read_bytes()
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    _pull(root, {MENU_OPEN: "Öffnen", BASEDIR: "Fehler: Basisverzeichnis %s ist kein "
                 "Verzeichnis, wird übersprungen.\n"})
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == 1_000_000_000
    assert not list(root.glob(".*.tmp"))


def test_pull_with_no_translations_for_a_locale_file_does_not_touch_it(tmp_path):
    root = _case(tmp_path, "basic")
    path = root / "de.po"
    before = path.read_bytes()
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    _pull(root, {"Unknown key": "x"})
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == 1_000_000_000


def test_plural_entries_are_left_byte_identical_and_reported(tmp_path, capsys):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_text(encoding="utf-8")
    plural_block = _block_with(before, 'msgid_plural "%d files"')
    _pull(root, {"%d file": "SOLL NICHT ERSCHEINEN", MENU_OPEN: "Aufmachen"})
    after = (root / "de.po").read_text(encoding="utf-8")
    assert _blocks(after).count(plural_block) == 1
    assert "SOLL NICHT" not in after
    err = capsys.readouterr().err
    assert "left 1 key(s) unwritten" in err and "%d file" in err


def test_plural_entries_are_copied_empty_into_a_new_file_without_a_note(tmp_path, capsys):
    root = _case(tmp_path, "basic")
    _pull(root, {BASEDIR: "x"}, locale="fr")
    text = (root / "fr.po").read_text(encoding="utf-8")
    block = _block_with(text, "msgid_plural")
    assert 'msgstr[0] ""' in block and 'msgstr[1] ""' in block
    assert "plural" not in capsys.readouterr().err


def test_obsolete_entries_and_header_comments_survive_a_pull_byte_for_byte(tmp_path):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_text(encoding="utf-8")
    _pull(root, {"Save": "Speichern", MENU_OPEN: "Aufmachen"}, )
    after = (root / "de.po").read_text(encoding="utf-8")
    head = before[: before.index("#: ../parser_include.c:123")]
    assert after.startswith(head)
    assert after.endswith('#~ msgid "Old string"\n#~ msgstr "Alter Text"\n')
    assert "# Translator: Erika Muster, 2009." in after


def test_a_key_only_the_target_has_is_kept(tmp_path):
    root = _case(tmp_path, "basic")
    _pull(root, {"Save": "Speichern"})
    text = (root / "de.po").read_text(encoding="utf-8")
    assert '#. Only in the German file.\nmsgid "Only German"\nmsgstr "Nur Deutsch"' in text


def test_a_translation_with_newlines_quotes_and_unicode_reads_back_the_same(tmp_path):
    root = _case(tmp_path, "basic")
    # No "\n" at the end: the msgid ("Open") has none, and msgstr follows it there.
    text = 'Zeile "eins"\n\tzweite \\ Zeile ü€\ndritte'
    _pull(root, {MENU_OPEN: text})
    entry = next(e for e in _parse(root / "de.po").entries() if e.key == MENU_OPEN)
    assert entry.msgstr == text


# --- fuzzy -----------------------------------------------------------------------------


def test_an_approved_translation_overwrites_a_fuzzy_entry_and_clears_flag_and_previous(tmp_path):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_text(encoding="utf-8")
    assert "#, fuzzy" in before and "#| msgid" in before
    _pull(root, {OUT_OF_MEMORY: "Fehler: Zu wenig Speicher.\n"}, approved=True)
    block = _block_with((root / "de.po").read_text(encoding="utf-8"), 'msgid "Error: Out of')
    assert "fuzzy" not in block
    assert "#|" not in block
    assert 'msgstr "Fehler: Zu wenig Speicher.\\n"' in block
    # the translator's own comment and the reference stay
    assert "# Translator note: please re-check this one." in block
    assert "#: ../parser_include.c:113" in block


def test_an_approved_translation_equal_to_the_fuzzy_msgstr_still_clears_the_flag(tmp_path):
    root = _case(tmp_path, "basic")
    _pull(root, {OUT_OF_MEMORY: "Fehler: Speicher voll\n"}, approved=True)
    block = _block_with((root / "de.po").read_text(encoding="utf-8"), 'msgid "Error: Out of')
    assert "fuzzy" not in block and "#|" not in block


def test_clearing_fuzzy_keeps_the_other_flags_on_the_line(tmp_path):
    (tmp_path / "de.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: de\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        '#, fuzzy, c-format\nmsgid "%d%% done"\nmsgstr "%d%% fertig?"\n',
        encoding="utf-8",
    )
    (tmp_path / "en.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n#, c-format\nmsgid "%d%% done"\nmsgstr ""\n',
        encoding="utf-8",
    )
    _pull(tmp_path, {"%d%% done": "%d%% erledigt"})
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert '#, c-format\nmsgid "%d%% done"\nmsgstr "%d%% erledigt"\n' in text
    assert "fuzzy" not in text


def test_preview_leaves_a_fuzzy_entry_alone_and_says_so(tmp_path, capsys):
    root = _case(tmp_path, "basic")
    path = root / "de.po"
    before = path.read_bytes()
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    _pull(root, {OUT_OF_MEMORY: "Entwurf"}, approved=False)
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == 1_000_000_000
    assert "--preview left 1 fuzzy entry" in capsys.readouterr().err


def test_preview_still_writes_a_non_fuzzy_entry_next_to_a_fuzzy_one(tmp_path):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_text(encoding="utf-8")
    _pull(root, {OUT_OF_MEMORY: "Entwurf", MENU_OPEN: "Aufmachen"}, approved=False)
    after = (root / "de.po").read_text(encoding="utf-8")
    assert _block_with(after, 'msgid "Error: Out of') == _block_with(before, 'msgid "Error: Out of')
    assert 'msgstr "Aufmachen"' in after


def test_a_new_entry_made_from_a_fuzzy_source_entry_is_not_fuzzy(tmp_path):
    root = _case(tmp_path, "basic")
    (root / "fr.po").write_text(
        'msgid ""\nmsgstr ""\n"Language: fr\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n',
        encoding="utf-8",
    )
    _pull(root, {OUT_OF_MEMORY: "Erreur : mémoire insuffisante.\n"}, locale="fr")
    text = (root / "fr.po").read_text(encoding="utf-8")
    assert 'msgstr "Erreur : mémoire insuffisante.\\n"' in text
    assert "fuzzy" not in text and "Out of Memory" not in text


# --- pull: new keys and new files -------------------------------------------------------


def test_new_keys_go_after_the_nearest_preceding_source_entry(tmp_path):
    root = _case(tmp_path, "basic")
    _pull(root, {STATE_OPEN: "Offen", "Save": "Speichern", "Cancel": "Abbrechen"})
    assert _keys_in_file(root / "de.po") == [
        BASEDIR, OUT_OF_MEMORY, MENU_OPEN, STATE_OPEN, LONG, "%d file", "Save", "Cancel",
        "Only German",
    ]
    text = (root / "de.po").read_text(encoding="utf-8")
    # carries the source entry's comments and reference, filled msgstr
    assert _block_with(text, 'msgctxt "state"') == (
        '#. Translators: the adjective, as in "the door is open".\n#: ../ui.c:11\n'
        'msgctxt "state"\nmsgid "Open"\nmsgstr "Offen"'
    )
    assert _block_with(text, 'msgid "Cancel"') == (
        "#. Translators: keep it short.\n#. Shown on a button.\n#: ../ui.c:50\n"
        'msgid "Cancel"\nmsgstr "Abbrechen"'
    )
    # one blank line between entries everywhere, obsolete block still last
    assert "\n\n\n" not in text
    assert text.endswith('#~ msgid "Old string"\n#~ msgstr "Alter Text"\n')


def test_a_new_first_entry_goes_right_after_the_header(tmp_path):
    (tmp_path / "en.po").write_text(
        'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n',
        encoding="utf-8",
    )
    (tmp_path / "de.po").write_text(
        'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        'msgid "B"\nmsgstr "b"\n',
        encoding="utf-8",
    )
    _pull(tmp_path, {"A": "a"})
    assert (tmp_path / "de.po").read_text(encoding="utf-8") == (
        'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        'msgid "A"\nmsgstr "a"\n\nmsgid "B"\nmsgstr "b"\n'
    )


def test_a_target_without_a_final_newline_keeps_that(tmp_path):
    (tmp_path / "en.po").write_text('msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n',
                                    encoding="utf-8")
    (tmp_path / "de.po").write_bytes(b'msgid "A"\nmsgstr "a"')
    _pull(tmp_path, {"B": "b"})
    assert (tmp_path / "de.po").read_bytes() == b'msgid "A"\nmsgstr "a"\n\nmsgid "B"\nmsgstr "b"'


def test_a_missing_target_is_created_from_the_source_with_language_set(tmp_path):
    root = _case(tmp_path, "basic")
    _pull(root, {MENU_OPEN: "Ouvrir", "Save": "Enregistrer"}, locale="fr")
    text = (root / "fr.po").read_text(encoding="utf-8")
    assert '"Language: fr\\n"' in text and "Language: en" not in text
    # the rest of the header is the source's
    assert '"Language-Team: English\\n"' in text
    assert "Content-Type: text/plain; charset=UTF-8" in text
    assert _keys_in_file(root / "fr.po") == [
        BASEDIR, OUT_OF_MEMORY, MENU_OPEN, STATE_OPEN, LONG, "%d file", "Save", "Cancel",
    ]
    assert 'msgctxt "menu"\nmsgid "Open"\nmsgstr "Ouvrir"' in text
    assert 'msgid "Save"\nmsgstr "Enregistrer"' in text
    # untranslated entries get an empty msgstr, never the source's
    assert 'msgid "Cancel"\nmsgstr ""' in text
    assert "Out of Memory" not in text and "fuzzy" not in text
    # obsolete entries are not carried over, and the file ends cleanly
    assert "#~" not in text and text.endswith('msgstr ""\n') and not text.endswith("\n\n")
    assert "\n\n\n" not in text
    # the source is untouched
    assert (root / "en.po").read_bytes() == (PO_FIXTURES / "basic" / "en.po").read_bytes()


def test_a_target_is_created_from_a_pot_with_charset_and_language_fixed(tmp_path):
    root = _case(tmp_path, "pot")
    fmt = _fmt("languages/plugin-{locale}.po", "languages/plugin.pot")
    _pull(root, {"Settings": "Einstellungen", f"post type{SEP}Entry": "Beitrag"}, fmt=fmt)
    path = root / "languages" / "plugin-de.po"
    text = path.read_text(encoding="utf-8")
    assert "charset=UTF-8" in text and "charset=CHARSET" not in text
    assert '"Language: de\\n"' in text
    assert 'msgid "Settings"\nmsgstr "Einstellungen"' in text
    assert 'msgctxt "post type"\nmsgid "Entry"\nmsgstr "Beitrag"' in text
    assert '#. translators: %s is the user\'s name\n#: plugin.php:20\n#, php-format\n' in text
    assert 'msgid "Hello, %s"\nmsgstr ""' in text
    assert _parse(path).entries()[0].is_header
    # the POT itself is never written
    assert (root / "languages" / "plugin.pot").read_bytes() == (
        PO_FIXTURES / "pot" / "languages" / "plugin.pot"
    ).read_bytes()


def test_without_any_source_file_nothing_is_created_and_it_says_so(tmp_path, capsys):
    _pull(tmp_path, {"A": "a"}, locale="fr")
    assert not (tmp_path / "fr.po").exists()
    assert "no source file" in capsys.readouterr().err


def test_a_key_neither_file_has_is_reported_not_invented(tmp_path, capsys):
    root = _case(tmp_path, "basic")
    before = (root / "de.po").read_bytes()
    _pull(root, {"Not anywhere": "x"})
    assert (root / "de.po").read_bytes() == before
    assert "left 1 key(s) unwritten" in capsys.readouterr().err


# --- round trip --------------------------------------------------------------------------


def test_round_trip_pull_then_push_keys_are_stable(tmp_path):
    root = _case(tmp_path, "basic")
    expected = _expected("basic")
    # a fresh locale made from the source: every key translated
    _pull(root, {k: f"T:{text}" for k, text in expected}, locale="fr")
    fr = [[e.key, e.source_text] for e in _fmt().scan_source(root, "fr").entries]
    # a PO file's msgid is its source text: pushing fr.po would send the same keys
    assert [k for k, _ in fr] == [k for k, _ in expected]
    assert [t for _, t in fr] == [t for _, t in expected]
    # and the existing de file: pulling everything leaves one entry per key, same order
    # as the source, plus its own extra key
    _pull(root, {k: f"T:{text}" for k, text in expected})
    de_keys = _keys_in_file(root / "de.po")
    assert len(de_keys) == len(set(de_keys))
    assert [k for k in de_keys if k != "Only German"] == [k for k, _ in expected]
    again = (root / "de.po").read_bytes()
    _pull(root, {k: f"T:{text}" for k, text in expected})
    assert (root / "de.po").read_bytes() == again


# --- CRLF and BOM ---------------------------------------------------------------------------


def test_a_rewrite_keeps_crlf_and_the_bom(tmp_path):
    root = _case(tmp_path, "crlf")
    before = (root / "de.po").read_bytes()
    assert before.startswith(b"\xef\xbb\xbf") and before.count(b"\r\n") == before.count(b"\n")
    _pull(root, {STATE_OPEN: "Offen", LONG: "Neu", OUT_OF_MEMORY: "Speicher!\n"})
    after = (root / "de.po").read_bytes()
    assert after != before
    assert after.startswith(b"\xef\xbb\xbf") and not after.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
    assert after.count(b"\r\n") == after.count(b"\n")
    assert b'msgid "Open"\r\nmsgstr "Offen"\r\n' in after


def test_untouched_crlf_file_is_byte_identical(tmp_path):
    root = _case(tmp_path, "crlf")
    before = (root / "de.po").read_bytes()
    _pull(root, {MENU_OPEN: "Öffnen"})
    assert (root / "de.po").read_bytes() == before


def test_a_file_created_from_a_crlf_bom_source_is_crlf_with_a_bom(tmp_path):
    root = _case(tmp_path, "crlf")
    _pull(root, {"Save": "Enregistrer"}, locale="fr")
    data = (root / "fr.po").read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    assert data.count(b"\r\n") == data.count(b"\n") > 10
    assert data.endswith(b"\r\n")


def test_a_crlf_msgid_gives_the_same_keys_as_the_lf_one(tmp_path):
    lf = [e.key for e in _fmt().scan_source(_case(tmp_path, "basic"), "de").entries]
    crlf = [e.key for e in _fmt().scan_source(_case(tmp_path, "crlf"), "de").entries]
    assert lf == crlf and LONG in lf


# --- refused input ---------------------------------------------------------------------------


def _write_charset(path: Path, charset: str) -> None:
    path.write_text(
        f'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset={charset}\\n"\n\n'
        'msgid "A"\nmsgstr ""\n',
        encoding="utf-8",
    )


@pytest.mark.parametrize("charset", ["ISO-8859-2", "windows-1250", "koi8-r"])
def test_a_non_utf8_charset_is_refused_and_names_msgconv(tmp_path, charset):
    _write_charset(tmp_path / "en.po", charset)
    with pytest.raises(ConfigError, match="msgconv"):
        _fmt().scan_source(tmp_path, "en")
    (tmp_path / "de.po").write_bytes((tmp_path / "en.po").read_bytes())
    _write_charset(tmp_path / "en.po", "UTF-8")
    with pytest.raises(ConfigError, match="msgconv"):
        _pull(tmp_path, {"A": "a"})


@pytest.mark.parametrize("charset", ["UTF-8", "utf-8", "UTF8", "CHARSET"])
def test_utf8_spellings_and_the_pot_placeholder_are_accepted(tmp_path, charset):
    _write_charset(tmp_path / "en.po", charset)
    assert [e.key for e in _fmt().scan_source(tmp_path, "en").entries] == ["A"]


def test_bytes_that_are_not_utf8_are_refused_and_name_msgconv(tmp_path):
    (tmp_path / "en.po").write_bytes(
        b'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        b'msgid "caf\xe9"\nmsgstr ""\n'
    )
    with pytest.raises(ConfigError, match="msgconv"):
        _fmt().scan_source(tmp_path, "en")


def test_a_duplicate_entry_is_refused(tmp_path):
    (tmp_path / "en.po").write_text(
        'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n\nmsgid "A"\nmsgstr ""\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="duplicate"):
        _fmt().scan_source(tmp_path, "en")


def test_a_duplicate_hidden_by_different_line_wrapping_is_refused(tmp_path):
    (tmp_path / "en.po").write_text(
        'msgid "Hello world"\nmsgstr ""\n\nmsgid ""\n"Hello "\n"world"\nmsgstr ""\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="duplicate"):
        _fmt().scan_source(tmp_path, "en")


def test_the_same_msgid_under_different_contexts_is_not_a_duplicate(tmp_path):
    root = _case(tmp_path, "basic")
    keys = [e.key for e in _fmt().scan_source(root, "en").entries]
    assert len(keys) == len(set(keys)) and MENU_OPEN in keys and STATE_OPEN in keys


def test_a_target_with_a_duplicate_is_not_touched_by_pull(tmp_path):
    root = _case(tmp_path, "basic")
    dup = root / "de.po"
    dup.write_bytes(dup.read_bytes() + b'\nmsgid "Only German"\nmsgstr "Nochmal"\n')
    before = dup.read_bytes()
    with pytest.raises(ConfigError, match="duplicate"):
        _pull(root, {"Save": "Speichern"})
    assert dup.read_bytes() == before


def test_a_malformed_file_names_file_and_line(tmp_path):
    (tmp_path / "en.po").write_text('msgid "A"\nmsgstr ""\n\nthis is not po\n', encoding="utf-8")
    with pytest.raises(ConfigError, match=r"en\.po:4"):
        _fmt().scan_source(tmp_path, "en")


# --- config ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    ["en.po", "locale/de.po", "{locale}.json", "{locale}.pot", "{locale}/*.po", "*/{locale}.po",
     "../{locale}.po", "a/../{locale}.po", "/abs/{locale}.po", "a\\{locale}.po", ""],
)
def test_bad_path_patterns_are_refused(pattern):
    with pytest.raises(ConfigError):
        _po().validate_pattern(pattern)
    with pytest.raises(ConfigError):
        get_format("po", pattern, "en")


@pytest.mark.parametrize(
    "pattern",
    ["{locale}.po", "locale/{locale}/LC_MESSAGES/django.po", "languages/plugin-{locale}.po"],
)
def test_good_path_patterns_are_accepted(pattern):
    assert _po().validate_pattern(pattern) == pattern


def test_the_default_path_is_locale_dot_po(tmp_path):
    (tmp_path / "en.po").write_text('msgid "A"\nmsgstr ""\n', encoding="utf-8")
    fmt = get_format("po", None, "en")
    assert fmt.path_for_locale(tmp_path, "de") == tmp_path / "de.po"
    assert [e.key for e in fmt.scan_source(tmp_path, "en").entries] == ["A"]


@pytest.mark.parametrize(
    "source_path",
    ["", "/abs/plugin.pot", "../plugin.pot", "a/../plugin.pot", "plugin.json", "plugin",
     "lang/*.pot", "lang/{locale}.pot", "a\\plugin.pot"],
)
def test_bad_source_paths_are_refused(source_path):
    with pytest.raises(ConfigError):
        get_format("po", "{locale}.po", "en", source_path)


@pytest.mark.parametrize("name", ["json", "docusaurus-code-json"])
def test_source_path_is_refused_for_other_formats(name):
    with pytest.raises(ConfigError, match="source_path is only used by format 'po'"):
        get_format(name, None, "en", "languages/plugin.pot")


def test_po_is_a_known_format_and_listed_in_the_unknown_format_error():
    with pytest.raises(ConfigError, match="docusaurus-code-json, json, po"):
        get_format("yaml")


@pytest.mark.parametrize("locale", ["../x", "a/b", "d*", "{locale}", "..", ".hidden", ""])
def test_a_locale_that_is_not_a_plain_name_is_refused(tmp_path, locale):
    with pytest.raises(ConfigError):
        _fmt().path_for_locale(tmp_path, locale)


def test_toml_source_path_is_read_and_type_checked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = Namespace(api_key="k", project="p", base_url=None, dir=None, source_locale=None,
                     locale=None)
    (tmp_path / "taia-strings.toml").write_text(
        'format = "po"\npath = "languages/plugin-{locale}.po"\n'
        'source_path = "languages/plugin.pot"\n', encoding="utf-8")
    cfg = resolve_config(args, {})
    assert cfg.format == "po" and cfg.source_path == "languages/plugin.pot"
    (tmp_path / "taia-strings.toml").write_text("source_path = 5\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="source_path"):
        resolve_config(args, {})
    (tmp_path / "taia-strings.toml").write_text('format = "po"\n', encoding="utf-8")
    assert resolve_config(args, {}).source_path is None


# --- the CLI end to end --------------------------------------------------------------------------


def test_push_sends_the_expected_keys_with_context(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "basic")
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "po", "--json"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    assert "plural" not in result.stderr
    assert _server_keys(fake_taia) == sorted(k for k, _ in _expected("basic"))
    segments = fake_taia.state.projects[PROJECT_ID].segments
    assert segments[MENU_OPEN].source_text == "Open"
    assert segments[MENU_OPEN].context == "msgctxt: menu\nTranslators: the verb, as on a button."
    assert segments[LONG].source_text == LONG
    assert segments["Save"].context is None


def test_pushing_twice_creates_nothing_new(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "basic")
    fake_taia.add_job(PROJECT_ID, "de")
    env = _env(base_env, root)
    assert run_cli(["push", "--format", "po", "--json"], env).exit_code == 0
    second = run_cli(["push", "--format", "po", "--json"], env)
    assert second.exit_code == 0, second.stderr
    assert second.json()["created"] == 0


def test_cli_pull_updates_the_target_and_preview_leaves_a_fuzzy_entry_alone(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "basic")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "po", "--json"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, OUT_OF_MEMORY, "de", "Fehler: Speicher erschöpft.\n",
                              status="draft")
    fake_taia.set_translation(PROJECT_ID, "Save", "de", "Speichern", status="draft")

    before = (root / "de.po").read_text(encoding="utf-8")
    preview = run_cli(["pull", "--format", "po", "--locale", "de", "--preview", "--json"], env)
    assert preview.exit_code == 0, preview.stderr
    after = (root / "de.po").read_text(encoding="utf-8")
    # the draft reaches a plain entry, the fuzzy entry is exactly as it was
    assert 'msgid "Save"\nmsgstr "Speichern"' in after
    assert _block_with(after, 'msgid "Error: Out of') == _block_with(before, 'msgid "Error: Out of')
    assert "#, fuzzy" in after
    assert "--preview left 1 fuzzy entry" in preview.stderr

    # approve it: a plain pull overwrites the fuzzy entry and drops flag and `#|`
    fake_taia.approve(PROJECT_ID, OUT_OF_MEMORY, "de")
    plain = run_cli(["pull", "--format", "po", "--locale", "de", "--full", "--json"], env)
    assert plain.exit_code == 0, plain.stderr
    final = (root / "de.po").read_text(encoding="utf-8")
    block = _block_with(final, 'msgid "Error: Out of')
    assert 'msgstr "Fehler: Speicher erschöpft.\\n"' in block
    assert "fuzzy" not in block and "#|" not in block


def test_cli_plain_pull_never_writes_a_draft(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "basic")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "po"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "Save", "de", "Entwurf", status="draft")
    before = (root / "de.po").read_bytes()
    assert run_cli(["pull", "--format", "po", "--locale", "de"], env).exit_code == 0
    assert (root / "de.po").read_bytes() == before


def test_cli_pull_creates_a_missing_locale_file_from_the_source(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "basic")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "fr")
    assert run_cli(["push", "--format", "po"], env).exit_code == 0
    for key, text in [(MENU_OPEN, "Ouvrir"), (LONG, "Texte\nlong")]:
        fake_taia.set_translation(PROJECT_ID, key, "fr", text, status="approved")
    result = run_cli(["pull", "--format", "po", "--locale", "fr"], env)
    assert result.exit_code == 0, result.stderr
    fr = {e.key: e.msgstr for e in _parse(root / "fr.po").entries() if not e.is_header}
    assert fr[MENU_OPEN] == "Ouvrir" and fr[LONG] == "Texte\nlong" and fr["Save"] == ""


def test_cli_with_a_pot_source_from_toml(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "pot")
    (tmp_path / "taia-strings.toml").write_text(
        'format = "po"\npath = "languages/plugin-{locale}.po"\n'
        'source_path = "languages/plugin.pot"\n', encoding="utf-8")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    push = run_cli(["push", "--json"], env, cwd=tmp_path)
    assert push.exit_code == 0, push.stderr
    assert _server_keys(fake_taia) == sorted(k for k, _ in _expected("pot"))
    fake_taia.set_translation(PROJECT_ID, "Settings", "de", "Einstellungen", status="approved")
    pull = run_cli(["pull", "--locale", "de"], env, cwd=tmp_path)
    assert pull.exit_code == 0, pull.stderr
    text = (root / "languages" / "plugin-de.po").read_text(encoding="utf-8")
    assert '"Language: de\\n"' in text and "charset=UTF-8" in text
    assert 'msgid "Settings"\nmsgstr "Einstellungen"' in text


def test_cli_a_non_utf8_source_fails_push_and_names_msgconv(tmp_path, base_env, run_cli, fake_taia):
    _write_charset(tmp_path / "en.po", "ISO-8859-1")
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "po"], _env(base_env, tmp_path))
    assert result.exit_code != 0
    assert "msgconv" in result.stderr
    assert _server_keys(fake_taia) == []


def test_cli_source_path_with_the_json_format_is_an_error(tmp_path, base_env, run_cli, fake_taia):
    (tmp_path / "taia-strings.toml").write_text(
        'format = "json"\nsource_path = "x.pot"\n', encoding="utf-8")
    result = run_cli(["push"], _env(base_env, tmp_path), cwd=tmp_path)
    assert result.exit_code != 0
    assert "source_path is only used by format 'po'" in result.stderr


def test_creating_a_target_from_a_source_with_a_fuzzy_entry_and_translating_it_in_one_pull(
    tmp_path,
):
    """Bug found in review: the new entry keeps the source entry's stale `msgstr_at`, so
    when the fuzzy line is dropped the old msgstr is kept and a second one is added."""
    (tmp_path / "en.po").write_text('#, fuzzy\nmsgid "A"\nmsgstr "old"\n', encoding="utf-8")
    _pull(tmp_path, {"A": "Ah"}, locale="de")
    assert (tmp_path / "de.po").read_text(encoding="utf-8") == 'msgid "A"\nmsgstr "Ah"\n'


# --- cold-review regressions --------------------------------------------------


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def test_pull_puts_back_the_msgid_newline_the_server_stripped(tmp_path):
    # Taia strips source text on push, so the translation of "Usage: x\n" comes
    # back as "Verwendung: x"; msgfmt refuses msgid/msgstr that disagree on "\n".
    _write(tmp_path / "en.po", 'msgid "Usage: x\\n"\nmsgstr ""\n\nmsgid "Name: "\nmsgstr ""\n')
    _write(tmp_path / "de.po", 'msgid "Usage: x\\n"\nmsgstr ""\n')
    fmt = get_format("po", "{locale}.po", "en")
    fmt.write_translations(tmp_path, "de", {"Usage: x\n": "Verwendung: x", "Name: ": "Ime:"})
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert 'msgstr "Verwendung: x\\n"' in text
    assert 'msgstr "Ime: "' in text


def test_blocktrans_style_msgid_keeps_its_leading_and_trailing_whitespace(tmp_path):
    _write(tmp_path / "de.po", 'msgid ""\n"\\n"\n"    Hello\\n"\n"  "\nmsgstr ""\n')
    fmt = get_format("po", "{locale}.po", "en")
    fmt.write_translations(tmp_path, "de", {"\n    Hello\n  ": "Hallo"})
    po = _po().load(tmp_path / "de.po")
    (entry,) = po.entries()
    assert entry.msgstr == "\n    Hallo\n  "


def test_a_translation_that_brings_its_own_edges_is_left_as_it_is(tmp_path):
    _write(tmp_path / "de.po", 'msgid "a\\n"\nmsgstr ""\n')
    get_format("po", "{locale}.po", "en").write_translations(tmp_path, "de", {"a\n": "b\n"})
    assert 'msgstr "b\\n"' in (tmp_path / "de.po").read_text(encoding="utf-8")


def test_octal_and_hex_escapes_are_utf8_bytes(tmp_path):
    _write(
        tmp_path / "en.po",
        'msgid "caf\\303\\251"\nmsgstr ""\n\nmsgid "na\\xc3\\xafve"\nmsgstr ""\n',
    )
    fmt = get_format("po", "{locale}.po", "en")
    keys = [e.key for e in fmt.scan_source(tmp_path, "en").entries]
    assert keys == ["café", "naïve"]


@pytest.mark.parametrize(
    "literal", ['"\\x110000"', '"\\000"', '"\\303"', '"\\xff\\xfe"', '"\\q"']
)
def test_bad_escapes_are_a_config_error_naming_the_line(tmp_path, literal):
    _write(tmp_path / "en.po", f'msgid "ok"\nmsgstr ""\n\nmsgid {literal}\nmsgstr ""\n')
    with pytest.raises(ConfigError, match=r"en\.po:4"):
        get_format("po", "{locale}.po", "en").scan_source(tmp_path, "en")


def test_every_control_character_survives_a_write_and_read(tmp_path):
    controls = "".join(chr(c) for c in list(range(1, 0x20)) + [0x7F])
    _write(tmp_path / "de.po", 'msgid "x"\nmsgstr ""\n')
    get_format("po", "{locale}.po", "en").write_translations(tmp_path, "de", {"x": "a" + controls})
    (entry,) = _po().load(tmp_path / "de.po").entries()
    assert entry.msgstr == "a" + controls


def test_a_mixed_line_ending_file_keeps_every_untouched_line_as_it_was(tmp_path):
    original = 'msgid "a"\nmsgstr ""\r\n\nmsgid "b"\nmsgstr ""\n\nmsgid "c"\nmsgstr ""\n'
    _write(tmp_path / "de.po", original)
    get_format("po", "{locale}.po", "en").write_translations(tmp_path, "de", {"b": "B"})
    assert (tmp_path / "de.po").read_bytes() == original.replace(
        'msgid "b"\nmsgstr ""', 'msgid "b"\nmsgstr "B"'
    ).encode()


def test_pulling_the_source_locale_never_writes_into_the_pot(tmp_path, capsys):
    pot = _write(tmp_path / "t.pot", 'msgid "one"\nmsgstr ""\n')
    fmt = get_format("po", "{locale}.po", "en", "t.pot")
    fmt.write_translations(tmp_path, "en", {"one": "one"})
    assert pot.read_text(encoding="utf-8") == 'msgid "one"\nmsgstr ""\n'
    assert "source locale" in capsys.readouterr().err


def test_an_empty_target_file_is_created_from_the_source(tmp_path):
    _write(tmp_path / "en.po", 'msgid ""\nmsgstr ""\n"Language: en\\n"\n\nmsgid "a"\nmsgstr ""\n')
    _write(tmp_path / "de.po", "")
    get_format("po", "{locale}.po", "en").write_translations(tmp_path, "de", {"a": "A"})
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert '"Language: de\\n"' in text and 'msgstr "A"' in text


def test_msgid_plural_after_msgstr_is_refused(tmp_path):
    _write(tmp_path / "en.po", 'msgid "a"\nmsgstr ""\nmsgid_plural "as"\n')
    with pytest.raises(ConfigError, match="msgid_plural after msgstr"):
        get_format("po", "{locale}.po", "en").scan_source(tmp_path, "en")


def test_new_entry_from_a_crlf_source_follows_the_lf_target(tmp_path):
    _write(tmp_path / "en.po", 'msgid "a"\r\nmsgstr ""\r\n\r\nmsgid "b"\r\nmsgstr ""\r\n')
    _write(tmp_path / "de.po", 'msgid "a"\nmsgstr "A"\n')
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"b": "B"}, source_locale="en"
    )
    assert b"\r" not in (tmp_path / "de.po").read_bytes()


# --- cold-review round 2 regressions --------------------------------------------


@pytest.mark.parametrize(
    ("msgid", "translation", "written"),
    [
        ("Hello\n", "Hallo ", "Hallo \n"),
        ("Hello\n", "\nHallo", "Hallo\n"),
        ("Hello", "Hallo\n", "Hallo"),
        ("\nHello", "Hallo\n", "\nHallo"),
        ("  Hello  ", "Hallo", "  Hallo  "),
        ("Hello ", "\tHallo", "\tHallo "),
    ],
)
def test_newline_edges_always_follow_the_msgid(tmp_path, msgid, translation, written):
    po = _po()
    _write(tmp_path / "de.po", f'msgid "{po._escape(msgid)}"\nmsgstr ""\n')
    get_format("po", "{locale}.po", "en").write_translations(tmp_path, "de", {msgid: translation})
    (entry,) = po.load(tmp_path / "de.po").entries()
    assert entry.msgstr == written


def test_a_second_identical_pull_writes_nothing(tmp_path):
    _write(tmp_path / "en.po", 'msgid "a\\n"\nmsgstr ""\n\nmsgid "b "\nmsgstr ""\n')
    _write(tmp_path / "de.po", 'msgid "a\\n"\nmsgstr ""\n')
    fmt = get_format("po", "{locale}.po", "en")
    translations = {"a\n": "A", "b ": "B"}
    fmt.write_translations(tmp_path, "de", translations, source_locale="en")
    first = (tmp_path / "de.po").read_bytes()
    os.utime(tmp_path / "de.po", (1, 1))
    fmt.write_translations(tmp_path, "de", translations, source_locale="en")
    assert (tmp_path / "de.po").read_bytes() == first
    assert (tmp_path / "de.po").stat().st_mtime == 1
    assert 'msgstr "B "' in first.decode()


def test_inserting_a_key_replaces_its_obsolete_entry(tmp_path):
    _write(tmp_path / "en.po", 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n')
    _write(
        tmp_path / "de.po",
        'msgid "A"\nmsgstr "a"\n\n#~ msgid "B"\n#~ msgstr "b-old"\n\n#~ msgid "C"\n#~ msgstr "c"\n',
    )
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"B": "b"}, source_locale="en"
    )
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert "b-old" not in text
    assert 'msgid "B"\nmsgstr "b"' in text
    assert '#~ msgid "C"\n#~ msgstr "c"' in text
    assert [e.key for e in _po().load(tmp_path / "de.po").entries()] == ["A", "B"]


def test_reviving_an_obsolete_entry_takes_its_comment_and_flags_with_it(tmp_path):
    # Hand-edited: an obsolete entry in the middle, with its own comment and fuzzy flag.
    _write(tmp_path / "en.po", 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n\n'
           'msgid "D"\nmsgstr ""\n')
    _write(
        tmp_path / "de.po",
        'msgid "A"\nmsgstr "a"\n\n# old note\n#, fuzzy\n#~ msgid "B"\n#~ msgstr "b-old"\n\n'
        'msgid "D"\nmsgstr "d"\n',
    )
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"B": "b"}, source_locale="en"
    )
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert "old note" not in text and "fuzzy" not in text and "b-old" not in text
    entries = _po().load(tmp_path / "de.po").entries()
    assert [e.key for e in entries] == ["A", "B", "D"]
    assert not any(e.fuzzy for e in entries)


def test_obsolete_entries_with_no_blank_line_between_are_removed_one_at_a_time(tmp_path):
    _write(tmp_path / "en.po", 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n')
    _write(
        tmp_path / "de.po",
        'msgid "A"\nmsgstr "a"\n\n#~ msgid "B"\n#~ msgstr "b-old"\n'
        '#~ msgctxt "x"\n#~ msgid "C"\n#~ msgstr "c"\n',
    )
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"B": "b"}, source_locale="en"
    )
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert "b-old" not in text
    assert '#~ msgctxt "x"\n#~ msgid "C"\n#~ msgstr "c"\n' in text


def test_reviving_an_obsolete_entry_leaves_its_neighbours_byte_identical(tmp_path):
    _write(tmp_path / "en.po", 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n')
    above = (
        '# orphan note\r\n\r\n'
        'msgid "A"\r\nmsgstr "a"\r\n'
        '#~| msgid "Y-prev"\r\n#~ msgid "Y"\r\n#~ msgstr "y"\r\n'
        '#~ msgid "%d P"\r\n#~ msgid_plural "%d Ps"\r\n#~ msgstr[0] "p"\r\n#~ msgstr[1] "ps"\r\n'
        '#~ # q note\r\n#~ msgctxt\t"q"\r\n#~ msgid "Q"\r\n#~ msgstr "q"\r\n'
    )
    below = '#~ # z note\r\n#~ msgctxt\t"z"\r\n#~ msgid "Z"\r\n#~ msgstr "z"\r\n'
    # B follows Q's msgstr directly, with a tab after msgid: the split must still happen.
    _write(tmp_path / "de.po", above + '#~ msgid\t"B"\r\n#~ msgstr "b-old"\r\n' + below)
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"B": "b"}, source_locale="en"
    )
    text = (tmp_path / "de.po").read_bytes().decode("utf-8")
    first, rest = above.split('#~| msgid "Y-prev"', 1)
    assert text == (
        first + '\r\nmsgid "B"\r\nmsgstr "b"\r\n' + '#~| msgid "Y-prev"' + rest + below
    )


def test_an_obsolete_entry_glued_to_the_next_entry_lends_it_no_flags(tmp_path):
    _write(tmp_path / "en.po", 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n')
    _write(
        tmp_path / "de.po",
        '#, fuzzy\n#~ msgid "B"\n#~ msgstr "b-old"\nmsgid "A"\nmsgstr "a"\n',
    )
    entries = _po().load(tmp_path / "de.po").entries()
    assert [(e.key, e.fuzzy) for e in entries] == [("A", False)]
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"B": "b"}, source_locale="en"
    )
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert "b-old" not in text and "fuzzy" not in text
    assert [e.key for e in _po().load(tmp_path / "de.po").entries()] == ["A", "B"]


def test_a_created_target_leaves_the_source_obsolete_comments_behind(tmp_path):
    _write(
        tmp_path / "en.po",
        'msgid "A"\nmsgstr ""\n\n# gone\n#, fuzzy\n#~ msgid "Z"\n#~ msgstr ""\n',
    )
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"A": "a"}, source_locale="en"
    )
    text = (tmp_path / "de.po").read_text(encoding="utf-8")
    assert "gone" not in text and "fuzzy" not in text and "#~" not in text


def test_a_created_target_does_not_inherit_the_source_plural_translations(tmp_path):
    _write(
        tmp_path / "en.po",
        'msgid ""\nmsgstr "Language: en\\n"\n\nmsgid "a"\nmsgstr "a"\n\n'
        'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] "%d file"\nmsgstr[1] "%d files"\n',
    )
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "pl", {"a": "A"}, source_locale="en"
    )
    entries = _po().load(tmp_path / "pl.po").entries()
    plural = next(e for e in entries if e.is_plural)
    # Polish has three gettext forms, so the copy gets three empty ones, not the source's two.
    assert plural.msgstr_plural == {0: "", 1: "", 2: ""}


def test_a_target_with_only_a_comment_is_created_from_the_source(tmp_path):
    _write(
        tmp_path / "en.po",
        'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "a"\nmsgstr ""\n',
    )
    _write(tmp_path / "de.po", "# German\n")
    get_format("po", "{locale}.po", "en").write_translations(
        tmp_path, "de", {"a": "Ä"}, source_locale="en"
    )
    entries = _po().load(tmp_path / "de.po").entries()
    assert entries[0].is_header and "charset=UTF-8" in (entries[0].msgstr or "")


def test_a_utf8_character_split_across_continuation_lines_is_read(tmp_path):
    _write(tmp_path / "en.po", 'msgid ""\n"caf\\303"\n"\\251"\nmsgstr ""\n')
    entries = get_format("po", "{locale}.po", "en").scan_source(tmp_path, "en").entries
    assert [e.key for e in entries] == ["café"]


@pytest.mark.skipif(shutil.which("msgfmt") is None, reason="gettext's msgfmt is not installed")
def test_msgfmt_accepts_every_file_pull_writes(tmp_path):
    # String checks pass on files msgfmt refuses (both round-2 review defects did),
    # so where gettext is installed, compile what pull wrote.
    root = _case(tmp_path, "basic")
    fmt = get_format("po", "{locale}.po", "en")
    source = fmt.scan_source(root, "en").entries
    translations = {e.key: "Ü " + e.source_text.strip() + " " for e in source}
    for locale in ("de", "fr"):
        fmt.write_translations(root, locale, translations, source_locale="en")
        result = subprocess.run(
            ["msgfmt", "--check-format", "-o", os.devnull, str(root / f"{locale}.po")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr


POT_WITH_PLACEHOLDERS = (
    '# SOME DESCRIPTIVE TITLE.\n#, fuzzy\nmsgid ""\nmsgstr ""\n'
    '"Project-Id-Version: PACKAGE VERSION\\n"\n"Language-Team: LANGUAGE <LL@li.org>\\n"\n'
    '"MIME-Version: 1.0\\n"\n"Content-Type: text/plain; charset=CHARSET\\n"\n'
    '"Content-Transfer-Encoding: 8bit\\n"\n'
    '"Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;\\n"\n\n'
    'msgid "Open"\nmsgstr ""\n'
)


def _create_from_pot(tmp_path: Path, locale: str = "de") -> Path:
    _write(tmp_path / "messages.pot", POT_WITH_PLACEHOLDERS)
    get_format("po", "{locale}.po", "en", "messages.pot").write_translations(
        tmp_path, locale, {"Open": "Öffnen"}, source_locale="en"
    )
    return tmp_path / f"{locale}.po"


def test_a_target_created_from_a_pot_gets_the_languages_real_plural_forms(tmp_path):
    text = _create_from_pot(tmp_path).read_text(encoding="utf-8")
    assert "INTEGER" not in text and "EXPRESSION" not in text
    assert '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"' in text
    assert "charset=UTF-8" in text and "Language: de" in text
    assert "fuzzy" not in text


def test_an_existing_targets_plural_forms_header_is_not_touched(tmp_path):
    _write(tmp_path / "messages.pot", POT_WITH_PLACEHOLDERS)
    real = "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : 1);"
    _write(
        tmp_path / "ru.po",
        'msgid ""\nmsgstr ""\n"Language: ru\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
        f'"Plural-Forms: {real}\\n"\n\nmsgid "Open"\nmsgstr ""\n',
    )
    get_format("po", "{locale}.po", "en", "messages.pot").write_translations(
        tmp_path, "ru", {"Open": "Открыть"}, source_locale="en"
    )
    assert f"Plural-Forms: {real}" in (tmp_path / "ru.po").read_text(encoding="utf-8")


def test_a_real_plural_forms_rule_in_the_source_survives_creation(tmp_path):
    rule = "nplurals=2; plural=(n != 1);"
    _write(
        tmp_path / "messages.pot",
        POT_WITH_PLACEHOLDERS.replace("nplurals=INTEGER; plural=EXPRESSION;", rule),
    )
    get_format("po", "{locale}.po", "en", "messages.pot").write_translations(
        tmp_path, "de", {"Open": "Öffnen"}, source_locale="en"
    )
    assert f"Plural-Forms: {rule}" in (tmp_path / "de.po").read_text(encoding="utf-8")


def test_a_leading_space_placeholder_plural_forms_field_is_dropped(tmp_path):
    _write(
        tmp_path / "messages.pot",
        POT_WITH_PLACEHOLDERS.replace('"Plural-Forms', '" Plural-Forms'),
    )
    get_format("po", "{locale}.po", "en", "messages.pot").write_translations(
        tmp_path, "de", {"Open": "Öffnen"}, source_locale="en"
    )
    assert "EXPRESSION" not in (tmp_path / "de.po").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("msgfmt") is None, reason="gettext's msgfmt is not installed")
def test_a_target_created_from_a_pot_loads_in_pythons_gettext(tmp_path):
    import gettext

    po = _create_from_pot(tmp_path)
    mo = tmp_path / "de.mo"
    result = subprocess.run(["msgfmt", "-o", str(mo), str(po)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    with open(mo, "rb") as f:
        assert gettext.GNUTranslations(f).gettext("Open") == "Öffnen"
