"""Exceptions that carry their own exit code.

`cli.main` catches `TaiaStringsError` and returns `err.exit_code` mechanically,
so a new failure mode only needs to pick the right subclass here rather than
touching the dispatch logic in `cli.py`.
"""

from __future__ import annotations


class TaiaStringsError(Exception):
    """Base for every error this CLI raises on purpose."""

    exit_code: int = 1


class ConfigError(TaiaStringsError):
    """Bad or missing configuration: a flag, an env var, or the TOML file."""

    exit_code = 1


class ApiError(TaiaStringsError):
    """The Taia API refused the request, or the network call itself failed."""

    exit_code = 2


class SkippedError(TaiaStringsError):
    """Push succeeded but the server skipped one or more entries.

    Raised only when the caller has not passed `--allow-skipped`; the exit
    code is what lets CI fail a pipeline on a skip without parsing output.
    """

    exit_code = 3
