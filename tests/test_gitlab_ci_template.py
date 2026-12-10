"""The GitLab CI template (ci/taia-strings-pull.gitlab-ci.yml), run without GitLab (taia-ops #782).

The job's `script:` entries run in one bash with errexit, the way a GitLab shell executor runs
them. The `pip install` line is skipped (the real CLI from this checkout is on PATH), `curl` is
a recording shim, and `git push` to the GitLab URL is redirected to a local bare repository.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from .conftest import API_KEY, FIXTURES_DIR, PROJECT_ID

ROOT = Path(__file__).parent.parent
TEMPLATE = yaml.safe_load(
    (ROOT / "ci" / "taia-strings-pull.gitlab-ci.yml").read_text(encoding="utf-8")
)
JOB = TEMPLATE[".taia-strings-pull"]
JSON_FIXTURES = ROOT / "fixtures" / "json"
HOST = "gitlab.example"
PROJECT_PATH = "acme/site"
JOB_ID = "777"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _make_repo(tmp_path: Path, populate) -> Path:
    """A git repo with `populate(repo)` committed on main and pushed to a bare origin."""
    repo = tmp_path / "repo"
    repo.mkdir()
    populate(repo)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", "-q", "--bare", str(origin)],
                   check=True)
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", "-q"], cwd=repo, check=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "push", "-q", str(origin), "HEAD:main")
    return repo


@pytest.fixture
def json_repo(tmp_path):
    """A repo using the generic json format: locale files at the root, not under i18n/."""
    def populate(repo: Path) -> None:
        shutil.copy(JSON_FIXTURES / "nested" / "en.json", repo / "en.json")
        (repo / "taia-strings.toml").write_text(
            'format = "json"\npath = "{locale}.json"\nlocales = ["de"]\n', encoding="utf-8"
        )
    return _make_repo(tmp_path, populate)


@pytest.fixture
def po_repo(tmp_path):
    """A repo using the po format: en.po and de.po at the root."""
    def populate(repo: Path) -> None:
        for name in ("en.po", "de.po"):
            shutil.copy(ROOT / "fixtures" / "po" / "basic" / name, repo / name)
        (repo / "taia-strings.toml").write_text(
            'format = "po"\nlocales = ["de"]\n', encoding="utf-8"
        )
    return _make_repo(tmp_path, populate)


@pytest.fixture
def docusaurus_repo(tmp_path):
    """A Docusaurus site in `site/`, pointed at with TAIA_STRINGS_DIR."""
    def populate(repo: Path) -> None:
        shutil.copytree(FIXTURES_DIR, repo / "site")
        (repo / "taia-strings.toml").write_text('locales = ["sl"]\n', encoding="utf-8")
    return _make_repo(tmp_path, populate)


class Curl:
    """A fake `curl` that records its arguments, one JSON line per call."""

    def __init__(self, root: Path):
        self.bin = root / "shim-bin"
        self.bin.mkdir()
        self.log = root / "curl-calls.jsonl"
        path = self.bin / "curl"
        path.write_text(
            "#!/usr/bin/env bash\n"
            "python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' \"$@\" "
            f">> {self.log}\n"
        )
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line]


@pytest.fixture
def curl(tmp_path):
    return Curl(tmp_path)


def _script() -> str:
    """The job's script entries, minus the `pip install` (the CLI under test is already here)."""
    lines = [entry for entry in JOB["script"] if not entry.lstrip().startswith("pip install")]
    assert len(lines) == len(JOB["script"]) - 1, "expected exactly one pip install line"
    return "\n".join(lines) + "\n"


