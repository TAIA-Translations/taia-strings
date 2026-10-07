"""The acceptance criterion: push the committed Docusaurus fixtures to a fake
Taia, translate and approve some strings server-side, pull `sl` and `de`
back, and check the resulting `code.json` files are exactly right.

Runs against a copy of `fixtures/docusaurus/` (the `repo_dir` fixture), never
the committed originals, so this test can never mutate what ships with the
package.
"""

from __future__ import annotations

import json

from .conftest import PROJECT_ID


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_full_push_pull_round_trip_on_the_committed_fixtures(
    base_env, repo_dir, run_cli, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.add_job(PROJECT_ID, "de")

    en_before = _read(repo_dir / "i18n" / "en" / "code.json")
    sl_before = _read(repo_dir / "i18n" / "sl" / "code.json")

    # --- push --------------------------------------------------------------
    push_result = run_cli(["push", "--json"], base_env)
    assert push_result.exit_code == 0, push_result.stderr
    push_payload = push_result.json()
    # Two jobs registered (sl, de): the real server counts created/updated
    # per (key, language), so a brand-new key creates one TU per job.
    assert push_payload["created"] == len(en_before) * 2
    assert push_payload["skipped"] == []

    # --- translate + approve some strings, server-side, for both locales ---
    # sl: fill in everything push sent that sl doesn't already have locally,
    # approve all of it. de: approve only a subset, so the round trip also
    # proves an untouched key stays untouched and de starts from nothing.
    sl_translations = {
        "homepage.title": "Prevedi karkoli",       # matches what's already local
        "homepage.subtitle": (
            "AI prevajanje, tvoji urejevalniki in strokovni prevajalci na enem mestu."
        ),
        "nav.pricing": "Cenik",
        "nav.docs": "Docs",
        "cta.getStarted": "Začni",
        "cta.bookADemo": "Rezerviraj predstavitev",
        "footer.rights": "© Taia Translations Ltd. Vse pravice pridržane.",
        "editor.tagWarning": "Oznake tega segmenta se ne ujemajo z izvirnikom.",
        "editor.approve": "Odobri",
        "onboarding.welcome": "Vse pripravljeno. Prevedimo tvojo prvo datoteko.",
        "billing.vatNotice": "Cene ne vključujejo DDV, razen če ni drugače navedeno.",
        # support.contactUs deliberately left untranslated -> lands in not_ready
    }
    for key, text in sl_translations.items():
        fake_taia.set_translation(PROJECT_ID, key, "sl", text, status="approved")

    de_translations = {
        "homepage.title": "Übersetze alles",
        "homepage.subtitle": (
            "KI-Übersetzung, eigene Editoren und professionelle Linguisten an einem Ort."
        ),
        "nav.pricing": "Preise",
        "cta.getStarted": "Loslegen",
        "footer.rights": "© Taia Translations Ltd. Alle Rechte vorbehalten.",
    }
    for key, text in de_translations.items():
        fake_taia.set_translation(PROJECT_ID, key, "de", text, status="approved")
    # one string translated but not yet approved for de: must not appear
    fake_taia.set_translation(PROJECT_ID, "nav.docs", "de", "Dokumente (Entwurf)", status="draft")

    # --- pull both locales ---------------------------------------------------
    pull_result = run_cli(["pull", "--locale", "sl", "--locale", "de", "--json"], base_env)
    assert pull_result.exit_code == 0, pull_result.stderr
    report = pull_result.json()
    assert report["sl"]["written"] == len(sl_translations)
    assert report["de"]["written"] == len(de_translations)

    sl_after = _read(repo_dir / "i18n" / "sl" / "code.json")
    de_after = _read(repo_dir / "i18n" / "de" / "code.json")

    # -- sl: approved translations written, description preserved -----------
    for key, text in sl_translations.items():
        assert sl_after[key]["message"] == text
    # description on homepage.title was already local and must survive
    assert sl_after["homepage.title"]["description"] == sl_before["homepage.title"]["description"]
    # max_length on editor.tagWarning is an en-only field, but if sl ever
    # carried it, pulling a new message must not have dropped it -- it
    # didn't exist locally for sl in the fixture, so it must still be
    # absent, not invented:
    assert "max_length" not in sl_after.get("editor.tagWarning", {})
    # the never-translated key is untouched (still absent, not invented)
    assert "support.contactUs" not in sl_after
    # a pre-existing sl key untouched by this round has kept its old value
    # (present before the pull, not part of sl_translations' server update
    # set at all): nav.docs was already "Docs" locally and also got pushed
    # the same text server-side, so it's simply confirmed unchanged.
    assert sl_after["nav.docs"]["message"] == "Docs"

    # -- de: filled from an empty object, non-ASCII intact -------------------
    for key, text in de_translations.items():
        assert de_after[key]["message"] == text
    # the draft (unapproved) de string must not have been written
    assert "nav.docs" not in de_after
    # non-ASCII actually round-tripped through the file on disk, not just
    # through the in-memory dict
    raw_de_text = (repo_dir / "i18n" / "de" / "code.json").read_text(encoding="utf-8")
    assert "Übersetze alles" in raw_de_text
    assert "\\u" not in raw_de_text

    # --- second pull: nothing changed, nothing written ----------------------
    sl_path = repo_dir / "i18n" / "sl" / "code.json"
    de_path = repo_dir / "i18n" / "de" / "code.json"
    sl_bytes_before = sl_path.read_bytes()
    de_bytes_before = de_path.read_bytes()

    second_pull = run_cli(["pull", "--locale", "sl", "--locale", "de", "--json"], base_env)
    assert second_pull.exit_code == 0
    second_report = second_pull.json()
    assert second_report["sl"]["unchanged"] is True
    assert second_report["de"]["unchanged"] is True
    assert sl_path.read_bytes() == sl_bytes_before
    assert de_path.read_bytes() == de_bytes_before
