// The Android `strings.xml` format (taia-ops#582): the qualifier mapping, key and context
// extraction, aapt's escaping, byte-stable pulls, placeholder/tag refusal, file creation, the
// DOCTYPE refusal, plurals and the CLI end to end, against the shared fixtures in
// fixtures/android/ (port of tests/test_android_format.py and the Android part of
// tests/test_plurals.py).
//
// The CLI tests that need a plural key on the server live in tests/test_cross_impl.py: the
// JavaScript fake server has no plural support, so they use a source without `<plurals>` here.

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { setSinks } from '../src/io.js';
import { ConfigError } from '../src/errors.js';
import { KNOWN_FORMATS, getFormat } from '../src/formats/index.js';
import * as android from '../src/formats/android_files.js';
import { pyRepr } from '../src/pyutil.js';
import { FIXTURES, PROJECT_ID, assert, copyFixture, runCli, startFake, tmpDir, API_KEY } from './helpers.js';

const RES = 'app/src/main/res';
const SOURCE_REL = `${RES}/values/strings.xml`;
const DE_REL = `${RES}/values-de/strings.xml`;

const BOM = Buffer.from([0xef, 0xbb, 0xbf]);
const NS =
  'xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2" xmlns:tools="http://schemas.android.com/tools"';
const BILLION_LAUGHS =
  '<?xml version="1.0" encoding="utf-8"?>\n' +
  '<!DOCTYPE resources [\n' +
  '  <!ENTITY a "aaaaaaaaaa">\n' +
  '  <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">\n' +
  ']>\n' +
  '<resources><string name="x">&b;</string></resources>\n';
const XLIFF_URI = 'urn:oasis:names:tc:xliff:document:1.2';
const BARE_ROOT = (body) => `<?xml version="1.0" encoding="utf-8"?>\n<resources>\n${body}\n</resources>\n`;

// --- helpers -----------------------------------------------------------------------------

const fmt = (p = null) => getFormat('android', p, 'en');
const fixtureRoot = (t) => copyFixture(t, 'android');
const at = (root, rel) => path.join(root, rel);
const write = (root, rel, body) => {
  const file = path.join(root, rel);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, body);
  return file;
};
const resources = (body, eol = '\n') =>
  `<?xml version="1.0" encoding="utf-8"?>${eol}<resources ${NS}>${eol}${body}${eol}</resources>${eol}`;
/** A project whose values/strings.xml holds `body`. */
const sourceRoot = (t, body) => {
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL, resources(body));
  return root;
};
const entries = (root) => Object.fromEntries(fmt().scanSource(root, 'en').entries.map((e) => [e.key, e]));
/** Decoded Taia text of every translatable `<string>` in a file. */
const texts = (file) => {
  const doc = android.load(file);
  const out = {};
  for (const [n, c] of doc.strings()) if (doc.kind(c) === 'ok') out[n] = doc.decoded(c).text;
  return out;
};
const asMap = (o) => new Map(Object.entries(o));
const asPlurals = (o) => new Map(Object.entries(o).map(([k, v]) => [k, asMap(v)]));
const de = (root) => at(root, DE_REL);
const fr = (root) => at(root, `${RES}/values-fr/strings.xml`);
const lines = (file) => fs.readFileSync(file).toString('latin1').split('\n');
const ownTexts = (root) => texts(de(root));
const bytes = (file) => fs.readFileSync(file);
const utf8 = (file) => fs.readFileSync(file, 'utf-8');
const replaceBytes = (buf, from, to) => Buffer.from(buf.toString('latin1').replaceAll(from, to), 'latin1');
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

function pull(root, translations, locale = 'de', plurals = {}) {
  fmt().writeTranslations(root, locale, asMap(translations), { plurals: asPlurals(plurals), language: locale });
}

// --- the qualifier mapping ---------------------------------------------------------------

for (const [locale, qualifier] of [
  ['de', '-de'], ['DE', '-de'], ['pt-BR', '-pt-rBR'], ['pt_BR', '-pt-rBR'], ['pt-br', '-pt-rBR'],
  ['sr-Latn', '-b+sr+Latn'], ['sr_latn', '-b+sr+Latn'], ['zh-Hant-TW', '-b+zh+Hant+TW'],
  ['es-419', '-b+es+419'], ['fil', '-b+fil'],
]) {
  test(`qualifier mapping: ${locale} is ${qualifier}`, () => {
    assert.equal(android.androidQualifier(locale), qualifier);
  });
}

for (const locale of ['', 'e', 'english', 'de-', '-de', 'd3', '1de', 'de-r€', 'de/x', '../x', 'de--BR']) {
  test(`bad locale ${JSON.stringify(locale)} is refused and named`, () => {
    assert.throws(
      () => android.androidQualifier(locale),
      (e) => e instanceof ConfigError && (!locale || e.message.includes(pyRepr(locale))),
    );
  });
}

test('paths follow the default pattern', (t) => {
  const root = tmpDir(t);
  const f = fmt();
  assert.equal(f.pathForLocale(root, 'en'), at(root, SOURCE_REL));
  assert.equal(f.pathForLocale(root, 'de'), at(root, DE_REL));
  assert.equal(f.pathForLocale(root, 'pt-BR'), at(root, `${RES}/values-pt-rBR/strings.xml`));
  assert.equal(f.pathForLocale(root, 'sr-Latn'), at(root, `${RES}/values-b+sr+Latn/strings.xml`));
  assert.equal(android.DEFAULT_PATH, 'app/src/main/res/values{qualifier}/strings.xml');
});

test('a custom pattern is used', (t) => {
  const root = tmpDir(t);
  const f = fmt('res/values{qualifier}/strings.xml');
  assert.equal(f.pathForLocale(root, 'en'), at(root, 'res/values/strings.xml'));
  assert.equal(f.pathForLocale(root, 'fr'), at(root, 'res/values-fr/strings.xml'));
});

for (const [locale, legacyDir] of [['he', 'values-iw'], ['id', 'values-in'], ['yi', 'values-ji']]) {
  test(`the legacy ISO folder ${legacyDir} is used when only it exists`, (t) => {
    const root = tmpDir(t);
    write(root, `${RES}/${legacyDir}/strings.xml`, resources(''));
    assert.equal(fmt().pathForLocale(root, locale), at(root, `${RES}/${legacyDir}/strings.xml`));
  });
}

test('the legacy fallback keeps the region and only applies when the modern file is missing', (t) => {
  const root = tmpDir(t);
  write(root, `${RES}/values-iw-rIL/strings.xml`, resources(''));
  assert.equal(fmt().pathForLocale(root, 'he-IL'), at(root, `${RES}/values-iw-rIL/strings.xml`));
  // with no legacy folder, the modern one is the answer, existing or not
  assert.equal(fmt().pathForLocale(root, 'id'), at(root, `${RES}/values-id/strings.xml`));
  // both exist: the modern one wins
  write(root, `${RES}/values-he/strings.xml`, resources(''));
  write(root, `${RES}/values-iw/strings.xml`, resources(''));
  assert.equal(fmt().pathForLocale(root, 'he'), at(root, `${RES}/values-he/strings.xml`));
});

test('pull writes into the legacy folder', (t) => {
  const root = sourceRoot(t, '    <string name="cancel">Cancel</string>');
  const legacy = write(root, `${RES}/values-iw/strings.xml`, resources('    <string name="cancel">x</string>'));
  pull(root, { cancel: 'ביטול' }, 'he');
  assert.deepEqual(texts(legacy), { cancel: 'ביטול' });
  assert.ok(!fs.existsSync(at(root, `${RES}/values-he`)));
});

// --- registry and pattern validation -----------------------------------------------------

test('android is a known format with the default path', () => {
  assert.ok(KNOWN_FORMATS.includes('android'));
  assert.equal(getFormat('android').name, 'android');
  assert.equal(getFormat('android').supportsPlurals, true);
  raises(() => getFormat('nonsense'), /android/);
});

for (const pattern of [
  '', 'values/strings.xml', 'values{qualifier}/{qualifier}.xml', 'values{qualifier}/strings.{locale}.xml',
  '{locale}/strings.xml', '/abs/values{qualifier}/strings.xml', '../values{qualifier}/strings.xml',
  'res\\values{qualifier}\\strings.xml', 'res/values{qualifier}/*.xml', 'res/values{qualifier}/strings.json',
]) {
  test(`bad pattern ${JSON.stringify(pattern)} is refused naming the pattern`, () => {
    assert.throws(
      () => getFormat('android', pattern, 'en'),
      (e) => {
        assert.ok(e instanceof ConfigError);
        assert.ok(!e.message.includes('Unknown format'));
        assert.ok(pattern ? e.message.includes(pyRepr(pattern)) : e.message.includes('path must be'));
        return true;
      },
    );
  });
}

test('the exact refusal texts for patterns', () => {
  const ex = "'app/src/main/res/values{qualifier}/strings.xml'";
  assert.throws(() => getFormat('android', '', 'en'), { message: `path must be a non-empty string such as ${ex}` });
  assert.throws(() => getFormat('android', '../x{qualifier}.xml', 'en'), {
    message: "path '../x{qualifier}.xml' must be relative to --dir, use '/' and never '..'",
  });
  assert.throws(() => getFormat('android', 'v-{locale}.xml', 'en'), {
    message: `path 'v-{locale}.xml': format 'android' uses {qualifier}, not {locale}; write ${ex}`,
  });
  assert.throws(() => getFormat('android', 'v.xml', 'en'), {
    message: `path 'v.xml' must contain {qualifier} exactly once, for example ${ex}`,
  });
  assert.throws(() => getFormat('android', 'v{qualifier}.json', 'en'), {
    message: "path 'v{qualifier}.json' must end in .xml",
  });
  assert.throws(() => getFormat('android', 'v{qualifier}/*.xml', 'en'), {
    message: "path 'v{qualifier}/*.xml': format 'android' reads one file per locale, no '*'",
  });
});

test('the locale pattern error says what to write', () => {
  raises(() => getFormat('android', 'res/values-{locale}/strings.xml', 'en'), /\{qualifier\}/);
});

test('source_path is still po only', () => {
  raises(() => getFormat('android', null, 'en', 'x.pot'), /source_path is only used by format 'po'/);
});

test('the path error for other formats mentions android', () => {
  raises(() => getFormat('docusaurus-code-json', 'x/{locale}.json', 'en'), /android/);
});

// --- push: keys and context --------------------------------------------------------------

test('scan reads every translatable string in file order', (t) => {
  const keys = fmt().scanSource(fixtureRoot(t), 'en').entries.map((e) => e.key);
  assert.deepEqual(keys, [
    'welcome', 'cancel', 'empty_state', 'quoted', 'escapes', 'at_sign', 'markup', 'html_cdata',
    'entities', 'price', 'seats_left', 'multiline', 'cart_items', 'trip_days', 'logout',
  ]);
});

test('context is the comment directly before the string', (t) => {
  const e = entries(fixtureRoot(t));
  assert.equal(e.welcome.context, "Greeting on the home screen. %1$s is the user's first name.");
  // two comments in a row are joined with a newline, stripped
  assert.equal(e.empty_state.context, "Shown when the user has no flights.\nKeep it short, it sits in a card.");
  assert.equal(e.cancel.context, null);
  assert.equal(e.logout.context, null);
});

test('a comment followed by another element is not carried over', (t) => {
  const root = sourceRoot(
    t,
    '    <!-- Items in the cart. -->\n' +
      '    <plurals name="p"><item quantity="one">%d</item></plurals>\n' +
      '    <!-- About the integer. -->\n' +
      '    <integer name="n">1</integer>\n' +
      '    <!-- Detached -->\n\n\n' +
      '    <string name="after">After</string>\n' +
      '    <string name="plain">Plain</string>',
  );
  const e = entries(root);
  assert.equal(e.after.context, 'Detached'); // only whitespace between: attached
  assert.equal(e.plain.context, null);
});

