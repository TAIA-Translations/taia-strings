# Apple .strings fixtures (format = "ios-strings", taia-ops#594)

`path = "{locale}.lproj/Localizable.strings"` (the default), source locale `en`.

- `en.lproj/Localizable.strings` is the source: a block header comment, `/* */` and `//`
  comments above entries, escapes (`\"` `\n` `\t` `\\`), printf placeholders (`%@`, `%1$@`,
  `%2$lld`, `%3$.2f`, `%%`, `%d`), non-ASCII text, and `\U` escapes including a surrogate pair
  (`\UD83D\UDE00`).
- `de.lproj` is a partly translated target (header, comments, a key the source lacks:
  `only_german`). `sl.lproj` is a smaller one with no comments.
- `fr.lproj/Localizable.strings` is UTF-16LE with a BOM and CRLF line endings, the way Xcode
  exports it. It is a binary file: do not let an editor re-save it.
