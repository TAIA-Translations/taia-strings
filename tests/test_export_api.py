"""`GET /api/v1/strings/<project_id>/export`: direct wire-contract tests for
two confirmed divergences between the fake and the real server (E2, E4).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .conftest import PROJECT_ID


def _get(fake_taia, query: str):
    req = urllib.request.Request(
        fake_taia.base_url + f"/api/v1/strings/{PROJECT_ID}/export?{query}",
        method="GET",
        headers={"Authorization": "Api-Key test-api-key"},
    )
    return urllib.request.urlopen(req)


def test_non_integer_since_version_is_a_400_not_a_500(fake_taia):
    """The real server does `int(since_version)` inside a try/except that
    400s on `ValueError`. The fake used to let that `ValueError` escape
    uncaught."""
    fake_taia.add_job(PROJECT_ID, "sl")
    try:
        _get(fake_taia, "language=sl&since_version=abc")
        raised = False
    except urllib.error.HTTPError as e:
        raised = True
        assert e.code == 400
        payload = json.loads(e.read())
        assert "since_version" in payload["error"]
    assert raised


def test_unchanged_short_circuits_before_the_no_job_404(fake_taia):
    """On the real server, `since_version_int >= translation_version` is
    checked BEFORE the job lookup, so a locale whose job has since been
    removed still answers `200 unchanged` for as long as nothing else has
    moved the project version -- it only 404s once the version has actually
    advanced past the caller's cursor. The fake used to 404 unconditionally
    whenever the language had no job, even when the caller was already
    caught up.
    """
    fake_taia.add_job(PROJECT_ID, "sl")
    # No translations, no other jobs: project.version is 0, and a caller
    # already at since_version=0 is caught up before any job lookup happens.
    with _get(fake_taia, "language=made-up-language&since_version=0") as resp:
        payload = json.loads(resp.read())
    assert payload["unchanged"] is True

    # Once the version actually moves, the same caller (still at its old
    # cursor) is no longer "caught up", and only THEN does the missing job
    # surface as a 404.
    fake_taia.set_translation(PROJECT_ID, "sl.key", "sl", "Vrednost", status="approved")
    try:
        _get(fake_taia, "language=made-up-language&since_version=0")
        raised = False
    except urllib.error.HTTPError as e:
        raised = True
        assert e.code == 404
    assert raised
