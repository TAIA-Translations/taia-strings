# taia-strings

A command-line tool for pushing UI strings to Taia and pulling translations back. You run it
in your own repo or CI. It talks to the public Taia API with your own API key and holds none
of Taia's own secrets; it isn't a Taia service, it's a client of one.

Right now it understands one format: Docusaurus' `i18n/<locale>/code.json`, the file
`npm run write-translations` produces. Push reads your source-locale file (English by
default) and sends it to Taia. Pull writes translations back into each target locale's file.

## Install

```
pip install "git+https://oauth2:<token>@gitlab.com/taia-team/taia-strings.git@master"
```

This repo is private right now, so a plain `git+https://gitlab.com/...` URL 401s: you need a
token with read access to it (a GitLab deploy token or personal access token) in the URL. It
isn't on PyPI yet either. Both problems go away once the package is published: the install
becomes `pip install taia-strings`, no token needed.

In CI, don't `include:` this repo's own `ci/taia-strings-pull.gitlab-ci.yml` -- your project
has no access to a private repo it doesn't own, so the `include:` itself would fail the same
way an unauthenticated install does. Copy the file into your own repo instead; see "Running
it on a schedule" below.

Needs Python 3.11 or newer. No runtime dependencies: it only uses the standard library, so it
drops into any CI image, including one that has nothing else Python in it.

You can also run it without installing the console script:

```
python -m taia_strings --help
```

## Configure

Four things, in this order of precedence: a command-line flag, then an environment variable,
then a `taia-strings.toml` file in your working directory, then a default.

| Flag | Env var | Default | Meaning |
|---|---|---|---|
| `--api-key` | `TAIA_API_KEY` | (required) | Your Taia API key |
| `--project` | `TAIA_PROJECT_ID` | (required) | Your Taia project id |
| `--base-url` | `TAIA_BASE_URL` | `https://api.taia.io` | API base URL |
| `--dir` | `TAIA_STRINGS_DIR` | `.` | Repo root holding `i18n/` |

`taia-strings.toml`:

```toml
project_id = "00000000-0000-0000-0000-000000000000"
base_url = "https://api.taia.io"
source_locale = "en"
locales = ["sl", "de"]

[locale_map]
# Docusaurus locale dir name -> Taia language code, only where they differ.
"pt-BR" = "pt"
```

You can put `api_key` in this file too, and the CLI will use it, but it will also print a
warning every time it does. An API key belongs in a CI variable, not in a file that gets
committed, so keep it out of this file and use `TAIA_API_KEY` in CI instead.

## The three commands

### `taia-strings push`

Reads your source-locale `code.json` and sends every key to Taia, upserting by key. Chunks
automatically (the server accepts at most 1000 entries per call; asking for a bigger
`--chunk-size` gets capped, not rejected).

An entry's `description` is sent as translator context. You can also add a `max_length` to an
entry and Taia will hold translators to it, which is useful for a string that has to fit a
button:

```json
{ "editor.approve": { "message": "Approve", "description": "Button label", "max_length": 12 } }
```

`max_length` isn't a Docusaurus field, but `write-translations` leaves fields it doesn't know
about alone, so it survives a regenerate. Pull preserves it too.

```
taia-strings push --api-key $TAIA_API_KEY --project $TAIA_PROJECT_ID
```

Prints how many entries were created, updated, and skipped, and the reason for every skip.
If anything was skipped, it exits `3` (not `0`), so a CI job can fail on it without parsing
output. Pass `--allow-skipped` if you'd rather treat that as fine.

`--dry-run` shows what would be sent without contacting the API at all: nothing is pushed,
nothing is written.

### `taia-strings pull`

Fetches translations for each locale you name (or the `locales` list in your TOML file) and
writes them into `i18n/<locale>/code.json`, preserving `description` and any other field
already on each entry.

```
taia-strings pull --locale sl --locale de
```

By default it asks for `status=approved`: only strings that have actually cleared review. On
the real server, the only reachable route to `approved` is a reviewer explicitly approving a
string; pushing a string or having it translated only ever leaves it `draft`. So on a fresh
project, plain `pull` legitimately returns nothing at all until someone has approved a string.
That's expected: don't read an empty result as a broken CLI.

Pass `--preview` to see everything regardless of review state (`status=all` under the hood,
never `status=draft`; asking for drafts only would hide every already-approved string from a
preview). A preview pull always downloads everything and never advances the stored cursor,
so it shows every draft even right after a plain pull, and an unapproved string you saw in a
preview doesn't get silently skipped by a later real pull once it's actually approved.

**`--preview` writes the exact same file a plain pull does, and nothing ever takes it out
again.** There's no separate preview copy. That's deliberate (it's what lets a preview branch
build render the string at all), but it means unapproved text written by a preview stays in
that `code.json` until you remove it: a later plain pull does not clean it up. It also
overwrites approved text with whatever is in progress: if a translator is reworking a
delivered string, the preview writes the unfinished edit over the live one, and a plain pull
won't put the approved version back until the edit is approved again. The CLI tells you how
many keys a preview wrote and names the first few. So run `--preview` somewhere you can throw
away, its own checkout or a branch you never merge, and never in the checkout your production
site builds from.

Why it doesn't clean up after itself: an approved export simply leaves out a string that isn't
approved right now, and that includes a string that *was* approved and delivered and that a
translator has since reopened. Any automatic clean-up would delete those live translations
from your site. So the tool only ever adds and overwrites.

Each locale is fetched and applied independently. If one locale's job doesn't exist yet (a
404), its local file is corrupt, or anything else about it fails, the others still run; the
command reports that locale's own failure and exits `2` at the end rather than stopping
partway through.

