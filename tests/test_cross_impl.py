# ruff: noqa: E501  (long lines here are test data: JSON, TOML and JavaScript snippets)
"""The Python CLI and the JavaScript CLI (`js/`) must behave identically.

Both are run as real subprocesses against the same Python `FakeTaia` and the shared
fixtures, and everything observable is compared: request bodies (bytes and key order),
files written (bytes), the state file, stdout, stderr and the exit code.

Needs `node` >= 20 on PATH. Without it these tests skip with a reason, unless
`TAIA_STRINGS_REQUIRE_NODE=1` is set, which turns the skip into a failure; CI's `test_cross`
job sets it, so the tests can never silently skip everywhere.
"""

from __future__ import annotations

import http.server
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from . import fake_taia as fake_taia_mod
from .fake_taia import FakeTaia

ROOT = Path(__file__).parent.parent
JS_BIN = ROOT / "js" / "bin" / "taia-strings.js"
FIXTURES = ROOT / "fixtures"
API_KEY = "test-api-key"
PROJECT_ID = "proj-1"


def _node() -> tuple[str | None, str]:
    node = shutil.which("node")
    if node is None:
        return None, "node is not on PATH"
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as e:  # pragma: no cover
        return None, f"node does not run ({e})"
    major = int(re.match(r"v(\d+)", out).group(1)) if re.match(r"v(\d+)", out) else 0
    if major < 20:
        return None, f"node {out.strip()} is older than v20"
    return node, ""


NODE, _WHY = _node()
if NODE is None and os.environ.get("TAIA_STRINGS_REQUIRE_NODE") == "1":
    raise RuntimeError(f"TAIA_STRINGS_REQUIRE_NODE=1 but {_WHY}")
pytestmark = pytest.mark.skipif(
    NODE is None,
    reason=f"cross-implementation tests need node >= 20 ({_WHY}); the test_cross CI job runs them",
)


# --- running the two CLIs ---------------------------------------------------------


class Result:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err

    def json(self):
        return json.loads(self.out)

    def __repr__(self) -> str:  # for assertion messages
        return f"<exit {self.code}\nstdout: {self.out!r}\nstderr: {self.err!r}>"


def run_cli(which: str, argv: list[str], env: dict[str, str], cwd: Path | None = None) -> Result:
    cmd = (
        [sys.executable, "-m", "taia_strings", *argv]
        if which == "py"
        else [NODE, str(JS_BIN), *argv]
    )
    full_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/"),
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "COLUMNS": "80",
        **env,
    }
    p = subprocess.run(
        cmd, env=full_env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=120
    )
    return Result(p.returncode, p.stdout, p.stderr)


def both(argv, env_py, env_js=None, cwd_py=None, cwd_js=None):
    return (
        run_cli("py", argv, env_py, cwd_py),
        run_cli("js", argv, env_js if env_js is not None else env_py, cwd_js),
    )


def env_for(server: FakeTaia, root: Path) -> dict[str, str]:
    return {
        "TAIA_API_KEY": API_KEY,
        "TAIA_PROJECT_ID": PROJECT_ID,
        "TAIA_BASE_URL": server.base_url,
        "TAIA_STRINGS_DIR": str(root),
    }


class Recorder:
    """Stands in for `json` inside fake_taia, to keep the raw bytes of every request body."""

    def __init__(self) -> None:
        self.raw: list[str] = []

    def loads(self, s, *a, **kw):
        self.raw.append(s)
        return json.loads(s, *a, **kw)

    def __getattr__(self, name):
        return getattr(json, name)


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(fake_taia_mod, "json", rec)
    return rec


@pytest.fixture
def servers():
    made: list[FakeTaia] = []

    def make() -> FakeTaia:
        s = FakeTaia(api_key=API_KEY)
        s.start()
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


def norm(text: str, *roots: Path | FakeTaia) -> str:
    """Make output comparable: directories and server addresses become placeholders."""
    for r in roots:
        text = (
            text.replace(r.base_url, "<URL>")
            if isinstance(r, FakeTaia)
            else text.replace(str(r), "<DIR>")
        )
    return text


def tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def same_result(a: Result, b: Result, ra: list, rb: list, what: str = "") -> None:
    assert (a.code, norm(a.out, *ra), norm(a.err, *ra)) == (
        b.code,
        norm(b.out, *rb),
        norm(b.err, *rb),
    ), f"{what}\nPython: {a!r}\nJS:     {b!r}"


# --- scenes -------------------------------------------------------------------------

TRICKY = [
    "Übersetzt",
    'Zitat "x" \\ back / slash',
    "Zeile1\nZeile2",
    "Tab\tTab",
    "😀 Emoji \u2028 sep \u007f del",
    "ctrl \x01 char",
    "~ tilde é ž č š",
    "{{count}} Artikel",
]


def docusaurus_scene(tmp_path: Path, name: str) -> Path:
    """A copy of the docusaurus fixtures plus multi-file and awkward keys."""
    dest = tmp_path / name
    shutil.copytree(FIXTURES / "docusaurus", dest)
    en = dest / "i18n" / "en"
    code = json.loads((en / "code.json").read_text(encoding="utf-8"))
    code.update(
        {
            "10": {"message": "ten"},
            "2": {"message": "two"},
            "é.key": {"message": 'Žiga\'s “quote” "x" \\ end'},
            "😀.key": {
                "message": "emoji 😀 \u2028 \u007f",
                "description": "ctx é",
                "max_length": 40,
            },
            "num.ctx": {"message": "n", "description": 5, "max_length": "12"},
            "obj.ctx": {"message": "o", "description": {"b": 1, "a": [1.5, None, True]}},
            "zero.max": {"message": "z", "max_length": 0},
            "theme.CodeBlock.copy": {"message": "Copy"},
        }
    )
    (en / "code.json").write_text(json.dumps(code, ensure_ascii=False, indent=2), encoding="utf-8")
    for rel, data in {
        "docusaurus-theme-classic/navbar.json": {
            "title": {"message": "Volta Air", "description": "The title in the navbar"},
            "item.label.About us": {"message": "About us"},
        },
        "docusaurus-theme-classic/footer.json": {"title": {"message": "Footer title"}},
        "docusaurus-plugin-content-docs/current.json": {"version.label": {"message": "Next"}},
    }.items():
        (en / rel).parent.mkdir(parents=True, exist_ok=True)
        (en / rel).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return dest


JSON_CASES = [
    ("nested", "{locale}.json"),
    ("flat", "{locale}.json"),
    ("namespaces", "{locale}/*.json"),
]


def json_scene(tmp_path: Path, name: str, case: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(FIXTURES / "json" / case, dest)
    return dest


def seed_translations(fake: FakeTaia, language: str = "de", salt: int = 0) -> list[str]:
    """Approve a tricky translation for every key the server holds."""
    keys = sorted(fake.state.projects[PROJECT_ID].segments)
    for i, key in enumerate(keys):
        fake.set_translation(PROJECT_ID, key, language, TRICKY[(i + salt) % len(TRICKY)])
    return keys


SCENES = [
    pytest.param("docusaurus", None, None, id="docusaurus"),
    *[pytest.param("json", case, path, id=f"json-{case}") for case, path in JSON_CASES],
]


def make_scene(kind, case, path, tmp_path, name):
    if kind == "docusaurus":
        root = docusaurus_scene(tmp_path, name)
        flags: list[str] = []
    else:
        root = json_scene(tmp_path, name, case)
        flags = ["--format", "json", "--path", path]
    return root, flags


# --- (a) push with Python, pull with JS: byte-identical files -----------------------


@pytest.mark.parametrize("kind,case,path", SCENES)
def test_pull_writes_the_same_bytes_as_python_then_again_from_the_stored_cursor(
    kind, case, path, tmp_path, servers
):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags = make_scene(kind, case, path, tmp_path, "py")
    js_root, _ = make_scene(kind, case, path, tmp_path, "js")
    pushed = run_cli("py", ["push", *flags], env_for(fake, py_root))
    assert pushed.code == 0, pushed
    seed_translations(fake)

    for round_no, extra in enumerate([[], ["--json"]], start=1):
        py, js = both(
            ["pull", "--locale", "de", *flags, *extra],
            env_for(fake, py_root),
            env_for(fake, js_root),
        )
        same_result(py, js, [py_root, fake], [js_root, fake], f"pull round {round_no}")
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), f"round {round_no}"
        # a change in Taia: some keys change, one brand-new key arrives
        for i, key in enumerate(sorted(fake.state.projects[PROJECT_ID].segments)[:5]):
            fake.set_translation(PROJECT_ID, key, "de", TRICKY[(i + 3) % len(TRICKY)] + " 2")
        new_key = "zz.brand\\.new" if kind == "json" else "zz.brand.new"
        fake.set_translation(PROJECT_ID, new_key, "de", "Neu 😀")
    assert (js_root / ".taia-strings" / "state.json").is_file()


@pytest.mark.parametrize("kind,case,path", SCENES)
def test_preview_full_and_dry_run_pulls_match(kind, case, path, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags = make_scene(kind, case, path, tmp_path, "py")
    js_root, _ = make_scene(kind, case, path, tmp_path, "js")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root)).code == 0
    keys = seed_translations(fake)
    fake.set_translation(PROJECT_ID, keys[0], "de", "Entwurf", status="draft")
    fake.orphan_translation_unit(PROJECT_ID, keys[1], "de")
    for argv in (
        ["--dry-run", "--json"],
        ["--preview"],
        ["--full", "--json"],
        [],
        ["--preview", "--dry-run"],
        [],
    ):
        py, js = both(
            ["pull", "--locale", "de", *flags, *argv],
            env_for(fake, py_root),
            env_for(fake, js_root),
        )
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert tree(py_root) == tree(js_root), argv


EXISTING_TARGETS = {
    "four-space no newline": '{\n    "nav.home": "Start"\n}',
    "tab indent": '{\n\t"nav.home": "Start"\n}\n',
    "crlf": '{\r\n  "nav.home": "Start"\r\n}\r\n',
    "bom": '\ufeff{\n  "nav.home": "Start"\n}\n',
    "numbers": '{\n  "nav.home": "Start",\n  "n": [1e400, 1e3, -0, 1.10, 12345678901234567890.5, 7],\n  "x": NaN\n}\n',
    "number where text goes": '{\n  "nav.home": 5\n}\n',
    "integer-like keys": '{\n  "b": "x",\n  "2": "two",\n  "1": "one"\n}\n',
    "nested non-text": '{"nav": ["kept"], "editor": {"approve": 1}}',
    "compact": '{"nav.home":"Start","nav.pricing":"Preise"}',
    "unicode escapes": '{\n  "nav.home": "Gr\\u00fc\\u00dfe \\ud83d\\ude00 \\/ \\u0001"\n}\n',
    "duplicate key": '{\n  "nav.home": "A",\n  "nav.home": "B"\n}\n',
    "conflict markers": "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> b\n",
    "top-level list": "[1, 2]",
    "empty file": "",
    "lone surrogate": '{"nav.home": "\\ud800"}',
    "invalid utf-8": b"{\xff}",
    "deep": '{"a":{"b":{"c":{"nav.home":"x"}}}}',
}