test('a comment before a skipped element does not land on the next string', (t) => {
  const root = sourceRoot(
    t,
    '    <!-- Only for the plural. -->\n' +
      '    <plurals name="p"><item quantity="one">%d</item></plurals>\n' +
      '    <string name="next">Next</string>',
  );
  assert.equal(entries(root).next.context, null);
});

test('every skipped kind is counted and named on stderr', (t) => {
  const cap = capture(t);
  fmt().scanSource(fixtureRoot(t), 'en');
  const err = cap.read();
  assert.ok(err.includes('values/strings.xml'));
  for (const label of ['1 <string-array>', '1 translatable="false"', '1 resource reference', '2 other resources']) {
    assert.ok(err.includes(label), err);
  }
  // the fixture's plural is pushed, so it is not "left alone"
  assert.ok(!err.includes('<plurals>'));
  assert.ok(err.includes("'app_name'")); // names are shown, up to three
  assert.equal(err.split('note:').length - 1, 1);
});

test('the exact left-alone note', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  fmt().scanSource(root, 'en');
  assert.equal(
    cap.read(),
    `note: ${at(root, SOURCE_REL)}: left alone 1 <string-array>, 1 translatable="false", 1 resource reference, 2 other resources: 'app_name', 'app_alias', 'colors' and 2 more\n`,
  );
});

test('skipped kinds never reach the keys', (t) => {
  const keys = new Set(Object.keys(entries(fixtureRoot(t))));
  for (const k of ['app_name', 'app_alias', 'colors', 'max_passengers', 'brand']) assert.ok(!keys.has(k), k);
});

test('resource references are skipped but an escaped at sign is text', (t) => {
  const cap = capture(t);
  const root = sourceRoot(
    t,
    '    <string name="ref">@string/other</string>\n' +
      '    <string name="attr">?attr/colorPrimary</string>\n' +
      '    <string name="spaced">  @string/other</string>\n' +
      '    <string name="mail">\\@handle</string>\n' +
      '    <string name="mid">write to me@example.com</string>',
  );
  const e = entries(root);
  assert.deepEqual(new Set(Object.keys(e)), new Set(['mail', 'mid']));
  assert.equal(e.mail.sourceText, '@handle');
  assert.ok(cap.read().includes('3 resource reference'));
});

test('empty strings are not pushed', (t) => {
  const root = sourceRoot(
    t,
    '    <string name="blank"></string>\n' +
      '    <string name="selfclosing"/>\n' +
      '    <string name="spaces">   </string>\n' +
      '    <string name="real">Real</string>',
  );
  assert.deepEqual(Object.keys(entries(root)), ['real']);
});

for (const [raw, expected] of [
  ["It\\'s", "It's"],
  ['Say \\"hi\\"', 'Say "hi"'],
  ['a\\nb', 'a\nb'],
  ['a\\tb', 'a\tb'],
  ['back \\\\ slash', 'back \\ slash'],
  ['\\@home', '@home'],
  ['\\?what', '?what'],
  ['\\u00e9\\u20AC', 'é€'],
  ['\\u0041BC', 'ABC'],
  ['drop the \\x backslash', 'drop the x backslash'],
  ['&lt;&gt;&amp;&apos;&#65;&#x42;', "<>&'AB"],
  ['\\&quot;quoted\\&quot;', '"quoted"'],
  ['&quot;  kept  &quot;', '  kept  '], // a bare quote starts quoted mode, as in aapt
  ['It&apos;s and It\\&apos;s', "It's and It's"],
  ['"  a   b  "', '  a   b  '],
  ['"It\'s quoted"', "It's quoted"],
  ['  leading and   inner\t\n  whitespace  collapses ', 'leading and inner whitespace collapses'],
  ['\n        Wrapped\n        over lines.\n    ', 'Wrapped over lines.'],
  ['a<!-- note -->b', 'ab'],
  ['<![CDATA[<b>x</b> & y]]>', '<b>x</b> & y'],
  ['<![CDATA[a &amp; b]]>', 'a &amp; b'],
  ["<![CDATA[it\\'s <i>fine</i>]]>", "it's <i>fine</i>"],
  [
    'Hi <b>there</b> <xliff:g id="n"  example="3">%1$s</xliff:g>',
    'Hi <b>there</b> <xliff:g id="n"  example="3">%1$s</xliff:g>',
  ],
  ['<a href="x?a=1&amp;b=2">link</a>', '<a href="x?a=1&amp;b=2">link</a>'],
]) {
  test(`text is decoded by aapt's rules: ${JSON.stringify(raw)}`, (t) => {
    const root = sourceRoot(t, `    <string name="k">${raw}</string>`);
    assert.equal(entries(root).k.sourceText, expected);
  });
}

test("a tag's text is still processed like other text", (t) => {
  const root = sourceRoot(t, "    <string name=\"k\">Don\\'t <b>stop\\n</b> now</string>");
  assert.equal(entries(root).k.sourceText, "Don't <b>stop\n</b> now");
});

test('fixture texts for the trickiest strings', (t) => {
  const e = entries(fixtureRoot(t));
  assert.equal(e.quoted.sourceText, '  Keep   these  spaces  ');
  assert.equal(e.empty_state.sourceText, "You haven't booked anything yet.");
  assert.equal(e.escapes.sourceText, 'Line one\nLine two\tTabbed "quoted" \\ back @home ?what é');
  assert.equal(e.entities.sourceText, 'Fish & chips <3 © €');
  assert.equal(e.multiline.sourceText, 'This text is wrapped over several lines.');
  assert.equal(
    e.html_cdata.sourceText,
    '<b>Bold</b> and <a href="https://example.com/a?b=1&c=2">a link</a>',
  );
  assert.equal(e.welcome.sourceText, 'Welcome back, <xliff:g id="name" example="Ana">%1$s</xliff:g>!');
  assert.equal(e.markup.sourceText, 'Read the <b>terms</b> and <i>privacy</i> notice, <u>now</u>.');
});

test('a CRLF BOM source reads the same', (t) => {
  const root = fixtureRoot(t);
  const src = at(root, SOURCE_REL);
  const plain = entries(root);
  fs.writeFileSync(src, Buffer.concat([BOM, replaceBytes(bytes(src), '\n', '\r\n')]));
  const crlf = entries(root);
  const view = (m, f) => Object.fromEntries(Object.entries(m).map(([k, e]) => [k, e[f]]));
  assert.deepEqual(view(crlf, 'sourceText'), view(plain, 'sourceText'));
  assert.deepEqual(view(crlf, 'context'), view(plain, 'context'));
});

test('a missing source file is an empty scan', (t) => {
  assert.deepEqual(fmt().scanSource(tmpDir(t), 'en').entries, []);
});

// --- pull: byte stability ----------------------------------------------------------------

test('a pull of unchanged texts leaves the file byte identical', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  fs.utimesSync(de(root), 1, 1);
  pull(root, ownTexts(root));
  assert.deepEqual(bytes(de(root)), before);
  assert.equal(fs.statSync(de(root), { bigint: true }).mtimeNs, 1_000_000_000n); // not even rewritten
  assert.deepEqual(fs.readdirSync(path.dirname(de(root))).filter((n) => /^\..*tmp$/.test(n)), []);
});

test('unchanged texts are byte identical with CRLF and a BOM', (t) => {
  const root = fixtureRoot(t);
  const data = Buffer.concat([BOM, replaceBytes(bytes(de(root)), '\n', '\r\n')]);
  fs.writeFileSync(de(root), data);
  pull(root, ownTexts(root));
  assert.deepEqual(bytes(de(root)), data);
});

test('a different encoding of the same text is not rewritten', (t) => {
  // `Wei&#223;` and `Weiß` decode to the same text: nothing to change, nothing rewritten.
  const root = fixtureRoot(t);
  write(root, DE_REL, resources('    <string name="cancel">Wei&#223;</string>\n    <string name="logout">Abmelden</string>'));
  const before = bytes(de(root));
  pull(root, { cancel: 'Weiß' });
  assert.deepEqual(bytes(de(root)), before);
});

test('changing one string changes exactly one line', (t) => {
  const root = fixtureRoot(t);
  const before = lines(de(root));
  const tr = ownTexts(root);
  tr.cancel = 'Stornieren';
  pull(root, tr);
  const after = lines(de(root));
  assert.equal(after.length, before.length);
  const changed = before.map((b, i) => [b, after[i]]).filter(([b, a]) => b !== a);
  assert.deepEqual(changed, [['  <string name="cancel" >Abbrechen</string >', '  <string name="cancel" >Stornieren</string >']]);
});

test('comments, attribute order and untouched elements survive', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { logout: 'Ausloggen' });
  assert.deepEqual(bytes(de(root)), replaceBytes(before, '>Abmelden<', '>Ausloggen<'));
});

test('a self-closing string gets its text', (t) => {
  const root = sourceRoot(t, '    <string name="cancel">Cancel</string>');
  write(root, DE_REL, resources('    <string name="cancel" />'));
  pull(root, { cancel: 'Abbrechen' });
  assert.ok(bytes(de(root)).includes('<string name="cancel">Abbrechen</string>'));
  assert.deepEqual(texts(de(root)), { cancel: 'Abbrechen' });
});

test('an empty translation or a non-string is skipped and counted', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { cancel: '', logout: null, welcome: '   ' });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes('left 3 key(s) unwritten'));
});

test('translations for non-strings are skipped and counted', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { app_name: 'X', cart_items: 'y', app_alias: 'z', colors: 'c', nowhere: 'n' });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes('left 5 key(s) unwritten'));
});

test('the exact unwritten warning', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { app_name: 'X', zz: 'n' });
  assert.equal(
    cap.read().split('\n')[0],
    "warning: de: left 2 key(s) unwritten: no matching translatable <string> or <plurals> in " +
      `${de(root)} or the source file, or the translation was empty ('app_name', 'zz'). ` +
      'Fix the file, then run pull --full to fetch them again.',
  );
});

test('a pull notes what the target leaves alone', (t) => {
  const cap = capture(t);
  pull(fixtureRoot(t), { cancel: 'Stornieren' });
  const err = cap.read();
  assert.ok(err.includes('1 translatable="false"') && !err.includes('<plurals>'));
});

test('writing to the source locale is refused with a warning', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(at(root, SOURCE_REL));
  fmt().writeTranslations(root, 'en', asMap({ cancel: 'Abort' }), {});
  assert.deepEqual(bytes(at(root, SOURCE_REL)), before);
  assert.equal(cap.read(), `warning: en is the source locale; nothing written to ${at(root, SOURCE_REL)}\n`);
  assert.deepEqual(fs.readdirSync(at(root, RES)).sort(), ['values', 'values-de', 'values-pl', 'values-sl']);
});

// --- pull: escaping on the way out -------------------------------------------------------

test('a French apostrophe is written escaped', (t) => {
  const root = fixtureRoot(t);
  pull(root, { empty_state: "Vous n'avez encore rien réservé." }, 'fr');
  const data = utf8(fr(root));
  assert.ok(data.includes("Vous n\\'avez encore rien réservé."));
  assert.ok(!data.includes("n'avez"));
  assert.equal(texts(fr(root)).empty_state, "Vous n'avez encore rien réservé.");
});

