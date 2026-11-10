# taia-strings (JavaScript CLI)

Push i18n source strings to Taia, translate them there, pull the approved translations back
into your repo. This is the Node port of the Python `taia-strings` CLI: same commands, same
flags, same output, same files, same `.taia-strings/state.json`.

```
npm install -g taia-strings
taia-strings push
taia-strings pull --locale de --locale sl
npx taia-strings status --locale de
```

Needs Node 20 or newer. No dependencies.

Supported today: `push`, `pull`, `translate` and `status`. `push` and `pull` work with the `docusaurus-code-json`, `json`, `po`,
`android`, `ios-strings` and `xcstrings` formats (`po`, `android` and `xcstrings` with plurals).
`translate` is the same as in the Python CLI: one request per language, a report of what was
translated and what it cost, and exit `2` if any language failed.
`--include-stale` only matters for `xcstrings`; for the other formats it is accepted and ignored,
so one command line works with every format.

Behind an HTTP proxy, use the Python CLI for now: Node's `fetch` does not read `HTTPS_PROXY`,
`HTTP_PROXY` or `NO_PROXY`.

Configuration, formats, exit codes and everything else are documented in the
main README of the repository; that text applies to both CLIs.
