// The Xcode String Catalog format (taia-ops#595): lossless loading, Xcode's own layout on
// write, what push reads and leaves alone, byte-stable pulls, plurals, placeholder refusal, and
// the CLI end to end, against the fixtures in fixtures/xcstrings/ (port of
// tests/test_xcstrings_format.py).
//
// The JavaScript fake server has no plural support (a plural key is pushed without `source_text`
// and would be skipped), so the CLI tests here use the fixture without its plural. Plurals are
// tested by handing the format what `pull` hands it; tests/test_cross_impl.py runs the plural
// round trip through both CLIs against the Python fake.

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { ConfigError } from '../src/errors.js';
import { setSinks } from '../src/io.js';
import { KNOWN_FORMATS, getFormat } from '../src/formats/index.js';
import * as xc from '../src/formats/xcstrings.js';
import { FIXTURES, PROJECT_ID, API_KEY, assert, copyFixture, runCli, startFake, tmpDir } from './helpers.js';

const CATALOG = 'Localizable.xcstrings';
const FIXTURE_DIR = path.join(FIXTURES, 'xcstrings');
const FIXTURE_FILES = fs.readdirSync(FIXTURE_DIR).filter((f) => f.endsWith('.xcstrings')).sort();

const fmt = (p = null, source = 'en', stale = false) => getFormat('xcstrings', p, source, null, stale);
const fixtureRoot = (t) => copyFixture(t, 'xcstrings');
const at = (root, rel = CATALOG) => path.join(root, rel);
const write = (root, rel, body) => {
  const file = path.join(root, rel);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, typeof body === 'string' ? Buffer.from(body, 'utf-8') : body);
  return file;
};
const bytes = (file) => fs.readFileSync(file);
const utf8 = (file) => fs.readFileSync(file, 'utf-8');
const data = (root, rel = CATALOG) => JSON.parse(utf8(at(root, rel)).replace(/^\ufeff/, ''));
const loc = (root, key, locale, rel = CATALOG) => data(root, rel).strings[key].localizations?.[locale] ?? null;
const unit = (state, value) => ({ stringUnit: { state, value } });
const entries = (root, locale = 'en') =>
  Object.fromEntries(fmt().scanSource(root, locale).entries.map((e) => [e.key, e]));
const asPlurals = (o) => new Map(Object.entries(o).map(([k, v]) => [k, new Map(Object.entries(v))]));
const pull = (root, translations = {}, { locale = 'de', plurals = {}, approved = true } = {}) =>
  fmt().writeTranslations(root, locale, new Map(Object.entries(translations)), {
    approved,
    plurals: asPlurals(plurals),
  });
const raises = (fn, re) =>
  assert.throws(fn, (e) => {
    assert.ok(e instanceof ConfigError, `not a ConfigError: ${e}`);
    assert.match(e.message, re);
    return true;
  });

/** A catalog in Xcode's layout, built independently of the module under test. */
function catalog(strings, source = 'en') {
  let text = JSON.stringify({ sourceLanguage: source, strings, version: '1.0' }, null, 2);
  text = text.replace(/^(\s*)("(?:[^"\\]|\\.)*"): /gm, '$1$2 : ');
  text = text.replace(/^(\s*)(.*) : \{\}/gm, (_, pad, key) => `${pad}${key} : {\n\n${pad}}`);
  return `${text}\n`;
}

/** Collect stderr for the rest of a test, like pytest's capsys. `read()` returns and clears it. */
function capture(t) {
  let err = '';
  const restore = setSinks(() => {}, (s) => {
    err += s;
  });
  t.after(restore);
  return {
    read() {
      const out = err;
      err = '';
      return out;
    },
  };
}

/** The fixture copy without its plural, for the CLI tests (the fake server has no plurals). */
function rootNoPlural(t) {
  const root = fixtureRoot(t);
  const doc = xc.load(at(root));
  doc.strings.delete('%lld items');
  fs.writeFileSync(at(root), doc.encode());
  return root;
}

const envFor = (fake, root) => ({
  TAIA_API_KEY: API_KEY,
  TAIA_PROJECT_ID: PROJECT_ID,
  TAIA_BASE_URL: fake.baseUrl,
  TAIA_STRINGS_DIR: root,
});
const segmentsOf = (fake) => fake.state.project(PROJECT_ID).segments;

// --- registry and config ---------------------------------------------------------------------

test('registered and resolved', () => {
  assert.ok(KNOWN_FORMATS.includes('xcstrings'));
  const f = getFormat('xcstrings', null, 'en');
  assert.equal(f.name, 'xcstrings');
  assert.equal(f.supportsPlurals, true);
  assert.equal(f.pathForLocale('/r', 'de'), '/r/Localizable.xcstrings');
  assert.equal(f.pathForLocale('/r', 'pt-BR'), f.pathForLocale('/r', 'en'));
});

test('path is allowed for xcstrings but not for docusaurus', () => {
  assert.equal(getFormat('xcstrings', 'App/Strings.xcstrings').name, 'xcstrings');
  assert.equal(fmt('App/Strings.xcstrings').pathForLocale('/r', 'de'), '/r/App/Strings.xcstrings');
  raises(() => getFormat('docusaurus-code-json', 'Localizable.xcstrings'), /only used by formats/);
});

for (const pattern of [
  '', 'Localizable.strings', '{locale}.xcstrings', 'values{qualifier}/x.xcstrings', '/abs/x.xcstrings',
  '../x.xcstrings', 'a\\x.xcstrings', '*.xcstrings', 'x.xcstrings.json',
]) {
  test(`bad path pattern ${JSON.stringify(pattern)} is refused`, () => {
    raises(() => xc.validatePattern(pattern), /path/);
    raises(() => getFormat('xcstrings', pattern), /path/);
  });
}

test('a locale in the path is explained', () => {
  raises(() => getFormat('xcstrings', '{locale}.lproj/Localizable.xcstrings'), /one file/);
});

test('the refusal messages name the format and the pattern', () => {
  raises(() => xc.validatePattern('x.json'), /^path 'x\.json' must end in \.xcstrings$/);
  raises(() => xc.validatePattern('*.xcstrings'), /^path '\*\.xcstrings': format 'xcstrings' reads one file, no '\*'$/);
  raises(
    () => xc.validatePattern('{locale}.xcstrings'),
    /^path '\{locale\}\.xcstrings': format 'xcstrings' keeps every language in one file, so the path names that file and has no \{locale\} or \{qualifier\}; write 'Localizable\.xcstrings'$/,
  );
});