def _run_job(repo: Path, tmp_path: Path, curl: Curl, fake_taia, **variables: str):
    venv_bin = str(Path(sys.executable).parent)
    origin = tmp_path / "origin.git"
    env = {
        "PATH": os.pathsep.join([str(curl.bin), venv_bin, os.environ.get("PATH", "")]),
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        # The job pushes to https://$CI_SERVER_HOST/$CI_PROJECT_PATH.git; send that to origin.
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{origin}.insteadOf",
        "GIT_CONFIG_VALUE_0": f"https://{HOST}/{PROJECT_PATH}.git",
        "CI_SERVER_HOST": HOST,
        "CI_PROJECT_PATH": PROJECT_PATH,
        "CI_PROJECT_ID": "42",
        "CI_JOB_ID": JOB_ID,
        "CI_DEFAULT_BRANCH": "main",
        "TAIA_API_KEY": API_KEY,
        "TAIA_PROJECT_ID": PROJECT_ID,
        "TAIA_BASE_URL": fake_taia.base_url,
        "TAIA_STRINGS_PUSH_TOKEN": "push-token",
        **variables,
    }
    script = tmp_path / "job.sh"
    script.write_text(_script())
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)],
        cwd=repo, env=env, capture_output=True, text=True, timeout=120,
    )


def _pushed_branches(tmp_path: Path) -> list[str]:
    out = _git(tmp_path, "--git-dir", str(tmp_path / "origin.git"), "branch", "--list")
    return [b for b in out.split() if b.startswith("taia-strings-pull-")]


def _show(tmp_path: Path, ref: str, path: str) -> str:
    return _git(tmp_path, "--git-dir", str(tmp_path / "origin.git"), "show", f"{ref}:{path}")


def _merge_request(call: list[str]) -> dict[str, str]:
    data = {}
    for flag, value in zip(call, call[1:], strict=False):
        if flag in ("--data", "--data-urlencode"):
            key, _, val = value.partition("=")
            data[key] = val
    return data


def test_a_json_format_pull_opens_a_merge_request(json_repo, tmp_path, curl, fake_taia):
    """The bug: only Docusaurus writes under i18n/, so every other format's pull was dropped."""
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "de", "Start", status="approved")

    proc = _run_job(json_repo, tmp_path, curl, fake_taia)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Nothing changed." not in proc.stdout
    branch = f"taia-strings-pull-{JOB_ID}"
    assert _pushed_branches(tmp_path) == [branch]
    assert json.loads(_show(tmp_path, branch, "de.json"))["nav"]["home"] == "Start"
    # The cursor rides along in the same commit, so the next run starts from it.
    assert json.loads(_show(tmp_path, branch, ".taia-strings/state.json"))
    [call] = curl.calls()
    assert call[-1] == f"https://{HOST}/api/v4/projects/42/merge_requests"
    assert _merge_request(call)["source_branch"] == branch
    assert _merge_request(call)["target_branch"] == "main"


def test_a_po_format_pull_opens_a_merge_request(po_repo, tmp_path, curl, fake_taia):
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(
        PROJECT_ID, "Error: Out of memory.\n", "de", "Kein Speicher mehr\n", status="approved"
    )

    proc = _run_job(po_repo, tmp_path, curl, fake_taia)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    branch = f"taia-strings-pull-{JOB_ID}"
    assert "Kein Speicher mehr" in _show(tmp_path, branch, "de.po")
    assert len(curl.calls()) == 1


def test_a_docusaurus_pull_in_a_subdirectory_still_opens_one(
    docusaurus_repo, tmp_path, curl, fake_taia
):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")

    proc = _run_job(docusaurus_repo, tmp_path, curl, fake_taia, TAIA_STRINGS_DIR="site")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    branch = f"taia-strings-pull-{JOB_ID}"
    written = json.loads(_show(tmp_path, branch, "site/i18n/sl/code.json"))
    assert written["approved.key"]["message"] == "Odobreno"
    assert len(curl.calls()) == 1


def test_a_cursor_only_change_opens_nothing(json_repo, tmp_path, curl, fake_taia):
    """A change in a language this repo does not pull still moves the shared cursor."""
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.add_job(PROJECT_ID, "fr")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "fr", "Accueil", status="approved")

    proc = _run_job(json_repo, tmp_path, curl, fake_taia)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (json_repo / ".taia-strings" / "state.json").exists()  # the cursor did move
    assert "Nothing changed." in proc.stdout
    assert curl.calls() == []
    assert _pushed_branches(tmp_path) == []


