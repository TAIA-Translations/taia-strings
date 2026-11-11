"""Per-(project, locale) pull state, persisted at `<dir>/.taia-strings/state.json`.

Schema version 2, keyed by **locale** (the Docusaurus directory name), not by
Taia language code. With `locale_map = {"pt-BR": "pt", "pt-PT": "pt"}`, two
locales resolve to the same language; a language-keyed cursor let `pt-BR`
save a cursor that `pt-PT` then read, so `pt-PT` was told "unchanged"
forever and got an empty file. Keying by locale instead means each of a
project's Docusaurus locale directories tracks its own state regardless of
how many of them share a Taia language.

```json
{
  "version": 2,
  "projects": {
    "<project_id>": {
      "<locale>": {"cursor": 412, "theme_written": {"theme.SearchBar.label": "Iskanje"}}
    }
  }
}
```

`theme_written` (optional, #666) is, per Docusaurus `theme.*` key, the last text this CLI
wrote into that locale's file. A pull in `theme = "missing"` mode overwrites a theme key
only while the file still holds the English source or exactly that text, so Docusaurus' own
translations are never touched but an updated translation of a key we filled in still lands.
A file without the field loads as before.

Only plain pulls write a cursor; `--preview` never touches state (see
`commands/pull.py`). A version-1 file, or any version this code does not
recognise, is discarded outright: nothing has shipped yet, so there is no
migration to write, and "no cursors" is always a safe state -- it just costs
the next pull a full download.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

STATE_DIRNAME = ".taia-strings"
STATE_FILENAME = "state.json"
SCHEMA_VERSION = 2


class StateStore:
    """Loads, mutates and atomically saves the state file for one `--dir`."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.state_dir = self.root / STATE_DIRNAME
        self.path = self.state_dir / STATE_FILENAME
        # project_id -> locale -> {"cursor": int | None}
        self._projects: dict[str, dict[str, dict]] = self._load()

    def _load(self) -> dict[str, dict[str, dict]]:
        if not self.path.is_file():
            return {}
        try:
            with self.path.open(encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            # A bad file must never crash the run: the correct recovery from
            # corrupt state is a full download, which "no state" gives you
            # for free on the next pull.
            print(
                f"warning: could not read {self.path}, starting with no state "
                f"(the next pull will be a full download)",
                file=sys.stderr,
            )
            return {}

        version = data.get("version") if isinstance(data, dict) else None
        if version != SCHEMA_VERSION:
            print(
                f"warning: {self.path} is version {version!r}, not {SCHEMA_VERSION}; "
                f"discarding it (the next pull will be a full download)",
                file=sys.stderr,
            )
            return {}

        projects = data.get("projects")
        if not isinstance(projects, dict):
            return {}
        return self._sanitise(projects)

    def _sanitise(self, projects: dict) -> dict[str, dict[str, dict]]:
        """Validate cursor values, dropping only the bad ones.

        A hand-edited cursor that isn't an int (`{"sl": "abc"}`) would send
        `since_version=abc` straight to the server, which 400s instead of
        falling back to the full-download recovery a corrupt file gets. Drop
        just that locale's cursor, with a warning, and keep everything else.
        """
        clean: dict[str, dict[str, dict]] = {}
        for project_id, locales in projects.items():
            if not isinstance(locales, dict):
                continue
            clean_locales: dict[str, dict] = {}
            for locale, entry in locales.items():
                if not isinstance(entry, dict):
                    continue
                cursor = entry.get("cursor")
                if cursor is not None and (isinstance(cursor, bool) or not isinstance(cursor, int)):
                    print(
                        f"warning: {self.path}: cursor for project {project_id!r} "
                        f"locale {locale!r} is not a number ({cursor!r}); discarding it",
                        file=sys.stderr,
                    )
                    cursor = None
                clean_entry: dict = {"cursor": cursor}
                theme_written = entry.get("theme_written")
                if isinstance(theme_written, dict):
                    good = {
                        k: v for k, v in theme_written.items()
                        if isinstance(k, str) and isinstance(v, str)
                    }
                    if good:
                        clean_entry["theme_written"] = good
                clean_locales[locale] = clean_entry
            clean[project_id] = clean_locales
        return clean

    def _entry(self, project_id: str, locale: str) -> dict:
        return self._projects.setdefault(project_id, {}).setdefault(
            locale, {"cursor": None}
        )

    def get_cursor(self, project_id: str, locale: str) -> int | None:
        return self._projects.get(project_id, {}).get(locale, {}).get("cursor")

    def set_cursor(self, project_id: str, locale: str, version: int) -> None:
        self._entry(project_id, locale)["cursor"] = version

    def get_theme_written(self, project_id: str, locale: str) -> dict[str, str]:
        return dict(self._projects.get(project_id, {}).get(locale, {}).get("theme_written", {}))

    def set_theme_written(self, project_id: str, locale: str, texts: dict[str, str]) -> None:
        if texts:
            self._entry(project_id, locale).setdefault("theme_written", {}).update(texts)

    def save(self) -> None:
        """Write the state file atomically (temp file + `os.replace`)."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {"version": SCHEMA_VERSION, "projects": self._projects}
        tmp_path = self.state_dir / f".{STATE_FILENAME}.tmp"
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp_path, self.path)
