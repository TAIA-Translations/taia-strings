"""`StateStore`: the version-2, locale-keyed state schema.

Covers the schema itself (section B), version-1/unrecognised-version
discard, and cursor-value validation (C5) directly against `StateStore`,
separate from the CLI-level behaviour exercised in `test_pull.py`.
"""

from __future__ import annotations

import json

import pytest

from taia_strings.state import SCHEMA_VERSION, StateStore

PROJECT_ID = "proj-1"


def test_cursor_round_trips_through_save_and_reload(tmp_path):
    store = StateStore(tmp_path)
    store.set_cursor(PROJECT_ID, "sl", 42)
    store.save()

    reloaded = StateStore(tmp_path)
    assert reloaded.get_cursor(PROJECT_ID, "sl") == 42


def test_unknown_locale_cursor_is_none(tmp_path):
    store = StateStore(tmp_path)
    assert store.get_cursor(PROJECT_ID, "sl") is None


def test_saved_file_is_schema_version_2_and_keyed_by_projects_then_locale(tmp_path):
    store = StateStore(tmp_path)
    store.set_cursor(PROJECT_ID, "sl", 7)
    store.save()

    raw = json.loads((tmp_path / ".taia-strings" / "state.json").read_text(encoding="utf-8"))
    assert raw["version"] == SCHEMA_VERSION == 2
    assert raw["projects"][PROJECT_ID]["sl"]["cursor"] == 7


def test_preview_keys_accumulate_and_can_be_cleared(tmp_path):
    store = StateStore(tmp_path)
    store.add_preview_keys(PROJECT_ID, "sl", ["a.key", "b.key"])
    store.add_preview_keys(PROJECT_ID, "sl", ["b.key", "c.key"])  # overlapping, no duplicates
    assert store.get_preview_keys(PROJECT_ID, "sl") == ["a.key", "b.key", "c.key"]

    store.clear_preview_keys(PROJECT_ID, "sl")
    assert store.get_preview_keys(PROJECT_ID, "sl") == []


def test_two_locales_are_independent_even_with_the_same_project(tmp_path):
    store = StateStore(tmp_path)
    store.set_cursor(PROJECT_ID, "pt-BR", 10)
    store.add_preview_keys(PROJECT_ID, "pt-BR", ["only.pt-br"])
    store.save()

    reloaded = StateStore(tmp_path)
    assert reloaded.get_cursor(PROJECT_ID, "pt-PT") is None
    assert reloaded.get_preview_keys(PROJECT_ID, "pt-PT") == []
    assert reloaded.get_cursor(PROJECT_ID, "pt-BR") == 10


def test_version_1_file_is_discarded_with_a_warning(tmp_path, capsys):
    state_dir = tmp_path / ".taia-strings"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps({"version": 1, "cursors": {PROJECT_ID: {"sl": 999}}}), encoding="utf-8"
    )

    store = StateStore(tmp_path)

    assert store.get_cursor(PROJECT_ID, "sl") is None
    err = capsys.readouterr().err.lower()
    assert "warning" in err
    assert "version" in err


def test_unrecognised_version_is_discarded_with_a_warning(tmp_path, capsys):
    state_dir = tmp_path / ".taia-strings"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps({"version": 99, "projects": {}}), encoding="utf-8"
    )

    store = StateStore(tmp_path)

    assert store.get_cursor(PROJECT_ID, "sl") is None
    assert "warning" in capsys.readouterr().err.lower()


def test_corrupt_json_is_discarded_with_a_warning(tmp_path, capsys):
    state_dir = tmp_path / ".taia-strings"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text("{not valid json", encoding="utf-8")

    store = StateStore(tmp_path)

    assert store.get_cursor(PROJECT_ID, "sl") is None
    assert "warning" in capsys.readouterr().err.lower()


def test_non_integer_cursor_is_discarded_with_a_warning_but_preview_keys_survive(
    tmp_path, capsys
):
    """A hand-edited `{"sl": "abc"}` would send `since_version=abc` straight
    to the server, which 400s, instead of the graceful full-download
    recovery a corrupt file gets. Only the bad cursor is dropped; everything
    else in the file (including that locale's own preview_keys) is kept.
    """
    state_dir = tmp_path / ".taia-strings"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps(
            {
                "version": 2,
                "projects": {
                    PROJECT_ID: {"sl": {"cursor": "abc", "preview_keys": ["draft.key"]}}
                },
            }
        ),
        encoding="utf-8",
    )

    store = StateStore(tmp_path)

    assert store.get_cursor(PROJECT_ID, "sl") is None
    assert store.get_preview_keys(PROJECT_ID, "sl") == ["draft.key"]
    assert "warning" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("bad_cursor", [True, 1.5, [1], {"n": 1}])
def test_other_non_integer_cursor_shapes_are_also_discarded(tmp_path, bad_cursor):
    state_dir = tmp_path / ".taia-strings"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps(
            {"version": 2, "projects": {PROJECT_ID: {"sl": {"cursor": bad_cursor}}}}
        ),
        encoding="utf-8",
    )

    store = StateStore(tmp_path)

    assert store.get_cursor(PROJECT_ID, "sl") is None
