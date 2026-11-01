// The Apple `.strings` format (taia-ops#594): parsing, escapes, encodings, byte-stable pulls,
// insertion, file creation, placeholder refusal and the CLI end to end, against the fixtures in
// fixtures/ios-strings/ (port of tests/test_ios_strings_format.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { setSinks } from '../src/io.js';
import { ConfigError } from '../src/errors.js';
import { KNOWN_FORMATS, getFormat } from '../src/formats/index.js';
import * as ios from '../src/formats/ios_strings.js';
import { FIXTURES, PROJECT_ID, assert, copyFixture, runCli, startFake, tmpDir, API_KEY } from './helpers.js';

const SRC = 'en.lproj/Localizable.strings';
const DE = 'de.lproj/Localizable.strings';
const FR = 'fr.lproj/Localizable.strings';
const BASE = 'Base.lproj/Localizable.strings';

const fmt = (p = null) => getFormat('ios-strings', p, 'en');
const fixtureRoot = (t) => copyFixture(t, 'ios-strings');
const at = (root, rel) => path.join(root, rel);
const write = (root, rel, body) => {
  const file = path.join(root, rel);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, typeof body === 'string' ? Buffer.from(body, 'utf-8') : body);
  return file;
};
const bytes = (file) => fs.readFileSync(file);
const utf8 = (file) => fs.readFileSync(file, 'utf-8');
const values = (file) => Object.fromEntries(ios.load(file).unique().map((e) => [e.key, e.value]));
const parse = (text) => ios.parse(Buffer.from(text, 'utf-8'), 'x.strings');
const entries = (root, locale = 'en') => Object.fromEntries(fmt().scanSource(root, locale).entries.map((e) => [e.key, e]));
const pull = (root, translations, locale = 'de') =>
  fmt().writeTranslations(root, locale, new Map(Object.entries(translations)), {});
const raises = (fn, re) =>
  assert.throws(fn, (e) => {
    assert.ok(e instanceof ConfigError, `not a ConfigError: ${e}`);
    assert.match(e.message, re);
    return true;
  });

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

const ENCODINGS = {
  'utf-8': ['utf8', Buffer.alloc(0)],
  'utf-8-bom': ['utf8', Buffer.from([0xef, 0xbb, 0xbf])],
  'utf-16-le': ['utf16le', Buffer.from([0xff, 0xfe])],
  'utf-16-be': ['utf16be', Buffer.from([0xfe, 0xff])],
};
function enc(text, kind, eol) {
  const [codec, bom] = ENCODINGS[kind];
  const t = text.replaceAll('\n', eol);
  let body;
  if (codec === 'utf16be') {
    body = Buffer.from(t, 'utf16le');
    body.swap16();
  } else {
    body = Buffer.from(t, codec);
  }
  return Buffer.concat([bom, body]);
}

// --- registry and config ---------------------------------------------------------------------

test('registered and resolved', () => {
  assert.ok(KNOWN_FORMATS.includes('ios-strings'));
  const f = getFormat('ios-strings', null, 'en');
  assert.equal(f.name, 'ios-strings');
  assert.equal(f.supportsPlurals, false);
  assert.equal(f.pathForLocale('/r', 'de'), '/r/de.lproj/Localizable.strings');
});

test('path is allowed for ios-strings but not for docusaurus', () => {
  assert.equal(getFormat('ios-strings', 'Res/{locale}.lproj/App.strings').name, 'ios-strings');
  raises(() => getFormat('docusaurus-code-json', '{locale}.json'), /only used by formats/);
});

for (const pattern of [
  '', 'de.lproj/Localizable.strings', '{locale}/{locale}.strings', '/abs/{locale}.strings',
  '../{locale}.strings', '{locale}.lproj/Localizable.xml', 'a\\{locale}.strings',
  '{locale}*/x.strings', 'values{qualifier}/x.strings',
]) {
  test(`bad path pattern ${JSON.stringify(pattern)} is refused`, () => {
    assert.throws(() => getFormat('ios-strings', pattern), ConfigError);
  });
}

test('the refusal messages name the format and the pattern', () => {
  raises(() => getFormat('ios-strings', 'values{qualifier}/x.strings'), /format 'ios-strings' uses \{locale\}, not \{qualifier\}; write '\{locale\}\.lproj\/Localizable\.strings'/);
  raises(() => getFormat('ios-strings', 'a/{locale}.xml'), /path 'a\/\{locale\}\.xml' must end in \.strings/);
  raises(() => getFormat('ios-strings', '{locale}*/x.strings'), /reads one file per locale, no '\*'/);
});

