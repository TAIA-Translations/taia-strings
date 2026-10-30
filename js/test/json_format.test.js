// The generic `json` format (taia-ops#455): nested and flat files, one file or a folder of
// namespaces per locale, against the shared fixtures in fixtures/json/ (port of
// tests/test_json_format.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { ConfigError } from '../src/errors.js';
import { getFormat } from '../src/formats/index.js';
import { joinKey, splitFlatKey, validatePattern } from '../src/formats/json_files.js';
import { FIXTURES, PROJECT_ID, assert, copyFixture, readJson, runCli, scene, tmpDir } from './helpers.js';

const expected = (name) => readJson(path.join(FIXTURES, 'json', name, 'expected-keys.json'));
const fixture = (t, name) => copyFixture(t, `json/${name}`);
const serverKeys = (fake) => [...fake.state.projects.get(PROJECT_ID).segments.keys()].sort();
const sortedExpected = (name) => expected(name).map(([k]) => k).sort();

/** The standard scene, pointed at a json fixture copy instead of the docusaurus tree. */
async function jsonScene(t, name) {
  const s = await scene(t);
  const root = fixture(t, name);
  const env = { ...s.env, TAIA_STRINGS_DIR: root };
  return { ...s, root, env, run: (argv, over = {}, opts = {}) => runCli(argv, { ...env, ...over }, opts) };
}

for (const parts of [['nav', 'home'], ['v1.2'], ['a\\b', 'c.d'], ['trailing\\'], ['', 'x'], ['a', '']]) {
  test(`flat keys round-trip through the escape: ${JSON.stringify(parts)}`, () => {
    assert.deepEqual(splitFlatKey(joinKey(parts)), parts);
  });
}

test('a literal dot cannot collide with nesting', () => {
  assert.notEqual(joinKey(['a', 'b']), joinKey(['a.b']));
});

for (const [name, pattern] of [['nested', '{locale}.json'], ['flat', '{locale}.json'], ['namespaces', '{locale}/*.json']]) {
  test(`scan of ${name} matches the shared expected keys`, (t) => {
    const root = fixture(t, name);
    const entries = getFormat('json', pattern, 'en').scanSource(root, 'en').entries;
    assert.deepEqual(entries.map((e) => [e.key, e.sourceText]), expected(name));
  });
}

test('push reports non-text values and sends only text', async (t) => {
  const { fake, run } = await jsonScene(t, 'nested');
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push', '--format', 'json', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('left 5 value(s) alone'));
  for (const key of ['editor.shortcuts', 'editor.maxSegments', 'editor.beta', 'editor.deprecated', 'editor.empty']) {
    assert.ok(result.stderr.includes(key), key);
  }
  assert.deepEqual(serverKeys(fake), sortedExpected('nested'));
});

test('push with no source file names the pattern', async (t) => {
  const { run } = await scene(t);
  const result = await run(['push', '--format', 'json', '--path', 'locales/{locale}.json']);
  assert.notEqual(result.exitCode, 0);
  assert.ok(result.stderr.includes('locales/en.json'));
});

test('format and path come from the TOML', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'namespaces');
  const cwd = tmpDir(t);
  fs.writeFileSync(path.join(cwd, 'taia-strings.toml'), 'format = "json"\npath = "{locale}/*.json"\n');
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push', '--json'], {}, { cwd });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(serverKeys(fake), sortedExpected('namespaces'));
  assert.ok(root);
});

test('pull rebuilds nesting in source order and keeps non-text values', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'nested');
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'json'])).exitCode, 0);
  fs.writeFileSync(
    path.join(root, 'de.json'),
    `${JSON.stringify({ editor: { shortcuts: ['Strg+Enter'], maxSegments: 500 }, mine: 'Nur lokal' }, null, 2)}\n`,
  );
  for (const [key, text] of [
    ['nav.account.logOut', 'Abmelden'],
    ['nav.home', 'Start'],
    ['v1\\.2', 'Version 1.2 ist da'],
    ['path\\\\to', 'Rückstrich'],
    ['cart.items_other', '{{count}} Artikel'],
    ['editor.approve', 'Freigeben'],
  ]) fake.setTranslation(PROJECT_ID, key, 'de', text);

  const result = await run(['pull', '--format', 'json', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  const text = fs.readFileSync(path.join(root, 'de.json'), 'utf-8');
  const de = JSON.parse(text);
  assert.deepEqual(de, {
    editor: { approve: 'Freigeben', shortcuts: ['Strg+Enter'], maxSegments: 500 },
    mine: 'Nur lokal',
    nav: { home: 'Start', account: { logOut: 'Abmelden' } },
    'v1.2': 'Version 1.2 ist da',
    'path\\to': 'Rückstrich',
    cart: { items_other: '{{count}} Artikel' },
  });
  // keys already in the file keep their order; each new key goes after the nearest key
  // that precedes it in the source (nav has none, so it leads)
  assert.deepEqual(Object.keys(de), ['nav', 'v1.2', 'path\\to', 'cart', 'editor', 'mine']);
  assert.deepEqual(Object.keys(de.editor), ['approve', 'shortcuts', 'maxSegments']);
  assert.deepEqual(Object.keys(de.nav), ['home', 'account']);
  assert.ok(text.startsWith('{\n  "nav"') && text.endsWith('}\n'));
  assert.ok(!text.includes('\\u'));
});