for (const text of [
  "It's", 'Say "hi"', 'Line\nbreak\tand tab', 'back \\ slash', '@mention first', '?question first',
  'Fish & chips <3', '5 > 3 and a < b', '  leading and trailing  ', 'two  spaces   inside',
  'trailing space ', 'ünïcödé € and 😀', 'Read the <b>terms</b> now',
]) {
  test(`written text decodes back to the same text: ${JSON.stringify(text)}`, (t) => {
    const root = sourceRoot(
      t,
      text.includes('<b>') ? '    <string name="k">Read the <b>terms</b> now</string>' : '    <string name="k">Source</string>',
    );
    pull(root, { k: text }, 'fr');
    assert.deepEqual(texts(fr(root)), { k: text });
  });
}

test('XML special characters are escaped and the file stays well formed', (t) => {
  const root = sourceRoot(t, '    <string name="k">Source</string>');
  pull(root, { k: 'A & B <3' }, 'fr');
  assert.ok(utf8(fr(root)).includes('A &amp; B &lt;3'));
  android.load(fr(root)); // parses
});

test('a leading at sign is written escaped', (t) => {
  const root = sourceRoot(t, '    <string name="k">Source</string>');
  pull(root, { k: '@home' }, 'fr');
  assert.ok(utf8(fr(root)).includes('>\\@home<'));
});

test('CDATA stays CDATA', (t) => {
  const root = fixtureRoot(t);
  write(root, DE_REL, resources(
    '    <string name="html_cdata"><![CDATA[<b>Alt</b>]]></string>\n    <string name="cancel">Abbrechen</string>'));
  const text = '<b>Fett</b> und <a href="https://example.com/a?b=1&c=2">ein Link</a> it\'s';
  pull(root, { html_cdata: text });
  const data = utf8(de(root));
  assert.ok(data.includes(
    '<string name="html_cdata"><![CDATA[<b>Fett</b> und <a href=\\"https://example.com/a?b=1&c=2\\">ein Link</a> it\\\'s]]></string>'));
  assert.ok(!data.includes('&amp;'));
  assert.equal(texts(de(root)).html_cdata, text);
});

test('a CDATA translation containing the terminator is refused', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  write(root, DE_REL, resources('    <string name="html_cdata"><![CDATA[<b>Alt</b>]]></string>'));
  const before = bytes(de(root));
  pull(root, { html_cdata: '<b>x ]]> y</b> and <a href="https://example.com/a?b=1&c=2">l</a>' });
  assert.deepEqual(bytes(de(root)), before);
  const err = cap.read();
  assert.ok(err.includes("'html_cdata'"));
  assert.ok(err.includes("refused 1 translation(s) that cannot be written as valid Android XML: 'html_cdata' (contains ]]>, which cannot sit in CDATA)"));
});

test('inline tags are written verbatim, not escaped', (t) => {
  const root = fixtureRoot(t);
  pull(root, { welcome: 'Willkommen zurück, <xliff:g id="name" example="Ana">%1$s</xliff:g>, schön!' });
  assert.ok(utf8(de(root)).includes(
    'tools:ignore="PluralsCandidate"   name="welcome">Willkommen zurück, <xliff:g id="name" example="Ana">%1$s</xliff:g>, schön!</string>'));
});

// --- pull: refusal -----------------------------------------------------------------------

test('a dropped placeholder is refused with the key named and the others are written', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = lines(de(root));
  pull(root, {
    welcome: 'Willkommen zurück, <xliff:g id="name" example="Ana"></xliff:g>!',
    cancel: 'Stornieren',
  });
  const err = cap.read();
  assert.ok(err.includes('refused 1 translation(s)'));
  assert.ok(err.includes("'welcome'") && err.includes('%1$s'));
  const after = lines(de(root));
  const changed = before.map((b, i) => [b, after[i]]).filter(([b, a]) => b !== a).map(([, a]) => a);
  assert.deepEqual(changed, ['  <string name="cancel" >Stornieren</string >']);
});

test('the exact refusal warning', (t) => {
  const cap = capture(t);
  pull(fixtureRoot(t), { welcome: 'Willkommen zurück, %1$s!', cancel: 'x %s' });
  assert.equal(
    cap.read().split('\n').filter((l) => l.includes('refused'))[0],
    "warning: de: refused 2 translation(s) that drop or add a placeholder or tag: 'welcome' (missing </xliff:g>, missing <xliff:g id=\"name\" example=\"Ana\">), 'cancel' (extra %s)",
  );
});

test('a dropped xliff:g is refused with the key named', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { welcome: 'Willkommen zurück, %1$s!', logout: 'Ausloggen' });
  const err = cap.read();
  assert.ok(err.includes("'welcome'") && err.includes('xliff:g'));
  assert.deepEqual(bytes(de(root)), replaceBytes(before, '>Abmelden<', '>Ausloggen<'));
});

test('an extra placeholder is refused', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { cancel: 'Abbrechen %s' });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes("'cancel'"));
});

test('reordered placeholders are fine', (t) => {
  const root = fixtureRoot(t);
  const text = '<xliff:g id="flight" example="VA 123">%2$s</xliff:g> hat %1$d Plätze';
  pull(root, { seats_left: text });
  assert.equal(ownTexts(root).seats_left, text);
});

test('formatted="false" skips the placeholder check', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { price: 'Nur 100%s davon', cancel: 'Abbrechen %s' });
  const err = cap.read();
  assert.equal(ownTexts(root).price, 'Nur 100%s davon');
  assert.ok(!err.includes("'price'"));
  assert.ok(err.includes("'cancel'")); // the same text on a formatted string is refused
});

test('a French percent with a space is not a placeholder', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { cancel: 'Annuler 100 % de la réservation' });
  assert.equal(ownTexts(root).cancel, 'Annuler 100 % de la réservation');
  assert.ok(!cap.read().includes('refused'));
});

test('a literal double percent is not a placeholder', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">100%% sure</string>');
  pull(root, { k: '100%% sicher' }, 'de');
  assert.deepEqual(texts(at(root, DE_REL)), { k: '100%% sicher' });
  assert.ok(!cap.read().includes('refused'));
});

test('tags that cross are refused with the key named', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  write(root, DE_REL, resources(
    '    <string name="markup">Lies die <b>Bedingungen</b> und <i>Datenschutz</i> <u>jetzt</u>.</string>'));
  const before = bytes(de(root));
  pull(root, { markup: 'Lies die <b>Bedingungen und <i>Datenschutz</b> hinweis</i> <u>jetzt</u>.' });
  assert.deepEqual(bytes(de(root)), before);
  const err = cap.read();
  assert.ok(err.includes("'markup'") && err.includes('refused'));
  assert.ok(err.includes("'markup' (tags are not properly nested)"));
});

test('a dropped or added HTML tag is refused', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  write(root, DE_REL, resources(
    '    <string name="markup">Lies die <b>Bedingungen</b> und <i>Datenschutz</i> <u>jetzt</u>.</string>'));
  const before = bytes(de(root));
  pull(root, { markup: 'Lies die Bedingungen und <i>Datenschutz</i> <u>jetzt</u>.' });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes("'markup'"));
});

test('a refused key is not created in a new file', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, { welcome: 'Bonjour !', cancel: 'Annuler' }, 'fr');
  assert.deepEqual(texts(fr(root)), { cancel: 'Annuler' });
  assert.ok(cap.read().includes("'welcome'"));
});

// --- pull: placement and file creation ---------------------------------------------------

test('a missing key goes after the nearest preceding source key with its indent', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { empty_state: 'Du hast noch nichts gebucht.' });
  const anchor = '  <string name="cancel" >Abbrechen</string >';
  assert.deepEqual(
    bytes(de(root)),
    replaceBytes(before, anchor, `${anchor}\n  <string name="empty_state">Du hast noch nichts gebucht.</string>`),
  );
});

test('several missing keys keep the source order', (t) => {
  const root = fixtureRoot(t);
  pull(root, {
    markup: 'Lies die <b>Bedingungen</b> und <i>Datenschutz</i>, <u>jetzt</u>.',
    empty_state: 'Noch nichts.',
    quoted: '"  Behalte   das  "',
  });
  const names = [...android.load(de(root)).strings().keys()];
  assert.equal(names.indexOf('cancel') + 1, names.indexOf('empty_state'));
  assert.ok(names.indexOf('empty_state') < names.indexOf('quoted'));
  assert.ok(names.indexOf('quoted') < names.indexOf('markup'));
  assert.ok(names.indexOf('markup') < names.indexOf('seats_left'));
});

test('a key with no preceding key in the target goes after the resources tag', (t) => {
  const root = sourceRoot(t, '    <string name="first">First</string>\n    <string name="second">Second</string>');
  write(root, DE_REL, resources('      <string name="second">Zweite</string>'));
  pull(root, { first: 'Erste' });
  const data = utf8(de(root));
  assert.ok(data.indexOf('name="first"') < data.indexOf('name="second"'));
  assert.ok(data.includes('\n      <string name="first">Erste</string>\n      <string name="second">'));
});

test('an inserted key uses CRLF and keeps the BOM', (t) => {
  const root = fixtureRoot(t);
  fs.writeFileSync(de(root), Buffer.concat([BOM, replaceBytes(bytes(de(root)), '\n', '\r\n')]));
  pull(root, { empty_state: 'Noch nichts.' });
  const data = bytes(de(root));
  assert.ok(data.subarray(0, 3).equals(BOM));
  assert.ok(!replaceBytes(data, '\r\n', '').includes('\n'));
  assert.ok(data.includes('>Abbrechen</string >\r\n  <string name="empty_state">Noch nichts.</string>\r\n'));
});

test('an inserted key carries only the formatted attribute', (t) => {
  const root = fixtureRoot(t);
  pull(root, { price: 'Nur 100% davon' });
  const data = utf8(de(root));
  assert.ok(data.includes('<string name="price" formatted="false">Nur 100% davon</string>'));
  pull(root, { welcome: 'Hallo <xliff:g id="name" example="Ana">%1$s</xliff:g>' });
  assert.ok(!data.split('name="price"')[1].split('\n')[0].includes('tools:'));
});

test('a missing target is created from the source with untranslated strings omitted', (t) => {
  const root = fixtureRoot(t);
  const src = bytes(at(root, SOURCE_REL));
  pull(root, {
    welcome: 'Bienvenue, <xliff:g id="name" example="Ana">%1$s</xliff:g> !',
    cancel: 'Annuler',
    logout: 'Se déconnecter',
    app_name: 'Voltair FR',
    cart_items: 'x',
    max_passengers: 'y',
  }, 'fr');
  const data = bytes(fr(root));
  const text = data.toString('utf-8');
  // the prolog and the root start tag, namespaces included, are the source's
  const prolog = src.subarray(0, src.indexOf('\n\n    <!--'));
  assert.ok(data.subarray(0, prolog.length).equals(prolog));
  assert.ok(text.startsWith('<?xml version="1.0" encoding="utf-8"?>'));
  assert.ok(text.includes('xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2"'));
  assert.ok(text.includes('xmlns:tools="http://schemas.android.com/tools"'));
  // translated strings keep their start tag (tools: attribute) and attached comment
  assert.ok(text.includes(
    "<!-- Greeting on the home screen. %1$s is the user's first name. -->\n" +
      '    <string name="welcome" tools:ignore="PluralsCandidate">Bienvenue, ' +
      '<xliff:g id="name" example="Ana">%1$s</xliff:g> !</string>'));
  assert.ok(text.endsWith('</string>\n</resources>\n'));
  assert.deepEqual(Object.keys(texts(fr(root))), ['welcome', 'cancel', 'logout']);
  // nothing untranslated, nothing that is not a string
  for (const gone of [
    'app_name', 'app_alias', 'cart_items', 'colors', 'max_passengers', 'brand', 'empty_state',
    'Shown when the user has no flights', '<plurals', '<string-array', '<integer', '<color',
  ]) assert.ok(!text.includes(gone), gone);
});