test('the config file accepts the format', async (t) => {
  const root = fixtureRoot(t);
  const fake = await startFake(t);
  const cwd = tmpDir(t);
  fs.writeFileSync(path.join(cwd, 'taia-strings.toml'), 'format = "ios-strings"\n');
  fake.addJob(PROJECT_ID, 'de');
  const env = { TAIA_API_KEY: API_KEY, TAIA_PROJECT_ID: PROJECT_ID, TAIA_BASE_URL: fake.baseUrl, TAIA_STRINGS_DIR: root };
  const r = await runCli(['push', '--json'], env, { cwd });
  assert.equal(r.exitCode, 0, r.stderr);
});

test('locale folders are used as given', () => {
  for (const loc of ['de', 'pt-BR', 'zh-Hans', 'sr-Latn']) {
    assert.equal(fmt().pathForLocale('/r', loc), `/r/${loc}.lproj/Localizable.strings`);
  }
});

// --- parsing -----------------------------------------------------------------------------------

test('fixture source keys and context', (t) => {
  const e = entries(fixtureRoot(t));
  assert.deepEqual(Object.keys(e), [
    'welcome', 'cancel', 'empty_state', 'quote', 'order_summary', 'cafe', 'smile', 'items_count',
  ]);
  assert.equal(e.welcome.sourceText, 'Welcome back, %@!');
  assert.equal(e.welcome.context, "Greeting on the home screen. %@ is the user's first name.");
  assert.equal(e.cancel.context, 'Button label');
  assert.equal(e.empty_state.context, 'Shown when the list is empty');
  assert.equal(e.items_count.context, null);
  assert.equal(e.order_summary.sourceText, '%1$@: %2$lld items, total %3$.2f (100%% secure)');
});

test('a header comment separated by a blank line is not context', () => {
  const doc = parse('/* header */\n\n"a" = "b";\n');
  assert.deepEqual(doc.entries[0].comments, []);
  assert.equal(doc.headerEnd, '/* header */'.length);
});

test('several comments are joined and markers stripped', () => {
  const doc = parse('/* one */\n// two\n  /*\n three\n */\n"a" = "b";');
  assert.deepEqual(doc.entries[0].comments, ['one', 'two', 'three']);
});

test('comments anywhere between entries and tokens', () => {
  const doc = parse('"a" /* x */ = // y\n "b" /* z */ ;\n/* tail */');
  assert.deepEqual(doc.entries.map((e) => [e.key, e.value, e.comments]), [['a', 'b', []]]);
});

test('escapes decode', (t) => {
  const v = values(at(fixtureRoot(t), SRC));
  assert.equal(v.quote, 'She said "hi" and left.\nSecond line\twith a tab and a back\\slash.');
  assert.equal(v.smile, 'Happy ☺ and \u{1F600}');
  assert.equal(v.cafe, 'Café ☕ – crème brûlée');
});

for (const [raw, text] of [
  ['a\\nb', 'a\nb'], ['a\\tb', 'a\tb'], ['a\\rb', 'a\rb'], ['\\0', '\x00'],
  ["it\\'s", "it's"], ['\\\\', '\\'], ['\\"', '"'], ['\\U00e9', 'é'],
  ['\\UD83D\\UDE00', '\u{1F600}'], ['\\x', 'x'], ['\\u00e9', 'u00e9'],
  ['\\a\\b\\f\\v', '\x07\b\f\v'], ['\\101\\7', 'A\x07'], ['\\UD83Dx', '�x'], ['\\UDE00', '�'],
  ['\\UD83D\\U0041', '�A'], ['\\é', 'é'],
]) {
  test(`escape table: ${raw}`, () => {
    assert.equal(parse(`"k" = "${raw}";`).entries[0].value, text);
  });
}

test('unquoted keys and values', () => {
  const doc = parse('foo.bar-1 = baz_2;\n');
  assert.deepEqual([doc.entries[0].key, doc.entries[0].value], ['foo.bar-1', 'baz_2']);
});

test('a string may span lines', () => {
  assert.equal(parse('"a" = "one\ntwo";').entries[0].value, 'one\ntwo');
});

for (const [body, line] of [
  ['"a" = "b";\n"c" "d";\n', 2],
  ['"a" = "b";\n\n"c" = "d"\n', 3],
  ['"a" = "unterminated;\n', 1],
  ['/* open\n"a" = "b";', 1],
  ['"a" = "\\U12";', 1],
  ['\n\n"a" = ;', 3],
]) {
  test(`syntax error names the file and line ${line}: ${JSON.stringify(body)}`, () => {
    raises(() => ios.parse(Buffer.from(body), 'x.strings'), new RegExp(`x\\.strings: line ${line}:`));
  });
}

test('syntax error messages', () => {
  raises(() => parse('"a" "d";'), /expected '=' after the key/);
  raises(() => parse('"a" = ;'), /expected a value, found ';'/);
  raises(() => parse('"a" = "b"'), /expected ';' after the value/);
  raises(() => parse('"a" = "\\U12";'), /\\U needs four hex digits/);
  raises(() => parse('"a"'), /expected '=' after the key/);
  raises(() => parse('"a" ='), /unexpected end of file, expected a value/);
  raises(() => parse('"a" = "b"; /* x'), /unterminated \/\* comment/);
});

