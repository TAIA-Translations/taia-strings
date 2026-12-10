# taia-strings (JavaScript CLI)

The Node build of the `taia-strings` command: the same commands, flags, output and files as
the Python package, so the two can be used on the same project.

```
npm install -g taia-strings
taia-strings push
taia-strings pull --locale de --locale sl
npx taia-strings status --locale de
```

Needs Node 20 or newer. No dependencies.

It supports `push`, `pull`, `translate` and `status`, and all seven formats: `docusaurus-code-json`,
`json`, `po`, `android`, `ios-strings`, `xcstrings` and `markdown-pages`.

Behind an HTTP proxy, use the Python CLI for now: Node's `fetch` does not read `HTTPS_PROXY`,
`HTTP_PROXY` or `NO_PROXY`.

Configuration, formats, exit codes and everything else are in the main
[README](../README.md); it applies to both CLIs.
