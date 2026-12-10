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


class UsageError(TaiaStringsError):
    """A flag value the CLI refuses before any network call; exit 2 like argparse's own errors."""

    exit_code = 2


class ApiError(TaiaStringsError):
    """The Taia API refused the request, or the network call itself failed."""

    exit_code = 2

    def __init__(
        self, message: str, payload: dict | None = None, status: int | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        # The server's JSON error body, when it sent one. `translate` reads
        # `failed` / `credits_deducted` out of a 402/500 so a refused run still
        # reports what it did and did not spend.
        self.payload = payload


class SkippedError(TaiaStringsError):
    """Push succeeded but the server skipped one or more entries.

    Raised only when the caller has not passed `--allow-skipped`; the exit
    code is what lets CI fail a pipeline on a skip without parsing output.
    """

    exit_code = 3


class ArchiveBlockedError(TaiaStringsError):
    """`--archive-missing` refused to archive most of a project.

    Raised by the safety cap in `push`; exit 2 like the other archive failures,
    so an unattended run stops instead of archiving a project whose files were
    merely looked up in the wrong place.
    """

    exit_code = 2