Ordinarily this only fetches what changed since the last pull (a delta), tracked per locale in
`.taia-strings/state.json`, which you should commit. Pass `--full` to ignore the stored cursor
and fetch everything, which is also how you recover from a corrupt or stale cursor.

**A delta pull never deletes anything locally.** A delta can report a key as `removed`, but on
the real server that only happens because of a row anomaly (a translated string with no
translation value behind it at all), never because someone confirmed the key is actually gone.
The CLI keeps whatever you already have and prints a warning instead.

**Deleting a key that was deleted in Taia is not supported yet.** This tool never deletes a
key from your files, under any flag. There's no way, today, to have a hard delete in Taia remove the
matching key from your `code.json` -- that's a filed follow-up, not something `--full` quietly
handles. If you need a string gone from your site, delete it from `code.json` yourself for now.

`--dry-run` reports what would change without writing the file or advancing the cursor.

### `taia-strings status`

Shows the stored cursor for each locale and whether the next pull would be a full export or
a delta, without making a network call.

```
taia-strings status
```

## Running it on a schedule

`ci/taia-strings-pull.gitlab-ci.yml` has a template job, `.taia-strings-pull`. Copy that file
into your own repo (this repo is private, so you can't `include:` it directly -- see "Install"
above) and extend it from your `.gitlab-ci.yml`:

```yaml
include:
  - local: 'ci/taia-strings-pull.gitlab-ci.yml'

pull-strings:
  extends: .taia-strings-pull
```

It only runs on a scheduled pipeline (`$CI_PIPELINE_SOURCE == "schedule"`), installs the CLI,
runs `pull`, and if anything changed, commits it to a new branch and opens a merge request
using the GitLab API. It needs `TAIA_API_KEY`, `TAIA_PROJECT_ID`, a read-capable token to
install the package (`TAIA_STRINGS_INSTALL_TOKEN`, not needed once it's published), and a
push-capable token for your own repo (`TAIA_STRINGS_PUSH_TOKEN`), all set as masked CI/CD
variables. Full detail is in the comment at the top of the file.

Set up **two** schedules: a frequent one for the ordinary delta pull, and a separate weekly
one that adds `--full` to the same job. **Be precise about what that weekly run buys you**: it
re-downloads everything and repairs a cursor that's gone bad. It does **not** remove a key
that was deleted in Taia -- see "Deleting a key that was deleted in Taia is not supported yet"
above. Schedule it for the corrupt-cursor recovery, not because it's secretly a cleanup pass.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Ok. |
| `1` | A usage or configuration mistake: a missing flag, a bad `--chunk-size`, no locales to pull, a malformed local `code.json`. Fix the invocation or the file, don't retry as-is. |
| `2` | The Taia API refused a request, a network call failed, or (for `pull`) at least one locale failed for any reason. Worth retrying; check the per-locale report for which one and why. |
| `3` | `push` succeeded, but the server skipped one or more entries (see the printed reasons). Pass `--allow-skipped` if that's expected. |
| `4` | The CLI itself crashed somewhere it shouldn't have. This is a bug in `taia-strings`, not your configuration or the API. Set `TAIA_STRINGS_TRACEBACK=1` and re-run to get a real traceback you can attach to a bug report -- without it, only the exception's type is printed, deliberately, since its message could in principle contain something from your own request state. |

## Things that will bite you

**Editing a source string clears its translations.** If you push a key with the same
`key` but different `source_text`, the server treats it as a real change: the existing
translations for that key are cleared and its approval is invalidated. This is correct
behaviour, not a bug: shipping the old translation of a line you've just rewritten would be
worse. It does mean a rewritten string comes back untranslated until someone (or a
translation run) fills it in again.

**A delta pull cannot see a hard delete, and nothing in this tool can clean that up for you
yet.** When a string is deleted in Taia, there's no row left behind to tell a delta consumer
"this key is gone." A delta pull only reports keys as `removed` when there was something to
stamp; a hard delete leaves nothing to stamp, and a full export doesn't mention it either (it
looks identical to "never translated"). If a string gets deleted in Taia, remove it from
`code.json` by hand. This is a known gap, not a "run `--full` occasionally and it'll sort
itself out" situation.

**Gitignore the temp files.** Both the state file and every locale's `code.json` are written
atomically (a temp file, then an atomic rename), so under normal operation the temp file never
lands on disk long enough to matter. If the process is killed between the write and the
rename, though, one can be left behind, which would keep your tree permanently dirty. Add both
of these to your `.gitignore`:

```
.taia-strings/.*.tmp
i18n/**/.code.json.tmp
```

**`--preview` means "everything", not "drafts only".** It sends `status=all` to the API. If
it sent `status=draft`, you'd only see brand-new, unreviewed strings, and every string that's
already been approved would silently disappear from your preview build. That's the opposite
of what a preview branch is for. See the `pull` section above for what it means that this
writes the same file a plain pull does.

**The `translation_version` cursor is per project, not per language.** Any change to any
language bumps the same project-wide counter, so the CLI tracks state separately for each
(project, locale) pair in `.taia-strings/state.json` -- keyed by your Docusaurus locale
directory name, not by the Taia language code it maps to. That's not the same distinction:
with `locale_map = {"pt-BR": "pt", "pt-PT": "pt"}`, both locales resolve to the language `pt`,
and keying by language alone would let `pt-BR` advance a cursor that `pt-PT` then reads as its
own, permanently telling `pt-PT` "unchanged" for a language it never actually pulled.
