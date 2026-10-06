"""`taia-strings status`: show the stored cursors and what the next `pull` would do.

Reads local state only, no network call: a customer should be able to check
this before deciding whether to run a real `pull`.
"""

from __future__ import annotations

import json as jsonlib
from argparse import Namespace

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
        preview_keys = state.get_preview_keys(config.project_id, locale)
        if preview_keys:
            next_pull = f"full export (reconciling {len(preview_keys)} --preview key(s))"
        elif cursor is None:
            next_pull = "full export"
        else:
            next_pull = f"delta since {cursor}"
        rows.append(
            {
                "locale": locale,
                "language": language,
                "cursor": cursor,
                "preview_keys": preview_keys,
                "next_pull": next_pull,
            }
        )

    if args.json:
        print(jsonlib.dumps({"project_id": config.project_id, "locales": rows}))
        return 0

    print(f"project {config.project_id}")
    for row in rows:
        print(f"  {row['locale']} ({row['language']}): {row['next_pull']}")
    return 0