test('a created target with a CRLF source keeps CRLF', (t) => {
  const root = fixtureRoot(t);
  const src = at(root, SOURCE_REL);
  fs.writeFileSync(src, Buffer.concat([BOM, replaceBytes(bytes(src), '\n', '\r\n')]));
  pull(root, { cancel: 'Annuler' }, 'fr');
  const data = bytes(fr(root));
  assert.ok(data.subarray(0, 3).equals(BOM));
  assert.ok(!replaceBytes(data, '\r\n', '').includes('\n'));
  assert.deepEqual(texts(fr(root)), { cancel: 'Annuler' });
});

test('a created target keeps CDATA as CDATA', (t) => {
  const root = fixtureRoot(t);
  pull(root, { html_cdata: '<b>Gras</b> et <a href="https://example.com/a?b=1&c=2">lien</a> l\'ami' }, 'fr');
  assert.ok(utf8(fr(root)).includes(
    '<![CDATA[<b>Gras</b> et <a href=\\"https://example.com/a?b=1&c=2\\">lien</a> l\\\'ami]]>'));
});

test('nothing translated creates no file and no directory', (t) => {
  const root = fixtureRoot(t);
  pull(root, { app_name: 'x', cart_items: 'y', unknown: 'z', cancel: '' }, 'fr');
  assert.ok(!fs.existsSync(at(root, `${RES}/values-fr`)));
});

test('an empty target file is created from the source', (t) => {
  const root = fixtureRoot(t);
  write(root, `${RES}/values-fr/strings.xml`, Buffer.alloc(0));
  pull(root, { cancel: 'Annuler' }, 'fr');
  assert.deepEqual(texts(fr(root)), { cancel: 'Annuler' });
});

test('a region locale creates the right folder', (t) => {
  const root = fixtureRoot(t);
  pull(root, { cancel: 'Cancelar' }, 'pt-BR');
  pull(root, { cancel: 'Otkazi' }, 'sr-Latn');
  assert.deepEqual(texts(at(root, `${RES}/values-pt-rBR/strings.xml`)), { cancel: 'Cancelar' });
  assert.deepEqual(texts(at(root, `${RES}/values-b+sr+Latn/strings.xml`)), { cancel: 'Otkazi' });
});

test('no source and no target writes nothing', (t) => {
  const cap = capture(t);
  const root = tmpDir(t);
  pull(root, { cancel: 'Annuler' }, 'fr');
  assert.deepEqual(fs.readdirSync(root), []);
  assert.equal(
    cap.read(),
    `warning: fr: ${fr(root)} does not exist and there is no source file to create it from; nothing written\n`,
  );
});

// --- DOCTYPE, encoding, malformed --------------------------------------------------------

test('a DOCTYPE in the source is refused on push', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, BILLION_LAUGHS);
  raises(() => fmt().scanSource(root, 'en'), /DOCTYPE.*|strings\.xml/s);
  assert.throws(() => fmt().scanSource(root, 'en'), {
    message: `${at(root, SOURCE_REL)}: DOCTYPE/entity declarations are refused (a real strings.xml has none)`,
  });
});

for (const prolog of ['<!DOCTYPE resources>\n', '<!DOCTYPE resources [<!ENTITY a "b">]>\n', '<!ENTITY a "b">\n']) {
  test(`any DOCTYPE or entity declaration is refused: ${JSON.stringify(prolog)}`, (t) => {
    const root = path.join(tmpDir(t), 'p');
    write(root, SOURCE_REL, `${prolog}<resources><string name='a'>A</string></resources>\n`);
    raises(() => fmt().scanSource(root, 'en'), /DOCTYPE|ENTITY/);
  });
}

test('a DOCTYPE in the target is refused on pull and the file is left alone', (t) => {
  const root = fixtureRoot(t);
  write(root, DE_REL, BILLION_LAUGHS);
  raises(() => pull(root, { cancel: 'Abbrechen' }), /DOCTYPE/);
  assert.equal(utf8(de(root)), BILLION_LAUGHS);
});

test('a DOCTYPE in the source is refused on pull', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, BILLION_LAUGHS);
  raises(() => pull(root, { x: 'y' }, 'fr'), /DOCTYPE/);
  assert.ok(!fs.existsSync(at(root, `${RES}/values-fr`)));
});

test('a non-UTF-8 declared encoding is refused naming the file', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, '<?xml version="1.0" encoding="ISO-8859-1"?>\n<resources><string name="a">A</string></resources>\n');
  assert.throws(() => fmt().scanSource(root, 'en'), {
    message: `${at(root, SOURCE_REL)}: the XML declaration says encoding='ISO-8859-1'; taia-strings reads UTF-8 strings.xml files only`,
  });
});

test('UTF-8 declared in any case is accepted', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, "<?xml version='1.0' encoding='UTF-8'?>\n<resources><string name='a'>A</string></resources>\n");
  assert.deepEqual(fmt().scanSource(root, 'en').entries.map((e) => e.key), ['a']);
});

for (const enc of ['utf8', 'UTF_8']) {
  test(`encoding=${enc} is refused: expat would reject the first non-ASCII byte a pull writes`, (t) => {
    const root = path.join(tmpDir(t), 'p');
    write(root, SOURCE_REL, `<?xml version="1.0" encoding="${enc}"?>\n<resources><string name="a">A</string></resources>\n`);
    assert.throws(() => fmt().scanSource(root, 'en'), {
      message: `${at(root, SOURCE_REL)}: the XML declaration says encoding='${enc}'; taia-strings reads UTF-8 strings.xml files only`,
    });
  });
}

test('a character reference with leading zeros past eight digits is read, as expat does', (t) => {
  const root = sourceRoot(t, '<string name="a">&#00000000065;&#x00000000042;</string>');
  assert.equal(entries(root).a.sourceText, 'AB');
});

for (const [label, data] of [
  ['a stray byte', Buffer.concat([Buffer.from('<?xml version="1.0" encoding="utf-8"?><resources><string name="a">'), Buffer.from([0xe9]), Buffer.from('</string></resources>')])],
  ['a UTF-16 BOM', Buffer.from([0xff, 0xfe, 0x3c, 0x00, 0x72, 0x00, 0x2f, 0x00, 0x3e, 0x00])],
]) {
  test(`bytes that are not UTF-8 are refused: ${label}`, (t) => {
    const root = path.join(tmpDir(t), 'p');
    write(root, SOURCE_REL, data);
    assert.throws(() => fmt().scanSource(root, 'en'), (e) => {
      assert.ok(e instanceof ConfigError);
      assert.ok(e.message.includes('strings.xml') && e.message.includes('UTF-8'), e.message);
      return true;
    });
  });
}

test('malformed XML is refused naming the file and line', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n<string name="a">A</resources>\n');
  assert.throws(() => fmt().scanSource(root, 'en'), {
    message: `${at(root, SOURCE_REL)}:3: not well-formed XML (mismatched tag: line 3, column 20)`,
  });
});

test('a malformed target is refused on pull and left alone', (t) => {
  const root = fixtureRoot(t);
  write(root, DE_REL, '<resources><string name="cancel">Abbrechen</resources>');
  const before = bytes(de(root));
  raises(() => pull(root, { cancel: 'Stornieren' }), new RegExp(de(root).replace(/[+.]/g, '\\$&')));
  assert.deepEqual(bytes(de(root)), before);
});

test('the root must be resources', (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, '<?xml version="1.0"?><manifest/>');
  assert.throws(() => fmt().scanSource(root, 'en'), {
    message: `${at(root, SOURCE_REL)}: the root element is <manifest>, expected <resources>`,
  });
});

test('a duplicate string name is refused', (t) => {
  const root = sourceRoot(t, '    <string name="a">A</string>\n    <string name="a">B</string>');
  assert.throws(() => fmt().scanSource(root, 'en'), {
    message: `${at(root, SOURCE_REL)}: duplicate <string name='a'>; aapt rejects this`,
  });
});

test('a string without a name is refused', (t) => {
  const root = sourceRoot(t, '    <string>A</string>');
  assert.throws(() => fmt().scanSource(root, 'en'), {
    message: `${at(root, SOURCE_REL)}: a <string> without a name attribute`,
  });
});

test('expat-style well-formedness errors carry the same prefix and line as Python', (t) => {
  const cases = [
    ['<resources>\n<string name="a">&foo;</string></resources>', 2, 'undefined entity: line 2, column 17'],
    ['<resources>\n<string name="a">A & B</string></resources>', 2, 'not well-formed (invalid token): line 2, column 20'],
    ['<resources><string name="a" name="b">A</string></resources>', 1, 'duplicate attribute: line 1, column 28'],
    ['<resources/>\n<x/>', 2, 'junk after document element: line 2, column 0'],
    ['<resources>\n<string name=a>A</string></resources>', 2, 'not well-formed (invalid token): line 2, column 13'],
    ['<resources>\n<string name="a"', 2, 'unclosed token: line 2, column 0'],
    ['', 1, 'no element found: line 1, column 0'],
    ['<resources>\n<!-- a -- b -->', 2, 'not well-formed (invalid token): line 2, column 9'],
  ];
  for (const [body, line, detail] of cases) {
    const root = path.join(tmpDir(t), 'p');
    write(root, SOURCE_REL, body);
    assert.throws(() => fmt().scanSource(root, 'en'), {
      message: `${at(root, SOURCE_REL)}:${line}: not well-formed XML (${detail})`,
    });
  }
});

// --- the CLI end to end ------------------------------------------------------------------

/** The fixture without its `<plurals>` (the JavaScript fake server has no plural support). */
function plainFixture(t) {
  const root = fixtureRoot(t);
  for (const rel of [SOURCE_REL, DE_REL]) {
    const file = at(root, rel);
    fs.writeFileSync(file, utf8(file).replace(/\n*(?: *<!--[^>]*-->\n)? *<plurals[\s\S]*?<\/plurals>\n/g, '\n'));
  }
  for (const loc of ['sl', 'pl']) fs.rmSync(at(root, `${RES}/values-${loc}`), { recursive: true });
  return root;
}

async function cliScene(t, root) {
  const fake = await startFake(t);
  const env = {
    TAIA_API_KEY: API_KEY,
    TAIA_PROJECT_ID: PROJECT_ID,
    TAIA_BASE_URL: fake.baseUrl,
    TAIA_STRINGS_DIR: root,
  };
  return { fake, env, run: (argv, opts = {}, extra = {}) => runCli(argv, { ...env, ...extra }, opts) };
}
const serverKeys = (fake) => [...fake.state.project(PROJECT_ID).segments.keys()].sort();

test('CLI push sends the keys with context and names the skipped kinds', async (t) => {
  const root = plainFixture(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'android', '--json']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(serverKeys(fake), Object.keys(entries(root)).sort());
  const segs = fake.state.project(PROJECT_ID).segments;
  assert.equal(segs.get('welcome').sourceText, 'Welcome back, <xliff:g id="name" example="Ana">%1$s</xliff:g>!');
  assert.equal(segs.get('welcome').context, "Greeting on the home screen. %1$s is the user's first name.");
  assert.equal(segs.get('empty_state').sourceText, "You haven't booked anything yet.");
  for (const label of ['<string-array>', 'translatable="false"', 'resource reference', 'other resources']) {
    assert.ok(r.stderr.includes(label), r.stderr);
  }
  assert.ok(!r.stderr.includes('<plurals>'));
});

test('pushing twice creates nothing new', async (t) => {
  const root = plainFixture(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'android', '--json'])).exitCode, 0);
  const second = await run(['push', '--format', 'android', '--json']);
  assert.equal(second.exitCode, 0, second.stderr);
  assert.equal(second.json().created, 0);
});

