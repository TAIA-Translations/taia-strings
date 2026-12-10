# taia-strings

A command-line tool for pushing UI strings to Taia and pulling translations back. You run it
in your own repo or CI. It talks to the public Taia API with your own API key and holds none
of Taia's own secrets; it isn't a Taia service, it's a client of one.

Push reads your source-locale files (English by default) and sends them to Taia. Translate
asks Taia to machine-translate what is still untranslated. Pull writes approved translations
back into each target locale's files.

## Quick start

1. **Install it.**

   ```
   pip install taia-strings
   # or
   npm install -g taia-strings
   ```

   It isn't published to PyPI or npm yet, so those two commands won't work today. See
   "Install" and "Install with npm" below for the route that does.

2. **Create a Strings project and an API key** in the Taia app, and note the project id.
   The key goes in an environment variable, never in a file you commit:

   ```
   export TAIA_API_KEY="..."
   ```

3. **Add `taia-strings.toml`** at the root of your repo:

   ```toml
   project_id = "00000000-0000-0000-0000-000000000000"
   source_locale = "en"
   locales = ["sl", "de"]

   [locale_map]
   # your locale folder name -> the Taia language code, where they differ
   "sl" = "sl-SI"
   "de" = "de-DE"
   ```

   Taia's language codes usually carry a region (`de-DE`), so `locale_map` says which of your
   folders is which. The project page in Taia shows a ready-made `taia-strings.toml` for your
   project under **Connect your code**; copying that one is the easiest start. The default
   format is Docusaurus. For anything else, add `format = "json"` (or another value from
   "Supported formats"), and a `path` if your files aren't where that format's default expects.

4. **Run it.**

   ```
   taia-strings push        # send your source strings to Taia
   taia-strings translate   # machine-translate what is still untranslated (spends credits)
   taia-strings pull        # write approved translations into your locale files
   taia-strings status      # show what the next pull would do
   ```

5. **Run it on a schedule** if you want pulls to arrive as merge requests. A GitLab CI
   template is included; see "Running it on a schedule" below. There is no GitHub Action yet.

