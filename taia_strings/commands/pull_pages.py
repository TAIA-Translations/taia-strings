"""`taia-strings pull` for the `markdown-pages` format (taia-ops #683).

For each locale and each source page, Taia builds the translated page from the approved
strings. A page is written only when Taia says it is complete: every one of its strings
approved, every formatting tag kept. An incomplete page is not written, so the site keeps
showing the source page in that language, never a page that is half translated.

`--complete-locales-only` (or `complete_locales_only = true`) goes one step further, for sites
that publish a language whole or not at all: a locale's pages are written only when all of them
are complete, and the run exits 3 when any locale was held back, so CI can refuse to publish.

There is no cursor: the server rebuilds each page from the current source on every pull, which
is what keeps an edited page from being published with the old translation. There is no
`--preview` either: a page is only ever built from approved strings.
"""

from __future__ import annotations

import json as jsonlib
import os
import stat
import sys
import tempfile
from argparse import Namespace
from collections import Counter
from pathlib import Path
from typing import Any

from ..api import TaiaClient
from ..config import Config
from ..errors import ApiError, ConfigError, SkippedError
from ..formats import Format

PAGES_SHOWN = 10


def run(args: Namespace, config: Config, fmt: Format) -> int:
    assert fmt.pages is not None
    if args.preview:
        raise ConfigError(
            "--preview is not available for markdown-pages: a page is only ever built "
            "from approved strings"
        )
    locales = args.locale or config.locales
    if not locales:
        raise ConfigError("No locales to pull: pass --locale or set `locales` in taia-strings.toml")
    for locale in locales:
        fmt.pages.check_locale(locale)
    fmt.pages.check_layout(config.dir, locales)
    pages = fmt.pages.pages(config.dir)
    fmt.pages.warn_unusable()
    if not pages:
        raise ConfigError(
            f"No Markdown pages found under {fmt.pages.source_dir(config.dir)}; "
            f"check --dir and --path"
        )

    client = TaiaClient(config.base_url, config.api_key)
    reports: dict[str, dict[str, Any]] = {}
    had_error = False
    for locale in locales:
        language = config.locale_map.get(locale, locale)
        try:
            reports[locale] = _pull_locale(client, config, fmt, pages, locale, language, args)
        except ApiError as e:
            reports[locale] = {"error": str(e)}
            had_error = True
        except (OSError, RuntimeError) as e:
            # RuntimeError: a symbolic link loop under the output folder (Path.resolve).
            reports[locale] = {"error": f"{type(e).__name__}: {e}"}
            had_error = True

    _print_reports(reports, as_json=args.json)
    if had_error:
        raise ApiError(f"{sum(1 for r in reports.values() if 'error' in r)} locale(s) failed")
    if any(r.get("refused") for r in reports.values()):
        raise ConfigError("some pages were not written because their path leads outside the "
                          "output folder (a symbolic link?)")
    held = [loc for loc, r in reports.items() if r.get("held_back")]
    if held:
        raise SkippedError(
            f"{len(held)} locale(s) not written because some of their pages are not complete "
            f"({', '.join(held)})"
        )
    return 0