test('CLI round trip: push then pull every key back unchanged', async (t) => {
  const root = plainFixture(t);
  // a copy of values/ is the German file, every string "translated" with its own source
  write(root, DE_REL, bytes(at(root, SOURCE_REL)));
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'android'])).exitCode, 0);
  const sourceTexts = Object.fromEntries(fmt().scanSource(root, 'en').entries.filter((e) => !e.forms).map((e) => [e.key, e.sourceText]));
  for (const [key, text] of Object.entries(sourceTexts)) fake.setTranslation(PROJECT_ID, key, 'de', text, 'approved');
  const before = bytes(de(root));
  const r = await run(['pull', '--format', 'android', '--locale', 'de', '--full']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(!r.stderr.includes('refused'));
  assert.deepEqual(texts(de(root)), sourceTexts);
  assert.deepEqual(bytes(de(root)), before);
});

test('CLI round trip of changed texts into a new locale', async (t) => {
  const root = plainFixture(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'fr');
  assert.equal((await run(['push', '--format', 'android'])).exitCode, 0);
  const sourceTexts = Object.fromEntries(fmt().scanSource(root, 'en').entries.filter((e) => !e.forms).map((e) => [e.key, e.sourceText]));
  for (const [key, text] of Object.entries(sourceTexts)) fake.setTranslation(PROJECT_ID, key, 'fr', `T:${text}`, 'approved');
  const r = await run(['pull', '--format', 'android', '--locale', 'fr']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(!r.stderr.includes('refused'), r.stderr);
  assert.deepEqual(texts(fr(root)), Object.fromEntries(Object.entries(sourceTexts).map(([k, v]) => [k, `T:${v}`])));
  // the apostrophe is written escaped, never raw
  assert.ok(utf8(fr(root)).includes("T:You haven\\'t booked"));
});

test('CLI pull refuses a bad translation and still writes the rest', async (t) => {
  const root = plainFixture(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['push', '--format', 'android'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'welcome', 'de', 'Willkommen!', 'approved');
  fake.setTranslation(PROJECT_ID, 'cancel', 'de', 'Stornieren', 'approved');
  const r = await run(['pull', '--format', 'android', '--locale', 'de']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.ok(r.stderr.includes("'welcome'") && r.stderr.includes('refused'));
  const tx = ownTexts(root);
  assert.equal(tx.cancel, 'Stornieren');
  assert.ok(tx.welcome.startsWith('Willkommen zurück'));
});

test('CLI pull to a regional locale uses the qualifier folder', async (t) => {
  const root = plainFixture(t);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'pt-BR');
  assert.equal((await run(['push', '--format', 'android'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'cancel', 'pt-BR', 'Cancelar', 'approved');
  const r = await run(['pull', '--format', 'android', '--locale', 'pt-BR']);
  assert.equal(r.exitCode, 0, r.stderr);
  assert.deepEqual(texts(at(root, `${RES}/values-pt-rBR/strings.xml`)), { cancel: 'Cancelar' });
});

test('CLI with a custom path from TOML', async (t) => {
  const root = path.join(tmpDir(t), 'proj');
  write(root, 'res/values/strings.xml', resources('    <string name="cancel">Cancel</string>'));
  fs.writeFileSync(path.join(root, 'taia-strings.toml'), 'format = "android"\npath = "res/values{qualifier}/strings.xml"\n');
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const push = await run(['push', '--json'], { cwd: root });
  assert.equal(push.exitCode, 0, push.stderr);
  assert.deepEqual(serverKeys(fake), ['cancel']);
  fake.setTranslation(PROJECT_ID, 'cancel', 'de', 'Abbrechen', 'approved');
  const pullR = await run(['pull', '--locale', 'de'], { cwd: root });
  assert.equal(pullR.exitCode, 0, pullR.stderr);
  assert.deepEqual(texts(at(root, 'res/values-de/strings.xml')), { cancel: 'Abbrechen' });
});

test('CLI a bad path pattern in TOML is an error', async (t) => {
  const root = tmpDir(t);
  fs.writeFileSync(path.join(root, 'taia-strings.toml'), 'format = "android"\npath = "res/values/strings.xml"\n');
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push'], { cwd: root });
  assert.notEqual(r.exitCode, 0);
  assert.ok(r.stderr.includes('{qualifier}'));
  assert.deepEqual(serverKeys(fake), []);
});

test('CLI a DOCTYPE source fails push and sends nothing', async (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, BILLION_LAUGHS);
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'android']);
  assert.notEqual(r.exitCode, 0);
  assert.ok(r.stderr.includes('DOCTYPE'));
  assert.deepEqual(serverKeys(fake), []);
});

test('CLI a non-UTF-8 source fails push naming the file', async (t) => {
  const root = path.join(tmpDir(t), 'p');
  write(root, SOURCE_REL, '<?xml version="1.0" encoding="ISO-8859-1"?><resources><string name="a">A</string></resources>');
  const { fake, run } = await cliScene(t, root);
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'android']);
  assert.notEqual(r.exitCode, 0);
  assert.ok(r.stderr.includes('strings.xml') && r.stderr.includes('ISO-8859-1'));
  assert.deepEqual(serverKeys(fake), []);
});

test('CLI a plural key from the export is written by the Android format', async (t) => {
  // The JavaScript fake has no plural support; hand the format what `pull` hands it.
  const root = fixtureRoot(t);
  pull(root, {}, 'sl', { cart_items: { one: '%d a', two: '%d b', few: '%d c', other: '%d d' } });
  const sl = at(root, `${RES}/values-sl/strings.xml`);
  assert.deepEqual(itemsOf(sl, 'cart_items'), { one: '%d a', two: '%d b', few: '%d c', other: '%d d' });
});

// --- review round 1 ----------------------------------------------------------------------

const CDATA_LINK =
  '    <string name="html"><![CDATA[<b>Bold</b> and <a href=\\"https://example.com/?a=1&b=2\\">a link</a> %d]]></string>';

test('CDATA HTML is not written as markup into a plain target', (t) => {
  const root = sourceRoot(t, '    <string name="html"><![CDATA[<b>Bold</b> %d]]></string>');
  write(root, DE_REL, resources('    <string name="html">Alt %d</string>'));
  pull(root, { html: '<b>Fett</b> %d' });
  const data = utf8(de(root));
  assert.ok(data.includes('<string name="html"><![CDATA[<b>Fett</b> %d]]></string>'));
  assert.ok(!data.includes('<string name="html"><b>'));
});

test('a CDATA link with an ampersand is written, not refused', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, CDATA_LINK);
  write(root, DE_REL, resources('    <string name="html">Alt %d</string>'));
  const text = '<b>Fett</b> und <a href="https://example.com/?a=1&b=2">ein Link</a> %d';
  pull(root, { html: text });
  assert.ok(!cap.read().includes('refused'));
  assert.ok(utf8(de(root)).includes('<![CDATA[<b>Fett</b>'));
  assert.equal(texts(de(root)).html, text);
});

test('product variants are skipped and named, not a duplicate', (t) => {
  const cap = capture(t);
  const root = sourceRoot(
    t,
    '    <string name="x" product="tablet">Tablet</string>\n' +
      '    <string name="x" product="default">Phone</string>\n' +
      '    <string name="y">Why</string>',
  );
  assert.deepEqual(fmt().scanSource(root, 'en').entries.map((e) => e.key), ['y']);
  assert.ok(cap.read().includes('product="..."'));
  pull(root, { x: 'Telefon', y: 'Warum' }, 'fr');
  const data = utf8(fr(root));
  assert.ok(data.includes('Warum') && !data.includes('Telefon'));
  assert.ok(cap.read().includes("'x'"));
});

test('the same name without a product is still a duplicate', (t) => {
  const root = sourceRoot(t, '    <string name="x">One</string>\n    <string name="x">Two</string>');
  raises(() => fmt().scanSource(root, 'en'), /duplicate/);
});

for (const target of ['cdata', 'plain']) {
  test(`a translation with a DOCTYPE or entity is refused (${target} target)`, (t) => {
    const cap = capture(t);
    const root = sourceRoot(t, '    <string name="html"><![CDATA[<b>Bold</b>]]></string>');
    const old = target === 'cdata' ? '<![CDATA[<b>Alt</b>]]>' : 'Alt';
    write(root, DE_REL, resources(`    <string name="html">${old}</string>`));
    const before = bytes(de(root));
    pull(root, { html: "<b>Fett</b> <!DOCTYPE x [<!ENTITY a 'b'>]>" });
    assert.deepEqual(bytes(de(root)), before);
    const err = cap.read();
    assert.ok(err.includes("'html'"));
    assert.ok(err.includes('contains a DOCTYPE or entity declaration'));
    fmt().scanSource(root, 'de'); // still readable
  });
}

test('a self-closing target root is opened in place', (t) => {
  const root = fixtureRoot(t);
  write(root, DE_REL, '<?xml version="1.0" encoding="utf-8"?>\n<!-- Mein Kopf -->\n<resources xmlns:tools="http://schemas.android.com/tools" />\n');
  pull(root, { cancel: 'Abbrechen' });
  const data = utf8(de(root));
  assert.ok(data.startsWith(
    '<?xml version="1.0" encoding="utf-8"?>\n<!-- Mein Kopf -->\n<resources xmlns:tools="http://schemas.android.com/tools">\n'));
  assert.ok(data.endsWith('<string name="cancel">Abbrechen</string>\n</resources>\n'));
  assert.deepEqual(texts(de(root)), { cancel: 'Abbrechen' });
});

test('angle brackets that are text in the source stay text', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Press &lt;Enter&gt; to go</string>');
  assert.equal(entries(root).k.sourceText, 'Press <Enter> to go');
  pull(root, { k: 'Drücke <Eingabe>' }, 'de');
  assert.ok(!cap.read().includes('refused'));
  assert.ok(utf8(at(root, DE_REL)).includes('>Drücke &lt;Eingabe&gt;<'));
  assert.equal(texts(at(root, DE_REL)).k, 'Drücke <Eingabe>');
});

test('an element with a comment inside is left alone and reported', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  write(root, DE_REL, resources(
    '    <string name="cancel">Abbr<!-- keep -->echen</string>\n    <string name="logout">Abmelden</string>'));
  const before = bytes(de(root));
  pull(root, { cancel: 'Stornieren', logout: 'Abmelden' });
  assert.deepEqual(bytes(de(root)), before);
  const err = cap.read();
  assert.ok(err.includes('left 1 key(s) unwritten') && err.includes("'cancel'") && err.includes('comment inside'));
});

const counterOf = (...tags) => new Map(tags.map((x) => [x, 1]));

for (const [inner, text] of [
  [' <b>x</b> ', ' <b>x</b> '],
  ['x <b> </b> y', 'x <b> </b> y'],
  ['a "" b', 'a  b'],
  ['  a   b  ', 'a b'],
  ['"  a  "', '  a  '],
]) {
  test(`the decoder follows aapt2 whitespace and it round trips: ${JSON.stringify(inner)}`, () => {
    const decoded = android.decodeInner(inner);
    assert.equal(decoded.text, text);
    const again = android.decodeInner(android.encodeText(decoded.text, decoded.tags, false));
    assert.equal(again.text, text);
  });
}

test('the encoder escapes a space only where aapt2 would drop it', () => {
  assert.equal(android.encodeText(' x ', new Map(), false), '\\u0020x\\u0020');
  assert.equal(android.encodeText('a  b', new Map(), false), 'a \\u0020b');
  assert.equal(android.encodeText(' <b>x</b> ', counterOf('<b>', '</b>'), false), ' <b>x</b> ');
});

test('a translation for a self-closing source string creates the element', (t) => {
  const root = sourceRoot(t, '    <string name="x"/>\n    <string name="y">Why</string>');
  pull(root, { x: 'Übersetzt' }, 'fr');
  const data = utf8(fr(root));
  assert.ok(data.includes('<string name="x">Übersetzt</string>'));
  assert.ok(!data.includes('Why'));
});

