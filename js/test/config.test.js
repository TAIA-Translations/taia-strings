// Config precedence: flag > env var > taia-strings.toml > default (port of
// tests/test_config.py), and the TOML reader.

import test from 'node:test';

import { resolveConfig } from '../src/config.js';
import { ConfigError } from '../src/errors.js';
import { setSinks } from '../src/io.js';
import { parseToml } from '../src/toml.js';
import { assert, cwdWithToml } from './helpers.js';

const args = (over = {}) => ({ apiKey: null, project: null, baseUrl: null, dir: null, sourceLocale: null, locale: null, ...over });

/** resolveConfig in a cwd that holds `toml`; returns [config, stderr]. */
function resolve(t, toml, a, env = {}) {
  const cwd = cwdWithToml(t, toml);
  const before = process.cwd();
  let err = '';
  const restore = setSinks(() => {}, (s) => {
    err += s;
  });
  process.chdir(cwd);
  try {
    return [resolveConfig(a, env), err];
  } finally {
    process.chdir(before);
    restore();
  }
}
const cfg = (t, toml, a, env) => resolve(t, toml, a, env)[0];
const message = (t, toml, a, env) => {
  try {
    resolve(t, toml, a, env);
  } catch (e) {
    assert.ok(e instanceof ConfigError, e.stack);
    return e.message;
  }
  assert.fail('expected a ConfigError');
};

test('base_url precedence: flag beats env beats toml beats default', (t) => {
  const toml = 'project_id = "toml-project"\nbase_url = "https://from-toml.example"\n';
  assert.equal(cfg(t, toml, args({ apiKey: 'k', project: 'p' })).baseUrl, 'https://from-toml.example');
  assert.equal(cfg(t, toml, args({ apiKey: 'k', project: 'p' }), { TAIA_BASE_URL: 'https://from-env.example' }).baseUrl, 'https://from-env.example');
  assert.equal(
    cfg(t, toml, args({ apiKey: 'k', project: 'p', baseUrl: 'https://from-flag.example' }), { TAIA_BASE_URL: 'https://from-env.example' }).baseUrl,
    'https://from-flag.example',
  );
  assert.equal(cfg(t, null, args({ apiKey: 'k', project: 'p' })).baseUrl, 'https://api.taia.io');
});

test('project_id precedence', (t) => {
  const toml = 'project_id = "toml-project"\n';
  assert.equal(cfg(t, toml, args({ apiKey: 'k' })).projectId, 'toml-project');
  assert.equal(cfg(t, toml, args({ apiKey: 'k' }), { TAIA_PROJECT_ID: 'env-project' }).projectId, 'env-project');
  assert.equal(cfg(t, toml, args({ apiKey: 'k', project: 'flag-project' }), { TAIA_PROJECT_ID: 'env-project' }).projectId, 'flag-project');
});

test('api_key precedence', (t) => {
  const toml = 'project_id = "p"\napi_key = "toml-key"\n';
  assert.equal(cfg(t, toml, args()).apiKey, 'toml-key');
  assert.equal(cfg(t, toml, args(), { TAIA_API_KEY: 'env-key' }).apiKey, 'env-key');
  assert.equal(cfg(t, toml, args({ apiKey: 'flag-key' }), { TAIA_API_KEY: 'env-key' }).apiKey, 'flag-key');
});

test('a missing API key names the flag and the env var', (t) => {
  assert.equal(message(t, null, args({ project: 'p' })), 'Missing API key: pass --api-key or set TAIA_API_KEY');
});

test('a missing project id names the flag and the env var', (t) => {
  assert.equal(message(t, null, args({ apiKey: 'k' })), 'Missing project id: pass --project or set TAIA_PROJECT_ID');
});

test('an api_key in the TOML warns, but not when a flag overrides it', (t) => {
  const toml = 'project_id = "p"\napi_key = "toml-key"\n';
  assert.equal(resolve(t, toml, args())[1], 'warning: api_key found in taia-strings.toml; put it in a CI variable, not in git\n');
  assert.equal(resolve(t, toml, args({ apiKey: 'flag-key' }))[1], '');
});