test('the config file accepts the format', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  const cwd = tmpDir(t);
  fs.writeFileSync(path.join(cwd, 'taia-strings.toml'), 'format = "xcstrings"\n');
  fake.addJob(PROJECT_ID, 'de');
  const r = await runCli(['push', '--json'], envFor(fake, root), { cwd });
  assert.equal(r.exitCode, 0, r.stderr);
});

// --- loading and Xcode's layout --------------------------------------------------------------

for (const name of FIXTURE_FILES) {
  test(`fixture ${name} loads and writes back byte identical`, () => {
    const doc = xc.load(path.join(FIXTURE_DIR, name));
    assert.ok(doc.canonical);
    assert.deepEqual(doc.encode(), bytes(path.join(FIXTURE_DIR, name)));
  });
}

test('the fixtures exercise the layout corner cases', () => {
  const raw = utf8(path.join(FIXTURE_DIR, CATALOG));
  assert.ok(raw.includes('"" : {\n\n    },')); // an empty object has a blank line inside
  assert.ok(raw.includes('\\/') && raw.includes('Café') && raw.includes('キャンセル'));
  assert.ok(raw.includes('"argNum" : 1,'));
  assert.ok(xc.load(path.join(FIXTURE_DIR, CATALOG)).slash);
});

test('a file in another layout is noticed and still round-trips its content', (t) => {
  const src = path.join(FIXTURE_DIR, CATALOG);
  const other = write(tmpDir(t), 'x.xcstrings', `${JSON.stringify(JSON.parse(utf8(src)), null, 4)}\n`);
  const doc = xc.load(other);
  assert.ok(!doc.canonical);
  assert.deepEqual(JSON.parse(doc.encode().toString('utf-8')), JSON.parse(utf8(src)));
  assert.notDeepEqual(doc.encode(), bytes(other));
});

test('numbers are kept as written', () => {
  const text = catalog({ a: { n: 1 } }).replace('"n" : 1', '"n" : 1.50,\n      "m" : 1E3');
  const out = xc.parse(Buffer.from(text), 'x.xcstrings').encode().toString('utf-8');
  assert.ok(out.includes('"n" : 1.50') && out.includes('"m" : 1E3'));
});

test('big integers, exponents, negative zero and NaN are kept as written', () => {
  const nums = ['12345678901234567890123', '-0', '-0.0', '1e400', '2E-3', 'NaN', 'Infinity', '-Infinity'];
  const body = nums.map((n, i) => `"n${i}": ${n}`).join(', ');
  const doc = xc.parse(Buffer.from(`{"sourceLanguage":"en","strings":{"a":{${body}}}}`), 'x');
  const out = doc.encode().toString('utf-8');
  nums.forEach((n, i) => assert.ok(out.includes(`"n${i}" : ${n}\n`) || out.includes(`"n${i}" : ${n},`), n));
});

test('trailing newline and BOM are remembered', () => {
  const body = catalog({ a: {} }).replace(/\n+$/, '');
  assert.deepEqual(xc.parse(Buffer.from(body), 'x').encode(), Buffer.from(body));
  const bomb = Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), Buffer.from(body), Buffer.from('\n')]);
  const doc = xc.parse(bomb, 'x');
  assert.ok(doc.bom);
  assert.deepEqual(doc.encode(), bomb);
});

test('slash escape follows the file it was loaded from', () => {
  const m = new Map([['a', 'x/y']]);
  assert.equal(xc.dumps(m, true), '{\n  "a" : "x\\/y"\n}');
  assert.equal(xc.dumps(m, false), '{\n  "a" : "x/y"\n}');
  assert.ok(xc.parse(Buffer.from('{"sourceLanguage":"en","strings":{"a":"x\\/y"}}'), 'x').slash);
  assert.ok(!xc.parse(Buffer.from(catalog({ a: {} })), 'x').slash);
});

test('strings are escaped the way Xcode does', () => {
  const out = xc.dumps(new Map([['a', 'q"\\\n\r\t\b\f\x01é']]), false);
  assert.equal(out, '{\n  "a" : "q\\"\\\\\\n\\r\\t\\b\\f\\u0001é"\n}');
});

test('emoji, a lone surrogate, DEL and U+2028 are written the way Python writes them', () => {
  const out = xc.dumps(new Map([['a', '😀 \ud800 \x7f    ']]), false);
  assert.equal(out, '{\n  "a" : "😀 \\ud800 \x7f    "\n}');
});

test('empty objects and arrays have a blank line inside', () => {
  const out = xc.dumps(new Map([['a', new Map()], ['b', []], ['c', [new Map([['d', null]]), true, false]]]), false);
  assert.equal(
    out,
    '{\n  "a" : {\n\n  },\n  "b" : [\n\n  ],\n  "c" : [\n    {\n      "d" : null\n    },\n    true,\n    false\n  ]\n}',
  );
});

test('a duplicate key anywhere is refused with file and key', (t) => {
  const bad = write(tmpDir(t), 'd.xcstrings', '{"sourceLanguage":"en","strings":{"a":{"comment":"x","comment":"y"}}}');
  raises(() => xc.load(bad), /d\.xcstrings: the key 'comment' appears twice in one object$/);
});

test('invalid JSON is refused with file and line', (t) => {
  const bad = write(tmpDir(t), 'b.xcstrings', '{\n  "sourceLanguage" : "en",\n  "strings" : {\n');
  raises(() => xc.load(bad), /b\.xcstrings: line 4: not valid JSON \(Expecting property name enclosed in double quotes\)$/);
});

for (const body of [
  '[]', '{"strings": {}}', '{"sourceLanguage": "en"}', '{"sourceLanguage": 1, "strings": {}}',
  '{"sourceLanguage": "en", "strings": []}',
]) {
  test(`something that is not a catalog is refused: ${body}`, (t) => {
    raises(() => xc.load(write(tmpDir(t), 'n.xcstrings', body)), /not a string catalog/);
  });
}

test('a file that is not UTF-8 is refused', (t) => {
  raises(
    () => xc.load(write(tmpDir(t), 'u.xcstrings', Buffer.concat([Buffer.from('{"a": "'), Buffer.from([0xff]), Buffer.from('"}')]))),
    /u\.xcstrings: not valid UTF-8 text \(invalid start byte\)$/,
  );
});

test('a nested file the parser cannot hold is refused, not crashed on', (t) => {
  const deep = `{"sourceLanguage":"en","strings":${'['.repeat(200000)}${']'.repeat(200000)}}`;
  raises(() => xc.load(write(tmpDir(t), 'deep.xcstrings', deep)), /nested too deeply to read/);
});

// --- push: what is read ----------------------------------------------------------------------