test('pull never overwrites a non-text value or goes through one', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'nested');
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'json'])).exitCode, 0);
  const original = '{\n  "nav": ["kept"],\n  "editor": {"approve": 1}\n}\n';
  fs.writeFileSync(path.join(root, 'de.json'), original);
  fake.setTranslation(PROJECT_ID, 'nav.home', 'de', 'Start');
  fake.setTranslation(PROJECT_ID, 'editor.approve', 'de', 'Freigeben');
  const result = await run(['pull', '--format', 'json', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('left 2 key(s) unwritten'));
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), original);
});

test('pull keeps a namespace key the server does not know and creates new namespaces', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'namespaces');
  const args = ['--format', 'json', '--path', '{locale}/*.json'];
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', ...args])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'common#nav.docs', 'de', 'Doku');
  fake.setTranslation(PROJECT_ID, 'auth#error.wrongPassword', 'de', 'Falsches Passwort.');
  const result = await run(['pull', ...args, '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(readJson(path.join(root, 'de', 'common.json')), {
    title: 'Übersetze alles',
    nav: { docs: 'Doku' },
    legacy: { banner: 'Nur in der deutschen Datei' },
  });
  assert.deepEqual(readJson(path.join(root, 'de', 'auth.json')), { error: { wrongPassword: 'Falsches Passwort.' } });
});

test('pull refuses a server key that names a file outside the pattern', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'namespaces');
  const args = ['--format', 'json', '--path', '{locale}/*.json'];
  fake.addJob(PROJECT_ID, 'de');
  for (const key of ['../evil#x', 'a/b#x', '.hidden#x', 'nohash', '#x']) fake.setTranslation(PROJECT_ID, key, 'de', 'boom');
  const result = await run(['pull', ...args, '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('ignored 5 key(s)'));
  assert.deepEqual(fs.readdirSync(path.join(root, 'de')).sort(), ['common.json']);
  assert.ok(!fs.existsSync(path.join(root, 'evil.json')));
});

test('a round trip leaves an untranslated file byte-identical', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'nested');
  fake.addJob(PROJECT_ID, 'en-x');
  assert.equal((await run(['push', '--format', 'json'])).exitCode, 0);
  // compact arrays and odd spacing that a re-serialiser would lay out differently
  const source = fs.readFileSync(path.join(root, 'en.json'), 'utf-8').replace(
    '[\n      "Ctrl+Enter",\n      "Ctrl+S"\n    ]',
    '["Ctrl+Enter", "Ctrl+S"]',
  );
  fs.writeFileSync(path.join(root, 'en-x.json'), source);
  for (const [key, text] of expected('nested')) fake.setTranslation(PROJECT_ID, key, 'en-x', text);
  const result = await run(['pull', '--format', 'json', '--locale', 'en-x', '--full']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(fs.readFileSync(path.join(root, 'en-x.json'), 'utf-8'), source);
  assert.ok(fs.readFileSync(path.join(root, 'en.json')).equals(fs.readFileSync(path.join(FIXTURES, 'json', 'nested', 'en.json'))));
});

/** Push the flat fixture, put `target` in de.json, set one approved translation, pull. */
async function pullOne(t, target, key, text) {
  const { fake, run, root } = await jsonScene(t, 'flat');
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'json'])).exitCode, 0);
  fs.writeFileSync(path.join(root, 'de.json'), Buffer.from(target, 'utf-8'));
  fake.setTranslation(PROJECT_ID, key, 'de', text);
  return { root, result: await run(['pull', '--format', 'json', '--locale', 'de']) };
}

