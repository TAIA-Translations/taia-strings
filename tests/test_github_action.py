"""The GitHub Action (action.yml) and the example workflow, run without GitHub (taia-ops #765).

Each `run:` step is executed with bash exactly as written in the YAML, with the `${{ ... }}`
expressions in its `env:` and `working-directory:` resolved the way GitHub would resolve them.
`pip` and `gh` are replaced by small recording shims; `taia-strings` is the real CLI from this
checkout, talking to the fake server. `uses:` steps (setup-python, checkout) are GitHub's own
and are skipped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from .conftest import API_KEY, FIXTURES_DIR, PROJECT_ID

ROOT = Path(__file__).parent.parent
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
WORKFLOW = yaml.safe_load(
    (ROOT / "ci" / "taia-strings-pull.github-workflow.yml").read_text(encoding="utf-8")
)
EXPR = re.compile(r"\$\{\{\s*(.+?)\s*\}\}")

def _package_version() -> str:
    match = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert match
    return match.group(1)


def _action_step(step_id_or_name: str) -> dict:
    for step in ACTION["runs"]["steps"]:
        if step.get("id") == step_id_or_name or step.get("name") == step_id_or_name:
            return step
    raise KeyError(step_id_or_name)


def _workflow_step(name: str) -> dict:
    for step in WORKFLOW["jobs"]["pull"]["steps"]:
        if step.get("name") == name:
            return step
    raise KeyError(name)


def _inputs(**given: str) -> dict[str, str]:
    """The action's inputs as GitHub resolves them: given values, else each default."""
    resolved = {name: str(spec.get("default", "")) for name, spec in ACTION["inputs"].items()}
    for name, value in given.items():
        name = name.replace("_", "-")
        assert name in ACTION["inputs"], f"unknown input {name}"
        resolved[name] = value
    return resolved


def _resolve(text: str, context: dict[str, str]) -> str:
    def sub(match: re.Match) -> str:
        expr = match.group(1)
        assert expr in context, f"test has no value for ${{{{ {expr} }}}}"
        return context[expr]

    return EXPR.sub(sub, text)


class Shims:
    """A directory of fake `pip` and `gh` that record their arguments, one JSON line per call."""

    def __init__(self, root: Path):
        self.bin = root / "shim-bin"
        self.bin.mkdir()
        self.log = root / "shim-calls.jsonl"
        for name in ("pip", "gh"):
            path = self.bin / name
            path.write_text(
                "#!/usr/bin/env bash\n"
                f"printf '%s\\n' \"$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "
                f"{name} \"$@\")\" >> {self.log}\n"
            )
            path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def calls(self, name: str) -> list[list[str]]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines() if line]
        return [row[1:] for row in rows if row[0] == name]


@pytest.fixture
def shims(tmp_path):
    return Shims(tmp_path)


def _run_step(step: dict, context: dict[str, str], cwd: Path, shims: Shims, tmp_path: Path,
              extra_env: dict[str, str] | None = None):
    """Run one `run:` step with bash, the way the runner does (`bash -e {0}` for shell: bash)."""
    assert "run" in step, step
    workdir = cwd / _resolve(step.get("working-directory", "."), context)
    output = tmp_path / "github_output"
    output.write_text("")
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir(exist_ok=True)
    venv_bin = str(Path(sys.executable).parent)
    env = {
        "PATH": os.pathsep.join([str(shims.bin), venv_bin, os.environ.get("PATH", "")]),
        "HOME": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_RUN_ID": "4242",
        "GITHUB_RUN_ATTEMPT": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    # The calling job's own variables first, then the step's `env:`, which wins on a runner.
    env.update(extra_env or {})
    for key, value in (step.get("env") or {}).items():
        env[key] = _resolve(str(value), context)
    script = tmp_path / "step.sh"
    script.write_text(step["run"])
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)],
        cwd=workdir, env=env, capture_output=True, text=True, timeout=120,
    )
    outputs = dict(
        line.split("=", 1) for line in output.read_text().splitlines() if "=" in line
    )
    return proc, outputs


def _action_context(**given: str) -> dict[str, str]:
    return {f"inputs.{k}": v for k, v in _inputs(**given).items()}