test('fixture source entries', (t) => {
  const e = entries(fixtureRoot(t));
  assert.deepEqual(Object.keys(e), ['%lld items', 'Cancel', 'Café & Crème', 'Save', 'Welcome back, %@!', 'open_docs']);
  // the key is the text when the catalog has no source localization
  assert.equal(e.Cancel.sourceText, 'Cancel');
  assert.equal(e['Welcome back, %@!'].sourceText, 'Welcome back, %@!');
  // an `en` stringUnit overrides the key
  assert.equal(e.open_docs.sourceText, 'See docs/help');
  assert.equal(e.open_docs.context, 'Link label in the footer');
  assert.equal(e['Welcome back, %@!'].context, "Greeting on the home screen. %@ is the user's first name.");
  assert.equal(e.Cancel.context, null);
  assert.equal(e['Café & Crème'].sourceText, 'Café & Crème');
  const plural = e['%lld items'];
  assert.deepEqual(plural.forms, { one: '%lld item', other: '%lld items' });
  assert.deepEqual(Object.keys(plural.forms), ['one', 'other']);
  assert.ok(plural.sourceText === '%lld items' && plural.context === 'Number of items in the cart');
  assert.equal(e.Cancel.forms, null);
});

test('skipped kinds are counted in one note', (t) => {
  const cap = capture(t);
  entries(fixtureRoot(t));
  const err = cap.read();
  assert.equal(err.split('note:').length - 1, 1);
  for (const part of ['1 marked shouldTranslate false', '1 with device variations', '1 with substitutions']) {
    assert.ok(err.includes(part), part);
  }
  assert.ok(!err.split('warning:')[0].includes('stale')); // stale has its own warning
  assert.ok(err.includes('Localizable.xcstrings'));
});

function staleCatalog(count) {
  const strings = { Live: {} };
  for (let i = 0; i < count; i++) strings[`old_${i}`] = { extractionState: 'stale' };
  return catalog(strings);
}

function staleScan(t, count, includeStale = false) {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, staleCatalog(count));
  return [fmt(null, 'en', includeStale).scanSource(root, 'en'), root];
}

test('push warns how many stale keys it skipped and how to include them', (t) => {
  const cap = capture(t);
  const [scan, root] = staleScan(t, 3);
  assert.deepEqual(scan.entries.map((e) => e.key), ['Live']);
  assert.deepEqual(scan.skippedKeys, ['old_0', 'old_1', 'old_2']);
  const err = cap.read();
  assert.equal(err.split('warning:').length - 1, 1);
  assert.ok(err.includes("skipped 3 string(s) Xcode marks stale: 'old_0', 'old_1', 'old_2'."));
  assert.ok(err.includes('--include-stale') && err.includes('built in code'));
  assert.ok(err.includes(at(root)));
});

test('the stale warning names at most five keys', (t) => {
  const cap = capture(t);
  staleScan(t, 8);
  const err = cap.read();
  assert.ok(err.includes('skipped 8 string(s)'));
  for (let i = 0; i < 5; i++) assert.ok(err.includes(`'old_${i}'`));
  for (let i = 5; i < 8; i++) assert.ok(!err.includes(`'old_${i}'`));
  assert.ok(err.includes('and 3 more'));
});

test('five stale keys are all named without a more', (t) => {
  const cap = capture(t);
  staleScan(t, 5);
  const err = cap.read();
  assert.ok(err.includes("'old_4'") && !err.includes('more'));
});

test('include_stale pushes the stale keys and says nothing', (t) => {
  const cap = capture(t);
  const [scan] = staleScan(t, 3, true);
  assert.deepEqual(scan.entries.map((e) => e.key), ['Live', 'old_0', 'old_1', 'old_2']);
  assert.deepEqual(scan.skippedKeys, []);
  assert.equal(cap.read(), '');
});

test('no stale warning when there are no stale keys', (t) => {
  const cap = capture(t);
  staleScan(t, 0);
  assert.equal(cap.read(), '');
});

test('pull leaves stale keys alone unless include_stale', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, staleCatalog(1));
  const before = bytes(at(root));
  const tr = new Map([['old_0', 'Alt']]);
  getFormat('xcstrings', null, 'en').writeTranslations(root, 'de', tr, { approved: true, plurals: new Map() });
  assert.deepEqual(bytes(at(root)), before);
  assert.ok(cap.read().includes('1 stale'));
  getFormat('xcstrings', null, 'en', null, true).writeTranslations(root, 'de', tr, { approved: true, plurals: new Map() });
  assert.deepEqual(loc(root, 'old_0', 'de'), unit('translated', 'Alt'));
  assert.equal(data(root).strings.old_0.extractionState, 'stale');
});

test('a stale key that would be empty even with the flag is not named', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  const strings = {
    Live: {},
    old_a: { extractionState: 'stale' },
    old_empty: { extractionState: 'stale', localizations: { en: unit('new', ' ') } },
    old_sub: { extractionState: 'stale', localizations: { en: unit('new', '%#@x@') } },
  };
  write(root, CATALOG, catalog(strings));
  fmt().scanSource(root, 'en');
  const err = cap.read();
  assert.ok(err.includes("skipped 1 string(s) Xcode marks stale: 'old_a'."));
  assert.ok(!err.includes('old_empty') && !err.includes('old_sub'));
  assert.ok(err.includes('1 with substitutions'));
});

test('pull note for stale keys says how to get them', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, staleCatalog(1));
  pull(root, { old_0: 'Alt' });
  const err = cap.read();
  assert.ok(err.includes('1 stale (Xcode found no use in the code)'));
  assert.ok(!err.includes('no longer in the code'));
  assert.ok(err.includes('pull --full --include-stale'));
  getFormat('xcstrings', null, 'en', null, true).writeTranslations(root, 'de', new Map([['old_0', 'Alt']]), {});
  assert.ok(!cap.read().includes('--include-stale'));
});

test('CLI archive-missing does not archive a skipped stale key', async (t) => {
  const root = fixtureRoot(t);
  const fake = await startFake(t);
  const env = envFor(fake, root);
  fake.addJob(PROJECT_ID, 'de');
  // the plural cannot go through the JavaScript fake, so it is allowed to be skipped
  const first = await runCli(['push', '--format', 'xcstrings', '--include-stale', '--allow-skipped'], env);
  assert.equal(first.exitCode, 0, first.stderr);
  assert.ok(segmentsOf(fake).has('Old banner'));
  const r = await runCli(['push', '--format', 'xcstrings', '--archive-missing', '--force-archive', '--allow-skipped'], env);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.equal(segmentsOf(fake).get('Old banner').archived, false);
  assert.ok(!r.stdout.includes('no longer in your files'));
});

