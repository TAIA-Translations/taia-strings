# Xcode String Catalog fixtures (format = "xcstrings", taia-ops#595)

`path = "Localizable.xcstrings"` (the default), source language `en`. Both catalogs are in
Xcode's own layout (2-space indent, `"key" : value`, trailing newline), so loading and writing
them back must give the same bytes.

- `Localizable.xcstrings`: keys that are their own text with no `en` localization; a key with an
  `en` override (`open_docs`); comments; `shouldTranslate: false`; a stale key; a plural
  (`%lld items`) with `en` and `de` forms; a device variation; a `%#@files@` substitution; an
  existing `ja` localization (a locale Taia doesn't pull); the empty-object key (`""`);
  non-ASCII text; and `\/` for `/`, as Xcode writes it.
- `InfoPlist.xcstrings`: a small catalog with no `/` and no other locale.