@pytest.fixture
def site(tmp_path):
    """A git repository with the Docusaurus fixture in `site/` and its taia-strings.toml there."""
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copytree(FIXTURES_DIR, repo / "site")
    (repo / "site" / "taia-strings.toml").write_text('locales = ["sl"]\n')
    origin = tmp_path / "origin.git"
    git = ["git", "-c", "init.defaultBranch=main"]
    subprocess.run([*git, "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    for args in (
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "test"],
        ["remote", "add", "origin", str(origin)],
        ["add", "-A"],
        ["commit", "-q", "-m", "init"],
        ["push", "-q", "origin", "HEAD:main"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    return repo


# --- the action itself -------------------------------------------------------------------


def test_no_run_step_interpolates_an_expression():
    """Inputs reach the shell through env only, so no value can become shell code."""
    steps = ACTION["runs"]["steps"] + WORKFLOW["jobs"]["pull"]["steps"]
    for step in steps:
        if "run" in step:
            assert "${{" not in step["run"], step.get("name")


def test_install_step_installs_from_pypi_at_the_given_version(tmp_path, shims):
    step = _action_step("Install taia-strings")
    proc, _ = _run_step(step, _action_context(version="9.9.9"), tmp_path, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert shims.calls("pip") == [["install", "--quiet", "taia-strings==9.9.9"]]


def test_install_step_defaults_to_the_current_package_version(tmp_path, shims):
    step = _action_step("Install taia-strings")
    proc, _ = _run_step(step, _action_context(), tmp_path, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert shims.calls("pip") == [["install", "--quiet", f"taia-strings=={_package_version()}"]]


def test_the_action_has_no_install_token_inputs():
    assert "install-token" not in ACTION["inputs"]
    assert "install-user" not in ACTION["inputs"]
    assert ACTION["inputs"]["version"]["default"] == _package_version()


def test_the_example_workflow_uses_the_published_action():
    step = _workflow_step("Pull approved translations")
    # Tied to the package version, so a version bump that forgets the workflow fails here.
    assert step["uses"] == f"TAIA-Translations/taia-strings@v{_package_version()}"
    assert "install-token" not in step["with"]


def test_pull_writes_approved_strings_and_reports_the_count(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    fake_taia.set_translation(PROJECT_ID, "draft.key", "sl", "Osnutek", status="draft")
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
    )
    proc, outputs = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    written = json.loads((site / "site" / "i18n" / "sl" / "code.json").read_text())
    assert written["approved.key"]["message"] == "Odobreno"
    assert "draft.key" not in written
    assert outputs["written"] == "1"
    report = Path(outputs["report"])
    assert report.parent == tmp_path / "runner_temp"
    assert json.loads(report.read_text())["sl"]["written"] == 1


def test_push_sends_the_source_and_reports_the_count(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    source = json.loads((FIXTURES_DIR / "i18n" / "en" / "code.json").read_text())
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
        command="push",    )
    proc, outputs = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert int(outputs["pushed"]) == len(source) > 0
    assert "written" not in outputs


def test_args_reach_the_cli(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
        args="--dry-run --full",
    )
    proc, _ = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    written = json.loads((site / "site" / "i18n" / "sl" / "code.json").read_text())
    assert "approved.key" not in written  # --dry-run reached the CLI: nothing was written


def test_missing_api_key_fails_with_the_cli_message(site, tmp_path, shims, fake_taia):
    ctx = _action_context(
        api_key="", project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
    )
    proc, outputs = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 1
    assert "Missing API key" in proc.stderr
    assert "written" not in outputs


def test_wrong_api_key_fails_and_writes_nothing(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    before = (site / "site" / "i18n" / "sl" / "code.json").read_text()
    ctx = _action_context(
        api_key="not-the-key", project_id=PROJECT_ID, base_url=fake_taia.base_url,
        config_path="site",
    )
    proc, _ = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 2
    assert "invalid or missing API key" in proc.stdout + proc.stderr
    assert (site / "site" / "i18n" / "sl" / "code.json").read_text() == before


def test_unknown_command_fails(site, tmp_path, shims, fake_taia):
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
        command="translate",    )
    proc, _ = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 1
    assert "command must be push or pull" in proc.stdout


# --- the example workflow ----------------------------------------------------------------


def _workflow_context(written: str) -> dict[str, str]:
    return {
        "github.token": "gh-token",
        "github.event.repository.default_branch": "main",
        "steps.taia.outputs.written": written,
    }


def _pull_then_open_pr(site, tmp_path, shims, fake_taia):
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
    )
    proc, outputs = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    step = _workflow_step("Open a pull request with the pulled translations")
    return _run_step(step, _workflow_context(outputs["written"]), site, shims, tmp_path)


def test_workflow_uses_the_action_and_runs_on_schedule_and_on_demand():
    triggers = WORKFLOW[True] if True in WORKFLOW else WORKFLOW["on"]  # YAML 1.1 reads `on` as True
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    taia = next(s for s in WORKFLOW["jobs"]["pull"]["steps"] if s.get("id") == "taia")
    assert taia["with"]["command"] == "pull"
    assert WORKFLOW["permissions"] == {"contents": "write", "pull-requests": "write"}


def test_workflow_opens_a_pull_request_when_translations_changed(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")

    proc, _ = _pull_then_open_pr(site, tmp_path, shims, fake_taia)

    assert proc.returncode == 0, proc.stderr
    branch = "taia-strings-pull-4242-1"
    pushed = subprocess.run(
        ["git", "--git-dir", str(tmp_path / "origin.git"), "show",
         f"{branch}:site/i18n/sl/code.json"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert json.loads(pushed)["approved.key"]["message"] == "Odobreno"
    [call] = shims.calls("gh")
    assert call[:2] == ["pr", "create"]
    assert call[call.index("--base") + 1] == "main"
    assert call[call.index("--head") + 1] == branch
    assert "1 strings written" in call[call.index("--body") + 1]


def test_workflow_opens_no_pull_request_when_nothing_new(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    proc, _ = _pull_then_open_pr(site, tmp_path, shims, fake_taia)
    assert proc.returncode == 0, proc.stderr
    # That pull request is merged; the next scheduled run starts from main again.
    subprocess.run(["git", "checkout", "-q", "main"], cwd=site, check=True)
    subprocess.run(["git", "merge", "-q", "taia-strings-pull-4242-1"], cwd=site, check=True)
    # A change in a language this repo does not pull still moves the shared cursor.
    fake_taia.add_job(PROJECT_ID, "de")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "de", "Genehmigt", status="approved")

    proc, _ = _pull_then_open_pr(site, tmp_path, shims, fake_taia)

    assert proc.returncode == 0, proc.stderr
    assert "Nothing changed." in proc.stdout
    assert len(shims.calls("gh")) == 1  # only the first run's pull request
    branches = subprocess.run(
        ["git", "--git-dir", str(tmp_path / "origin.git"), "branch", "--list"],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert branches.count("taia-strings-pull-4242-1") == 1
    assert len([b for b in branches if b.startswith("taia-strings-pull-")]) == 1


def test_workflow_ignores_a_cursor_only_change(site, tmp_path, shims):
    state = site / "site" / ".taia-strings" / "state.json"
    state.parent.mkdir()
    state.write_text('{"cursor": 7}\n')
    step = _workflow_step("Open a pull request with the pulled translations")

    proc, _ = _run_step(step, _workflow_context("0"), site, shims, tmp_path)

    assert proc.returncode == 0, proc.stderr
    assert "Nothing changed." in proc.stdout
    assert shims.calls("gh") == []


def test_an_empty_input_keeps_the_jobs_own_variable(site, tmp_path, shims, fake_taia):
    """base-url left empty: TAIA_BASE_URL set on the calling job still points the CLI."""
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, config_path="site",
    )
    proc, outputs = _run_step(
        _action_step("run"), ctx, site, shims, tmp_path,
        extra_env={"TAIA_BASE_URL": fake_taia.base_url},
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs["written"] == "1"


def test_written_sums_every_locale(site, tmp_path, shims, fake_taia):
    for lang, text in (("sl", "Odobreno"), ("de", "Genehmigt")):
        fake_taia.add_job(PROJECT_ID, lang)
        fake_taia.set_translation(PROJECT_ID, "approved.key", lang, text, status="approved")
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
        args="--locale sl --locale de",
    )
    proc, outputs = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert outputs["written"] == "2"


def test_a_failed_locale_fails_the_step_but_still_reports(site, tmp_path, shims, fake_taia):
    fake_taia.add_job(PROJECT_ID, "sl")
    fake_taia.set_translation(PROJECT_ID, "approved.key", "sl", "Odobreno", status="approved")
    # A locale file the CLI can't read fails that locale alone; sl is still pulled.
    (site / "site" / "i18n" / "de" / "code.json").write_text("{not json")
    ctx = _action_context(
        api_key=API_KEY, project_id=PROJECT_ID, base_url=fake_taia.base_url, config_path="site",
        args="--locale sl --locale de",
    )
    proc, outputs = _run_step(_action_step("run"), ctx, site, shims, tmp_path)
    report = json.loads(Path(outputs["report"]).read_text())
    assert proc.returncode != 0
    assert "error" in report["de"]
    assert outputs["written"] == "1"


def test_workflow_gate_counts_files_outside_i18n_and_ignores_a_root_cursor(site, tmp_path, shims):
    """Not only i18n/: json, po and app formats write elsewhere. A root .taia-strings/ is
    still only the cursor."""
    state = site / ".taia-strings" / "state.json"
    state.parent.mkdir()
    state.write_text('{"cursor": 7}\n')
    step = _workflow_step("Open a pull request with the pulled translations")
    proc, _ = _run_step(step, _workflow_context("0"), site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "Nothing changed." in proc.stdout
    assert shims.calls("gh") == []

    (site / "locales").mkdir()
    (site / "locales" / "sl.json").write_text('{"hello": "Živjo"}\n')
    proc, _ = _run_step(step, _workflow_context("1"), site, shims, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert len(shims.calls("gh")) == 1
