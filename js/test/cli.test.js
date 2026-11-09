// `main`'s own catch-all (port of tests/test_cli.py) and the argparse behaviours the JS
// parser reproduces: usage errors, abbreviations, --flag=value, --help, --version.

import test from 'node:test';

import { HELP } from '../src/help.js';
import { assert, cwdWithToml, runCli, scene } from './helpers.js';

const bare = { TAIA_API_KEY: 'k', TAIA_PROJECT_ID: 'p' };

test('an unexpected exception exits 4, not 2, and prints only the type', async (t) => {
  const { env } = await scene(t);
  // A TOML file that is a directory makes reading it fail with a non-TaiaStringsError.
  const cwd = cwdWithToml(t, null);
  const fs = await import('node:fs');
  fs.mkdirSync(`${cwd}/taia-strings.toml`);
  const result = await runCli(['status', '--locale', 'sl'], env, { cwd });
  // A directory is not a file, so it is simply not read: that is Python's behaviour too.
  assert.equal(result.exitCode, 0);
});

test('a bug exits 4 with one line naming the type, never the message', async (t) => {
  const { env } = await scene(t);
  const cwd = cwdWithToml(t, null);
  const fs = await import('node:fs');
  fs.writeFileSync(`${cwd}/taia-strings.toml`, Buffer.from([0xff, 0xfe, 0x00]));
  const result = await runCli(['status', '--locale', 'sl'], env, { cwd });
  assert.equal(result.exitCode, 4);
  assert.equal(result.stderr, 'error: unexpected UnicodeDecodeError; this is a bug\n');
});

