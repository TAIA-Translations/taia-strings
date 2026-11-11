"""Format registry.

A format bundles the read (for `push`) and write (for `pull`) sides for one
on-disk shape, so a format can be added without touching the `push`/`pull`
commands themselves.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from ..errors import ConfigError
from . import android_files, code_json, ios_strings, json_files, md_pages, po_files, xcstrings
from .code_json import SourceEntry, SourceScan


def _no_filter_theme(
    root: str | Path,
    locale: str,
    source_locale: str,
    translations: dict[str, str],
    plurals: dict[str, dict[str, str]],
    theme: str,
    written: dict[str, str],
) -> tuple[dict[str, str], dict[str, dict[str, str]], list[str], dict[str, str]]:
    return dict(translations), dict(plurals), [], {}


@dataclass(frozen=True)
class Format:
    name: str
    read_source_entries: Callable[..., list[SourceEntry]]
    write_translations: Callable[..., list[str] | None]
    path_for_locale: Callable[[str | Path, str], Path]
    # Like read_source_entries, but also says which keys it left out as theme
    # labels, so push can tell the user instead of silently sending fewer keys.
    scan_source: Callable[..., SourceScan] = code_json.scan_source
    # Pull side of the `theme` setting: (root, locale, source_locale, translations, plurals,
    # theme, written) -> (translations, plurals, dropped keys, theme texts). Only Docusaurus
    # has theme keys.
    filter_theme: Callable[..., tuple[dict, dict, list[str], dict]] = (
        _no_filter_theme
    )
    # Whether `scan_source` takes `theme=` and `targets=` (Docusaurus) instead of
    # `include_theme=`.
    theme_aware: bool = False
    # (root, locale) -> whether the source locale has anything to read. None:
    # `path_for_locale(...)` is a file that must exist.
    source_present: Callable[[str | Path, str], bool] | None = None
    # Whether `write_translations` takes `plurals=` and `language=` (pull passes the
    # export's plural forms only to such a format; for the others it says what it left out).
    supports_plurals: bool = False
    # `markdown-pages` only: whole pages, built on the server (push scans through it, pull
    # takes its own path). None for every key-file format.
    pages: md_pages.MarkdownPages | None = None
    # Which of Taia's keys this format answers for, so `--archive-missing` never archives
    # another format's keys in the same project: page keys belong to `markdown-pages` alone.
    owns_key: Callable[[str], bool] = lambda key: not md_pages.is_page_key(key)

    def has_source(self, root: str | Path, locale: str) -> bool:
        if self.source_present is not None:
            return self.source_present(root, locale)
        return self.path_for_locale(root, locale).is_file()


def json_format(path: str, source_locale: str) -> Format:
    """The generic `json` format for one `path` pattern (see `json_files`)."""
    files = json_files.JsonFiles(path)
    return Format(
        name="json",
        read_source_entries=files.read_source_entries,
        write_translations=partial(files.write_translations, source_locale=source_locale),
        path_for_locale=files.path_for_locale,
        scan_source=files.scan_source,
        source_present=files.source_present,
    )


def po_format(path: str, source_locale: str, source_path: str | None = None) -> Format:
    """The gettext `po` format for one `path` pattern (see `po_files`)."""
    files = po_files.PoFiles(path, source_path, source_locale)
    return Format(
        name="po",
        read_source_entries=files.read_source_entries,
        write_translations=partial(files.write_translations, source_locale=source_locale),
        path_for_locale=files.path_for_locale,
        scan_source=files.scan_source,
        supports_plurals=True,
    )


def android_format(path: str, source_locale: str) -> Format:
    """The Android `strings.xml` format for one `path` pattern (see `android_files`)."""
    files = android_files.AndroidFiles(path, source_locale)
    return Format(
        name="android",
        read_source_entries=files.read_source_entries,
        write_translations=partial(files.write_translations, source_locale=source_locale),
        path_for_locale=files.path_for_locale,
        scan_source=files.scan_source,
        supports_plurals=True,
    )


def ios_strings_format(path: str, source_locale: str) -> Format:
    """The Apple `.strings` format for one `path` pattern (see `ios_strings`)."""
    files = ios_strings.IosStrings(path, source_locale)
    return Format(
        name="ios-strings",
        read_source_entries=files.read_source_entries,
        write_translations=partial(files.write_translations, source_locale=source_locale),
        path_for_locale=files.path_for_locale,
        scan_source=files.scan_source,
        source_present=files.source_present,
    )


def xcstrings_format(path: str, source_locale: str, include_stale: bool = False) -> Format:
    """The Xcode String Catalog format for one `path` (see `xcstrings`)."""
    files = xcstrings.XcStrings(path, source_locale, include_stale)
    return Format(
        name="xcstrings",
        read_source_entries=files.read_source_entries,
        write_translations=partial(files.write_translations, source_locale=source_locale),
        path_for_locale=files.path_for_locale,
        scan_source=files.scan_source,
        source_present=files.source_present,
        supports_plurals=True,
    )


def markdown_pages_format(
    path: str, output: str, frontmatter_keys: list[str] | None = None
) -> Format:
    """Whole Markdown pages as paragraph strings (see `md_pages`)."""
    pages = md_pages.MarkdownPages(path, output, frontmatter_keys)

    def _no_key_files(*args: object, **kwargs: object) -> None:
        raise AssertionError("markdown-pages is read and written through the server")

    return Format(
        name="markdown-pages",
        read_source_entries=_no_key_files,
        write_translations=_no_key_files,
        path_for_locale=lambda root, locale: pages.source_dir(root),
        scan_source=_no_key_files,
        source_present=pages.source_present,
        pages=pages,
        owns_key=md_pages.is_page_key,
    )


FORMATS: dict[str, Format] = {
    "docusaurus-code-json": Format(
        name="docusaurus-code-json",
        read_source_entries=code_json.read_source_entries,
        write_translations=code_json.write_translations,
        path_for_locale=code_json.code_json_path,
        filter_theme=code_json.filter_theme,
        theme_aware=True,
        supports_plurals=True,
    ),
}


KNOWN_FORMATS = (
    "docusaurus-code-json", "json", "po", "android", "ios-strings", "xcstrings", "markdown-pages"
)


def get_format(
    name: str,
    path: str | None = None,
    source_locale: str = "en",
    source_path: str | None = None,
    include_stale: bool = False,
    pages_output: str | None = None,
    frontmatter_keys: list[str] | None = None,
) -> Format:
    # pages_output and frontmatter_keys are ignored by every other format, not refused: a site
    # keeps its interface strings and its pages in one project and one taia-strings.toml, and
    # runs `push --format markdown-pages --path docs` beside its ordinary push.
    if name == "markdown-pages":
        if source_path is not None:
            raise ConfigError("source_path is only used by format 'po', not 'markdown-pages'")
        return markdown_pages_format(
            md_pages.DEFAULT_PATH if path is None else path,
            md_pages.DEFAULT_OUTPUT if pages_output is None else pages_output,
            frontmatter_keys,
        )
    if source_path is not None and name != "po":
        raise ConfigError(f"source_path is only used by format 'po', not '{name}'")
    if name == "po":
        return po_format(
            po_files.DEFAULT_PATH if path is None else path, source_locale, source_path
        )
    if name == "json":
        return json_format(json_files.DEFAULT_PATH if path is None else path, source_locale)
    if name == "android":
        return android_format(
            android_files.DEFAULT_PATH if path is None else path, source_locale
        )
    if name == "ios-strings":
        return ios_strings_format(
            ios_strings.DEFAULT_PATH if path is None else path, source_locale
        )
    if name == "xcstrings":
        return xcstrings_format(
            xcstrings.DEFAULT_PATH if path is None else path, source_locale, include_stale
        )
    if path is not None:
        raise ConfigError(
            f"path is only used by formats 'json' and 'po' (and 'android', 'ios-strings' and "
            f"'xcstrings'); "
            f"format '{name}' always reads i18n/<locale>/"
        )
    try:
        return FORMATS[name]
    except KeyError:
        known = ", ".join(KNOWN_FORMATS)
        raise ConfigError(f"Unknown format '{name}'; known formats: {known}") from None
