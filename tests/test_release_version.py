"""ci/check_release_version.py: the publish jobs' guard against mismatched versions."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "check_release_version", ROOT / "ci" / "check_release_version.py"
)
crv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(crv)


def _tree(tmp_path: Path, py="1.2.3", init="1.2.3", js="1.2.3") -> Path:
    (tmp_path / "taia_strings").mkdir()
    (tmp_path / "js").mkdir()
    (tmp_path / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{py}"\n')
    (tmp_path / "taia_strings" / "__init__.py").write_text(f'__version__ = "{init}"\n')
    (tmp_path / "js" / "package.json").write_text(json.dumps({"version": js}))
    return tmp_path


def test_matching_versions_pass(tmp_path):
    assert crv.check("v1.2.3", _tree(tmp_path)) == []


def test_release_candidate_passes_when_written_the_same_everywhere(tmp_path):
    root = _tree(tmp_path, py="1.2.3-rc.1", init="1.2.3-rc.1", js="1.2.3-rc.1")
    assert crv.check("v1.2.3-rc.1", root) == []


@pytest.mark.parametrize("field", ["py", "init", "js"])
def test_any_one_mismatch_fails(tmp_path, field):
    root = _tree(tmp_path, **{field: "1.2.4"})
    problems = crv.check("v1.2.3", root)
    assert len(problems) == 1
    assert "1.2.4" in problems[0] and "1.2.3" in problems[0]


@pytest.mark.parametrize("tag", [
        "", "1.2.3", "v1.2", "release-1.2.3", "v1.2.3 ", "v1.2.3.4", "v1.2.3.",
        "v01.2.3", "v1.2.3rc1", "v1.2.3-beta", "v1.2.3-rc.01", "v1.2.3\n",
    ])
def test_non_release_tags_fail(tmp_path, tag):
    assert crv.check(tag, _tree(tmp_path)) != []


def test_repo_versions_agree_with_each_other():
    # The real files: a release tag can only pass if all three already agree.
    versions = set(crv.read_versions(ROOT).values())
    assert len(versions) == 1, versions


def test_main_exit_codes(tmp_path):
    # main() reads the tree the script sits in, so run a copy placed inside a fake tree.
    _tree(tmp_path)
    script = tmp_path / "ci" / "check_release_version.py"
    script.parent.mkdir()
    shutil.copy(ROOT / "ci" / "check_release_version.py", script)
    spec = importlib.util.spec_from_file_location("crv_copy", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["x", "v1.2.3"]) == 0
    assert mod.main(["x", "v9.9.9"]) == 1
    assert mod.main(["x"]) == 2