test('CLI a never-pushed stale key neither warns nor blocks archiving', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  const env = envFor(fake, root);
  fake.addJob(PROJECT_ID, 'de');
  const plain = await runCli(['push', '--format', 'xcstrings'], env);
  assert.equal(plain.exitCode, 0, plain.stderr);
  assert.ok(!plain.stderr.includes('does not contain'));
  // a key that really left the catalog
  const d = data(root);
  d.strings.Gone = {};
  write(root, 'Other.xcstrings', JSON.stringify(d));
  const gone = await runCli(['push', '--format', 'xcstrings', '--path', 'Other.xcstrings'], env);
  assert.equal(gone.exitCode, 0, gone.stderr);
  assert.ok(segmentsOf(fake).has('Gone'));
  const r = await runCli(['push', '--format', 'xcstrings', '--archive-missing', '--force-archive'], env);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(!r.stderr.includes('does not contain'));
  assert.ok(segmentsOf(fake).get('Gone').archived && !segmentsOf(fake).get('Cancel').archived);
  assert.ok(!segmentsOf(fake).has('Old banner')); // never pushed, so nothing to archive
});

test('a clean catalog prints no note', (t) => {
  const cap = capture(t);
  fmt('InfoPlist.xcstrings').scanSource(fixtureRoot(t), 'en');
  assert.equal(cap.read(), '');
});

test('a plural without other is left alone and counted', (t) => {
  const cap = capture(t);
  const plural = { variations: { plural: { one: unit('new', '%lld file') } } };
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ '%lld files': { localizations: { en: plural } } }));
  assert.deepEqual(entries(root), {});
  assert.ok(cap.read().includes('plural without an "other" form'));
});

test('a substitution in a key used as text is left alone', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ '%#@n@ left': {}, Plain: {} }));
  assert.deepEqual(Object.keys(entries(root)), ['Plain']);
  assert.ok(cap.read().includes('1 with substitutions'));
});

test('an empty source text is skipped silently', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ '': {}, blank: { localizations: { en: unit('new', ' ') } } }));
  assert.deepEqual(entries(root), {});
  assert.equal(cap.read(), '');
});

test('plural forms with an unknown category or a non-string value are in a shape not read', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  const bad = (plural) => ({ localizations: { en: { variations: { plural } } } });
  write(root, CATALOG, catalog({
    a: bad({ other: unit('new', 'x'), foo: unit('new', 'y') }),
    b: bad({ other: { stringUnit: { value: 5 } } }),
    c: bad({}),
    d: { localizations: [] },
    e: { localizations: { en: 'x' } },
    f: 'not an object',
    ok: {},
  }));
  assert.deepEqual(Object.keys(entries(root)), ['ok']);
  assert.ok(cap.read().includes('6 in a shape taia-strings does not read'));
});

test('a missing catalog has nothing to push', (t) => {
  const dir = tmpDir(t);
  assert.deepEqual(fmt().scanSource(dir, 'en').entries, []);
  assert.ok(!fmt().hasSource(dir, 'en'));
  assert.ok(fmt().hasSource(fixtureRoot(t), 'en'));
});

test('a source language mismatch is refused naming both', (t) => {
  raises(() => fmt(null, 'de').scanSource(fixtureRoot(t), 'de'), /'en'.*'de'/);
  raises(
    () => fmt(null, 'de').scanSource(fixtureRoot(t), 'de'),
    /the catalog's sourceLanguage is 'en' but the source locale is 'de'; set `source_locale` to 'en' or fix the catalog$/,
  );
});

// --- pull: byte stability --------------------------------------------------------------------

test('a pull that changes nothing never writes', (t) => {
  const root = fixtureRoot(t);
  const file = at(root);
  fs.utimesSync(file, 1_000_000_000, 1_000_000_000);
  const before = bytes(file);
  pull(root, { 'Welcome back, %@!': 'Willkommen zurück, %@!' }, {
    plurals: { '%lld items': { one: '%lld Artikel', other: '%lld Artikel' } },
  });
  // a preview of the same text keeps `needs_review`; a preview never downgrades `translated`
  pull(root, { Save: 'Speichern', 'Welcome back, %@!': 'Willkommen zurück, %@!' }, { approved: false });
  assert.deepEqual(bytes(file), before);
  assert.equal(fs.statSync(file, { bigint: true }).mtimeNs, 1_000_000_000_000_000_000n);
  assert.ok(!fs.existsSync(at(root, '.Localizable.xcstrings.tmp')));
});

test('a non-canonical file that needs no change is not rewritten', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  fs.writeFileSync(at(root), JSON.stringify(data(root), null, 4));
  const before = bytes(at(root));
  pull(root, { 'Welcome back, %@!': 'Willkommen zurück, %@!' });
  assert.deepEqual(bytes(at(root)), before);
  assert.ok(!cap.read().includes("Xcode's own layout"));
});

test('pulling de changes only the de lines and no other locale', (t) => {
  const root = fixtureRoot(t);
  const before = utf8(at(root)).split('\n');
  const original = data(root);
  pull(root, { Cancel: 'Abbrechen', open_docs: 'Siehe Doku/Hilfe' });
  const after = utf8(at(root)).split('\n');
  const removed = before.filter((l) => !after.includes(l));
  const added = after.filter((l) => !before.includes(l));
  assert.deepEqual(removed, []);
  assert.ok(added.some((l) => l.includes('"value" : "Abbrechen"')));
  assert.ok(added.some((l) => l.includes('Siehe Doku\\/Hilfe'))); // the file's own `\/` style
  const now = data(root);
  assert.deepEqual(now.strings.Cancel.localizations.ja, unit('translated', 'キャンセル'));
  assert.deepEqual(now.strings.Cancel.localizations.de, unit('translated', 'Abbrechen'));
  // every locale and every untouched string is exactly as it was
  assert.deepEqual(now.strings.Save, original.strings.Save);
  assert.deepEqual(now.strings['%lld items'], original.strings['%lld items']);
});

test('the diff of a pull is exactly the new localization', (t) => {
  const root = fixtureRoot(t);
  const before = utf8(at(root));
  pull(root, { 'Café & Crème': 'Café & Crème (de)' });
  const after = utf8(at(root));
  const block =
    '      "comment" : "Name of the coffee shop section",\n' +
    '      "localizations" : {\n' +
    '        "de" : {\n' +
    '          "stringUnit" : {\n' +
    '            "state" : "translated",\n' +
    '            "value" : "Café & Crème (de)"\n' +
    '          }\n' +
    '        }\n' +
    '      }\n';
  const old = '      "comment" : "Name of the coffee shop section"\n';
  assert.equal(before.split(old).length - 1, 1);
  assert.equal(after, before.replace(old, () => block));
});