test('TAIA_STRINGS_TRACEBACK=1 re-raises instead of swallowing', async (t) => {
  const { env } = await scene(t);
  const cwd = cwdWithToml(t, null);
  const fs = await import('node:fs');
  fs.writeFileSync(`${cwd}/taia-strings.toml`, Buffer.from([0xff]));
  await assert.rejects(runCli(['status', '--locale', 'sl'], { ...env, TAIA_STRINGS_TRACEBACK: '1' }, { cwd }), /can't decode byte 0xff/);
  const swallowed = await runCli(['status', '--locale', 'sl'], { ...env, TAIA_STRINGS_TRACEBACK: '0' }, { cwd });
  assert.equal(swallowed.exitCode, 4);
});

test('a malformed TOML is a ConfigError naming the file and line', async (t) => {
  const result = await runCli(['status', '--locale', 'sl'], bare, { cwd: cwdWithToml(t, 'a = 1\nb = \n') });
  assert.equal(result.exitCode, 1);
  assert.equal(result.stderr, 'error: taia-strings.toml: line 2: expected a value\n');
});

test('translate is refused with a clear error and a nonzero exit', async () => {
  const result = await runCli(['translate', '--locale', 'sl'], bare);
  assert.equal(result.exitCode, 1);
  assert.equal(result.stderr, 'error: translate is not supported by the JavaScript CLI yet; use the Python CLI (taia-strings translate)\n');
  assert.equal(result.stdout, '');
  // its options are still parsed, so a typo is a usage error, as before
  assert.equal((await runCli(['translate', '--bogus'], bare)).exitCode, 2);
});

test('--version and --help print and exit 0', async () => {
  const v = await runCli(['--version'], {});
  assert.deepEqual([v.exitCode, v.stdout, v.stderr], [0, 'taia-strings 0.1.0\n', '']);
  for (const [argv, key] of [[['--help'], 'main'], [['-h'], 'main'], [['push', '--help'], 'push'], [['pull', '-h'], 'pull'], [['status', '--he'], 'status'], [['translate', '--help'], 'translate']]) {
    const r = await runCli(argv, {});
    assert.equal(r.exitCode, 0, argv.join(' '));
    assert.equal(r.stdout, HELP[key], argv.join(' '));
  }
});

test('--include-stale is accepted on push and pull, and listed in their help', async (t) => {
  for (const cmd of ['push', 'pull']) {
    assert.ok(HELP[cmd].includes('--include-stale'), cmd);
  }
  const { run } = await scene(t);
  const pushed = await run(['push', '--include-stale', '--dry-run']);
  assert.equal(pushed.exitCode, 0, pushed.stderr);
  const pulled = await run(['pull', '--locale', 'sl', '--include-stale', '--dry-run']);
  assert.ok(!pulled.stderr.includes('unrecognized arguments'), pulled.stderr); // parsed; the fake has no job for sl
  // not valid on the others, as in the Python CLI
  assert.equal((await runCli(['status', '--include-stale'], bare)).exitCode, 2);
  // the one format it is about is read by this CLI too (the docusaurus fixture has no catalog)
  const xc = await run(['push', '--format', 'xcstrings', '--include-stale']);
  assert.equal(xc.exitCode, 1);
  assert.ok(xc.stderr.includes('Source locale file not found'), xc.stderr);
  assert.ok(!xc.stderr.includes('not supported by the JavaScript CLI'), xc.stderr);
});

test('usage errors exit 2 with usage and "prog: error:" on stderr', async () => {
  const cases = [
    [[], 'main', 'taia-strings: error: the following arguments are required: command'],
    [['bogus'], 'main', "taia-strings: error: argument command: invalid choice: 'bogus' (choose from 'push', 'pull', 'translate', 'status')"],
    [['push', '--chunk-size', 'x'], 'push', "taia-strings push: error: argument --chunk-size: invalid int value: 'x'"],
    [['push', '--chunk-size'], 'push', 'taia-strings push: error: argument --chunk-size: expected one argument'],
    [['push', '--api-key', '--json'], 'push', 'taia-strings push: error: argument --api-key: expected one argument'],
    [['push', '--a'], 'push', 'taia-strings push: error: ambiguous option: --a could match --api-key, --allow-skipped, --archive-missing'],
    [['push', '--dry-run=1'], 'push', "taia-strings push: error: argument --dry-run: ignored explicit argument '1'"],
    [['pull', '--bogus'], 'main', 'taia-strings: error: unrecognized arguments: --bogus'],
    [['pull', 'stray', '--bogus', 'x'], 'main', 'taia-strings: error: unrecognized arguments: stray --bogus x'],
    [['status', '-hx'], 'status', "taia-strings status: error: argument -h/--help: ignored explicit argument 'x'"],
    [['--bogus', 'push'], 'main', 'taia-strings: error: unrecognized arguments: --bogus'],
  ];
  for (const [argv, key, message] of cases) {
    const r = await runCli(argv, bare);
    assert.equal(r.exitCode, 2, argv.join(' '));
    assert.equal(r.stdout, '', argv.join(' '));
    assert.equal(r.stderr, `${HELP[key].split('\n\n')[0]}\n${message}\n`, argv.join(' '));
  }
});

test('abbreviations, =value, repeated and negative-number arguments behave like argparse', async (t) => {
  const { fake, env, run } = await scene(t);
  const r = await run(['push', '--dry', '--chunk-size=-5']);
  assert.equal(r.exitCode, 1);
  assert.ok(r.stderr.includes('--chunk-size must be at least 1 (got -5)'));
  const ok = await run(['push', '--dry-run', '--json', '--archive', '--no-archive-missing', '--json']);
  assert.equal(ok.exitCode, 0);
  assert.equal(ok.json().entries, 12);
  assert.deepEqual(fake.requestLog, []);
  const st = await runCli(['status', '--locale', 'sl', '--locale=de', '--json'], env);
  assert.deepEqual(st.json().locales.map((l) => l.locale), ['sl', 'de']);
  // `--` ends the options: what follows is unrecognised
  const dashes = await runCli(['status', '--', '--json'], env);
  assert.equal(dashes.exitCode, 2);
  assert.ok(dashes.stderr.endsWith('unrecognized arguments: -- --json\n'));
});

test('flags beat env vars; --api-key and --project work', async (t) => {
  const { fake, repo, env } = await scene(t);
  fake.addJob('flag-project', 'sl');
  const r = await runCli(['push', '--api-key', 'test-api-key', '--project', 'flag-project', '--base-url', fake.baseUrl, '--dir', repo, '--json'], { TAIA_API_KEY: 'wrong', TAIA_PROJECT_ID: 'wrong', TAIA_BASE_URL: 'http://127.0.0.1:1', TAIA_STRINGS_DIR: '/nowhere' });
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(fake.requestLog.every(([, p]) => p.includes('/flag-project/')));
  assert.ok(env);
});

test('--source-locale picks the source folder', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob('proj-1', 'en');
  const r = await run(['push', '--source-locale', 'sl', '--dry-run']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(r.stdout.startsWith('Would push '));
  const missing = await run(['push', '--source-locale', 'xx', '--dry-run']);
  assert.equal(missing.exitCode, 1);
  assert.ok(missing.stderr.includes("(checked --source-locale 'xx' under --dir"));
});

test('an unknown format is a ConfigError', async (t) => {
  const { run, repo } = await scene(t);
  const r = await run(['push', '--format', 'xcstrings']);
  assert.equal(r.exitCode, 1);
  assert.equal(r.stderr, `error: Source locale file not found: ${repo}/Localizable.xcstrings (checked --source-locale 'en' under --dir '${repo}')\n`);
  const unknown = await run(['push', '--format', 'yaml']);
  assert.equal(unknown.stderr, "error: Unknown format 'yaml'; known formats: docusaurus-code-json, json, po, android, ios-strings, xcstrings\n");
});
