"""Argument parsing and dispatch for the `taia-strings` command."""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .commands import pull as pull_cmd
from .commands import pull_pages as pull_pages_cmd
from .commands import push as push_cmd
from .commands import status as status_cmd
from .commands import translate as translate_cmd
from .config import resolve_config
from .errors import TaiaStringsError
from .formats import get_format

# The three facts that must reach --help in plain words, per the spec: what a
# source edit costs, why a delta-only schedule is not enough on its own, and
# what --preview actually asks the server for.
HELP_EPILOG = """\
Things worth knowing before you rely on this:

  - Editing a string's source text on push clears its existing translations
    and its approval. A rewritten source line ships untranslated again.

  - `pull` on its own only ever asks for what changed (a delta). A hard
    delete in Taia leaves nothing to see in a delta, so it never shows up
    that way. `pull --full` re-downloads everything and repairs a bad
    cursor, but deleting a key that was deleted in Taia is not supported
    yet either way -- that's a filed follow-up, not something --full does.

  - `--preview` asks the server for every status (`status=all`), not for
    drafts only. A `status=draft` request would hide every already-approved
    string from the preview branch, which is the opposite of a preview.
    It writes the same file a plain pull does and nothing ever removes
    what it wrote: a later plain pull does not clean it up. Run it
    somewhere you can throw away (its own checkout or branch), never in
    the checkout your production site builds from.
"""


INCLUDE_THEME_HELP = "Same as --theme all (config: include_theme = true)"

THEME_HELP = (
    "Docusaurus' own theme.* labels: skip them, handle only the ones Docusaurus leaves "
    "untranslated in a locale (missing, the default), or handle all of them (config: theme)"
)

INCLUDE_STALE_HELP = (
    "xcstrings only: also handle strings Xcode marks stale (extractionState \"stale\"), "
    "which are skipped by default"
)


def _add_global_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--api-key", default=None, help="Taia API key (env: TAIA_API_KEY)")
    parser.add_argument("--project", default=None, help="Taia project id (env: TAIA_PROJECT_ID)")
    parser.add_argument(
        "--base-url", default=None, help="API base URL (env: TAIA_BASE_URL, default https://api.taia.io)"
    )
    parser.add_argument(
        "--dir",
        default=None,
        help="Repo root holding the locale files (env: TAIA_STRINGS_DIR, default .)",
    )


