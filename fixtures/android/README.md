# Android strings.xml fixtures (format = "android", taia-ops#582)

`path = "app/src/main/res/values{qualifier}/strings.xml"` (the default), source locale `en`.

- `values/strings.xml` is the source. It covers: an attached comment (and two comments in a
  row), the `tools:` namespace and a `tools:ignore` attribute, `translatable="false"`, a
  resource reference (`@string/app_name`), two `<plurals>` (`cart_items`, `trip_days`, pushed as
  one key each with a form per quantity), `<string-array>`, other resources
  (`<integer>`, `<color>`), `xliff:g` placeholders, inline `<b>` `<i>` `<u>`, CDATA with
  HTML, entities, every escape (`\n` `\t` `\"` `\\` `\@` `\?` `\uXXXX`), an escaped
  apostrophe, a quoted run that keeps its spaces, a multi-line string, and `formatted="false"`.
- `values-de/strings.xml` is a partly translated target with odd but valid formatting: two-space
  indentation, a header comment, a different attribute order, a space inside the end tag
  (`</string >`), a key the source lacks (`only_german`). It lacks `empty_state`, `markup` and
  more, which pull inserts after their nearest preceding source key.
- `values-sl/strings.xml` and `values-pl/strings.xml` (taia-ops#593) are small plural targets:
  `cart_items` with Slovenian's one/two/few/other and Polish's one/few/many/other (the Polish one
  has a `tools:ignore` attribute that pull must keep). `values-de` has `cart_items` with
  one/other and lacks `trip_days`, which pull inserts after it.