// --- review round 2 (checked against aapt2) ----------------------------------------------

for (const [source, translation] of [
  ['%1$s of %2$s', '%1$s sur %2$s, 100 % fini'],
  ['%s of 100', '%s à 100 % fait'],
  ['%1$s of 10', '%1$s 10 % de'],
  ['all %1$s', '100 % les %1$s'],
  ['%d files', '%d fichiers, 100 % de'],
]) {
  test(`a stray percent in a string with placeholders is refused: ${translation}`, (t) => {
    const cap = capture(t);
    const root = sourceRoot(t, `    <string name="k">${source}</string>`);
    pull(root, { k: translation }, 'fr');
    assert.ok(!fs.existsSync(fr(root)));
    const err = cap.read();
    assert.ok(err.includes("'k'") && err.includes('%%'));
    assert.ok(err.includes("stray '%': write %% for a literal percent sign"));
  });
}

test('a literal percent is fine in a string without placeholders', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Cancel the booking</string>');
  pull(root, { k: 'Annuler 100 % de la réservation' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.equal(texts(fr(root)).k, 'Annuler 100 % de la réservation');
});

test('an escaped percent next to a placeholder is accepted', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">%1$s of 100%%</string>');
  pull(root, { k: '%1$s sur 100%%' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.equal(texts(fr(root)).k, '%1$s sur 100%%');
});

test('nested xliff:g is refused with the key named', (t) => {
  const cap = capture(t);
  const source = '<xliff:g id="a" example="x">%1$s</xliff:g> has <xliff:g id="b" example="3">%2$d</xliff:g> files';
  const root = sourceRoot(t, `    <string name="k">${source}</string>`);
  const nested = '<xliff:g id="a" example="x">%1$s <xliff:g id="b" example="3">%2$d</xliff:g></xliff:g> Dateien';
  pull(root, { k: nested }, 'fr');
  assert.ok(!fs.existsSync(fr(root)));
  const err = cap.read();
  assert.ok(err.includes("'k'"));
  assert.ok(err.includes('xliff:g tags are nested, which aapt2 rejects'));
});

for (const [inner, text] of [
  ['"<xliff:g id="b" example="3">%1$d</xliff:g> "', '<xliff:g id="b" example="3">%1$d</xliff:g> '],
  ['a <xliff:g id="x"> b</xliff:g>', 'a <xliff:g id="x">b</xliff:g>'],
  ['<xliff:g id="x">%1$s</xliff:g>\n    items\n', '<xliff:g id="x">%1$s</xliff:g> items'],
  ['"Tap <b>Next</b>  to go"', 'Tap <b>Next</b> to go'],
  ['x ""', 'x '],
  ['x "', 'x '],
  ['\\u12b', 'ī'],
  ['\\u00e9t\\u00e9', 'été'],
]) {
  test(`the decoder matches aapt2 for xliff, quotes and short unicode escapes: ${JSON.stringify(inner)}`, () => {
    assert.equal(android.decodeInner(inner).text, text);
  });
}

for (const text of [
  '<xliff:g id="b" example="3">%1$d</xliff:g> ',
  ' <xliff:g id="b" example="3">%1$d</xliff:g>',
  'a  <xliff:g id="b" example="3">%1$d</xliff:g>  b',
  '<xliff:g id="b" example="3">%1$d</xliff:g> items ',
  'x ',
]) {
  test(`xliff translations round trip with their spaces: ${JSON.stringify(text)}`, () => {
    const tags = android.decodeInner('<xliff:g id="b" example="3">%1$d</xliff:g>').tags;
    const content = android.encodeText(text, tags, false);
    assert.equal(android.decodeInner(content).text, text);
    if (text.endsWith('</xliff:g> ')) assert.ok(content.endsWith('\\u0020'));
  });
}

// --- review round 3 ----------------------------------------------------------------------

test('a target root without the xliff namespace gets it added', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Hi <xliff:g id="n" example="Ana">%1$s</xliff:g></string>');
  const existing =
    '<?xml version="1.0" encoding="utf-8"?>\n<resources\n    xmlns:tools="x"\n    >\n' +
    '    <!-- keep -->\n    <string name="k" tools:ignore="a">Salut</string>\n' +
    '    <string name="other">Autre</string>\n</resources>\n';
  write(root, `${RES}/values-fr/strings.xml`, existing);
  pull(root, { k: 'Salut <xliff:g id="n" example="Ana">%1$s</xliff:g>' }, 'fr');
  const data = utf8(fr(root));
  assert.ok(!cap.read().includes('refused'));
  assert.ok(data.includes(`xmlns:xliff="${XLIFF_URI}"`));
  const expected = existing
    .replace('    xmlns:tools="x"\n    >', `    xmlns:tools="x" xmlns:xliff="${XLIFF_URI}"\n    >`)
    .replace('Salut</string>', 'Salut <xliff:g id="n" example="Ana">%1$s</xliff:g></string>');
  assert.equal(data, expected);
});

test('a new element into a bare root adds the namespace too', (t) => {
  const root = sourceRoot(t, '    <string name="a">A</string>\n    <string name="k"><xliff:g id="n">%1$s</xliff:g> items</string>');
  write(root, `${RES}/values-fr/strings.xml`, BARE_ROOT('    <string name="a">A</string>'));
  pull(root, { k: '<xliff:g id="n">%1$s</xliff:g> objets' }, 'fr');
  const data = utf8(fr(root));
  assert.ok(data.startsWith(`<?xml version="1.0" encoding="utf-8"?>\n<resources xmlns:xliff="${XLIFF_URI}">\n`));
  assert.ok(data.includes('objets</string>'));
});

test('wellFormed is namespace aware', () => {
  const doc = android.parse(Buffer.from(BARE_ROOT('')), 'x.xml');
  assert.ok(!android.wellFormed(doc, '<xliff:g id="n">%1$s</xliff:g>'));
  assert.ok(android.wellFormed(doc, '<xliff:g id="n">%1$s</xliff:g>', `xmlns:xliff="${XLIFF_URI}"`));
});

for (const translation of ['%s et %d', '10 % à 20 % x', '%tY und %tB', '%s % fini', '%1$s et %d', '%d % x']) {
  test(`two non-positional substitutions are refused without a source placeholder: ${translation}`, (t) => {
    const cap = capture(t);
    const root = sourceRoot(t, '    <string name="k">Plain text</string>');
    pull(root, { k: translation }, 'fr');
    assert.ok(!fs.existsSync(fr(root)));
    const err = cap.read();
    assert.ok(err.includes("'k'") && err.includes('%%'));
  });
}

test('two non-positional substitutions are fine when the target is formatted=false', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Plain text</string>');
  write(root, `${RES}/values-fr/strings.xml`, resources('    <string name="k" formatted="false">Texte</string>'));
  pull(root, { k: '10 % à 20 % x' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.equal(texts(fr(root)).k, '10 % à 20 % x');
});

test('formatted=False on the target only lifts the non-positional rule', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Plain text</string>');
  write(root, `${RES}/values-fr/strings.xml`, resources('    <string name="k" formatted="False">Texte</string>'));
  pull(root, { k: '10 % à 20 % x' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.equal(texts(fr(root)).k, '10 % à 20 % x');
});

for (const translation of ['Seulement %1$s et %2$s', '100 % sûr', 'Seulement']) {
  test(`a formatted=false target still keeps the source's placeholders: ${translation}`, (t) => {
    const cap = capture(t);
    const root = sourceRoot(t, '    <string name="k">Only %1$s</string>');
    write(root, `${RES}/values-fr/strings.xml`, resources('    <string name="k" formatted="false">Texte</string>'));
    pull(root, { k: translation }, 'fr');
    assert.ok(cap.read().includes("'k'"));
    assert.equal(texts(fr(root)).k, 'Texte');
  });
}

test('formatted=true on the target is checked even if the source says false', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k" formatted="false">Only 100% sure</string>');
  write(root, `${RES}/values-fr/strings.xml`, resources('    <string name="k">Seulement</string>'));
  pull(root, { k: '10 % à 20 % x' }, 'fr');
  assert.ok(cap.read().includes("'k'"));
  assert.equal(texts(fr(root)).k, 'Seulement');
});

for (const [source, translation, ok] of [
  ['Today is %1$tB', 'Heute ist %1$tB', true],
  ['Today is %1$tB', 'Heute ist', false],
  ['Year %tY', 'Jahr', false],
  ['Year %1$tY', 'Jahr %1$tY und %2$tH', false],
  ['At %1$tH:%1$tM', 'Um %1$tH:%1$tM', true],
  ['At %1$tH:%1$tM', 'Um %1$tH', false],
]) {
  test(`date/time conversions count as placeholders: ${source} -> ${translation}`, (t) => {
    const cap = capture(t);
    const root = sourceRoot(t, `    <string name="k">${source}</string>`);
    pull(root, { k: translation }, 'fr');
    assert.equal(fs.existsSync(fr(root)), ok);
    if (!ok) assert.ok(cap.read().includes("'k'"));
  });
}

for (const [inner, text] of [
  [' "a"', 'a'],
  ['  "  a  "  ', '  a  '],
  [' "a"  "b" ', 'a b'],
  ['  "a b"  x', 'a b x'],
  ['x  "  a "  ', 'x   a '],
  ['"a"  b', 'a b'],
  ['x ""', 'x '],
]) {
  test(`leading whitespace around quotes follows aapt2: ${JSON.stringify(inner)}`, () => {
    assert.equal(android.decodeInner(inner).text, text);
  });
}

for (const [inner, text] of [
  // Measured with aapt2 2.19.
  [' <xliff:g id="x"> %1$s</xliff:g> items', '<xliff:g id="x"> %1$s</xliff:g> items'],
  ['<xliff:g id="n"> %1$s</xliff:g> items', '<xliff:g id="n">%1$s</xliff:g> items'],
  ['Total: <xliff:g>%d </xliff:g>', 'Total: <xliff:g>%d</xliff:g>'],
  ['<xliff:g id="n">%1$s </xliff:g>', '<xliff:g id="n">%1$s</xliff:g>'],
  ['<xliff:g id="n"/> b', '<xliff:g id="n"/>b'],
  ['  <xliff:g>a </xliff:g> b  ', '<xliff:g>a </xliff:g>b'],
]) {
  test(`xliff:g splits the raw segments that aapt2 trims: ${JSON.stringify(inner)}`, () => {
    const decoded = android.decodeInner(inner);
    assert.equal(decoded.text, text);
    const again = android.decodeInner(android.encodeText(decoded.text, decoded.tags, false));
    assert.equal(again.text, text);
  });
}

for (const text of [
  '<xliff:g id="n"> %1$s</xliff:g> items',
  'Total: <xliff:g>%d </xliff:g>',
  ' <xliff:g id="n">%1$s</xliff:g>',
  '<xliff:g id="n">%1$s </xliff:g>',
  '<xliff:g id="n"/> b',
  '<xliff:g>a </xliff:g> b',
]) {
  test(`a meaningful space at a segment end is written so it survives: ${JSON.stringify(text)}`, () => {
    const tags = android.decodeInner('<xliff:g id="n">%1$s</xliff:g><xliff:g>x</xliff:g><xliff:g id="n"/>').tags;
    const found = new Set([...tags.keys(), ...(text.match(/<\/?xliff:[^>]*>/g) ?? [])]);
    const content = android.encodeText(text, new Map([...found].map((x) => [x, 1])), false);
    assert.equal(android.decodeInner(content).text, text);
  });
}

// --- review round 3, cold review (aapt2 2.19) --------------------------------------------

for (const [text, refused] of [
  ['50 % à 70 %', false], // the last % is not read
  ['% %', false],
  ['10 % m', false], // `% m`: a Time format, aapt2 skips the whole check
  ['Heute %tY, 5 % d', true],
  ['%s %d', true],
  ['%1$s et %d', true],
  ['%1$s et %2$s', false],
  ['%% et %%', false],
  ['10 % à 20 % x', true],
  ['100%', false],
  ['%1$s%n%2$s', false], // %n is a line separator, not a substitution
  ['%n %1$s', false],
  ['%s%n', false],
  ['a%nb %s', false],
  ['%n%n', false],
]) {
  test(`the aapt2 non-positional rule is matched exactly: ${JSON.stringify(text)}`, () => {
    assert.equal(android.aapt2RefusesFormat(text), refused);
  });
}

test('date/time placeholders are counted', () => {
  assert.deepEqual(
    [...android.placeholders('%1$tB %tY %TH %%', new Map())],
    [['%1$tB', 1], ['%tY', 1], ['%TH', 1]],
  );
});

test('a styled string is not checked for non-positional substitutions', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k"><b>Plain</b> text</string>');
  pull(root, { k: '<b>10 %</b> à 20 % x' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.ok(fs.existsSync(fr(root)));
});

for (const value of ['False', 'FALSE']) {
  test(`formatted is compared case insensitively: ${value}`, (t) => {
    const cap = capture(t);
    const root = sourceRoot(t, `    <string name="k" formatted="${value}">Plain</string>`);
    pull(root, { k: '10 % à 20 % x' }, 'fr');
    assert.ok(!cap.read().includes('refused'));
    assert.ok(fs.existsSync(fr(root)));
  });
}

test('a prefix declared on the target string element is bound', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Hi <xliff:g id="n">%1$s</xliff:g></string>');
  write(root, `${RES}/values-fr/strings.xml`, BARE_ROOT(`    <string name="k" xmlns:xliff="${XLIFF_URI}">Salut</string>`));
  pull(root, { k: 'Salut <xliff:g id="n">%1$s</xliff:g>' }, 'fr');
  const data = utf8(fr(root));
  assert.ok(!cap.read().includes('refused'));
  assert.ok(data.startsWith('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'));
  assert.ok(data.includes('Salut <xliff:g id="n">%1$s</xliff:g></string>'));
});

test('a prefix declared inside the content is bound', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Hi <q:b xmlns:q="urn:q">there</q:b></string>');
  write(root, `${RES}/values-fr/strings.xml`, BARE_ROOT('    <string name="k">Salut</string>'));
  pull(root, { k: 'Salut <q:b xmlns:q="urn:q">la</q:b>' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.ok(utf8(fr(root)).includes('Salut <q:b xmlns:q="urn:q">la</q:b>'));
});

test('a prefix declared on the source element is copied when creating', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL, BARE_ROOT(`    <string name="k" xmlns:xliff="${XLIFF_URI}">Hi <xliff:g id="n">%1$s</xliff:g></string>`));
  pull(root, { k: 'Salut <xliff:g id="n">%1$s</xliff:g>' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.ok(utf8(fr(root)).includes(`<string name="k" xmlns:xliff="${XLIFF_URI}">Salut`));
});

test('a prefix declared only on the source element goes to the target root', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL, BARE_ROOT(
    `    <string name="a">A</string>\n    <string name="k" xmlns:xliff="${XLIFF_URI}">Hi <xliff:g id="n">%1$s</xliff:g></string>`));
  write(root, `${RES}/values-fr/strings.xml`, BARE_ROOT('    <string name="a">A</string>'));
  pull(root, { k: 'Salut <xliff:g id="n">%1$s</xliff:g>' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.ok(utf8(fr(root)).includes(`<resources xmlns:xliff="${XLIFF_URI}">`));
});

test('an undeclared prefix is named and nothing is written', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Hi <z:b>there</z:b></string>');
  // `z` is declared nowhere: even the source is unusable for a namespace-aware parse
  pull(root, { k: 'Salut <z:b>la</z:b>' }, 'fr');
  assert.ok(cap.read().includes("uses the namespace prefix 'z', which no file declares"));
  assert.ok(!fs.existsSync(fr(root)));
});

test('namespace declarations are added in a stable order', (t) => {
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL, BARE_ROOT('    <string name="k"><a:x>1</a:x><b:y>2</b:y></string>')
    .replace('<resources>', '<resources xmlns:b="urn:b" xmlns:a="urn:a">'));
  write(root, `${RES}/values-fr/strings.xml`, BARE_ROOT('    <string name="k">x</string>'));
  pull(root, { k: '<a:x>1</a:x><b:y>2</b:y>' }, 'fr');
  assert.ok(utf8(fr(root)).includes('<resources xmlns:a="urn:a" xmlns:b="urn:b">'));
});

test('a newline specifier does not block a pull', (t) => {
  const cap = capture(t);
  const root = sourceRoot(t, '    <string name="k">Line%n%1$s</string>');
  pull(root, { k: 'Ligne%n%1$s' }, 'fr');
  assert.ok(!cap.read().includes('refused'));
  assert.ok(utf8(fr(root)).includes('Ligne%n%1$s'));
});

for (const [inner, text] of [
  ['a\\ ', 'a'], // aapt2 trims raw whitespace without looking at escapes
  ['a\\  ', 'a'],
  ['<![CDATA[]]><xliff:g> a</xliff:g>', '<xliff:g>a</xliff:g>'],
  ['<xliff:g>a </xliff:g><![CDATA[]]>', '<xliff:g>a</xliff:g>'],
]) {
  test(`trim matches aapt2 for escaped spaces and empty CDATA: ${JSON.stringify(inner)}`, () => {
    assert.equal(android.decodeInner(inner).text, text);
  });
}

// --- plurals (the Android part of tests/test_plurals.py) ---------------------------------

const itemsOf = (file, name) => {
  const doc = android.load(file);
  const child = doc.plurals().get(name);
  const out = {};
  for (const it of doc.items(child) || []) out[it.quantity] = doc.itemDecoded(it).text;
  return out;
};

test('scan reads plurals as forms', (t) => {
  const e = entries(fixtureRoot(t));
  assert.deepEqual(e.cart_items.forms, { one: '%d item', other: '%d items' });
  assert.equal(e.cart_items.sourceText, '%d items');
  assert.equal(e.trip_days.context, 'Length of a trip, shown in the booking summary.');
});

test('a translatable=false plural is not pushed and is named', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const src = at(root, SOURCE_REL);
  fs.writeFileSync(src, utf8(src).replace('</resources>',
    '    <plurals name="hidden" translatable="false">\n        <item quantity="one">%d x</item>\n' +
    '        <item quantity="other">%d xs</item>\n    </plurals>\n</resources>'));
  const e = entries(root);
  assert.ok(!('hidden' in e));
  assert.deepEqual(e.cart_items.forms, { one: '%d item', other: '%d items' });
  const err = cap.read();
  assert.ok(err.includes('translatable="false"'));
  assert.ok(!err.replaceAll('translatable="false"', '').includes('<plurals>'));
});