test('value spans cover the value token', () => {
  const doc = parse('"a" = "b c";\n');
  const e = doc.entries[0];
  assert.equal(doc.text.slice(e.vstart, e.vend), '"b c"');
});

// --- duplicates and Base ---------------------------------------------------------------------

test('duplicate keys send the last value and say so', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "first";\n"b" = "x";\n"a" = "last";\n');
  const e = entries(root);
  assert.equal(e.a.sourceText, 'last');
  assert.deepEqual(Object.keys(e), ['a', 'b']);
  const err = cap.read();
  assert.ok(err.includes("'a'") && err.includes('en.lproj') && err.includes('more than once'), err);
});

test('base.lproj is the source when the source locale has no file', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, BASE, '"a" = "From base";\n');
  const f = fmt();
  assert.ok(f.hasSource(root, 'en'));
  assert.equal(f.pathForLocale(root, 'en'), at(root, BASE));
  assert.deepEqual(f.scanSource(root, 'en').entries.map((e) => e.sourceText), ['From base']);
});

test('the source locale file wins over base', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, BASE, '"a" = "From base";\n');
  write(root, SRC, '"a" = "From en";\n');
  assert.equal(fmt().pathForLocale(root, 'en'), at(root, SRC));
});

test('no source at all', (t) => {
  assert.ok(!fmt().hasSource(tmpDir(t), 'en'));
});

test('pull never writes base or the source', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, BASE, '"a" = "From base";\n');
  write(root, SRC, '"a" = "From en";\n');
  const before = [bytes(at(root, BASE)), bytes(at(root, SRC))];
  pull(root, { a: 'X' }, 'en');
  pull(root, { a: 'X' }, 'Base');
  assert.deepEqual([bytes(at(root, BASE)), bytes(at(root, SRC))], before);
  assert.equal(cap.read().split('source locale').length - 1, 2);
});

test('pull into a project with only base creates the target from base', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, BASE, '/* c */\n"a" = "A";\n"b" = "B";\n');
  pull(root, { a: 'Ä' });
  assert.equal(utf8(at(root, DE)), '/* c */\n"a" = "Ä";\n');
  assert.equal(utf8(at(root, BASE)), '/* c */\n"a" = "A";\n"b" = "B";\n');
});

test('a missing source file says so and writes nothing', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  fs.mkdirSync(root, { recursive: true });
  pull(root, { a: 'X' });
  assert.ok(!fs.existsSync(at(root, 'de.lproj')));
  assert.match(cap.read(), /warning: de: no source file \(.*en\.lproj\/Localizable\.strings\) to check the translations against; nothing written/);
});

// --- encodings -------------------------------------------------------------------------------

test('utf-16 fixture is read', (t) => {
  const doc = ios.load(at(fixtureRoot(t), FR));
  assert.deepEqual([doc.encoding, doc.bom, doc.eol], ['utf-16-le', true, '\r\n']);
  assert.deepEqual(Object.fromEntries(doc.entries.map((e) => [e.key, e.value])), { cancel: 'Annuler', cafe: 'Café ☕' });
});

test('utf-8 bom is remembered', (t) => {
  const p = write(tmpDir(t), 'x.strings', Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), Buffer.from('"a" = "é";\n')]));
  const doc = ios.load(p);
  assert.deepEqual([doc.encoding, doc.bom], ['utf-8', true]);
  assert.equal(doc.entries[0].value, 'é');
});

test('utf-16 be bom', (t) => {
  const p = write(tmpDir(t), 'x.strings', enc('"a" = "é";\n', 'utf-16-be', '\n'));
  const doc = ios.load(p);
  assert.deepEqual([doc.encoding, doc.bom], ['utf-16-be', true]);
  assert.equal(doc.entries[0].value, 'é');
});

test('utf-16 without a bom is refused', (t) => {
  const p = write(tmpDir(t), 'x.strings', Buffer.from('"a" = "b";\n', 'utf16le'));
  raises(() => ios.load(p), /UTF-16 without a byte order mark/);
});

test('invalid utf-8 is refused', (t) => {
  const p = write(tmpDir(t), 'x.strings', Buffer.from([...Buffer.from('"a" = "'), 0xff, 0xfe, 0xfa, ...Buffer.from('";\n')]));
  raises(() => ios.load(p), /not valid UTF-8 or UTF-16 text \(invalid start byte\)/);
});

