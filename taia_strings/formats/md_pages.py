"""The `markdown-pages` format (taia-ops #683): whole Markdown pages, not key files.

Each page under `path` (default `docs`, relative to `--dir`) is sent to Taia, which cuts it into
paragraph strings (paragraphs, headings, list items, table cells, image alt text, and the
frontmatter values in `frontmatter_keys`) with the same engine document projects use. Every
string's key is `<page path>#<hash of its text>`, so editing one paragraph changes one key.

`push` sends those strings like any other keys. `pull` asks Taia to build each page in each
language: a page is written only when every one of its strings is approved there; until then the
language keeps showing the source page (Docusaurus falls back to it), so nobody ever reads a page
that is half translated. The server converts the page again on every pull, so what is written
always matches the page as it is now, not as it was pushed.

Docusaurus ignores files and folders starting with `_` (partials); so does this format.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from .code_json import SourceEntry, SourceScan
from .json_files import _LOCALE_BAD

DEFAULT_PATH = "docs"
DEFAULT_OUTPUT = "i18n/{locale}/docusaurus-plugin-content-docs/current"
EXTENSIONS = (".md", ".markdown")
# Same shape the server builds: the page path, '#', 12 hex digits, '~n' for a repeat.
# The extension in any case: the server takes README.MD as a page.
PAGE_KEY_RE = re.compile(
    r"^[^#~]+\.(?:[mM][dD]|[mM][aA][rR][kK][dD][oO][wW][nN])#[0-9a-f]{12}(?:~\d+)?$"
)


def is_page_key(key: str) -> bool:
    return bool(PAGE_KEY_RE.match(key))


@dataclass(frozen=True)
class PageFile:
    rel: str      # path relative to the docs folder, forward slashes: part of every key
    file: Path


class MarkdownPages:
    def __init__(self, path: str, output: str, frontmatter_keys: list[str] | None = None):
        if not path or Path(path).is_absolute() or ".." in Path(path).parts:
            raise ConfigError("path must be a folder inside --dir, e.g. 'docs'")
        if "{locale}" not in output:
            raise ConfigError("pages_output must contain {locale}")
        if Path(output).is_absolute() or ".." in Path(output).parts:
            raise ConfigError("pages_output must be a folder inside --dir")
        self.path = path
        self.output = output
        self.frontmatter_keys = frontmatter_keys
        # Pages left out because their name cannot be part of a key ('#', '~').
        self.unusable: list[str] = []

    def source_dir(self, root: str | Path) -> Path:
        return Path(root) / self.path

    def check_layout(self, root: str | Path, locales: list[str] | tuple[str, ...] = ()) -> None:
        """The source folder and the output folders must be apart.

        `path` must be a docs folder, not --dir itself (the walk would take in i18n/ and
        node_modules). No output folder (for any locale given, and for a placeholder one) may
        sit inside the source folder, or the next push sends translated pages as source; nor
        may the source sit inside or be an output folder, or a pull overwrites source pages
        (`path = "docs/en"` with `pages_output = "docs/{locale}"`, pulling `en`).
        """
        try:
            base = Path(root).resolve()
            src = self.source_dir(root).resolve()
            if src == base:
                raise ConfigError(
                    f"path ({self.path}) must be the folder holding the pages, e.g. 'docs', "
                    f"not the whole --dir"
                )
            for locale in ("x", *locales):
                out = self.output_dir(root, locale).resolve()
                if out == src or src in out.parents or out in src.parents:
                    raise ConfigError(
                        f"pages_output ({self.output}) for locale {locale!r} overlaps the "
                        f"source folder ({self.path}): translated pages would be pushed as "
                        f"source, or source pages overwritten"
                    )
        except RuntimeError:
            raise ConfigError(
                f"a symbolic link loop under {self.path} or {self.output}"
            ) from None

    def check_locale(self, locale: str) -> None:
        if not locale or _LOCALE_BAD.search(locale) or not locale.isprintable():
            raise ConfigError(f"locale {locale!r} cannot be used in a file path")

    def source_present(self, root: str | Path, locale: str) -> bool:
        return bool(self.pages(root))

    def output_dir(self, root: str | Path, locale: str) -> Path:
        return Path(root) / self.output.replace("{locale}", locale)

    def pages(self, root: str | Path) -> list[PageFile]:
        """The source pages, sorted by path (folder by folder, as `Path` sorts).

        Symbolic links are not followed, to a folder or to a file: a page is a file in the
        docs folder, and a link could put anything on the machine into a push.
        """
        base = self.source_dir(root)
        if not base.is_dir() or base.is_symlink():
            return []
        found: list[tuple[tuple[str, ...], Path]] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = [d for d in dirnames if not d.startswith(("_", "."))]
            for name in filenames:
                f = Path(dirpath) / name
                if name.startswith(("_", ".")) or f.suffix.lower() not in EXTENSIONS:
                    continue
                if f.is_symlink() or not f.is_file():
                    continue
                found.append((f.relative_to(base).parts, f))
        pages, unusable = [], []
        for parts, f in sorted(found):
            rel = "/".join(parts)
            (unusable if "#" in rel or "~" in rel else pages).append(PageFile(rel=rel, file=f))
        self.unusable = [p.rel for p in unusable]
        return pages

    def warn_unusable(self) -> None:
        if self.unusable:
            print(
                f"warning: left out {len(self.unusable)} page(s) whose path has '#' or '~', "
                f"which cannot be part of a key: {', '.join(self.unusable[:10])}"
                + (f" and {len(self.unusable) - 10} more" if len(self.unusable) > 10 else ""),
                file=sys.stderr,
            )

    def safe_output(self, root: str | Path, locale: str, rel: str) -> Path | None:
        """Where a page's translation goes, or None if that resolves outside the output folder
        (a symbolic link in the way)."""
        base = self.output_dir(root, locale)
        target = base.joinpath(*rel.split("/"))
        try:
            target.resolve().relative_to(base.resolve())
        except ValueError:
            return None
        return target

    def _body(self, page: PageFile, content: str, **extra: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"path": page.rel, "content": content, **extra}
        if self.frontmatter_keys is not None:
            body["frontmatter_keys"] = list(self.frontmatter_keys)
        return body

    def read_page(self, page: PageFile) -> str:
        try:
            return page.file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ConfigError(f"{page.file} is not UTF-8 text") from None

    def scan(self, client: Any, project_id: str, root: str | Path) -> SourceScan:
        """Every page's strings, page by page in path order, each page in reading order."""
        self.check_layout(root)
        entries: list[SourceEntry] = []
        for page in self.pages(root):
            resp = client.page_strings(project_id, self._body(page, self.read_page(page)))
            for s in resp.get("strings") or []:
                if isinstance(s, dict) and isinstance(s.get("key"), str) \
                        and isinstance(s.get("text"), str):
                    entries.append(SourceEntry(s["key"], s["text"], s.get("context")))
        return SourceScan(entries=entries, skipped_theme=[])

    def build(self, client: Any, project_id: str, page: PageFile, language: str) -> dict:
        return client.page_build(
            project_id, self._body(page, self.read_page(page), language=language))