for (const body of [
  '<item quantity="one">%d</item>', // no `other`
  '<item quantity="other">%d</item><item quantity="lots">x</item>',
  '<item quantity="other">%d</item><item quantity="one"></item>',
  '<item quantity="other">%d</item><item quantity="one">@string/x</item>',
  '<item quantity="other">%d</item><item quantity="other">%d</item>',
]) {
  test(`a plural that cannot be pushed is left alone and counted: ${body}`, (t) => {
    const cap = capture(t);
    const root = path.join(tmpDir(t), 'proj');
    write(root, SOURCE_REL,
      `<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <plurals name="p">${body}</plurals>\n    <string name="s">S</string>\n</resources>\n`);
    assert.deepEqual(fmt().scanSource(root, 'en').entries.map((e) => e.key), ['s']);
    assert.ok(cap.read().includes('left alone 1 <plurals>'));
  });
}

test('items are replaced in CLDR order with escaping and the rest is identical', (t) => {
  const root = fixtureRoot(t);
  const before = utf8(de(root));
  pull(root, {}, 'de', { cart_items: { other: "%d Artikel's", one: '%d Artikel' } });
  const after = utf8(de(root));
  const expected = before.replace(
    '<item quantity="one">%d Artikel</item>\n    <item quantity="other">%d Artikel</item>',
    "<item quantity=\"one\">%d Artikel</item>\n    <item quantity=\"other\">%d Artikel\\'s</item>",
  );
  assert.notEqual(expected, before);
  assert.equal(after, expected);
  assert.deepEqual(itemsOf(de(root), 'cart_items'), { one: '%d Artikel', other: "%d Artikel's" });
});

test('a plural with more forms than the export is refused, not trimmed', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const pl = at(root, `${RES}/values-pl/strings.xml`);
  const before = utf8(pl);
  const held = fmt().writeTranslations(root, 'pl', asMap({ cancel: 'Przerwij' }), {
    plurals: asPlurals({ cart_items: { one: '%d a', other: '%d b' } }),
    language: 'pl',
  });
  assert.deepEqual(held, ['cart_items']);
  assert.deepEqual(Object.keys(itemsOf(pl, 'cart_items')), ['one', 'few', 'many', 'other']);
  assert.equal(utf8(pl), before.replace('Anuluj', 'Przerwij'));
  assert.ok(cap.read().includes(
    "warning: pl: left 'cart_items' untouched: the file has `few`, `many`, which Taia doesn't send " +
      "for pl. Remove those items if you don't need them, then run pull --full."));
});

function writePlurals(root, loc, items) {
  const file = at(root, `${RES}/values-${loc}/strings.xml`);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <plurals name="cart_items">\n' +
    items.map((q) => `        <item quantity="${q}">%d ${q}</item>\n`).join('') + '    </plurals>\n</resources>\n');
  return file;
}

test('a form the language never uses is replaced', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const ru = writePlurals(root, 'ru', ['zero', 'one', 'few', 'many', 'other']);
  const held = fmt().writeTranslations(root, 'ru', asMap({}), {
    plurals: asPlurals({ cart_items: { one: '%d a', few: '%d b', many: '%d c', other: '%d d' } }), language: 'ru',
  });
  assert.deepEqual(held, []);
  assert.deepEqual(Object.keys(itemsOf(ru, 'cart_items')), ['one', 'few', 'many', 'other']);
  assert.equal(cap.read(), "note: ru: 'cart_items': dropped `zero`, which ru never uses\n");
  const ja = writePlurals(root, 'ja', ['one', 'other']);
  assert.deepEqual(fmt().writeTranslations(root, 'ja', asMap({}), {
    plurals: asPlurals({ cart_items: { other: '%d x' } }), language: 'ja',
  }), []);
  assert.deepEqual(Object.keys(itemsOf(ja, 'cart_items')), ['other']);
});

for (const [loc, onDisk, exp] of [
  ['fr', ['one', 'many', 'other'], { one: '%d a', other: '%d b' }],
  ['cs', ['one', 'few', 'many', 'other'], { one: '%d a', few: '%d b', other: '%d c' }],
]) {
  test(`CLDR many is used in ${loc}, so the key is held`, (t) => {
    const cap = capture(t);
    const root = fixtureRoot(t);
    const file = writePlurals(root, loc, onDisk);
    const before = utf8(file);
    const held = fmt().writeTranslations(root, loc, asMap({}), {
      plurals: asPlurals({ cart_items: exp }), language: loc,
    });
    assert.deepEqual(held, ['cart_items']);
    assert.equal(utf8(file), before);
    assert.ok(cap.read().includes('the file has `many`'));
  });
}