test('invalid utf-16 is refused with the reason', (t) => {
  const dir = tmpDir(t);
  raises(() => ios.load(write(dir, 'a.strings', Buffer.from([0xff, 0xfe, 0x00, 0xdc]))), /\(illegal encoding\)/);
  raises(() => ios.load(write(dir, 'b.strings', Buffer.from([0xff, 0xfe, 0x00, 0xd8]))), /\(unexpected end of data\)/);
  raises(() => ios.load(write(dir, 'c.strings', Buffer.from([0xff, 0xfe, 0x00, 0xd8, 0x41, 0x00]))), /\(illegal UTF-16 surrogate\)/);
  raises(() => ios.load(write(dir, 'd.strings', Buffer.from([0xff, 0xfe, 0x41, 0x00, 0x42]))), /\(truncated data\)/);
});

test('pull into utf-16 keeps encoding, bom and crlf', (t) => {
  const root = fixtureRoot(t);
  pull(root, { cancel: 'Annulez', welcome: 'Bon retour, %@!' }, 'fr');
  const data = bytes(at(root, FR));
  assert.deepEqual([...data.subarray(0, 2)], [0xff, 0xfe]);
  const text = data.subarray(2).toString('utf16le');
  assert.ok(!text.replaceAll('\r\n', '').includes('\n'));
  assert.ok(text.includes('"cancel" = "Annulez";'));
  // no source key precedes it in fr, so it goes after the header, CRLF intact
  assert.ok(text.startsWith('/* Localizable.strings */\r\n\r\n/* Greeting'));
  assert.ok(text.indexOf('"welcome"') < text.indexOf('"cancel"'));
  assert.ok(text.includes('/* Greeting on the home screen. %@ is the user\'s first name. */\r\n"welcome"'));
});

test('a new file copies the sources encoding, bom and eol', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, enc('/* c */\n"a" = "A";\n"b" = "B";\n', 'utf-16-le', '\r\n'));
  pull(root, { b: 'Bé' });
  assert.deepEqual(bytes(at(root, DE)), enc('"b" = "Bé";\n', 'utf-16-le', '\r\n'));
});

// --- byte-stable pulls -----------------------------------------------------------------------

test('a pull with nothing new leaves the file byte-identical', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(at(root, DE));
  const mtime = fs.statSync(at(root, DE)).mtimeMs;
  pull(root, values(at(root, DE)));
  assert.deepEqual(bytes(at(root, DE)), before);
  assert.equal(fs.statSync(at(root, DE)).mtimeMs, mtime);
});

test('a pull with nothing new leaves a utf-16 file byte-identical', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(at(root, FR));
  const mtime = fs.statSync(at(root, FR)).mtimeMs;
  pull(root, values(at(root, FR)), 'fr');
  assert.deepEqual(bytes(at(root, FR)), before);
  assert.equal(fs.statSync(at(root, FR)).mtimeMs, mtime);
});

test('equal text written with other escapes is not rewritten', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "x";\n');
  write(root, DE, '"a" = "caf\\U00e9";\n');
  const before = bytes(at(root, DE));
  pull(root, { a: 'café' });
  assert.deepEqual(bytes(at(root, DE)), before);
});

test('an edit changes only the value token', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(at(root, DE));
  pull(root, { cancel: 'Zurück' });
  const expected = Buffer.from(before.toString('utf-8').replace('"Abbrechen"', '"Zurück"'));
  assert.deepEqual(bytes(at(root, DE)), expected);
  assert.equal(values(at(root, DE)).cancel, 'Zurück');
});

test('values are written escaped with non-ascii literal', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "x";\n');
  write(root, DE, '"a" = "y";\n');
  const text = 'Ä "q" \\ line\none\ttab \x01 \u{1F600} ☕';
  pull(root, { a: text });
  assert.equal(utf8(at(root, DE)), '"a" = "Ä \\"q\\" \\\\ line\\none\\ttab \\U0001 \u{1F600} ☕";\n');
  assert.equal(values(at(root, DE)).a, text);
});

test('other control and separator characters are escaped as \\U', (t) => {
  assert.equal(ios.encodeValue('a\rb c d\x7fe\x85f'), '"a\\U000Db\\U2028c\\U2029d\\U007Fe\\U0085f"');
});

test('an unquoted value is replaced by a quoted one', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, 'a = x;\n');
  write(root, DE, 'a = y; // keep\n');
  pull(root, { a: 'z z' });
  assert.equal(utf8(at(root, DE)), 'a = "z z"; // keep\n');
});

test('duplicate keys in the target edit the last one', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "x";\n');
  write(root, DE, '"a" = "one";\n"a" = "two";\n');
  pull(root, { a: 'new' });
  assert.equal(utf8(at(root, DE)), '"a" = "one";\n"a" = "new";\n');
});

test('keys the source no longer has are left alone', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root, DE));
  pull(root, { only_german: 'Geändert', ghost: 'Boo' });
  assert.deepEqual(bytes(at(root, DE)), before);
  const err = cap.read();
  assert.ok(err.includes("'ghost'"), err);
  assert.ok(err.includes('left 2 key(s) unwritten'), err);
});