test('a non-canonical file that changes is rewritten with one note', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  fs.writeFileSync(at(root), `${JSON.stringify(data(root), null, 4)}\n`);
  pull(root, { Cancel: 'Abbrechen' });
  const err = cap.read();
  assert.equal(err.split("Xcode's own layout").length - 1, 1);
  assert.ok(err.includes('larger than the changed values'));
  assert.ok(xc.load(at(root)).canonical);
  assert.deepEqual(loc(root, 'Cancel', 'de'), unit('translated', 'Abbrechen'));
});

test('BOM and a missing trailing newline survive a pull', (t) => {
  const root = path.join(tmpDir(t), 'p');
  const body = Buffer.from(catalog({ Hello: {} }).replace(/\n+$/, ''));
  write(root, CATALOG, Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), body]));
  pull(root, { Hello: 'Hallo' });
  const out = bytes(at(root));
  assert.ok(out[0] === 0xef && out[1] === 0xbb && out[2] === 0xbf && out[out.length - 1] !== 0x0a);
  assert.deepEqual(loc(root, 'Hello', 'de'), unit('translated', 'Hallo'));
});

// --- pull: states and singular values --------------------------------------------------------

test('approved is translated and preview is needs_review', (t) => {
  const root = fixtureRoot(t);
  pull(root, { Cancel: 'Abbrechen' });
  pull(root, { 'Café & Crème': 'Café' }, { approved: false });
  assert.deepEqual(loc(root, 'Cancel', 'de'), unit('translated', 'Abbrechen'));
  assert.deepEqual(loc(root, 'Café & Crème', 'de'), unit('needs_review', 'Café'));
});

test('preview does not downgrade an equal translated value', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, { 'Welcome back, %@!': 'Willkommen zurück, %@!' }, { approved: false });
  assert.deepEqual(bytes(at(root)), before);
  pull(root, { 'Welcome back, %@!': 'Willkommen!!! %@' }, { approved: false });
  assert.deepEqual(loc(root, 'Welcome back, %@!', 'de'), unit('needs_review', 'Willkommen!!! %@'));
});

test('approving an equal needs_review value updates the state in place', (t) => {
  const root = fixtureRoot(t);
  pull(root, { Save: 'Speichern' });
  assert.deepEqual(loc(root, 'Save', 'de'), unit('translated', 'Speichern'));
  assert.ok(xc.load(at(root)).canonical);
});

test('an existing unit keeps its own key order and extra keys', (t) => {
  const root = path.join(tmpDir(t), 'p');
  const node = { localizations: { de: { stringUnit: { value: 'Alt', state: 'new' }, x: 1 } } };
  write(root, CATALOG, catalog({ Hello: node }));
  pull(root, { Hello: 'Hallo' });
  const text = utf8(at(root));
  assert.ok(text.indexOf('"value" : "Hallo"') < text.indexOf('"state" : "translated"'));
  assert.ok(text.includes('"x" : 1'));
});

test('a unit without a state gets one first', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ Hello: { localizations: { de: { stringUnit: { value: 'Alt', extra: 1 } } } } }));
  pull(root, { Hello: 'Hallo' });
  const text = utf8(at(root));
  assert.ok(text.indexOf('"state" : "translated"') < text.indexOf('"value" : "Hallo"'));
  assert.ok(text.indexOf('"value" : "Hallo"') < text.indexOf('"extra" : 1'));
});

test('a localization with variations is left alone', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  const de = { variations: { device: { iphone: unit('translated', 'Tippen') } } };
  write(root, CATALOG, catalog({ Tap: { localizations: { de } } }));
  const before = bytes(at(root));
  pull(root, { Tap: 'Tippe' });
  assert.deepEqual(bytes(at(root)), before);
  assert.ok(cap.read().includes('whose localization already has variations'));
});

test('keys skipped on push are not written and missing keys are not added', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, {
    'Debug menu': 'x', 'Old banner': 'x', 'Tap to continue': 'x', '%#@files@': '%#@files@',
    'Not in the catalog': 'x',
  });
  assert.deepEqual(bytes(at(root)), before);
  const err = cap.read();
  assert.ok(err.includes('1 key(s) from Taia are not in') && err.includes("'Not in the catalog'"));
  assert.ok(err.includes('left alone') && err.includes('shouldTranslate') && err.includes('stale'));
  assert.ok(err.includes('device variations') && err.includes('substitutions'));
});

test('pull never writes the source language', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, { Cancel: 'Cancel!' }, { locale: 'en' });
  assert.deepEqual(bytes(at(root)), before);
  assert.ok(cap.read().includes('source locale'));
});

test('pull into a missing catalog writes nothing', (t) => {
  const cap = capture(t);
  const dir = tmpDir(t);
  pull(dir, { Cancel: 'Abbrechen' });
  assert.deepEqual(fs.readdirSync(dir), []);
  assert.ok(cap.read().includes('no catalog'));
});

test('pull with a source language mismatch is refused', (t) => {
  raises(
    () => fmt(null, 'fr').writeTranslations(fixtureRoot(t), 'de', new Map([['Cancel', 'x']]), {}),
    /sourceLanguage/,
  );
});

test('a null string node is "not in the catalog" on pull and unsupported on push, as in Python', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ Nothing: null, Live: {} }));
  assert.deepEqual(Object.keys(entries(root)), ['Live']);
  assert.ok(cap.read().includes('1 in a shape taia-strings does not read'));
  pull(root, { Nothing: 'x' });
  assert.ok(cap.read().includes("1 key(s) from Taia are not in"));
});

// --- pull: placement -------------------------------------------------------------------------

test('a new localization goes in its sorted place', (t) => {
  const root = fixtureRoot(t);
  pull(root, { Save: 'Enregistrer' }, { locale: 'fr' });
  assert.deepEqual(Object.keys(data(root).strings.Save.localizations), ['de', 'fr', 'ja']);
  pull(root, { Save: 'Aaa' }, { locale: 'af' });
  assert.deepEqual(Object.keys(data(root).strings.Save.localizations), ['af', 'de', 'fr', 'ja']);
  pull(root, { Save: 'Zzz' }, { locale: 'zh-Hans' });
  assert.equal(Object.keys(data(root).strings.Save.localizations).at(-1), 'zh-Hans');
});

