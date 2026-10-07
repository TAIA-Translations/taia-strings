from __future__ import annotations

import io
import json
import shutil
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from taia_strings.cli import main as cli_main

from .fake_taia import FakeTaia

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures" / "docusaurus"
API_KEY = "test-api-key"
PROJECT_ID = "proj-1"


@pytest.fixture
def fake_taia():
    server = FakeTaia(api_key=API_KEY)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def repo_dir(tmp_path):
    """A throwaway copy of fixtures/docusaurus/, so tests never mutate the originals."""
    dest = tmp_path / "repo"
    shutil.copytree(FIXTURES_DIR, dest)
    return dest


@pytest.fixture
def base_env(fake_taia, repo_dir):
    """The env vars a real CI job would set; base_url points at the fake server."""
    return {
        "TAIA_API_KEY": API_KEY,
        "TAIA_PROJECT_ID": PROJECT_ID,
        "TAIA_BASE_URL": fake_taia.base_url,
        "TAIA_STRINGS_DIR": str(repo_dir),
    }


class CliResult:
    def __init__(self, exit_code: int, stdout: str, stderr: str):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run_cli(monkeypatch):
    """Invoke the CLI in-process (argv + env), capturing stdout/stderr/exit code.

    Runs `cli.main` directly rather than a subprocess: it exercises the exact
    same code path (argparse, config resolution, urllib against the fake
    server) while keeping tests fast and letting `monkeypatch`/coverage see
    inside it.
    """

    def _run(argv: list[str], env: dict[str, str], cwd: Path | None = None) -> CliResult:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        if cwd is not None:
            monkeypatch.chdir(cwd)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return CliResult(code, out.getvalue(), err.getvalue())

    return _run