test('an existing file keeps its mode', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "x";\n');
  const file = write(root, DE, '"a" = "y";\n');
  fs.chmodSync(file, 0o640);
  pull(root, { a: 'z' });
  assert.equal(fs.statSync(file).mode & 0o777, 0o640);
  assert.deepEqual(fs.readdirSync(path.dirname(file)), ['Localizable.strings']);
});

// --- insertion -------------------------------------------------------------------------------

test('a missing key goes after the nearest preceding source key', (t) => {
  const root = fixtureRoot(t);
  const before = utf8(at(root, DE));
  pull(root, { empty_state: 'Noch nichts gebucht.' });
  assert.equal(
    utf8(at(root, DE)),
    before.replace(
      '"Abbrechen";\n',
      '"Abbrechen";\n\n/* Shown when the list is empty */\n"empty_state" = "Noch nichts gebucht.";\n',
    ),
  );
});

test('several missing keys keep the source order', (t) => {
  const root = fixtureRoot(t);
  pull(root, { smile: 'Lächeln ☺', quote: 'Zitat', empty_state: 'Leer' });
  assert.deepEqual(ios.load(at(root, DE)).entries.map((e) => e.key), [
    'welcome', 'cancel', 'empty_state', 'quote', 'cafe', 'smile', 'only_german',
  ]);
});

test('a missing first key goes after the header', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n');
  write(root, DE, '/* header */\n\n"b" = "Bb";\n');
  pull(root, { a: 'Aa' });
  assert.equal(utf8(at(root, DE)), '/* header */\n\n"a" = "Aa";\n\n"b" = "Bb";\n');
});

test('a missing first key without a header goes on top', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n');
  write(root, DE, '"b" = "Bb";\n');
  pull(root, { a: 'Aa' });
  assert.equal(utf8(at(root, DE)), '"a" = "Aa";\n"b" = "Bb";\n');
});

test('insertion matches indent and tight spacing', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n"c" = "C";\n');
  write(root, DE, '  "a" = "Aa";\n  "c" = "Cc";\n');
  pull(root, { b: 'Bb' });
  assert.equal(utf8(at(root, DE)), '  "a" = "Aa";\n  "b" = "Bb";\n  "c" = "Cc";\n');
});

test('insertion into a crlf file uses crlf', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n');
  write(root, DE, '"a" = "Aa";\r\n');
  pull(root, { b: 'Bb' });
  assert.deepEqual(bytes(at(root, DE)), Buffer.from('"a" = "Aa";\r\n"b" = "Bb";\r\n'));
});

test('insertion into a file without entries', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n');
  write(root, DE, '/* nothing yet */\n');
  pull(root, { a: 'Aa' });
  assert.equal(utf8(at(root, DE)), '/* nothing yet */\n"a" = "Aa";\n');
});

// --- creating a file -------------------------------------------------------------------------

test('a missing file is created from the source without untranslated entries', (t) => {
  const root = fixtureRoot(t);
  pull(root, { cancel: 'Cancelar', welcome: 'Bem-vindo, %@!' }, 'pt-BR');
  const file = at(root, 'pt-BR.lproj/Localizable.strings');
  assert.equal(
    utf8(file),
    '/* Localizable.strings\n   Sample app */\n\n' +
      "/* Greeting on the home screen. %@ is the user's first name. */\n" +
      '"welcome" = "Bem-vindo, %@!";\n\n' +
      '// Button label\n"cancel" = "Cancelar";\n',
  );
  assert.deepEqual(Object.keys(values(file)).sort(), ['cancel', 'welcome']);
});

test('nothing translated creates no file', (t) => {
  const root = fixtureRoot(t);
  pull(root, {}, 'it');
  assert.ok(!fs.existsSync(at(root, 'it.lproj')));
});

test('a blank target file is treated as missing', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n');
  write(root, DE, '');
  pull(root, { b: 'Bb' });
  assert.equal(utf8(at(root, DE)), '"b" = "Bb";\n');
});

// --- placeholders ----------------------------------------------------------------------------

for (const [key, bad] of [
  ['welcome', 'Willkommen!'],
  ['welcome', 'Willkommen, %@ und %@!'],
  ['welcome', 'Willkommen, %d!'],
  ['items_count', '%lld Elemente'],
  ['order_summary', '%1$@: %2$lld Artikel, Summe %3$.1f'],
]) {
  test(`placeholder drift is refused and the rest is written: ${key} ${bad}`, (t) => {
    const cap = capture(t);
    const root = fixtureRoot(t);
    pull(root, { [key]: bad, cancel: 'Nein' });
    const v = values(at(root, DE));
    assert.ok(!(key in v) || v[key] !== bad);
    assert.equal(v.cancel, 'Nein');
    const err = cap.read();
    assert.ok(err.includes(`'${key}'`) && err.includes('refused'), err);
  });
}