def test_a_cursor_in_the_strings_dir_is_ignored_too(docusaurus_repo, tmp_path, curl, fake_taia):
    """A pull that moves only site/.taia-strings/ (a language this repo doesn't pull)."""
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.add_job(PROJECT_ID, "fr")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "fr", "Approuvé", status="approved")

    proc = _run_job(docusaurus_repo, tmp_path, curl, fake_taia, TAIA_STRINGS_DIR="site")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (docusaurus_repo / "site" / ".taia-strings" / "state.json").exists()
    assert "Nothing changed." in proc.stdout
    assert curl.calls() == []


def test_a_tracked_cursor_that_moved_opens_nothing(json_repo, tmp_path, curl, fake_taia):
    """Once the first merge request is merged the cursor is tracked; a move alone is no change."""
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "de", "Start", status="approved")
    assert _run_job(json_repo, tmp_path, curl, fake_taia).returncode == 0
    _git(json_repo, "checkout", "-q", "main")
    _git(json_repo, "merge", "-q", f"taia-strings-pull-{JOB_ID}")
    fake_taia.add_job(PROJECT_ID, "fr")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "fr", "Accueil", status="approved")

    proc = _run_job(json_repo, tmp_path, curl, fake_taia, CI_JOB_ID="778")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _git(json_repo, "status", "--porcelain") == " M .taia-strings/state.json\n"
    assert "Nothing changed." in proc.stdout
    assert len(curl.calls()) == 1  # only the first run's merge request
    assert _pushed_branches(tmp_path) == [f"taia-strings-pull-{JOB_ID}"]


def test_a_dirty_checkout_fails_before_the_pull(json_repo, tmp_path, curl, fake_taia):
    """A file another tool left in the checkout fails the job instead of being committed."""
    (json_repo / ".cache").mkdir()
    (json_repo / ".cache" / "wheel.json").write_text("{}")
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "de", "Start", status="approved")

    proc = _run_job(json_repo, tmp_path, curl, fake_taia)

    assert proc.returncode != 0
    assert "already had changes before the pull" in proc.stdout
    assert not (json_repo / "de.json").exists()  # the pull never ran
    assert curl.calls() == []
    assert _pushed_branches(tmp_path) == []


def test_a_failing_git_status_fails_the_job(json_repo, tmp_path, curl, fake_taia):
    """A strings dir git can't look at must not read as "Nothing changed." and a green job."""
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "nav.home", "de", "Start", status="approved")
    outside = tmp_path / "outside"
    shutil.copytree(json_repo, outside, ignore=shutil.ignore_patterns(".git"))

    proc = _run_job(json_repo, tmp_path, curl, fake_taia, TAIA_STRINGS_DIR=str(outside))

    assert proc.returncode != 0
    assert "Nothing changed." not in proc.stdout
    assert curl.calls() == []


def test_pip_caches_outside_the_checkout():
    """A command-line flag, so no PIP_CACHE_DIR from CI/CD settings can move it back inside."""
    [pip] = [entry for entry in JOB["script"] if entry.lstrip().startswith("pip install")]
    assert " --cache-dir /tmp/pip-cache " in pip


def test_the_job_downloads_no_artifacts_and_restores_no_cache():
    """The gate commits anything new in the checkout, so nothing but the pull may land there."""
    assert JOB["dependencies"] == []
    assert JOB["cache"] == []


def test_pip_installs_the_pinned_version_from_pypi():
    import re

    [pip] = [entry for entry in JOB["script"] if entry.lstrip().startswith("pip install")]
    assert '"taia-strings==${TAIA_STRINGS_VERSION}"' in pip
    assert "git+" not in pip
    pyproject = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    version = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    assert JOB["variables"]["TAIA_STRINGS_VERSION"] == version


def test_the_template_needs_no_install_token():
    text = (Path(__file__).parent.parent / "ci" / "taia-strings-pull.gitlab-ci.yml").read_text()
    for name in ("TAIA_STRINGS_INSTALL_TOKEN", "TAIA_STRINGS_INSTALL_USER", "TAIA_STRINGS_REF"):
        assert name not in text