test('pull keeps a four-space indent and no trailing newline', async (t) => {
  const { root, result } = await pullOne(t, '{\n    "nav.home": "Start"\n}', 'nav\\.pricing', 'Preise');
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), '{\n    "nav.home": "Start",\n    "nav.pricing": "Preise"\n}');
});

test('pull keeps a tab indent', async (t) => {
  const { root } = await pullOne(t, '{\n\t"nav.home": "Start"\n}\n', 'nav\\.pricing', 'Preise');
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), '{\n\t"nav.home": "Start",\n\t"nav.pricing": "Preise"\n}\n');
});

test('a rewrite keeps every number exactly as written', async (t) => {
  const original = '{\n  "nav.home": "Start",\n  "n": [1e400, 1e3, -0, 1.10, 12345678901234567890.5, 7],\n  "x": NaN\n}\n';
  const { root, result } = await pullOne(t, original, 'nav\\.home', 'Startseite');
  assert.equal(result.exitCode, 0, result.stderr);
  const out = fs.readFileSync(path.join(root, 'de.json'), 'utf-8');
  assert.ok(out.includes('"nav.home": "Startseite"'));
  for (const raw of ['1e400', '1e3', '-0', '1.10', '12345678901234567890.5', 'NaN']) assert.ok(out.includes(raw), raw);
  assert.ok(!out.includes('Infinity') && !out.includes('1000.0'));
});

test('a number is never overwritten by a translation', async (t) => {
  const original = '{\n  "nav.home": 5\n}\n';
  const { root, result } = await pullOne(t, original, 'nav\\.home', 'Start');
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), original);
});

test('a rewrite keeps CRLF line endings', async (t) => {
  const { root, result } = await pullOne(t, '{\r\n  "nav.home": "Start"\r\n}\r\n', 'nav\\.pricing', 'Preise');
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(fs.readFileSync(path.join(root, 'de.json')).equals(Buffer.from('{\r\n  "nav.home": "Start",\r\n  "nav.pricing": "Preise"\r\n}\r\n')));
});

test('a file with a duplicate key is left alone and the locale fails', async (t) => {
  const original = '{\n  "nav.home": "A",\n  "nav.home": "B"\n}\n';
  const { root, result } = await pullOne(t, original, 'nav\\.pricing', 'Preise');
  assert.notEqual(result.exitCode, 0);
  assert.ok((result.stdout + result.stderr).includes('appears twice'));
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), original);
});

test('a BOM survives a rewrite', async (t) => {
  const { root, result } = await pullOne(t, '\ufeff{\n  "nav.home": "Start"\n}\n', 'nav\\.pricing', 'Preise');
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), '\ufeff{\n  "nav.home": "Start",\n  "nav.pricing": "Preise"\n}\n');
});

test('non-ASCII and escaped characters are written as UTF-8, other escapes preserved', async (t) => {
  const { root, result } = await pullOne(t, '{\n  "nav.home": "Gr\\u00fc\\u00dfe \\"q\\" \\/",\n  "tab": "a\\tb"\n}\n', 'nav\\.pricing', 'Preise 😀 \u007f \u2028');
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(
    fs.readFileSync(path.join(root, 'de.json'), 'utf-8'),
    '{\n  "nav.home": "Grüße \\"q\\" /",\n  "nav.pricing": "Preise 😀 \u007f \u2028",\n  "tab": "a\\tb"\n}\n',
  );
});

test('integer-like keys keep their file order (a JS object would reorder them)', async (t) => {
  const { root, result } = await pullOne(t, '{\n  "b": "x",\n  "2": "two",\n  "1": "one"\n}\n', 'nav\\.pricing', 'Preise');
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(fs.readFileSync(path.join(root, 'de.json'), 'utf-8'), '{\n  "nav.pricing": "Preise",\n  "b": "x",\n  "2": "two",\n  "1": "one"\n}\n');
});

test('nothing is created when every translation is unusable', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'nested');
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'json'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'editor.maxSegments', 'de', 'x');
  fs.writeFileSync(path.join(root, 'de.json'), '{\n  "editor": {"maxSegments": 500}\n}\n');
  assert.equal((await run(['pull', '--format', 'json', '--locale', 'de'])).exitCode, 0);
  fake.addJob(PROJECT_ID, 'fr');
  fake.setTranslation(PROJECT_ID, 'nav.home', 'fr', '');
  fake.setTranslation(PROJECT_ID, 'a..b', 'fr', 'x');
  const result = await run(['pull', '--format', 'json', '--locale', 'fr']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('left 2 key(s) unwritten'));
  assert.ok(!fs.existsSync(path.join(root, 'fr.json')));
});

