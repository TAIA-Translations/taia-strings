# Gettext PO fixtures (format = "po", taia-ops#456)

Each case has a source and an `expected-keys.json`: the `[server key, source text]` pairs push
must send, in order (a plural entry is `[key, msgid_plural]`; push sends its `one` and `other`
forms). The header and the obsolete `#~` entry are not in it.
`.gitattributes` turns line-ending conversion off here: `crlf/` must stay CRLF on every checkout.

- `basic/` (`path = "{locale}.po"`): `en.po` is the source (msgid is the source text, every
  msgstr empty but one fuzzy). It starts from the AppArmor `test.po` in `filters` and adds:
  two entries with the same msgid and different `msgctxt` (`menu` / `state`, keyed
  `msgctxt` + U+0004 + `msgid`), `#.` translator comments, a multi-line msgid with
  continuation lines and the escapes `\"` `\t` `\\` `\n`, a plural entry, a fuzzy entry and an
  obsolete `#~` entry. `de.po` is an existing target: some entries translated, one fuzzy with
  `#|` previous-msgid lines, the long msgid wrapped at a *different* place than in `en.po`
  (same key, so pull must update it in place), a plural entry with both forms, a key the source
  does not have (`Only German`), its own header comments. It lacks `state` `Open`, `Save` and
  `Cancel`, which pull must insert after their nearest preceding source entry.
- `crlf/`: the `basic/` files with CRLF line endings and a UTF-8 BOM.
- `pot/` (`path = "languages/plugin-{locale}.po"`, `source_path = "languages/plugin.pot"`):
  a WordPress-style POT with `charset=CHARSET`, an empty `Language:`, a `#.` comment, a context
  and a plural. There is no `en` PO and no target file: pull creates the target from the POT.
- `plurals/` (`path = "{locale}.po"`, taia-ops#593): a small source with a plain entry, a plural
  entry and a plural entry with a `msgctxt` and a `#.` comment. Targets: `de.po` (`nplurals=2`,
  one plural translated, one still empty), `sl.po` (`nplurals=4`, an empty plural and the
  cart plural missing, which pull inserts), `pl.po` (`nplurals=3`, a fuzzy plural with `#|`
  lines). The tests also break their `Plural-Forms` headers to check pull refuses.
