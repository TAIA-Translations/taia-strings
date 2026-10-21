# Generic JSON fixtures (format = "json", taia-ops#455)

Shared by the Python CLI's tests and, later, the npm port. Each case has an `en` source and
an `expected-keys.json`: the `[server key, source text]` pairs push must send, in order.
Values that are not text (arrays, numbers, `true`/`false`/`null`, empty objects) are not in
it: push leaves them alone and pull never touches them.

- `nested/`: one file per locale (`path = "{locale}.json"`), nested objects, a key with a
  literal dot (`v1.2`, sent as `v1\.2`), a key with a backslash, i18next plural suffixes,
  non-text values.
- `flat/`: one flat file (i18next `keySeparator: false`), every dot escaped.
- `namespaces/`: a folder per locale (`path = "{locale}/*.json"`), keys sent as
  `<file name without .json>#<key>`. `de/common.json` already holds a key the source does not
  have (`legacy.banner`), which pull must keep.