for (const locale of ['../escaped', 'a/b', 'd*', '{locale}', '..']) {
  test(`a locale that is not a plain name is refused: ${locale}`, async (t) => {
    const { fake, run, root } = await jsonScene(t, 'namespaces');
    fake.addJob(PROJECT_ID, locale);
    fake.setTranslation(PROJECT_ID, 'common#title', locale, 'boom');
    const list = () => fs.readdirSync(path.dirname(root), { recursive: true }).sort();
    const before = list();
    const result = await run(['pull', '--format', 'json', '--path', '{locale}/*.json', '--locale', locale]);
    assert.notEqual(result.exitCode, 0);
    assert.deepEqual(list(), before);
  });
}

test('a server namespace with control or Windows characters is refused', async (t) => {
  const { fake, run, root } = await jsonScene(t, 'namespaces');
  fake.addJob(PROJECT_ID, 'de');
  for (const key of ['a\u0000b#k', 'a?b#k', 'a<b#k', 'a\tb#k']) fake.setTranslation(PROJECT_ID, key, 'de', 'boom');
  fake.setTranslation(PROJECT_ID, 'common#nav.home', 'de', 'Start');
  const result = await run(['pull', '--format', 'json', '--path', '{locale}/*.json', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('ignored 4 key(s)'));
  assert.deepEqual(fs.readdirSync(path.join(root, 'de')).sort(), ['common.json']);
});

test('an empty path is an error, not the default', async (t) => {
  const { run } = await jsonScene(t, 'nested');
  const result = await run(['push', '--format', 'json', '--path', '']);
  assert.notEqual(result.exitCode, 0);
  assert.ok(result.stderr.includes('path must be'));
});

test('a --path flag beats the TOML path', async (t) => {
  const { fake, run } = await jsonScene(t, 'nested');
  const cwd = tmpDir(t);
  fs.writeFileSync(path.join(cwd, 'taia-strings.toml'), 'format = "json"\npath = "nowhere/{locale}.json"\n');
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push', '--path', '{locale}.json'], {}, { cwd });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(serverKeys(fake), sortedExpected('nested'));
});

test('an empty key at any level is left alone on push', (t) => {
  const dir = tmpDir(t);
  fs.writeFileSync(path.join(dir, 'en.json'), '{"a": {"": "x"}, "": "y", "b": "z"}');
  const entries = getFormat('json', null, 'en').scanSource(dir, 'en').entries;
  assert.deepEqual(entries.map((e) => e.key), ['b']);
});

test('a duplicate key in a source file: the last value wins, in the first position', (t) => {
  const dir = tmpDir(t);
  fs.writeFileSync(path.join(dir, 'en.json'), '{"a": "1", "b": "2", "a": "3"}');
  const entries = getFormat('json', null, 'en').scanSource(dir, 'en').entries;
  assert.deepEqual(entries.map((e) => [e.key, e.sourceText]), [['a', '3'], ['b', '2']]);
});

for (const pattern of ['en.json', '/abs/{locale}.json', '../{locale}.json', '{locale}.yaml', '{locale}/*/*.json', '*/{locale}.json', 'a\\{locale}.json', '']) {
  test(`a bad path pattern is refused: ${JSON.stringify(pattern)}`, () => {
    assert.throws(() => validatePattern(pattern), ConfigError);
  });
}

test('path with the docusaurus format is an error', () => {
  assert.throws(() => getFormat('docusaurus-code-json', '{locale}.json'), /only used by formats 'json' and 'po'/);
});

test('an unknown format lists the known ones', () => {
  assert.throws(() => getFormat('yaml'), /Unknown format 'yaml'; known formats: docusaurus-code-json, json, po, android, ios-strings, xcstrings/);
});

for (const name of ['po', 'android', 'ios-strings', 'xcstrings']) {
  test(`format ${name} is refused as not supported by the JavaScript CLI yet`, () => {
    assert.throws(() => getFormat(name, null), /not supported by the JavaScript CLI yet; use the Python CLI/);
  });
}

test('source_path is only for po', () => {
  assert.throws(() => getFormat('json', null, 'en', 'x.pot'), /source_path is only used by format 'po', not 'json'/);
});