test('locales and locale_map come from the TOML', (t) => {
  const c = cfg(t, 'project_id = "p"\nlocales = ["sl", "de"]\n[locale_map]\n"pt-BR" = "pt"\n', args({ apiKey: 'k' }));
  assert.deepEqual(c.locales, ['sl', 'de']);
  assert.deepEqual([...c.localeMap], [['pt-BR', 'pt']]);
});

test('the --locale flag overrides the TOML locales', (t) => {
  assert.deepEqual(cfg(t, 'project_id = "p"\nlocales = ["sl", "de"]\n', args({ apiKey: 'k', locale: ['fr'] })).locales, ['fr']);
});

test('defaults', (t) => {
  const c = cfg(t, 'project_id = "p"\n', args({ apiKey: 'k' }));
  assert.equal(c.dir, '.');
  assert.equal(c.sourceLocale, 'en');
  assert.equal(c.format, 'docusaurus-code-json');
  assert.equal(c.path, null);
  assert.equal(c.sourcePath, null);
  assert.equal(c.includeTheme, false);
  assert.equal(c.archiveMissing, false);
});

test('type errors in the TOML are named, with Python repr in the message', (t) => {
  const base = 'project_id = "p"\n';
  assert.equal(message(t, `${base}include_theme = "yes"\n`, args({ apiKey: 'k' })), "include_theme in taia-strings.toml must be true or false, got 'yes'");
  assert.equal(message(t, `${base}archive_missing = 1\n`, args({ apiKey: 'k' })), 'archive_missing in taia-strings.toml must be true or false, got 1');
  assert.equal(message(t, `${base}format = 5\n`, args({ apiKey: 'k' })), 'format in taia-strings.toml must be a string, got 5');
  assert.equal(message(t, `${base}path = ["a"]\n`, args({ apiKey: 'k' })), "path in taia-strings.toml must be a string, got ['a']");
  assert.equal(message(t, `${base}source_path = 1.5\n`, args({ apiKey: 'k' })), 'source_path in taia-strings.toml must be a string, got 1.5');
});

test('flags override: --include-theme, --archive-missing, --no-archive-missing', (t) => {
  const base = 'project_id = "p"\narchive_missing = true\n';
  assert.equal(cfg(t, base, args({ apiKey: 'k' })).archiveMissing, true);
  assert.equal(cfg(t, base, args({ apiKey: 'k', noArchiveMissing: true })).archiveMissing, false);
  assert.equal(cfg(t, 'project_id = "p"\n', args({ apiKey: 'k', includeTheme: true })).includeTheme, true);
});

test('the path flag beats the TOML path, an empty flag path is kept', (t) => {
  const toml = 'project_id = "p"\npath = "a/{locale}.json"\n';
  assert.equal(cfg(t, toml, args({ apiKey: 'k' })).path, 'a/{locale}.json');
  assert.equal(cfg(t, toml, args({ apiKey: 'k', path: 'b/{locale}.json' })).path, 'b/{locale}.json');
  assert.equal(cfg(t, toml, args({ apiKey: 'k', path: '' })).path, '');
});

// --- the TOML reader ---------------------------------------------------------------

const toml = (text) => parseToml(text, 'f.toml');
const obj = (m) => (m instanceof Map ? Object.fromEntries([...m].map(([k, v]) => [k, obj(v)])) : Array.isArray(m) ? m.map(obj) : m);

test('toml: the subset a config uses', () => {
  const parsed = obj(
    toml(`# a comment
project_id = "p"   # trailing
base_url = 'https://x.example/'
locales = [
  "sl",   # one
  "de",
]
include_theme = true
n = 42
neg = -7
big = 12_345
pi = 3.14
[locale_map]
"pt-BR" = "pt"
pt-PT = 'pt'
[a.b]
c.d = "e"
inline = { x = 1, y = "z" }
`),
  );
  assert.equal(parsed.project_id, 'p');
  assert.equal(parsed.base_url, 'https://x.example/');
  assert.deepEqual(parsed.locales, ['sl', 'de']);
  assert.equal(parsed.include_theme, true);
  assert.equal(parsed.n, 42);
  assert.equal(parsed.neg, -7);
  assert.equal(parsed.big, 12345);
  assert.deepEqual(parsed.locale_map, { 'pt-BR': 'pt', 'pt-PT': 'pt' });
  assert.deepEqual(parsed.a, { b: { c: { d: 'e' }, inline: { x: 1, y: 'z' } } });
});

