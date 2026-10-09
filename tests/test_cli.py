"""`cli.main`'s own catch-all: exit code 4 for a genuine bug (distinct from
2, an API failure), and `TAIA_STRINGS_TRACEBACK=1` re-raising instead of
swallowing it, so a customer can actually produce something reportable.
"""

from __future__ import annotations

import pytest

import taia_strings.cli as cli_mod


def test_unexpected_exception_exits_4_not_2(monkeypatch):
    def _boom(args, env):
        raise RuntimeError("bug: this should never happen")

    monkeypatch.setattr(cli_mod, "resolve_config", _boom)

    code = cli_mod.main(["status", "--locale", "sl"])

    assert code == 4


def test_unexpected_exception_prints_one_line_naming_the_type_not_the_message(
    monkeypatch, capsys
):
    def _boom(args, env):
        raise RuntimeError("a message that should not leak")

    monkeypatch.setattr(cli_mod, "resolve_config", _boom)

    cli_mod.main(["status", "--locale", "sl"])

    err = capsys.readouterr().err
    assert "RuntimeError" in err
    assert "a message that should not leak" not in err


def test_traceback_env_var_reraises_instead_of_swallowing(monkeypatch):
    def _boom(args, env):
        raise RuntimeError("reportable")

    monkeypatch.setattr(cli_mod, "resolve_config", _boom)
    monkeypatch.setenv("TAIA_STRINGS_TRACEBACK", "1")

    with pytest.raises(RuntimeError, match="reportable"):
        cli_mod.main(["status", "--locale", "sl"])


def test_without_traceback_env_var_it_does_not_reraise(monkeypatch):
    def _boom(args, env):
        raise RuntimeError("swallowed")

    monkeypatch.setattr(cli_mod, "resolve_config", _boom)
    monkeypatch.delenv("TAIA_STRINGS_TRACEBACK", raising=False)

    code = cli_mod.main(["status", "--locale", "sl"])

    assert code == 4