test('the refusal names what is missing and extra', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { welcome: 'Willkommen, %d!' });
  assert.ok(cap.read().includes("warning: de: refused 1 translation(s) that drop or add a placeholder: 'welcome' (missing %@, extra %d)"));
});

test('reordered positional placeholders and literal percent are fine', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { order_summary: '%3$.2f für %2$lld Artikel bei %1$@ (100%% sicher)' });
  assert.ok(!cap.read().includes('refused'));
  assert.ok('order_summary' in values(at(root, DE)));
});

test('a percent sign with a space is not a placeholder', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "Save 50 % today";\n');
  write(root, DE, '"a" = "x";\n');
  pull(root, { a: "Économisez 50 % aujourd'hui" });
  assert.ok(!cap.read().includes('refused'));
});

test('placeholders function', () => {
  const ph = ios.placeholders('%@ %1$@ %d %lld %ld %.2f %% %5.1f');
  assert.deepEqual([...ph.keys()].sort(), ['%@', '%1$@', '%d', '%lld', '%ld', '%.2f', '%5.1f'].sort());
});

// --- the CLI end to end ----------------------------------------------------------------------

async function cliScene(t, root) {
  const fake = await startFake(t);
  const env = { TAIA_API_KEY: API_KEY, TAIA_PROJECT_ID: PROJECT_ID, TAIA_BASE_URL: fake.baseUrl, TAIA_STRINGS_DIR: root };
  return { fake, run: (argv, opts = {}) => runCli(argv, env, opts) };
}
const serverKeys = (fake) => [...fake.state.project(PROJECT_ID).segments.keys()].sort();

test('CLI push sends keys and context', async (t) => {
  const root = fixtureRoot(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'ios-strings', '--json']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(serverKeys(fake), Object.keys(entries(root)).sort());
  const segs = fake.state.project(PROJECT_ID).segments;
  assert.equal(segs.get('welcome').sourceText, 'Welcome back, %@!');
  assert.equal(segs.get('welcome').context, "Greeting on the home screen. %@ is the user's first name.");
  assert.equal(segs.get('smile').sourceText, 'Happy ☺ and \u{1F600}');
});

test('CLI push from Base.lproj', async (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, BASE, '"hello" = "Hello";\n');
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'ios-strings', '--json']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(serverKeys(fake), ['hello']);
});

test('CLI push without any source is an error', async (t) => {
  const root = path.join(tmpDir(t), 'p');
  fs.mkdirSync(root, { recursive: true });
  const { run } = await cliScene(t, root);
  const r = await run(['push', '--format', 'ios-strings']);
  assert.notEqual(r.exitCode, 0);
  assert.ok(r.stderr.includes('Source locale file not found'), r.stderr);
});

test('pushing twice creates nothing new', async (t) => {
  const root = fixtureRoot(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'ios-strings', '--json'])).exitCode, 0);
  const second = await run(['push', '--format', 'ios-strings', '--json']);
  assert.equal(second.json().created, 0);
});

test('CLI round trip into a new locale', async (t) => {
  const root = fixtureRoot(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'es');
  assert.equal((await run(['push', '--format', 'ios-strings'])).exitCode, 0);
  const source = Object.fromEntries(Object.entries(entries(root)).map(([k, e]) => [k, e.sourceText]));
  for (const [key, text] of Object.entries(source)) fake.setTranslation(PROJECT_ID, key, 'es', `T:${text}`, 'approved');
  const r = await run(['pull', '--format', 'ios-strings', '--locale', 'es']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(!r.stderr.includes('refused'), r.stderr);
  assert.deepEqual(values(at(root, 'es.lproj/Localizable.strings')), Object.fromEntries(Object.entries(source).map(([k, v]) => [k, `T:${v}`])));
  assert.ok(!fs.existsSync(at(root, BASE)));
});

test('CLI pull of a utf-16 target stays utf-16', async (t) => {
  const root = fixtureRoot(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'fr');
  assert.equal((await run(['push', '--format', 'ios-strings'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'cancel', 'fr', 'Fermer', 'approved');
  fake.setTranslation(PROJECT_ID, 'empty_state', 'fr', 'Rien ici.', 'approved');
  const r = await run(['pull', '--format', 'ios-strings', '--locale', 'fr']);
  assert.equal(r.exitCode, 0, r.stderr);
  const data = bytes(at(root, FR));
  assert.deepEqual([...data.subarray(0, 2)], [0xff, 0xfe]);
  const text = data.subarray(2).toString('utf16le');
  assert.ok(text.includes('"cancel" = "Fermer";') && text.includes('"empty_state" = "Rien ici.";'));
  assert.equal(text.split('\r\n').length, text.split('\n').length);
});

test('CLI pull refuses a bad translation and still writes the rest', async (t) => {
  const root = fixtureRoot(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'ios-strings'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'welcome', 'de', 'Willkommen!', 'approved');
  fake.setTranslation(PROJECT_ID, 'cancel', 'de', 'Stornieren', 'approved');
  const r = await run(['pull', '--format', 'ios-strings', '--locale', 'de']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(r.stderr.includes("'welcome'") && r.stderr.includes('refused'));
  const v = values(at(root, DE));
  assert.equal(v.cancel, 'Stornieren');
  assert.ok(v.welcome.startsWith('Willkommen zurück'));
});

// --- a comment on the same line as the entry --------------------------------------------------

const TRAILING_SRC = '/* ca */\n"a" = "A"; // about a\n/* cb */\n"b" = "B"; // about b\n"c" = "C"; // about c\n';

test('a same-line comment is not context for the next key', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A"; // about a\n"b" = "B";\n/* x */ "c" = "C"; /* tail */\n"d" = "D";\n');
  const e = entries(root);
  assert.equal(e.a.context, 'about a'); // nothing above it, so the trailing comment
  assert.equal(e.b.context, null);
  assert.equal(e.c.context, 'x'); // a leading comment wins
  assert.equal(e.d.context, null);
});

test('insertion goes after the anchors same-line comment', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, TRAILING_SRC);
  write(root, DE, '"a" = "Aa"; // mein a\n"c" = "Cc";\n');
  pull(root, { b: 'Bb' });
  assert.equal(utf8(at(root, DE)), '"a" = "Aa"; // mein a\n/* cb */\n"b" = "Bb";\n"c" = "Cc";\n');
});

test('an edit keeps the same-line comment', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, TRAILING_SRC);
  write(root, DE, '"a" = "Aa"; // mein a\n');
  pull(root, { a: 'Neu' });
  assert.equal(utf8(at(root, DE)), '"a" = "Neu"; // mein a\n');
});