def _add_format_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        default=None,
        help=(
            "File format: docusaurus-code-json (default), json, po, android, ios-strings, "
            "xcstrings or markdown-pages "
            "(config: format)"
        ),
    )
    parser.add_argument(
        "--path",
        default=None,
        help=(
            "json and po formats: where the files are, relative to --dir, with {locale}, "
            "e.g. 'locales/{locale}.json', 'locales/{locale}/*.json' or "
            "'locale/{locale}/LC_MESSAGES/django.po'; android format: with {qualifier}, "
            "e.g. 'app/src/main/res/values{qualifier}/strings.xml'; ios-strings format: with "
            "{locale}, e.g. '{locale}.lproj/Localizable.strings'; xcstrings format: the one "
            "catalog file, e.g. 'App/Localizable.xcstrings'; markdown-pages format: the folder "
            "of source pages, e.g. 'docs' "
            "(config: path, default '{locale}.json', '{locale}.po', 'docs' or that "
            "android/iOS/Xcode path)"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taia-strings",
        description="Push i18n source strings to Taia, translate them, pull approved ones back.",
        epilog=HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    push_parser = subparsers.add_parser(
        "push", help="Send the source-locale file to Taia (upsert by key)."
    )
    _add_global_options(push_parser)
    _add_format_options(push_parser)
    push_parser.add_argument(
        "--source-locale", default=None, help="Source locale dir (default: en)"
    )
    push_parser.add_argument(
        "--chunk-size", type=int, default=1000, help="Entries per API call (capped at 1000)"
    )
    push_parser.add_argument(
        "--dry-run", action="store_true", help="Print what would be sent; send nothing"
    )
    push_parser.add_argument(
        "--allow-skipped", action="store_true", help="Do not exit 3 when the server skips entries"
    )
    push_parser.add_argument(
        "--theme", choices=("skip", "missing", "all"), default=None, help=THEME_HELP
    )
    push_parser.add_argument(
        "--include-theme",
        action="store_true",
        default=None,
        help=INCLUDE_THEME_HELP,
    )
    push_parser.add_argument(
        "--include-stale",
        action="store_true",
        default=None,
        help=INCLUDE_STALE_HELP,
    )
    push_parser.add_argument(
        "--archive-missing",
        action="store_true",
        default=None,
        help=(
            "Archive keys that are in Taia but no longer in your files. Nothing is "
            "deleted, and a key that comes back is restored by the next push "
            "(config: archive_missing = true)"
        ),
    )
    push_parser.add_argument(
        "--no-archive-missing",
        action="store_true",
        help="Report keys that left your files but archive nothing, even if archive_missing = true",
    )
    push_parser.add_argument(
        "--force-archive",
        action="store_true",
        help=(
            "With --archive-missing: archive even when that would be more than half of the "
            "project's keys (and more than 20). Without it, push refuses and exits 2"
        ),
    )
    push_parser.add_argument("--json", action="store_true", help="Emit one JSON object on stdout")

    pull_parser = subparsers.add_parser(
        "pull", help="Fetch translations back into the locale files."
    )
    _add_global_options(pull_parser)
    _add_format_options(pull_parser)
    pull_parser.add_argument(
        "--locale",
        action="append",
        default=None,
        help="Locale to pull (repeatable; default: from config)",
    )
    pull_parser.add_argument(
        "--preview",
        action="store_true",
        help="Ask for every status (status=all), not just approved",
    )
    pull_parser.add_argument(
        "--full", action="store_true", help="Ignore the stored cursor and fetch the full export"
    )
    pull_parser.add_argument(
        "--dry-run", action="store_true", help="Print what would change; write nothing"
    )
    pull_parser.add_argument(
        "--theme", choices=("skip", "missing", "all"), default=None, help=THEME_HELP
    )
    pull_parser.add_argument(
        "--include-theme",
        action="store_true",
        default=None,
        help=INCLUDE_THEME_HELP,
    )
    pull_parser.add_argument(
        "--include-stale",
        action="store_true",
        default=None,
        help=INCLUDE_STALE_HELP,
    )
    pull_parser.add_argument(
        "--complete-locales-only",
        action="store_true",
        default=None,
        help=(
            "markdown-pages format: write a locale's pages only when every page in it is "
            "translated and approved, so a site never publishes a language part way "
            "(config: complete_locales_only)"
        ),
    )
    pull_parser.add_argument("--json", action="store_true", help="Emit one JSON object on stdout")

    translate_parser = subparsers.add_parser(
        "translate",
        help="Machine-translate everything still untranslated (spends credits).",
    )
    _add_global_options(translate_parser)
    translate_parser.add_argument(
        "--locale",
        action="append",
        default=None,
        help="Locale to translate (repeatable; default: `locales` from config, else all)",
    )
    translate_parser.add_argument(
        "--engine",
        default=None,
        metavar="{standard,advanced,premium}",
        help=(
            "AI level: standard, advanced or premium (1, 2 or 4 credits per word). "
            "Default: the lowest level your plan allows."
        ),
    )
    translate_parser.add_argument(
        "--json", action="store_true", help="Emit one JSON object on stdout"
    )

    status_parser = subparsers.add_parser(
        "status", help="Show stored cursors and what pull would fetch."
    )
    _add_global_options(status_parser)
    status_parser.add_argument(
        "--locale", action="append", default=None, help="Locale to report on"
    )
    status_parser.add_argument("--json", action="store_true", help="Emit one JSON object on stdout")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = resolve_config(args, os.environ)
        if args.command in ("push", "pull"):
            source_locale = getattr(args, "source_locale", None) or config.source_locale
            fmt = get_format(
                config.format,
                config.path,
                source_locale,
                config.source_path,
                include_stale=config.include_stale,
                pages_output=config.pages_output,
                frontmatter_keys=(
                    list(config.frontmatter_keys)
                    if config.frontmatter_keys is not None else None
                ),
            )
            if args.command == "push":
                return push_cmd.run(args, config, fmt)
            if fmt.pages is not None:
                return pull_pages_cmd.run(args, config, fmt)
            return pull_cmd.run(args, config, fmt)
        if args.command == "translate":
            return translate_cmd.run(args, config)
        if args.command == "status":
            return status_cmd.run(args, config)
        parser.error(f"Unknown command: {args.command}")
        return 1  # unreachable; parser.error exits
    except TaiaStringsError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code
    except Exception as e:
        # Anything that reaches here is a bug, not one of the documented
        # failure modes above (those all raise a TaiaStringsError, and `pull`
        # catches everything it can attribute to one locale on its own). Exit
        # 4 is its own code, distinct from 2 (an API failure): "the CLI
        # crashed" and "retry tonight, the API is down" are not the same
        # instruction to whoever is staring at a failed CI job.
        #
        # Print one line instead of a raw traceback, and only the exception's
        # type, not its own text: a caller's stack could in principle carry
        # the API key (a repr of some request state, say), and there is no
        # way to be sure a generic exception's message doesn't. Set
        # TAIA_STRINGS_TRACEBACK=1 to get the real traceback instead, for
        # when you need something to actually report.
        if os.environ.get("TAIA_STRINGS_TRACEBACK") == "1":
            raise
        print(f"error: unexpected {type(e).__name__}; this is a bug", file=sys.stderr)
        return 4