def _pull_locale(
    client: TaiaClient,
    config: Config,
    fmt: Format,
    pages: list,
    locale: str,
    language: str,
    args: Namespace,
) -> dict[str, Any]:
    assert fmt.pages is not None
    built: dict[str, str] = {}
    incomplete: dict[str, list[dict[str, Any]]] = {}
    for page in pages:
        resp = fmt.pages.build(client, config.project_id, page, language)
        content = resp.get("content")
        if resp.get("complete") is True and isinstance(content, str):
            built[page.rel] = content
        else:
            missing = resp.get("missing")
            incomplete[page.rel] = missing if isinstance(missing, list) else []

    held_back = bool(config.complete_locales_only and incomplete)
    out_dir = fmt.pages.output_dir(config.dir, locale)
    written = unchanged = 0
    refused: list[str] = []
    if not held_back:
        # Every target is resolved before the first write, so a link loop under the output
        # folder fails the locale with nothing of it written.
        targets = {rel: fmt.pages.safe_output(config.dir, locale, rel) for rel in built}
        for rel, content in built.items():
            target = targets[rel]
            if target is None:
                refused.append(rel)
                continue
            if target.is_file() and _read(target) == content:
                unchanged += 1
                continue
            written += 1
            if not args.dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                # Through a temporary file, so an interrupted pull never leaves half a page;
                # newline="" keeps the page's line endings exactly as Taia built them.
                # mkstemp opens a new, randomly named file exclusively (O_EXCL), so a link
                # planted where a fixed temp name would be cannot redirect the write.
                mode = _page_mode(target)
                fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.",
                                           suffix=".tmp")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                        f.write(content)
                    # mkstemp creates the file 0600; a page must stay readable by whoever
                    # builds the site, as the JS CLI's ordinary write leaves it. By path, after
                    # closing: os.fchmod does not exist on Windows before Python 3.13.
                    os.chmod(tmp, mode)
                    os.replace(tmp, target)
                except BaseException:
                    if os.path.lexists(tmp):
                        os.unlink(tmp)
                    raise

    # An incomplete page whose translated file already exists: that file is a translation of
    # an earlier version of the page. It is left alone (it was complete when written), but
    # the site now serves a page that is behind its source, and the user should know.
    outdated = sorted(rel for rel in incomplete if (out_dir / rel).is_file())
    reasons = Counter(
        m["reason"] if isinstance(m.get("reason"), str) else "unknown"
        for ms in incomplete.values() for m in ms if isinstance(m, dict)
    )
    return {
        "pages": len(pages),
        "complete": len(built),
        "incomplete": len(incomplete),
        "written": written,
        "unchanged": unchanged,
        "held_back": held_back,
        "incomplete_pages": sorted(incomplete),
        "missing_strings": dict(sorted(reasons.items())),
        "outdated": outdated,
        "refused": sorted(refused),
        "dry_run": bool(args.dry_run),
    }


def _page_mode(target: Path) -> int:
    """The existing page's permissions, or what an ordinary new file would get (0666 less the
    umask), so a pull never changes who can read a page."""
    try:
        st = target.lstat()
        if stat.S_ISREG(st.st_mode):
            return stat.S_IMODE(st.st_mode)
    except FileNotFoundError:
        pass
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


def _read(path) -> str | None:
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def _shown(items: list[str]) -> str:
    text = ", ".join(items[:PAGES_SHOWN])
    if len(items) > PAGES_SHOWN:
        text += f" and {len(items) - PAGES_SHOWN} more"
    return text


def _print_reports(reports: dict[str, dict[str, Any]], *, as_json: bool) -> None:
    if as_json:
        print(jsonlib.dumps(reports))
        return
    for locale, r in reports.items():
        if "error" in r:
            print(f"{locale}: error: {r['error']}")
            continue
        verb = "would write" if r["dry_run"] else "written"
        print(
            f"{locale}: pages={r['pages']} complete={r['complete']} "
            f"incomplete={r['incomplete']} {verb}={r['written']} unchanged={r['unchanged']}"
        )
        if r["incomplete"]:
            why = ", ".join(f"{n} {reason.replace('_', ' ')}"
                            for reason, n in r["missing_strings"].items())
            print(
                f"  not complete: {_shown(r['incomplete_pages'])}"
                + (f" (strings: {why})" if why else ""),
                file=sys.stderr,
            )
        if r["held_back"]:
            print(
                f"  nothing written for {locale}: {r['incomplete']} of {r['pages']} page(s) "
                f"are not complete and complete_locales_only is set",
                file=sys.stderr,
            )
        if r["refused"]:
            print(
                f"  error: {len(r['refused'])} page(s) not written because their path leads "
                f"outside {locale}'s output folder: {_shown(r['refused'])}",
                file=sys.stderr,
            )
        if r["outdated"]:
            print(
                f"  warning: {len(r['outdated'])} page(s) keep an older translation that is no "
                f"longer complete (the page changed, or one of its strings was reopened or "
                f"removed): {_shown(r['outdated'])}",
                file=sys.stderr,
            )