test('creating a file drops an untranslated entrys comments but nobody elses', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, TRAILING_SRC);
  pull(root, { c: 'Cc' });
  assert.equal(utf8(at(root, DE)), '"c" = "Cc"; // about c\n');
  pull(root, { b: 'Bb' }, 'fr');
  assert.equal(utf8(at(root, FR)), '/* cb */\n"b" = "Bb"; // about b\n');
});

test('creating a file never glues a kept entry into the previous lines comment', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A"; // note a\n"b" = "B"; "c" = "C";\n');
  pull(root, { a: 'Aa', c: 'Cc' });
  assert.equal(utf8(at(root, DE)), '"a" = "Aa"; // note a\n"c" = "Cc";\n');
  assert.deepEqual(values(at(root, DE)), { a: 'Aa', c: 'Cc' });
});

test('creating a file drops a same-line trailing comment without gluing', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A"; /* a\n spans */\n"b" = "B"; /* cc */ "c" = "C";\n');
  pull(root, { a: 'Aa', c: 'Cc' });
  assert.equal(utf8(at(root, DE)), '"a" = "Aa"; /* a\n spans */\n"c" = "Cc";\n');
});

test('creating a file stays parseable when a kept entry ends its line in a comment', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A"; // x\n"b" = "B"; "c" = "C"; /* m\n n */\n');
  pull(root, { a: 'Aa', c: 'Cc' });
  assert.equal(utf8(at(root, DE)), '"a" = "Aa"; // x\n"c" = "Cc"; /* m\n n */\n');
  assert.deepEqual(values(at(root, DE)), { a: 'Aa', c: 'Cc' });
});

test('creating a file drops two entries sharing a line', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A"; // a\n"b" = "B"; "c" = "C";\n"d" = "D";\n');
  pull(root, { a: 'Aa', d: 'Dd' });
  assert.ok(utf8(at(root, DE)).startsWith('"a" = "Aa"; // a\n'));
  assert.deepEqual(values(at(root, DE)), { a: 'Aa', d: 'Dd' });
});

// --- CR-only line endings ---------------------------------------------------------------------

const CR_SRC = '"a" = "A";\r// note\r"b" = "B";\r"c" = "C";\r';

test('CR-only files push every key and the comment is context', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, CR_SRC);
  const e = entries(root);
  assert.deepEqual(Object.keys(e), ['a', 'b', 'c']);
  assert.equal(e.b.context, 'note');
  assert.equal(e.a.context, null);
});

test('CR-only pull keeps CR endings and makes no duplicates', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, CR_SRC);
  write(root, DE, '"a" = "Aa";\r"c" = "Cc";\r');
  pull(root, { a: 'A2', b: 'Bb' });
  assert.deepEqual(bytes(at(root, DE)), Buffer.from('"a" = "A2";\r// note\r"b" = "Bb";\r"c" = "Cc";\r'));
  assert.deepEqual(ios.load(at(root, DE)).entries.map((e) => e.key), ['a', 'b', 'c']);
});