test('unsorted localizations get the new one at the end', (t) => {
  const root = path.join(tmpDir(t), 'p');
  const locs = { ja: unit('translated', 'x'), de: unit('translated', 'y') };
  write(root, CATALOG, catalog({ Hello: { localizations: locs } }));
  pull(root, { Hello: 'Salut' }, { locale: 'fr' });
  assert.deepEqual(Object.keys(data(root).strings.Hello.localizations), ['ja', 'de', 'fr']);
});

test('a new localizations object goes among the members in Xcode order', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({
    Hello: { comment: 'c', extractionState: 'manual' },
    Bye: { shouldTranslate: true },
  }));
  pull(root, { Hello: 'Hallo', Bye: 'Tschüss' });
  const d = data(root).strings;
  assert.deepEqual(Object.keys(d.Hello), ['comment', 'extractionState', 'localizations']);
  assert.deepEqual(Object.keys(d.Bye), ['localizations', 'shouldTranslate']);
});

test("a new file layout is Xcode's and slash escaping follows the file", (t) => {
  const plain = path.join(tmpDir(t), 'plain');
  write(plain, CATALOG, catalog({ Docs: {} }));
  pull(plain, { Docs: 'Hilfe/Doku' });
  assert.ok(utf8(at(plain)).includes('Hilfe/Doku'));
  assert.ok(xc.load(at(plain)).canonical);

  const escaped = fixtureRoot(t);
  pull(escaped, { Cancel: 'Hilfe/Doku' });
  const text = utf8(at(escaped));
  assert.ok(text.includes('Hilfe\\/Doku') && !text.includes('Hilfe/Doku'));
  assert.ok(xc.load(at(escaped)).canonical);
});

test('awkward text is written the way Python writes it', (t) => {
  const root = fixtureRoot(t);
  const text = 'a \\/ b "q" \\ \n tab\t 😀     é';
  pull(root, { Cancel: text });
  const out = utf8(at(root));
  assert.ok(out.includes('"value" : "a \\\\\\/ b \\"q\\" \\\\ \\n tab\\t 😀     é"'), out);
  assert.equal(loc(root, 'Cancel', 'de').stringUnit.value, text);
  assert.ok(xc.load(at(root)).canonical);
});

// --- pull: placeholders ----------------------------------------------------------------------

test('a translation that drops a placeholder is refused and named', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, { 'Welcome back, %@!': 'Willkommen!' });
  assert.deepEqual(bytes(at(root)), before);
  const err = cap.read();
  assert.ok(err.includes('refused') && err.includes("'Welcome back, %@!'") && err.includes('missing %@'));
});

test('a translation that adds a placeholder is refused but the rest is written', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { 'Welcome back, %@!': 'Hallo %@ %d', Cancel: 'Abbrechen' });
  assert.ok(cap.read().includes('extra %d'));
  assert.deepEqual(loc(root, 'Cancel', 'de'), unit('translated', 'Abbrechen'));
  assert.deepEqual(loc(root, 'Welcome back, %@!', 'de'), unit('translated', 'Willkommen zurück, %@!'));
});

test('a literal percent is not a placeholder', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ 'Save 50%% now': {} }));
  pull(root, { 'Save 50%% now': '50 %% sparen' });
  assert.deepEqual(loc(root, 'Save 50%% now', 'de'), unit('translated', '50 %% sparen'));
});

// --- pull: plurals ---------------------------------------------------------------------------

const RU = { one: '%lld предмет', few: '%lld предмета', many: '%lld предметов', other: '%lld предмета' };

test('a plural is written with the servers categories sorted', (t) => {
  const root = fixtureRoot(t);
  pull(root, {}, { plurals: { '%lld items': RU }, locale: 'ru' });
  const ru = loc(root, '%lld items', 'ru');
  assert.deepEqual(Object.keys(ru.variations.plural), ['few', 'many', 'one', 'other']);
  assert.deepEqual(ru.variations.plural.many, unit('translated', RU.many));
  assert.deepEqual(loc(root, '%lld items', 'de').variations.plural.one, unit('translated', '%lld Artikel'));
  assert.deepEqual(Object.keys(data(root).strings['%lld items'].localizations), ['de', 'en', 'ru']);
  assert.ok(xc.load(at(root)).canonical);
});

test('a plural with more forms than the export is refused, not trimmed', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, {}, { plurals: { '%lld items': RU }, locale: 'ru' });
  const before = bytes(at(root));
  const held = fmt().writeTranslations(root, 'ru', new Map(), {
    plurals: asPlurals({ '%lld items': { one: '%lld a', other: '%lld b' } }),
    language: 'ru',
  });
  assert.deepEqual(held, ['%lld items']);
  assert.deepEqual(bytes(at(root)), before);
  assert.deepEqual(Object.keys(loc(root, '%lld items', 'ru').variations.plural), ['few', 'many', 'one', 'other']);
  assert.ok(cap.read().includes(
    "warning: ru: left '%lld items' untouched: the file has `few`, `many`, which Taia " +
      "doesn't send for ru. Remove those items if you don't need them, then run pull --full.",
  ));
});

test('more than five held plurals are summarised', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  const strings = {};
  const plural = {};
  for (let i = 0; i < 7; i++) {
    strings[`p${i}`] = {
      localizations: {
        en: { variations: { plural: { one: unit('new', '%lld a'), other: unit('new', '%lld b') } } },
        ru: { variations: { plural: { one: unit('new', '%lld a'), few: unit('new', '%lld c'), other: unit('new', '%lld b') } } },
      },
    };
    plural[`p${i}`] = { one: '%lld x', other: '%lld y' };
  }
  write(root, CATALOG, catalog(strings));
  const held = fmt().writeTranslations(root, 'ru', new Map(), { plurals: asPlurals(plural), language: 'ru' });
  assert.equal(held.length, 7);
  const err = cap.read();
  assert.equal(err.split('untouched: the file has').length - 1, 5);
  assert.ok(err.includes('warning: ru: and 2 more plural(s) left untouched'));
});

test('a plural becomes exactly what the server sent', (t) => {
  const root = fixtureRoot(t);
  // A locale the catalog has no entry for yet; an existing one with more forms is refused.
  pull(root, {}, { plurals: { '%lld items': { other: '%lld Dinge' } }, locale: 'ja' });
  assert.deepEqual(loc(root, '%lld items', 'ja'), { variations: { plural: { other: unit('translated', '%lld Dinge') } } });
});