test('toml: string escapes and CRLF', () => {
  assert.equal(obj(toml('a = "x\\ty\\u00e9\\U0001F600\\"\\\\"\r\nb = 1\r\n')).a, 'x\tyé😀"\\');
  assert.equal(obj(toml('a = "x"\r\nb = 1\r\n')).b, 1);
});

test('toml: errors name the file and the line', () => {
  for (const [text, line] of [['a = \n', 1], ['\n\nb = "x\n', 3], ['a = 1\na = 2\n', 2], ['a = 1 b = 2\n', 1], ['[t]\n[t]\n', 2], ['a = [1,\n', 2], ['x\n', 1]]) {
    assert.throws(() => toml(text), (e) => e instanceof ConfigError && e.message.startsWith(`f.toml: line ${line}: `), JSON.stringify(text));
  }
});

test('toml: what tomllib accepts but this reader cannot is an error, never a different reading', () => {
  for (const text of [
    'a = """multi\nline"""\n',
    "a = '''multi'''\n",
    'a = 0x1F\n',
    'a = inf\n',
    'a = 1979-05-27\n',
    'a = 07:32:00\n',
    '[[arr]]\nx = 1\n',
  ]) {
    assert.throws(() => toml(text), (e) => e instanceof ConfigError && /not supported by the JavaScript CLI/.test(e.message), JSON.stringify(text));
  }
});

test('toml: things tomllib rejects are rejected here too', () => {
  for (const text of ['a = 01\n', 'a = 1__0\n', 'a = .5\n', 'a = 1.\n', 'a = "x" "y"\n', 'a = {x = 1,}\n', 'a.b = 1\na = 2\n', '[a]\nb = 1\n[a.b]\n', 'a = 1\n[a]\n', 'a = "\\q"\n', 'a = "\u0001"\n', '\ufeffa = 1\n', 'a = tru\n', 'a = TRUE\n', '"a" "b" = 1\n']) {
    assert.throws(() => toml(text), ConfigError, JSON.stringify(text));
  }
});

test('toml: a table header after a dotted key and the reverse are both refused', () => {
  assert.throws(() => toml('a.b = 1\n[a]\n'), ConfigError);
  assert.doesNotThrow(() => toml('[a.b]\nx = 1\n[a]\ny = 2\n'));
});

test('toml: the three layouts tomllib accepts that a stricter reader would refuse', () => {
  assert.deepEqual(obj(toml('[fruit]\napple.color = "red"\n[fruit.apple.texture]\nsmooth = true\n')), {
    fruit: { apple: { color: 'red', texture: { smooth: true } } },
  });
  assert.deepEqual(obj(toml('[a.b.c]\nx = 1\n[a]\nb.d = 1\n')), { a: { b: { c: { x: 1 }, d: 1 } } });
  assert.deepEqual(obj(toml('a.b.c = 1\n[a.x]\ny = 2\n')), { a: { b: { c: 1 }, x: { y: 2 } } });
  assert.deepEqual(obj(toml('a = {b.c = 1, b.d = 2}\n')), { a: { b: { c: 1, d: 2 } } });
});

test('toml: tables that tomllib treats as already declared stay refused', () => {
  for (const text of ['[a.b]\nx = 1\n[a]\nb.y = 2\n', '[a]\nb.c = 1\n[a.b]\n', 'a = {b = 1}\na.c = 2\n', 'a = {b = {c = 1}}\n[a.b]\n', 'a = {b = 1, b = 2}\n']) {
    assert.throws(() => toml(text), ConfigError, JSON.stringify(text));
  }
});
