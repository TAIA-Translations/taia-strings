"""`push` sends each key's file format (#937).

The server lets a single-number plural form drop its count only for some non-PO formats
(taia-cat COUNT_OPTIONAL_FORMATS), so every key carries `format`, `po` included: a PO push
that sent nothing would leave another format's marker on a key with the same name.
"""

from __future__ import annotations

import json

from .conftest import PROJECT_ID

KEY = "files.count.plurals"


def _pushed_segments(fake_taia) -> list[dict]:
    return [
        s
        for method, path, body in fake_taia.request_log
        if method == "POST" and path.endswith("/segments/batch")
        for s in body["segments"]
    ]


def _assert_every_key_carries(fake_taia, fmt: str) -> None:
    segments = _pushed_segments(fake_taia)
    assert segments, "nothing was pushed"
    assert {s.get("format") for s in segments} == {fmt}


def test_a_docusaurus_code_json_push_sends_its_format_on_every_key(base_env, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    result = run_cli(["push", "--json"], base_env)
    assert result.exit_code == 0, result.stderr
    _assert_every_key_carries(fake_taia, "docusaurus-code-json")


def test_a_po_push_sends_format_po_on_every_key(tmp_path, base_env, run_cli, fake_taia):
    (tmp_path / "en.po").write_text(
        'msgid ""\nmsgstr ""\n\nmsgid "Open"\nmsgstr ""\n\nmsgid "Save"\nmsgstr ""\n',
        encoding="utf-8",
    )
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(
        ["push", "--format", "po", "--json"], {**base_env, "TAIA_STRINGS_DIR": str(tmp_path)}
    )
    assert result.exit_code == 0, result.stderr
    _assert_every_key_carries(fake_taia, "po")


def test_an_android_push_sends_format_android_on_every_key(
    tmp_path, base_env, run_cli, fake_taia
):
    values = tmp_path / "app" / "src" / "main" / "res" / "values"
    values.mkdir(parents=True)
    (values / "strings.xml").write_text(
        '<resources>\n  <string name="open">Open</string>\n'
        '  <string name="save">Save</string>\n</resources>\n',
        encoding="utf-8",
    )
    fake_taia.add_job(PROJECT_ID, "de")
    result = run_cli(
        ["push", "--format", "android", "--json"],
        {**base_env, "TAIA_STRINGS_DIR": str(tmp_path)},
    )
    assert result.exit_code == 0, result.stderr
    _assert_every_key_carries(fake_taia, "android")


def test_a_docusaurus_plural_resent_as_a_plain_string_keeps_its_format(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    (repo_dir / "i18n" / "en" / "code.json").write_text(
        json.dumps({KEY: {"message": "One file|{count} files"}}), encoding="utf-8"
    )
    # Taia holds the key as a single string already, so it skips the plural item.
    fake_taia.set_translation(PROJECT_ID, KEY, "sl", "x")
    result = run_cli(["push", "--json"], base_env)
    assert result.exit_code == 0, result.stderr
    segments = _pushed_segments(fake_taia)
    assert len(segments) == 2
    assert "forms" in segments[0] and "forms" not in segments[1]
    _assert_every_key_carries(fake_taia, "docusaurus-code-json")