test('CR-only syntax error line numbers', () => {
  raises(() => ios.parse(Buffer.from('"a" = "b";\r"c" "d";\r'), 'x.strings'), /line 2:/);
});

// --- every encoding, line ending and final newline ---------------------------------------------

for (const kind of Object.keys(ENCODINGS)) {
  for (const eol of ['\n', '\r\n']) {
    for (const finalNewline of [true, false]) {
      test(`${kind} ${JSON.stringify(eol)} final newline ${finalNewline} round trips byte-exact`, (t) => {
        const root = path.join(tmpDir(t), 'p');
        const tail = finalNewline ? '\n' : '';
        write(root, SRC, '"a" = "A";\n"b" = "B";\n"c" = "C";\n');
        const original = `/* h */\n\n"a" = "Aé";\n\n"c" = "Cc";${tail}`;
        const target = write(root, DE, enc(original, kind, eol));
        const before = bytes(target);

        pull(root, { a: 'Aé', c: 'Cc' }); // nothing new
        assert.deepEqual(bytes(target), before);

        pull(root, { a: 'Ä2', b: 'Bb' }); // one edit, one insertion
        const expected = `/* h */\n\n"a" = "Ä2";\n\n"b" = "Bb";\n\n"c" = "Cc";${tail}`;
        assert.deepEqual(bytes(target), enc(expected, kind, eol));
      });
    }
  }
}

test('the utf-16-le fixture edit matches exact bytes', (t) => {
  const root = fixtureRoot(t);
  pull(root, { cancel: 'Fermer' }, 'fr');
  const expected = '/* Localizable.strings */\n\n/* Button label */\n"cancel" = "Fermer";\n\n"cafe" = "Café ☕";\n';
  assert.deepEqual(bytes(at(root, FR)), enc(expected, 'utf-16-le', '\r\n'));
});

// --- bad translation values -------------------------------------------------------------------

test('non-string and blank values are skipped without blocking the rest', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n"c" = "C";\n');
  write(root, DE, '"a" = "Aa";\n');
  fmt().writeTranslations(root, 'de', new Map([['a', null], ['b', '   '], ['c', 'Cc']]), {});
  assert.deepEqual(values(at(root, DE)), { a: 'Aa', c: 'Cc' });
  const err = cap.read();
  assert.ok(err.includes("'a'") && err.includes("'b'"), err);
});

test('a lone surrogate is skipped with the key named', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A";\n"b" = "B";\n');
  fmt().writeTranslations(root, 'de', new Map([['a', 'bad \ud83d'], ['b', 'Bb']]), {});
  assert.deepEqual(values(at(root, DE)), { b: 'Bb' });
  const err = cap.read();
  assert.ok(err.includes("'a'") && err.includes('surrogate'), err);
});

// --- unquoted tokens --------------------------------------------------------------------------

test('unquoted tokens allow dollar, slash and colon', () => {
  const doc = parse('a$b:c/d = x/y:z$;\nk = v; // note\nk2 = http://x.io/a;\n');
  assert.deepEqual(doc.entries.map((e) => [e.key, e.value]), [['a$b:c/d', 'x/y:z$'], ['k', 'v'], ['k2', 'http://x.io/a']]);
});

// --- creating a file: removal ranges ----------------------------------------------------------

for (const kind of ['utf-8', 'utf-16-le']) {
  for (const eol of ['\n', '\r\n']) {
    test(`adjacent dropped entries with trailing-space comments (${kind} ${JSON.stringify(eol)})`, (t) => {
      const root = path.join(tmpDir(t), 'p');
      write(root, SRC, enc('"a" = "A"; // ca   \n"b" = "B"; // cb\n"c" = "C";\n', kind, eol));
      pull(root, { c: 'CC' });
      assert.deepEqual(bytes(at(root, DE)), enc('"c" = "CC";\n', kind, eol));
      assert.deepEqual(values(at(root, DE)), { c: 'CC' });
    });
  }
}

test('adjacent dropped entries around a kept one', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '"a" = "A"; // ca   \n"b" = "B"; // cb  \n"c" = "C"; // cc \n"d" = "D";\n');
  pull(root, { c: 'CC' });
  assert.equal(utf8(at(root, DE)), '"c" = "CC"; // cc\n');
});

test('dropping the first entry keeps the header gap', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SRC, '/* Localizable.strings\n   Copyright */\n\n"a" = "A";\n"b" = "B";\n');
  pull(root, { b: 'BB' });
  assert.equal(utf8(at(root, DE)), '/* Localizable.strings\n   Copyright */\n\n"b" = "BB";\n');
  assert.deepEqual(ios.load(at(root, DE)).entries[0].comments, []);
  pull(root, { a: 'AA' });
  assert.equal(utf8(at(root, DE)), '/* Localizable.strings\n   Copyright */\n\n"a" = "AA";\n\n"b" = "BB";\n');
});