@pytest.mark.parametrize("label", list(EXISTING_TARGETS))
def test_rewriting_an_existing_json_file_is_byte_identical(label, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    content = EXISTING_TARGETS[label]
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    roots = []
    for name in ("py", "js"):
        root = json_scene(tmp_path, name, "flat")
        (root / "de.json").write_bytes(data)
        roots.append(root)
    flags = ["--format", "json"]
    assert run_cli("py", ["push", *flags], env_for(fake, roots[0])).code == 0
    for key in ("nav\\.home", "nav\\.pricing", "cta\\.getStarted", "a..b", "x"):
        fake.set_translation(PROJECT_ID, key, "de", "Neu é 😀 \u007f")
    py, js = both(
        ["pull", "--locale", "de", *flags],
        env_for(fake, roots[0]),
        env_for(fake, roots[1]),
    )
    same_result(py, js, [roots[0], fake], [roots[1], fake], label)
    assert tree(roots[0]) == tree(roots[1]), label


@pytest.mark.parametrize(
    "label,content",
    [
        ("conflict markers", "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> b\n"),
        ("top-level list", "[]"),
        ("bom", '\ufeff{"a": {"message": "x"}}'),
        ("invalid utf-8", b'{"a\xff": 1}'),
        ("empty", ""),
        ("duplicate key", '{"a": {"message": "x"}, "a": {"message": "y"}}'),
        ("deep message", '{"a": {"message": {"b": 1}}}'),
        ("crlf inside string", '{"a": "x\r\ny"}'),
        ("not text", '{"a": 1, "b": null, "c": ["x"], "d": {"message": "ok"}}'),
    ],
)
def test_reading_a_bad_docusaurus_source_file_reports_the_same_error(
    label, content, tmp_path, servers
):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    results = []
    roots = []
    for which in ("py", "js"):
        root = docusaurus_scene(tmp_path, which)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        (root / "i18n" / "en" / "docusaurus-theme-classic" / "navbar.json").write_bytes(data)
        roots.append(root)
        results.append(run_cli(which, ["push", "--dry-run"], env_for(fake, root)))
    same_result(results[0], results[1], [roots[0]], [roots[1]], label)


@pytest.mark.parametrize(
    "label,content",
    [
        ("conflict markers", "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> b\n"),
        ("top-level list", "[]"),
        ("invalid utf-8", b'{"a\xff": 1}'),
        ("bom", '\ufeff{"a": {"message": "x"}}'),
        (
            "existing description kept",
            '{"homepage.title": {"message": "old", "description": "d", "z": [1, 2.50]}}',
        ),
    ],
)
def test_pulling_into_a_bad_docusaurus_target_reports_the_same_error(
    label, content, tmp_path, servers
):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.set_translation(PROJECT_ID, "homepage.title", "de", "Hallo é")
    results, roots = [], []
    for which in ("py", "js"):
        root = docusaurus_scene(tmp_path, which)
        (root / "i18n" / "de").mkdir(parents=True, exist_ok=True)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        (root / "i18n" / "de" / "code.json").write_bytes(data)
        roots.append(root)
        results.append(run_cli(which, ["pull", "--locale", "de"], env_for(fake, root)))
    same_result(results[0], results[1], [roots[0], fake], [roots[1], fake], label)
    assert tree(roots[0]) == tree(roots[1])


# --- (b) the same push sends the same requests ------------------------------------------


@pytest.mark.parametrize("kind,case,path", SCENES)
@pytest.mark.parametrize(
    "extra",
    [[], ["--chunk-size", "3"], ["--include-theme"], ["--json"], ["--dry-run"]],
    ids=lambda e: " ".join(e) or "plain",
)
def test_push_sends_identical_requests(kind, case, path, extra, tmp_path, servers, recorder):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
        s.add_job(PROJECT_ID, "sl")
    py_root, flags = make_scene(kind, case, path, tmp_path, "py")
    js_root, _ = make_scene(kind, case, path, tmp_path, "js")

    recorder.raw.clear()
    py = run_cli("py", ["push", *flags, *extra], env_for(py_server, py_root))
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", *flags, *extra], env_for(js_server, js_root))
    js_bodies = list(recorder.raw)

    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert [(m, p) for m, p, _ in py_server.request_log] == [
        (m, p) for m, p, _ in js_server.request_log
    ]
    # the raw bytes, not only the parsed payload: separators, escapes and key order
    assert py_bodies == js_bodies
    assert [json.dumps(b) for _, _, b in py_server.request_log] == [
        json.dumps(b) for _, _, b in js_server.request_log
    ]
    if "--dry-run" not in extra:
        assert sorted(py_server.state.projects[PROJECT_ID].segments) == sorted(
            js_server.state.projects[PROJECT_ID].segments
        )
        assert py_bodies, "nothing was pushed"


def test_push_of_awkward_values_sends_identical_bytes(tmp_path, servers, recorder):
    """Contexts, max_length, big numbers and escapes: the parts of a body JS could write differently."""
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
    roots = []
    for name in ("py", "js"):
        root = tmp_path / name
        (root / "i18n" / "en").mkdir(parents=True)
        (root / "i18n" / "en" / "code.json").write_text(
            '{"a": {"message": "x", "description": 1e5, "max_length": 12345678901234567890},'
            ' "b": {"message": "y", "description": [1.0, 2.50, -0.0, 1e400, 1E-7, 123456789012345678901234567890],'
            ' "max_length": " 7 "},'
            ' "c": {"message": "z", "description": {"k": "\\u00e9\\ud83d\\ude00", "n": null, "t": true}, "max_length": "1_0"},'
            ' "d": {"message": "w", "description": 0, "max_length": 3.0},'
            ' "e": {"message": "v", "description": "", "max_length": true},'
            ' "f": {"message": "\\u0000\\u001f\\u007f\\u0080\\u2028 \\ud83d", "description": "\\/"}}',
            encoding="utf-8",
        )
        roots.append(root)
    recorder.raw.clear()
    py = run_cli("py", ["push"], env_for(py_server, roots[0]))
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push"], env_for(js_server, roots[1]))
    assert py.code == 0, py
    same_result(py, js, [roots[0], py_server], [roots[1], js_server])
    assert py_bodies == recorder.raw


def test_archive_runs_send_identical_requests_and_reports(tmp_path, servers, recorder):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
        for key in ("gone.é", "gone.2", "gone.10", "theme.CodeBlock.copy", "homepage.title"):
            s.set_translation(PROJECT_ID, key, "de", f"de:{key}")
    py_root, _ = make_scene("docusaurus", None, None, tmp_path, "py")
    js_root, _ = make_scene("docusaurus", None, None, tmp_path, "js")
    for argv in (
        ["push"],
        ["push", "--json"],
        ["push", "--archive-missing", "--dry-run"],
        ["push", "--archive-missing", "--dry-run", "--json"],
        ["push", "--archive-missing"],
        ["push", "--archive-missing", "--json"],
        ["push", "--archive-missing", "--force-archive", "--json"],
    ):
        recorder.raw.clear()
        py = run_cli("py", argv, env_for(py_server, py_root))
        py_bodies = list(recorder.raw)
        recorder.raw.clear()
        js = run_cli("js", argv, env_for(js_server, js_root))
        same_result(py, js, [py_root, py_server], [js_root, js_server], " ".join(argv))
        assert py_bodies == recorder.raw, argv
    assert [(m, p, json.dumps(b)) for m, p, b in py_server.request_log] == [
        (m, p, json.dumps(b)) for m, p, b in js_server.request_log
    ]


def test_archive_cap_and_skips_report_identically(tmp_path, servers):
    for label, setup in {
        "blocked": lambda s: [
            s.set_translation(PROJECT_ID, f"gone.{i:02d}", "de", "x") for i in range(30)
        ],
        "old server": lambda s: setattr(s.state, "archive_supported", False),
        "archive fails midway": lambda s: (
            [s.set_translation(PROJECT_ID, f"gone.{i:04d}", "de", "x") for i in range(1500)],
            setattr(s.state, "fail_archive_calls", {2}),
        ),
        "server archives extra": lambda s: (
            s.set_translation(PROJECT_ID, "old.one", "de", "x"),
            setattr(s.state, "archive_also", ["homepage.title"]),
        ),
    }.items():
        results = []
        for which in ("py", "js"):
            server = servers()
            server.add_job(PROJECT_ID, "de")
            setup(server)
            root, _ = make_scene(
                "docusaurus", None, None, tmp_path, f"{which}-{label.replace(' ', '')}"
            )
            argv = ["push", "--archive-missing", "--json"]
            results.append((run_cli(which, argv, env_for(server, root)), root, server))
        (a, ra, sa), (b, rb, sb) = results
        same_result(a, b, [ra, sa], [rb, sb], label)
        assert [(m, p, json.dumps(x)) for m, p, x in sa.request_log] == [
            (m, p, json.dumps(x)) for m, p, x in sb.request_log
        ], label


# --- (c) state written by one CLI is read by the other ---------------------------------


@pytest.mark.parametrize("first,second", [("py", "js"), ("js", "py")])
def test_a_state_file_written_by_one_cli_is_read_by_the_other(first, second, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.add_job(PROJECT_ID, "sl")
    root, flags = make_scene("docusaurus", None, None, tmp_path, "repo")
    env = env_for(fake, root)
    assert run_cli(first, ["push"], env).code == 0
    seed_translations(fake, "de")
    seed_translations(fake, "sl", salt=2)
    a = run_cli(first, ["pull", "--locale", "de", "--locale", "sl"], env)
    assert a.code == 0, a
    state_bytes = (root / ".taia-strings" / "state.json").read_bytes()
    before = len(fake.request_log)
    # the other CLI sees the cursors: it asks for a delta and finds nothing new
    b = run_cli(second, ["pull", "--locale", "de", "--locale", "sl", "--json"], env)
    assert b.code == 0, b
    assert b.json()["de"]["unchanged"] is True and b.json()["sl"]["unchanged"] is True
    sent = [p for _, p, _ in fake.request_log[before:] if not p.endswith("/summary")]
    assert all("since_version=" in p for p in sent), sent
    assert (root / ".taia-strings" / "state.json").read_bytes() == state_bytes
    # and `status` agrees
    s_py, s_js = both(["status", "--locale", "de", "--locale", "sl", "--json"], env, env)
    same_result(s_py, s_js, [root], [root])
    assert s_py.json()["locales"][0]["cursor"] is not None


@pytest.mark.parametrize("first,second", [("py", "js"), ("js", "py")])
def test_a_second_push_by_the_other_cli_changes_and_archives_nothing(
    first, second, tmp_path, servers
):
    """The key-divergence guard: both CLIs must compute the same server keys."""
    for kind, case, path in [("docusaurus", None, None), *[("json", c, p) for c, p in JSON_CASES]]:
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root, flags = make_scene(kind, case, path, tmp_path, f"{first}-{kind}-{case}")
        env = env_for(fake, root)
        one = run_cli(first, ["push", *flags, "--json"], env)
        assert one.code == 0, one
        keys = sorted(fake.state.projects[PROJECT_ID].segments)
        fake.request_log.clear()
        two = run_cli(second, ["push", *flags, "--archive-missing", "--json"], env)
        assert two.code == 0, two
        payload = two.json()
        label = f"{first}->{second} {kind} {case}"
        assert payload["created"] == 0, label
        assert payload["updated"] == one.json()["created"], label
        assert payload["missing_keys"] == [], label
        assert payload["archived"] == 0, label
        assert sorted(fake.state.projects[PROJECT_ID].segments) == keys, label
        assert not any(p.endswith("/keys/archive") for _, p, _ in fake.request_log), label
        assert not any(s.archived for s in fake.state.projects[PROJECT_ID].segments.values())


# --- (e) the two TOML readers -----------------------------------------------------------

TOML_OK = {
    "empty": "",
    "basic": 'project_id = "p"\napi_key = "k"\nbase_url = "https://x.example"\nlocales = ["sl", "de"]\n',
    "comments": '# c\nproject_id = "p" # t\n\n   # indented\nlocales = [ # c\n "sl", # one\n "de",\n]\n',
    "locale map table": 'project_id = "p"\n[locale_map]\n"pt-BR" = "pt"\npt-PT = \'pt\'\n',
    "locale map inline": 'locale_map = { "pt-BR" = "pt", de = "de" }\n',
    "dotted": 'locale_map.pt-BR = "pt"\nlocale_map."pt-PT" = "pt"\n',
    "escapes": 'project_id = "a\\tb\\u00e9\\U0001F600\\"\\\\"\n',
    "literal": "path = 'C:\\x\\{locale}.json'\nformat = 'json'\n",
    "bools and ints": "include_theme = true\narchive_missing = false\nx = 1_000\ny = -5\nz = +7\n",
    "crlf": 'project_id = "p"\r\nlocales = ["a"]\r\n',
    "quoted keys": '"project_id" = "p"\n\'format\' = "json"\n',
    "unicode": 'project_id = "Žiga é 😀"\nlocales = ["日本語"]\n',
    "tables and extras": 'project_id = "p"\n[other]\nx = 1\n[other.sub]\ny = [1, "a", [2.5], {z = 1}]\n',
    "floats": "f = 1.5\ng = 1e3\nh = -2.5E-3\ni = 1_0.0_1\n",
    "sub-table under a dotted key": '[fruit]\napple.color = "red"\n[fruit.apple.texture]\nsmooth = true\n',
    "dotted key into an implicit table": "[a.b.c]\nx = 1\n[a]\nb.d = 1\n",
    "header under a dotted key": "a.b.c = 1\n[a.x]\ny = 2\n",
    "dotted keys inside an inline table": "a = {b.c = 1, b.d = 2, e = {f = 1}}\n",
    "bad include_theme": 'include_theme = "yes"\n',
    "bad archive_missing": "archive_missing = 1\n",
    "bad format": "format = 5\n",
    "bad path": "path = [1]\n",
    "bad source_path": "source_path = 1.5\n",
    "empty strings": 'project_id = ""\napi_key = ""\n',
    "source": 'source_locale = "sl"\nsource_path = "x.pot"\npath = "a/{locale}.po"\nformat = "po"\n',
}
TOML_BAD = {
    "missing value": "a = \n",
    "unterminated string": 'a = "x\n',
    "duplicate key": "a = 1\na = 2\n",
    "two on a line": "a = 1 b = 2\n",
    "table twice": "[t]\n[t]\n",
    "unterminated array": "a = [1,\n",
    "bare word": "x\n",
    "leading zero": "a = 01\n",
    "double underscore": "a = 1__0\n",
    "dot number": "a = .5\n",
    "trailing dot": "a = 1.\n",
    "two strings": 'a = "x" "y"\n',
    "inline trailing comma": "a = {x = 1,}\n",
    "dotted then plain": "a.b = 1\na = 2\n",
    "table over key": "a = 1\n[a]\n",
    "dotted then header": "a.b = 1\n[a]\n",
    "bad escape": 'a = "\\q"\n',
    "control char": 'a = "\x01"\n',
    "bom": "\ufeffa = 1\n",
    "tru": "a = tru\n",
    "upper bool": "a = TRUE\n",
    "unclosed header": "[a\nb = 1\n",
    "empty key": " = 1\n",
    "lone CR": "a = 1\rb = 2\n",
    "unicode escape bad": 'a = "\\ud800"\n',
    "dotted key redefines a header table": "[a.b]\nx = 1\n[a]\nb.y = 2\n",
    "header on a dotted key's table": "[a]\nb.c = 1\n[a.b]\n",
    "dotted key into an inline table": "a = {b = 1}\na.c = 2\n",
    "header into an inline table": "a = {b = {c = 1}}\n[a.b]\n",
    "dotted key through an array": "a = [1]\na.b = 2\n",
    "inline duplicate": "a = {b = 1, b = 2}\n",
    "inline dotted into frozen": "a = {b = {c = 1}, b.d = 2}\n",
    "unicode escape short": 'a = "\\u12"\n',
}
TOML_JS_REFUSES = {  # valid TOML that the subset reader declines: it must error, not misread
    "multi-line string": 'a = """x\ny"""\n',
    "multi-line literal": "a = '''x'''\n",
    "hex": "a = 0x1F\n",
    "octal": "a = 0o17\n",
    "binary": "a = 0b11\n",
    "inf": "a = inf\n",
    "nan": "a = nan\n",
    "date": "a = 1979-05-27\n",
    "datetime": "a = 1979-05-27T07:32:00Z\n",
    "time": "a = 07:32:00\n",
    "array of tables": "[[t]]\nx = 1\n",
}

TOML_PY = r"""
import json, sys, tomllib
cases = json.load(open(sys.argv[1], encoding="utf-8"))
def norm(v):
    if isinstance(v, bool): return ["b", v]
    if isinstance(v, int): return ["i", str(v)]
    if isinstance(v, float): return ["f", repr(v)]
    if isinstance(v, str): return ["s", v]
    if isinstance(v, list): return ["l", [norm(x) for x in v]]
    if isinstance(v, dict): return ["d", [[k, norm(x)] for k, x in v.items()]]
    return ["?", str(type(v))]
out = []
for text in cases:
    try: out.append({"ok": norm(tomllib.loads(text))})
    except Exception as e: out.append({"err": type(e).__name__})
print(json.dumps(out))
"""

TOML_JS = """
import fs from 'node:fs';
const { parseToml } = await import(process.env.JS_SRC + '/toml.js');
const { Raw } = await import(process.env.JS_SRC + '/pyjson.js');
const { floatRepr } = await import(process.env.JS_SRC + '/pyjson.js');
const cases = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));
const norm = (v) => {
  if (typeof v === 'boolean') return ['b', v];
  if (typeof v === 'number' || typeof v === 'bigint') return ['i', String(v)];
  if (v instanceof Raw) return ['f', floatRepr(Number(v.text))];
  if (typeof v === 'string') return ['s', v];
  if (Array.isArray(v)) return ['l', v.map(norm)];
  if (v instanceof Map) return ['d', [...v].map(([k, x]) => [k, norm(x)])];
  return ['?'];
};
const out = cases.map((text) => {
  try { return { ok: norm(parseToml(text, 'f.toml')) }; } catch (e) { return { err: e.name, msg: e.message }; }
});
console.log(JSON.stringify(out));
"""


def _toml_both(cases: list[str], tmp_path: Path):
    f = tmp_path / "cases.json"
    f.write_text(json.dumps(cases), encoding="utf-8")
    py = subprocess.run(
        [sys.executable, "-I", "-c", TOML_PY, str(f)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert py.returncode == 0, py.stderr
    js = subprocess.run(
        [NODE, "--input-type=module", "-e", TOML_JS, str(f)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "JS_SRC": (ROOT / "js" / "src").as_uri()},
    )
    assert js.returncode == 0, js.stderr
    return json.loads(py.stdout), json.loads(js.stdout)


def test_toml_readers_agree_on_the_config_subset_and_error_together(tmp_path):
    names = [*TOML_OK, *TOML_BAD, *TOML_JS_REFUSES]
    texts = [*TOML_OK.values(), *TOML_BAD.values(), *TOML_JS_REFUSES.values()]
    py, js = _toml_both(texts, tmp_path)
    for name, p, j in zip(names, py, js, strict=True):
        if name in TOML_OK:
            assert p == j, f"{name}: python {p} js {j}"
            assert "ok" in p
        elif name in TOML_BAD:
            assert "err" in p, f"{name}: Python accepted it"
            assert "err" in j, f"{name}: JS accepted what Python rejects: {j}"
            assert j["err"] == "ConfigError" and "f.toml: line " in j["msg"], j
        else:
            assert "ok" in p, f"{name}: Python rejected it"
            assert (
                j["err"] == "ConfigError" and "not supported by the JavaScript CLI" in j["msg"]
            ), f"{name}: {j}"


FRAGMENTS = [
    'a = "x"',
    "b = 1",
    "c = true",
    "d = [1, 2]",
    "e = {x = 1}",
    "[t]",
    "[t.u]",
    "[a]",
    "a.b = 1",
    "a = 1",
    "# comment",
    "",
    " ",
    "f = 'lit'",
    'g = "é"',
    "h = 1.5",
    "i = [",
    "]",
    "j = ]",
    "k = {",
    "}",
    ",",
    "a = ",
    '"q" = 1',
    "x.y.z = 2",
    "[[w]]",
    "l = 0x1",
    'm = """',
    "n = 1979-01-01",
    "o = -0",
    "p = +1",
    "q = 1_0",
    "r = 1e3",
    "s = nan",
    "t = [1,\n2]",
    'u = "\\u00e9"',
    'v = "\\n"',
    "[ t ]",
    "[t]\n[t]",
    "a = 1\na = 2",
    "z = '",
    'y = "',
    "key with space = 1",
    "= 1",
    "a == 1",
]


def test_toml_readers_agree_on_random_documents(tmp_path):
    rng = random.Random(20261030)
    texts = [
        rng.choice(["\n", "\r\n"]).join(rng.choice(FRAGMENTS) for _ in range(rng.randint(1, 5)))
        for _ in range(1500)
    ]
    py, js = _toml_both(texts, tmp_path)
    accepted = 0
    for text, p, j in zip(texts, py, js, strict=True):
        if "ok" in j:
            accepted += 1
            assert p == j, f"{text!r}: python {p} js {j}"  # same reading
        if "err" in p:
            assert "err" in j, f"JS accepted {text!r} that Python rejects: {j}"
    assert accepted > 100, "the corpus never exercised the success path"


@pytest.mark.parametrize("name", list(TOML_OK))
def test_both_clis_resolve_the_same_config(name, tmp_path):
    """The whole of resolve_config, through `status --json` run from a directory holding the TOML."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_bytes(TOML_OK[name].encode("utf-8"))
    env = {"TAIA_API_KEY": "k", "TAIA_PROJECT_ID": "p", "TAIA_STRINGS_DIR": str(tmp_path / "empty")}
    py, js = both(["status", "--json", "--locale", "sl"], env, cwd_py=cwd, cwd_js=cwd)
    same_result(py, js, [tmp_path], [tmp_path], name)
    # and without a project or key in the environment, to reach the toml-only branches
    py2, js2 = both(
        ["status", "--json"], {"TAIA_STRINGS_DIR": str(tmp_path / "empty")}, cwd_py=cwd, cwd_js=cwd
    )
    same_result(py2, js2, [tmp_path], [tmp_path], name + " (no env)")


@pytest.mark.parametrize("name", list(TOML_BAD) + list(TOML_JS_REFUSES))
def test_a_malformed_or_unsupported_toml_fails_both_clis(name, tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    text = TOML_BAD.get(name) or TOML_JS_REFUSES[name]
    (cwd / "taia-strings.toml").write_bytes(text.encode("utf-8"))
    env = {"TAIA_API_KEY": "k", "TAIA_PROJECT_ID": "p", "TAIA_STRINGS_DIR": str(tmp_path)}
    js = run_cli("js", ["status", "--locale", "sl"], env, cwd)
    if name in TOML_BAD:
        py = run_cli("py", ["status", "--locale", "sl"], env, cwd)
        assert py.code != 0
        assert js.code == 1  # a ConfigError naming the file and line (Python exits 4: unexpected)
    else:
        assert js.code == 1
    assert js.err.startswith("error: taia-strings.toml: line ")


# --- argparse: help, version, usage errors ---------------------------------------------


ARGVS = [
    [],
    ["--help"],
    ["-h"],
    ["--version"],
    ["--ver"],
    ["push", "--help"],
    ["pull", "-h"],
    ["status", "--help"],
    ["translate", "--help"],
    ["bogus"],
    ["push", "--chunk-size", "x"],
    ["push", "--chunk-size"],
    ["push", "--chunk-size", " 7 ", "--dry-run", "--help"],
    ["push", "--api-key", "--json"],
    ["push", "--a"],
    ["push", "--arch"],
    ["push", "--no"],
    ["push", "--dry-run=1"],
    ["push", "--bogus"],
    ["push", "--bogus", "value", "--json"],
    ["pull", "stray"],
    ["pull", "--p"],
    ["pull", "--pre"],
    ["pull", "--locale"],
    ["status", "-hx"],
    ["status", "--help=x"],
    ["--bogus", "push"],
    ["--bogus"],
    ["-x"],
    ["push", "-5"],
    ["push", "--chunk-size", "-5"],
    ["push", "--chunk-size=-5"],
    ["push", "--chunk-size", "1_0", "--dry-run"],
    ["push", "--chunk-size=+3", "--dry-run"],
    ["push", "--", "--json"],
    ["push", "--he", "--a"],
    ["push", "--a", "--he"],
    ["push", ""],
    ["push", "--api-key="],
    ["push", "--format", "xml"],
    ["push", "--format", "po"],
    ["push", "--format", "android"],
    ["push", "--format", "ios-strings"],
    ["push", "--format", "xcstrings"],
    ["push", "--format", "json", "--path", ""],
    ["push", "--format", "json", "--path", "x.json"],
    ["pull"],
    ["status"],
    ["push", "--source-locale", "zz"],
    ["push", "--force-archive", "--no-archive-missing", "--dry-run"],
    # --include-stale: same flag on both, abbreviations included (`--include-` is now ambiguous)
    ["push", "--include-stale", "--dry-run"],
    ["pull", "--include-stale"],
    ["push", "--include-s", "--dry-run"],
    ["push", "--include-"],
    ["pull", "--include-"],
    ["push", "--format", "xcstrings", "--include-stale"],
    ["status", "--include-stale"],
]


@pytest.mark.parametrize("argv", ARGVS, ids=lambda a: " ".join(a) or "no args")
def test_argument_handling_matches_argparse(argv, tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    env = {"TAIA_API_KEY": "k", "TAIA_PROJECT_ID": "p", "TAIA_STRINGS_DIR": str(tmp_path / "none")}
    py, js = both(argv, env, cwd_py=cwd, cwd_js=cwd)
    same_result(py, js, [tmp_path], [tmp_path], " ".join(argv))


def test_missing_credentials_report_identically(tmp_path):
    for env in ({}, {"TAIA_API_KEY": "k"}, {"TAIA_PROJECT_ID": "p"}):
        py, js = both(["status", "--locale", "sl"], env, cwd_py=tmp_path, cwd_js=tmp_path)
        same_result(py, js, [tmp_path], [tmp_path])
        assert py.code == 1


def _translate_scene(servers, tmp_path, knobs, languages=("de", "sl")):
    """One fake server plus one scene per CLI, pushed with Python so both start alike."""
    out = []
    for which in ("py", "js"):
        fake = servers()
        for lang in languages:
            fake.add_job(PROJECT_ID, lang)
        for knob, value in knobs.items():
            setattr(fake.state, knob, value)
        root, _ = make_scene("docusaurus", None, None, tmp_path, which)
        assert run_cli("py", ["push"], env_for(fake, root)).code == 0
        out.append((which, fake, root))
    return out


def _translate_both(servers, tmp_path, recorder, argv, knobs=None, env_extra=None, cwd_toml=None):
    """Run `translate argv` with each CLI against its own identical fake; assert identical."""
    results = []
    bodies = {}
    for which, fake, root in _translate_scene(servers, tmp_path, knobs or {}):
        env = {**env_for(fake, root), **(env_extra or {})}
        cwd = None
        if cwd_toml is not None:
            cwd = tmp_path / f"cwd-{which}"
            cwd.mkdir()
            (cwd / "taia-strings.toml").write_text(cwd_toml, encoding="utf-8")
        before = len(fake.request_log)
        recorder.raw.clear()
        res = run_cli(which, argv, env, cwd)
        bodies[which] = list(recorder.raw)
        log = [(m, p, b) for m, p, b in fake.request_log[before:] if p.endswith("/translate")]
        results.append((res, root, fake, log))
    (py, rp, fp, lp), (js, rj, fj, lj) = results
    same_result(py, js, [rp, fp], [rj, fj], " ".join(argv))
    assert lp == lj
    assert bodies["py"] == bodies["js"]
    return py, lp


@pytest.mark.parametrize(
    "argv,toml,code,needle",
    [
        pytest.param(["translate", "--locale", "de", "--locale", "sl"], None, 0, "de: translated 23", id="two-locales"),
        pytest.param(
            ["translate"],
            'locales = ["pt-BR", "pt-PT", "de"]\n[locale_map]\n"pt-BR" = "pt"\n"pt-PT" = "pt"\n',
            0,
            "de: translated 23",
            id="locale-map-dedupe",
        ),
        pytest.param(["translate", "--locale", "de", "--json"], None, 0, '"translated": {"de": 23}', id="json"),
        pytest.param(["translate", "--locale", "sl", "--engine", "advanced"], None, 0, "sl: translated 23", id="engine"),
        pytest.param(["translate", "--locale", "sl", "--engine", "Premium"], None, 0, "sl: translated 23", id="engine-case"),
        pytest.param(["translate", "--locale", "sl", "--engine", "basic"], None, 0, "sl: translated 23", id="engine-basic-synonym"),
        pytest.param(["translate"], None, 0, "one request", id="no-locales-warning"),
        pytest.param(["translate", "--locale", "de"], None, 0, "de: translated 23", id="single"),
        pytest.param(["translate", "--locale", "fr-FR"], None, 0, "nothing came back for fr-FR", id="no-job-warning"),
    ],
)
def test_translate_reports_and_sends_identically(
    argv, toml, code, needle, tmp_path, servers, recorder
):
    py, log = _translate_both(servers, tmp_path, recorder, argv, cwd_toml=toml)
    assert py.code == code, py
    assert needle in py.out + py.err
    assert log, "no translate request was made"


@pytest.mark.parametrize("value", ["bogus", "claude-sonnet", "claude-opus", "Advanced "])
def test_a_bad_engine_is_refused_identically_without_a_request(value, tmp_path, servers, recorder):
    py, log = _translate_both(servers, tmp_path, recorder, ["translate", "--engine", value])
    assert py.code == 2, py
    assert f"error: Unknown engine '{value}'. Use standard, advanced or premium." in py.err
    assert log == []


@pytest.mark.parametrize(
    "knobs,argv,needles",
    [
        pytest.param(
            {"engine_fails": {"sl"}},
            ["translate", "--locale", "de", "--locale", "sl"],
            ["failed: sl: engine_error", "1 language(s) failed"],
            id="partial-failure",
        ),
        pytest.param(
            {"out_of_credits": True},
            ["translate", "--locale", "de", "--locale", "sl"],
            ["Insufficient credits", "Nothing was translated.", "credits: 0 charged, 0 refunded"],
            id="402-total-failure",
        ),
        pytest.param(
            {"already_running": {"de"}},
            ["translate", "--locale", "de", "--locale", "sl"],
            ["failed (409): translate_in_progress", "failed: de: already_running; another translate is still running for it, wait for it to finish (nothing charged)", "sl: translated 23"],
            id="409-already-running",
        ),
        pytest.param(
            {"already_running": {"de"}},
            ["translate", "--locale", "de", "--json"],
            ['"already_running"'],
            id="409-only-language-json",
        ),
    ],
)
def test_translate_failures_report_identically(knobs, argv, needles, tmp_path, servers, recorder):
    results = []
    bodies = {}
    for which, fake, root in _translate_scene(servers, tmp_path, knobs):
        recorder.raw.clear()
        res = run_cli(which, argv, env_for(fake, root))
        bodies[which] = list(recorder.raw)
        log = [(m, p, b) for m, p, b in fake.request_log if p.endswith("/translate")]
        results.append((res, root, fake, log))
    (py, rp, fp, lp), (js, rj, fj, lj) = results
    same_result(py, js, [rp, fp], [rj, fj])
    assert lp == lj and bodies["py"] == bodies["js"]
    assert py.code == 2, py
    for needle in needles:
        assert needle in py.out + py.err, (needle, py)
    # one request per language asked for: a 409 or a failure is never retried
    assert len(lp) == argv.count("--locale")


def test_translate_with_a_wrong_key_reports_identically(tmp_path, servers, recorder):
    py, log = _translate_both(
        servers, tmp_path, recorder, ["translate", "--locale", "de", "--locale", "sl"],
        env_extra={"TAIA_API_KEY": "wrong-key-xyz"},
    )
    assert py.code == 2
    assert "wrong-key-xyz" not in py.out + py.err
    # the fake rejects the key before logging, and the 401 stops the loop either way
    assert log == []


class _GatewayTimeout(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(504, "Gateway Time-out")
        self.send_header("Content-Length", "0")
        self.end_headers()


class _EmptyObject(http.server.BaseHTTPRequestHandler):
    """A 400 whose body is exactly `{}`: a payload, but an empty one."""

    def log_message(self, *a):  # quiet
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(400, "Bad Request")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


def test_an_empty_error_object_reports_identically_without_the_wait_hint(tmp_path):
    srv = http.server.HTTPServer(("127.0.0.1", 0), _EmptyObject)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        env = {"TAIA_API_KEY": API_KEY, "TAIA_PROJECT_ID": PROJECT_ID, "TAIA_BASE_URL": url}
        py, js = both(["translate", "--locale", "de", "--locale", "sl"], env, cwd_py=tmp_path, cwd_js=tmp_path)
    finally:
        srv.shutdown()
        srv.server_close()
    same_result(py, js, [tmp_path], [tmp_path])
    assert py.code == 2, py
    assert "may still be translating" not in py.err


@pytest.mark.parametrize("extra", [[], ["--json"]], ids=["text", "json"])
def test_a_504_without_a_body_reports_identically(extra, tmp_path):
    srv = http.server.HTTPServer(("127.0.0.1", 0), _GatewayTimeout)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        env = {"TAIA_API_KEY": API_KEY, "TAIA_PROJECT_ID": PROJECT_ID, "TAIA_BASE_URL": url}
        py, js = both(["translate", "--locale", "de", "--locale", "sl", *extra], env, cwd_py=tmp_path, cwd_js=tmp_path)
    finally:
        srv.shutdown()
        srv.server_close()
    same_result(py, js, [tmp_path], [tmp_path])
    assert py.code == 2, py
    assert "may still be translating" in py.err
    assert py.err.count("may still be translating") == 2  # 5xx does not stop the loop


def test_the_http_error_paths_report_identically(tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    results = []
    for which in ("py", "js"):
        root, _ = make_scene("docusaurus", None, None, tmp_path, which)
        env = env_for(fake, root)
        results.append(
            [
                (root, run_cli(which, ["pull", "--locale", "sl", "--locale", "de"], env)),
                (root, run_cli(which, ["pull", "--locale", "de"], {**env, "TAIA_API_KEY": "nope"})),
                (root, run_cli(which, ["push"], {**env, "TAIA_PROJECT_ID": "other"})),
                (
                    root,
                    run_cli(which, ["push"], {**env, "TAIA_BASE_URL": fake.base_url + "/nowhere"}),
                ),
            ]
        )
    for (ra, a), (rb, b) in zip(*results, strict=True):
        same_result(a, b, [ra, fake], [rb, fake])


# --- the JSON layer against the live interpreter -----------------------------------------

JSON_ATOMS = [
    "null",
    "true",
    "false",
    "1",
    "-0",
    "0",
    "01",
    "1.5",
    "1e5",
    "1E+5",
    "-1.25e-7",
    "1.",
    ".5",
    "-",
    "NaN",
    "Infinity",
    "-Infinity",
    '"a"',
    '"é"',
    '"\\u00e9"',
    '"\\ud83d\\ude00"',
    '"\\ud800"',
    '"\\udc00x"',
    '"\\x"',
    '"\\u12"',
    '"\\u12g4"',
    '"a\nb"',
    '"a\tb"',
    '"abc',
    '"\\',
    "{}",
    "[]",
    '{"a":1}',
    '{"a":1,"a":2}',
    '{"b":1,"2":2,"1":3}',
    "[1,2,3]",
    "[1,]",
    '{"a":1,}',
    '{"a" 1}',
    '{"a":}',
    "{a:1}",
    "[1 2]",
    '{"a":1 "b":2}',
    "  ",
    "",
    "x",
    "nul",
    "tru",
    '"\x7f"',
    '"\u2028"',
    '"\\/"',
    '"\\b\\f\\n\\r\\t"',
    "12345678901234567890",
    "1e400",
    "-1e400",
    "0.1",
    "123456789.123456789",
    "[[[[1]]]]",
    '{"a":{"b":{"c":[]}}}',
    '{"":1}',
    '["😀"]',
    "\ufeff{}",
    '{"a":1}x',
    "[1]]",
    "1e22",
    "1e16",
    "1e15",
    "0.0001",
    "0.00001",
    "5e-324",
    "1.7976931348623157e308",
    "123456789012345.6",
    "0.1e1",
    "100.0",
    "-0.0",
    "4.35",
    "2.5e-5",
]


def test_the_json_reader_and_writer_match_cpython(tmp_path):
    rng = random.Random(7)
    docs = list(JSON_ATOMS)
    for _ in range(600):
        parts = [rng.choice(JSON_ATOMS) for _ in range(rng.choice([2, 3]))]
        kind = rng.random()
        if kind < 0.3:
            docs.append("[" + ",".join(parts) + "]")
        elif kind < 0.6:
            docs.append("{" + ",".join(f'"k{i}":{p}' for i, p in enumerate(parts)) + "}")
        elif kind < 0.8:
            docs.append(" ".join(parts))
        else:
            docs.append('{"x": ' + parts[0] + rng.choice(["", ",", "}", " }", "  ,"]) + parts[1])
    expected = []
    for d in docs:
        r: dict = {}
        try:
            v = json.loads(d)
            r["ascii"] = json.dumps(v)
            r["indent"] = json.dumps(v, indent=2, ensure_ascii=False)
            r["sorted"] = json.dumps(v, indent=2, sort_keys=True)
            r["tab"] = json.dumps(v, indent="\t", ensure_ascii=False)
            try:
                r["indent"].encode("utf-8")
            except UnicodeEncodeError:
                r["lone"] = True
        except json.JSONDecodeError as e:
            r["err"] = str(e)
        expected.append(r)
    f = tmp_path / "docs.json"
    f.write_text(json.dumps(docs, ensure_ascii=True), encoding="utf-8")
    js_code = """
import fs from 'node:fs';
const { loads, dumps } = await import(process.env.JS_SRC + '/pyjson.js');
const docs = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));
const out = docs.map((d) => {
  try {
    const v = loads(d);
    return { ascii: dumps(v), indent: dumps(v, { indent: 2, ensureAscii: false }),
             sorted: dumps(v, { indent: 2, sortKeys: true }), tab: dumps(v, { indent: '\\t', ensureAscii: false }) };
  } catch (e) { return { err: e.message }; }
});
console.log(JSON.stringify(out));
"""
    js = subprocess.run(
        [NODE, "--input-type=module", "-e", js_code, str(f)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "JS_SRC": (ROOT / "js" / "src").as_uri()},
    )
    assert js.returncode == 0, js.stderr
    got = json.loads(js.stdout)
    bad = []
    for d, e, g in zip(docs, expected, got, strict=True):
        e = {k: v for k, v in e.items() if k != "lone"}
        if e != g:
            bad.append((d, e, g))
    assert not bad, f"{len(bad)} documents differ, first: {bad[0]}"


# --- release hygiene --------------------------------------------------------------------


def test_the_two_packages_have_the_same_version():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    py_version = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    pkg = json.loads((ROOT / "js" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == py_version
    assert run_cli("js", ["--version"], {}).out == f"taia-strings {py_version}\n"
    assert pkg["name"] == "taia-strings" and pkg["type"] == "module"
    assert "dependencies" not in pkg and "devDependencies" not in pkg
    assert pkg["bin"] == {"taia-strings": "bin/taia-strings.js"}


# --- failures before a response, redirects, symlinks ------------------------------------


def test_a_failure_before_any_response_is_exit_2_in_both(tmp_path, servers):
    """https:// against the plain-HTTP fake server: a TLS failure, not an HTTP one."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    for argv in (["push"], ["pull", "--locale", "de", "--locale", "sl"], ["pull", "--locale", "de", "--json"]):
        results = []
        for which in ("py", "js"):
            root, _ = make_scene("docusaurus", None, None, tmp_path, f"{which}-{len(argv)}-{argv[-1]}")
            env = {**env_for(fake, root), "TAIA_BASE_URL": fake.base_url.replace("http:", "https:")}
            results.append((run_cli(which, argv, env), root))
        (py, rp), (js, rj) = results
        assert py.code == js.code == 2, (py, js)
        assert js.err.count("failed: ") + js.out.count("failed: ") >= 1
        if argv[0] == "pull":
            # every locale is reported, not just the first
            assert js.out.count("failed: ") == py.out.count("failed: ") >= 1
            assert "locale(s) failed" in js.err and "locale(s) failed" in py.err


class _Redirector(http.server.BaseHTTPRequestHandler):
    status = 302
    hits: list

    def log_message(self, *a):  # quiet
        pass

    def _go(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        type(self).hits.append((self.command, self.path, self.headers.get("Content-Type")))
        if self.path.startswith("/final"):
            body = b'{"translations": {}, "translation_version": 3, "keys": [], "created": 0}'
            self.send_response(200)
        else:
            body = b""
            self.send_response(self.status)
            self.send_header("Location", "/final")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _go


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_followed_or_refused_exactly_as_urllib_does(status, tmp_path):
    outcomes = {}
    for which in ("py", "js"):
        handler = type("H", (_Redirector,), {"status": status, "hits": []})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}"
            root, _ = make_scene("docusaurus", None, None, tmp_path, f"{which}-{status}")
            env = {
                "TAIA_API_KEY": API_KEY, "TAIA_PROJECT_ID": PROJECT_ID,
                "TAIA_BASE_URL": url, "TAIA_STRINGS_DIR": str(root),
            }
            runs = [
                run_cli(which, ["pull", "--locale", "de", "--json"], env),
                run_cli(which, ["push", "--json"], env),
            ]
            outcomes[which] = (
                [(r.code, r.out.replace(url, "<URL>"), r.err.replace(url, "<URL>").replace(str(root), "<DIR>")) for r in runs],
                list(handler.hits),
            )
        finally:
            server.shutdown()
            server.server_close()
    assert outcomes["py"] == outcomes["js"]
    assert outcomes["js"][1], "no request reached the server"
    if status in (307, 308):
        assert f"failed ({status}): " in outcomes["js"][0][1][2]  # the POST is refused


def test_a_symlink_that_leaves_the_locale_folder_is_refused_alike(tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    for key, text in {
        "dangling/x.json#k": "boom",
        "outside/y.json#k": "boom",
        "inside/z.json#k": "ok",
        "homepage.title": "Hallo",
    }.items():
        fake.set_translation(PROJECT_ID, key, "de", text)
    results = []
    for which in ("py", "js"):
        root, _ = make_scene("docusaurus", None, None, tmp_path, which)
        de = root / "i18n" / "de"
        de.mkdir(parents=True, exist_ok=True)
        (de / "dangling").symlink_to(tmp_path / f"{which}-missing" / "dir")
        (tmp_path / f"{which}-elsewhere").mkdir()
        (de / "outside").symlink_to(tmp_path / f"{which}-elsewhere")
        (de / "real").mkdir()
        (de / "inside").symlink_to("real")
        results.append((run_cli(which, ["pull", "--locale", "de"], env_for(fake, root)), root))
    (py, rp), (js, rj) = results
    same_result(py, js, [rp, fake, tmp_path], [rj, fake, tmp_path])
    assert "ignored 2 key(s)" in js.err
    assert tree(rp) == tree(rj)
    assert not (tmp_path / "js-missing").exists() and not list((tmp_path / "js-elsewhere").iterdir())


def test_a_repo_under_a_symlinked_directory_with_a_link_back_through_it_works_in_both(tmp_path, servers):
    """`work -> real`, the repo reached through `work`, and `i18n/fr` an absolute link back
    through `work` (macOS /tmp is such a link). Meeting `work` twice is not a loop."""
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "fr")
        fake.set_translation(PROJECT_ID, "homepage.title", "fr", "Bonjour")
        fake.set_translation(PROJECT_ID, "docusaurus-theme-classic/navbar.json#title", "fr", "Volta Air FR")
        d = tmp_path / f"{which}-D"
        real = d / "real"
        real.mkdir(parents=True)
        make_scene("docusaurus", None, None, real, "repo")
        (d / "work").symlink_to(real)
        root = d / "work" / "repo"
        (root / "shared" / "fr").mkdir(parents=True)
        (root / "i18n" / "fr").symlink_to(root / "shared" / "fr")
        env = env_for(fake, root)
        pulled = run_cli(which, ["pull", "--locale", "fr"], env)
        pushed = run_cli(which, ["push"], env)
        results.append((pulled, pushed, root, fake))
    (pp, ps, rp, fp), (jp, js, rj, fj) = results
    assert pp.code == 0 and ps.code == 0, (pp, ps)
    same_result(pp, jp, [rp, fp, tmp_path], [rj, fj, tmp_path], "pull")
    same_result(ps, js, [rp, fp, tmp_path], [rj, fj, tmp_path], "push")
    assert (rp / "shared" / "fr" / "code.json").is_file()
    assert tree(rp) == tree(rj)


def test_a_loop_that_resolves_to_two_leading_slashes_is_outside_the_locale_in_both(tmp_path, servers):
    """normpath keeps exactly two leading slashes, so a walk stopped at a loop can come back
    as `//...`, which is not inside `/.../i18n/de`: the key is ignored, not written."""
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        fake.set_translation(PROJECT_ID, "sub/x.json#k", "de", "boom")
        root, _ = make_scene("docusaurus", None, None, tmp_path, which)
        de = root / "i18n" / "de"
        # Three slashes on purpose ("//" plus the leading "/" of the absolute path): what is
        # left after the loop stop is then "//...", and the result keeps both. With two it
        # would resolve inside the locale and test nothing about "//".
        (de / "sub").symlink_to(str(de / "sub") + "//" + str(de / "y"))
        results.append((run_cli(which, ["pull", "--locale", "de"], env_for(fake, root)), root, fake))
    (py, rp, fp), (js, rj, fj) = results
    assert py.code == 0, py
    same_result(py, js, [rp, fp, tmp_path], [rj, fj, tmp_path])
    assert "ignored 1 key(s)" in js.err
    assert tree(rp) == tree(rj)


class _Limits(http.server.BaseHTTPRequestHandler):
    """Redirect behaviour for urllib's limits: mode "chain" (n redirects, then 200), "loop"
    (every request redirected to itself), "uri" (the URI header instead of Location), or a
    fixed Location."""

    mode = "chain"
    n = 10
    location = ""
    body = b""
    hits: list

    def log_message(self, *a):
        pass

    def _go(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        type(self).hits.append((self.command, self.path))
        cls = type(self)
        redirect = None
        if cls.mode == "chain":
            m = re.fullmatch(r"/c/(\d+)", self.path)
            k = int(m.group(1)) + 1 if m else 0
            if k < cls.n:
                redirect = ("Location", f"/c/{k}")
        elif cls.mode == "loop":
            redirect = ("Location", self.path)
        elif cls.mode == "uri":
            if self.path != "/final":
                redirect = ("URI", "/final")
        else:
            redirect = ("Location", cls.location)
        if redirect:
            body = cls.body
            self.send_response(302)
            self.send_header(*redirect)
        else:
            body = b'{"translations": {}, "translation_version": 3, "keys": [], "created": 0}'
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _go


@pytest.mark.parametrize(
    "label,attrs",
    [
        ("ten redirects succeed", {"mode": "chain", "n": 10}),
        ("the eleventh fails", {"mode": "chain", "n": 11}),
        ("a same-URL loop makes five requests", {"mode": "loop"}),
        ("a loop whose 3xx body is a JSON error", {"mode": "loop", "body": b'{"error": "moved", "n": 1}'}),
        ("a loop whose 3xx body is not JSON", {"mode": "loop", "body": b"<html>moved</html>"}),
        ("a scheme urllib refuses", {"mode": "fixed", "location": "gopher://h/x"}),
        ("a tab inside the scheme", {"mode": "fixed", "location": 'da\tta:application/json,{"keys":[]}'}),
        ("a refused scheme with a port no URL parser accepts", {"mode": "fixed", "location": "gopher://h:99999/x"}),
        ("the URI header", {"mode": "uri"}),
    ],
)
def test_redirect_limits_match_urllib(label, attrs, tmp_path):
    outcomes = {}
    for which in ("py", "js"):
        handler = type("H", (_Limits,), {"hits": [], **attrs})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}"
            root, _ = make_scene("docusaurus", None, None, tmp_path, which)
            env = {
                "TAIA_API_KEY": API_KEY,
                "TAIA_PROJECT_ID": PROJECT_ID,
                "TAIA_BASE_URL": url,
                "TAIA_STRINGS_DIR": str(root),
            }
            runs = [
                run_cli(which, ["pull", "--locale", "de", "--json"], env),
                run_cli(which, ["push", "--json"], env),
            ]
            outcomes[which] = (
                [
                    (r.code, r.out.replace(url, "<URL>"), r.err.replace(url, "<URL>").replace(str(root), "<DIR>"))
                    for r in runs
                ],
                list(handler.hits),
            )
        finally:
            server.shutdown()
            server.server_close()
    assert outcomes["py"] == outcomes["js"], label
    if attrs["mode"] == "loop":
        assert len([h for h in outcomes["js"][1] if h[0] == "GET"]) >= 5


@pytest.mark.parametrize("shape", ["self-loop", "two-cycle", "locale-folder"])
def test_a_symlink_loop_fails_the_locale_before_anything_is_written_in_both(shape, tmp_path, servers):
    fake = servers()
    for lang in ("de", "sl"):
        fake.add_job(PROJECT_ID, lang)
        fake.set_translation(PROJECT_ID, "homepage.title", lang, f"Hallo {lang}")
    fake.set_translation(PROJECT_ID, "loop/x.json#k", "de", "boom")
    results = []
    for which in ("py", "js"):
        root, _ = make_scene("docusaurus", None, None, tmp_path, which)
        de = root / "i18n" / "de"
        if shape == "locale-folder":  # the target loops and so does the base: Python names the target
            shutil.rmtree(de, ignore_errors=True)
            de.symlink_to("de")
        elif shape == "self-loop":
            de.mkdir(parents=True, exist_ok=True)
            (de / "loop").symlink_to("loop")
        else:
            de.mkdir(parents=True, exist_ok=True)
            (de / "loop").symlink_to("other")
            (de / "other").symlink_to("loop")
        before = tree(root)
        res = run_cli(which, ["pull", "--locale", "de", "--locale", "sl", "--json"], env_for(fake, root))
        results.append((res, root, before))
    (py, rp, bp), (js, rj, bj) = results
    assert py.code == js.code == 2, (py, js)
    same_result(py, js, [rp, fake], [rj, fake])
    assert js.json()["de"]["error"].startswith("RuntimeError: Symlink loop from ")
    # nothing of the looping locale was written; only the other locale and the state changed
    changed = {k for k in tree(rj) if tree(rj)[k] != bj.get(k)}
    assert not any(k.startswith("i18n/de/") for k in changed), changed
    assert tree(rp) == tree(rj)


# --- (f) format "po": the same checks the json format gets ------------------------------
#
# Both CLIs run against the shared fixtures/po trees plus an "edge" tree built here (apostrophes,
# quotes, newlines, long lines that wrap, non-ASCII, empty msgstr, fuzzy, plurals, obsolete
# entries). Plural keys are seeded with set_plural_translation, so the CLDR categories reach
# the pull the way the real server sends them.

PO_EDGE_SOURCE = r'''# Source. Edge cases.
msgid ""
msgstr ""
"Project-Id-Version: edge 1.0\n"
"Language: en\n"
"MIME-Version: 1.0\n"
"Content-Type: text/plain; charset=UTF-8\n"
"Content-Transfer-Encoding: 8bit\n"
"Plural-Forms: nplurals=2; plural=(n != 1);\n"

#. Translators: the user's name, in quotes.
msgid "It's \"quoted\" and it's fine"
msgstr ""

msgid "Line one\nLine two\nLine three\n"
msgstr ""

msgid "A very long sentence that goes on and on and on, well past seventy-six columns, so that gettext would wrap it somewhere in the middle of the line when it writes it out again."
msgstr ""

msgid "Tab\there and back\\slash"
msgstr ""

msgid "Žiga's čaj in Škofja Loka 😀"
msgstr ""

#, fuzzy
#| msgid "Old text"
msgid "Fuzzy in source"
msgstr "Whatever"

msgctxt "menu"
msgid "Open"
msgstr ""

msgctxt "state"
msgid "Open"
msgstr ""

msgid "  padded  "
msgstr ""

msgid "\nleading newline"
msgstr ""

msgid "trailing newline\n"
msgstr ""

#. Translators: the number of files.
#, c-format
msgid "%d file"
msgid_plural "%d files"
msgstr[0] ""
msgstr[1] ""

msgctxt "cart"
msgid "%d item"
msgid_plural "%d items"
msgstr[0] ""
msgstr[1] ""

msgid "Sane"
msgstr ""

#~ msgid "Gone"
#~ msgstr "Weg"
'''

PO_EDGE_TARGET = r'''# German.
msgid ""
msgstr ""
"Project-Id-Version: edge 1.0\n"
"Language: de\n"
"MIME-Version: 1.0\n"
"Content-Type: text/plain; charset=UTF-8\n"
"Content-Transfer-Encoding: 8bit\n"
"Plural-Forms: nplurals=2; plural=(n != 1);\n"

#, fuzzy
#| msgid "It's quoted"
msgid "It's \"quoted\" and it's fine"
msgstr "Alt"

msgid "Sane"
msgstr "Gesund"

msgid "Only German"
msgstr "Nur Deutsch"

#, fuzzy
msgid "%d file"
msgid_plural "%d files"
msgstr[0] "alt"
msgstr[1] "alt"

#~ msgctxt "state"
#~ msgid "Open"
#~ msgstr "Offen"
'''

PO_CASES = [
    ("basic", "{locale}.po", None),
    ("crlf", "{locale}.po", None),
    ("plurals", "{locale}.po", None),
    ("pot", "languages/plugin-{locale}.po", "languages/plugin.pot"),
    ("edge", "{locale}.po", None),
    ("edge-new-target", "{locale}.po", None),
]
PO_SCENES = [pytest.param(c, p, s, id=f"po-{c}") for c, p, s in PO_CASES]


def po_scene(tmp_path: Path, name: str, case: str, path: str, source_path: str | None):
    """(root, flags, cwd): a copy of a PO tree; `source_path` can only come from the TOML."""
    dest = tmp_path / name
    if case.startswith("edge"):
        dest.mkdir()
        (dest / "en.po").write_bytes(PO_EDGE_SOURCE.encode("utf-8"))
        if case == "edge":
            (dest / "de.po").write_bytes(PO_EDGE_TARGET.encode("utf-8"))
    else:
        shutil.copytree(FIXTURES / "po" / case, dest)
    cwd = tmp_path / f"{name}-cwd"
    cwd.mkdir()
    if source_path is not None:
        (cwd / "taia-strings.toml").write_text(f'source_path = "{source_path}"\n', encoding="utf-8")
    return dest, ["--format", "po", "--path", path], cwd


PLURAL_CATEGORIES = {
    "de": ("one", "other"),
    "sl": ("one", "two", "few", "other"),
    "pl": ("one", "few", "many", "other"),
    "fr": ("one", "other"),
    "ja": ("other",),
}


def seed_po(fake: FakeTaia, language: str = "de", salt: int = 0, drop: tuple[str, ...] = ()) -> list[str]:
    """Approve tricky text for every key; plural keys get a form per CLDR category."""
    segments = fake.state.projects[PROJECT_ID].segments
    keys = sorted(segments)
    for i, key in enumerate(keys):
        text = TRICKY[(i + salt) % len(TRICKY)]
        if segments[key].forms is not None:
            forms = {c: f"{text} [{c}]" for c in PLURAL_CATEGORIES[language] if c not in drop}
            fake.set_plural_translation(PROJECT_ID, key, language, forms)
        else:
            fake.set_translation(PROJECT_ID, key, language, text)
    return keys


@pytest.mark.parametrize("case,path,source_path", PO_SCENES)
def test_po_pull_writes_the_same_bytes_as_python_including_plurals_then_a_delta(
    case, path, source_path, tmp_path, servers
):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = po_scene(tmp_path, "py", case, path, source_path)
    js_root, _, _ = po_scene(tmp_path, "js", case, path, source_path)
    pushed = run_cli("py", ["push", *flags], env_for(fake, py_root), cwd)
    assert pushed.code == 0, pushed
    seed_po(fake)
    for round_no, extra in enumerate([[], ["--json"]], start=1):
        py, js = both(
            ["pull", "--locale", "de", *flags, *extra],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], f"pull round {round_no}")
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), f"round {round_no}"
        # a change in Taia: every key changes
        seed_po(fake, salt=3 + round_no)
    assert (js_root / ".taia-strings" / "state.json").is_file()