test('a plural form may drop the placeholder but never add one', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, {}, { plurals: { '%lld items': { one: 'ein Artikel', other: '%lld Artikel' } }, locale: 'fr' });
  assert.equal(loc(root, '%lld items', 'fr').variations.plural.one.stringUnit.value, 'ein Artikel');
  assert.equal(cap.read(), '');
  pull(root, {}, { plurals: { '%lld items': { one: '%lld %d', other: '%lld Artikel' } }, locale: 'es' });
  assert.ok(cap.read().includes("'%lld items' (one: extra %d)"));
  assert.equal(loc(root, '%lld items', 'es'), null);
  // `other` may not drop it
  pull(root, {}, { plurals: { '%lld items': { one: 'x', other: 'Artikel' } }, locale: 'es' });
  assert.ok(cap.read().includes('other: missing %lld'));
  assert.equal(loc(root, '%lld items', 'es'), null);
});

test('a form is checked against the source form of its category', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  const src = { variations: { plural: { one: unit('new', 'One file'), other: unit('new', '%lld files') } } };
  write(root, CATALOG, catalog({ files: { localizations: { en: src } } }));
  // `one` has no placeholder in the source: adding one is refused
  pull(root, {}, { plurals: { files: { one: '%lld Datei', other: '%lld Dateien' } } });
  assert.ok(cap.read().includes('one: extra %lld'));
  pull(root, {}, { plurals: { files: { one: 'Eine Datei', other: '%lld Dateien' } } });
  assert.equal(loc(root, 'files', 'de').variations.plural.one.stringUnit.value, 'Eine Datei');
});

test('an equal plural is a no-op but a changed form updates only it', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, {}, { plurals: { '%lld items': { one: '%lld Artikel', other: '%lld Artikel' } } });
  assert.deepEqual(bytes(at(root)), before);
  pull(root, {}, { plurals: { '%lld items': { one: '%lld Stück', other: '%lld Artikel' } }, approved: false });
  const plural = loc(root, '%lld items', 'de').variations.plural;
  assert.deepEqual(plural.one, unit('needs_review', '%lld Stück'));
  assert.deepEqual(plural.other, unit('translated', '%lld Artikel')); // equal: not downgraded
});

test('plural and singular mismatches are left alone and counted', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, { '%lld items': '%lld Dinge' }, { plurals: { Cancel: { other: 'x' } } });
  assert.deepEqual(bytes(at(root)), before);
  const err = cap.read();
  assert.ok(err.includes('sent as a plural for a singular source'));
  assert.ok(err.includes('sent as a singular for a plural source'));
});

test('a plural with a blank or unknown form is left alone and counted as empty', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root));
  pull(root, {}, { locale: 'ru', plurals: { '%lld items': { one: ' ', other: '%lld x' } } });
  pull(root, {}, { locale: 'ru', plurals: { '%lld items': { foo: '%lld x', other: '%lld x' } } });
  pull(root, {}, { locale: 'ru', plurals: { '%lld items': { one: '%lld x' } } });
  assert.deepEqual(bytes(at(root)), before);
  assert.ok(cap.read().includes('with an empty source text or translation'));
});

// --- the CLI end to end ----------------------------------------------------------------------

test('CLI push sends keys, context and the source text', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  fake.addJob(PROJECT_ID, 'de');
  const r = await runCli(['push', '--format', 'xcstrings', '--json'], envFor(fake, root));
  assert.equal(r.exitCode, 0, r.stderr);
  const segments = segmentsOf(fake);
  assert.deepEqual([...segments.keys()].sort(), Object.keys(entries(root)).sort());
  assert.equal(segments.get('Cancel').sourceText, 'Cancel');
  assert.equal(segments.get('open_docs').sourceText, 'See docs/help');
  assert.equal(segments.get('open_docs').context, 'Link label in the footer');
  assert.ok(r.stderr.includes('shouldTranslate'));
});

test('CLI push skips stale keys with a warning and --include-stale sends them', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  fake.addJob(PROJECT_ID, 'de');
  const first = await runCli(['push', '--format', 'xcstrings'], envFor(fake, root));
  assert.equal(first.exitCode, 0, first.stderr);
  assert.ok(!segmentsOf(fake).has('Old banner'));
  assert.ok(first.stderr.includes('warning:'));
  assert.ok(first.stderr.includes("skipped 1 string(s) Xcode marks stale: 'Old banner'"));
  assert.ok(first.stderr.includes('--include-stale'));
  const second = await runCli(['push', '--format', 'xcstrings', '--include-stale'], envFor(fake, root));
  assert.equal(second.exitCode, 0, second.stderr);
  assert.ok(segmentsOf(fake).has('Old banner'));
  assert.ok(!second.stderr.includes('warning:') && !second.stderr.includes('--include-stale'));
});

test('CLI pull writes stale keys only with --include-stale', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  const env2 = envFor(fake, root);
  fake.addJob(PROJECT_ID, 'es');
  fake.setTranslation(PROJECT_ID, 'Old banner', 'es', 'Cartel viejo', 'approved');
  assert.equal((await runCli(['pull', '--format', 'xcstrings', '--locale', 'es'], env2)).exitCode, 0);
  assert.equal(loc(root, 'Old banner', 'es'), null);
  const r = await runCli(['pull', '--format', 'xcstrings', '--locale', 'es', '--full', '--include-stale'], env2);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(loc(root, 'Old banner', 'es'), unit('translated', 'Cartel viejo'));
});

test('CLI push with a different source language is an error', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  fake.addJob(PROJECT_ID, 'en');
  const r = await runCli(['push', '--format', 'xcstrings', '--source-locale', 'de'], envFor(fake, root));
  assert.ok(r.exitCode !== 0 && r.stderr.includes('sourceLanguage'));
  assert.equal(segmentsOf(fake).size, 0);
});

test('CLI round trip pulls into the one file', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  const env = envFor(fake, root);
  fake.addJob(PROJECT_ID, 'es');
  assert.equal((await runCli(['push', '--format', 'xcstrings'], env)).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'Cancel', 'es', 'Cancelar', 'approved');
  const r = await runCli(['pull', '--format', 'xcstrings', '--locale', 'es'], env);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(r.stdout.includes('written=1'));
  assert.deepEqual(loc(root, 'Cancel', 'es'), unit('translated', 'Cancelar'));
  assert.deepEqual(loc(root, 'Cancel', 'ja'), unit('translated', 'キャンセル'));
  assert.ok(xc.load(at(root)).canonical);
  assert.ok(!fs.existsSync(at(root, 'es.lproj')));
});

test('CLI pull --preview writes needs_review', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  const env = envFor(fake, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await runCli(['push', '--format', 'xcstrings'], env)).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'Cancel', 'de', 'Abbrechen', 'draft');
  const r = await runCli(['pull', '--format', 'xcstrings', '--locale', 'de', '--preview'], env);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(loc(root, 'Cancel', 'de'), unit('needs_review', 'Abbrechen'));
});

