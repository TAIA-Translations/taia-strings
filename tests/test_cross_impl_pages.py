"""`markdown-pages` (taia-ops #683): the Python and JavaScript CLIs behave identically.

Same harness as test_cross_impl.py: both CLIs run as subprocesses against their own copy of the
Python fake server and repo, and requests (raw bytes), stdout, stderr, exit codes and the files
written are compared.
"""

# The shared fixtures are imported from test_cross_impl and then named as test arguments,
# which ruff reads as redefining them.
# ruff: noqa: F811
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from .test_cross_impl import (  # noqa: F401 - fixtures
    PROJECT_ID,
    both,
    env_for,
    pytestmark,
    recorder,
    same_result,
    servers,
    tree,
)

PAGES = {
    "docs/a.md": "---\ntitle: Page A\n---\n\n# Page A\n\nFirst paragraph.\n\nSecond paragraph.\n",
    # Sorts before a.md as a Path ('a' < 'a.md'), after it as a plain string ('.' < '/').
    "docs/a/b.md": "# Nested\n\nČaj, žaba in šola: 😀.\n",
    "docs/guides/c.markdown": "Line one\r\nstill one.\r\n\r\nLine two.\r\n",
    "docs/_partial.md": "Never sent.\n",
    "docs/_shared/d.md": "Never sent either.\n",
    "docs/.hidden.md": "Hidden.\n",
    "docs/notes.txt": "Not a page.\n",
    "docs/c#-intro.md": "Left out: '#' cannot be in a key.\n",
    "docs/UPPER.MD": "# Upper case\n",
}


def _repo(base: Path, name: str) -> Path:
    root = base / name
    for rel, text in PAGES.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode("utf-8"))
    return root


def _pair(tmp_path, servers):
    py_root, js_root = _repo(tmp_path, "py"), _repo(tmp_path, "js")
    py_srv, js_srv = servers(), servers()
    for s in (py_srv, js_srv):
        s.add_job(PROJECT_ID, "de")
        s.add_job(PROJECT_ID, "sl")
    return (py_root, py_srv), (js_root, js_srv)


def _approve(srv, language, only=None, status="approved"):
    for key, seg in list(srv.state._project(PROJECT_ID).segments.items()):
        if only is None or only(key):
            srv.set_translation(PROJECT_ID, key, language, f"[{language}] {seg.source_text}",
                                status=status)


def _run(argv, py, js, cwd_py=None, cwd_js=None):
    (py_root, py_srv), (js_root, js_srv) = py, js
    a, b = both(argv, env_for(py_srv, py_root), env_for(js_srv, js_root), cwd_py, cwd_js)
    same_result(a, b, [py_root, py_srv], [js_root, js_srv], " ".join(argv))
    return a


def test_push_sends_identical_requests_in_the_same_order(tmp_path, servers, recorder):
    py, js = _pair(tmp_path, servers)
    _run(["push", "--format", "markdown-pages", "--json"], py, js)
    half = len(recorder.raw) // 2
    assert recorder.raw[:half] == recorder.raw[half:]
    sent = [json.loads(r)["path"] for r in recorder.raw[:half] if '"content"' in r]
    assert sent == ["UPPER.MD", "a/b.md", "a.md", "guides/c.markdown"]
    # Universal newlines on read, as Python's read_text does.
    assert "\\r" not in "".join(recorder.raw)


def test_push_with_toml_options_and_archive_matches(tmp_path, servers, recorder):
    py, js = _pair(tmp_path, servers)
    for root, _ in (py, js):
        (root / "cfg").mkdir()
        (root / "cfg" / "taia-strings.toml").write_text(
            'format = "markdown-pages"\nfrontmatter_keys = ["title"]\narchive_missing = true\n')
    def same_requests(argv):
        recorder.raw.clear()
        _run(argv, py, js, py[0] / "cfg", js[0] / "cfg")
        half = len(recorder.raw) // 2
        assert recorder.raw[:half] == recorder.raw[half:]

    same_requests(["push"])
    for root, _ in (py, js):
        (root / "docs" / "a.md").write_text(PAGES["docs/a.md"].replace("First", "Edited"))
    same_requests(["push", "--json"])


def _modes(root: Path) -> dict[str, int]:
    import stat
    return {str(p.relative_to(root)): stat.S_IMODE(p.lstat().st_mode)
            for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()}