@pytest.mark.parametrize("case,path,source_path", PO_SCENES)
def test_po_preview_full_and_dry_run_pulls_match(case, path, source_path, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = po_scene(tmp_path, "py", case, path, source_path)
    js_root, _, _ = po_scene(tmp_path, "js", case, path, source_path)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    keys = seed_po(fake)
    singles = [k for k in keys if fake.state.projects[PROJECT_ID].segments[k].forms is None]
    fake.set_translation(PROJECT_ID, singles[0], "de", "Entwurf", status="draft")
    for argv in (
        ["--dry-run", "--json"],
        ["--preview"],
        ["--full", "--json"],
        [],
        ["--preview", "--dry-run"],
        [],
    ):
        py, js = both(
            ["pull", "--locale", "de", *flags, *argv],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert tree(py_root) == tree(js_root), argv


@pytest.mark.parametrize("language", ["sl", "pl", "fr", "ja"])
def test_po_pull_into_other_plural_rules_matches(language, tmp_path, servers):
    """Four, three, two and one form: new files get the table's header, plural entries the right order."""
    fake = servers()
    fake.add_job(PROJECT_ID, language)
    py_root, flags, cwd = po_scene(tmp_path, "py", "edge-new-target", "{locale}.po", None)
    js_root, _, _ = po_scene(tmp_path, "js", "edge-new-target", "{locale}.po", None)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_po(fake, language)
    py, js = both(
        ["pull", "--locale", language, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root)
    assert (js_root / f"{language}.po").is_file()


def test_po_a_plural_missing_a_category_is_never_written_and_both_say_so(tmp_path, servers):
    """SAFETY: Taia sends `one` but not `other` for a German plural. Neither CLI may write the
    entry (a plural without `other` blanks the string in the app); the rest of the file is
    still pulled. On a delta the key is simply absent from the export."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = po_scene(tmp_path, "py", "plurals", "{locale}.po", None)
    js_root, _, _ = po_scene(tmp_path, "js", "plurals", "{locale}.po", None)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_po(fake, "de", drop=("other",))
    before = tree(js_root)
    py, js = both(
        ["pull", "--locale", "de", *flags, "--json"], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert tree(py_root) == tree(js_root)
    after = tree(js_root)
    de = after["de.po"].decode("utf-8")
    # the existing German plural keeps both of its forms; the singular was still pulled
    assert 'msgstr[0] "%d Datei"' in de and 'msgstr[1] "%d Dateien"' in de
    assert "[one]" not in de
    assert after["de.po"] != before["de.po"]
    assert "did not send every plural form" in js.err, js


def test_po_a_plural_with_no_usable_category_is_absent_from_the_file_in_both(tmp_path, servers):
    """A new target (sl) where the export has only `other`: the plural entries stay empty."""
    fake = servers()
    fake.add_job(PROJECT_ID, "sl")
    py_root, flags, cwd = po_scene(tmp_path, "py", "edge-new-target", "{locale}.po", None)
    js_root, _, _ = po_scene(tmp_path, "js", "edge-new-target", "{locale}.po", None)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_po(fake, "sl", drop=("one", "two", "few"))
    py, js = both(
        ["pull", "--locale", "sl", *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert tree(py_root) == tree(js_root)
    # Not just parity: the `other`-only forms are written nowhere, and the refusal is said.
    for root in (py_root, js_root):
        assert "[other]" not in (root / "sl.po").read_text(encoding="utf-8")
    assert "did not send every plural form" in py.err
    assert "did not send every plural form" in js.err


PO_HEADERS = {
    "spacing": "nplurals=2;plural=n!=1;",
    "spacing-parens": "nplurals=2; plural = ( n != 1 ) ;",
    "different-expr": "nplurals=2; plural=(n > 1);",
    "unreadable": "nplurals=2; plural=(n ~ 1);",
    "no-expr": "nplurals=2;",
    "no-header": None,
    "pot-placeholder": "nplurals=INTEGER; plural=EXPRESSION;",
    "wrong-count": "nplurals=3; plural=(n==1 ? 0 : n==2 ? 1 : 2);",
    "huge-number": "nplurals=2; plural=(n != 1) * 99999999999999999999999 + 0 * 99999999999999999999999;",
    "overlong": "nplurals=2; plural=" + "(" * 30 + "n != 1" + ")" * 30 + ";",
    "too-deep": "nplurals=2; plural=" + "(" * 60 + "n != 1" + ")" * 60 + ";",
    "division": "nplurals=2; plural=(n != 1) + 0 / 0;",
    "ternary": "nplurals=2; plural=(n == 1 ? 0 : 1);",
    "not": "nplurals=2; plural=!(n == 1);",
    "small-n-only": "nplurals=2; plural=(n == 1 || n == 100001 ? 0 : 1);",
}


@pytest.mark.parametrize("label", list(PO_HEADERS))
@pytest.mark.parametrize("language", ["de", "xx"])
def test_po_plural_forms_headers_are_accepted_and_refused_alike(label, language, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, language)
    roots = []
    for name in ("py", "js"):
        root, flags, cwd = po_scene(tmp_path, name, "plurals", "{locale}.po", None)
        text = (root / "de.po").read_text(encoding="utf-8")
        value = PO_HEADERS[label]
        text = text.replace('"Language: de\\n"', f'"Language: {language}\\n"')
        replacement = "" if value is None else f'"Plural-Forms: {value}\\n"\n'
        text = re.sub(r'"Plural-Forms: [^"]*\\n"\n', lambda _m, r=replacement: r, text)
        (root / f"{language}.po").write_text(text, encoding="utf-8")
        roots.append(root)
    py_root, js_root = roots
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    segments = fake.state.projects[PROJECT_ID].segments
    PLURAL_CATEGORIES.setdefault("xx", ("one", "other"))
    for i, key in enumerate(sorted(segments)):
        if segments[key].forms is not None:
            fake.set_plural_translation(PROJECT_ID, key, language, {"one": f"{i} eins", "other": f"{i} viele"})
        else:
            fake.set_translation(PROJECT_ID, key, language, f"T{i}")
    py, js = both(
        ["pull", "--locale", language, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake], label)
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root), label


PO_LATVIAN = {
    "cldr": "nplurals=3; plural=(n%10==0 || (n%100>=11 && n%100<=19) ? 0 : n%10==1 && n%100!=11 ? 1 : 2);",
    "classic": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2);",
    "other-order": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 1 : n != 0 ? 0 : 2);",
}


@pytest.mark.parametrize("label", list(PO_LATVIAN))
def test_po_latvian_files_in_either_accepted_order_are_written_alike(label, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "lv")
    roots = []
    for name in ("py", "js"):
        root, flags, cwd = po_scene(tmp_path, name, "plurals", "{locale}.po", None)
        text = (root / "de.po").read_text(encoding="utf-8")
        text = text.replace('"Language: de\\n"', '"Language: lv\\n"')
        replacement = f'"Plural-Forms: {PO_LATVIAN[label]}\\n"'
        text = re.sub(r'"Plural-Forms: [^"]*\\n"', lambda _m, r=replacement: r, text)
        (root / "lv.po").write_text(text, encoding="utf-8")
        roots.append(root)
    py_root, js_root = roots
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    for key, seg in sorted(fake.state.projects[PROJECT_ID].segments.items()):
        if seg.forms is not None:
            fake.set_plural_translation(
                PROJECT_ID, key, "lv", {"zero": "nulle", "one": "viens", "other": "daudz"}
            )
        else:
            fake.set_translation(PROJECT_ID, key, "lv", "lv:" + key)
    py, js = both(
        ["pull", "--locale", "lv", *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake], label)
    assert tree(py_root) == tree(js_root), label


BAD_PO = {
    "no-colon": 'msgid "a"\nmsgstr "b"\ngarbage line\n',
    "truncated": 'msgctxt "x"\n',
    "no-msgstr": 'msgid "a"\n\nmsgid "b"\nmsgstr "c"\n',
    "duplicate": 'msgid "a"\nmsgstr ""\n\nmsgid "a"\nmsgstr ""\n',
    "bad-escape": 'msgid "a\\q"\nmsgstr ""\n',
    "lone-backslash": 'msgid "a\\"\nmsgstr ""\n',
    "unescaped-quote": 'msgid "a"b"\nmsgstr ""\n',
    "octal-nul": 'msgid "a\\000"\nmsgstr ""\n',
    "hex-big": 'msgid "a\\x100"\nmsgstr ""\n',
    "bytes-ok": 'msgid "caf\\303\\251"\nmsgstr ""\n',
    "bytes-bad": 'msgid "caf\\303"\nmsgstr ""\n',
    "second-msgstr": 'msgid "a"\nmsgstr "x"\nmsgstr "y"\n',
    "plural-before-id": 'msgid_plural "a"\nmsgstr ""\n',
    "continuation": '"orphan"\nmsgid "a"\nmsgstr ""\n',
    "charset": 'msgid ""\nmsgstr "Content-Type: text/plain; charset=ISO-8859-1\\n"\n',
    "invalid-utf8": b'msgid "\xff"\nmsgstr ""\n',
    "empty": "",
    "only-header": 'msgid ""\nmsgstr ""\n',
    "bom-crlf": '﻿msgid "a"\r\nmsgstr ""\r\n',
    "msgctxt-glued": 'msgid "a"\nmsgstr ""\nmsgctxt "c"\nmsgid "a"\nmsgstr ""\n',
    "unicode-digit-index": 'msgid "a"\nmsgid_plural "b"\nmsgstr[١] ""\n',
}


@pytest.mark.parametrize("label", list(BAD_PO))
@pytest.mark.parametrize("side", ["source", "target"])
def test_reading_or_pulling_into_an_odd_po_file_reports_the_same(label, side, tmp_path, servers):
    value = BAD_PO[label]
    data = value if isinstance(value, bytes) else value.encode("utf-8")
    flags = ["--format", "po", "--path", "{locale}.po"]
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root = tmp_path / which
        shutil.copytree(FIXTURES / "po" / "plurals", root)
        if side == "source":
            (root / "en.po").write_bytes(data)
            argv = ["push", *flags, "--json"]
        else:
            (root / "de.po").write_bytes(data)
            argv = ["pull", "--locale", "de", *flags, "--json"]
            for key in ["Save", "%d file", "cart\x04%d item", "Cancel"]:
                fake.set_translation(PROJECT_ID, key, "de", "Neu " + key.replace("\x04", "|"))
        results.append((run_cli(which, argv, env_for(fake, root)), root, fake))
    (py, rp, fp), (js, rj, fj) = results
    same_result(py, js, [rp, fp], [rj, fj], label)
    assert tree(rp) == tree(rj), label


@pytest.mark.parametrize("case,path,source_path", PO_SCENES)
@pytest.mark.parametrize("extra", [[], ["--chunk-size", "2"], ["--json"], ["--dry-run"]], ids=lambda e: " ".join(e) or "plain")
def test_po_push_sends_identical_requests(case, path, source_path, extra, tmp_path, servers, recorder):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = po_scene(tmp_path, "py", case, path, source_path)
    js_root, _, _ = po_scene(tmp_path, "js", case, path, source_path)
    recorder.raw.clear()
    py = run_cli("py", ["push", *flags, *extra], env_for(py_server, py_root), cwd)
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", *flags, *extra], env_for(js_server, js_root), cwd)
    js_bodies = list(recorder.raw)
    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert py_bodies == js_bodies
    assert [json.dumps(b) for _, _, b in py_server.request_log] == [
        json.dumps(b) for _, _, b in js_server.request_log
    ]
    if "--dry-run" not in extra:
        py_segments = py_server.state.projects[PROJECT_ID].segments
        js_segments = js_server.state.projects[PROJECT_ID].segments
        assert sorted(py_segments) == sorted(js_segments)
        assert {k: s.forms for k, s in py_segments.items()} == {k: s.forms for k, s in js_segments.items()}
        assert py_bodies, "nothing was pushed"
        if case in ("plurals", "edge"):
            assert any('"forms"' in b for b in js_bodies), "no plural was pushed"


@pytest.mark.parametrize("first,second", [("py", "js"), ("js", "py")])
def test_po_a_state_file_and_the_key_set_are_shared_between_the_clis(first, second, tmp_path, servers):
    for case, path, source_path in PO_CASES[:5]:
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root, flags, cwd = po_scene(tmp_path, f"{first}-{case}", case, path, source_path)
        env = env_for(fake, root)
        one = run_cli(first, ["push", *flags, "--json"], env, cwd)
        assert one.code == 0, one
        keys = sorted(fake.state.projects[PROJECT_ID].segments)
        seed_po(fake)
        a = run_cli(first, ["pull", "--locale", "de", *flags], env, cwd)
        assert a.code == 0, a
        state_bytes = (root / ".taia-strings" / "state.json").read_bytes()
        b = run_cli(second, ["pull", "--locale", "de", *flags, "--json"], env, cwd)
        assert b.code == 0 and b.json()["de"]["unchanged"] is True, (case, b)
        assert (root / ".taia-strings" / "state.json").read_bytes() == state_bytes
        fake.request_log.clear()
        two = run_cli(second, ["push", *flags, "--archive-missing", "--json"], env, cwd)
        assert two.code == 0, two
        label = f"{first}->{second} {case}"
        assert two.json()["created"] == 0 and two.json()["archived"] == 0, label
        assert two.json()["missing_keys"] == [], label
        assert sorted(fake.state.projects[PROJECT_ID].segments) == keys, label


# --- (g) format "android": the same checks the po format gets -------------------------------
#
# Both CLIs run against the shared fixtures/android tree plus "edge" trees built here (escaped
# apostrophes and quotes, `\n`, quoted whitespace, entities, CDATA, xliff:g and <b> markup,
# translatable="false", a string-array, product variants, plurals with all six categories and one
# without `other`, a CRLF + BOM file, a self-closing root and a missing target file). Plural keys
# are seeded with set_plural_translation, so the CLDR categories reach the pull the way the real
# server sends them. The Python CLI is the reference for every byte.

ANDROID_EDGE_SOURCE = r'''<?xml version="1.0" encoding="utf-8"?>
<resources xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2"
    xmlns:tools="http://schemas.android.com/tools">

    <!-- Apostrophe, quote and newline escapes. -->
    <string name="apostrophe">It\'s \"quoted\" and it\'s fine</string>
    <string name="newline">Line one\nLine two\n</string>
    <string name="quoted_ws">"  keep   these  "</string>
    <string name="entities">Fish &amp; chips &lt;3 &#169; &#x20AC; &quot;q&quot;</string>
    <string name="cdata"><![CDATA[<b>Bold</b> & <a href="https://example.com/?a=1&b=2">link</a>]]></string>
    <string name="markup" tools:ignore="TypographyDashes">Hi <xliff:g id="name" example="Ana">%1$s</xliff:g>, you have <xliff:g id="n">%2$d</xliff:g> new <b>messages</b></string>
    <string name="styled">Read the <b>terms</b> and <i>privacy</i>.</string>
    <string name="no_translate" translatable="false">Voltair</string>
    <string name="ref">@string/no_translate</string>
    <string name="at">\@handle and \?what</string>
    <string name="unicode">Žiga\'s čaj é 😀</string>
    <string name="price" formatted="false">Only 100% sure</string>
    <string name="variant" product="tablet">Tablet</string>
    <string name="variant" product="default">Phone</string>
    <string name="padded">  padded  </string>
    <string name="empty"/>
    <string-array name="colors">
        <item>Red</item>
    </string-array>
    <integer name="max">9</integer>

    <!-- The number of files. -->
    <plurals name="files">
        <item quantity="one">%d file</item>
        <item quantity="other">%d files</item>
    </plurals>
    <plurals name="broken_plural">
        <item quantity="one">%d broken</item>
    </plurals>
    <plurals name="all_six" tools:ignore="UnusedQuantity">
        <item quantity="zero">no days</item>
        <item quantity="one">%d day</item>
        <item quantity="two">two days</item>
        <item quantity="few">a few days</item>
        <item quantity="many">many days</item>
        <item quantity="other">%d days</item>
    </plurals>
    <string name="last">Last</string>
</resources>
'''

ANDROID_EDGE_TARGET = r'''<?xml version="1.0" encoding="utf-8"?>
<!-- German. -->
<resources
    xmlns:tools="http://schemas.android.com/tools">
  <string name="apostrophe" >Alt</string >
  <string   tools:ignore="MissingTranslation"   name="padded">alt</string>
  <string name="only_german">Nur Deutsch</string>
  <plurals name="files">
    <item quantity="one">%d Datei</item>
    <item quantity="other">%d Dateien</item>
  </plurals>
  <string name="last"/>
</resources>
'''

ANDROID_CASES = [
    "fixture",
    "edge",
    "edge-crlf",
    "edge-new-target",
    "edge-empty-root",
]
ANDROID_SCENES = [pytest.param(c, id=f"android-{c}") for c in ANDROID_CASES]
ANDROID_RES = Path("app/src/main/res")


def android_scene(tmp_path: Path, name: str, case: str):
    """(root, flags, cwd): a copy of an Android tree."""
    dest = tmp_path / name
    if case == "fixture":
        shutil.copytree(FIXTURES / "android", dest)
    else:
        src = ANDROID_EDGE_SOURCE.encode("utf-8")
        tgt = ANDROID_EDGE_TARGET.encode("utf-8")
        if case == "edge-crlf":
            src = b"\xef\xbb\xbf" + src.replace(b"\n", b"\r\n")
            tgt = tgt.replace(b"\n", b"\r\n")
        if case == "edge-empty-root":
            tgt = b'<?xml version="1.0" encoding="utf-8"?>\n<resources xmlns:tools="http://schemas.android.com/tools" />\n'
        (dest / ANDROID_RES / "values").mkdir(parents=True)
        (dest / ANDROID_RES / "values" / "strings.xml").write_bytes(src)
        if case != "edge-new-target":
            (dest / ANDROID_RES / "values-de").mkdir(parents=True)
            (dest / ANDROID_RES / "values-de" / "strings.xml").write_bytes(tgt)
    cwd = tmp_path / f"{name}-cwd"
    cwd.mkdir()
    return dest, ["--format", "android"], cwd


ANDROID_EXTRAS = [
    "Übersetzt",
    'Zitat "x" \\ back / slash',
    "Zeile1\nZeile2",
    "Tab\tTab",
    "😀 Emoji   sep",
    "l'ami & co <3",
    "@home",
    "?what",
    "  gap  ",
    "a  b",
    "ctrl \x01 char",
    "Žiga's čaj",
]


def seed_android(fake: FakeTaia, language: str = "de", salt: int = 0, drop: tuple[str, ...] = ()) -> list[str]:
    """Approve text for every key: the source text with a tricky tail (so most pass the
    placeholder check), the tail alone (so some are refused) or the source text itself;
    plural keys get a form per CLDR category."""
    segments = fake.state.projects[PROJECT_ID].segments
    keys = sorted(segments)
    for i, key in enumerate(keys):
        seg = segments[key]
        extra = ANDROID_EXTRAS[(i + salt) % len(ANDROID_EXTRAS)]
        if seg.forms is not None:
            base = seg.forms.get("other") or key
            forms = {c: f"{base} [{c}] {extra}" for c in PLURAL_CATEGORIES[language] if c not in drop}
            fake.set_plural_translation(PROJECT_ID, key, language, forms)
        else:
            mode = (i + salt) % 4
            text = {0: f"{seg.source_text} {extra}", 1: extra, 2: seg.source_text, 3: f"{seg.source_text}{extra}"}[mode]
            fake.set_translation(PROJECT_ID, key, language, text)
    return keys


@pytest.mark.parametrize("case", ANDROID_SCENES)
def test_android_pull_writes_the_same_bytes_as_python_including_plurals_then_a_delta(case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = android_scene(tmp_path, "py", case)
    js_root, _, _ = android_scene(tmp_path, "js", case)
    pushed = run_cli("py", ["push", *flags], env_for(fake, py_root), cwd)
    assert pushed.code == 0, pushed
    seed_android(fake)
    changed = False
    for round_no, extra in enumerate([[], ["--json"]], start=1):
        before = tree(py_root)
        py, js = both(
            ["pull", "--locale", "de", *flags, *extra],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], f"pull round {round_no}")
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), f"round {round_no}"
        changed = changed or tree(py_root) != before
        # a change in Taia: every key changes
        seed_android(fake, salt=3 + round_no)
    assert changed, "the pull wrote nothing, so nothing was compared"
    assert (js_root / ".taia-strings" / "state.json").is_file()


@pytest.mark.parametrize("case", ANDROID_SCENES)
def test_android_preview_full_and_dry_run_pulls_match(case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = android_scene(tmp_path, "py", case)
    js_root, _, _ = android_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    keys = seed_android(fake)
    singles = [k for k in keys if fake.state.projects[PROJECT_ID].segments[k].forms is None]
    fake.set_translation(PROJECT_ID, singles[0], "de", "Entwurf", status="draft")
    for argv in (
        ["--dry-run", "--json"],
        ["--preview"],
        ["--full", "--json"],
        [],
        ["--preview", "--dry-run"],
        [],
    ):
        py, js = both(
            ["pull", "--locale", "de", *flags, *argv],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert tree(py_root) == tree(js_root), argv


@pytest.mark.parametrize("language", ["sl", "pl", "fr", "ja"])
@pytest.mark.parametrize("case", ["fixture", "edge-new-target"])
def test_android_pull_into_other_plural_rules_matches(language, case, tmp_path, servers):
    """Four, three, two and one form: new files and existing ones get the categories Taia sent."""
    fake = servers()
    fake.add_job(PROJECT_ID, language)
    py_root, flags, cwd = android_scene(tmp_path, "py", case)
    js_root, _, _ = android_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_android(fake, language)
    py, js = both(
        ["pull", "--locale", language, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root)
    path = js_root / ANDROID_RES / f"values-{language}" / "strings.xml"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    for category in PLURAL_CATEGORIES[language]:
        assert f'<item quantity="{category}">' in text, (language, category)


@pytest.mark.parametrize("case", ["fixture", "edge"])
def test_android_a_plural_missing_other_is_never_written_and_both_say_so(case, tmp_path, servers):
    """SAFETY: Taia sends `one` but not `other` for a German plural. Neither CLI may write the
    plural (a `<plurals>` without `other` breaks the string in the app); the rest of the file is
    still pulled, and the existing plural keeps both of its forms."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = android_scene(tmp_path, "py", case)
    js_root, _, _ = android_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_android(fake, "de", drop=("other",))
    before = tree(js_root)
    py, js = both(
        ["pull", "--locale", "de", *flags, "--json"], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root)
    after = tree(js_root)
    de_rel = str(ANDROID_RES / "values-de" / "strings.xml")
    de = after[de_rel].decode("utf-8")
    assert after[de_rel] != before[de_rel], "the strings were still pulled"
    assert "[one]" not in de, de
    if case == "fixture":
        assert '<item quantity="one">%d Artikel</item>' in de and '<item quantity="other">%d Artikel</item>' in de
        assert 'name="trip_days"' not in de
    else:
        assert '<item quantity="one">%d Datei</item>' in de and '<item quantity="other">%d Dateien</item>' in de
    for result in (py, js):
        assert re.search(r"left \d+ key\(s\) unwritten", result.err), result


def test_android_a_plural_with_only_other_is_written_with_just_other_in_both(tmp_path, servers):
    """A new target where Taia sends only `other`: exactly that item is written, in both."""
    fake = servers()
    fake.add_job(PROJECT_ID, "sl")
    py_root, flags, cwd = android_scene(tmp_path, "py", "edge-new-target")
    js_root, _, _ = android_scene(tmp_path, "js", "edge-new-target")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_android(fake, "sl", drop=("one", "two", "few"))
    py, js = both(
        ["pull", "--locale", "sl", *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert tree(py_root) == tree(js_root)
    text = (js_root / ANDROID_RES / "values-sl" / "strings.xml").read_text(encoding="utf-8")
    assert '<item quantity="other">' in text and '<item quantity="one">' not in text


def test_android_a_blank_plural_form_leaves_the_plural_alone_in_both(tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = android_scene(tmp_path, "py", "fixture")
    js_root, _, _ = android_scene(tmp_path, "js", "fixture")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    fake.set_plural_translation(PROJECT_ID, "cart_items", "de", {"one": "%d A", "other": ""})
    fake.set_plural_translation(PROJECT_ID, "trip_days", "de", {"one": "%d Tag", "other": "%d Tage"})
    py, js = both(
        ["pull", "--locale", "de", *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert tree(py_root) == tree(js_root)
    text = (js_root / ANDROID_RES / "values-de" / "strings.xml").read_text(encoding="utf-8")
    assert '<item quantity="one">%d Artikel</item>' in text and "%d A<" not in text
    assert "%d Tage" in text


ANDROID_LOCALES = [
    ("pt-BR", "values-pt-rBR"),
    ("sr-Latn", "values-b+sr+Latn"),
    ("es-419", "values-b+es+419"),
    ("fil", "values-b+fil"),
    ("he", "values-iw"),
    ("id", "values-in"),
]


@pytest.mark.parametrize("locale,folder", ANDROID_LOCALES)
def test_android_pulls_into_the_right_qualifier_folder_in_both(locale, folder, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, locale)
    py_root, flags, cwd = android_scene(tmp_path, "py", "fixture")
    js_root, _, _ = android_scene(tmp_path, "js", "fixture")
    for root in (py_root, js_root):
        if folder in ("values-iw", "values-in"):
            # only the legacy folder exists: it is the one to write into
            legacy = root / ANDROID_RES / folder
            legacy.mkdir()
            (legacy / "strings.xml").write_bytes(
                b'<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <string name="cancel">x</string>\n</resources>\n'
            )
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    for key in ("cancel", "logout", "welcome"):
        seg = fake.state.projects[PROJECT_ID].segments[key]
        fake.set_translation(PROJECT_ID, key, locale, f"[{locale}] {seg.source_text}")
    fake.set_plural_translation(PROJECT_ID, "cart_items", locale, {"one": "%d a", "other": "%d b"})
    py, js = both(
        ["pull", "--locale", locale, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root)
    assert (js_root / ANDROID_RES / folder / "strings.xml").is_file()
    assert not (js_root / ANDROID_RES / f"values-{locale}").exists() or folder == f"values-{locale}"


def test_android_a_custom_path_and_a_bad_one_behave_alike(tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    roots = []
    for name in ("py", "js"):
        root = tmp_path / name
        (root / "res" / "values").mkdir(parents=True)
        shutil.copy(FIXTURES / "android" / ANDROID_RES / "values" / "strings.xml", root / "res" / "values" / "strings.xml")
        roots.append(root)
    py_root, js_root = roots
    flags = ["--format", "android", "--path", "res/values{qualifier}/strings.xml"]
    assert run_cli("py", ["push", *flags], env_for(fake, py_root)).code == 0
    seed_android(fake)
    py, js = both(["pull", "--locale", "de", *flags], env_for(fake, py_root), env_for(fake, js_root))
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0 and tree(py_root) == tree(js_root)
    assert (js_root / "res" / "values-de" / "strings.xml").is_file()
    for bad in ("res/values/strings.xml", "res/values-{locale}/strings.xml", "../x{qualifier}.xml", "", "a{qualifier}/*.xml"):
        py, js = both(["push", "--format", "android", "--path", bad], env_for(fake, py_root), env_for(fake, js_root))
        same_result(py, js, [py_root, fake], [js_root, fake], bad)
        assert py.code != 0, bad


BAD_ANDROID = {
    "mismatched": '<resources>\n<string name="a">A</resources>',
    "unclosed-root": '<resources><string name="a">A</string>',
    "bare-amp": '<resources><string name="a">A & B</string></resources>',
    "bare-lt": '<resources><string name="a">1 < 2</string></resources>',
    "undefined-entity": '<resources><string name="a">&foo;</string></resources>',
    "char-ref-nul": '<resources><string name="a">&#0;</string></resources>',
    "char-ref-surrogate": '<resources><string name="a">&#xD800;</string></resources>',
    "char-ref-big": '<resources><string name="a">&#x110000;</string></resources>',
    "char-ref-upper-x": '<resources><string name="a">&#X41;</string></resources>',
    "attr-unquoted": '<resources><string name=a>A</string></resources>',
    "attr-duplicate": '<resources><string name="a" name="b">A</string></resources>',
    "attr-lt": '<resources><string name="a<">A</string></resources>',
    "attr-no-space": '<resources><string name="a"x="1">A</string></resources>',
    "attr-undefined-entity": '<resources><string name="a&foo;">A</string></resources>',
    "junk-after-text": '<resources/>x',
    "junk-after-element": '<resources/><resources/>',
    "junk-after-ref": '<resources/>&amp;',
    "empty": "",
    "just-text": "hello",
    "only-decl": '<?xml version="1.0" encoding="utf-8"?>',
    "wrong-root": '<manifest/>',
    "decl-misplaced": ' <?xml version="1.0"?><resources/>',
    "decl-twice": '<?xml version="1.0"?><?xml version="1.0"?><resources/>',
    "decl-standalone": "<?xml version='1.0' standalone='maybe'?><resources/>",
    "decl-no-version": "<?xml encoding='utf-8'?><resources/>",
    "decl-latin1": '<?xml version="1.0" encoding="ISO-8859-1"?><resources><string name="a">A</string></resources>',
    "decl-utf8-spelling": '<?xml version="1.0" encoding="utf8"?><resources><string name="a">A</string></resources>',
    "decl-utf8-nonascii": '<?xml version="1.0" encoding="utf8"?><resources><string name="a">é</string></resources>',
    "decl-utf_8": "<?xml version='1.0' encoding='UTF_8'?><resources><string name='a'>A</string></resources>",
    "utf16-bom": b"\xff\xfe<\x00r\x00/\x00>\x00",
    "charref-leading-zeros": '<resources><string name="a">&#00000000065;&#x00000000042;</string><string name="b" x="&#000000000067;">B</string></resources>',
    "invalid-utf8": b'<resources><string name="a">\xff</string></resources>',
    "doctype": '<!DOCTYPE resources><resources/>',
    "entity-decl": '<!ENTITY a "b"><resources/>',
    "doctype-lowercase": '<!doctype resources><resources/>',
    "cdata-unclosed": '<resources><string name="a"><![CDATA[x</string></resources>',
    "cdata-bracket": '<resources><string name="a"><![CDATA[x]]</string></resources>',
    "cdata-in-prolog": '<![CDATA[x]]><resources/>',
    "comment-dashes": '<resources><!-- a -- b --></resources>',
    "comment-unclosed": '<resources><!-- a </resources>',
    "comment-ends-triple": '<resources><!-- a ---></resources>',
    "pi-unclosed": '<resources><?x </resources>',
    "pi-xml": '<resources><?xml version="1.0"?></resources>',
    "pi-ok": '<resources><?x y?><string name="a">A</string></resources>',
    "control-char": '<resources><string name="a">A\x01</string></resources>',
    "noncharacter": '<resources><string name="a">A￾</string></resources>',
    "cdata-terminator-text": '<resources><string name="a">]]></string></resources>',
    "name-digit": '<resources><1/></resources>',
    "name-nonascii": '<resources><é name="a">A</é></resources>',
    "close-space": '<resources><string name="a">A</string ></resources >',
    "close-attr": '<resources><string name="a">A</string x="1"></resources>',
    "lone-lt": '<resources>\n\n<\n</resources>',
    "multiline-tag-error": '<resources>\n<string\n name="a"\n x=1>A</string></resources>',
    "crlf-lines": '<resources>\r\n<string name="a">A</resources>\r\n',
    "cr-lines": '<resources>\r<string name="a">A</resources>\r',
    "bom-error": b'\xef\xbb\xbf<resources>\n<string name="a">A</resources>',
    "nonascii-column": '<resources>\n<string name="é😀">A</resources>',
    "string-no-name": '<resources><string>A</string></resources>',
    "string-duplicate": '<resources><string name="a">A</string><string name="a">B</string></resources>',
    "string-product-duplicate": '<resources><string name="a" product="x">A</string><string name="a" product="x">B</string></resources>',
    "string-product-ok": '<resources><string name="a" product="x">A</string><string name="a">B</string></resources>',
    "plurals-no-other": '<resources><plurals name="a"><item quantity="one">%d</item></plurals></resources>',
    "plurals-repeated": '<resources><plurals name="a"><item quantity="other">%d</item><item quantity="other">%d</item></plurals></resources>',
    "plurals-empty-item": '<resources><plurals name="a"><item quantity="other">%d</item><item quantity="one"></item></plurals></resources>',
    "plurals-reference": '<resources><plurals name="a"><item quantity="other">%d</item><item quantity="one">@string/x</item></plurals></resources>',
    "plurals-self-closing": '<resources><plurals name="a"/><string name="b">B</string></resources>',
    "plurals-text-between": '<resources><plurals name="a">x<item quantity="other">%d</item></plurals></resources>',
    "plurals-other-element": '<resources><plurals name="a"><b/><item quantity="other">%d</item></plurals></resources>',
    "plurals-comment-inside": '<resources><plurals name="a"><!-- c --><item quantity="other">%d</item></plurals></resources>',
    "plurals-item-attr": '<resources><plurals name="a"><item quantity="other" x="1">%d</item></plurals></resources>',
    "plurals-no-name": '<resources><plurals><item quantity="other">%d</item></plurals></resources>',
    "plurals-nested-markup": '<resources><plurals name="a"><item quantity="other"><b>%d</b> x</item></plurals></resources>',
    "unbound-prefix-in-text": '<resources><string name="a">Hi <z:b>there</z:b></string></resources>',
    "xmlns-in-text": '<resources><string name="a">Hi <q:b xmlns:q="urn:q">there</q:b></string></resources>',
    "space-in-ns-uri": '<resources xmlns:x="a b"><string name="a">A <x:b>b</x:b></string></resources>',
    "xmlns-empty-prefix": '<resources xmlns:x=""><string name="a">A</string></resources>',
}


@pytest.mark.parametrize("label", list(BAD_ANDROID))
@pytest.mark.parametrize("side", ["source", "target"])
def test_android_reading_or_pulling_into_an_odd_file_reports_the_same(label, side, tmp_path, servers):
    value = BAD_ANDROID[label]
    data = value if isinstance(value, bytes) else value.encode("utf-8")
    flags = ["--format", "android"]
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root = tmp_path / which
        shutil.copytree(FIXTURES / "android", root)
        if side == "source":
            (root / ANDROID_RES / "values" / "strings.xml").write_bytes(data)
            argv = ["push", *flags, "--json"]
        else:
            (root / ANDROID_RES / "values-de" / "strings.xml").write_bytes(data)
            argv = ["pull", "--locale", "de", *flags, "--json"]
            for key in ["welcome", "cancel", "a", "b", "logout"]:
                fake.set_translation(PROJECT_ID, key, "de", "Neu " + key)
            fake.set_plural_translation(PROJECT_ID, "cart_items", "de", {"one": "%d A", "other": "%d B"})
            fake.set_plural_translation(PROJECT_ID, "a", "de", {"one": "%d A", "other": "%d B"})
        results.append((run_cli(which, argv, env_for(fake, root)), root, fake))
    (py, rp, fp), (js, rj, fj) = results
    same_result(py, js, [rp, fp], [rj, fj], label)
    assert tree(rp) == tree(rj), label


@pytest.mark.parametrize("label", ["xmlns-in-text", "unbound-prefix-in-text", "plurals-nested-markup", "string-product-ok", "pi-ok", "close-space"])
def test_android_an_odd_source_is_pushed_and_pulled_alike(label, tmp_path, servers):
    """Where the odd file is still valid, a source with it pushes and pulls alike too."""
    value = BAD_ANDROID[label]
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "fr")
        root = tmp_path / which
        (root / ANDROID_RES / "values").mkdir(parents=True)
        (root / ANDROID_RES / "values" / "strings.xml").write_bytes(value.encode("utf-8"))
        pushed = run_cli(which, ["push", "--format", "android", "--json"], env_for(fake, root))
        for key, seg in sorted(fake.state.projects[PROJECT_ID].segments.items()):
            if seg.forms is not None:
                fake.set_plural_translation(PROJECT_ID, key, "fr", {"one": "un", "other": "des"})
            else:
                fake.set_translation(PROJECT_ID, key, "fr", seg.source_text.replace("there", "là").replace("A", "Z"))
        pulled = run_cli(which, ["pull", "--locale", "fr", "--format", "android", "--json"], env_for(fake, root))
        results.append((pushed, pulled, root, fake))
    (p1, p2, rp, fp), (j1, j2, rj, fj) = results
    same_result(p1, j1, [rp, fp], [rj, fj], f"{label} push")
    same_result(p2, j2, [rp, fp], [rj, fj], f"{label} pull")
    assert tree(rp) == tree(rj), label


@pytest.mark.parametrize("case", ANDROID_SCENES)
@pytest.mark.parametrize("extra", [[], ["--chunk-size", "2"], ["--json"], ["--dry-run"]], ids=lambda e: " ".join(e) or "plain")
def test_android_push_sends_identical_requests(case, extra, tmp_path, servers, recorder):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = android_scene(tmp_path, "py", case)
    js_root, _, _ = android_scene(tmp_path, "js", case)
    recorder.raw.clear()
    py = run_cli("py", ["push", *flags, *extra], env_for(py_server, py_root), cwd)
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", *flags, *extra], env_for(js_server, js_root), cwd)
    js_bodies = list(recorder.raw)
    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert py_bodies == js_bodies
    assert [json.dumps(b) for _, _, b in py_server.request_log] == [
        json.dumps(b) for _, _, b in js_server.request_log
    ]
    if "--dry-run" not in extra:
        py_segments = py_server.state.projects[PROJECT_ID].segments
        js_segments = js_server.state.projects[PROJECT_ID].segments
        assert sorted(py_segments) == sorted(js_segments)
        assert {k: s.forms for k, s in py_segments.items()} == {k: s.forms for k, s in js_segments.items()}
        assert {k: (s.source_text, s.context) for k, s in py_segments.items()} == {
            k: (s.source_text, s.context) for k, s in js_segments.items()
        }
        assert py_bodies, "nothing was pushed"
        assert any('"forms"' in b for b in js_bodies), "no plural was pushed"
        # `broken_plural` has no `other`: it is left alone and never reaches the server
        assert "broken_plural" not in js_segments


@pytest.mark.parametrize("first,second", [("py", "js"), ("js", "py")])
def test_android_a_state_file_and_the_key_set_are_shared_between_the_clis(first, second, tmp_path, servers):
    for case in ANDROID_CASES[:4]:
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root, flags, cwd = android_scene(tmp_path, f"{first}-{case}", case)
        env = env_for(fake, root)
        one = run_cli(first, ["push", *flags, "--json"], env, cwd)
        assert one.code == 0, one
        keys = sorted(fake.state.projects[PROJECT_ID].segments)
        seed_android(fake)
        a = run_cli(first, ["pull", "--locale", "de", *flags], env, cwd)
        assert a.code == 0, a
        state_bytes = (root / ".taia-strings" / "state.json").read_bytes()
        b = run_cli(second, ["pull", "--locale", "de", *flags, "--json"], env, cwd)
        assert b.code == 0 and b.json()["de"]["unchanged"] is True, (case, b)
        assert (root / ".taia-strings" / "state.json").read_bytes() == state_bytes
        fake.request_log.clear()
        two = run_cli(second, ["push", *flags, "--archive-missing", "--json"], env, cwd)
        assert two.code == 0, two
        label = f"{first}->{second} {case}"
        assert two.json()["created"] == 0 and two.json()["archived"] == 0, label
        assert two.json()["missing_keys"] == [], label
        assert sorted(fake.state.projects[PROJECT_ID].segments) == keys, label


def test_android_python_push_then_js_pull_over_two_rounds_is_byte_identical_to_python(tmp_path, servers):
    """The headline check: Python pushes, then Python and JS each pull twice into their own
    copy of the tree, and every file matches byte for byte after each round."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.add_job(PROJECT_ID, "sl")
    py_root, flags, cwd = android_scene(tmp_path, "py", "edge")
    js_root, _, _ = android_scene(tmp_path, "js", "edge")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    for round_no in (1, 2):
        for language in ("de", "sl"):
            seed_android(fake, language, salt=round_no)
            py, js = both(
                ["pull", "--locale", language, *flags],
                env_for(fake, py_root),
                env_for(fake, js_root),
                cwd,
                cwd,
            )
            same_result(py, js, [py_root, fake], [js_root, fake], f"{language} round {round_no}")
            assert tree(py_root) == tree(js_root), (language, round_no)


# --- (h) format "ios-strings": the same checks the android format gets -----------------------
#
# Both CLIs run against the shared fixtures/ios-strings tree plus "edge" trees built here (an
# unquoted key and value, `//` and `/* */` comments including same-line ones, escapes of every
# kind, a duplicate key in the target, tight and blank-line spacing, CRLF, CR-only, a UTF-8 BOM,
# UTF-16 in both byte orders, a header, a Base.lproj-only project, a missing and an empty target
# file). The format has no plurals, so the plural checks here are that a plural key from the
# server is left out with the same note in both. The Python CLI is the reference for every byte.

IOS_EDGE_SOURCE = r'''/* Localizable.strings
   Edge cases */

/* Greeting. %@ is the name. */
"greeting" = "Hello, %@!"; // same-line note
// first line
/* second line */
"escapes" = "Tab\there \"quoted\" back\\slash\nnewline \U00e9 \UD83D\UDE00 \101 \q";
unquoted.key-1 = plain_value;
"price" = "Only 100%% sure, %1$@ of %2$lld at %3$.2f";

"unicode" = "Žiga's čaj é 😀 ☕";
"spaced" = "50 % off";
"multi" = "one
two";
"a" = "first";
"a" = "last";
"tight1" = "T1"; "tight2" = "T2";
"last" = "Last"; /* trailing
block */
'''

IOS_EDGE_TARGET = r'''/* Header */

"greeting" = "Hallo, %@!"; // alt
unquoted.key-1 = alt;
  "only_german" = "Nur Deutsch";
"a" = "eins";
"a" = "zwei";
'''

IOS_CASES = [
    "fixture",
    "edge",
    "edge-crlf-bom",
    "edge-cr",
    "edge-utf16-le",
    "edge-utf16-be",
    "edge-new-target",
    "edge-empty-target",
    "edge-base",
]
IOS_SCENES = [pytest.param(c, id=f"ios-{c}") for c in IOS_CASES]


def _ios_encode(text: str, kind: str, eol: str) -> bytes:
    body = text.replace("\n", eol)
    if kind == "utf-8-bom":
        return b"\xef\xbb\xbf" + body.encode("utf-8")
    if kind == "utf-16-le":
        return b"\xff\xfe" + body.encode("utf-16-le")
    if kind == "utf-16-be":
        return b"\xfe\xff" + body.encode("utf-16-be")
    return body.encode("utf-8")


def ios_scene(tmp_path: Path, name: str, case: str):
    """(root, flags, cwd): a copy of an iOS .strings tree."""
    dest = tmp_path / name
    if case == "fixture":
        shutil.copytree(FIXTURES / "ios-strings", dest)
    else:
        kinds = {
            "edge-crlf-bom": ("utf-8-bom", "\r\n"),
            "edge-cr": ("utf-8", "\r"),
            "edge-utf16-le": ("utf-16-le", "\r\n"),
            "edge-utf16-be": ("utf-16-be", "\n"),
        }
        kind, eol = kinds.get(case, ("utf-8", "\n"))
        source_dir = "Base.lproj" if case == "edge-base" else "en.lproj"
        (dest / source_dir).mkdir(parents=True)
        (dest / source_dir / "Localizable.strings").write_bytes(
            _ios_encode(IOS_EDGE_SOURCE, kind, eol)
        )
        if case not in ("edge-new-target", "edge-empty-target"):
            (dest / "de.lproj").mkdir()
            (dest / "de.lproj" / "Localizable.strings").write_bytes(
                _ios_encode(IOS_EDGE_TARGET, kind, eol)
            )
        if case == "edge-empty-target":
            (dest / "de.lproj").mkdir()
            (dest / "de.lproj" / "Localizable.strings").write_bytes(b"  \n")
    cwd = tmp_path / f"{name}-cwd"
    cwd.mkdir()
    return dest, ["--format", "ios-strings"], cwd


IOS_EXTRAS = [
    "Übersetzt",
    'Zitat "x" \\ back / slash',
    "Zeile1\nZeile2",
    "Tab\tTab",
    "😀 Emoji   sep",
    "l'ami & co <3",
    "  gap  ",
    "ctrl \x01 char \u2028 sep",
    "Žiga's čaj",
    "100%% sicher",
]


def seed_ios(fake: FakeTaia, language: str = "de", salt: int = 0) -> list[str]:
    """Approve text for every key: the source text with a tricky tail (so most pass the
    placeholder check), the tail alone (so some are refused) or the source text itself."""
    segments = fake.state.projects[PROJECT_ID].segments
    keys = sorted(segments)
    for i, key in enumerate(keys):
        seg = segments[key]
        extra = IOS_EXTRAS[(i + salt) % len(IOS_EXTRAS)]
        mode = (i + salt) % 4
        text = {0: f"{seg.source_text} {extra}", 1: extra, 2: seg.source_text, 3: f"{seg.source_text}{extra}"}[mode]
        fake.set_translation(PROJECT_ID, key, language, text)
    return keys


@pytest.mark.parametrize("case", IOS_SCENES)
def test_ios_pull_writes_the_same_bytes_as_python_then_a_delta(case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = ios_scene(tmp_path, "py", case)
    js_root, _, _ = ios_scene(tmp_path, "js", case)
    pushed = run_cli("py", ["push", *flags], env_for(fake, py_root), cwd)
    assert pushed.code == 0, pushed
    seed_ios(fake)
    changed = False
    for round_no, extra in enumerate([[], ["--json"]], start=1):
        before = tree(py_root)
        py, js = both(
            ["pull", "--locale", "de", *flags, *extra],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], f"pull round {round_no}")
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), f"round {round_no}"
        changed = changed or tree(py_root) != before
        # a change in Taia: every key changes
        seed_ios(fake, salt=3 + round_no)
    assert changed, "the pull wrote nothing, so nothing was compared"
    assert (js_root / ".taia-strings" / "state.json").is_file()


@pytest.mark.parametrize("link", ["live", "dangling", "dangling-missing-dir"])
def test_ios_a_symlinked_target_is_written_through_alike(link, tmp_path, servers):
    """A target that is a symlink is written through, never replaced by a file, in both CLIs;
    a dangling link creates the file it points to (os.path.realpath is non-strict), and one
    into a folder that does not exist fails that locale in both."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    roots = {}
    for name in ("py", "js"):
        root, flags, cwd = ios_scene(tmp_path, name, "edge-new-target")
        shared = tmp_path / f"{name}-shared"
        if link != "dangling-missing-dir":
            shared.mkdir()
        if link == "live":
            (shared / "de.strings").write_bytes(IOS_EDGE_TARGET.encode("utf-8"))
        (root / "de.lproj").mkdir()
        (root / "de.lproj" / "Localizable.strings").symlink_to(f"../../{name}-shared/de.strings")
        roots[name] = (root, shared)
    pushed = run_cli("py", ["push", *flags], env_for(fake, roots["py"][0]), cwd)
    assert pushed.code == 0, pushed
    seed_ios(fake)
    (py_root, py_shared), (js_root, js_shared) = roots["py"], roots["js"]
    py, js = both(
        ["pull", "--locale", "de", *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    # the temp file's name is random in both, so it is masked before comparing
    tmp_name = re.compile(r"\.de\.strings\.[^/']*\.tmp")
    py, js = (Result(r.code, tmp_name.sub("<tmp>", r.out), r.err) for r in (py, js))
    same_result(py, js, [py_root, py_shared, fake], [js_root, js_shared, fake], "symlinked pull")
    for root in (py_root, js_root):
        assert (root / "de.lproj" / "Localizable.strings").is_symlink()
    if link == "dangling-missing-dir":
        assert py.code != 0, py
        assert not py_shared.exists() and not js_shared.exists()
    else:
        assert py.code == 0, py
        assert (py_shared / "de.strings").read_bytes() == (js_shared / "de.strings").read_bytes()
        assert (py_shared / "de.strings").read_bytes() != IOS_EDGE_TARGET.encode("utf-8")
        assert sorted(p.name for p in py_shared.iterdir()) == ["de.strings"]
        assert sorted(p.name for p in js_shared.iterdir()) == ["de.strings"]


@pytest.mark.parametrize("case", IOS_SCENES)
def test_ios_preview_full_and_dry_run_pulls_match(case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = ios_scene(tmp_path, "py", case)
    js_root, _, _ = ios_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    keys = seed_ios(fake)
    fake.set_translation(PROJECT_ID, keys[0], "de", "Entwurf", status="draft")
    for argv in (
        ["--dry-run", "--json"],
        ["--preview"],
        ["--full", "--json"],
        [],
        ["--preview", "--dry-run"],
        [],
    ):
        py, js = both(
            ["pull", "--locale", "de", *flags, *argv],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert tree(py_root) == tree(js_root), argv


@pytest.mark.parametrize("locale", ["fr", "pt-BR", "zh-Hans", "sr-Latn", "es_419"])
@pytest.mark.parametrize("case", ["fixture", "edge-new-target"])
def test_ios_pull_into_a_new_locale_folder_matches(locale, case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, locale)
    py_root, flags, cwd = ios_scene(tmp_path, "py", case)
    js_root, _, _ = ios_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_ios(fake, locale)
    py, js = both(
        ["pull", "--locale", locale, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert tree(py_root) == tree(js_root)
    assert (js_root / f"{locale}.lproj" / "Localizable.strings").is_file()


def test_ios_a_plural_key_is_left_out_with_the_same_note_in_both(tmp_path, servers):
    """The format has no plurals: a plural key the server sends is named and left out, alike."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = ios_scene(tmp_path, "py", "fixture")
    js_root, _, _ = ios_scene(tmp_path, "js", "fixture")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_ios(fake)
    fake.set_plural_translation(PROJECT_ID, "cart_items", "de", {"one": "%d A", "other": "%d B"})
    py, js = both(
        ["pull", "--locale", "de", *flags, "--json"], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root)
    for result in (py, js):
        assert "plural key(s) left out: format 'ios-strings' does not write plurals yet" in result.err, result
    assert "cart_items" not in (js_root / "de.lproj" / "Localizable.strings").read_text(encoding="utf-8")


def test_ios_pulling_the_source_locale_writes_nothing_and_warns_alike(tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = ios_scene(tmp_path, "py", "edge-base")
    js_root, _, _ = ios_scene(tmp_path, "js", "edge-base")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_ios(fake)
    for locale in ("en", "Base"):
        py, js = both(
            ["pull", "--locale", locale, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
        )
        same_result(py, js, [py_root, fake], [js_root, fake], locale)
        assert tree(py_root) == tree(js_root)


def test_ios_a_custom_path_and_a_bad_one_behave_alike(tmp_path, servers):
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root = tmp_path / which
        (root / "Res" / "en.lproj").mkdir(parents=True)
        (root / "Res" / "en.lproj" / "App.strings").write_text('"a" = "A %@";\n"b" = "B";\n', encoding="utf-8")
        outs = []
        for argv in (
            ["push", "--format", "ios-strings", "--path", "Res/{locale}.lproj/App.strings", "--json"],
            ["pull", "--locale", "de", "--format", "ios-strings", "--path", "Res/{locale}.lproj/App.strings"],
            ["push", "--format", "ios-strings", "--path", "values{qualifier}/x.strings"],
            ["push", "--format", "ios-strings", "--path", "{locale}.lproj/x.xml"],
            ["push", "--format", "ios-strings", "--path", "{locale}/{locale}.strings"],
            ["push", "--format", "ios-strings", "--path", "*/{locale}.strings"],
            ["push", "--format", "ios-strings", "--path", "../{locale}.strings"],
        ):
            if argv[0] == "pull":
                fake.set_translation(PROJECT_ID, "a", "de", "Ä %@")
                fake.set_translation(PROJECT_ID, "b", "de", "Bé")
            outs.append(run_cli(which, argv, env_for(fake, root)))
        results.append((outs, root, fake))
    (po, rp, fp), (jo, rj, fj) = results
    for i, (p, j) in enumerate(zip(po, jo, strict=True)):
        same_result(p, j, [rp, fp], [rj, fj], f"step {i}")
    assert tree(rp) == tree(rj)
    assert (rj / "Res" / "de.lproj" / "App.strings").is_file()


BAD_IOS = {
    "empty": b"",
    "blank": b" \n\n",
    "bom-only-utf8": b"\xef\xbb\xbf",
    "bom-only-utf16": b"\xff\xfe",
    "utf16-no-bom": '"a" = "b";\n'.encode("utf-16-le"),
    "bad-utf8": b'"a" = "\xff\xfe\xfa";\n',
    "bad-utf16-low": b"\xff\xfe\x00\xdc",
    "bad-utf16-high-end": b"\xff\xfe\x00\xd8",
    "bad-utf16-pair": b"\xff\xfe\x00\xd8A\x00",
    "bad-utf16-odd": b"\xff\xfe\x41\x00\x42",
    "no-equals": b'"a" "b";\n',
    "no-semicolon": b'"a" = "b"\n',
    "no-value": b'\n\n"a" = ;',
    "unterminated-string": b'"a" = "b;\n',
    "unterminated-comment": b'/* open\n"a" = "b";',
    "unterminated-trailing-comment": b'"a" = "b"; /* open',
    "short-unicode": b'"a" = "\\U12";',
    "bad-token": b'"a" = {b};',
    "eof-after-key": b'"a"',
    "eof-after-equals": b'"a" =',
    "eof-in-escape": b'"a" = "x\\',
    "cr-error": b'"a" = "b";\r"c" "d";\r',
    "lone-surrogate-escape": b'"a" = "\\UD83D", "b" = "\\UDE00x";\n',
    "surrogate-escape-in-value": b'"a" = "\\UD83Dx\\UD83D\\U0041\\UDE00";\n"b" = "B";\n',
    "octal": b'"a" = "\\101\\7\\0\\1011";\n"b" = "\\777";\n',
    "unknown-escape": b'"a" = "\\q\\\xc3\xa9\\u00e9 \\a\\b\\f\\v";\n"b" = "B";\n',
    "only-comments": b"/* one */\n// two\n",
    "header-then-entries": b'/* h */\n\n/* c */\n"a" = "A";\n',
    "same-line-comments": b'"a" = "A"; // x   \n"b" = "B"; /* y */ "c" = "C"; // z\n',
    "unicode-spaces": '"a"\u00a0=\u2003"B";\n'.encode("utf-8"),
    "unquoted-url": b"u = http://x.io/a?b;\n",
    "key-with-quote": b'"a\\"b" = "B";\n',
}


@pytest.mark.parametrize("label", list(BAD_IOS))
@pytest.mark.parametrize("side", ["source", "target"])
def test_ios_reading_or_pulling_into_an_odd_file_reports_the_same(label, side, tmp_path, servers):
    data = BAD_IOS[label]
    flags = ["--format", "ios-strings"]
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root = tmp_path / which
        shutil.copytree(FIXTURES / "ios-strings", root)
        if side == "source":
            (root / "en.lproj" / "Localizable.strings").write_bytes(data)
            argv = ["push", *flags, "--json"]
        else:
            (root / "de.lproj" / "Localizable.strings").write_bytes(data)
            argv = ["pull", "--locale", "de", *flags, "--json"]
            for key in ["welcome", "cancel", "a", "b", "c", "quote", "cafe", "empty_state"]:
                fake.set_translation(PROJECT_ID, key, "de", "Neu " + key)
        results.append((run_cli(which, argv, env_for(fake, root)), root, fake))
    (py, rp, fp), (js, rj, fj) = results
    same_result(py, js, [rp, fp], [rj, fj], label)
    assert tree(rp) == tree(rj), label


@pytest.mark.parametrize("label", ["only-comments", "header-then-entries", "same-line-comments", "octal", "unknown-escape", "surrogate-escape-in-value", "unquoted-url"])
def test_ios_an_odd_source_is_pushed_and_pulled_alike(label, tmp_path, servers):
    """Where the odd file is still valid, a source with it pushes and pulls alike too."""
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "fr")
        root = tmp_path / which
        (root / "en.lproj").mkdir(parents=True)
        (root / "en.lproj" / "Localizable.strings").write_bytes(BAD_IOS[label])
        pushed = run_cli(which, ["push", "--format", "ios-strings", "--json"], env_for(fake, root))
        for key, seg in sorted(fake.state.projects[PROJECT_ID].segments.items()):
            fake.set_translation(PROJECT_ID, key, "fr", seg.source_text.replace("A", "Z") + " é")
        pulled = run_cli(which, ["pull", "--locale", "fr", "--format", "ios-strings", "--json"], env_for(fake, root))
        results.append((pushed, pulled, root, fake))
    (p1, p2, rp, fp), (j1, j2, rj, fj) = results
    same_result(p1, j1, [rp, fp], [rj, fj], f"{label} push")
    same_result(p2, j2, [rp, fp], [rj, fj], f"{label} pull")
    assert tree(rp) == tree(rj), label


@pytest.mark.parametrize("case", IOS_SCENES)
@pytest.mark.parametrize("extra", [[], ["--chunk-size", "2"], ["--json"], ["--dry-run"]], ids=lambda e: " ".join(e) or "plain")
def test_ios_push_sends_identical_requests(case, extra, tmp_path, servers, recorder):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = ios_scene(tmp_path, "py", case)
    js_root, _, _ = ios_scene(tmp_path, "js", case)
    recorder.raw.clear()
    py = run_cli("py", ["push", *flags, *extra], env_for(py_server, py_root), cwd)
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", *flags, *extra], env_for(js_server, js_root), cwd)
    js_bodies = list(recorder.raw)
    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert py_bodies == js_bodies
    assert [json.dumps(b) for _, _, b in py_server.request_log] == [
        json.dumps(b) for _, _, b in js_server.request_log
    ]
    if "--dry-run" not in extra:
        py_segments = py_server.state.projects[PROJECT_ID].segments
        js_segments = js_server.state.projects[PROJECT_ID].segments
        assert sorted(py_segments) == sorted(js_segments)
        assert {k: (s.source_text, s.context) for k, s in py_segments.items()} == {
            k: (s.source_text, s.context) for k, s in js_segments.items()
        }
        assert py_bodies, "nothing was pushed"


@pytest.mark.parametrize("first,second", [("py", "js"), ("js", "py")])
def test_ios_a_state_file_and_the_key_set_are_shared_between_the_clis(first, second, tmp_path, servers):
    for case in IOS_CASES:
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root, flags, cwd = ios_scene(tmp_path, f"{first}-{case}", case)
        env = env_for(fake, root)
        one = run_cli(first, ["push", *flags, "--json"], env, cwd)
        assert one.code == 0, one
        keys = sorted(fake.state.projects[PROJECT_ID].segments)
        seed_ios(fake)
        a = run_cli(first, ["pull", "--locale", "de", *flags], env, cwd)
        assert a.code == 0, a
        state_bytes = (root / ".taia-strings" / "state.json").read_bytes()
        b = run_cli(second, ["pull", "--locale", "de", *flags, "--json"], env, cwd)
        assert b.code == 0 and b.json()["de"]["unchanged"] is True, (case, b)
        assert (root / ".taia-strings" / "state.json").read_bytes() == state_bytes
        fake.request_log.clear()
        two = run_cli(second, ["push", *flags, "--archive-missing", "--json"], env, cwd)
        assert two.code == 0, two
        label = f"{first}->{second} {case}"
        assert two.json()["created"] == 0 and two.json()["archived"] == 0, label
        assert two.json()["missing_keys"] == [], label
        assert sorted(fake.state.projects[PROJECT_ID].segments) == keys, label


def test_ios_python_push_then_js_pull_over_two_rounds_is_byte_identical_to_python(tmp_path, servers):
    """The headline check: Python pushes, then Python and JS each pull twice into their own
    copy of the tree, and every file matches byte for byte after each round."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.add_job(PROJECT_ID, "fr")
    py_root, flags, cwd = ios_scene(tmp_path, "py", "edge")
    js_root, _, _ = ios_scene(tmp_path, "js", "edge")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    for round_no in (1, 2):
        for language in ("de", "fr"):
            seed_ios(fake, language, salt=round_no)
            py, js = both(
                ["pull", "--locale", language, *flags],
                env_for(fake, py_root),
                env_for(fake, js_root),
                cwd,
                cwd,
            )
            same_result(py, js, [py_root, fake], [js_root, fake], f"{language} round {round_no}")
            assert tree(py_root) == tree(js_root), (language, round_no)


# --- (i) format "xcstrings": the same checks the ios-strings format gets ----------------------
#
# Both CLIs run against the shared fixtures/xcstrings tree plus "edge" catalogs built here (a
# catalog Xcode would write, with `\/` escapes: awkward text (`\/`, quotes, backslashes, `\n`, an
# emoji, a no-break space, U+2028), numbers that must stay as written, the empty-object quirk, plurals
# of every shape, strings left alone for every reason, an existing target with its own state and key
# order, unsorted localizations and a second spelling of a locale), in other layouts too (no trailing
# newline + BOM, 4-space indent, CRLF). A plural that is missing a category is checked in both. The
# Python CLI is the reference for every byte.


def _xu(state: str, value: str) -> dict:
    return {"stringUnit": {"state": state, "value": value}}


def xc_text(strings: dict, source: str = "en", slash: bool = False) -> str:
    """A catalog in Xcode's layout, built independently of the code under test. A value written
    `"@@1.50@@"` becomes the bare number token."""
    text = json.dumps(
        {"sourceLanguage": source, "strings": strings, "version": "1.0"},
        indent=2, ensure_ascii=False, separators=(",", " : "),
    )
    text = re.sub(r"^(\s*)(.*) : \{\}", lambda m: f"{m[1]}{m[2]} : {{\n\n{m[1]}}}", text, flags=re.M)
    text = re.sub(r'"@@(.*?)@@"', r"\1", text)
    if slash:
        text = text.replace("/", "\\/")
    return text + "\n"


def xc_edge(with_de: bool = True) -> dict:
    plural = lambda **forms: {"variations": {"plural": {c: _xu("translated", t) for c, t in forms.items()}}}  # noqa: E731
    de = lambda value: {"de": value} if with_de else {}  # noqa: E731
    return {
        "": {},
        "Cancel": {"localizations": {"ja": _xu("translated", "キャンセル")}},
        "greeting": {
            "comment": "Greeting. %@ is the name.",
            "extractionState": "manual",
            "localizations": de(_xu("needs_review", "Hallo, %@!")),
        },
        "escapes": {
            "comment": 'Escapes: \\ " / tab\t',
            "localizations": {
                "en": _xu("new", 'Slash / back\\slash "quote" new\nline 😀     end'),
                **de({"stringUnit": {"value": "Alt / \\", "state": "new"}, "x": "@@1.50@@"}),
            },
        },
        "price": {"localizations": {"en": _xu("new", "Only 100%% sure, %1$@ of %2$lld at %3$.2f")}},
        "docs/help": {"weight": "@@1E3@@", "big": "@@12345678901234567890123@@"},
        "😀 Žiga's čaj": {"comment": "emoji key"},
        "files": {
            "comment": "Number of files",
            "localizations": {
                "en": plural(one="%lld file", other="%lld files"),
                **de(plural(one="%lld Datei", other="%lld Dateien")),
                "xx": plural(one="%lld a", few="%lld b", other="%lld c"),
            },
        },
        "days": {"localizations": {"en": plural(zero="no days", one="%lld day", other="%lld days")}},
        "no_other": {"localizations": {"en": plural(one="%lld x")}},
        "device": {"localizations": {"en": {"variations": {"device": {"iphone": _xu("new", "Tap")}}}}},
        "sub": {"localizations": {"en": _xu("new", "%#@n@ left")}},
        "off": {"shouldTranslate": False},
        "old": {"extractionState": "stale"},
        "old_empty": {"extractionState": "stale", "localizations": {"en": _xu("new", " ")}},
        "old_plural": {
            "extractionState": "stale",
            "localizations": {"en": plural(one="%lld old", other="%lld olds")},
        },
        "zz_last": {
            "localizations": {
                "pt-BR": _xu("new", "Último"),
                **de({"variations": {"device": {"mac": _xu("translated", "Klick")}}}),
                "af": _xu("new", "Laaste"),
            },
        },
    }


XC_CASES = ["fixture", "infoplist", "edge", "edge-plain", "edge-noncanonical", "edge-crlf", "edge-no-de"]
XC_SCENES = [pytest.param(c, id=f"xc-{c}") for c in XC_CASES]


def xc_scene(tmp_path: Path, name: str, case: str, strings: dict | None = None):
    """(root, flags, cwd): a copy of an Xcode string catalog tree."""
    dest = tmp_path / name
    flags = ["--format", "xcstrings"]
    if case in ("fixture", "infoplist"):
        shutil.copytree(FIXTURES / "xcstrings", dest)
        if case == "infoplist":
            flags += ["--path", "InfoPlist.xcstrings"]
    else:
        dest.mkdir(parents=True)
        strings = strings if strings is not None else xc_edge(with_de=case != "edge-no-de")
        path = dest / "Localizable.xcstrings"
        if case == "edge-plain":
            path.write_bytes(b"\xef\xbb\xbf" + xc_text(strings).rstrip("\n").encode("utf-8"))
        elif case == "edge-noncanonical":
            text = json.dumps(
                {"sourceLanguage": "en", "strings": strings, "version": "1.0"}, indent=4, ensure_ascii=False
            )
            path.write_text(re.sub(r'"@@(.*?)@@"', r"\1", text) + "\n", encoding="utf-8", newline="")
        elif case == "edge-crlf":
            path.write_bytes(xc_text(strings, slash=True).replace("\n", "\r\n").encode("utf-8"))
        else:
            path.write_bytes(xc_text(strings, slash=True).encode("utf-8"))
    cwd = tmp_path / f"{name}-cwd"
    cwd.mkdir()
    return dest, flags, cwd


XC_CATEGORIES = {
    "en": ("one", "other"),
    "es": ("one", "many", "other"),
    "de": ("one", "other"),
    "fr": ("one", "other"),
    "xx": ("one", "other"),
    "ru": ("one", "few", "many", "other"),
    "pt-BR": ("one", "many", "other"),
    "pt_BR": ("one", "many", "other"),
    "zh-Hans": ("other",),
    "sr-Latn": ("one", "few", "other"),
    "es_419": ("one", "many", "other"),
    "ar": ("zero", "one", "two", "few", "many", "other"),
}

XC_EXTRAS = [
    "Übersetzt",
    'Zitat "x" \\ back / slash',
    "Zeile1\nZeile2",
    "Tab\tTab",
    "😀 Emoji   sep   nbsp",
    "l'ami & co <3",
    "  gap  ",
    "ctrl \x01 char \x7f del",
    "Žiga's čaj",
    "100%% sicher",
]


def seed_xc(fake: FakeTaia, language: str = "de", salt: int = 0, drop: tuple[str, ...] = ()) -> list[str]:
    """Approve text for every key: the source text with a tricky tail (so most pass the
    placeholder check), the tail alone (so some are refused) or the source text itself; plural
    keys get a form per category (one salt in four sends text without the placeholder)."""
    segments = fake.state.projects[PROJECT_ID].segments
    keys = sorted(segments)
    for i, key in enumerate(keys):
        seg = segments[key]
        extra = XC_EXTRAS[(i + salt) % len(XC_EXTRAS)]
        mode = (i + salt) % 4
        if seg.forms is not None:
            base = seg.forms.get("other") or key
            text = {0: f"{base} {extra}", 1: extra, 2: base, 3: f"{base}{extra}"}[mode]
            forms = {c: f"{text} [{c}]" if mode != 1 else text for c in XC_CATEGORIES[language] if c not in drop}
            fake.set_plural_translation(PROJECT_ID, key, language, forms)
        else:
            text = {0: f"{seg.source_text} {extra}", 1: extra, 2: seg.source_text, 3: f"{seg.source_text}{extra}"}[mode]
            fake.set_translation(PROJECT_ID, key, language, text)
    return keys


@pytest.mark.parametrize("case", XC_SCENES)
def test_xc_pull_writes_the_same_bytes_as_python_then_a_delta(case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    pushed = run_cli("py", ["push", *flags], env_for(fake, py_root), cwd)
    assert pushed.code == 0, pushed
    seed_xc(fake)
    changed = False
    for round_no, extra in enumerate([[], ["--json"], ["--json"]], start=1):
        before = tree(py_root)
        py, js = both(
            ["pull", "--locale", "de", *flags, *extra],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], f"pull round {round_no}")
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), f"round {round_no}"
        changed = changed or tree(py_root) != before
        # a change in Taia: every key changes
        seed_xc(fake, salt=3 + round_no)
    assert changed, "the pull wrote nothing, so nothing was compared"
    assert (js_root / ".taia-strings" / "state.json").is_file()


@pytest.mark.parametrize("case", XC_SCENES)
def test_xc_preview_full_and_dry_run_pulls_match(case, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    keys = seed_xc(fake)
    singles = [k for k in keys if fake.state.projects[PROJECT_ID].segments[k].forms is None]
    fake.set_translation(PROJECT_ID, singles[0], "de", "Entwurf", status="draft")
    before = last = tree(js_root)
    for argv in (
        ["--dry-run", "--json"],
        ["--preview"],
        ["--full", "--json"],
        [],
        ["--preview", "--dry-run"],
        [],
    ):
        py, js = both(
            ["pull", "--locale", "de", *flags, *argv],
            env_for(fake, py_root),
            env_for(fake, js_root),
            cwd,
            cwd,
        )
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert py.code == 0, (argv, py)
        assert tree(py_root) == tree(js_root), argv
        if "--dry-run" in argv:
            assert tree(js_root) == last, f"a dry run wrote to the catalog: {argv}"
        last = tree(js_root)
    assert tree(js_root) != before, "no pull wrote anything, so nothing was compared"


@pytest.mark.parametrize("locale", ["fr", "ru", "pt-BR", "pt_BR", "zh-Hans", "sr-Latn", "es_419", "ar"])
@pytest.mark.parametrize("case", ["fixture", "edge", "edge-no-de"])
def test_xc_pull_into_a_new_locale_matches(locale, case, tmp_path, servers):
    """A locale the catalog does not hold yet (or holds under another spelling): every category
    the export sent is written, sorted, in the place the sorted keys around it dictate."""
    fake = servers()
    fake.add_job(PROJECT_ID, locale)
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_xc(fake, locale)
    py, js = both(
        ["pull", "--locale", locale, *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
    )
    same_result(py, js, [py_root, fake], [js_root, fake])
    assert py.code == 0, py
    assert tree(py_root) == tree(js_root)
    orig = xc_scene(tmp_path, "orig", case)[0] / "Localizable.xcstrings"
    assert (js_root / "Localizable.xcstrings").read_bytes() != orig.read_bytes(), "nothing was written"
    assert not any(p.suffix == ".lproj" for p in js_root.iterdir())


@pytest.mark.parametrize("case", ["fixture", "edge"])
def test_xc_a_plural_missing_a_category_is_never_written_and_both_say_so(case, tmp_path, servers):
    """SAFETY: Taia sends `one` but not `other` for a German plural. Neither CLI may write the
    plural (an Xcode plural without `other` shows nothing at run time); the rest of the file is
    still pulled and the existing plural keeps both of its forms. A delta where the plural
    changes again reports it the same way in both."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_xc(fake, "de", drop=("other",))
    before = tree(js_root)
    plural_keys = [k for k, s in fake.state.projects[PROJECT_ID].segments.items() if s.forms is not None]
    assert plural_keys
    for round_no, argv in enumerate((["--json"], ["--json"], ["--full", "--json"]), start=1):
        py, js = both(
            ["pull", "--locale", "de", *flags, *argv], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
        )
        same_result(py, js, [py_root, fake], [js_root, fake], f"round {round_no}")
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), round_no
        if round_no == 1:
            # a delta: the plural changes again, still without `other`
            seed_xc(fake, "de", salt=2, drop=("other",))
        for result in (py, js):
            if round_no == 1:
                # xcstrings needs `other` (and only that) of a plural: without it the key is
                # left alone and counted with the empty ones
                assert re.search(r"left alone: .*with an empty source text or translation", result.err), result
    after = tree(js_root)
    assert after["Localizable.xcstrings"] != before["Localizable.xcstrings"], "the strings were still pulled"
    text = after["Localizable.xcstrings"].decode("utf-8")
    assert "[one]" not in text, text
    if case == "fixture":
        assert text.count('"value" : "%lld Artikel"') == 2
    else:
        assert '"value" : "%lld Datei"' in text and '"value" : "%lld Dateien"' in text


def test_xc_a_plural_with_forms_the_export_lacks_is_left_untouched_alike(tmp_path, servers):
    """The file holds a `few` form for a locale Taia sends only `one` and `other` for: replacing
    the set would delete a translated form, so both CLIs leave the plural, say so, and still
    write the rest."""
    fake = servers()
    fake.add_job(PROJECT_ID, "xx")
    py_root, flags, cwd = xc_scene(tmp_path, "py", "edge")
    js_root, _, _ = xc_scene(tmp_path, "js", "edge")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_xc(fake, "xx")
    fake.set_plural_translation(PROJECT_ID, "files", "xx", {"one": "%lld x", "other": "%lld y"})
    for argv in (["--json"], ["--json", "--full"]):
        py, js = both(
            ["pull", "--locale", "xx", *flags, *argv], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
        )
        same_result(py, js, [py_root, fake], [js_root, fake])
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root)
        for result in (py, js):
            assert "left 'files' untouched: the file has `few`, which Taia doesn't send for xx" in result.err, result
    text = (js_root / "Localizable.xcstrings").read_text(encoding="utf-8")
    assert '"value" : "%lld b"' in text  # the held plural is as it was


def test_xc_awkward_text_is_escaped_the_same_way(tmp_path, servers):
    """`\\/`, a quote, a backslash, a newline, an emoji, a no-break space and U+2028 in a pulled
    value, in a catalog that escapes `/` and in one that does not."""
    text = 'Pfad \\/ a/b "zitat" back\\slash \\\\ neu\nzeile 😀     \u0001 \x7f é'
    for case, slash in (("edge", True), ("edge-plain", False)):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        py_root, flags, cwd = xc_scene(tmp_path, f"py-{case}", case)
        js_root, _, _ = xc_scene(tmp_path, f"js-{case}", case)
        assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
        for key in ("Cancel", "escapes", "docs/help", "😀 Žiga's čaj"):
            fake.set_translation(PROJECT_ID, key, "de", text)
        py, js = both(
            ["pull", "--locale", "de", *flags], env_for(fake, py_root), env_for(fake, js_root), cwd, cwd
        )
        same_result(py, js, [py_root, fake], [js_root, fake], case)
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), case
        out = (js_root / "Localizable.xcstrings").read_bytes().decode("utf-8")
        want = 'Pfad \\\\\\/ a\\/b' if slash else 'Pfad \\\\/ a/b'
        assert want in out, out
        assert '\\"zitat\\"' in out and "back\\\\slash" in out and "neu\\nzeile" in out
        assert "😀     \\u0001 \x7f é" in out
        assert out.endswith("\n") == (case != "edge-plain")


@pytest.mark.parametrize("case", ["fixture", "edge"])
def test_xc_include_stale_behaves_identically(case, tmp_path, servers):
    """Stale strings are skipped (and the warning names them) unless --include-stale: on push,
    on a dry run, on pull (the note says how to get them), on a full pull and with archiving."""
    fakes = {"py": servers(), "js": servers()}
    for fake in fakes.values():
        for language in ("de", "es"):
            fake.add_job(PROJECT_ID, language)
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    stale = "Old banner" if case == "fixture" else "old"

    def step(argv, what):
        py = run_cli("py", argv, env_for(fakes["py"], py_root), cwd)
        js = run_cli("js", argv, env_for(fakes["js"], js_root), cwd)
        same_result(py, js, [py_root, fakes["py"]], [js_root, fakes["js"]], what)
        assert tree(py_root) == tree(js_root), what
        assert py.code == 0, py
        return py

    def segments(which):
        return fakes[which].state.projects[PROJECT_ID].segments

    step(["push", *flags, "--dry-run"], "dry run")
    step(["push", *flags, "--include-stale", "--dry-run", "--json"], "dry run with the flag")
    plain = step(["push", *flags, "--json"], "push")
    assert all(stale not in segments(w) for w in fakes)
    assert "Xcode marks stale" in plain.err and "--include-stale" in plain.err
    step(["push", *flags, "--include-stale", "--json"], "push with the flag")
    assert all(stale in segments(w) for w in fakes)
    for fake in fakes.values():
        seed_xc(fake, "de")
        seed_xc(fake, "es")
    def stale_de():
        doc = json.loads((js_root / "Localizable.xcstrings").read_text(encoding="utf-8-sig"))
        return json.dumps(((doc["strings"].get(stale) or {}).get("localizations") or {}).get("de"))

    for argv in (
        ["pull", "--locale", "de"],
        ["pull", "--locale", "es", "--json"],
        ["pull", "--locale", "de", "--full"],
    ):
        step([argv[0], *flags, *argv[1:]], " ".join(argv))
    skipped = stale_de()
    for argv in (
        ["pull", "--locale", "de", "--full", "--include-stale"],
        ["pull", "--locale", "es", "--full", "--include-stale", "--json"],
        ["pull", "--locale", "de", "--preview", "--include-stale"],
    ):
        step([argv[0], *flags, *argv[1:]], " ".join(argv))
    assert stale_de() != skipped, "--include-stale did not write the stale string's translation"
    # archiving: a skipped stale key is still in the file, so it is never archived
    keep = step(["push", *flags, "--archive-missing", "--force-archive", "--json"], "archive plain")
    assert keep.json()["archived"] == 0 and keep.json()["missing_keys"] == [], keep
    assert not any(segments(w)[stale].archived for w in fakes)
    step(["push", *flags, "--archive-missing", "--include-stale", "--dry-run"], "archive dry run")


def test_xc_a_key_that_left_the_catalog_is_archived_but_a_stale_one_is_not(tmp_path, servers):
    fakes = {"py": servers(), "js": servers()}
    roots = {w: xc_scene(tmp_path, w, "edge") for w in fakes}
    (py_root, flags, cwd), (js_root, _, _) = roots["py"], roots["js"]
    for which, fake in fakes.items():
        fake.add_job(PROJECT_ID, "de")
        run = run_cli(which, ["push", *flags, "--include-stale"], env_for(fake, roots[which][0]), cwd)
        assert run.code == 0, run
        assert {"old", "old_plural"} <= set(fake.state.projects[PROJECT_ID].segments)
    for root in (py_root, js_root):
        path = root / "Localizable.xcstrings"
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["strings"]["price"]
        path.write_text(xc_text(data["strings"], slash=True), encoding="utf-8")
    for argv in (
        ["push", *flags, "--archive-missing", "--dry-run", "--json"],
        ["push", *flags, "--archive-missing", "--force-archive", "--json"],
    ):
        py = run_cli("py", argv, env_for(fakes["py"], py_root), cwd)
        js = run_cli("js", argv, env_for(fakes["js"], js_root), cwd)
        same_result(py, js, [py_root, fakes["py"]], [js_root, fakes["js"]], " ".join(argv))
        assert py.code == 0, py
        assert py.json()["missing_keys"] == ["price"], py
    assert py.json()["archived"] == 1, py
    for fake in fakes.values():
        segments = fake.state.projects[PROJECT_ID].segments
        assert segments["price"].archived
        assert not segments["old"].archived and not segments["old_plural"].archived


@pytest.mark.parametrize("case", XC_SCENES)
@pytest.mark.parametrize(
    "extra",
    [[], ["--chunk-size", "2"], ["--json"], ["--dry-run"], ["--include-stale"], ["--include-stale", "--dry-run", "--json"]],
    ids=lambda e: " ".join(e) or "plain",
)
def test_xc_push_sends_identical_requests(case, extra, tmp_path, servers, recorder):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    recorder.raw.clear()
    py = run_cli("py", ["push", *flags, *extra], env_for(py_server, py_root), cwd)
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", *flags, *extra], env_for(js_server, js_root), cwd)
    js_bodies = list(recorder.raw)
    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert py_bodies == js_bodies
    assert [json.dumps(b) for _, _, b in py_server.request_log] == [
        json.dumps(b) for _, _, b in js_server.request_log
    ]
    if "--dry-run" not in extra:
        py_segments = py_server.state.projects[PROJECT_ID].segments
        js_segments = js_server.state.projects[PROJECT_ID].segments
        assert sorted(py_segments) == sorted(js_segments)
        assert {k: (s.source_text, s.context, s.forms) for k, s in py_segments.items()} == {
            k: (s.source_text, s.context, s.forms) for k, s in js_segments.items()
        }
        assert py_bodies, "nothing was pushed"
        if case in ("fixture", "edge"):
            want = {"one": "%lld item", "other": "%lld items"} if case == "fixture" else {"one": "%lld file", "other": "%lld files"}
            assert [s.forms for k, s in py_segments.items() if s.forms is not None and "other" in s.forms and s.forms["other"] == want["other"]] == [want]


def test_xc_pulling_the_source_locale_or_a_mismatched_catalog_reports_alike(tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.add_job(PROJECT_ID, "en")
    py_root, flags, cwd = xc_scene(tmp_path, "py", "edge")
    js_root, _, _ = xc_scene(tmp_path, "js", "edge")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    seed_xc(fake)
    seed_xc(fake, "en")
    for argv in (
        ["pull", "--locale", "en", *flags],
        ["pull", "--locale", "EN", *flags],
        ["pull", "--locale", "de", *flags, "--source-locale", "fr"],
        ["push", *flags, "--source-locale", "de"],
        ["push", *flags, "--source-locale", "fr", "--dry-run"],
        ["push", *flags, "--source-locale", "EN", "--dry-run"],
    ):
        py, js = both(argv, env_for(fake, py_root), env_for(fake, js_root), cwd, cwd)
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert tree(py_root) == tree(js_root)


def test_xc_two_spellings_of_one_locale_are_refused_alike(tmp_path, servers):
    strings = {"Save": {"localizations": {"pt-BR": _xu("new", "a"), "pt_br": _xu("new", "b")}}, "Open": {}}
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "pt-BR")
        root, flags, cwd = xc_scene(tmp_path, which, "edge", strings)
        fake.set_translation(PROJECT_ID, "Save", "pt-BR", "Guardar")
        fake.set_translation(PROJECT_ID, "Open", "pt-BR", "Abrir")
        results.append((run_cli(which, ["pull", "--locale", "pt-BR", *flags, "--json"], env_for(fake, root), cwd), root, fake))
    (py, rp, fp), (js, rj, fj) = results
    same_result(py, js, [rp, fp], [rj, fj])
    assert tree(rp) == tree(rj)
    assert "are both 'pt-BR'" in py.out + py.err, py


def test_xc_a_custom_path_and_a_bad_one_behave_alike(tmp_path, servers):
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root = tmp_path / which
        (root / "App").mkdir(parents=True)
        (root / "App" / "Strings.xcstrings").write_text(xc_text({"a": {}, "b": {"comment": "B"}}), encoding="utf-8")
        outs = []
        for argv in (
            ["push", "--format", "xcstrings", "--path", "App/Strings.xcstrings", "--json"],
            ["pull", "--locale", "de", "--format", "xcstrings", "--path", "App/Strings.xcstrings"],
            ["push", "--format", "xcstrings", "--path", "values{qualifier}/x.xcstrings"],
            ["push", "--format", "xcstrings", "--path", "{locale}.xcstrings"],
            ["push", "--format", "xcstrings", "--path", "{locale}/Localizable.xcstrings"],
            ["push", "--format", "xcstrings", "--path", "*.xcstrings"],
            ["push", "--format", "xcstrings", "--path", "../Localizable.xcstrings"],
            ["push", "--format", "xcstrings", "--path", "App/Strings.strings"],
            ["push", "--format", "xcstrings", "--path", "Missing.xcstrings"],
            ["pull", "--locale", "de", "--format", "xcstrings", "--path", "Missing.xcstrings"],
            ["pull", "--locale", "../x", "--format", "xcstrings", "--path", "App/Strings.xcstrings"],
        ):
            if argv[0] == "pull" and "Strings.xcstrings" in argv[-1] and "../x" not in argv:
                fake.set_translation(PROJECT_ID, "a", "de", "Ä")
                fake.set_translation(PROJECT_ID, "b", "de", "Bé")
            outs.append(run_cli(which, argv, env_for(fake, root)))
        results.append((outs, root, fake))
    (po, rp, fp), (jo, rj, fj) = results
    for i, (p, j) in enumerate(zip(po, jo, strict=True)):
        same_result(p, j, [rp, fp], [rj, fj], f"step {i}")
    assert tree(rp) == tree(rj)
    assert b'"de"' in (rj / "App" / "Strings.xcstrings").read_bytes()


XC_OK = '{"sourceLanguage":"en","strings":{"a":{"comment":"A"},"b":{}}}'
XC_BOM = b"\xef\xbb\xbf"
BAD_XC = {
    "empty": b"",
    "blank": b" \n\n",
    "bom-only": XC_BOM,
    "double-bom": XC_BOM + XC_BOM + XC_OK.encode(),
    "bad-utf8": b'{"sourceLanguage":"en","strings":{"a":"\xff\xfe\xfa"}}',
    "not-json": b"hello",
    "unterminated": b'{"sourceLanguage":"en","strings":{',
    "unterminated-string": b'{"sourceLanguage":"en","strings":{"a',
    "trailing-comma": b'{"sourceLanguage":"en","strings":{"a":{},}}',
    "extra-data": XC_OK.encode() + b" x",
    "control-char": b'{"sourceLanguage":"en","strings":{"a\n":{}}}',
    "bad-escape": b'{"sourceLanguage":"en","strings":{"a\\q":{}}}',
    "bad-unicode-escape": b'{"sourceLanguage":"en","strings":{"a\\u12":{}}}',
    "single-quotes": b"{'sourceLanguage':'en'}",
    "comment": b'{"sourceLanguage":"en", /* x */ "strings":{}}',
    "dup-top": b'{"sourceLanguage":"en","sourceLanguage":"en","strings":{}}',
    "dup-nested": b'{"sourceLanguage":"en","strings":{"a":{"comment":"x","comment":"y"},"b":{}}}',
    "dup-key-twice-reported-first": b'{"sourceLanguage":"en","strings":{"a":{},"b":{},"a":{},"b":{}}}',
    "dup-after-syntax-error": b'{"sourceLanguage":"en","strings":{"a":{},"a":{} x}}',
    "array-top": b"[]",
    "string-top": b'"x"',
    "no-source-language": b'{"strings":{"a":{}}}',
    "source-language-number": b'{"sourceLanguage":1,"strings":{"a":{}}}',
    "no-strings": b'{"sourceLanguage":"en"}',
    "strings-array": b'{"sourceLanguage":"en","strings":[]}',
    "no-translatable": b'{"sourceLanguage":"en","strings":{}}',
    "other-source": b'{"sourceLanguage":"fr","strings":{"a":{},"b":{}}}',
    "source-underscore": b'{"sourceLanguage":"EN","strings":{"a":{},"b":{}}}',
    "nan-and-numbers": b'{"sourceLanguage":"en","strings":{"a":{"n":NaN,"m":-Infinity,"o":[1,2.50,-0,1e5,-0.0,1E+2],"p":Infinity,"q":1e400},"b":{}}}',
    "big-numbers": b'{"sourceLanguage":"en","strings":{"a":{"n":12345678901234567890123456789,"m":0.1000000000000000055511151231257827},"b":{}}}',
    "deep": b'{"sourceLanguage":"en","strings":' + b"[" * 100000,
    "crlf": XC_OK.replace(",", ",\n").encode().replace(b"\n", b"\r\n"),
    "compact": XC_OK.encode(),
    "tabs": b'{\n\t"sourceLanguage" : "en",\n\t"strings" : {\n\t\t"a" : {\n\n\t\t},\n\t\t"b" : {}\n\t}\n}\n',
    "no-final-newline-bom": XC_BOM + XC_OK.encode(),
    "null-node": b'{"sourceLanguage":"en","strings":{"a":null,"b":{}}}',
    "odd-types": b'{"sourceLanguage":"en","strings":{"a":[],"b":5,"c":{"localizations":[]},"d":{"localizations":{"en":[]}},"e":{"localizations":null},"f":{"comment":5,"shouldTranslate":"no"},"g":{}}}',
    "odd-units": b'{"sourceLanguage":"en","strings":{"a":{"localizations":{"en":{"stringUnit":5}}},"b":{"localizations":{"en":{"stringUnit":{"value":5}}}},"c":{"localizations":{"en":{"stringUnit":{"value":"x"}}}},"d":{"localizations":{"de":{"stringUnit":null}}},"e":{"localizations":{"de":5}}}}',
    "escaped-slash-in-key": b'{"sourceLanguage":"en","strings":{"a\\/b":{},"c":{}}}',
    "double-backslash-slash": b'{"sourceLanguage":"en","strings":{"a\\\\/b":{},"c":{}}}',
    "unicode-escapes": b'{"sourceLanguage":"en","strings":{"\\u00e9\\ud83d\\ude00":{},"a\\u0001":{},"c":{}}}',
    "lone-surrogate-value": b'{"sourceLanguage":"en","strings":{"a":{"localizations":{"en":{"stringUnit":{"value":"x\\ud800y"}}}},"b":{}}}',
    "lone-surrogate-key": b'{"sourceLanguage":"en","strings":{"a\\udc00":{},"b":{}}}',
    "empty-key-only": b'{"sourceLanguage":"en","strings":{"":{}}}',
    "whitespace-source": b'{"sourceLanguage":"en","strings":{"a":{"localizations":{"en":{"stringUnit":{"value":"  "}}}},"b":{}}}',
}


@pytest.mark.parametrize("label", list(BAD_XC))
@pytest.mark.parametrize("command", ["push", "pull"])
def test_xc_reading_or_pulling_into_an_odd_file_reports_the_same(label, command, tmp_path, servers):
    flags = ["--format", "xcstrings"]
    results = []
    for which in ("py", "js"):
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root = tmp_path / which
        root.mkdir()
        (root / "Localizable.xcstrings").write_bytes(BAD_XC[label])
        if command == "push":
            argv = ["push", *flags, "--json"]
        else:
            argv = ["pull", "--locale", "de", *flags, "--json"]
            for key in ["a", "b", "c", "d", "e", "g", "a\ud800", "a\udc00", "x"]:
                fake.set_translation(PROJECT_ID, key, "de", "Neu")
        results.append((run_cli(which, argv, env_for(fake, root)), root, fake))
    (py, rp, fp), (js, rj, fj) = results
    same_result(py, js, [rp, fp], [rj, fj], label)
    assert tree(rp) == tree(rj), label


@pytest.mark.parametrize("first,second", [("py", "js"), ("js", "py")])
def test_xc_a_state_file_and_the_key_set_are_shared_between_the_clis(first, second, tmp_path, servers):
    for case in XC_CASES:
        fake = servers()
        fake.add_job(PROJECT_ID, "de")
        root, flags, cwd = xc_scene(tmp_path, f"{first}-{case}", case)
        env = env_for(fake, root)
        one = run_cli(first, ["push", *flags, "--json"], env, cwd)
        assert one.code == 0, one
        keys = sorted(fake.state.projects[PROJECT_ID].segments)
        seed_xc(fake)
        a = run_cli(first, ["pull", "--locale", "de", *flags], env, cwd)
        assert a.code == 0, a
        state_bytes = (root / ".taia-strings" / "state.json").read_bytes()
        b = run_cli(second, ["pull", "--locale", "de", *flags, "--json"], env, cwd)
        assert b.code == 0 and b.json()["de"]["unchanged"] is True, (case, b)
        assert (root / ".taia-strings" / "state.json").read_bytes() == state_bytes
        fake.request_log.clear()
        two = run_cli(second, ["push", *flags, "--archive-missing", "--json"], env, cwd)
        assert two.code == 0, two
        label = f"{first}->{second} {case}"
        assert two.json()["created"] == 0 and two.json()["archived"] == 0, label
        assert two.json()["missing_keys"] == [], label
        assert sorted(fake.state.projects[PROJECT_ID].segments) == keys, label


@pytest.mark.parametrize("case", ["fixture", "edge", "edge-plain", "edge-noncanonical"])
def test_xc_python_push_then_js_pull_over_two_rounds_is_byte_identical_to_python(case, tmp_path, servers):
    """The headline check: Python pushes, then Python and JS each pull twice (two locales) into
    their own copy of the tree, and the catalog matches byte for byte after each round."""
    fake = servers()
    for language in ("de", "fr", "ru"):
        fake.add_job(PROJECT_ID, language)
    py_root, flags, cwd = xc_scene(tmp_path, "py", case)
    js_root, _, _ = xc_scene(tmp_path, "js", case)
    assert run_cli("py", ["push", *flags], env_for(fake, py_root), cwd).code == 0
    for round_no in (1, 2):
        for language in ("de", "fr", "ru"):
            seed_xc(fake, language, salt=round_no)
            py, js = both(
                ["pull", "--locale", language, *flags],
                env_for(fake, py_root),
                env_for(fake, js_root),
                cwd,
                cwd,
            )
            same_result(py, js, [py_root, fake], [js_root, fake], f"{language} round {round_no}")
            assert tree(py_root) == tree(js_root), (language, round_no)
    assert b'"ru"' in (js_root / "Localizable.xcstrings").read_bytes()


def test_a_plan_limit_refusal_reports_identically(tmp_path, servers):
    """taia-ops #629: both CLIs print the server's sentence on one line, exit 2."""
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.state.push_refusal = (402, {
        "error": "strings_limit",
        "message": "This push adds 3 new string(s), and the free plan allows 1,000 "
                   "across your Strings projects (999 in use).",
        "limit": 1000, "used": 999, "requested": 3, "plan": "free",
    })
    results = []
    for which in ("py", "js"):
        root, _ = make_scene("docusaurus", None, None, tmp_path, which)
        results.append((root, run_cli(which, ["push"], env_for(fake, root))))
    (ra, a), (rb, b) = results
    same_result(a, b, [ra, fake], [rb, fake])
    assert a.code == 2
    assert "strings_limit: This push adds 3 new string(s), and the free plan allows 1,000" in a.err


# --- #666: theme = "missing", Docusaurus plurals --------------------------------------------

THEME_DE_PLURAL = {"one": "1 Dokument gefunden", "other": "{count} Dokumente gefunden"}
THEME_SL_PLURAL = {
    "one": "1 dokument",
    "two": "2 dokumenta",
    "few": "{count} dokumenti",
    "other": "{count} dokumentov",
}


def theme_scene(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(FIXTURES / "docusaurus-theme", dest)
    return dest


@pytest.mark.parametrize(
    "extra,toml",
    [
        ([], None),
        ([], 'locales = ["de"]\n'),
        ([], 'locales = ["sl"]\n'),
        (["--theme", "missing", "--json"], None),
        (["--theme", "skip"], None),
        (["--theme", "all"], None),
        (["--include-theme"], None),
        (["--dry-run"], None),
        ([], 'theme = "skip"\n'),
        ([], "include_theme = true\n"),
        ([], "include_theme = false\n"),
    ],
    ids=lambda v: " ".join(v) if isinstance(v, list) else str(v).strip(),
)
def test_theme_push_sends_identical_requests_notes_and_warnings(
    extra, toml, tmp_path, servers, recorder
):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
        s.add_job(PROJECT_ID, "sl")
    py_root, js_root = theme_scene(tmp_path, "py"), theme_scene(tmp_path, "js")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    if toml is not None:
        (cwd / "taia-strings.toml").write_text(toml, encoding="utf-8")

    recorder.raw.clear()
    py = run_cli("py", ["push", "--allow-skipped", *extra], env_for(py_server, py_root), cwd)
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", "--allow-skipped", *extra], env_for(js_server, js_root), cwd)
    js_bodies = list(recorder.raw)

    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert py_bodies == js_bodies
    assert [json.dumps(b) for _, _, b in py_server.request_log] == [
        json.dumps(b) for _, _, b in js_server.request_log
    ]
    if "--dry-run" not in extra:
        assert py_bodies, "nothing was pushed"


@pytest.mark.parametrize(
    "argv,toml",
    [
        (["--theme", "skip", "--include-theme"], None),
        (["--theme=all", "--include-theme"], None),
        ([], 'theme = "missing"\ninclude_theme = false\n'),
        ([], 'theme = "skip"\ninclude_theme = true\n'),
        ([], 'theme = "everything"\n'),
        ([], "theme = 5\n"),
        ([], 'include_theme = "yes"\n'),
        (["--theme", "all"], 'theme = "skip"\n'),
    ],
    ids=lambda v: " ".join(v) if isinstance(v, list) else str(v).strip(),
)
@pytest.mark.parametrize("command", ["push", "pull"])
def test_theme_config_errors_read_the_same(command, argv, toml, tmp_path, servers):
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
    py_root, js_root = theme_scene(tmp_path, "py"), theme_scene(tmp_path, "js")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    if toml is not None:
        (cwd / "taia-strings.toml").write_text(toml, encoding="utf-8")
    locale = ["--locale", "de"] if command == "pull" else []

    py, js = both(
        [command, *locale, *argv],
        env_for(py_server, py_root),
        env_for(js_server, js_root),
        cwd,
        cwd,
    )

    same_result(py, js, [py_root, py_server], [js_root, js_server], " ".join(argv))


@pytest.mark.parametrize("command", ["push", "pull"])
def test_an_unknown_theme_mode_is_refused_by_both(command, tmp_path, servers):
    """The exact wording of argparse's choices error varies by Python version, so only the
    exit code and the part that does not are compared."""
    fake = servers()
    py_root, js_root = theme_scene(tmp_path, "py"), theme_scene(tmp_path, "js")
    py, js = both(
        [command, "--theme", "everything"], env_for(fake, py_root), env_for(fake, js_root)
    )
    assert py.code == js.code == 2
    for r in (py, js):
        assert "argument --theme: invalid choice: 'everything'" in r.err
        assert f"taia-strings {command}: error:" in r.err


def _seed_theme_translations(fake: FakeTaia) -> None:
    for language, texts in (
        ("de", {
            "nav.pricing": "Preise",
            "theme.docs.breadcrumbs.navAriaLabel": "Brotkrümelnavigation",
            "theme.tags.tagsPageTitle": "Schlagwörter",
            "theme.SearchBar.label": "OURS",
            "theme.common.skipToMainContent": "OURS",
            "theme.blog.author.pageTitle": "OURS {authorName}",
        }),
        ("sl", {
            "nav.pricing": "Cenik",
            "theme.SearchBar.label": "Iskanje",
            "theme.blog.paginator.navAriaLabel": "Krmarjenje po seznamu objav",
            "theme.tags.tagsPageTitle": "OURS",
        }),
    ):
        for key, text in texts.items():
            fake.set_translation(PROJECT_ID, key, language, text)
    fake.set_plural_translation(
        PROJECT_ID, "theme.SearchPage.documentsFound.plurals", "de", THEME_DE_PLURAL
    )
    fake.set_plural_translation(
        PROJECT_ID, "theme.SearchPage.documentsFound.plurals", "sl", THEME_SL_PLURAL
    )
    fake.set_plural_translation(
        PROJECT_ID,
        "blog.postCount.plurals",
        "sl",
        {"one": "{count} objava", "two": "{count} objavi", "few": "{count} objave",
         "other": "{count} objav"},
    )


@pytest.mark.parametrize("theme_args", [[], ["--theme", "skip"], ["--theme", "all"]],
                         ids=["missing", "skip", "all"])
def test_theme_pull_writes_the_same_files_and_state_then_an_updated_translation(
    theme_args, tmp_path, servers
):
    fake = servers()
    for language in ("de", "sl"):
        fake.add_job(PROJECT_ID, language)
    py_root, js_root = theme_scene(tmp_path, "py"), theme_scene(tmp_path, "js")
    assert run_cli("py", ["push", "--theme", "all", "--allow-skipped"], env_for(fake, py_root)).code == 0
    _seed_theme_translations(fake)

    for round_no in (1, 2, 3):
        for language in ("de", "sl"):
            py, js = both(
                ["pull", "--locale", language, *theme_args],
                env_for(fake, py_root),
                env_for(fake, js_root),
            )
            same_result(py, js, [py_root, fake], [js_root, fake], f"{language} round {round_no}")
            assert py.code == 0, py
        assert tree(py_root) == tree(js_root), f"round {round_no}"
        if round_no == 1:
            # an updated translation of keys the first pull filled in, and a plural
            fake.set_translation(
                PROJECT_ID, "theme.docs.breadcrumbs.navAriaLabel", "de", "Brotkrumen"
            )
            fake.set_translation(PROJECT_ID, "theme.SearchBar.label", "sl", "Iskalnik")
            fake.set_plural_translation(
                PROJECT_ID,
                "theme.SearchPage.documentsFound.plurals",
                "sl",
                {**THEME_SL_PLURAL, "one": "Ena najdba"},
            )
        elif round_no == 2:
            # a person (or Docusaurus) now owns a key we wrote: it must stay
            for root in (py_root, js_root):
                path = root / "i18n" / "de" / "code.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                data["theme.docs.breadcrumbs.navAriaLabel"]["message"] = "Docusaurus-Text"
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            fake.set_translation(
                PROJECT_ID, "theme.docs.breadcrumbs.navAriaLabel", "de", "Brotkrumen 2"
            )

    de = json.loads((py_root / "i18n" / "de" / "code.json").read_text(encoding="utf-8"))
    sl = json.loads((py_root / "i18n" / "sl" / "code.json").read_text(encoding="utf-8"))
    if not theme_args:
        assert de["theme.docs.breadcrumbs.navAriaLabel"]["message"] == "Docusaurus-Text"
        assert sl["theme.SearchBar.label"]["message"] == "Iskalnik"
        assert sl["theme.SearchPage.documentsFound.plurals"]["message"] == (
            "Ena najdba|2 dokumenta|{count} dokumenti|{count} dokumentov"
        )
        assert de["theme.SearchBar.label"]["message"] == "Suche"
    elif theme_args[-1] == "skip":
        assert sl["theme.SearchPage.documentsFound.plurals"]["message"] == (
            "1 document found|{count} documents found"
        )
    else:
        assert de["theme.SearchBar.label"]["message"] == "OURS"
    assert sl["blog.postCount.plurals"]["message"] == (
        "{count} objava|{count} objavi|{count} objave|{count} objav"
    )


def test_theme_absent_locale_notes_and_the_push_pull_push_cycle_match(
    tmp_path, servers, recorder
):
    """#666 review: an absent key is no gap (note per locale), and a key pull filled is still
    pushed, in both CLIs, byte for byte."""
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        for language in ("de", "sl", "fr"):
            s.add_job(PROJECT_ID, language)
    py_root, js_root = theme_scene(tmp_path, "py"), theme_scene(tmp_path, "js")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "taia-strings.toml").write_text('locales = ["sl", "fr"]\n', encoding="utf-8")
    steps = [
        ["push", "--allow-skipped"],
        ["pull", "--locale", "sl", "--locale", "fr", "--json"],
        ["push", "--allow-skipped", "--archive-missing"],
        ["pull", "--locale", "fr", "--preview"],
    ]
    for n, argv in enumerate(steps):
        if n == 1:
            for s in (py_server, js_server):
                s.set_translation(PROJECT_ID, "theme.SearchBar.label", "sl", "Iskanje")
                s.set_translation(PROJECT_ID, "theme.CodeBlock.copy", "fr", "Copier")
                s.set_translation(PROJECT_ID, "nav.pricing", "fr", "Tarifs")
        if n == 3:
            for s in (py_server, js_server):
                s.set_translation(PROJECT_ID, "theme.tags.tagsPageTitle", "sl", "Entwurf", status="draft")
                s.set_translation(PROJECT_ID, "theme.SearchBar.label", "fr", "Recherche", status="draft")
            argv = ["pull", "--locale", "sl", "--preview"]
        recorder.raw.clear()
        py = run_cli("py", argv, env_for(py_server, py_root), cwd)
        py_bodies = list(recorder.raw)
        recorder.raw.clear()
        js = run_cli("js", argv, env_for(js_server, js_root), cwd)
        same_result(py, js, [py_root, py_server], [js_root, js_server], " ".join(argv))
        assert py_bodies == recorder.raw, argv
        assert py.code == 0, py
        assert tree(py_root) == tree(js_root), argv
        if n == 0:
            assert "note: fr: i18n/fr/code.json is missing or has no theme.* keys" in py.err
        if n == 2:
            assert "theme.SearchBar.label" in py_bodies[0]


def test_theme_plural_held_as_a_single_string_is_resent_plain_identically(
    tmp_path, servers, recorder
):
    """#666 round 2: the server skips the conversion; both CLIs re-send the key as a string,
    do not count it as skipped, and still archive."""
    py_server, js_server = servers(), servers()
    for s in (py_server, js_server):
        s.add_job(PROJECT_ID, "de")
        s.set_translation(PROJECT_ID, "theme.SearchPage.documentsFound.plurals", "de", "x")
        s.set_translation(PROJECT_ID, "old.gone", "de", "weg")
    py_root, js_root = theme_scene(tmp_path, "py"), theme_scene(tmp_path, "js")
    recorder.raw.clear()
    py = run_cli("py", ["push", "--archive-missing"], env_for(py_server, py_root))
    py_bodies = list(recorder.raw)
    recorder.raw.clear()
    js = run_cli("js", ["push", "--archive-missing"], env_for(js_server, js_root))

    same_result(py, js, [py_root, py_server], [js_root, js_server])
    assert py.code == 0, py
    assert py_bodies == recorder.raw
    assert "skipped=0" in py.out and "archived=1" in py.out
    assert "stay single strings" in py.err


# --- approval counts from the summary route (taia-ops #665) -------------------------

_G = {"untranslated": 0, "draft": 3, "in_review": 0, "approved": 1}
SUMMARY_SCENES = [
    pytest.param(None, {"de": {"draft": 50, "in_review": 5, "approved": 1, "untranslated": 2}}, None, id="counts"),
    pytest.param(None, {"de": {"approved": 3}}, None, id="nothing-waiting"),
    pytest.param(None, {"fr": {"draft": 1}}, None, id="no-entry-for-de"),
    pytest.param(500, None, None, id="http-500"),
    pytest.param(404, None, None, id="older-server-404"),
    pytest.param("bad_shape", None, None, id="bad-shape"),
    pytest.param(None, None, [{"language": "de", **_G, "draft": "5"}], id="string-count"),
    pytest.param(None, None, [{"language": "de", **_G, "draft": True}], id="bool-count"),
    pytest.param(None, None, [{"language": "de", **_G, "draft": 5.0}], id="float-count"),
    pytest.param(None, None, [{"language": "de", **_G, "draft": -1}], id="negative-count"),
    pytest.param(None, None, [{"language": "de", "untranslated": 0, "draft": 3, "approved": 1}], id="missing-key"),
    pytest.param(None, None, ["de", 5, None], id="non-dict-entries"),
    pytest.param(None, None, [{"language": 5, **_G}, {"language": None, **_G}, {"language": "DE", **_G}], id="non-string-language"),
]


@pytest.mark.parametrize("mode,counts,raw", SUMMARY_SCENES)
def test_pull_and_status_report_approval_counts_identically(mode, counts, raw, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    fake.add_job(PROJECT_ID, "sl")
    fake.state.summary_mode = mode
    fake.state.summary_counts = counts
    fake.state.summary_raw_languages = raw
    py_root, flags = make_scene("docusaurus", None, None, tmp_path, "py")
    js_root, _ = make_scene("docusaurus", None, None, tmp_path, "js")
    assert run_cli("py", ["push", *flags], env_for(fake, py_root)).code == 0
    seed_translations(fake)

    for argv in (
        ["pull", "--locale", "de", "--locale", "sl"],
        ["pull", "--locale", "de", "--locale", "sl", "--json"],
        ["pull", "--locale", "de", "--dry-run"],
        ["pull", "--locale", "de", "--preview", "--json"],
        ["pull", "--locale", "de"],
        ["status", "--locale", "de", "--locale", "sl"],
        ["status", "--locale", "de", "--json"],
    ):
        py, js = both(argv, env_for(fake, py_root), env_for(fake, js_root))
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert py.code in (0, 2), py
        assert tree(py_root) == tree(js_root), argv
    # a request count that matches too: one summary call per run, from each CLI
    summary_calls = [p for p in fake.request_paths if p.endswith("/summary")]
    assert len(summary_calls) == 2 * 7


@pytest.mark.parametrize("key", ["tk_live_A\nB", "tk_live_A\r\nB", "tk_live_é\u0141"])
def test_an_api_key_that_cannot_be_a_header_is_refused_alike_and_never_printed(
    key, tmp_path, servers
):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, _ = make_scene("docusaurus", None, None, tmp_path, "py")
    js_root, _ = make_scene("docusaurus", None, None, tmp_path, "js")
    env_py = {**env_for(fake, py_root), "TAIA_API_KEY": key}
    env_js = {**env_for(fake, js_root), "TAIA_API_KEY": key}
    for argv in (
        ["status", "--locale", "de"],
        ["status", "--locale", "de", "--json"],
        ["pull", "--locale", "de"],
        ["push"],
    ):
        py, js = both(argv, env_py, env_js)
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert "tk_live" not in py.out + py.err + js.out + js.err, argv
        if "--json" not in argv:  # JSON mode prints no note, only nulls
            assert "cannot be sent in a header" in py.out + py.err, argv
    assert fake.request_log == []


@pytest.mark.parametrize("padding", ["\n", "\r\n", " \t", "\n\n"])
def test_a_key_with_surrounding_whitespace_works_alike_in_both(padding, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, flags = make_scene("docusaurus", None, None, tmp_path, "py")
    js_root, _ = make_scene("docusaurus", None, None, tmp_path, "js")
    env_py = {**env_for(fake, py_root), "TAIA_API_KEY": f"{padding}{API_KEY}{padding}"}
    env_js = {**env_for(fake, js_root), "TAIA_API_KEY": f"{padding}{API_KEY}{padding}"}
    assert run_cli("py", ["push"], env_py).code == 0
    seed_translations(fake)
    for argv in (["status", "--locale", "de"], ["pull", "--locale", "de"]):
        py, js = both(argv, env_py, env_js)
        same_result(py, js, [py_root, fake], [js_root, fake], " ".join(argv))
        assert py.code == 0, py
        assert API_KEY not in py.out + py.err
    py, js = both(["status", "--locale", "de"], {**env_py, "TAIA_API_KEY": " \n"}, {**env_js, "TAIA_API_KEY": " \n"})
    same_result(py, js, [py_root, fake], [js_root, fake], "blank key")
    assert py.code == 1 and "Missing API key" in py.err


def _toml_dir(tmp_path: Path, name: str, body: str) -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "taia-strings.toml").write_text(body, encoding="utf-8")
    return d


@pytest.mark.parametrize(
    "toml,flag,env_key,code,expect",
    [
        ("api_key = 12345\n", None, API_KEY, 1, "api_key in taia-strings.toml must be a string"),
        ("api_key = true\n", None, API_KEY, 1, "api_key in taia-strings.toml must be a string"),
        (f'api_key = "  {API_KEY}\\n"\n', None, "", 0, "api_key found in taia-strings.toml"),
        (None, " \n", API_KEY, 0, ""),
        (None, f"  {API_KEY}\r\n", "wrong-key", 0, ""),
        ('api_key = "tk_live_\\u0000X"\n', None, "", 0, "cannot be sent in a header"),
        ('api_key = "  "\n', None, "", 1, "Missing API key"),
    ],
    ids=[
        "toml-int", "toml-bool", "toml-padded", "blank-flag-uses-env", "padded-flag-beats-env",
        "toml-nul", "toml-blank",
    ],
)
def test_api_key_resolution_matches_in_both(toml, flag, env_key, code, expect, tmp_path, servers):
    fake = servers()
    fake.add_job(PROJECT_ID, "de")
    py_root, _ = make_scene("docusaurus", None, None, tmp_path, "py")
    js_root, _ = make_scene("docusaurus", None, None, tmp_path, "js")
    cwd = _toml_dir(tmp_path, "cwd", toml) if toml is not None else tmp_path
    env_py = {**env_for(fake, py_root), "TAIA_API_KEY": env_key}
    env_js = {**env_for(fake, js_root), "TAIA_API_KEY": env_key}
    argv = ["status", "--locale", "de"] + (["--api-key", flag] if flag is not None else [])
    py, js = both(argv, env_py, env_js, cwd_py=cwd, cwd_js=cwd)
    same_result(py, js, [py_root, fake], [js_root, fake], "api key resolution")
    assert py.code == code, py
    assert expect in py.out + py.err, py
    assert "tk_live" not in py.out + py.err + js.out + js.err
