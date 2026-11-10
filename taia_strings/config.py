"""Config resolution: flag > env var > `taia-strings.toml` > default.

Each source is checked in that order per field; a flag on the command line
always wins even if the TOML file or an env var also set it.
"""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .api import DEFAULT_BASE_URL
from .errors import ConfigError

TOML_FILENAME = "taia-strings.toml"
THEME_MODES = ("skip", "missing", "all")


@dataclass(frozen=True)
class Config:
    api_key: str
    project_id: str
    base_url: str
    dir: str
    source_locale: str
    locales: tuple[str, ...]
    locale_map: dict[str, str] = field(default_factory=dict)
    # Docusaurus' own `theme.*` labels (#406, #666): "skip", "missing" (only where Docusaurus
    # leaves a locale untranslated) or "all".
    theme: str = "missing"
    # `xcstrings` only: strings Xcode marks stale are skipped on push and pull unless set.
    include_stale: bool = False
    # `push` archives keys that left the local files (never deletes them).
    archive_missing: bool = False
    # On-disk shape: "docusaurus-code-json" (default) or "json" (#455).
    format: str = "docusaurus-code-json"
    # `json` only: where the files are, relative to `dir`, with `{locale}`.
    path: str | None = None
    # `po` only: the source file when it is a POT or otherwise not at `path`.
    source_path: str | None = None


def _load_toml(cwd: Path) -> dict[str, Any]:
    toml_path = cwd / TOML_FILENAME
    if not toml_path.is_file():
        return {}
    with toml_path.open("rb") as f:
        return tomllib.load(f)


def _check_theme(value: Any, where: str) -> str:
    if not isinstance(value, str) or value not in THEME_MODES:
        raise ConfigError(
            f"{where} must be one of {', '.join(repr(m) for m in THEME_MODES)}, got {value!r}"
        )
    return value


def _resolve_theme(args: Any, toml_data: dict[str, Any]) -> str:
    """`--theme` / `theme` (#666), with `include_theme` kept as the old spelling.

    `include_theme = true` / `--include-theme` mean "all"; `include_theme = false` set
    explicitly means "skip". A flag beats the TOML file. Saying both spellings at once
    in a way that disagrees is an error, not a guess.
    """
    flag_theme = getattr(args, "theme", None)
    flag_include = getattr(args, "include_theme", None)
    if flag_theme is not None:
        flag_theme = _check_theme(flag_theme, "--theme")
    if flag_include:
        if flag_theme is not None and flag_theme != "all":
            raise ConfigError(
                f"--theme {flag_theme} conflicts with --include-theme (which means --theme all)"
            )
        return "all"
    if flag_theme is not None:
        return flag_theme

    toml_theme = toml_data.get("theme")
    if toml_theme is not None:
        toml_theme = _check_theme(toml_theme, f"theme in {TOML_FILENAME}")
    toml_include = toml_data.get("include_theme")
    if toml_include is not None and not isinstance(toml_include, bool):
        raise ConfigError(
            f"include_theme in {TOML_FILENAME} must be true or false, got {toml_include!r}"
        )
    if toml_include is None:
        return toml_theme or "missing"
    implied = "all" if toml_include else "skip"
    if toml_theme is not None and toml_theme != implied:
        raise ConfigError(
            f"{TOML_FILENAME}: theme = {toml_theme!r} conflicts with "
            f"include_theme = {'true' if toml_include else 'false'}; "
            f"drop include_theme and keep theme"
        )
    return implied


def resolve_config(args: Any, env: dict[str, str]) -> Config:
    """Build a `Config` from an argparse namespace and `os.environ`.

    `args` only needs to carry the attributes this function reads (all the
    global flags); command-specific flags live elsewhere.
    """
    # The TOML file lives in the working directory, not in `--dir`/`TAIA_STRINGS_DIR`
    # (which is the repo root holding `i18n/`, a separate concept, per the spec).
    toml_data = _load_toml(Path("."))

    flag_or_env_key = getattr(args, "api_key", None) or env.get("TAIA_API_KEY")
    api_key = flag_or_env_key or toml_data.get("api_key")
    if not api_key:
        raise ConfigError("Missing API key: pass --api-key or set TAIA_API_KEY")
    if not flag_or_env_key and toml_data.get("api_key"):
        # Read, but flagged: a key in git is a leak waiting to happen. Only
        # fires when the TOML value is the one actually in use, not just
        # because the file happens to carry one alongside a flag/env override.
        print(
            f"warning: api_key found in {TOML_FILENAME}; put it in a CI variable, not in git",
            file=sys.stderr,
        )

    project_id = (
        getattr(args, "project", None)
        or env.get("TAIA_PROJECT_ID")
        or toml_data.get("project_id")
    )
    if not project_id:
        raise ConfigError(
            "Missing project id: pass --project or set TAIA_PROJECT_ID"
        )

    base_url = (
        getattr(args, "base_url", None)
        or env.get("TAIA_BASE_URL")
        or toml_data.get("base_url")
        or DEFAULT_BASE_URL
    )

    dir_ = getattr(args, "dir", None) or env.get("TAIA_STRINGS_DIR") or "."

    source_locale = (
        getattr(args, "source_locale", None)
        or toml_data.get("source_locale")
        or "en"
    )

    locales_arg = getattr(args, "locale", None) or None
    locales = tuple(locales_arg) if locales_arg else tuple(toml_data.get("locales") or ())

    locale_map = dict(toml_data.get("locale_map") or {})

    theme = _resolve_theme(args, toml_data)

    toml_archive_missing = toml_data.get("archive_missing", False)
    if not isinstance(toml_archive_missing, bool):
        raise ConfigError(
            f"archive_missing in {TOML_FILENAME} must be true or false, "
            f"got {toml_archive_missing!r}"
        )
    archive_missing = bool(getattr(args, "archive_missing", None)) or toml_archive_missing
    if getattr(args, "no_archive_missing", False):
        archive_missing = False

    format_ = getattr(args, "format", None) or toml_data.get("format") or "docusaurus-code-json"
    if not isinstance(format_, str):
        raise ConfigError(f"format in {TOML_FILENAME} must be a string, got {format_!r}")
    path = getattr(args, "path", None)
    if path is None:
        path = toml_data.get("path")
    if path is not None and not isinstance(path, str):
        raise ConfigError(f"path in {TOML_FILENAME} must be a string, got {path!r}")
    source_path = toml_data.get("source_path")
    if source_path is not None and not isinstance(source_path, str):
        raise ConfigError(
            f"source_path in {TOML_FILENAME} must be a string, got {source_path!r}"
        )

    return Config(
        api_key=api_key,
        project_id=project_id,
        base_url=base_url,
        dir=dir_,
        source_locale=source_locale,
        locales=locales,
        locale_map=locale_map,
        theme=theme,
        include_stale=bool(getattr(args, "include_stale", None)),
        archive_missing=archive_missing,
        format=format_,
        path=path,
        source_path=source_path,
    )
