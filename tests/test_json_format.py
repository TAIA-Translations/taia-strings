"""The generic `json` format (taia-ops#455): nested and flat files, one file or a
folder of namespaces per locale, against the shared fixtures in `fixtures/json/`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from taia_strings.errors import ConfigError
from taia_strings.formats import get_format
from taia_strings.formats.json_files import join_key, split_flat_key, validate_pattern

from .conftest import PROJECT_ID

JSON_FIXTURES = Path(__file__).parent.parent / "fixtures" / "json"


def _case(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(JSON_FIXTURES / name, dest)
    return dest


def _expected(name: str) -> list[list[str]]:
    return json.loads((JSON_FIXTURES / name / "expected-keys.json").read_text(encoding="utf-8"))


def _env(base_env: dict[str, str], root: Path) -> dict[str, str]:
    return {**base_env, "TAIA_STRINGS_DIR": str(root)}


def _server_keys(fake_taia) -> list[str]:
    return sorted(fake_taia.state.projects[PROJECT_ID].segments)


# --- key escaping -------------------------------------------------------------


@pytest.mark.parametrize(
    "parts",
    [["nav", "home"], ["v1.2"], ["a\\b", "c.d"], ["trailing\\"], ["", "x"], ["a", ""]],
)
def test_flat_keys_round_trip_through_the_escape(parts):
    assert split_flat_key(join_key(parts)) == parts


def test_a_literal_dot_cannot_collide_with_nesting():
    assert join_key(["a", "b"]) != join_key(["a.b"])


# --- push ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "case,path", [("nested", "{locale}.json"), ("flat", "{locale}.json"),
                  ("namespaces", "{locale}/*.json")]
)
def test_scan_matches_the_shared_expected_keys(tmp_path, case, path):
    root = _case(tmp_path, case)
    fmt = get_format("json", path, "en")
    entries = fmt.scan_source(root, "en").entries
    assert [[e.key, e.source_text] for e in entries] == _expected(case)


def test_push_reports_non_text_values_and_sends_only_text(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "nested")
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--format", "json", "--json"], _env(base_env, root))
    assert result.exit_code == 0, result.stderr
    # arrays, numbers, booleans, null and empty objects are named, not sent
    assert "left 5 value(s) alone" in result.stderr
    for key in ("editor.shortcuts", "editor.maxSegments", "editor.beta", "editor.deprecated",
                "editor.empty"):
        assert key in result.stderr
    assert _server_keys(fake_taia) == sorted(k for k, _ in _expected("nested"))


def test_push_with_no_source_file_names_the_pattern(tmp_path, base_env, run_cli, fake_taia):
    result = run_cli(
        ["push", "--format", "json", "--path", "locales/{locale}.json"],
        _env(base_env, tmp_path),
    )
    assert result.exit_code != 0
    assert "locales/en.json" in result.stderr


def test_format_and_path_come_from_toml(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "namespaces")
    (tmp_path / "taia-strings.toml").write_text(
        'format = "json"\npath = "{locale}/*.json"\n', encoding="utf-8"
    )
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--json"], _env(base_env, root), cwd=tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _server_keys(fake_taia) == sorted(k for k, _ in _expected("namespaces"))


# --- pull ---------------------------------------------------------------------


def test_pull_rebuilds_nesting_in_source_order_and_keeps_non_text(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "nested")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "json"], env).exit_code == 0
    # a target file that already exists, with non-text values and its own key
    (root / "de.json").write_text(
        json.dumps(
            {
                "editor": {"shortcuts": ["Strg+Enter"], "maxSegments": 500},
                "mine": "Nur lokal",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    for key, text in [
        ("nav.account.logOut", "Abmelden"),
        ("nav.home", "Start"),
        ("v1\\.2", "Version 1.2 ist da"),
        ("path\\\\to", "Rückstrich"),
        ("cart.items_other", "{{count}} Artikel"),
        ("editor.approve", "Freigeben"),
    ]:
        fake_taia.set_translation(PROJECT_ID, key, "de", text, status="approved")

    result = run_cli(["pull", "--format", "json", "--locale", "de", "--json"], env)
    assert result.exit_code == 0, result.stderr
    text = (root / "de.json").read_text(encoding="utf-8")
    de = json.loads(text)
    assert de == {
        "editor": {"approve": "Freigeben", "shortcuts": ["Strg+Enter"], "maxSegments": 500},
        "mine": "Nur lokal",
        "nav": {"home": "Start", "account": {"logOut": "Abmelden"}},
        "v1.2": "Version 1.2 ist da",
        "path\\to": "Rückstrich",
        "cart": {"items_other": "{{count}} Artikel"},
    }
    # keys already in the file keep their order; each new key goes after the
    # nearest key that precedes it in the source (nav has none, so it leads)
    assert list(de) == ["nav", "v1.2", "path\\to", "cart", "editor", "mine"]
    assert list(de["editor"]) == ["approve", "shortcuts", "maxSegments"]
    assert list(de["nav"]) == ["home", "account"]
    assert text.startswith('{\n  "nav"') and text.endswith("}\n")
    assert "\\u" not in text


def test_pull_never_overwrites_a_non_text_value_or_goes_through_one(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "nested")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "json"], env).exit_code == 0
    original = '{\n  "nav": ["kept"],\n  "editor": {"approve": 1}\n}\n'
    (root / "de.json").write_text(original, encoding="utf-8")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "de", "Start", status="approved")
    fake_taia.set_translation(PROJECT_ID, "editor.approve", "de", "Freigeben", status="approved")

    result = run_cli(["pull", "--format", "json", "--locale", "de"], env)
    assert result.exit_code == 0, result.stderr
    assert "left 2 key(s) unwritten" in result.stderr
    assert (root / "de.json").read_text(encoding="utf-8") == original


def test_pull_keeps_a_namespace_key_the_server_does_not_know(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "namespaces")
    env = _env(base_env, root)
    args = ["--format", "json", "--path", "{locale}/*.json"]
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", *args], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "common#nav.docs", "de", "Doku", status="approved")
    fake_taia.set_translation(
        PROJECT_ID, "auth#error.wrongPassword", "de", "Falsches Passwort.", status="approved"
    )

    result = run_cli(["pull", *args, "--locale", "de"], env)
    assert result.exit_code == 0, result.stderr
    common = json.loads((root / "de" / "common.json").read_text(encoding="utf-8"))
    assert common == {
        "title": "Übersetze alles",
        "nav": {"docs": "Doku"},
        "legacy": {"banner": "Nur in der deutschen Datei"},
    }
    # a namespace the locale did not have yet is created
    auth = json.loads((root / "de" / "auth.json").read_text(encoding="utf-8"))
    assert auth == {"error": {"wrongPassword": "Falsches Passwort."}}


def test_pull_refuses_a_server_key_that_names_a_file_outside_the_pattern(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "namespaces")
    env = _env(base_env, root)
    args = ["--format", "json", "--path", "{locale}/*.json"]
    fake_taia.add_job(PROJECT_ID, "de")
    for key in ("../evil#x", "a/b#x", ".hidden#x", "nohash", "#x"):
        fake_taia.set_translation(PROJECT_ID, key, "de", "boom", status="approved")

    result = run_cli(["pull", *args, "--locale", "de"], env)
    assert result.exit_code == 0, result.stderr
    assert "ignored 5 key(s)" in result.stderr
    assert sorted(p.name for p in (root / "de").iterdir()) == ["common.json"]
    assert not (root / "evil.json").exists()


def test_round_trip_leaves_an_untranslated_file_byte_identical(
    tmp_path, base_env, run_cli, fake_taia
):
    """Push, then pull a locale whose file already says what the server says."""
    root = _case(tmp_path, "nested")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "en-x")
    assert run_cli(["push", "--format", "json"], env).exit_code == 0
    # compact arrays and odd spacing that json.dumps would lay out differently
    source = (root / "en.json").read_text(encoding="utf-8").replace(
        '[\n      "Ctrl+Enter",\n      "Ctrl+S"\n    ]', '["Ctrl+Enter", "Ctrl+S"]'
    )
    (root / "en-x.json").write_text(source, encoding="utf-8")
    for key, text in _expected("nested"):
        fake_taia.set_translation(PROJECT_ID, key, "en-x", text, status="approved")

    result = run_cli(["pull", "--format", "json", "--locale", "en-x", "--full"], env)
    assert result.exit_code == 0, result.stderr
    assert (root / "en-x.json").read_text(encoding="utf-8") == source
    # and the source file itself was never touched
    assert (root / "en.json").read_bytes() == (JSON_FIXTURES / "nested" / "en.json").read_bytes()


def test_pull_keeps_a_four_space_indent_and_no_trailing_newline(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "flat")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "json"], env).exit_code == 0
    (root / "de.json").write_text('{\n    "nav.home": "Start"\n}', encoding="utf-8")
    fake_taia.set_translation(PROJECT_ID, "nav\\.pricing", "de", "Preise", status="approved")

    assert run_cli(["pull", "--format", "json", "--locale", "de"], env).exit_code == 0
    assert (root / "de.json").read_text(encoding="utf-8") == (
        '{\n    "nav.home": "Start",\n    "nav.pricing": "Preise"\n}'
    )


# --- config -------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    ["en.json", "/abs/{locale}.json", "../{locale}.json", "{locale}.yaml",
     "{locale}/*/*.json", "*/{locale}.json", "a\\{locale}.json", ""],
)
def test_bad_path_patterns_are_refused(pattern):
    with pytest.raises(ConfigError):
        validate_pattern(pattern)


def test_path_with_the_docusaurus_format_is_an_error():
    with pytest.raises(ConfigError, match="only used by formats 'json' and 'po'"):
        get_format("docusaurus-code-json", "{locale}.json")


def test_unknown_format_lists_both():
    with pytest.raises(ConfigError, match="docusaurus-code-json, json"):
        get_format("yaml")


# --- review round 1: what a rewrite must not change -------------------------


def _pull_one(tmp_path, base_env, run_cli, fake_taia, target_text, key, text):
    root = _case(tmp_path, "flat")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "json"], env).exit_code == 0
    (root / "de.json").write_bytes(target_text.encode("utf-8"))
    fake_taia.set_translation(PROJECT_ID, key, "de", text, status="approved")
    result = run_cli(["pull", "--format", "json", "--locale", "de"], env)
    return root, result


def test_a_rewrite_keeps_every_number_exactly_as_written(tmp_path, base_env, run_cli, fake_taia):
    original = (
        '{\n  "nav.home": "Start",\n  "n": [1e400, 1e3, -0, 1.10, 12345678901234567890.5, 7],\n'
        '  "x": NaN\n}\n'
    )
    root, result = _pull_one(
        tmp_path, base_env, run_cli, fake_taia, original, "nav\\.home", "Startseite"
    )
    assert result.exit_code == 0, result.stderr
    out = (root / "de.json").read_text(encoding="utf-8")
    assert '"nav.home": "Startseite"' in out
    for raw in ("1e400", "1e3", "-0", "1.10", "12345678901234567890.5", "NaN"):
        assert raw in out
    assert "Infinity" not in out and "1000.0" not in out


def test_a_number_is_never_overwritten_by_a_translation(tmp_path, base_env, run_cli, fake_taia):
    original = '{\n  "nav.home": 5\n}\n'
    root, result = _pull_one(
        tmp_path, base_env, run_cli, fake_taia, original, "nav\\.home", "Start"
    )
    assert result.exit_code == 0, result.stderr
    assert (root / "de.json").read_text(encoding="utf-8") == original


def test_a_rewrite_keeps_crlf_line_endings(tmp_path, base_env, run_cli, fake_taia):
    original = '{\r\n  "nav.home": "Start"\r\n}\r\n'
    root, result = _pull_one(
        tmp_path, base_env, run_cli, fake_taia, original, "nav\\.pricing", "Preise"
    )
    assert result.exit_code == 0, result.stderr
    assert (root / "de.json").read_bytes() == (
        b'{\r\n  "nav.home": "Start",\r\n  "nav.pricing": "Preise"\r\n}\r\n'
    )


def test_a_file_with_a_duplicate_key_is_left_alone_and_the_locale_fails(
    tmp_path, base_env, run_cli, fake_taia
):
    original = '{\n  "nav.home": "A",\n  "nav.home": "B"\n}\n'
    root, result = _pull_one(
        tmp_path, base_env, run_cli, fake_taia, original, "nav\\.pricing", "Preise"
    )
    assert result.exit_code != 0
    assert "appears twice" in result.stdout + result.stderr
    assert (root / "de.json").read_text(encoding="utf-8") == original


def test_nothing_is_created_when_every_translation_is_unusable(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "nested")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    assert run_cli(["push", "--format", "json"], env).exit_code == 0
    fake_taia.set_translation(PROJECT_ID, "editor.maxSegments", "de", "x", status="approved")
    (root / "de.json").write_text('{\n  "editor": {"maxSegments": 500}\n}\n', encoding="utf-8")
    assert run_cli(["pull", "--format", "json", "--locale", "de"], env).exit_code == 0
    # and a locale with no file at all does not get an empty one
    fake_taia.add_job(PROJECT_ID, "fr")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "fr", "", status="approved")
    fake_taia.set_translation(PROJECT_ID, "a..b", "fr", "x", status="approved")
    result = run_cli(["pull", "--format", "json", "--locale", "fr"], env)
    assert result.exit_code == 0, result.stderr
    assert "left 2 key(s) unwritten" in result.stderr
    assert not (root / "fr.json").exists()


def test_a_bom_survives_a_rewrite(tmp_path, base_env, run_cli, fake_taia):
    original = '\ufeff{\n  "nav.home": "Start"\n}\n'
    root, result = _pull_one(
        tmp_path, base_env, run_cli, fake_taia, original, "nav\\.pricing", "Preise"
    )
    assert result.exit_code == 0, result.stderr
    assert (root / "de.json").read_text(encoding="utf-8") == (
        '\ufeff{\n  "nav.home": "Start",\n  "nav.pricing": "Preise"\n}\n'
    )


@pytest.mark.parametrize("locale", ["../escaped", "a/b", "d*", "{locale}", ".."])
def test_a_locale_that_is_not_a_plain_name_is_refused(
    tmp_path, base_env, run_cli, fake_taia, locale
):
    root = _case(tmp_path, "namespaces")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, locale)
    fake_taia.set_translation(PROJECT_ID, "common#title", locale, "boom", status="approved")
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    result = run_cli(
        ["pull", "--format", "json", "--path", "{locale}/*.json", "--locale", locale], env
    )
    assert result.exit_code != 0
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before


def test_a_server_namespace_with_control_or_windows_characters_is_refused(
    tmp_path, base_env, run_cli, fake_taia
):
    root = _case(tmp_path, "namespaces")
    env = _env(base_env, root)
    fake_taia.add_job(PROJECT_ID, "de")
    for key in ("a\x00b#k", "a?b#k", "a<b#k", "a\tb#k"):
        fake_taia.set_translation(PROJECT_ID, key, "de", "boom", status="approved")
    fake_taia.set_translation(PROJECT_ID, "common#nav.home", "de", "Start", status="approved")
    result = run_cli(
        ["pull", "--format", "json", "--path", "{locale}/*.json", "--locale", "de"], env
    )
    assert result.exit_code == 0, result.stderr
    assert "ignored 4 key(s)" in result.stderr
    assert sorted(p.name for p in (root / "de").iterdir()) == ["common.json"]


def test_an_empty_path_is_an_error_not_the_default(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "nested")
    result = run_cli(["push", "--format", "json", "--path", ""], _env(base_env, root))
    assert result.exit_code != 0
    assert "path must be" in result.stderr


def test_a_path_flag_beats_the_toml_path(tmp_path, base_env, run_cli, fake_taia):
    root = _case(tmp_path, "nested")
    (tmp_path / "taia-strings.toml").write_text(
        'format = "json"\npath = "nowhere/{locale}.json"\n', encoding="utf-8"
    )
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(["push", "--path", "{locale}.json"], _env(base_env, root), cwd=tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _server_keys(fake_taia) == sorted(k for k, _ in _expected("nested"))


def test_an_empty_key_at_any_level_is_left_alone_on_push(tmp_path):
    (tmp_path / "en.json").write_text('{"a": {"": "x"}, "": "y", "b": "z"}', encoding="utf-8")
    entries = get_format("json", None, "en").scan_source(tmp_path, "en").entries
    assert [e.key for e in entries] == ["b"]
