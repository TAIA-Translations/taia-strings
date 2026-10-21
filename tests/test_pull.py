"""`taia-strings pull`: --preview, the per-locale cursor, removed/not_ready,
unchanged, the hard-delete hole, cursor-only-advances-on-success, per-locale
isolation, corrupt state recovery, --dry-run and --json, and --preview never
deleting anything (section 20).
"""

from __future__ import annotations

import json

from .conftest import PROJECT_ID


def _sl_file(repo_dir):
    return repo_dir / "i18n" / "sl" / "code.json"


def _de_file(repo_dir):
    return repo_dir / "i18n" / "de" / "code.json"


def _state_path(repo_dir):
    return repo_dir / ".taia-strings" / "state.json"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _cursor(repo_dir, locale, project_id=PROJECT_ID):
    return _read(_state_path(repo_dir))["projects"][project_id][locale]["cursor"]


# -- 4. --preview sends status=all, never status=draft -----------------------


def test_preview_sends_status_all_never_draft(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")

    run_cli(["pull", "--locale", "sl", "--preview", "--json"], base_env)

    export_requests = [p for _, p, _ in fake_taia.request_log if "export" in p]
    assert export_requests, "expected at least one export call"
    for path in export_requests:
        assert "status=all" in path
        assert "status=draft" not in path


def test_plain_pull_writes_only_approved_string(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")

    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 0
    data = _read(_sl_file(repo_dir))
    assert data["approved.key"]["message"] == "Odobreno"
    assert "draft.key" not in data


def test_preview_pull_writes_both_approved_and_draft(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")

    result = run_cli(["pull", "--locale", "sl", "--preview", "--json"], base_env)

    assert result.exit_code == 0
    data = _read(_sl_file(repo_dir))
    assert data["approved.key"]["message"] == "Odobreno"
    assert data["draft.key"]["message"] == "Osnutek"


# -- 5. the per-locale cursor: the one that matters most ---------------------


def test_per_locale_cursor_de_receives_its_own_change_after_sl_advances(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.add_job(PROJECT_ID, "de")

    # Establish a baseline cursor for both, independently, with nothing to fetch yet.
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    r = run_cli(["pull", "--locale", "de", "--json"], base_env)
    assert r.exit_code == 0

    # A German-only change bumps the shared project-wide translation_version.
    fake_taia.set_translation(PROJECT_ID, "de.only", "de", "Deutscher Wert", status="approved")
    # Then a Slovenian-only change bumps it again, further ahead of German's.
    fake_taia.set_translation(PROJECT_ID, "sl.only", "sl", "Slovenska vrednost", status="approved")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert _read(_sl_file(repo_dir))["sl.only"]["message"] == "Slovenska vrednost"

    # After only sl has been re-pulled, the cursors must have diverged: sl
    # has caught up to the current project version, de has not moved since
    # its own baseline pull. A single shared cursor would show them equal
    # here already, with de silently marked "caught up" to a change it was
    # never given.
    assert _cursor(repo_dir, "sl") == fake_taia.current_version(PROJECT_ID)
    assert _cursor(repo_dir, "de") == 0  # de has not been re-pulled yet, unaffected by sl's advance

    # The trap: if the cursor were shared per-project rather than per-locale,
    # sl's pull above would have advanced a shared cursor past German's own
    # unfetched change, and this pull would come back "unchanged" and de.only
    # would never be seen.
    r = run_cli(["pull", "--locale", "de", "--json"], base_env)
    assert r.exit_code == 0
    de_data = _read(_de_file(repo_dir))
    assert de_data["de.only"]["message"] == "Deutscher Wert"


def test_since_version_sent_for_de_is_des_own_cursor_not_sls(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.add_job(PROJECT_ID, "de")
    run_cli(["pull", "--locale", "sl", "--json"], base_env)
    run_cli(["pull", "--locale", "de", "--json"], base_env)

    fake_taia.set_translation(PROJECT_ID, "de.only", "de", "Wert", status="approved")
    fake_taia.set_translation(PROJECT_ID, "sl.only", "sl", "Vrednost", status="approved")
    run_cli(["pull", "--locale", "sl", "--json"], base_env)  # advances sl's cursor ahead of de's

    run_cli(["pull", "--locale", "de", "--json"], base_env)
    export_requests = [p for _, p, _ in fake_taia.request_log if "language=de" in p]
    last_de_request = export_requests[-1]
    assert "since_version=0" in last_de_request


def test_two_locales_mapping_to_the_same_language_track_separate_cursors(
    base_env, repo_dir, run_cli, fake_taia
):
    """With `locale_map = {"pt-BR": "pt", "pt-PT": "pt"}`, a language-keyed
    cursor let pt-BR save a cursor that pt-PT then read as its own, so
    pt-PT was told `unchanged` forever and got an empty file. State is keyed
    by locale precisely so two locales can never share one cursor slot.
    """
    fake_taia.add_job(PROJECT_ID, "pt")
    fake_taia.set_translation(PROJECT_ID, "greeting", "pt", "Ola", status="approved")

    (repo_dir / "taia-strings.toml").write_text(
        '[locale_map]\n"pt-BR" = "pt"\n"pt-PT" = "pt"\n',
        encoding="utf-8",
    )
    for locale in ("pt-BR", "pt-PT"):
        locale_dir = repo_dir / "i18n" / locale
        locale_dir.mkdir(parents=True, exist_ok=True)
        (locale_dir / "code.json").write_text("{}", encoding="utf-8")

    r = run_cli(["pull", "--locale", "pt-BR", "--json"], base_env, cwd=repo_dir)
    assert r.exit_code == 0
    assert _read(repo_dir / "i18n" / "pt-BR" / "code.json")["greeting"]["message"] == "Ola"

    # pt-PT must NOT be told "unchanged" just because pt-BR already caught
    # the same underlying language up to its current version.
    r = run_cli(["pull", "--locale", "pt-PT", "--json"], base_env, cwd=repo_dir)
    assert r.exit_code == 0
    assert r.json()["pt-PT"].get("unchanged") is not True
    assert _read(repo_dir / "i18n" / "pt-PT" / "code.json")["greeting"]["message"] == "Ola"


# -- 6. a delta never deletes; not_ready never deletes either ----------------


def test_delta_removed_is_reported_but_never_deleted_locally(
    base_env, repo_dir, run_cli, fake_taia
):
    """`removed` in a delta is a row anomaly on the real server (see
    /tmp/strings_staging.py), not a confirmed deletion -- `orphan_translation_unit`
    is the fixture's fabricated stand-in for that row shape, not something the
    server does as a feature. The CLI must report it and warn, never delete on
    it. Nothing in this tool deletes on the strength of a delta.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(
        PROJECT_ID, "orphaned.key", "sl", "Ostane kljub temu", status="approved"
    )
    fake_taia.set_translation(PROJECT_ID, "reopened.key", "sl", "Ostane", status="approved")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    data = _read(_sl_file(repo_dir))
    assert data["orphaned.key"]["message"] == "Ostane kljub temu"
    assert data["reopened.key"]["message"] == "Ostane"

    fake_taia.orphan_translation_unit(PROJECT_ID, "orphaned.key", "sl")
    fake_taia.reopen(PROJECT_ID, "reopened.key", "sl")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    payload = r.json()["sl"]
    assert payload["delta"] is True
    assert payload["reported_removed"] == 1  # reported, per the delta
    assert payload["not_ready"] == 1
    # a delta must never silently drop a key it claims is removed
    assert "orphaned.key" in r.stderr
    assert "never deletes" in r.stderr

    data = _read(_sl_file(repo_dir))
    # A delta never deletes: "removed" here is a row anomaly, not a confirmed
    # deletion, so the key must still be here.
    assert data["orphaned.key"]["message"] == "Ostane kljub temu"
    # A reviewer reopening an approved string must never delete the
    # customer's live translation: not_ready means "keep what you have".
    assert data["reopened.key"]["message"] == "Ostane"


# -- 7. unchanged: true writes nothing and leaves mtime/content untouched ----


def test_unchanged_pull_writes_nothing(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "stable.key", "sl", "Mirno", status="approved")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    path = _sl_file(repo_dir)
    before_bytes = path.read_bytes()
    before_stat = path.stat()

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert r.json()["sl"]["unchanged"] is True

    after_stat = path.stat()
    assert path.read_bytes() == before_bytes
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns
    assert after_stat.st_size == before_stat.st_size


# -- 8. the hard-delete hole (no --prune any more: nothing removes this) -----


def test_hard_deleted_key_is_invisible_to_every_pull_shape(
    base_env, repo_dir, run_cli, fake_taia
):
    """`--prune` is gone: a delta has nothing to stamp a hard delete with,
    and neither does a full export (the key is simply absent from both, the
    same as "never translated"). This tool no longer has any way to remove
    a key that was deleted in Taia -- that's a documented gap, not silently
    "fixed" by --full.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "deleted.key", "sl", "Bo izbrisano", status="approved")
    fake_taia.set_translation(PROJECT_ID, "keeper.key", "sl", "Ostane tu", status="approved")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert _read(_sl_file(repo_dir))["deleted.key"]["message"] == "Bo izbrisano"

    fake_taia.hard_delete(PROJECT_ID, "deleted.key")

    # A delta pull has nothing to stamp: the key survives locally.
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert "deleted.key" in _read(_sl_file(repo_dir))

    # --full doesn't remove it either: a full export just doesn't mention
    # keys it doesn't currently have a value for, same as "never translated".
    r = run_cli(["pull", "--locale", "sl", "--full", "--json"], base_env)
    assert r.exit_code == 0
    assert "deleted.key" in _read(_sl_file(repo_dir))
    assert _read(_sl_file(repo_dir))["keeper.key"]["message"] == "Ostane tu"


# -- 9. cursor only advances after a successful write; one locale's own bug
#       is caught locally and reported, never crashing the whole run --------


def test_cursor_not_saved_when_write_fails(base_env, repo_dir, run_cli, fake_taia, monkeypatch):
    """A re-run after a failed write must re-download, not skip: the cursor
    is only ever supposed to move once the file write actually succeeded.

    An unexpected exception from applying one locale's payload (here an
    `OSError` from the file writer, not one of the CLI's own
    `TaiaStringsError` subclasses) is now caught locally by `pull` itself
    and reported as that locale's own error, the same shape as an export
    failure -- it must not crash the whole run.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "some.key", "sl", "Vrednost", status="approved")

    import dataclasses

    import taia_strings.cli as cli_mod
    from taia_strings.formats import get_format

    def _boom(*a, **kw):
        raise OSError("disk full")

    real_fmt = get_format("docusaurus-code-json")
    broken_fmt = dataclasses.replace(real_fmt, write_translations=_boom)
    monkeypatch.setattr(cli_mod, "get_format", lambda *a, **kw: broken_fmt)

    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 2
    payload = result.json()
    assert "OSError" in payload["sl"]["error"]
    assert not _state_path(repo_dir).is_file()


def test_one_locale_with_a_corrupt_local_file_does_not_abort_the_other(
    base_env, repo_dir, run_cli, fake_taia
):
    """A git conflict marker or any other locally-corrupt `code.json` must
    not take every other locale down with it: `sl`'s own write failure is
    reported as `sl`'s error, `de` still runs to completion.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "sl.key", "sl", "Vrednost", status="approved")
    fake_taia.set_translation(PROJECT_ID, "de.key", "de", "Deutsch", status="approved")

    _sl_file(repo_dir).write_text(
        "<<<<<<< HEAD\n{\"a\": 1}\n=======\n{\"b\": 2}\n>>>>>>> branch\n",
        encoding="utf-8",
    )

    result = run_cli(["pull", "--locale", "sl", "--locale", "de", "--json"], base_env)

    assert result.exit_code == 2
    payload = result.json()
    assert "error" in payload["sl"]
    assert str(_sl_file(repo_dir)) in payload["sl"]["error"]
    assert payload["de"]["written"] == 1
    assert _read(_de_file(repo_dir))["de.key"]["message"] == "Deutsch"


# -- 10. per-locale isolation --------------------------------------------------


def test_one_locale_404s_the_other_still_pulls_and_exit_code_is_2(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "de")  # no job registered for "sl"
    fake_taia.set_translation(PROJECT_ID, "de.key", "de", "Deutsch", status="approved")

    result = run_cli(["pull", "--locale", "sl", "--locale", "de", "--json"], base_env)

    assert result.exit_code == 2
    payload = result.json()
    assert "error" in payload["sl"]
    assert "No job for target language sl" in payload["sl"]["error"]
    assert payload["de"]["written"] == 1
    assert _read(_de_file(repo_dir))["de.key"]["message"] == "Deutsch"

    state = _read(_state_path(repo_dir))
    assert "sl" not in state["projects"].get(PROJECT_ID, {})
    assert "de" in state["projects"][PROJECT_ID]


# -- 11. corrupt state file ----------------------------------------------------


def test_corrupt_state_file_degrades_to_full_download_with_warning(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "some.key", "sl", "Vrednost", status="approved")

    state_dir = repo_dir / ".taia-strings"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "state.json").write_text("{not valid json", encoding="utf-8")

    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 0
    assert "warning" in result.stderr.lower()
    assert _read(_sl_file(repo_dir))["some.key"]["message"] == "Vrednost"


def test_version_1_state_file_is_discarded_with_a_warning(base_env, repo_dir, run_cli, fake_taia):
    """Nothing has shipped, so there's no migration: a version-1 (or any
    other unrecognised version) file is simply discarded, same as a corrupt
    one -- "no state" is always safe, it just costs a full download.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "some.key", "sl", "Vrednost", status="approved")

    state_dir = repo_dir / ".taia-strings"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "state.json").write_text(
        json.dumps({"version": 1, "cursors": {PROJECT_ID: {"sl": 999}}}), encoding="utf-8"
    )

    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 0
    assert "warning" in result.stderr.lower()
    assert "version" in result.stderr.lower()
    assert _read(_sl_file(repo_dir))["some.key"]["message"] == "Vrednost"
    # It was treated as no state at all, not as a stale cursor of 999.
    export_requests = [p for _, p, _ in fake_taia.request_log if "export" in p]
    assert "since_version" not in export_requests[-1]


# -- 14. --dry-run --------------------------------------------------------------


def test_pull_dry_run_requests_but_writes_no_file_and_no_cursor(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "some.key", "sl", "Vrednost", status="approved")
    path = _sl_file(repo_dir)
    before = path.read_bytes()

    result = run_cli(["pull", "--locale", "sl", "--dry-run", "--json"], base_env)

    assert result.exit_code == 0
    export_requests = [r for r in fake_taia.request_log if "export" in r[1]]
    assert export_requests  # it does request
    assert path.read_bytes() == before  # but writes nothing
    assert not _state_path(repo_dir).is_file()  # and saves no cursor


# -- 15. --json emits exactly one parseable object ----------------------------


def test_pull_json_emits_exactly_one_parseable_object(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")

    result = run_cli(["pull", "--locale", "sl", "--json"], base_env)

    assert result.exit_code == 0
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert "sl" in payload


# -- 16. a delta with nothing for THIS language is a delta, not "unchanged" --


def test_delta_with_nothing_for_this_language_is_not_unchanged(
    base_env, repo_dir, run_cli, fake_taia
):
    """The real server (see /tmp/strings_staging.py export_translations)
    returns `unchanged: true` ONLY when the caller's cursor is already at or
    past the project's current translation_version. An edit in a language we
    didn't pull still bumps that shared counter, so our next pull for THIS
    language gets back a delta envelope with nothing in it for us, not
    `unchanged: true`. The old fake collapsed that case into `unchanged`,
    which hid it entirely.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.add_job(PROJECT_ID, "de")

    # Baseline pull for sl: nothing exists yet, cursor lands at version 0.
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0

    path = _sl_file(repo_dir)
    before_bytes = path.read_bytes()

    # A de-only change bumps the shared project version; sl gets nothing.
    fake_taia.set_translation(PROJECT_ID, "de.only", "de", "Wert", status="approved")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    payload = r.json()["sl"]
    assert payload.get("unchanged") is not True
    assert payload["delta"] is True
    assert payload["written"] == 0
    assert payload["reported_removed"] == 0
    assert payload["not_ready"] == 0

    # The file itself is untouched: there was nothing to write.
    assert path.read_bytes() == before_bytes

    # But the delta WAS handled (not skipped): the cursor advanced to the
    # project's new version, so a later sl-only change is still seen as a
    # delta rather than mistakenly re-requesting a full export.
    assert _cursor(repo_dir, "sl") == fake_taia.current_version(PROJECT_ID)


# -- 18. pull with no locales at all is a config error, not an API error -----


def test_pull_with_no_locales_is_a_config_error(base_env, repo_dir, run_cli, fake_taia):
    """Nothing to pull is a usage mistake (missing --locale / `locales` in
    taia-strings.toml), not something the API refused -- it must exit `1`,
    not `2`.
    """
    result = run_cli(["pull"], base_env)

    assert result.exit_code == 1
    assert "No locales" in result.stderr


# -- 19. --preview never advances the stored cursor ----------------------------


def test_preview_pull_leaves_the_stored_cursor_untouched(
    base_env, repo_dir, run_cli, fake_taia
):
    """`--preview` shares the same (project, locale) state entry as a plain
    pull. If it advanced the cursor, a string that was still draft at
    preview time and never changes again afterwards would never be
    mentioned in a later plain delta, so its unapproved text would stay in
    the production file permanently.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)  # establishes a real cursor
    assert r.exit_code == 0
    cursor_before = _cursor(repo_dir, "sl")

    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")

    r = run_cli(["pull", "--locale", "sl", "--preview", "--json"], base_env)
    assert r.exit_code == 0
    assert _read(_sl_file(repo_dir))["draft.key"]["message"] == "Osnutek"

    cursor_after = _cursor(repo_dir, "sl")
    assert cursor_after == cursor_before

    # A later plain pull must still see draft.key change once it moves,
    # because --preview never advanced the cursor a plain pull relies on.
    # Approved with different text, so the assertion can only pass if the
    # plain pull actually saw the change.
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Odobren osnutek", status="approved")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert _read(_sl_file(repo_dir))["draft.key"]["message"] == "Odobren osnutek"


# -- 20. --preview never deletes anything, now or later (Q-80, taia-ops #318)


def test_plain_pull_never_removes_a_preview_written_draft(
    base_env, repo_dir, run_cli, fake_taia
):
    """Decided: the tool only adds and overwrites. A draft that --preview
    wrote stays in the file after a later plain pull; removing it is the
    operator's job, which the preview's own warning says.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0

    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")
    r = run_cli(["pull", "--locale", "sl", "--preview", "--json"], base_env)
    assert r.exit_code == 0

    for flags in ([], ["--full"]):
        r = run_cli(["pull", "--locale", "sl", "--json", *flags], base_env)
        assert r.exit_code == 0
        assert "deleted" not in r.json()["sl"]
        data = _read(_sl_file(repo_dir))
        assert data["draft.key"]["message"] == "Osnutek"
        assert data["approved.key"]["message"] == "Odobreno"


def test_preview_then_reopen_never_deletes_a_delivered_translation(
    base_env, repo_dir, run_cli, fake_taia
):
    """The round-3 defect, end to end: an approved string is delivered, a
    preview runs, a translator reopens the string in the editor (the server
    marks it draft, so it drops out of the approved export), and tonight's
    plain pull used to delete it from the customer's site.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "live.key", "sl", "Dostavljeno", status="approved")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert _read(_sl_file(repo_dir))["live.key"]["message"] == "Dostavljeno"

    # --full spells out what --preview now does anyway; on the old code it
    # is what made the preview record live.key instead of answering
    # `unchanged` off the plain pull's cursor.
    r = run_cli(["pull", "--locale", "sl", "--preview", "--full", "--json"], base_env)
    assert r.exit_code == 0

    fake_taia.reopen(PROJECT_ID, "live.key", "sl")

    for flags in ([], ["--full"]):
        r = run_cli(["pull", "--locale", "sl", "--json", *flags], base_env)
        assert r.exit_code == 0
        assert "live.key" in _read(_sl_file(repo_dir))


def test_preview_and_plain_pull_never_remove_a_hand_written_key(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")

    path = _sl_file(repo_dir)
    existing = _read(path)
    existing["hand.written.key"] = {"message": "Written by a person, not the CLI"}
    path.write_text(json.dumps(existing), encoding="utf-8")

    r = run_cli(["pull", "--locale", "sl", "--preview", "--json"], base_env)
    assert r.exit_code == 0
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0

    assert _read(path)["hand.written.key"]["message"] == "Written by a person, not the CLI"


def test_preview_ignores_the_cursor_a_plain_pull_saved(
    base_env, repo_dir, run_cli, fake_taia
):
    """If --preview sent the plain pull's cursor, the server would answer
    `unchanged` whenever a plain pull ran after the last change in Taia,
    which with a nightly CI pull is most of the time, and the preview would
    show no drafts at all.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)  # cursor now at the latest version
    assert r.exit_code == 0
    assert "draft.key" not in _read(_sl_file(repo_dir))

    r = run_cli(["pull", "--locale", "sl", "--preview", "--json"], base_env)
    assert r.exit_code == 0
    assert r.json()["sl"].get("unchanged") is not True
    assert _read(_sl_file(repo_dir))["draft.key"]["message"] == "Osnutek"
    export_requests = [p for _, p, _ in fake_taia.request_log if "export" in p]
    assert "since_version" not in export_requests[-1]


def test_preview_prints_every_key_it_wrote_and_leaves_state_alone(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "a.key", "sl", "A", status="approved")
    fake_taia.set_translation(PROJECT_ID, "b.key", "sl", "B", status="draft")

    r = run_cli(["pull", "--locale", "sl", "--preview"], base_env)
    assert r.exit_code == 0
    assert "--preview wrote 2 key(s)" in r.stderr
    assert "'a.key', 'b.key'" in r.stderr
    assert "will not remove them" in r.stderr
    assert not _state_path(repo_dir).exists()


def test_preview_warning_names_the_first_keys_and_counts_the_rest(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    for i in range(25):
        fake_taia.set_translation(PROJECT_ID, f"k{i:02d}", "sl", f"T{i}", status="draft")

    r = run_cli(["pull", "--locale", "sl", "--preview"], base_env)
    assert r.exit_code == 0
    assert "--preview wrote 25 key(s)" in r.stderr
    assert "'k19'" in r.stderr
    assert "'k20'" not in r.stderr
    assert "and 5 more" in r.stderr


def test_preview_dry_run_writes_nothing(base_env, repo_dir, run_cli, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")
    before = _sl_file(repo_dir).read_text(encoding="utf-8")

    r = run_cli(["pull", "--locale", "sl", "--preview", "--dry-run", "--json"], base_env)
    assert r.exit_code == 0
    assert r.json()["sl"]["written"] == 1
    assert _sl_file(repo_dir).read_text(encoding="utf-8") == before
    assert not _state_path(repo_dir).exists()


def test_old_state_file_with_preview_keys_deletes_nothing(
    base_env, repo_dir, run_cli, fake_taia
):
    """A state.json written by the earlier design still carries
    `preview_keys`. It must load, keep its cursor, and never trigger a
    deletion of the keys it names.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "live.key", "sl", "Dostavljeno", status="approved")
    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    cursor = _cursor(repo_dir, "sl")

    raw = _read(_state_path(repo_dir))
    raw["projects"][PROJECT_ID]["sl"]["preview_keys"] = ["live.key"]
    _state_path(repo_dir).write_text(json.dumps(raw), encoding="utf-8")
    fake_taia.reopen(PROJECT_ID, "live.key", "sl")

    r = run_cli(["pull", "--locale", "sl", "--json"], base_env)
    assert r.exit_code == 0
    assert "live.key" in _read(_sl_file(repo_dir))
    export_requests = [p for _, p, _ in fake_taia.request_log if "export" in p]
    assert f"since_version={cursor}" in export_requests[-1]