**Contents:** [Supported formats](#supported-formats) | [Install](#install) |
[Install with npm](#install-with-npm) | [Configure](#configure) |
[The four commands](#the-four-commands) | [Running it on a schedule](#running-it-on-a-schedule) |
[Exit codes](#exit-codes) | [Things that will bite you](#things-that-will-bite-you) |
[License](#license)

## Supported formats

Set the format with `format` in `taia-strings.toml` or `--format` on `push` and `pull`.

| `format` | What it is | Default path |
|---|---|---|
| `docusaurus-code-json` (default) | The JSON files Docusaurus keeps under `i18n/<locale>/`, as `npm run write-translations` produces them. See [Which files](#which-files) | `i18n/<locale>/code.json` and the plugin and theme folders beside it |
| [`json`](#plain-json-files-i18next-react-intl-vue-i18n) | Plain JSON locale files (i18next, react-intl, vue-i18n) | `{locale}.json` |
| [`po`](#gettext-po-files-django-wordpress-python-php) | Gettext PO files (Django, WordPress, most Python and PHP apps) | `{locale}.po` |
| [`android`](#android-stringsxml) | Android `strings.xml` | `app/src/main/res/values{qualifier}/strings.xml` |
| [`ios-strings`](#ios-and-macos-strings) | Apple `.strings` files | `{locale}.lproj/Localizable.strings` |
| [`xcstrings`](#xcode-string-catalogs) | Xcode String Catalogs | `Localizable.xcstrings` |
| [`markdown-pages`](#markdown-pages) | Whole Markdown pages, such as a Docusaurus docs folder | `docs` |

Paths are relative to `--dir`. Plurals are handled in `docusaurus-code-json`, `po`, `android`
and `xcstrings`.

### Which files

For `docusaurus-code-json`: `code.json`, plus every `*.json` directly inside a plugin or theme folder,
for example `docusaurus-theme-classic/navbar.json`, `docusaurus-theme-classic/footer.json`
and `docusaurus-plugin-content-docs/current.json`. So the "About us" menu item gets
translated too, not only the strings in your own React code. Anything deeper is left alone,
including the docs plugin's markdown and the `_category_.json` files beside it: those are
content, not UI strings. To translate those pages, use the `markdown-pages` format below.

**How keys are named in Taia.** Keys from `code.json` are sent exactly as they are in the
file, so a project pushed with an earlier version of this tool keeps its keys. Keys from any
other file get the file's path in front, so two files can both have a `title`:

```
homepage.title                                   (from code.json)
docusaurus-theme-classic/navbar.json#title       (from navbar.json)
```

You will see those longer names in the Taia editor. Pull uses the same name to put each
translation back in the right file, and creates the file (and its folder) if the locale
does not have it yet.

## Plain JSON files (i18next, react-intl, vue-i18n)

Set `format = "json"` in `taia-strings.toml` (or pass `--format json` to `push` and `pull`)
and say where the files are with `path`, relative to `--dir`. It must contain `{locale}`:

```toml
format = "json"
path = "locales/{locale}.json"        # one file per locale
# path = "locales/{locale}/*.json"    # a folder per locale, one file per namespace
```

The default `path` is `{locale}.json`.

- **Nested objects are fine.** `{"nav": {"home": "Home"}}` reaches Taia as the key
  `nav.home`, and pull writes it back nested.
- **A dot inside a key is escaped**, so it can't be mistaken for nesting: `{"v1.2": "..."}` is
  sent as `v1\.2`, and a backslash in a key as `\\`. A flat file (`{"nav.home": "Home"}`,
  i18next with `keySeparator: false`) therefore shows `nav\.home` in the Taia editor, and
  pull writes it back flat, exactly as it was.
- **With a `*` in `path`**, each key starts with what the `*` matched, so two namespaces can
  both have a `title`: `common#title` for `locales/en/common.json`, `auth#title` for
  `auth.json`. One `*` at most, and only in the file name.
- **Only text is translated.** Arrays, numbers, `true`/`false`/`null` and empty objects are
  listed on push and left alone. Pull never removes or changes them, and writes numbers back
  exactly as your file had them.
- **i18next plurals are just keys.** `items_one` and `items_other` are two strings, each
  translated on its own. Taia only sees the forms your source file has, so a language with
  more forms than English (Slovenian has four) doesn't get its extra ones yet.
- **Pull only adds and overwrites.** It reads the locale's existing file, sets the translated
  values in it and writes it back, so keys Taia doesn't know about (one you haven't pushed
  yet, say) stay. Key order and indentation are kept, new keys go where the source file has
  them, and a file with nothing new in it isn't rewritten at all. A missing file is created.
- `theme.*` keys are an ordinary key here; `theme` and `include_theme` are for Docusaurus only.

## Gettext PO files (Django, WordPress, Python, PHP)

Set `format = "po"` and say where each locale's file is with `path`, relative to `--dir`:

```toml
format = "po"
path = "locale/{locale}/LC_MESSAGES/django.po"     # Django
# path = "languages/my-plugin-{locale}.po"         # WordPress
# source_path = "languages/my-plugin.pot"          # when the source is a POT template
```

The default `path` is `{locale}.po`. Push reads the source locale's file at `path`, or
`source_path` when you set one, which is how a WordPress plugin with only a `.pot` template
works. If your file names use other locale codes than Taia (`de_DE`), map them with
`locale_map`.

- **The source text is `msgid`.** That's gettext's own rule, so a source-locale PO whose
  `msgstr` lines are all empty (what `makemessages` writes) is exactly right.
- **Keys are the `msgid`**, or `msgctxt` + U+0004 + `msgid` when the entry has a context, the
  same convention gettext uses inside a compiled `.mo`. Two entries that differ only in
  `msgctxt` stay two strings.
- **Translator comments go to Taia.** `#.` lines (Django's and WordPress's
  `Translators:` notes) and the `msgctxt` are shown to the translator as context.
- **Pull only sets `msgstr`.** Comments, references, flags, wrapping and order stay as they
  were, and every entry pull didn't change is byte-identical. A file with nothing new isn't
  rewritten. A key the file lacks is added after the entry that precedes it in the source. A
  missing file is created from the source file with `Language:` set in its header.
- **Leading and trailing whitespace follows the `msgid`.** Taia trims source text, so a
  `msgid` ending in `\n` gets a `msgstr` ending in `\n` too, which is what `msgfmt` insists on.
- **`#, fuzzy` entries** are overwritten only by an approved translation, and then lose the
  fuzzy flag, as msgmerge would. `pull --preview` leaves them alone.
- **Plurals.** An entry with `msgid_plural` is pushed as one key with a `one` and an `other`
  form. On pull, Taia sends a text per plural form of the target language and pull writes
  `msgstr[0]` to `msgstr[N-1]` using the `nplurals` in the file's `Plural-Forms:` header (taia-strings
  knows the gettext rule of the common languages and checks the header against it; a new file gets
  the rule). If the header is missing or disagrees, the entry is left untouched and named in a
  warning that says which header to set. A plural that isn't fully approved yet is simply not
  exported, so its existing forms are never blanked.
- **Left alone as well:** the header (other than `Language:` in a file pull creates) and
  obsolete `#~` entries. Files must be UTF-8; convert others with `msgconv --to-code=UTF-8`.
- Compiling `.mo` files stays your build's job (`compilemessages`, `msgfmt`).

## Android strings.xml

Set `format = "android"`. The default `path` is the standard Gradle layout, with
`{qualifier}` where Android puts the locale:

```toml
format = "android"
path = "app/src/main/res/values{qualifier}/strings.xml"   # the default
```

The source locale is the unqualified `values/`. Every target maps to Android's resource
qualifier, and the short form is used only where Android has one:

| Taia locale | Directory |
|---|---|
| `de` | `values-de` |
| `pt-BR` | `values-pt-rBR` |
| `sr-Latn` | `values-b+sr+Latn` |
| `es-419` | `values-b+es+419` |
| `fil` | `values-b+fil` |

If the project still has the old codes Android Studio creates (`values-iw`, `values-in`,
`values-ji`) and the new one (`he`, `id`, `yi`) has no file yet, pull uses the old directory.

- **Keys are the `name`** of each `<string>`. A `<!-- ... -->` comment directly above it goes
  to Taia as context for the translator.
- **`<plurals>`** are pushed as one key with a form per `<item quantity="...">` (an `other`
  item is required). On pull the items are replaced with one per form Taia sends, in CLDR order,
  and the `<plurals>` start tag is left as it is. If the file has a form Taia doesn't send and
  the language uses it (Russian `many` against `one`/`other`), the key is left untouched and a
  warning names it and the extra forms; remove the item if you don't need it, then run
  `pull --full`. A form the language never uses (`zero` in Russian) is replaced. A translation may leave a placeholder out of
  every form but `other` ("one file" for "%d file"), and may not add one.
- **Left alone, and named in a note on push and pull:** `translatable="false"`, a `<plurals>`
  with no `other` item, an unknown quantity, an empty item or a resource reference,
  `<string-array>`, resource references (`@string/app_name`) and every other resource
  (`<integer>`, `<color>`, ...). Arrays are not translated yet.
- **Android's escaping round-trips.** `\'` `\"` `\n` `\@` `\?` `\uXXXX`, quoted runs, CDATA
  and inline markup (`<b>`, `<i>`, `<u>`, `<xliff:g id="n">%1$s</xliff:g>`) all survive. The
  markup stays in the text Taia shows, as tags. An apostrophe is always written back as `\'`,
  which aapt needs.
- **A translation that drops or adds a placeholder or tag is refused.** If it loses a `%1$s`
  or an `xliff:g`, pull names the key in a warning and writes nothing for it; the other keys
  in the file are still written. Strings marked `formatted="false"` skip the placeholder check.
- **Pull only edits the text of the `<string>` elements it has a translation for.** Comments,
  attribute order, indentation, `tools:` attributes and every other element stay
  byte-identical, and a file with nothing new isn't rewritten. A key the file lacks is added
  after the nearest preceding source key. A missing file is created from the source file,
  with the untranslated strings left out.
- Files must be UTF-8. A `<!DOCTYPE` or `<!ENTITY` is refused: a real `strings.xml` has none.

## iOS and macOS .strings

Set `format = "ios-strings"`. The default `path` is Xcode's layout, with `{locale}` where the
`.lproj` folder name goes:

```toml
format = "ios-strings"
path = "{locale}.lproj/Localizable.strings"   # the default
```

The folder is the Taia locale as you write it (`de`, `pt-BR`, `zh-Hans`, `sr-Latn`). The source
is the source locale's file, or `Base.lproj` if that is where your source strings live. Pull
never writes into `Base.lproj` or the source locale's file.

- **Keys are the left-hand side** of `"key" = "value";`. The comment(s) directly above an
  entry (`/* ... */` or `//`, no blank line between) go to Taia as context. A comment
  separated from the entry by a blank line is treated as a file header.
- **Escapes round-trip.** `\"` `\\` `\n` `\t` `\r` `\0` `\'` and `\Uxxxx` (a surrogate pair
  such as `\UD83D\UDE00` is one character). Unquoted keys and values (`key = value;`) are read
  too. A syntax error stops with the file and line.
- **A key that appears twice** sends its last value, as iOS uses it, and a note on stderr
  names it.
- **Encoding is kept.** UTF-8 (with or without BOM) and UTF-16 with a BOM, the way Xcode
  exports it, are read and written back the same way, with the same line endings. A file pull
  creates copies the source's. UTF-16 without a BOM is refused.
- **Pull only replaces the value** of the entries Taia has a translation for. Comments, spacing
  and every other entry stay byte-identical, and a file with nothing new isn't rewritten. Non-ASCII
  text is written as it is; only `\`, `"`, newlines, tabs and control characters are escaped. A
  key the file lacks is added after the nearest preceding source key, with the source's comment
  above it. A missing file is created from the source file, with the untranslated entries (and their
  comments) left out. Keys the target has and the source no longer does are left alone.
- **A translation that drops or adds a placeholder is refused.** `%@`, `%1$@`, `%d`, `%lld`,
  `%.2f` and friends are compared as a set with the source's (`%%` doesn't count). The key is
  named in a warning and nothing is written for it; the other keys are still written.
- Not handled yet: `.stringsdict` (plurals) files.

## Xcode String Catalogs

Set `format = "xcstrings"`. A catalog holds every language in one JSON file, so `path` names that
file and has no `{locale}`:

```toml
format = "xcstrings"
path = "Localizable.xcstrings"   # the default
```

The catalog's `sourceLanguage` must be your source locale; if it isn't, push and pull stop and
name both. Pull never writes the source language.

- **Keys are the keys of `strings`.** The source text is the `en` (source) `stringUnit` value, or
  the key itself when the catalog has no source localization, which is how Xcode stores it. A
  `comment` goes to Taia as context. A `variations.plural` in the source is pushed as one plural
  key with a form per category.
- **Left alone, and counted in one note:** strings with `shouldTranslate: false`, device
  variations, substitutions (`%#@name@`) and a plural with no `other` form. They are neither
  pushed nor written on pull.
- **Stale strings are skipped too, with a warning.** Xcode marks a string `extractionState:
  "stale"` when it can't find the key in your code any more. Push leaves those out and says how
  many, naming up to five. But a key your code builds at run time looks stale to Xcode as well,
  and would never reach Taia, so if you still use any of them pass `--include-stale` to `push`
  and `pull`: stale strings are then treated like any other. Without the flag, pull doesn't
  write them either, and its cursor moves on: if you already pulled without the flag, run
  `pull --full --include-stale` once.
- **Pull only touches `strings.<key>.localizations.<locale>`.** Every other language, including
  ones Taia doesn't pull, stays as it is. An approved translation gets `state: "translated"`,
  `pull --preview` gets `"needs_review"` (and never downgrades a translated string that already
  holds the same text). A plural becomes exactly the categories Taia sends, sorted, unless the entry already has a form Taia doesn't send: then it is left untouched
  and a warning names the key and the form. A key the catalog lacks isn't added; a note
  counts them.
- **The file is written in Xcode's own layout** (2-space indent, `"key" : value`, `/` escaped
  only if the file already escaped it, trailing newline and BOM kept), so a pull changes the
  lines it has to and nothing else. A pull with nothing new doesn't touch the file. If your
  catalog isn't in that layout (a merge tool or another formatter rewrote it), the first pull
  that changes something reformats it and says so; Xcode does the same on its next save.
- **A translation that drops or adds a placeholder is refused** (`%@`, `%1$@`, `%d`, `%lld`,
  `%.2f` and friends, compared as a set; `%%` doesn't count). A plural form other than `other`
  may drop a placeholder ("one file" for "%lld files") but never add one.
- A duplicate key or invalid JSON stops with the file and line.

## Markdown pages

Set `format = "markdown-pages"` to translate whole Markdown pages, such as a Docusaurus docs
folder. `path` is the folder of source pages, relative to `--dir` (default `docs`). `push`
sends each page to Taia, which cuts it into paragraphs, headings, list items, table cells and
image alt text, plus the frontmatter values named in `frontmatter_keys`. Editing one paragraph
changes one string.

`pull` asks Taia to build each page in each language and writes it under `pages_output` (default
`i18n/{locale}/docusaurus-plugin-content-docs/current`). A page is written only when every one
of its strings is approved in that language. Until then a page that was never translated keeps
showing the source page, and a page that was translated before keeps its older translation
and gets a warning, so nobody reads a half-translated one. Add `complete_locales_only = true`
(or pass `--complete-locales-only`) to write a language only when all of its pages are
complete; the run then exits `3` if any language was held back.

Only `.md` and `.markdown` files are read; `.mdx` is skipped. Folders and files starting with
`_` are skipped, as Docusaurus does. `pull` overwrites files that already exist in
`pages_output`, so commit any hand-translated docs there before your first pull.

```toml
format = "markdown-pages"
path = "docs"
# pages_output = "i18n/{locale}/docusaurus-plugin-content-docs/current"
# frontmatter_keys = ["title", "description"]   # only to change the server's default list
```

Without `frontmatter_keys`, Taia translates the frontmatter values `title`, `description`,
`sidebar_label`, `howtoSteps` and `keywords`; the rest (slug, id, dates, image paths) stays
as it is.

A site usually keeps its interface strings and its pages in one project: run `push` as usual,
then `push --format markdown-pages` and `pull --format markdown-pages` beside it. `pages_output` and `frontmatter_keys` are
ignored by every other format.

## Docusaurus' own `theme.*` labels

`npm run write-translations` also writes about 90 labels of Docusaurus' own into `code.json`
("On this page", "Copy code", "Next"), all with keys starting `theme.`. Docusaurus ships
translations for most of them and pre-fills them in your target locales. It does not ship all
of them, though. Measured on the help centre (Docusaurus 3.8.1, 91 theme labels, plus the
search plugin `@easyops-cn/docusaurus-search-local`), after `write-translations`:

- German still had 23 of the 91 in English, mostly screen-reader labels ("Breadcrumbs",
  the sidebar's ARIA labels), so a German screen-reader user hears English navigation.
- Slovenian had 14 in English: the whole search UI, because the search plugin ships no
  Slovenian ("Search" on the search box).

So neither "send them all" nor "send none" is right. The `theme` setting picks one of three
modes, in `taia-strings.toml` or with `--theme` on `push` and `pull`:

| `theme` | Push | Pull |
|---|---|---|
| `"missing"` (default) | Sends a theme key if at least one of your locales still lacks Docusaurus' translation of it | Writes a theme key into a locale only where that locale still lacks it |
| `"skip"` | Sends none | Writes none |
| `"all"` | Sends all | Writes all, overwriting what Docusaurus put there |

**Missing** is worked out per locale from the file, every time: a theme key is a gap for a
locale when `i18n/<locale>/code.json` (or the same file in a plugin folder) holds a message for
it that is byte-identical to the source locale's. A key that is *absent* is not a gap:
Docusaurus fills an absent key from the translations it ships, and the file only overrides them.
So run `npm run write-translations -- --locale <locale>` first, which writes every key into the
file (English where Docusaurus has nothing). For a locale whose `code.json` is missing, or has
no `theme.*` keys at all, push and pull print one note saying so and send or write nothing for
it, and the note says to run `taia-strings pull --full` afterwards (the cursor has already
moved on, so a delta pull will not fetch the theme keys that were left out). A message with
nothing to translate (only placeholders and punctuation, like
`{authorName} - {nPosts}`) is never a gap. On push the locales are `locales` from your TOML,
or, if you have not set it, the other folders under `i18n/`. Push prints what it did:

```
note: theme.* keys: sent 14 that Docusaurus leaves untranslated in at least one language, left out 77 it already translates. (set theme = "skip" in taia-strings.toml to send none)
```

A key that pull has filled in stops equalling English, so the CLI remembers the last text it
wrote for each theme key (per locale, in `.taia-strings/state.json`, under `theme_written`) and
counts a file text equal to that as a gap too. That is what keeps push sending the key, and what
lets pull write an updated translation (or a translation of a changed source) into it, while a
text someone else put there is left alone. Without `.taia-strings/` (a fresh CI checkout), only
the English-equal rule applies. Theme keys pull did not write are counted as `skipped_theme` in
its report. State files from before this setting load as they were. `pull --preview` writes
theme keys without recording them, and says so.

`include_theme = true` (or `--include-theme`) is the old spelling of `"all"`, and
`include_theme = false` set explicitly means `"skip"`. Setting both `theme` and `include_theme`
so that they disagree stops with an error naming `taia-strings.toml`.

Two things to know when you change the mode:

- Turning `all` or `missing` on does not make an ordinary `pull` fetch theme translations
  Taia already had: the stored cursor is past them. Run `pull --full` once.
- A project pushed with an earlier version of this tool still has its theme keys in Taia.
  They stay there (this tool never deletes), and pull ignores any that a locale already has.
  `push --archive-missing` archives the ones a push leaves out, or you can delete them in the
  Taia editor. Do that before you run `translate`: it translates every untranslated string in
  the project, theme keys included, and charges for them.

### Plurals

Docusaurus has its own plural syntax: a key ending in `.plurals` whose message holds the forms
separated by `|`, for example `theme.SearchPage.documentsFound.plurals` =
`1 document found|{count} documents found`. The forms are in the order zero, one, two, few,
many, other, cut down to the categories the locale uses (`Intl.PluralRules`): English has one
and other, Slovenian one, two, few and other. Sent as a plain string, the whole thing would be
one translation and Docusaurus would use that form for every count.

So both CLIs treat a key whose last segment is `plurals` and whose message has a `|` as a
plural key, theme or your own. Push splits the source message on `|`, names the parts by the
source locale's categories and sends them as plural `forms`, the same way the PO and Android
formats do. If the number of parts does not match the source locale's categories, it is sent
as a plain string and push warns, naming the key. Pull takes the plural forms Taia holds for
the target language and joins them with `|` in that locale's order, so Slovenian gets
`one|two|few|other`. A plural that lacks a form the locale needs is not written, and pull says
which key. A key with a `|` that does not end in `.plurals` is ordinary text. Taia cannot
convert a key between single string and plural, so a `.plurals` key an older push stored as a
single string is skipped by the server. Push then re-sends it as the plain string it always was
(not counted as skipped) and prints a note naming it. It stays a single string in Taia; to
translate it form by form, push it under a new key.

### Do not commit `i18n/<source locale>/`

Docusaurus reads the default locale's folder too. A committed `i18n/en/code.json` overrides the
labels in your code, so the English site stops following your source and stays frozen at
whatever was last written there. Keep the source locale's folder out of git, and regenerate
it from scratch before every push:

```
rm -rf i18n/en && npm run write-translations -- --locale en
taia-strings push
```

(`en` is your source locale.) `write-translations` merges into an existing file: it keeps the
messages already there unless you pass `--override` and never deletes a key, so on a checkout
that has an old file, an edited string is pushed with its old English and a deleted key never
leaves. The target locales' folders are the ones to commit.

## When keys leave your code

Delete a string from your files and Taia keeps it. The CLI never deletes anything in Taia.
What it does instead is **archive** the key: the key, its source text and every translation
stay on record (proof of service, and ready for reuse), but the key stops appearing in your
project's key list and in exports.

Every `push` ends by checking which keys Taia holds that your files no longer have, and tells
you:

```
12 keys in Taia are no longer in your files. Run push --archive-missing to archive them.
  old.banner.title
  old.banner.cta
  ...
  and 2 more
```

Nothing is archived until you ask. Add `--archive-missing` to `push` (or `archive_missing =
true` to `taia-strings.toml`) and the same run archives them and prints `archived=12`. With
`--dry-run` it only lists what it would archive; that is the one case where a dry run makes a
network call, a read-only one.

- **Safety cap.** If `--archive-missing` would archive more than half of the project's active
  keys (and more than 20), `push` archives nothing and exits `2`: that pattern almost always
  means `--dir`, `--source-locale` or the locale folder is wrong. Check the list with a plain
  `push`, then add `--force-archive` if it really is what you want. The upload still goes
  through, and `--dry-run` reports the same verdict.
- `--no-archive-missing` overrides the TOML setting for one run. Keep `archive_missing = true`
  for the one pipeline that pushes from your main branch: a push from an older branch would
  archive keys that only exist on main (the next push from main restores them).
- **Archive is not delete.** An archived key can be brought back; a deleted one cannot.
- **Restore is automatic.** If the key returns to your files, the next `push` restores it with
  its translations, no flag needed.
- **Archived keys do not count** toward your plan's string limit.
- The check compares against exactly what that push sent. `theme.*` keys a push leaves out
  (all of them with `--theme skip`, the ones Docusaurus already translates with the default)
  count as missing too, and the message says so. Pass `--theme all` (or `--include-theme`) if
  you want them kept.
- It archives nothing when the push failed, stopped partway, or the server skipped entries.
  Pointing `--dir` or `--source-locale` at the wrong place looks like "everything left your
  files", so check the list on a first run before you add the flag to a schedule.
- `push --json` carries a `missing_keys` array (`null` when the check was not run), an
  `archived` count, `active_keys` (the project's key count before the push, only when archiving was asked for, and not on a real run with `--force-archive`, which skips the read), `archive_blocked` (`true` when the cap refused) and `unexpected_archived_keys` (keys Taia archived that the push did not ask for; also warned about on stderr). A server too old to support archiving prints one line saying so; the push
  itself still succeeds and exits `0`.
- `pull` treats a key archived in Taia like any other key the server stops reporting: it
  mentions it and keeps whatever you have in your files.

## Install

```
pip install "git+https://<user>:<token>@gitlab.com/taia-team/taia-strings.git@master"
```

This repo is private right now, so a plain `git+https://gitlab.com/...` URL 401s: you need a
token with read access to it in the URL. With a **deploy token** from Taia, `<user>` is the
token's own username, `gitlab+deploy-token-<N>` by default (it comes with the token); any
other username gets a 401. With a **personal access token**, use `oauth2`. `master` is the
latest release; replace it with a commit SHA (or a release tag, once there are any) to pin a
version. It isn't on PyPI yet either. Both problems go away once the package is published: the install becomes `pip install taia-strings`, no token
needed.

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

## Install with npm

The same CLI is also available as a JavaScript package, for projects that already have Node
and would rather not add Python to the build:

```
npm install -g taia-strings
npx taia-strings push
```

Needs Node 20 or newer. No dependencies. It isn't on npm yet, any more than it is on PyPI:
until it is published, install it from a checkout of this repo with `npm install -g ./js`.

What it does today:

- `push`, `pull` and `status`, with the same flags, the same output (including `--json`), the
  same exit codes, and the same files and `.taia-strings/state.json` as the Python CLI. The
  two can be used on the same project, even alternately: a key pushed by one is the same key to
  the other, and a cursor stored by one is read by the other. Tests run both CLIs against the
  same fake server and compare the requests they send and the bytes they write.
- All seven formats: `docusaurus-code-json` (the default), `json`, `po` (gettext, plurals
  included), `android` (`strings.xml`, plurals included), `ios-strings` (Apple `.strings`),
  `xcstrings` (Xcode string catalogs, plurals included) and `markdown-pages` (whole Markdown
  pages, with `push` and `pull`). `push`, `pull`, `translate` and `status`
  all work, with the same output and exit codes as the Python CLI.
- Node's `fetch` does not read `HTTPS_PROXY`, `HTTP_PROXY` or `NO_PROXY`, which Python's does.
  Behind a proxy, use the Python CLI for now.
- `taia-strings.toml` is read by a small built-in reader that covers what a config file uses:
  strings, numbers, booleans, arrays, tables, inline tables and comments. TOML that goes
  beyond it (multi-line strings, dates, hex numbers, `[[arrays of tables]]`) is refused with an
  error naming the file and line, never read differently.

## Configure

Four things, in this order of precedence: a command-line flag, then an environment variable,
then a `taia-strings.toml` file in your working directory, then a default.

| Flag | Env var | Default | Meaning |
|---|---|---|---|
| `--api-key` | `TAIA_API_KEY` | (required) | Your Taia API key |
| `--project` | `TAIA_PROJECT_ID` | (required) | Your Taia project id |
| `--base-url` | `TAIA_BASE_URL` | `https://api.taia.io` | API base URL |
| `--dir` | `TAIA_STRINGS_DIR` | `.` | Repo root holding `i18n/` (or your `path`) |
| `--format` (push, pull) | none (TOML: `format`) | `docusaurus-code-json` | `json` for plain JSON locale files, `po` for gettext, `android` for `strings.xml`, `ios-strings` for Apple `.strings`, `xcstrings` for Xcode String Catalogs, `markdown-pages` for whole Markdown pages |
| `--path` (push, pull) | none (TOML: `path`) | `{locale}.json` / `{locale}.po` / `app/src/main/res/values{qualifier}/strings.xml` | `json` and `po`: where the files are, with `{locale}`; `android`: with `{qualifier}`; `ios-strings`: with `{locale}`, default `{locale}.lproj/Localizable.strings`; `xcstrings`: the one catalog file, default `Localizable.xcstrings` |
| none | none (TOML: `source_path`) | the source locale's `path` | `po` only: the source file, e.g. a `.pot` template |
| `--theme {skip,missing,all}` (push, pull) | none (TOML: `theme`) | `missing` | Docusaurus' `theme.*` labels: none, only the ones Docusaurus leaves untranslated in a locale, or all |
| `--include-theme` (push, pull) | none (TOML: `include_theme`) | off | Same as `--theme all` |
| `--include-stale` (push, pull) | none | off | `xcstrings` only: also handle strings Xcode marks stale |
| `--archive-missing` (push) | none (TOML only) | off | Archive keys that left your files |
| `--force-archive` (push) | none | off | Archive even past the safety cap (more than half the keys) |

`taia-strings.toml`:

```toml
project_id = "00000000-0000-0000-0000-000000000000"
base_url = "https://api.taia.io"
source_locale = "en"
locales = ["sl", "de"]
# theme = "missing"      # Docusaurus' own theme.* labels: "skip", "missing" (default) or "all"; see above
# archive_missing = true # push archives keys that left your files; see "When keys leave your code"

[locale_map]
# Docusaurus locale dir name -> Taia language code, only where they differ.
"pt-BR" = "pt"
```

You can put `api_key` in this file too, and the CLI will use it, but it will also print a
warning every time it does. An API key belongs in a CI variable, not in a file that gets
committed, so keep it out of this file and use `TAIA_API_KEY` in CI instead.

## The four commands

### `taia-strings push`

Reads your source-locale JSON files and sends every key to Taia, upserting by key. Chunks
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
writes them into the matching files under `i18n/<locale>/`, preserving `description` and
any other field already on each entry. A key that names a file outside that folder, or one of
the files this tool does not read, is ignored with a warning, never written.

```
taia-strings pull --locale sl --locale de
```

By default it asks for `status=approved`: only strings that have actually cleared review. On
the real server, the only reachable route to `approved` is a reviewer explicitly approving a
string; pushing a string or having it translated only ever leaves it `draft`. So on a fresh
project, plain `pull` legitimately returns nothing at all until someone has approved a string.
That's expected: don't read an empty result as a broken CLI.

**What is waiting for approval.** After the locale lines, `pull` makes one read-only call
for the whole run (`GET .../summary`) and adds two counts to each locale it reports:

```
de: written=0 reported_removed=0 not_ready=0 awaiting_approval=55 untranslated=0
note: 55 string(s) are translated but not approved yet (de 55). Approve them in Taia; a plain pull writes only approved strings.
```

- `awaiting_approval` is the strings that are translated but not approved yet (draft plus
  in review). `untranslated` is the strings with no translation at all.
- With `--json` both fields are present on every locale that did not error: integers, or
  `null` when they could not be read. In text output they are appended to the locale line only when known.
- The `note:` line (stdout, text output only) appears when at least one locale has strings
  waiting, and names those locales in the order you gave them.
- `--dry-run` and `--preview` report the counts too: it is a read.
- Reading the counts never changes what `pull` writes or its exit code. If the call fails
  (network, an HTTP error, an older server without the route, an unexpected answer), the
  counts are `null` and text output prints one line on stderr: `note: could not read approval
  counts from Taia (<reason>)`. `--json` prints no such line.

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

### `taia-strings translate`

Asks Taia to machine-translate every string that has no translation yet. This is the step
between push and pull, and it spends credits.

```
taia-strings translate
taia-strings translate --locale sl --locale de
```

With `--locale` (or `locales` in your TOML) it translates only those, one request per
language so each call stays well under the proxy's five minute limit; if a call times out
the server may still be working, so wait a few minutes before running it again; Docusaurus locale
names go through `locale_map` the same way push and pull do. With neither, it translates
every language the project has. (That is one request for all of them and can outlast the proxy's five minute
limit on a big project, so the CLI warns; name your locales.) `--engine` picks the translation engine; leave it out for
the server's default.

It prints one line per language with the number of strings translated, then the credits
charged and refunded, then anything that did not work:

```
de: translated 12
sl: translated 12
credits: 240 charged, 0 refunded
translation_version=7
```

- **Failed** languages (the engine errored, or you ran out of credits) are listed with the
  reason. Nothing was stored and nothing was charged for them, so running `translate` again
  is safe. The command exits `2` if any language failed, even when others succeeded.
- **Unusable** strings (the engine sent back an empty answer) are listed too, refunded and
  still untranslated. That is a warning, not a failure: run `translate` again for them.

The new translations are drafts. Someone still has to approve them in the Taia editor before
`pull` will write them. `--json` prints the server's answer as one JSON object. The language
codes printed are the ones Taia uses, so with a `locale_map` you see the mapped code (`de-DE`, not
`de`).

The full loop in CI is just `taia-strings push && taia-strings translate`.

### `taia-strings status`

Shows the stored cursor for each locale and whether the next pull would be a full export or
a delta. The cursor part is local: it needs no network.

```
taia-strings status
```

When an API key is available (`--api-key` or `TAIA_API_KEY`), `status` also makes one
read-only call for the approval counts and adds them to each locale, the same two numbers
`pull` reports:

```
project 123
  de (de-DE): delta since 41, awaiting approval 55, untranslated 0
note: 55 string(s) are translated but not approved yet (de 55). Approve them in Taia; a plain pull writes only approved strings.
```

With `--json` each locale carries `awaiting_approval` and `untranslated`: integers, or `null`
when unknown (no key, the call failed, or the server has no entry for that language). A
failed call prints one `note: could not read approval counts from Taia (<reason>)` line on
stderr in text mode and never changes the exit code.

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
variables. A deploy token also needs its username in `TAIA_STRINGS_INSTALL_USER`. On
gitlab.com Free the push token has to be a personal access token with `write_repository` and
`api`: Free can't create project access tokens, and deploy tokens can't push or carry `api`. Full
detail is in the comment at the top of the file.

Set up **two** schedules: a frequent one for the ordinary delta pull, and a separate weekly
one that adds `--full` to the same job. **Be precise about what that weekly run buys you**: it
re-downloads everything and repairs a cursor that's gone bad. It does **not** remove a key
that was deleted in Taia -- see "Deleting a key that was deleted in Taia is not supported yet"
above. Schedule it for the corrupt-cursor recovery, not because it's secretly a cleanup pass.

### On GitHub Actions

`action.yml` at the root of this repo is a GitHub Action that installs the CLI and runs `push` or
`pull`, and `ci/taia-strings-pull.github-workflow.yml` is an example workflow built on it: on a
schedule (and on demand from the Actions tab) it pulls approved translations and, if anything
changed, pushes a branch and opens a pull request.

This repo isn't on GitHub yet, so `uses: taia-team/taia-strings@...` won't resolve. Copy
`action.yml` into your repo as `.github/actions/taia-strings/action.yml` and the workflow as
`.github/workflows/taia-strings-pull.yml`; the workflow already points at the local copy.

```yaml
- uses: actions/checkout@v4
- id: taia
  uses: ./.github/actions/taia-strings
  with:
    command: pull            # or push
    api-key: ${{ secrets.TAIA_API_KEY }}
    project-id: ${{ secrets.TAIA_PROJECT_ID }}
    install-token: ${{ secrets.TAIA_STRINGS_INSTALL_TOKEN }}
    # config-path: site      # the directory holding taia-strings.toml
    # args: --full           # extra arguments, e.g. for a weekly full pull
```

Its outputs are `written` (strings written by `pull`, summed over locales), `pushed` (strings
created or updated by `push`) and `report` (the path of the `--json` report). A missing or wrong
API key fails the step with the CLI's own message and exit code. The workflow opens a pull
request only when something other than the `.taia-strings/` cursor changed: a run that moved
nothing but the cursor ends with "Nothing changed.". Until you merge or close that pull request,
each scheduled run opens another one with the same changes, because the cursor on your default
branch hasn't moved yet.

It needs the repository setting "Allow GitHub Actions to create and approve pull requests"
(Settings > Actions > General). A pull request opened with the built-in `GITHUB_TOKEN` doesn't
start your other workflows; the comment at the top of the workflow file says what to use if your
checks must run on it. The same two schedules apply as on GitLab: add a weekly run with
`args: --full`.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Ok. |
| `1` | A usage or configuration mistake: a missing flag, a bad `--chunk-size`, no locales to pull, a malformed local translation file. Fix the invocation or the file, don't retry as-is. |
| `2` | `push --archive-missing` refused to archive more than half of the project (the safety cap): not worth retrying, check `--dir` and `--source-locale` or pass `--force-archive`. Otherwise: the Taia API refused a request, a network call failed, or (for `pull`) at least one locale failed for any reason, or (for `translate`) at least one language failed. Worth retrying; check the per-locale report for which one and why. The exception is `translate` after a timeout or a gateway error: the server may still be working, so wait a few minutes before running it again, and a language reported `already_running`: another translate holds it, so wait for that one to finish. |
| `3` | `push` succeeded, but the server skipped one or more entries (see the printed reasons). Pass `--allow-skipped` if that's expected. Also `pull` in the `markdown-pages` format with `--complete-locales-only`, when at least one locale was held back because some of its pages are incomplete. |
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

**Gitignore the temp files.** Both the state file and every locale's JSON files are written
atomically (a temp file, then an atomic rename), so under normal operation the temp file never
lands on disk long enough to matter. If the process is killed between the write and the
rename, though, one can be left behind, which would keep your tree permanently dirty. Add both
of these to your `.gitignore`:

```
.taia-strings/.*.tmp
i18n/**/.*.json.tmp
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

## License

MIT. See [LICENSE](LICENSE).