@pytest.mark.parametrize("argv", [
    ["--locale", "de"],
    ["--locale", "de", "--json"],
    ["--locale", "de", "--locale", "sl", "--complete-locales-only"],
    ["--locale", "de", "--dry-run"],
    ["--locale", "fr", "--locale", "de"],
    ["--locale", "de", "--preview"],
])
def test_pull_reports_and_writes_identically(argv, tmp_path, servers):
    py, js = _pair(tmp_path, servers)
    _run(["push", "--format", "markdown-pages"], py, js)
    for _, srv in (py, js):
        _approve(srv, "sl")
        _approve(srv, "de", only=lambda k: not k.startswith("a.md#"))
        _approve(srv, "de", only=lambda k: k.startswith("a.md#"), status="draft")
    _run(["pull", "--format", "markdown-pages", *argv], py, js)
    assert tree(py[0]) == tree(js[0])
    assert _modes(py[0]) == _modes(js[0])


def test_a_second_pull_and_an_outdated_page_match(tmp_path, servers):
    py, js = _pair(tmp_path, servers)
    _run(["push", "--format", "markdown-pages"], py, js)
    for _, srv in (py, js):
        _approve(srv, "de")
    _run(["pull", "--format", "markdown-pages", "--locale", "de"], py, js)
    _run(["pull", "--format", "markdown-pages", "--locale", "de", "--json"], py, js)
    for root, _ in (py, js):
        (root / "docs" / "a" / "b.md").write_text(PAGES["docs/a/b.md"] + "\nMore.\n")
    _run(["push", "--format", "markdown-pages"], py, js)
    _run(["pull", "--format", "markdown-pages", "--locale", "de"], py, js)
    assert tree(py[0]) == tree(js[0])


@pytest.mark.parametrize("toml", [
    'format = "markdown-pages"\npages_output = "out"\n',
    'format = "markdown-pages"\npages_output = "../{locale}"\n',
    'format = "markdown-pages"\npath = "/abs"\n',
    'pages_output = "x/{locale}"\n',
    'frontmatter_keys = ["title"]\n',
    'format = "markdown-pages"\npages_output = "docs/{locale}"\n',
    'format = "markdown-pages"\nlocales = ["../x"]\n',
    'format = "markdown-pages"\npath = "."\n',
    'format = "markdown-pages"\npath = "docs/a"\npages_output = "docs/{locale}"\nlocales = ["a"]\n',
    'format = "markdown-pages"\nfrontmatter_keys = "title"\n',
    'format = "markdown-pages"\nfrontmatter_keys = ["a", 1]\n',
    'format = "markdown-pages"\ncomplete_locales_only = "yes"\n',
    'format = "markdown-pages"\nsource_path = "x.pot"\n',
    'format = "markdown-pages"\npath = "nowhere"\n',
])
def test_config_errors_match(toml, tmp_path, servers):
    py, js = _pair(tmp_path, servers)
    for root, _ in (py, js):
        (root / "cfg").mkdir()
        (root / "cfg" / "taia-strings.toml").write_text(toml)
    for cmd in (["push"], ["pull", "--locale", "de"]):
        _run(cmd, py, js, py[0] / "cfg", js[0] / "cfg")


@pytest.mark.skipif(os.name != "posix", reason="symbolic links")
def test_symlinks_are_neither_read_nor_written_through(tmp_path, servers, recorder):
    py, js = _pair(tmp_path, servers)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("Secret paragraph.\n")
    for root, _ in (py, js):
        (root / "docs" / "linked.md").symlink_to(outside / "secret.md")
        (root / "docs" / "linkdir").symlink_to(outside)
    _run(["push", "--format", "markdown-pages"], py, js)
    assert not any("Secret" in r for r in recorder.raw)
    for root, srv in (py, js):
        _approve(srv, "de")
        out = root / "i18n" / "de" / "docusaurus-plugin-content-docs" / "current"
        out.mkdir(parents=True)
        (out / "a").symlink_to(outside)
        (out / ".UPPER.MD.tmp").symlink_to(outside / "secret.md")
    _run(["pull", "--format", "markdown-pages", "--locale", "de"], py, js)
    assert sorted(p.name for p in outside.iterdir()) == ["secret.md"]
    assert (outside / "secret.md").read_text() == "Secret paragraph.\n"
    assert tree(py[0]) == tree(js[0])
