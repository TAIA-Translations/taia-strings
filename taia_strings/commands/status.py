"""`taia-strings status`: show the stored cursors and what the next `pull` would do.

Reads the local state first, so a customer can check it before deciding whether
to run a real `pull`. With an API key it also makes one read-only call to the
summary route and shows how many strings wait for approval; that call is
optional, and a failure of it changes neither the output's shape nor the exit code.
"""

from __future__ import annotations

import json as jsonlib
from argparse import Namespace

from ..api import TaiaClient
from ..approval import approval_note, read_counts
from ..config import Config
from ..errors import ConfigError
from ..state import StateStore


def run(args: Namespace, config: Config) -> int:
    locales = args.locale or config.locales
    if not locales:
        # `pull` with no locales is a config error (exit 1), not a silent
        # empty success; `status` reporting on nothing is the same mistake
        # and must fail the same way, not print an empty table and exit 0.
        raise ConfigError(
            "No locales to report on: pass --locale or set `locales` in taia-strings.toml"
        )
    state = StateStore(config.dir)

    rows = []
    for locale in locales:
        language = config.locale_map.get(locale, locale)
        cursor = state.get_cursor(config.project_id, locale)
        if cursor is None:
            next_pull = "full export"
        else:
            next_pull = f"delta since {cursor}"
        rows.append(
            {
                "locale": locale,
                "language": language,
                "cursor": cursor,
                "next_pull": next_pull,
            }
        )

    counts: dict = {row["locale"]: None for row in rows}
    if config.api_key:
        client = TaiaClient(config.base_url, config.api_key)
        counts = read_counts(
            client,
            config.project_id,
            [row["locale"] for row in rows],
            config.locale_map,
            as_json=args.json,
        )
    for row in rows:
        c = counts.get(row["locale"])
        row["awaiting_approval"] = c["awaiting_approval"] if c else None
        row["untranslated"] = c["untranslated"] if c else None

    if args.json:
        print(jsonlib.dumps({"project_id": config.project_id, "locales": rows}))
        return 0

    print(f"project {config.project_id}")
    for row in rows:
        line = f"  {row['locale']} ({row['language']}): {row['next_pull']}"
        if row["awaiting_approval"] is not None:
            line += (
                f", awaiting approval {row['awaiting_approval']}"
                f", untranslated {row['untranslated']}"
            )
        print(line)
    note = approval_note(counts)
    if note:
        print(note)
    return 0
