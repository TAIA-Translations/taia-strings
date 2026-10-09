"""The API key must never appear in any output: stdout, stderr, or an
exception's own text, whether the failure is a server-side API error or a
plain network failure.
"""

from __future__ import annotations

import urllib.error

from .conftest import PROJECT_ID


def test_api_key_never_leaks_on_api_error(base_env, repo_dir, run_cli, fake_taia):
    """Force a real 401 from the fake server and check every surface."""
    bad_env = dict(base_env)
    bad_env["TAIA_API_KEY"] = "wrong-key-should-fail-but-still-not-leak"
    fake_taia.add_job(PROJECT_ID, "sl")

    result = run_cli(["pull", "--locale", "sl"], bad_env)

    assert result.exit_code == 2
    assert "wrong-key-should-fail-but-still-not-leak" not in result.stdout
    assert "wrong-key-should-fail-but-still-not-leak" not in result.stderr


def test_api_key_never_leaks_on_network_error(base_env, repo_dir, run_cli, monkeypatch):
    """Simulate the network itself failing (DNS, refused connection, etc.)."""
    import taia_strings.api as api_mod

    def _boom(req, *a, **kw):
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr(api_mod.urllib.request, "urlopen", _boom)

    env = dict(base_env)
    env["TAIA_API_KEY"] = "super-secret-network-key"

    result = run_cli(["pull", "--locale", "sl"], env)

    assert result.exit_code == 2
    assert "super-secret-network-key" not in result.stdout
    assert "super-secret-network-key" not in result.stderr


def test_api_key_never_leaks_in_exception_text_of_api_error(
    base_env, repo_dir, run_cli, monkeypatch
):
    """Even the raw exception object's own str()/repr() must be clean, in
    case a caller ever logs the exception itself rather than a formatted
    message (the CLI's own error path is covered by the two tests above)."""
    from taia_strings.api import TaiaClient

    client = TaiaClient(base_env["TAIA_BASE_URL"], "totally-secret-value")
    try:
        client.export(PROJECT_ID, language="xx")  # no job registered -> 404
    except Exception as e:  # noqa: BLE001 - deliberately broad, this is the assertion
        assert "totally-secret-value" not in str(e)
        assert "totally-secret-value" not in repr(e)