test('a used form is held even beside a dead one; an unknown language holds on any extra', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const ru = writePlurals(root, 'ru', ['zero', 'one', 'many', 'other']);
  const before = utf8(ru);
  const held = fmt().writeTranslations(root, 'ru', asMap({}), {
    plurals: asPlurals({ cart_items: { one: '%d a', other: '%d d' } }), language: 'ru',
  });
  assert.deepEqual(held, ['cart_items']);
  assert.equal(utf8(ru), before);
  assert.ok(cap.read().includes("left 'cart_items' untouched: the file has `zero`, `many`, which Taia doesn't send"));
  writePlurals(root, 'xx', ['zero', 'other']);
  assert.deepEqual(fmt().writeTranslations(root, 'xx', asMap({}), {
    plurals: asPlurals({ cart_items: { other: '%d x' } }), language: 'xx',
  }), ['cart_items']);
});

test('four forms and the start tag attributes are kept', (t) => {
  const root = fixtureRoot(t);
  const sl = at(root, `${RES}/values-sl/strings.xml`);
  const pl = at(root, `${RES}/values-pl/strings.xml`);
  const plBefore = utf8(pl);
  pull(root, {}, 'sl', { cart_items: { other: '%d izdelkov!', few: '%d izdelki!', two: '%d izdelka!', one: '%d izdelek!' } });
  assert.deepEqual(Object.keys(itemsOf(sl, 'cart_items')), ['one', 'two', 'few', 'other']);
  assert.equal(itemsOf(sl, 'cart_items').other, '%d izdelkov!');
  pull(root, {}, 'pl', { cart_items: { one: '%d a', few: '%d b', many: '%d c', other: '%d d' } });
  const after = utf8(pl);
  assert.ok(after.includes('<plurals name="cart_items" tools:ignore="MissingQuantity">'));
  assert.equal(
    after,
    plBefore.replace('produkt<', 'a<').replace('%d produkty', '%d b').replace('%d produktow', '%d c').replace('%d produktu', '%d d'),
  );
});

test('a plural with other categories gets exactly those items', (t) => {
  const root = fixtureRoot(t);
  pull(root, {}, 'de', { cart_items: { one: '%d a', two: '%d b', other: '%d c' } });
  assert.deepEqual(Object.keys(itemsOf(de(root), 'cart_items')), ['one', 'two', 'other']);
});

test('equal forms leave the file byte identical', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, {}, 'de', { cart_items: { one: '%d Artikel', other: '%d Artikel' } });
  assert.deepEqual(bytes(de(root)), before);
});

test('a missing plural is inserted after the nearest preceding source entry', (t) => {
  const root = fixtureRoot(t);
  pull(root, {}, 'de', { trip_days: { one: '%d Tag', other: '%d Tage' } });
  const text = utf8(de(root));
  const cartEnd = text.indexOf('</plurals>') + '</plurals>'.length;
  // right after cart_items, laid out like the source's plurals, indented like the file's own
  assert.ok(text.slice(cartEnd).startsWith(
    '\n  <plurals name="trip_days">\n    <item quantity="one">%d Tag</item>\n' +
      '    <item quantity="other">%d Tage</item>\n  </plurals>\n  <string name="logout">'));
});

test('a missing plural after a string anchor and before one', (t) => {
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL,
    '<resources>\n    <string name="a">A</string>\n' +
      '    <plurals name="p">\n        <item quantity="one">%d</item>\n' +
      '        <item quantity="other">%d s</item>\n    </plurals>\n' +
      '    <string name="b">B</string>\n</resources>\n');
  const tgt = write(root, DE_REL, '<resources>\n    <string name="a">A-de</string>\n</resources>\n');
  pull(root, { b: 'B-de' }, 'de', { p: { one: '%d eins', other: '%d viele' } });
  const text = utf8(tgt);
  const idx = ['name="a"', 'name="p"', 'name="b"'].map((n) => text.indexOf(n));
  assert.deepEqual(idx, [...idx].sort((x, y) => x - y));
  assert.ok(idx.every((i) => i >= 0));
});

test('a new file includes the translated plurals at their source position', (t) => {
  const root = fixtureRoot(t);
  pull(root, { cancel: 'Annuler', logout: 'Quitter' }, 'fr', { cart_items: { one: '%d article', other: '%d articles' } });
  const text = utf8(fr(root));
  assert.ok(text.indexOf('name="cancel"') < text.indexOf('name="cart_items"'));
  assert.ok(text.indexOf('name="cart_items"') < text.indexOf('name="logout"'));
  assert.deepEqual(itemsOf(fr(root), 'cart_items'), { one: '%d article', other: '%d articles' });
  assert.ok(!text.includes('trip_days')); // nothing translated for it
  android.load(fr(root)); // well-formed
});

test('a form that adds a placeholder is refused and nothing is written', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, {}, 'de', { cart_items: { one: '%d Artikel', other: '%d von %s' } });
  assert.deepEqual(bytes(de(root)), before);
  const err = cap.read();
  assert.ok(err.includes('refused 1 translation(s)') && err.includes("'cart_items'") && err.includes('extra %s'));
  assert.ok(err.includes("'cart_items' (other: extra %s, multiple non-positional '%' substitutions: number them (%1$s) or write %% for a literal percent sign)"));
});

test('a form that drops a tag the source has is refused', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL,
    '<resources>\n    <plurals name="p">\n        <item quantity="one">%d day</item>\n' +
      '        <item quantity="other"><b>%d</b> days</item>\n    </plurals>\n</resources>\n');
  const tgt = write(root, DE_REL,
    '<resources>\n    <plurals name="p">\n        <item quantity="one">%d Tag</item>\n' +
      '        <item quantity="other"><b>%d</b> Tage</item>\n    </plurals>\n</resources>\n');
  const before = bytes(tgt);
  pull(root, {}, 'de', { p: { one: '%d Tag', other: '%d Tage' } });
  assert.deepEqual(bytes(tgt), before);
  assert.ok(cap.read().includes('missing <b>'));
  pull(root, {}, 'de', { p: { one: '<b>%d</b> Tag', other: '<b>%d</b> Tage!' } });
  assert.ok(bytes(tgt).includes('Tage!'));
});

test('dropping a placeholder is fine in one but not in other', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, {}, 'de', { cart_items: { one: 'Ein Artikel', other: '%d Artikel' } });
  assert.equal(itemsOf(de(root), 'cart_items').one, 'Ein Artikel');
  assert.ok(!cap.read().includes('refused'));
  const before = bytes(de(root));
  pull(root, {}, 'de', { cart_items: { one: 'Ein Artikel', other: 'viele Artikel' } });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes('missing %d'));
});

test('a category without a source form is checked against other', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  pull(root, {}, 'sl', { cart_items: { one: '%d a', two: '%d b', few: '%d c %d', other: '%d d' } });
  assert.ok(cap.read().includes('extra %d'));
  assert.equal(itemsOf(at(root, `${RES}/values-sl/strings.xml`), 'cart_items').few, '%d izdelki');
});

test('a plural with a comment inside is left and named', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  fs.writeFileSync(de(root), utf8(de(root)).replace(
    '<item quantity="other">%d Artikel</item>', '<!-- keep -->\n    <item quantity="other">%d Artikel</item>'));
  const before = bytes(de(root));
  pull(root, {}, 'de', { cart_items: { one: '%d A', other: '%d B' } });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes('cart_items'));
});

test('a plural absent from the export is never touched', (t) => {
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, { cancel: 'Abbrechen' }, 'de', {});
  assert.deepEqual(bytes(de(root)), before);
  pull(root, {}, 'de', { trip_days: { one: '%d Tag', other: '%d Tage' } });
  assert.deepEqual(itemsOf(de(root), 'cart_items'), { one: '%d Artikel', other: '%d Artikel' });
});

test('a plural key whose export lacks a CLDR category the language needs is never written', (t) => {
  // Polish needs one/few/many/other; an export with only one/other must still leave
  // the file untouched when a form is blank, and only ever write the categories sent.
  const cap = capture(t);
  const root = fixtureRoot(t);
  const pl = at(root, `${RES}/values-pl/strings.xml`);
  const before = bytes(pl);
  pull(root, {}, 'pl', { cart_items: { one: '%d a', few: '', many: '%d c', other: '%d d' } });
  assert.deepEqual(bytes(pl), before);
  assert.ok(cap.read().includes("left 1 key(s) unwritten"));
  pull(root, {}, 'pl', { cart_items: { one: '%d a', few: '%d b', many: '%d c' } }); // no `other`
  assert.deepEqual(bytes(pl), before);
  assert.ok(cap.read().includes("left 1 key(s) unwritten"));
});

test('a plural key that is a string in the target is skipped', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  const before = bytes(de(root));
  pull(root, {}, 'de', { cancel: { one: 'a', other: 'b' } });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes('left 1 key(s) unwritten'));
});

test('a one form without the placeholder is fine when other has it', (t) => {
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL,
    '<resources>\n    <plurals name="p">\n        <item quantity="one">One item</item>\n' +
      '        <item quantity="other">%d items</item>\n    </plurals>\n</resources>\n');
  const forms = { one: '%d элемент', few: '%d элемента', many: '%d элементов', other: '%d элемента' };
  pull(root, {}, 'ru', { p: forms });
  assert.deepEqual(itemsOf(at(root, `${RES}/values-ru/strings.xml`), 'p'), forms);
});

test('a non-other form may not add a placeholder the source other lacks', (t) => {
  const cap = capture(t);
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL,
    '<resources>\n    <plurals name="p">\n        <item quantity="one">One item</item>\n' +
      '        <item quantity="other">Items</item>\n    </plurals>\n</resources>\n');
  pull(root, {}, 'de', { p: { one: '%d Artikel', other: 'Artikel' } });
  assert.ok(!fs.existsSync(de(root)));
  assert.ok(cap.read().includes('extra %d'));
});

test('a new plurals element copies the source formatted attribute', (t) => {
  const root = path.join(tmpDir(t), 'proj');
  write(root, SOURCE_REL,
    '<resources>\n    <string name="a">A</string>\n' +
      '    <plurals name="p" formatted="false">\n        <item quantity="one">%d x</item>\n' +
      '        <item quantity="other">%d xs</item>\n    </plurals>\n</resources>\n');
  const tgt = write(root, DE_REL, '<resources>\n    <string name="a">A-de</string>\n</resources>\n');
  pull(root, {}, 'de', { p: { one: '%d y', other: '%d ys' } });
  assert.ok(utf8(tgt).includes('<plurals name="p" formatted="false">'));
  assert.deepEqual(itemsOf(tgt, 'p'), { one: '%d y', other: '%d ys' });
});

test('plural items with attributes other than quantity are named and left alone', (t) => {
  const cap = capture(t);
  const root = fixtureRoot(t);
  fs.writeFileSync(de(root), utf8(de(root)).replace('<item quantity="one">', '<item quantity="one" tools:x="1">'));
  const before = bytes(de(root));
  pull(root, {}, 'de', { cart_items: { one: '%d A', other: '%d B' } });
  assert.deepEqual(bytes(de(root)), before);
  assert.ok(cap.read().includes("'cart_items' (an <item> has attributes other than quantity)"));
});

test('an empty plurals element in the target is filled like the source', (t) => {
  const root = fixtureRoot(t);
  fs.writeFileSync(de(root), utf8(de(root)).replace(/<plurals name="cart_items">[\s\S]*?<\/plurals>/, '<plurals name="cart_items"/>'));
  pull(root, {}, 'de', { cart_items: { one: '%d A', other: '%d B' } });
  assert.deepEqual(itemsOf(de(root), 'cart_items'), { one: '%d A', other: '%d B' });
  assert.ok(utf8(de(root)).includes('<plurals name="cart_items">\n        <item quantity="one">%d A</item>'));
});
