"""`taia-strings push`: chunking, the skip/exit-3 contract, dry-run, --json,
`--chunk-size` validation, and a mid-chunk failure's partial summary.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .conftest import PROJECT_ID


def test_push_2500_entries_is_reported_as_all_created(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    entries = {f"key.{i}": {"message": f"value {i}"} for i in range(2500)}
    (repo_dir / "i18n" / "en" / "code.json").write_text(json.dumps(entries), encoding="utf-8")

    result = run_cli(["push", "--json"], base_env)

    assert result.exit_code == 0, result.stderr
    payload = result.json()
    # One job registered (sl), so `created` is per (key, language) with a
    # single language -- same count as pushing once per key.
    assert payload["created"] == 2500
    assert payload["skipped"] == []


def test_push_2500_entries_goes_out_as_three_chunks_of_1000_1000_500(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    entries = {f"key.{i}": {"message": f"value {i}"} for i in range(2500)}
    (repo_dir / "i18n" / "en" / "code.json").write_text(json.dumps(entries), encoding="utf-8")

    run_cli(["push", "--json"], base_env)

    push_requests = [r for r in fake_taia.request_log if r[0] == "POST"]
    assert len(push_requests) == 3
    chunk_sizes = [len(r[2]["segments"]) for r in push_requests]
    assert chunk_sizes == [1000, 1000, 500]


def test_push_user_chunk_size_above_1000_is_capped_not_400d(
    base_env, repo_dir, run_cli, fake_taia
):
    """`--chunk-size 5000` must be capped at 1000, never sent to the server as-is:
    the server 400s above 1000, so sending 5000 unmodified would fail the push."""
    fake_taia.add_job(PROJECT_ID, "sl")
    entries = {f"key.{i}": {"message": f"value {i}"} for i in range(1500)}
    (repo_dir / "i18n" / "en" / "code.json").write_text(json.dumps(entries), encoding="utf-8")

    result = run_cli(["push", "--json", "--chunk-size", "5000"], base_env)

    assert result.exit_code == 0, result.stderr
    push_requests = [r for r in fake_taia.request_log if r[0] == "POST"]
    assert len(push_requests) == 2
    chunk_sizes = [len(r[2]["segments"]) for r in push_requests]
    assert chunk_sizes == [1000, 500]


def test_push_chunk_size_zero_or_negative_is_a_config_error(base_env, repo_dir, run_cli):
    """`_chunks(items, -1)` yields `[]` (a Python slice step is never
    negative, the range just never runs): zero HTTP requests and a silent
    exit 0, the exact CI failure the exit-code contract exists to prevent.
    `--chunk-size 0` used to raise an unhandled ValueError instead. Both
    must be a `ConfigError` (exit 1), not either of those.
    """
    for bad_size in ("-1", "0"):
        result = run_cli(["push", "--json", "--chunk-size", bad_size], base_env)
        assert result.exit_code == 1, (bad_size, result.stderr)
        assert "--chunk-size" in result.stderr


def test_server_skips_entries_missing_key_or_source_text(fake_taia):
    """The fake server's own skip path, proven directly against the wire
    contract, matching the real server's combined reason (it never
    distinguishes "missing key" from "missing source_text")."""
    fake_taia.add_job(PROJECT_ID, "sl")
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/segments/batch",
        data=json.dumps(
            {
                "segments": [
                    {"key": "no.source"},
                    {"source_text": "orphan, no key"},
                    {"key": "ok", "source_text": "Fine"},
                ]
            }
        ).encode("utf-8"),
        method="POST",
        headers={"Authorization": "Api-Key test-api-key", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        payload = json.loads(resp.read())

    assert payload["created"] == 1
    reasons = {(s.get("key"), s["reason"]) for s in payload["skipped"]}
    assert ("no.source", "source_text and key required") in reasons
    assert (None, "source_text and key required") in reasons


def test_server_skips_a_non_object_entry_with_no_key_at_all(fake_taia):
    """The real server's shape for a malformed batch entry: `{"reason": "not
    an object"}`, with no "key" field at all -- there's nothing to report a
    key from."""
    fake_taia.add_job(PROJECT_ID, "sl")
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/segments/batch",
        data=json.dumps({"segments": ["just a string, not an object"]}).encode("utf-8"),
        method="POST",
        headers={"Authorization": "Api-Key test-api-key", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        payload = json.loads(resp.read())

    assert payload["skipped"] == [{"reason": "not an object"}]


def test_server_requires_the_api_key_header(fake_taia):
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/segments/batch",
        data=json.dumps({"segments": []}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req)
        raised = False
    except urllib.error.HTTPError as e:
        raised = True
        assert e.code == 401
    assert raised


def test_server_400s_a_project_with_no_jobs_registered(fake_taia):
    """The real server 400s a batch push against a project with zero jobs,
    before it ever looks at an entry."""
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/segments/batch",
        data=json.dumps({"segments": [{"key": "k", "source_text": "v"}]}).encode("utf-8"),
        method="POST",
        headers={"Authorization": "Api-Key test-api-key", "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req)
        raised = False
    except urllib.error.HTTPError as e:
        raised = True
        assert e.code == 400
    assert raised


def test_server_400s_above_1000_segments_per_call(fake_taia):
    segments = [{"key": f"k{i}", "source_text": "x"} for i in range(1001)]
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/segments/batch",
        data=json.dumps({"segments": segments}).encode("utf-8"),
        method="POST",
        headers={"Authorization": "Api-Key test-api-key", "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req)
        raised = False
    except urllib.error.HTTPError as e:
        raised = True
        assert e.code == 400
    assert raised


def test_push_surfaces_every_skipped_entry_and_exits_3(base_env, repo_dir, run_cli, monkeypatch):
    """When the server skips entries, push must print every one with its
    reason and exit 3, so a CI job can fail on it without parsing output."""
    import taia_strings.commands.push as push_mod

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def push_batch(self, project_id, segments):
            return {
                "created": 0,
                "updated": 0,
                "skipped": [
                    {"key": "bad.key", "language": None, "reason": "missing source_text"},
                    {"key": "worse.key", "language": "de", "reason": "source_text too long"},
                ],
                "translation_version": 1,
            }

    monkeypatch.setattr(push_mod, "TaiaClient", _FakeClient)

    result = run_cli(["push"], base_env)
    assert result.exit_code == 3
    assert "bad.key" in result.stderr
    assert "missing source_text" in result.stderr
    assert "worse.key" in result.stderr
    assert "source_text too long" in result.stderr

    result_json = run_cli(["push", "--json"], base_env)
    assert result_json.exit_code == 3
    payload = result_json.json()
    assert payload["skipped"] == [
        {"key": "bad.key", "language": None, "reason": "missing source_text"},
        {"key": "worse.key", "language": "de", "reason": "source_text too long"},
    ]


def test_push_surfaces_a_keyless_skip_legibly_not_as_the_word_none(
    base_env, repo_dir, run_cli, monkeypatch
):
    """A skip shape with no "key" at all (a non-object batch entry) must not
    print the literal word "None", which reads like a bug in this tool
    rather than a malformed entry in the push."""
    import taia_strings.commands.push as push_mod

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def push_batch(self, project_id, segments):
            return {
                "created": 0,
                "updated": 0,
                "skipped": [{"reason": "not an object"}],
                "translation_version": 1,
            }

    monkeypatch.setattr(push_mod, "TaiaClient", _FakeClient)

    result = run_cli(["push"], base_env)
    assert result.exit_code == 3
    assert "not an object" in result.stderr
    assert "None" not in result.stderr


def test_push_allow_skipped_makes_exit_code_0(base_env, repo_dir, run_cli, monkeypatch):
    import taia_strings.commands.push as push_mod

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def push_batch(self, project_id, segments):
            return {
                "created": 0,
                "updated": 0,
                "skipped": [{"key": "bad.key", "language": None, "reason": "missing source_text"}],
                "translation_version": 1,
            }

    monkeypatch.setattr(push_mod, "TaiaClient", _FakeClient)

    result = run_cli(["push", "--allow-skipped"], base_env)
    assert result.exit_code == 0


def test_push_dry_run_makes_no_request_at_all(base_env, repo_dir, run_cli, fake_taia):
    result = run_cli(["push", "--dry-run", "--json"], base_env)
    assert result.exit_code == 0
    payload = result.json()
    assert payload["dry_run"] is True
    assert fake_taia.request_log == []


def test_push_json_emits_exactly_one_parseable_object_and_nothing_else(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    result = run_cli(["push", "--json"], base_env)
    assert result.exit_code == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert set(payload) == {
        "created",
        "updated",
        "skipped",
        "translation_version",
        "missing_keys",
        "archived",
        "archive_supported",
        "archive_blocked",
        "active_keys",
        "unexpected_archived_keys",
    }


def test_push_mid_chunk_failure_prints_partial_totals_before_raising(
    base_env, repo_dir, run_cli, monkeypatch
):
    """Upsert-by-key makes a re-run safe, but the operator still needs to
    see what landed before a later chunk blew up -- a bare exit 2 with empty
    stdout looks identical to nothing having run at all."""
    import taia_strings.commands.push as push_mod
    from taia_strings.errors import ApiError

    entries = {f"key.{i}": {"message": f"value {i}"} for i in range(1500)}
    (repo_dir / "i18n" / "en" / "code.json").write_text(json.dumps(entries), encoding="utf-8")

    calls = []

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def push_batch(self, project_id, segments):
            calls.append(segments)
            if len(calls) == 1:
                return {"created": 1000, "updated": 0, "skipped": [], "translation_version": 5}
            raise ApiError("POST failed (500): server exploded")

    monkeypatch.setattr(push_mod, "TaiaClient", _FakeClient)

    result = run_cli(["push", "--chunk-size", "1000"], base_env)

    assert result.exit_code == 2
    assert "1000" in result.stdout or "1000" in result.stderr
    assert "created=1000" in (result.stdout + result.stderr)


# -- missing/empty source file must be a config error, never a quiet exit 0 --


def test_push_missing_source_file_is_a_config_error_naming_the_path(
    base_env, repo_dir, run_cli
):
    """A typo'd --dir, a moved i18n/, or a wrong --source-locale must not give
    zero HTTP requests, created=0 updated=0 skipped=0, and exit 0 -- the
    exact CI failure the exit-code contract exists to prevent."""
    (repo_dir / "i18n" / "en" / "code.json").unlink()

    result = run_cli(["push", "--json"], base_env)

    assert result.exit_code == 1
    assert "i18n" in result.stderr
    assert "en" in result.stderr
    assert "code.json" in result.stderr


def test_push_source_file_with_zero_entries_is_a_config_error(base_env, repo_dir, run_cli):
    (repo_dir / "i18n" / "en" / "code.json").write_text("{}", encoding="utf-8")

    result = run_cli(["push", "--json"], base_env)

    assert result.exit_code == 1
    assert "no translatable entries" in result.stderr


def test_server_skips_whitespace_only_source_text(fake_taia):
    """The real server does `(entry.get('source_text') or '').strip()` before
    checking truthiness, so a whitespace-only source_text is skipped exactly
    like a missing one. The fake must match that, or it would hide the CLI
    sending one for nothing (see code_json.read_source_entries, which skips
    the same shape client-side)."""
    fake_taia.add_job(PROJECT_ID, "sl")
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/segments/batch",
        data=json.dumps(
            {"segments": [{"key": "blank.one", "source_text": "   "}]}
        ).encode("utf-8"),
        method="POST",
        headers={"Authorization": "Api-Key test-api-key", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        payload = json.loads(resp.read())

    assert payload["created"] == 0
    reasons = {(s.get("key"), s["reason"]) for s in payload["skipped"]}
    assert ("blank.one", "source_text and key required") in reasons
