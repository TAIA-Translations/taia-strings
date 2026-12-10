"""Refuse to publish unless the release tag and all three version fields agree.

Run by the publish jobs in .gitlab-ci.yml on a tag pipeline:

    python3 ci/check_release_version.py "$CI_COMMIT_TAG"

The tag must be vX.Y.Z or a release candidate vX.Y.Z-rc.N (no leading zeros, written
the same way in every file: npm only accepts semver), and its version must equal the
one in pyproject.toml, taia_strings/__init__.py and js/package.json. A mismatch would
publish a PyPI package and an npm package that claim different versions, or a version
that no tag points at, and neither registry lets you reuse a version number afterwards.

Standard library only, so it runs in both the Python and the Node image.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

NUM = r"(?:0|[1-9]\d*)"
TAG_RE = re.compile(rf"v({NUM}\.{NUM}\.{NUM}(?:-rc\.{NUM})?)")


def read_versions(root: Path) -> dict[str, str]:
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    init = (root / "taia_strings" / "__init__.py").read_text(encoding="utf-8")
    n = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.MULTILINE)
    package = json.loads((root / "js" / "package.json").read_text(encoding="utf-8"))
    return {
        "pyproject.toml": m.group(1) if m else "",
        "taia_strings/__init__.py": n.group(1) if n else "",
        "js/package.json": str(package.get("version", "")),
    }


def check(tag: str, root: Path) -> list[str]:
    """Return the problems found; an empty list means the release may go out."""
    t = TAG_RE.fullmatch(tag or "")
    if not t:
        return [f"tag {tag!r} is not a release tag like v1.2.3 or v1.2.3-rc.1"]
    want = t.group(1)
    return [
        f"{name} says {have or '(nothing)'}, the tag says {want}"
        for name, have in read_versions(root).items()
        if have != want
    ]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_release_version.py <tag>", file=sys.stderr)
        return 2
    problems = check(argv[1], Path(__file__).resolve().parent.parent)
    for p in problems:
        print(f"Version mismatch: {p}", file=sys.stderr)
    if problems:
        print("Fix the versions on staging, release to master, and tag again.", file=sys.stderr)
        return 1
    print(f"Versions agree with {argv[1]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
