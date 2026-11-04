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

Supported today: `push`, `pull` and `status` for the `docusaurus-code-json`, `json`, `po`,
`android` and `ios-strings` formats (`po` and `android` with plurals). The other format
(`xcstrings`) and `translate` are the Python CLI for now; this one tells you so and exits `1`.
`--include-stale` (it only matters for `xcstrings`) is accepted so one command line works with both.

Behind an HTTP proxy, use the Python CLI for now: Node's `fetch` does not read `HTTPS_PROXY`,
`HTTP_PROXY` or `NO_PROXY`.

Configuration, formats, exit codes and everything else are documented in the
main README of the repository; that text applies to both CLIs.
