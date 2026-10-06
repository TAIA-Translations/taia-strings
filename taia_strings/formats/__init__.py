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
from .code_json import SourceEntry


@dataclass(frozen=True)
class Format:
    name: str
    read_source_entries: Callable[[str | Path, str], list[SourceEntry]]
    write_translations: Callable[..., None]
    path_for_locale: Callable[[str | Path, str], Path]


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
