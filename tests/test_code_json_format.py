"""`docusaurus-code-json` format: both read (push) and write (pull) sides."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from taia_strings.errors import ConfigError
from taia_strings.formats import code_json


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def _write_raw(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_read_source_entries_handles_both_value_shapes(tmp_path):
    _write(
        tmp_path / "i18n" / "en" / "code.json",
        {
            "with.object": {"message": "Hello", "description": "greeting"},
            "with.bare.string": "Just text",
        },
    )
    entries = {e.key: e for e in code_json.read_source_entries(tmp_path, "en")}
    assert entries["with.object"].source_text == "Hello"
    assert entries["with.object"].context == "greeting"
    assert entries["with.bare.string"].source_text == "Just text"
    assert entries["with.bare.string"].context is None


def test_read_source_entries_skips_at_at_metadata_keys(tmp_path):
    _write(
        tmp_path / "i18n" / "en" / "code.json",
        {
            "@@last-update": "2026-01-01",
            "real.key": {"message": "Hi"},
        },
    )
    entries = code_json.read_source_entries(tmp_path, "en")
    assert [e.key for e in entries] == ["real.key"]


def test_read_source_entries_skips_empty_messages(tmp_path):
    _write(
        tmp_path / "i18n" / "en" / "code.json",
        {
            "empty.object": {"message": ""},
            "empty.bare": "",
            "missing.message": {"description": "no message field at all"},
            "real.key": {"message": "Hi"},
        },
    )
    entries = code_json.read_source_entries(tmp_path, "en")
    assert [e.key for e in entries] == ["real.key"]


def test_read_source_entries_skips_whitespace_only_messages(tmp_path):
    """The real server does `(entry.get('source_text') or '').strip()`, so a
    whitespace-only message is sent for nothing and then skipped
    server-side, costing an exit 3 for nothing. Skip it client-side too."""
    _write(
        tmp_path / "i18n" / "en" / "code.json",
        {
            "whitespace.object": {"message": "   "},
            "whitespace.bare": "\t\n",
            "real.key": {"message": "Hi"},
        },
    )
    entries = code_json.read_source_entries(tmp_path, "en")
    assert [e.key for e in entries] == ["real.key"]


def test_write_translations_preserves_description_and_sibling_fields(tmp_path):
    _write(
        tmp_path / "i18n" / "sl" / "code.json",
        {
            "homepage.title": {
                "message": "old",
                "description": "Hero heading",
                "max_length": 160,
            }
        },
    )
    code_json.write_translations(tmp_path, "sl", {"homepage.title": "Prevedi karkoli"})
    raw = json.loads((tmp_path / "i18n" / "sl" / "code.json").read_text(encoding="utf-8"))
    assert raw["homepage.title"] == {
        "message": "Prevedi karkoli",
        "description": "Hero heading",
        "max_length": 160,
    }


def test_write_translations_output_shape(tmp_path):
    """indent=2, ensure_ascii=False, sort_keys=True, trailing newline."""
    _write(tmp_path / "i18n" / "sl" / "code.json", {})
    code_json.write_translations(
        tmp_path,
        "sl",
        {"zzz.last": "Konec", "aaa.first": "Začetek"},
    )
    raw_text = (tmp_path / "i18n" / "sl" / "code.json").read_text(encoding="utf-8")

    assert raw_text.endswith("\n")
    assert not raw_text.endswith("\n\n")
    # non-ASCII survives unescaped: ensure_ascii=False, not ž / č
    assert "Začetek" in raw_text
    assert "\\u" not in raw_text
    # sort_keys=True: aaa.first must be serialised before zzz.last
    assert raw_text.index('"aaa.first"') < raw_text.index('"zzz.last"')
    # indent=2
    assert '\n  "aaa.first"' in raw_text
    # round-trips to the same structure regardless of formatting checks above
    assert json.loads(raw_text) == {
        "aaa.first": {"message": "Začetek"},
        "zzz.last": {"message": "Konec"},
    }


def test_write_translations_is_atomic_on_failure(tmp_path, monkeypatch):
    """A write that blows up partway must never leave the real file truncated."""
    path = tmp_path / "i18n" / "sl" / "code.json"
    original = {"homepage.title": {"message": "Prevedi karkoli", "description": "Hero heading"}}
    _write(path, original)
    original_bytes = path.read_bytes()

    def _boom(*a, **kw):
        raise RuntimeError("disk exploded")

    monkeypatch.setattr(code_json.json, "dump", _boom)

    with pytest.raises(RuntimeError):
        code_json.write_translations(tmp_path, "sl", {"homepage.title": "new value"})

    assert path.read_bytes() == original_bytes


def test_write_translations_skips_an_empty_or_non_string_value(tmp_path, capsys):
    """Not reachable today through either server write path (`export`,
    delta or full, only ever emits a key when it found a real translation
    value), but cheap insurance: never let a blank value overwrite a live
    production string if that ever changes."""
    _write(
        tmp_path / "i18n" / "sl" / "code.json",
        {"homepage.title": {"message": "old value"}},
    )
    code_json.write_translations(
        tmp_path,
        "sl",
        {"homepage.title": "", "other.key": "Fine"},
    )
    raw = json.loads((tmp_path / "i18n" / "sl" / "code.json").read_text(encoding="utf-8"))
    # the empty value must not have blanked the existing translation
    assert raw["homepage.title"]["message"] == "old value"
    assert raw["other.key"]["message"] == "Fine"
    assert "skipped" in capsys.readouterr().err.lower()


def test_write_translations_atomic_via_os_replace_failure(tmp_path, monkeypatch):
    """Same guarantee, forced at the `os.replace` step instead of `json.dump`."""
    path = tmp_path / "i18n" / "sl" / "code.json"
    original = {"homepage.title": {"message": "Prevedi karkoli"}}
    _write(path, original)
    original_bytes = path.read_bytes()

    def _boom(*a, **kw):
        raise OSError("replace failed")

    monkeypatch.setattr(code_json.os, "replace", _boom)

    with pytest.raises(OSError):
        code_json.write_translations(tmp_path, "sl", {"homepage.title": "new value"})

    assert path.read_bytes() == original_bytes


# -- invalid JSON, non-dict top level, and non-string message/value shapes --
# (C3: parse errors on the customer's own file must name the path, not
# crash with an AttributeError and "this is a bug" for every one of them)


def test_invalid_json_raises_config_error_naming_the_path(tmp_path):
    path = tmp_path / "i18n" / "en" / "code.json"
    _write_raw(path, "{ not json")

    with pytest.raises(ConfigError) as excinfo:
        code_json.read_source_entries(tmp_path, "en")
    assert str(path) in str(excinfo.value)


def test_non_dict_top_level_is_a_config_error(tmp_path):
    path = tmp_path / "i18n" / "en" / "code.json"
    _write_raw(path, "[]")

    with pytest.raises(ConfigError) as excinfo:
        code_json.read_source_entries(tmp_path, "en")
    assert str(path) in str(excinfo.value)


def test_non_string_message_inside_an_object_is_skipped_not_crashed_on(tmp_path):
    _write(
        tmp_path / "i18n" / "en" / "code.json",
        {"bad.message": {"message": 42}, "real.key": {"message": "Hi"}},
    )
    entries = code_json.read_source_entries(tmp_path, "en")
    assert [e.key for e in entries] == ["real.key"]


def test_bare_non_string_value_is_skipped_not_crashed_on(tmp_path):
    _write(
        tmp_path / "i18n" / "en" / "code.json",
        {"bad.bare": 42, "real.key": {"message": "Hi"}},
    )
    entries = code_json.read_source_entries(tmp_path, "en")
    assert [e.key for e in entries] == ["real.key"]


def test_write_translations_on_a_corrupt_existing_file_is_a_config_error(tmp_path):
    """`write_translations` reads the existing file before merging, so a
    corrupt local file (e.g. leftover git conflict markers) must raise the
    same named-path `ConfigError`, not an unrelated crash mid-write."""
    path = tmp_path / "i18n" / "sl" / "code.json"
    _write_raw(path, "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> branch\n")

    with pytest.raises(ConfigError) as excinfo:
        code_json.write_translations(tmp_path, "sl", {"some.key": "value"})
    assert str(path) in str(excinfo.value)