test('CLI pull with nothing new leaves the catalog untouched', async (t) => {
  const root = rootNoPlural(t);
  const fake = await startFake(t);
  const env = envFor(fake, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await runCli(['push', '--format', 'xcstrings'], env)).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'Welcome back, %@!', 'de', 'Willkommen zurück, %@!', 'approved');
  const file = at(root);
  fs.utimesSync(file, 1_000_000_000, 1_000_000_000);
  const before = bytes(file);
  const r = await runCli(['pull', '--format', 'xcstrings', '--locale', 'de'], env);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(bytes(file), before);
  assert.equal(fs.statSync(file, { bigint: true }).mtimeNs, 1_000_000_000_000_000_000n);
});

// --- review round 1 --------------------------------------------------------------------------

test('the locale is found under the files own spelling', (t) => {
  const root = path.join(tmpDir(t), 'p');
  const locs = { 'pt-BR': unit('needs_review', 'Salvar'), 'zh-Hans': unit('new', 'x') };
  write(root, CATALOG, catalog({ Save: { localizations: locs } }));
  pull(root, { Save: 'Guardar' }, { locale: 'pt_BR' });
  pull(root, { Save: '保存' }, { locale: 'zh-hans' });
  assert.deepEqual(loc(root, 'Save', 'pt-BR'), unit('translated', 'Guardar'));
  assert.deepEqual(loc(root, 'Save', 'zh-Hans'), unit('translated', '保存'));
  assert.deepEqual(Object.keys(data(root).strings.Save.localizations), ['pt-BR', 'zh-Hans']);
});

test('a new locale uses the spelling as configured', (t) => {
  const root = fixtureRoot(t);
  pull(root, { Cancel: 'Cancelar' }, { locale: 'pt_BR' });
  assert.ok('pt_BR' in data(root).strings.Cancel.localizations);
});

test('two spellings of one locale are refused naming both', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({ Save: { localizations: { 'pt-BR': unit('new', 'a'), pt_br: unit('new', 'b') } } }));
  const before = bytes(at(root));
  raises(() => pull(root, { Save: 'Guardar' }, { locale: 'pt-BR' }), /'pt-BR'.*'pt_br'/);
  raises(
    () => pull(root, { Save: 'Guardar' }, { locale: 'pt-BR' }),
    /the localizations 'pt-BR' and 'pt_br' are both 'pt-BR'; use one spelling before pulling$/,
  );
  assert.deepEqual(bytes(at(root)), before);
});

test('a localization with substitutions is left alone', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  const subs = { substitutions: { n: { argNum: 1 } } };
  const deOne = { stringUnit: { state: 'new', value: 'a %#@n@' }, ...subs };
  const plural = { variations: { plural: { one: unit('new', '%lld x'), other: unit('new', '%lld xs') } } };
  write(root, CATALOG, catalog({
    One: { localizations: { de: deOne } },
    Many: { localizations: { en: plural, de: { ...subs } } },
  }));
  const before = bytes(at(root));
  pull(root, { One: 'Eins' }, { plurals: { Many: { other: '%lld y' } } });
  assert.deepEqual(bytes(at(root)), before);
  assert.ok(cap.read().includes('2 whose localization already has substitutions'));
});

test('only a real escaped slash turns slash escaping on', () => {
  const body = Buffer.from('{"sourceLanguage":"en","strings":{"a\\\\/b":{},"x/y":{}}}');
  assert.ok(!xc.parse(body, 'x').slash);
  assert.ok(xc.parse(Buffer.from(body.toString().replace('"x/y"', '"x\\/y"')), 'x').slash);
  assert.ok(xc.parse(Buffer.from('{"sourceLanguage":"en","strings":{"a\\\\\\/b":{}}}'), 'x').slash);
});

test('a key sent as singular and plural is counted once', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { '%lld items': '%lld a' }, { plurals: { '%lld items': { other: '%lld b' } } });
  const err = cap.read();
  assert.ok(err.includes('1 sent as a singular for a plural source'));
  assert.ok(!err.includes('plural for a singular'));
  pull(root, { 'Not here': 'x' }, { plurals: { 'Not here': { other: 'x' } } });
  assert.ok(cap.read().includes('1 key(s) from Taia are not in'));
});

test('a changed pull keeps the files mode', (t) => {
  const old = process.umask(0o077);
  try {
    const root = path.join(tmpDir(t), 'p');
    const file = write(root, CATALOG, catalog({ Hello: {} }));
    fs.chmodSync(file, 0o664);
    pull(root, { Hello: 'Hallo' });
    assert.equal(fs.statSync(file).mode & 0o777, 0o664);
    assert.ok(utf8(file).includes('Hallo'));
    assert.deepEqual(fs.readdirSync(root).filter((n) => n.endsWith('.tmp')), []);
  } finally {
    process.umask(old);
  }
});

test('the spelling is resolved catalog wide', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({
    Save: { localizations: { 'pt-BR': unit('new', 'Salvar') } },
    Cancel: {},
    Open: { localizations: { fr: unit('new', 'Ouvrir') } },
  }));
  pull(root, { Save: 'Guardar', Cancel: 'Cancelar', Open: 'Abrir' }, { locale: 'pt_BR' });
  const d = data(root).strings;
  for (const key of ['Save', 'Cancel', 'Open']) {
    assert.ok(!('pt_BR' in d[key].localizations));
    assert.equal(d[key].localizations['pt-BR'].stringUnit.state, 'translated');
  }
});

test('two spellings in different strings are refused before anything is written', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, CATALOG, catalog({
    First: {},
    Save: { localizations: { 'pt-BR': unit('new', 'a') } },
    Open: { localizations: { pt_br: unit('new', 'b') } },
  }));
  const before = bytes(at(root));
  raises(() => pull(root, { First: 'Erste', Save: 'x' }, { locale: 'pt-BR' }), /'pt-BR'.*'pt_br'/);
  assert.deepEqual(bytes(at(root)), before);
});

test('a symlinked file is written through', (t) => {
  const dir = tmpDir(t);
  const target = write(path.join(dir, 'real'), 'c.xcstrings', catalog({ Hello: {} }));
  const root = path.join(dir, 'p');
  fs.mkdirSync(root, { recursive: true });
  const link = at(root);
  fs.symlinkSync(target, link);
  pull(root, { Hello: 'Hallo' });
  assert.ok(fs.lstatSync(link).isSymbolicLink() && fs.realpathSync(link) === fs.realpathSync(target));
  assert.ok(utf8(target).includes('Hallo'));
  assert.deepEqual(fs.readdirSync(path.dirname(target)), ['c.xcstrings']);
});
