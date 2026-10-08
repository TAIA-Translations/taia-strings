"""Format registry.

A format bundles the read (for `push`) and write (for `pull`) sides for one
on-disk shape, so a second format can be added later without touching the
`push`/`pull` commands themselves.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..errors import ConfigError
from . import code_json
from .code_json import SourceEntry, SourceScan


@dataclass(frozen=True)
class Format:
    name: str
    read_source_entries: Callable[..., list[SourceEntry]]
    write_translations: Callable[..., None]
    path_for_locale: Callable[[str | Path, str], Path]
    # Like read_source_entries, but also says which keys it left out as theme
    # labels, so push can tell the user instead of silently sending fewer keys.
    scan_source: Callable[..., SourceScan] = code_json.scan_source
    # (translations, include_theme) -> (kept, dropped keys)
    split_theme_keys: Callable[..., tuple[dict[str, str], list[str]]] = (
        code_json.split_theme_keys
    )


FORMATS: dict[str, Format] = {
    "docusaurus-code-json": Format(
        name="docusaurus-code-json",
        read_source_entries=code_json.read_source_entries,
        write_translations=code_json.write_translations,
        path_for_locale=code_json.code_json_path,
    ),
}


def get_format(name: str) -> Format:
    try:
        return FORMATS[name]
    except KeyError:
        known = ", ".join(sorted(FORMATS))
        raise ConfigError(f"Unknown format '{name}'; known formats: {known}") from None
