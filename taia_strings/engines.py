"""AI levels for `translate --engine`, and the server ids they stand for.

Users pick a level (standard, advanced, premium). The server's own ids name the AI model
behind a level, which users never see. The server's legacy `advanced` id bills the Premium
rate, so the levels map to explicit ids here instead of passing through. `basic` is a hidden
synonym for `standard`: earlier docs and pipelines used it.
"""

from __future__ import annotations

from .errors import UsageError

TIER_TO_SERVER_ID = {
    "standard": "basic",
    "advanced": "claude-sonnet",
    "premium": "claude-opus",
}


def server_engine(value: str | None) -> str | None:
    """The server id for a user-facing level; None (send no engine) when not given."""
    if value is None:
        return None
    tier = "standard" if value.lower() == "basic" else value.lower()
    if tier not in TIER_TO_SERVER_ID:
        raise UsageError(f"Unknown engine '{value}'. Use standard, advanced or premium.")
    return TIER_TO_SERVER_ID[tier]
