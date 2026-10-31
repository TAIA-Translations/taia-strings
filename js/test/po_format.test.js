// The gettext `po` format: keys and context, byte-stable pulls, fuzzy handling, POT sources,
// CRLF/BOM, refused input and plurals, against the shared fixtures in fixtures/po/
// (port of the core of tests/test_po_format.py and the PO part of tests/test_plurals.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { setSinks } from '../src/io.js';
import { ConfigError } from '../src/errors.js';
import { getFormat } from '../src/formats/index.js';
import * as po from '../src/formats/po_files.js';
import { FIXTURES, assert, copyFixture, readJson, tmpDir } from './helpers.js';

const SEP = '\x04';
const LONG = 'Quote "this", tab\there, backslash \\ and a newline\nsecond line of the same message';
const OUT_OF_MEMORY = 'Error: Out of memory.\n';
const BASEDIR = 'Error: basedir %s is not a directory, skipping.\n';
const MENU_OPEN = `menu${SEP}Open`;
const STATE_OPEN = `state${SEP}Open`;
const FILE_KEY = '%d file';
const CART_KEY = 'cart\x04%d item';

// --- helpers -----------------------------------------------------------------------------

const fmt = (p = '{locale}.po', sourcePath = null) => getFormat('po', p, 'en', sourcePath);
const expected = (name) => readJson(path.join(FIXTURES, 'po', name, 'expected-keys.json'));
const read = (file) => fs.readFileSync(file, 'utf-8');
const write = (file, text) => {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
  return file;
};
const blocks = (text) => text.replaceAll('\r\n', '\n').split('\n\n');
const blockWith = (text, needle) => {
  const found = blocks(text).filter((b) => b.includes(needle));
  assert.equal(found.length, 1, JSON.stringify(found));
  return found[0];
};
const asMap = (o) => new Map(Object.entries(o));
const asPlurals = (o) => new Map(Object.entries(o).map(([k, v]) => [k, asMap(v)]));
const load = (file) => po.load(file);
const keysIn = (file) => load(file).entries().filter((e) => !e.is_header).map((e) => e.key);
const entryOf = (root, locale, key) => load(path.join(root, `${locale}.po`)).entries().find((e) => !e.is_header && e.key === key);
const msgstrs = (root, locale, key) => {
  const m = entryOf(root, locale, key).msgstr_plural;
  return [...m.keys()].sort((a, b) => a - b).map((i) => m.get(i));
};
const raises = (fn, re) =>
  assert.throws(fn, (e) => {
    assert.ok(e instanceof ConfigError, `not a ConfigError: ${e}`);
    assert.match(e.message, re);
    return true;
  });

/** Run fn, return what it printed to stderr. */
function captureErr(fn) {
  let err = '';
  const restore = setSinks(() => {}, (s) => {
    err += s;
  });
  try {
    fn();
  } finally {
    restore();
  }
  return err;
}

const lastErr = { value: '' };
/** pull(root, translations, {locale, approved, fmt}) like the Python `_pull`; stderr kept in lastErr. */
function pull(root, translations, { locale = 'de', approved = true, format = null } = {}) {
  lastErr.value = captureErr(() => (format ?? fmt()).writeTranslations(root, locale, asMap(translations), { approved }));
  return lastErr.value;
}
function pullPlurals(root, locale, plurals, { translations = {}, language = null, approved = true } = {}) {
  lastErr.value = captureErr(() =>
    fmt().writeTranslations(root, locale, asMap(translations), { approved, plurals: asPlurals(plurals), language }),
  );
  return lastErr.value;
}

const caseDir = (t, name) => copyFixture(t, `po/${name}`);
const scratch = (t) => tmpDir(t);
const plain = (entries) => entries.map((e) => [e.key, e.sourceText]);

// --- push: keys and context --------------------------------------------------------------

for (const name of ['basic', 'crlf']) {
  test(`scan of ${name} matches the shared expected keys`, (t) => {
    const root = caseDir(t, name);
    assert.deepEqual(plain(fmt().scanSource(root, 'en').entries), expected('basic'));
  });
}

test('a POT source is read through source_path', (t) => {
  const root = caseDir(t, 'pot');
  const f = fmt('languages/plugin-{locale}.po', 'languages/plugin.pot');
  assert.equal(f.pathForLocale(root, 'en'), path.join(root, 'languages', 'plugin.pot'));
  assert.equal(f.pathForLocale(root, 'de'), path.join(root, 'languages', 'plugin-de.po'));
  assert.ok(f.hasSource(root, 'en'));
  assert.deepEqual(plain(f.scanSource(root, 'en').entries), expected('pot'));
});

test('a POT with a plural sends it with the rest, and says nothing', (t) => {
  const root = caseDir(t, 'pot');
  const f = fmt('languages/plugin-{locale}.po', 'languages/plugin.pot');
  let entries;
  const err = captureErr(() => {
    entries = f.scanSource(root, 'en').entries;
  });
  assert.equal(entries.at(-1).key, '%d item');
  assert.deepEqual(entries.at(-1).forms, { one: '%d item', other: '%d items' });
  assert.equal(err, '');
});

test('context key is msgctxt U+0004 msgid, a bare msgid otherwise', (t) => {
  const keys = fmt().scanSource(caseDir(t, 'basic'), 'en').entries.map((e) => e.key);
  assert.ok(keys.includes(MENU_OPEN) && keys.includes(STATE_OPEN));
  assert.ok(!keys.includes('Open'));
  assert.ok(keys.includes('Save'));
});

test('the source text is msgid even when the source msgstr is filled (fuzzy entry)', (t) => {
  const entries = Object.fromEntries(fmt().scanSource(caseDir(t, 'basic'), 'en').entries.map((e) => [e.key, e]));
  assert.equal(entries[OUT_OF_MEMORY].sourceText, OUT_OF_MEMORY);
});

test('extracted comments become context with msgctxt first', (t) => {
  const entries = Object.fromEntries(fmt().scanSource(caseDir(t, 'basic'), 'en').entries.map((e) => [e.key, e]));
  assert.equal(entries[MENU_OPEN].context, 'msgctxt: menu\nTranslators: the verb, as on a button.');
  assert.equal(entries[STATE_OPEN].context, 'msgctxt: state\nTranslators: the adjective, as in "the door is open".');
  assert.equal(entries.Cancel.context, 'Translators: keep it short.\nShown on a button.');
  // `#:` references and `#,` flags are not context
  assert.equal(entries.Save.context, null);
  assert.equal(entries[BASEDIR].context, null);
});

test('header and obsolete entries are never pushed', (t) => {
  const keys = fmt().scanSource(caseDir(t, 'basic'), 'en').entries.map((e) => e.key);
  assert.ok(!keys.includes(''));
  assert.ok(!keys.includes('Old string'));
});

test('a plural entry is pushed as one key with its forms', (t) => {
  const root = caseDir(t, 'basic');
  let entries;
  const err = captureErr(() => {
    entries = Object.fromEntries(fmt().scanSource(root, 'en').entries.map((e) => [e.key, e]));
  });
  assert.deepEqual(entries['%d file'].forms, { one: '%d file', other: '%d files' });
  assert.equal(entries['%d file'].sourceText, '%d files');
  assert.equal(entries.Save.forms, null);
  assert.ok(!err.includes('plural'));
});

test('a plural entry keeps its context in key and notes', (t) => {
  const root = scratch(t);
  write(
    path.join(root, 'en.po'),
    'msgid ""\nmsgstr ""\n\n#. Count on the cart.\nmsgctxt "cart"\nmsgid "%d item"\n' +
      'msgid_plural "%d items"\nmsgstr[0] ""\nmsgstr[1] ""\n',
  );
  const [entry, ...rest] = fmt().scanSource(root, 'en').entries;
  assert.equal(rest.length, 0);
  assert.equal(entry.key, 'cart\x04%d item');
  assert.deepEqual(entry.forms, { one: '%d item', other: '%d items' });
  assert.equal(entry.context, 'msgctxt: cart\nCount on the cart.');
});

for (const [one, other] of [['', '%d items'], ['%d item', ''], ['  ', 'x']]) {
  test(`a plural entry with a blank form is not pushed: ${JSON.stringify([one, other])}`, (t) => {
    const root = scratch(t);
    write(
      path.join(root, 'en.po'),
      `msgid ""\nmsgstr ""\n\nmsgid "${one}"\nmsgid_plural "${other}"\nmsgstr[0] ""\nmsgstr[1] ""\n\nmsgid "Keep"\nmsgstr ""\n`,
    );
    let entries;
    captureErr(() => {
      entries = fmt().scanSource(root, 'en').entries;
    });
    assert.deepEqual(entries.map((e) => e.key), ['Keep']);
  });
}

test('the plurals fixture scan matches its expected keys and forms', (t) => {
  const root = caseDir(t, 'plurals');
  assert.deepEqual(plain(fmt().scanSource(root, 'en').entries), expected('plurals'));
});

test('a source plural without msgid_plural is named on push and not sent', (t) => {
  const root = caseDir(t, 'plurals');
  const src = path.join(root, 'en.po');
  write(src, read(src).replace('msgid_plural "%d files"\n', ''));
  let keys;
  const err = captureErr(() => {
    keys = fmt().scanSource(root, 'en').entries.map((e) => e.key);
  });
  assert.ok(!keys.includes(FILE_KEY) && keys.includes('Save'));
  assert.ok(err.includes('left alone 1 plural entry without a msgid_plural'), err);
  assert.ok(err.includes("'%d file'"), err);
});

test('the multi-line msgid gives the same key from source and target', (t) => {
  const root = caseDir(t, 'basic');
  const en = Object.fromEntries(fmt().scanSource(root, 'en').entries.map((e) => [e.key, e.sourceText]));
  const de = Object.fromEntries(fmt().scanSource(root, 'de').entries.map((e) => [e.key, e.sourceText]));
  assert.equal(en[LONG], LONG);
  assert.ok(LONG in de);
  assert.ok(read(path.join(root, 'de.po')).includes('"newline\\n"'));
  assert.ok(read(path.join(root, 'en.po')).includes('a newline\\n"\n"second'));
});

test('msgid escapes are resolved once in the key', (t) => {
  const root = caseDir(t, 'basic');
  const entry = load(path.join(root, 'en.po')).entries().find((e) => e.key === LONG);
  assert.ok(entry.key.includes('"') && entry.key.includes('\t') && entry.key.includes('\\') && entry.key.includes('\n'));
  assert.ok(!entry.key.replace('\\ and', '').includes('\\'));
});

// --- pull: byte stability ----------------------------------------------------------------

test('pull updates the multi-line entry in place without adding a duplicate', (t) => {
  const root = caseDir(t, 'basic');
  const de = path.join(root, 'de.po');
  const before = read(de);
  const keysBefore = keysIn(de);
  pull(root, { [LONG]: 'Neuer Text\nzweite Zeile' });
  const after = read(de);
  const keysAfter = keysIn(de);
  assert.deepEqual(keysAfter, keysBefore);
  assert.equal(keysAfter.filter((k) => k === LONG).length, 1);
  const old = blockWith(before, 'Quote');
  const neu = blockWith(after, 'Quote');
  assert.ok(neu.startsWith(old.slice(0, old.indexOf('msgstr'))));
  assert.equal(load(de).entries()[4].msgstr, 'Neuer Text\nzweite Zeile');
  assert.deepEqual(blocks(after).filter((b) => b !== neu), blocks(before).filter((b) => b !== old));
});

test('pull changes only the entries it has text for', (t) => {
  const root = caseDir(t, 'basic');
  const de = path.join(root, 'de.po');
  const before = fs.readFileSync(de);
  pull(root, { [MENU_OPEN]: 'Aufmachen' });
  const after = fs.readFileSync(de);
  assert.notDeepEqual(after, before);
  const oldB = blocks(before.toString());
  const newB = blocks(after.toString());
  assert.equal(oldB.length, newB.length);
  const changed = newB.map((b, i) => i).filter((i) => oldB[i] !== newB[i]);
  assert.equal(changed.length, 1);
  assert.ok(newB[changed[0]].includes('msgstr "Aufmachen"'));
  assert.ok(newB[changed[0]].includes('#. Translators: the verb, as on a button.'));
  assert.ok(newB[changed[0]].includes('#: ../ui.c:10'));
});

test('a file pull has nothing to change in is not rewritten', (t) => {
  const root = caseDir(t, 'basic');
  const de = path.join(root, 'de.po');
  const before = fs.readFileSync(de);
  fs.utimesSync(de, 1, 1);
  pull(root, { [MENU_OPEN]: 'Öffnen', [BASEDIR]: 'Fehler: Basisverzeichnis %s ist kein Verzeichnis, wird übersprungen.\n' });
  assert.deepEqual(fs.readFileSync(de), before);
  assert.equal(fs.statSync(de).mtimeMs, 1000);
  assert.deepEqual(fs.readdirSync(root).filter((n) => n.startsWith('.') && n.endsWith('.tmp')), []);
});

test('a pull with no translations for the file does not touch it', (t) => {
  const root = caseDir(t, 'basic');
  const de = path.join(root, 'de.po');
  const before = fs.readFileSync(de);
  fs.utimesSync(de, 1, 1);
  pull(root, { 'Unknown key': 'x' });
  assert.deepEqual(fs.readFileSync(de), before);
  assert.equal(fs.statSync(de).mtimeMs, 1000);
});

test('plural entries are left byte-identical and reported (singular translation)', (t) => {
  const root = caseDir(t, 'basic');
  const before = read(path.join(root, 'de.po'));
  const pluralBlock = blockWith(before, 'msgid_plural "%d files"');
  const err = pull(root, { '%d file': 'SOLL NICHT ERSCHEINEN', [MENU_OPEN]: 'Aufmachen' });
  const after = read(path.join(root, 'de.po'));
  assert.equal(blocks(after).filter((b) => b === pluralBlock).length, 1);
  assert.ok(!after.includes('SOLL NICHT'));
  assert.ok(err.includes('left 1 key(s) unwritten') && err.includes('%d file'), err);
});

test('plural entries are copied empty into a new file without a note', (t) => {
  const root = caseDir(t, 'basic');
  const err = pull(root, { [BASEDIR]: 'x' }, { locale: 'fr' });
  const block = blockWith(read(path.join(root, 'fr.po')), 'msgid_plural');
  assert.ok(block.includes('msgstr[0] ""') && block.includes('msgstr[1] ""'));
  assert.ok(!err.includes('plural'));
});

test('obsolete entries and header comments survive a pull byte for byte', (t) => {
  const root = caseDir(t, 'basic');
  const before = read(path.join(root, 'de.po'));
  pull(root, { Save: 'Speichern', [MENU_OPEN]: 'Aufmachen' });
  const after = read(path.join(root, 'de.po'));
  assert.ok(after.startsWith(before.slice(0, before.indexOf('#: ../parser_include.c:123'))));
  assert.ok(after.endsWith('#~ msgid "Old string"\n#~ msgstr "Alter Text"\n'));
  assert.ok(after.includes('# Translator: Erika Muster, 2009.'));
});

test('a key only the target has is kept', (t) => {
  const root = caseDir(t, 'basic');
  pull(root, { Save: 'Speichern' });
  assert.ok(read(path.join(root, 'de.po')).includes('#. Only in the German file.\nmsgid "Only German"\nmsgstr "Nur Deutsch"'));
});

test('a translation with newlines, quotes and unicode reads back the same', (t) => {
  const root = caseDir(t, 'basic');
  const text = 'Zeile "eins"\n\tzweite \\ Zeile ü€\ndritte';
  pull(root, { [MENU_OPEN]: text });
  assert.equal(entryOf(root, 'de', MENU_OPEN).msgstr, text);
});

test('every control character survives a write and read', (t) => {
  const root = scratch(t);
  const controls = Array.from({ length: 0x1f }, (_, i) => String.fromCharCode(i + 1)).join('') + '\x7f';
  write(path.join(root, 'de.po'), 'msgid "x"\nmsgstr ""\n');
  pull(root, { x: `a${controls}` });
  assert.equal(load(path.join(root, 'de.po')).entries()[0].msgstr, `a${controls}`);
});

// --- fuzzy -------------------------------------------------------------------------------

test('an approved translation overwrites a fuzzy entry and clears flag and previous', (t) => {
  const root = caseDir(t, 'basic');
  const before = read(path.join(root, 'de.po'));
  assert.ok(before.includes('#, fuzzy') && before.includes('#| msgid'));
  pull(root, { [OUT_OF_MEMORY]: 'Fehler: Zu wenig Speicher.\n' }, { approved: true });
  const block = blockWith(read(path.join(root, 'de.po')), 'msgid "Error: Out of');
  assert.ok(!block.includes('fuzzy'));
  assert.ok(!block.includes('#|'));
  assert.ok(block.includes('msgstr "Fehler: Zu wenig Speicher.\\n"'));
  assert.ok(block.includes('# Translator note: please re-check this one.'));
  assert.ok(block.includes('#: ../parser_include.c:113'));
});

test('an approved translation equal to the fuzzy msgstr still clears the flag', (t) => {
  const root = caseDir(t, 'basic');
  pull(root, { [OUT_OF_MEMORY]: 'Fehler: Speicher voll\n' }, { approved: true });
  const block = blockWith(read(path.join(root, 'de.po')), 'msgid "Error: Out of');
  assert.ok(!block.includes('fuzzy') && !block.includes('#|'));
});

test('clearing fuzzy keeps the other flags on the line', (t) => {
  const root = scratch(t);
  write(
    path.join(root, 'de.po'),
    'msgid ""\nmsgstr ""\n"Language: de\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n' +
      '#, fuzzy, c-format\nmsgid "%d%% done"\nmsgstr "%d%% fertig?"\n',
  );
  write(path.join(root, 'en.po'), 'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n#, c-format\nmsgid "%d%% done"\nmsgstr ""\n');
  pull(root, { '%d%% done': '%d%% erledigt' });
  const text = read(path.join(root, 'de.po'));
  assert.ok(text.includes('#, c-format\nmsgid "%d%% done"\nmsgstr "%d%% erledigt"\n'));
  assert.ok(!text.includes('fuzzy'));
});

test('preview leaves a fuzzy entry alone and says so', (t) => {
  const root = caseDir(t, 'basic');
  const de = path.join(root, 'de.po');
  const before = fs.readFileSync(de);
  fs.utimesSync(de, 1, 1);
  const err = pull(root, { [OUT_OF_MEMORY]: 'Entwurf' }, { approved: false });
  assert.deepEqual(fs.readFileSync(de), before);
  assert.equal(fs.statSync(de).mtimeMs, 1000);
  assert.ok(err.includes('--preview left 1 fuzzy entry'), err);
});

test('preview still writes a non-fuzzy entry next to a fuzzy one', (t) => {
  const root = caseDir(t, 'basic');
  const before = read(path.join(root, 'de.po'));
  pull(root, { [OUT_OF_MEMORY]: 'Entwurf', [MENU_OPEN]: 'Aufmachen' }, { approved: false });
  const after = read(path.join(root, 'de.po'));
  assert.equal(blockWith(after, 'msgid "Error: Out of'), blockWith(before, 'msgid "Error: Out of'));
  assert.ok(after.includes('msgstr "Aufmachen"'));
});

test('a new entry made from a fuzzy source entry is not fuzzy', (t) => {
  const root = caseDir(t, 'basic');
  write(path.join(root, 'fr.po'), 'msgid ""\nmsgstr ""\n"Language: fr\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n');
  pull(root, { [OUT_OF_MEMORY]: 'Erreur : mémoire insuffisante.\n' }, { locale: 'fr' });
  const text = read(path.join(root, 'fr.po'));
  assert.ok(text.includes('msgstr "Erreur : mémoire insuffisante.\\n"'));
  assert.ok(!text.includes('fuzzy') && !text.includes('Out of Memory'));
});

// --- pull: new keys and new files --------------------------------------------------------

test('new keys go after the nearest preceding source entry', (t) => {
  const root = caseDir(t, 'basic');
  pull(root, { [STATE_OPEN]: 'Offen', Save: 'Speichern', Cancel: 'Abbrechen' });
  assert.deepEqual(keysIn(path.join(root, 'de.po')), [BASEDIR, OUT_OF_MEMORY, MENU_OPEN, STATE_OPEN, LONG, '%d file', 'Save', 'Cancel', 'Only German']);
  const text = read(path.join(root, 'de.po'));
  assert.equal(
    blockWith(text, 'msgctxt "state"'),
    '#. Translators: the adjective, as in "the door is open".\n#: ../ui.c:11\nmsgctxt "state"\nmsgid "Open"\nmsgstr "Offen"',
  );
  assert.equal(
    blockWith(text, 'msgid "Cancel"'),
    '#. Translators: keep it short.\n#. Shown on a button.\n#: ../ui.c:50\nmsgid "Cancel"\nmsgstr "Abbrechen"',
  );
  assert.ok(!text.includes('\n\n\n'));
  assert.ok(text.endsWith('#~ msgid "Old string"\n#~ msgstr "Alter Text"\n'));
});

test('a new first entry goes right after the header', (t) => {
  const root = scratch(t);
  const head = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n';
  write(path.join(root, 'en.po'), `${head}msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n`);
  write(path.join(root, 'de.po'), `${head}msgid "B"\nmsgstr "b"\n`);
  pull(root, { A: 'a' });
  assert.equal(read(path.join(root, 'de.po')), `${head}msgid "A"\nmsgstr "a"\n\nmsgid "B"\nmsgstr "b"\n`);
});

test('a target without a final newline keeps that', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n');
  write(path.join(root, 'de.po'), 'msgid "A"\nmsgstr "a"');
  pull(root, { B: 'b' });
  assert.equal(read(path.join(root, 'de.po')), 'msgid "A"\nmsgstr "a"\n\nmsgid "B"\nmsgstr "b"');
});

test('a missing target is created from the source with Language set', (t) => {
  const root = caseDir(t, 'basic');
  pull(root, { [MENU_OPEN]: 'Ouvrir', Save: 'Enregistrer' }, { locale: 'fr' });
  const text = read(path.join(root, 'fr.po'));
  assert.ok(text.includes('"Language: fr\\n"') && !text.includes('Language: en'));
  assert.ok(text.includes('"Language-Team: English\\n"'));
  assert.ok(text.includes('Content-Type: text/plain; charset=UTF-8'));
  assert.deepEqual(keysIn(path.join(root, 'fr.po')), [BASEDIR, OUT_OF_MEMORY, MENU_OPEN, STATE_OPEN, LONG, '%d file', 'Save', 'Cancel']);
  assert.ok(text.includes('msgctxt "menu"\nmsgid "Open"\nmsgstr "Ouvrir"'));
  assert.ok(text.includes('msgid "Save"\nmsgstr "Enregistrer"'));
  assert.ok(text.includes('msgid "Cancel"\nmsgstr ""'));
  assert.ok(!text.includes('Out of Memory') && !text.includes('fuzzy'));
  assert.ok(!text.includes('#~') && text.endsWith('msgstr ""\n') && !text.endsWith('\n\n'));
  assert.ok(!text.includes('\n\n\n'));
  assert.deepEqual(fs.readFileSync(path.join(root, 'en.po')), fs.readFileSync(path.join(FIXTURES, 'po', 'basic', 'en.po')));
});

test('a target is created from a POT with charset and language fixed', (t) => {
  const root = caseDir(t, 'pot');
  const f = fmt('languages/plugin-{locale}.po', 'languages/plugin.pot');
  pull(root, { Settings: 'Einstellungen', [`post type${SEP}Entry`]: 'Beitrag' }, { format: f });
  const file = path.join(root, 'languages', 'plugin-de.po');
  const text = read(file);
  assert.ok(text.includes('charset=UTF-8') && !text.includes('charset=CHARSET'));
  assert.ok(text.includes('"Language: de\\n"'));
  assert.ok(text.includes('msgid "Settings"\nmsgstr "Einstellungen"'));
  assert.ok(text.includes('msgctxt "post type"\nmsgid "Entry"\nmsgstr "Beitrag"'));
  assert.ok(text.includes("#. translators: %s is the user's name\n#: plugin.php:20\n#, php-format\n"));
  assert.ok(text.includes('msgid "Hello, %s"\nmsgstr ""'));
  assert.ok(load(file).entries()[0].is_header);
  assert.deepEqual(
    fs.readFileSync(path.join(root, 'languages', 'plugin.pot')),
    fs.readFileSync(path.join(FIXTURES, 'po', 'pot', 'languages', 'plugin.pot')),
  );
});

test('without any source file nothing is created and it says so', (t) => {
  const root = scratch(t);
  const err = pull(root, { A: 'a' }, { locale: 'fr' });
  assert.ok(!fs.existsSync(path.join(root, 'fr.po')));
  assert.ok(err.includes('no source file'), err);
});

test('a key neither file has is reported, not invented', (t) => {
  const root = caseDir(t, 'basic');
  const before = fs.readFileSync(path.join(root, 'de.po'));
  const err = pull(root, { 'Not anywhere': 'x' });
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), before);
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('round trip: pull then push keys are stable', (t) => {
  const root = caseDir(t, 'basic');
  const exp = expected('basic');
  const all = Object.fromEntries(exp.map(([k, text]) => [k, `T:${text}`]));
  pull(root, all, { locale: 'fr' });
  const fr = plain(fmt().scanSource(root, 'fr').entries);
  assert.deepEqual(fr.map(([k]) => k), exp.map(([k]) => k));
  assert.deepEqual(fr.map(([, v]) => v), exp.map(([, v]) => v));
  pull(root, all);
  const deKeys = keysIn(path.join(root, 'de.po'));
  assert.equal(deKeys.length, new Set(deKeys).size);
  assert.deepEqual(deKeys.filter((k) => k !== 'Only German'), exp.map(([k]) => k));
  const again = fs.readFileSync(path.join(root, 'de.po'));
  pull(root, all);
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), again);
});

test('pulling the source locale never writes into the pot', (t) => {
  const root = scratch(t);
  const pot = write(path.join(root, 't.pot'), 'msgid "one"\nmsgstr ""\n');
  const err = pull(root, { one: 'one' }, { locale: 'en', format: fmt('{locale}.po', 't.pot') });
  assert.equal(read(pot), 'msgid "one"\nmsgstr ""\n');
  assert.ok(err.includes('source locale'), err);
});

test('an empty target file is created from the source', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid ""\nmsgstr ""\n"Language: en\\n"\n\nmsgid "a"\nmsgstr ""\n');
  write(path.join(root, 'de.po'), '');
  pull(root, { a: 'A' });
  const text = read(path.join(root, 'de.po'));
  assert.ok(text.includes('"Language: de\\n"') && text.includes('msgstr "A"'));
});

test('an obsolete entry is replaced when its key is inserted', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n');
  write(path.join(root, 'de.po'), 'msgid "A"\nmsgstr "a"\n\n#~ msgid "B"\n#~ msgstr "b-old"\n\n#~ msgid "C"\n#~ msgstr "c"\n');
  pull(root, { B: 'b' });
  const text = read(path.join(root, 'de.po'));
  assert.ok(!text.includes('b-old'));
  assert.ok(text.includes('msgid "B"\nmsgstr "b"'));
  assert.ok(text.includes('#~ msgid "C"\n#~ msgstr "c"'));
  assert.deepEqual(keysIn(path.join(root, 'de.po')), ['A', 'B']);
});

test('a second identical pull writes nothing', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "a\\n"\nmsgstr ""\n\nmsgid "b "\nmsgstr ""\n');
  write(path.join(root, 'de.po'), 'msgid "a\\n"\nmsgstr ""\n');
  const tr = { 'a\n': 'A', 'b ': 'B' };
  pull(root, tr);
  const first = fs.readFileSync(path.join(root, 'de.po'));
  fs.utimesSync(path.join(root, 'de.po'), 1, 1);
  pull(root, tr);
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), first);
  assert.equal(fs.statSync(path.join(root, 'de.po')).mtimeMs, 1000);
  assert.ok(first.toString().includes('msgstr "B "'));
});

// --- msgid edges and escapes -------------------------------------------------------------

test('pull puts back the msgid newline the server stripped', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "Usage: x\\n"\nmsgstr ""\n\nmsgid "Name: "\nmsgstr ""\n');
  write(path.join(root, 'de.po'), 'msgid "Usage: x\\n"\nmsgstr ""\n');
  pull(root, { 'Usage: x\n': 'Verwendung: x', 'Name: ': 'Ime:' });
  const text = read(path.join(root, 'de.po'));
  assert.ok(text.includes('msgstr "Verwendung: x\\n"'));
  assert.ok(text.includes('msgstr "Ime: "'));
});

test('a blocktrans-style msgid keeps its leading and trailing whitespace', (t) => {
  const root = scratch(t);
  write(path.join(root, 'de.po'), 'msgid ""\n"\\n"\n"    Hello\\n"\n"  "\nmsgstr ""\n');
  pull(root, { '\n    Hello\n  ': 'Hallo' });
  const [entry] = load(path.join(root, 'de.po')).entries();
  assert.equal(entry.msgstr, '\n    Hallo\n  ');
});

test('a translation that brings its own edges is left as it is', (t) => {
  const root = scratch(t);
  write(path.join(root, 'de.po'), 'msgid "a\\n"\nmsgstr ""\n');
  pull(root, { 'a\n': 'b\n' });
  assert.ok(read(path.join(root, 'de.po')).includes('msgstr "b\\n"'));
});

for (const [msgid, translation, written] of [
  ['Hello\n', 'Hallo ', 'Hallo \n'],
  ['Hello\n', '\nHallo', 'Hallo\n'],
  ['Hello', 'Hallo\n', 'Hallo'],
  ['\nHello', 'Hallo\n', '\nHallo'],
  ['  Hello  ', 'Hallo', '  Hallo  '],
  ['Hello ', '\tHallo', '\tHallo '],
]) {
  test(`newline edges always follow the msgid: ${JSON.stringify([msgid, translation])}`, (t) => {
    const root = scratch(t);
    const esc = msgid.replaceAll('\n', '\\n');
    write(path.join(root, 'de.po'), `msgid "${esc}"\nmsgstr ""\n`);
    pull(root, { [msgid]: translation });
    assert.equal(load(path.join(root, 'de.po')).entries()[0].msgstr, written);
  });
}

test('octal and hex escapes are UTF-8 bytes', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "caf\\303\\251"\nmsgstr ""\n\nmsgid "na\\xc3\\xafve"\nmsgstr ""\n');
  assert.deepEqual(fmt().scanSource(root, 'en').entries.map((e) => e.key), ['café', 'naïve']);
});

for (const literal of ['"\\x110000"', '"\\000"', '"\\303"', '"\\xff\\xfe"', '"\\q"']) {
  test(`a bad escape is a ConfigError naming the line: ${literal}`, (t) => {
    const root = scratch(t);
    write(path.join(root, 'en.po'), `msgid "ok"\nmsgstr ""\n\nmsgid ${literal}\nmsgstr ""\n`);
    raises(() => fmt().scanSource(root, 'en'), /en\.po:4/);
  });
}

test('a UTF-8 character split across continuation lines is read', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid ""\n"caf\\303"\n"\\251"\nmsgstr ""\n');
  assert.deepEqual(fmt().scanSource(root, 'en').entries.map((e) => e.key), ['café']);
});

// --- CRLF and BOM ------------------------------------------------------------------------

const countOf = (buf, s) => buf.toString('latin1').split(s).length - 1;

test('a rewrite keeps CRLF and the BOM', (t) => {
  const root = caseDir(t, 'crlf');
  const before = fs.readFileSync(path.join(root, 'de.po'));
  assert.deepEqual([...before.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  assert.equal(countOf(before, '\r\n'), countOf(before, '\n'));
  pull(root, { [STATE_OPEN]: 'Offen', [LONG]: 'Neu', [OUT_OF_MEMORY]: 'Speicher!\n' });
  const after = fs.readFileSync(path.join(root, 'de.po'));
  assert.notDeepEqual(after, before);
  assert.deepEqual([...after.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  assert.notDeepEqual([...after.subarray(3, 6)], [0xef, 0xbb, 0xbf]);
  assert.equal(countOf(after, '\r\n'), countOf(after, '\n'));
  assert.ok(after.toString().includes('msgid "Open"\r\nmsgstr "Offen"\r\n'));
});

test('an untouched CRLF file is byte identical', (t) => {
  const root = caseDir(t, 'crlf');
  const before = fs.readFileSync(path.join(root, 'de.po'));
  pull(root, { [MENU_OPEN]: 'Öffnen' });
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), before);
});

test('a file created from a CRLF+BOM source is CRLF with a BOM', (t) => {
  const root = caseDir(t, 'crlf');
  pull(root, { Save: 'Enregistrer' }, { locale: 'fr' });
  const data = fs.readFileSync(path.join(root, 'fr.po'));
  assert.deepEqual([...data.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  assert.equal(countOf(data, '\r\n'), countOf(data, '\n'));
  assert.ok(countOf(data, '\r\n') > 10);
  assert.deepEqual([...data.subarray(-2)], [0x0d, 0x0a]);
});

test('a CRLF msgid gives the same keys as the LF one', (t) => {
  const lf = fmt().scanSource(caseDir(t, 'basic'), 'de').entries.map((e) => e.key);
  const crlf = fmt().scanSource(caseDir(t, 'crlf'), 'de').entries.map((e) => e.key);
  assert.deepEqual(lf, crlf);
  assert.ok(lf.includes(LONG));
});

test('a mixed line ending file keeps every untouched line as it was', (t) => {
  const root = scratch(t);
  const original = 'msgid "a"\nmsgstr ""\r\n\nmsgid "b"\nmsgstr ""\n\nmsgid "c"\nmsgstr ""\n';
  write(path.join(root, 'de.po'), original);
  pull(root, { b: 'B' });
  assert.equal(read(path.join(root, 'de.po')), original.replace('msgid "b"\nmsgstr ""', 'msgid "b"\nmsgstr "B"'));
});

test('a new entry from a CRLF source follows the LF target', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "a"\r\nmsgstr ""\r\n\r\nmsgid "b"\r\nmsgstr ""\r\n');
  write(path.join(root, 'de.po'), 'msgid "a"\nmsgstr "A"\n');
  pull(root, { b: 'B' });
  assert.ok(!read(path.join(root, 'de.po')).includes('\r'));
});

// --- refused input -----------------------------------------------------------------------

const writeCharset = (file, charset) =>
  write(file, `msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=${charset}\\n"\n\nmsgid "A"\nmsgstr ""\n`);

for (const charset of ['ISO-8859-2', 'windows-1250', 'koi8-r']) {
  test(`a non-UTF-8 charset is refused and names msgconv: ${charset}`, (t) => {
    const root = scratch(t);
    writeCharset(path.join(root, 'en.po'), charset);
    raises(() => fmt().scanSource(root, 'en'), /msgconv/);
    fs.copyFileSync(path.join(root, 'en.po'), path.join(root, 'de.po'));
    writeCharset(path.join(root, 'en.po'), 'UTF-8');
    raises(() => pull(root, { A: 'a' }), /msgconv/);
  });
}

for (const charset of ['UTF-8', 'utf-8', 'UTF8', 'CHARSET']) {
  test(`UTF-8 spellings and the POT placeholder are accepted: ${charset}`, (t) => {
    const root = scratch(t);
    writeCharset(path.join(root, 'en.po'), charset);
    assert.deepEqual(fmt().scanSource(root, 'en').entries.map((e) => e.key), ['A']);
  });
}

test('bytes that are not UTF-8 are refused and name msgconv', (t) => {
  const root = scratch(t);
  fs.writeFileSync(
    path.join(root, 'en.po'),
    Buffer.concat([
      Buffer.from('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "caf'),
      Buffer.from([0xe9]),
      Buffer.from('"\nmsgstr ""\n'),
    ]),
  );
  raises(() => fmt().scanSource(root, 'en'), /msgconv/);
});

test('a duplicate entry is refused', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "A"\nmsgstr ""\n\nmsgid "B"\nmsgstr ""\n\nmsgid "A"\nmsgstr ""\n');
  raises(() => fmt().scanSource(root, 'en'), /duplicate/);
});

test('a duplicate hidden by different line wrapping is refused', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "Hello world"\nmsgstr ""\n\nmsgid ""\n"Hello "\n"world"\nmsgstr ""\n');
  raises(() => fmt().scanSource(root, 'en'), /duplicate/);
});

test('the same msgid under different contexts is not a duplicate', (t) => {
  const keys = fmt().scanSource(caseDir(t, 'basic'), 'en').entries.map((e) => e.key);
  assert.equal(keys.length, new Set(keys).size);
  assert.ok(keys.includes(MENU_OPEN) && keys.includes(STATE_OPEN));
});

test('a target with a duplicate is not touched by pull', (t) => {
  const root = caseDir(t, 'basic');
  const dup = path.join(root, 'de.po');
  fs.writeFileSync(dup, Buffer.concat([fs.readFileSync(dup), Buffer.from('\nmsgid "Only German"\nmsgstr "Nochmal"\n')]));
  const before = fs.readFileSync(dup);
  raises(() => pull(root, { Save: 'Speichern' }), /duplicate/);
  assert.deepEqual(fs.readFileSync(dup), before);
});

test('a malformed file names file and line', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "A"\nmsgstr ""\n\nthis is not po\n');
  raises(() => fmt().scanSource(root, 'en'), /en\.po:4/);
});

test('msgid_plural after msgstr is refused', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "a"\nmsgstr ""\nmsgid_plural "as"\n');
  raises(() => fmt().scanSource(root, 'en'), /msgid_plural after msgstr/);
});

// --- config ------------------------------------------------------------------------------

for (const pattern of ['en.po', 'locale/de.po', '{locale}.json', '{locale}.pot', '{locale}/*.po', '*/{locale}.po', '../{locale}.po', 'a/../{locale}.po', '/abs/{locale}.po', 'a\\{locale}.po', '']) {
  test(`a bad path pattern is refused: ${JSON.stringify(pattern)}`, () => {
    raises(() => po.validatePattern(pattern), /./);
    raises(() => getFormat('po', pattern, 'en'), /./);
  });
}

for (const pattern of ['{locale}.po', 'locale/{locale}/LC_MESSAGES/django.po', 'languages/plugin-{locale}.po']) {
  test(`a good path pattern is accepted: ${pattern}`, () => {
    assert.equal(po.validatePattern(pattern), pattern);
  });
}

test('the default path is {locale}.po', (t) => {
  const root = scratch(t);
  write(path.join(root, 'en.po'), 'msgid "A"\nmsgstr ""\n');
  const f = getFormat('po', null, 'en');
  assert.equal(f.pathForLocale(root, 'de'), path.join(root, 'de.po'));
  assert.deepEqual(f.scanSource(root, 'en').entries.map((e) => e.key), ['A']);
});

for (const sp of ['', '/abs/plugin.pot', '../plugin.pot', 'a/../plugin.pot', 'plugin.json', 'plugin', 'lang/*.pot', 'lang/{locale}.pot', 'a\\plugin.pot']) {
  test(`a bad source_path is refused: ${JSON.stringify(sp)}`, () => {
    raises(() => getFormat('po', '{locale}.po', 'en', sp), /./);
  });
}

for (const name of ['json', 'docusaurus-code-json']) {
  test(`source_path is refused for ${name}`, () => {
    raises(() => getFormat(name, null, 'en', 'languages/plugin.pot'), /source_path is only used by format 'po'/);
  });
}

test('po is listed in the unknown format error', () => {
  raises(() => getFormat('yaml'), /docusaurus-code-json, json, po/);
});

for (const locale of ['../x', 'a/b', 'd*', '{locale}', '..', '.hidden', '']) {
  test(`a locale that is not a plain name is refused: ${JSON.stringify(locale)}`, (t) => {
    raises(() => fmt().pathForLocale(scratch(t), locale), /./);
  });
}

// --- Plural-Forms header on a new file ---------------------------------------------------

const POT_WITH_PLACEHOLDERS =
  'msgid ""\nmsgstr ""\n"Language: \\n"\n"Content-Type: text/plain; charset=CHARSET\\n"\n' +
  '"Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;\\n"\n\nmsgid "Open"\nmsgstr ""\n';

function createFromPot(root, locale = 'de', text = POT_WITH_PLACEHOLDERS) {
  write(path.join(root, 'messages.pot'), text);
  captureErr(() =>
    getFormat('po', '{locale}.po', 'en', 'messages.pot').writeTranslations(root, locale, asMap({ Open: 'Öffnen' }), {}),
  );
  return path.join(root, `${locale}.po`);
}

test('a target created from a POT gets the language real plural forms', (t) => {
  const text = read(createFromPot(scratch(t)));
  assert.ok(!text.includes('INTEGER') && !text.includes('EXPRESSION'));
  assert.ok(text.includes('"Plural-Forms: nplurals=2; plural=(n != 1);\\n"'));
  assert.ok(text.includes('charset=UTF-8') && text.includes('Language: de'));
  assert.ok(!text.includes('fuzzy'));
});

test("an existing target's Plural-Forms header is not touched", (t) => {
  const root = scratch(t);
  write(path.join(root, 'messages.pot'), POT_WITH_PLACEHOLDERS);
  const real = 'nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : 1);';
  write(
    path.join(root, 'ru.po'),
    `msgid ""\nmsgstr ""\n"Language: ru\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n"Plural-Forms: ${real}\\n"\n\nmsgid "Open"\nmsgstr ""\n`,
  );
  getFormat('po', '{locale}.po', 'en', 'messages.pot').writeTranslations(root, 'ru', asMap({ Open: 'Открыть' }), {});
  assert.ok(read(path.join(root, 'ru.po')).includes(`Plural-Forms: ${real}`));
});

test('a real Plural-Forms rule in the source survives creation', (t) => {
  const rule = 'nplurals=2; plural=(n != 1);';
  const text = read(createFromPot(scratch(t), 'de', POT_WITH_PLACEHOLDERS.replace('nplurals=INTEGER; plural=EXPRESSION;', rule)));
  assert.ok(text.includes(`Plural-Forms: ${rule}`));
});

test('a leading-space placeholder Plural-Forms field is dropped', (t) => {
  const text = read(createFromPot(scratch(t), 'de', POT_WITH_PLACEHOLDERS.replace('"Plural-Forms', '" Plural-Forms')));
  assert.ok(!text.includes('EXPRESSION'));
});

// --- plurals: pull in place --------------------------------------------------------------

const pluralRoot = (t) => caseDir(t, 'plurals');

test('de plural is written in place and the rest is byte identical', (t) => {
  const root = pluralRoot(t);
  const before = read(path.join(root, 'de.po'));
  pullPlurals(root, 'de', { [CART_KEY]: { one: '%d Artikel', other: '%d Artikel (mehrere)' } });
  const after = read(path.join(root, 'de.po'));
  assert.deepEqual(msgstrs(root, 'de', CART_KEY), ['%d Artikel', '%d Artikel (mehrere)']);
  const want = before.replace('msgstr[0] ""\nmsgstr[1] ""\n', 'msgstr[0] "%d Artikel"\nmsgstr[1] "%d Artikel (mehrere)"\n');
  assert.notEqual(want, before);
  assert.equal(after, want);
});

test('sl has four forms in gettext order', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'sl', { [FILE_KEY]: { one: '%d datoteka', two: '%d datoteki', few: '%d datoteke', other: '%d datotek' } });
  assert.deepEqual(msgstrs(root, 'sl', FILE_KEY), ['%d datoteka', '%d datoteki', '%d datoteke', '%d datotek']);
});

test('pl takes one, few, many from the server four categories', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'pl', { [FILE_KEY]: { one: '%d plik', few: '%d pliki', many: '%d plikow', other: '%d pliku' } });
  assert.deepEqual(msgstrs(root, 'pl', FILE_KEY), ['%d plik', '%d pliki', '%d plikow']);
});

test('a regional locale uses the base language rule', (t) => {
  const root = pluralRoot(t);
  fs.copyFileSync(path.join(root, 'de.po'), path.join(root, 'de-AT.po'));
  pullPlurals(root, 'de-AT', { [CART_KEY]: { one: 'a', other: 'b' } }, { language: 'de-AT' });
  assert.deepEqual(msgstrs(root, 'de-AT', CART_KEY), ['a', 'b']);
});

test('an unchanged plural is not rewritten', (t) => {
  const root = pluralRoot(t);
  const before = fs.readFileSync(path.join(root, 'de.po'));
  pullPlurals(root, 'de', { [FILE_KEY]: { one: '%d Datei', other: '%d Dateien' } });
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), before);
});

test('extra msgstr indexes are removed', (t) => {
  const root = pluralRoot(t);
  const de = path.join(root, 'de.po');
  write(de, read(de).replace('msgstr[1] "%d Dateien"\n', 'msgstr[1] "%d Dateien"\nmsgstr[2] "zu viel"\n'));
  pullPlurals(root, 'de', { [FILE_KEY]: { one: '%d Datei', other: '%d Dateien!' } });
  assert.deepEqual(msgstrs(root, 'de', FILE_KEY), ['%d Datei', '%d Dateien!']);
  assert.ok(!read(de).includes('zu viel'));
});

test('a plural key whose target entry is singular is skipped', (t) => {
  const root = pluralRoot(t);
  const before = fs.readFileSync(path.join(root, 'de.po'));
  const err = pullPlurals(root, 'de', { Save: { one: 'a', other: 'b' } });
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), before);
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('a singular translation for a plural entry is still skipped', (t) => {
  const root = pluralRoot(t);
  const before = fs.readFileSync(path.join(root, 'de.po'));
  const err = pullPlurals(root, 'de', {}, { translations: { [FILE_KEY]: 'nope' } });
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), before);
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('an empty form is not written', (t) => {
  const root = pluralRoot(t);
  const before = fs.readFileSync(path.join(root, 'de.po'));
  const err = pullPlurals(root, 'de', { [CART_KEY]: { one: 'x', other: '' } });
  assert.deepEqual(fs.readFileSync(path.join(root, 'de.po')), before);
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('a plural absent from the export never blanks existing forms', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'de.po');
  const before = fs.readFileSync(file);
  pullPlurals(root, 'de', {}, { translations: { Save: 'Speichern' } });
  assert.deepEqual(fs.readFileSync(file), before);
  pullPlurals(root, 'de', { [CART_KEY]: { one: 'x', other: 'y' } });
  assert.notDeepEqual(fs.readFileSync(file), before);
  assert.deepEqual(msgstrs(root, 'de', FILE_KEY), ['%d Datei', '%d Dateien']);
});

test('a plural missing a CLDR category the map needs is refused, never written', (t) => {
  const root = pluralRoot(t);
  const before = fs.readFileSync(path.join(root, 'sl.po'));
  const err = pullPlurals(root, 'sl', { [FILE_KEY]: { one: 'a', other: 'd' } });
  assert.deepEqual(fs.readFileSync(path.join(root, 'sl.po')), before);
  assert.ok(err.includes('did not send every plural form'), err);
});

test('a CRLF file stays CRLF when a plural is written', (t) => {
  const root = pluralRoot(t);
  const de = path.join(root, 'de.po');
  fs.writeFileSync(de, fs.readFileSync(de, 'latin1').replaceAll('\n', '\r\n'), 'latin1');
  pullPlurals(root, 'de', { [CART_KEY]: { one: '%d Artikel', other: '%d Artikel!' } });
  const data = fs.readFileSync(de);
  assert.equal(countOf(data, '\r\n'), countOf(data, '\n'));
  assert.ok(data.toString().includes('msgstr[1] "%d Artikel!"\r\n'));
});

// --- plurals: header refusal -------------------------------------------------------------

test('a header that disagrees with the language is refused and named', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'sl.po');
  write(file, read(file).replace(po.pluralFormsHeader(po.GETTEXT_PLURALS.get('sl')), 'nplurals=2; plural=(n != 1);'));
  const before = fs.readFileSync(file);
  const err = pullPlurals(root, 'sl', { [FILE_KEY]: { one: 'a', two: 'b', few: 'c', other: 'd' } });
  assert.deepEqual(fs.readFileSync(file), before);
  assert.ok(err.includes('nplurals=2') && err.includes('4 plural forms') && err.includes("'%d file'"), err);
  assert.ok(err.includes('Set its Plural-Forms header to "nplurals=4; plural=(n%100==1'), err);
  assert.ok(err.includes('pull --full'), err);
});

test('a header without Plural-Forms is refused', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'de.po');
  write(file, read(file).replace('"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n', ''));
  const before = fs.readFileSync(file);
  const err = pullPlurals(root, 'de', { [CART_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(fs.readFileSync(file), before);
  assert.ok(err.includes('no usable Plural-Forms header') && err.includes("'cart\\x04%d item'"), err);
});

test('a POT placeholder header counts as absent', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'de.po');
  write(file, read(file).replace('nplurals=2; plural=(n != 1);', 'nplurals=INTEGER; plural=EXPRESSION;'));
  const before = fs.readFileSync(file);
  const err = pullPlurals(root, 'de', { [CART_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(fs.readFileSync(file), before);
  assert.ok(err.includes('no usable Plural-Forms header'), err);
});

function writeXx(root, header, forms) {
  const file = path.join(root, 'xx.po');
  let body = 'msgid ""\nmsgstr ""\n"Language: xx\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n';
  if (header !== null) body += `"Plural-Forms: ${header}\\n"\n`;
  body += '\nmsgid "%d file"\nmsgid_plural "%d files"\n';
  for (let i = 0; i < forms; i++) body += `msgstr[${i}] ""\n`;
  return write(file, body);
}

test('an unknown language with two forms and n != 1 is accepted', (t) => {
  const root = pluralRoot(t);
  writeXx(root, 'nplurals=2; plural=(n != 1);', 2);
  pullPlurals(root, 'xx', { [FILE_KEY]: { other: 'b', one: 'a' } });
  assert.deepEqual(msgstrs(root, 'xx', FILE_KEY), ['a', 'b']);
});

test('an unknown language with three forms is refused even when the counts agree', (t) => {
  const root = pluralRoot(t);
  const file = writeXx(root, 'nplurals=3; plural=(n > 2 ? 2 : n);', 3);
  const before = fs.readFileSync(file);
  const err = pullPlurals(root, 'xx', { [FILE_KEY]: { other: 'c', one: 'a', few: 'b' } });
  assert.deepEqual(fs.readFileSync(file), before);
  assert.ok(err.includes('nplurals=3') && err.includes("not in taia-strings' gettext table"), err);
});

test('an unknown language whose expression puts n=1 elsewhere is refused', (t) => {
  const root = pluralRoot(t);
  const file = writeXx(root, 'nplurals=2; plural=(n == 1);', 2);
  const before = fs.readFileSync(file);
  const err = pullPlurals(root, 'xx', { [FILE_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(fs.readFileSync(file), before);
  assert.ok(err.includes('does not give n=1 the first form'), err);
});

test('an unknown language with one form is accepted', (t) => {
  const root = pluralRoot(t);
  writeXx(root, 'nplurals=1; plural=0;', 1);
  pullPlurals(root, 'xx', { [FILE_KEY]: { other: 'a' } });
  assert.deepEqual(msgstrs(root, 'xx', FILE_KEY), ['a']);
});

test('an unknown language with another count is refused', (t) => {
  const root = pluralRoot(t);
  const file = writeXx(root, 'nplurals=2; plural=(n != 1);', 2);
  const text = read(file);
  const err = pullPlurals(root, 'xx', { [FILE_KEY]: { one: 'a', few: 'b', other: 'c' } });
  assert.equal(read(file), text);
  assert.ok(err.includes('nplurals=2') && err.includes('3 plural forms'), err);
});

test('a header refusal outside the table never advises more than two forms', (t) => {
  const root = pluralRoot(t);
  writeXx(root, null, 2);
  const err = pullPlurals(root, 'xx', { [FILE_KEY]: { one: 'a', few: 'b', other: 'c' } }, { language: 'xx' });
  assert.ok(err.includes('untouched'), err);
  assert.ok(!err.includes('nplurals=3'), err);
  assert.ok(err.includes('one form, or two (n != 1)'), err);
});

test('an equivalent expression with other spacing is accepted for de and sl', (t) => {
  const root = pluralRoot(t);
  const setHeader = (locale, old, neu) => {
    const file = path.join(root, `${locale}.po`);
    const text = read(file);
    assert.ok(text.includes(old));
    write(file, text.replace(old, neu));
  };
  setHeader('de', 'plural=(n != 1);', 'plural = n!=1 ;');
  pullPlurals(root, 'de', { [CART_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(msgstrs(root, 'de', CART_KEY), ['a', 'b']);
  setHeader(
    'sl',
    'plural=(n%100==1 ? 0 : n%100==2 ? 1 : n%100==3 || n%100==4 ? 2 : 3);',
    'plural= n % 100 == 1 ? 0 : (n % 100 == 2 ? 1 : ((n % 100 == 3) || (n % 100 == 4)) ? 2 : 3)',
  );
  pullPlurals(root, 'sl', { [FILE_KEY]: { one: 'a', two: 'b', few: 'c', other: 'd' } });
  assert.deepEqual(msgstrs(root, 'sl', FILE_KEY), ['a', 'b', 'c', 'd']);
});

for (const expr of ['', 'nonsense', 'n >> 1', '(n != 1', 'n ? 1', "__import__('os')"]) {
  test(`an unreadable or missing expression is refused: ${JSON.stringify(expr)}`, (t) => {
    const root = pluralRoot(t);
    const file = path.join(root, 'de.po');
    write(file, read(file).replace('plural=(n != 1);', `plural=${expr};`));
    const before = fs.readFileSync(file);
    const err = pullPlurals(root, 'de', { [CART_KEY]: { one: 'a', other: 'b' } });
    assert.deepEqual(fs.readFileSync(file), before);
    assert.ok(err.includes('differs from the standard one for de'), err);
  });
}

test('a header with nplurals but no expression is refused', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'de.po');
  write(file, read(file).replace('nplurals=2; plural=(n != 1);', 'nplurals=2;'));
  const before = fs.readFileSync(file);
  const err = pullPlurals(root, 'de', { [CART_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(fs.readFileSync(file), before);
  assert.ok(err.includes('differs from the standard one for de'), err);
});

test('an expression that agrees only for small n is refused', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'de.po');
  write(file, read(file).replace('plural=(n != 1);', 'plural=(n > 1000 ? 0 : n != 1);'));
  const before = fs.readFileSync(file);
  pullPlurals(root, 'de', { [CART_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(fs.readFileSync(file), before);
});

// --- plurals: fuzzy, insertion, new files ------------------------------------------------

test('preview keeps a fuzzy plural and an approved pull clears it', (t) => {
  const root = pluralRoot(t);
  const forms = { one: '%d plik', few: '%d pliki', many: '%d plikow', other: 'x' };
  const before = fs.readFileSync(path.join(root, 'pl.po'));
  const err = pullPlurals(root, 'pl', { [FILE_KEY]: { ...forms, one: 'NEW' } }, { approved: false });
  assert.deepEqual(fs.readFileSync(path.join(root, 'pl.po')), before);
  assert.ok(err.includes('--preview left 1 fuzzy entry'), err);
  pullPlurals(root, 'pl', { [FILE_KEY]: { ...forms, one: 'NEW' } }, { approved: true });
  const block = read(path.join(root, 'pl.po')).split('\n\n').find((b) => b.includes('msgid_plural "%d files"'));
  assert.ok(!block.includes('fuzzy') && !block.includes('#|'));
  assert.ok(block.includes('#, c-format'));
  assert.ok(block.includes('msgstr[0] "NEW"') && block.includes('msgstr[2] "%d plikow"'));
});

test('a missing plural is inserted after its nearest preceding source entry', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'sl', { [CART_KEY]: { one: 'a', two: 'b', few: 'c', other: 'd' } });
  assert.deepEqual(keysIn(path.join(root, 'sl.po')), ['Save', FILE_KEY, CART_KEY, 'Cancel']);
  assert.deepEqual(msgstrs(root, 'sl', CART_KEY), ['a', 'b', 'c', 'd']);
  const block = read(path.join(root, 'sl.po')).split('\n\n').find((b) => b.includes('msgctxt'));
  assert.ok(block.startsWith('#. Translators: items in the shopping cart.'));
  assert.ok(!block.includes('fuzzy'));
});

test('a new target file gets the language plural forms and filled entries', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'hr', { [FILE_KEY]: { one: 'a', few: 'b', other: 'c' } });
  const text = read(path.join(root, 'hr.po'));
  assert.ok(text.includes('"Plural-Forms: nplurals=3; plural=(n%10==1 && n%100!=11'));
  assert.ok(!text.includes('(n != 1)'));
  assert.ok(text.includes('Language: hr'));
  assert.deepEqual(msgstrs(root, 'hr', FILE_KEY), ['a', 'b', 'c']);
  assert.deepEqual(msgstrs(root, 'hr', CART_KEY), ['', '', '']);
  const cats = ['zero', 'one', 'two', 'few', 'many', 'other'];
  pullPlurals(root, 'ar', { [FILE_KEY]: Object.fromEntries(cats.map((c) => [c, c])) });
  assert.deepEqual(msgstrs(root, 'ar', FILE_KEY), cats);
});

test('a new file for an unknown language drops the source Plural-Forms', (t) => {
  const root = pluralRoot(t);
  const err = pullPlurals(root, 'xx', { [FILE_KEY]: { one: 'a', other: 'b' } }, { translations: { Save: 'S' } });
  assert.ok(!read(path.join(root, 'xx.po')).includes('Plural-Forms'));
  assert.deepEqual(msgstrs(root, 'xx', FILE_KEY), ['', '']);
  assert.ok(err.includes("xx is not in taia-strings' gettext table"), err);
  pullPlurals(root, 'yy', { [FILE_KEY]: { one: 'a', few: 'b', other: 'c' } });
  assert.ok(!fs.existsSync(path.join(root, 'yy.po')));
});

for (const tag of ['fil', 'tl']) {
  test(`a file created for a language outside the table refuses plurals on every pull: ${tag}`, (t) => {
    const root = pluralRoot(t);
    const forms = { one: 'a', other: 'b' };
    const err = pullPlurals(root, tag, { [FILE_KEY]: forms }, { translations: { Save: 'I-save' } });
    const file = path.join(root, `${tag}.po`);
    assert.equal(entryOf(root, tag, 'Save').msgstr, 'I-save');
    assert.deepEqual([...entryOf(root, tag, FILE_KEY).msgstr_plural], [[0, ''], [1, '']]);
    assert.ok(err.includes(`${tag} is not in taia-strings' gettext table`) && err.includes('pull --full'), err);
    assert.ok(!read(file).includes('Plural-Forms'));
    const before = fs.readFileSync(file);
    const err2 = pullPlurals(root, tag, { [FILE_KEY]: forms });
    assert.deepEqual(fs.readFileSync(file), before);
    assert.ok(err2.includes('no usable Plural-Forms header'), err2);
  });
}

test('Plural-Forms is added to a new file when the source header has none', (t) => {
  const root = pluralRoot(t);
  const src = path.join(root, 'en.po');
  write(src, read(src).replace('"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n', ''));
  pullPlurals(root, 'fr', { [FILE_KEY]: { one: '%d fichier', other: '%d fichiers' } });
  assert.ok(read(path.join(root, 'fr.po')).includes('"Plural-Forms: nplurals=2; plural=(n > 1);\\n"'));
  assert.deepEqual(msgstrs(root, 'fr', FILE_KEY), ['%d fichier', '%d fichiers']);
});

const sparseTarget = (root) =>
  write(
    path.join(root, 'de.po'),
    'msgid ""\nmsgstr ""\n"Language: de\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\nmsgid "Save"\nmsgstr "Speichern"\n',
  );

test('a singular translation for a plural source entry is not inserted', (t) => {
  const root = pluralRoot(t);
  const file = sparseTarget(root);
  const err = pullPlurals(root, 'de', {}, { translations: { [FILE_KEY]: 'wrong shape', Cancel: 'Abbrechen' } });
  assert.deepEqual(keysIn(file), ['Save', 'Cancel']);
  assert.ok(!read(file).includes('msgid_plural'));
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('plural forms for a singular source entry are not inserted', (t) => {
  const root = pluralRoot(t);
  const file = sparseTarget(root);
  const err = pullPlurals(root, 'de', {
    Cancel: { one: 'a', other: 'b' },
    [FILE_KEY]: { one: '%d Datei', other: '%d Dateien' },
  });
  const entries = load(file).entries().filter((e) => !e.is_header);
  assert.deepEqual(entries.map((e) => e.key), ['Save', FILE_KEY]);
  assert.equal(entries[1].msgid_plural, '%d files');
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('a broken plural entry without msgid_plural is skipped, not fatal', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'de.po');
  write(file, read(file).replace('msgid_plural "%d files"\n', ''));
  const err = pullPlurals(root, 'de', {
    [FILE_KEY]: { one: 'x', other: 'y' },
    [CART_KEY]: { one: '%d Artikel', other: '%d Art.' },
  });
  assert.deepEqual(msgstrs(root, 'de', CART_KEY), ['%d Artikel', '%d Art.']);
  assert.deepEqual(msgstrs(root, 'de', FILE_KEY), ['%d Datei', '%d Dateien']);
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

test('a source plural without msgid_plural is not inserted into a target', (t) => {
  const root = pluralRoot(t);
  const src = path.join(root, 'en.po');
  write(src, read(src).replace('msgid_plural "%d files"\n', ''));
  const file = sparseTarget(root);
  const err = pullPlurals(root, 'de', {
    [FILE_KEY]: { one: 'a', other: 'b' },
    [CART_KEY]: { one: '%d A', other: '%d As' },
  });
  assert.deepEqual(keysIn(file), ['Save', CART_KEY]);
  assert.ok(!read(file).includes('msgstr[0] "a"'));
  assert.ok(err.includes('left 1 key(s) unwritten'), err);
});

// --- plurals: Latvian, Icelandic, Irish, Portuguese --------------------------------------

const LV_HEAD = (expr) =>
  'msgid ""\nmsgstr ""\n"Language: lv\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n' +
  `"Plural-Forms: nplurals=3; plural=${expr};\\n"\n\n` +
  'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\nmsgstr[2] ""\n';
const LV_CLASSIC = 'n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2';
const LV_CLDR = '(n%10==0 || (n%100>=11 && n%100<=19) ? 0 : n%10==1 && n%100!=11 ? 1 : 2)';
const LV_FORMS = { zero: 'z', one: 'o', other: 'x' };

test('the Latvian CLDR expression matches CLDR semantics', () => {
  const f = po.compilePluralExpression(LV_CLDR);
  for (let n = 0; n < 2000; n++) {
    const zero = n % 10 === 0 || (n % 100 >= 11 && n % 100 <= 19);
    const one = n % 10 === 1 && n % 100 !== 11;
    assert.equal(Number(f(n)), zero ? 0 : one ? 1 : 2, String(n));
  }
});

test('a Latvian file in either accepted order is written by category', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'lv.po');
  write(file, LV_HEAD(LV_CLASSIC));
  pullPlurals(root, 'lv', { [FILE_KEY]: LV_FORMS });
  assert.deepEqual(msgstrs(root, 'lv', FILE_KEY), ['o', 'x', 'z']);
  write(file, LV_HEAD(LV_CLDR));
  pullPlurals(root, 'lv', { [FILE_KEY]: LV_FORMS });
  assert.deepEqual(msgstrs(root, 'lv', FILE_KEY), ['z', 'o', 'x']);
});

test('a different Latvian expression is refused and both headers are listed', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'lv.po');
  const text = LV_HEAD('(n==0 ? 0 : n%10==1 && n%100!=11 ? 1 : 2)');
  write(file, text);
  const err = pullPlurals(root, 'lv', { [FILE_KEY]: LV_FORMS });
  assert.equal(read(file), text);
  assert.ok(err.includes('differs from the standard one for lv'), err);
  assert.ok(err.includes('"nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2);"'), err);
  assert.ok(err.includes(`"nplurals=3; plural=${LV_CLDR};"`), err);
});

test('an Icelandic file is written by the table rule, the Germanic rule is refused', (t) => {
  const root = pluralRoot(t);
  const file = path.join(root, 'is.po');
  write(
    file,
    'msgid ""\nmsgstr ""\n"Language: is\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n"Plural-Forms: nplurals=2; plural=(n%10!=1 || n%100==11);\\n"\n\nmsgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n',
  );
  pullPlurals(root, 'is', { [FILE_KEY]: { one: 'a', other: 'b' } });
  assert.deepEqual(msgstrs(root, 'is', FILE_KEY), ['a', 'b']);
  write(file, read(file).replace('(n%10!=1 || n%100==11)', '(n != 1)'));
  const before = fs.readFileSync(file);
  pullPlurals(root, 'is', { [FILE_KEY]: { one: 'x', other: 'y' } });
  assert.deepEqual(fs.readFileSync(file), before);
});

test('a new Icelandic file gets its own rule and a later pull trusts it', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'is', { [FILE_KEY]: { one: 'a', other: 'b' } });
  assert.ok(read(path.join(root, 'is.po')).includes('plural=(n%10!=1 || n%100==11);'));
  pullPlurals(root, 'is', { [FILE_KEY]: { one: 'c', other: 'd' } });
  assert.deepEqual(msgstrs(root, 'is', FILE_KEY), ['c', 'd']);
});

test('new Latvian and Irish files get the CLDR-faithful rules', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'lv', { [FILE_KEY]: { zero: 'z', one: 'o', other: 'x' } });
  assert.deepEqual(msgstrs(root, 'lv', FILE_KEY), ['z', 'o', 'x']);
  assert.ok(read(path.join(root, 'lv.po')).includes(`plural=${LV_CLDR};`));
  const cats = ['one', 'two', 'few', 'many', 'other'];
  pullPlurals(root, 'ga', { [FILE_KEY]: Object.fromEntries(cats.map((c) => [c, c])) });
  assert.deepEqual(msgstrs(root, 'ga', FILE_KEY), cats);
  assert.ok(read(path.join(root, 'ga.po')).includes('plural=(n==1 ? 0 : n==2 ? 1 : (n>2 && n<7) ? 2 : (n>6 && n<11) ? 3 : 4);'));
});

test('the classic Irish expression is still accepted', (t) => {
  const root = pluralRoot(t);
  const cats = ['one', 'two', 'few', 'many', 'other'];
  pullPlurals(root, 'ga', { [FILE_KEY]: Object.fromEntries(cats.map((c) => [c, c])) });
  const file = path.join(root, 'ga.po');
  write(file, read(file).replace('(n==1 ? 0 : n==2 ? 1 : (n>2 && n<7) ? 2 : (n>6 && n<11) ? 3 : 4)', '(n==1 ? 0 : n==2 ? 1 : n<7 ? 2 : n<11 ? 3 : 4)'));
  pullPlurals(root, 'ga', { [FILE_KEY]: Object.fromEntries(cats.map((c) => [c, c.toUpperCase()])) });
  assert.deepEqual(msgstrs(root, 'ga', FILE_KEY), ['ONE', 'TWO', 'FEW', 'MANY', 'OTHER']);
});

const PT_FILE = (lang) =>
  `msgid ""\nmsgstr ""\n"Language: ${lang}\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n"Plural-Forms: nplurals=2; plural=(n > 1);\\n"\n\nmsgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] ""\nmsgstr[1] ""\n`;

test('a Brazilian locale mapped to pt uses the pt-BR rule', (t) => {
  const root = pluralRoot(t);
  write(path.join(root, 'pt-BR.po'), PT_FILE('pt_BR'));
  pullPlurals(root, 'pt-BR', { [FILE_KEY]: { one: 'a', other: 'b' } }, { language: 'pt' });
  assert.deepEqual(msgstrs(root, 'pt-BR', FILE_KEY), ['a', 'b']);
});

test('a pt locale mapped to Taia pt-BR uses the pt-BR rule', (t) => {
  const root = pluralRoot(t);
  write(path.join(root, 'pt.po'), PT_FILE('pt'));
  pullPlurals(root, 'pt', { [FILE_KEY]: { one: 'a', other: 'b' } }, { language: 'pt-BR' });
  assert.deepEqual(msgstrs(root, 'pt', FILE_KEY), ['a', 'b']);
});

test('a new pt file for Taia pt-BR gets the pt-BR header', (t) => {
  const root = pluralRoot(t);
  pullPlurals(root, 'pt', { [FILE_KEY]: { one: 'a', other: 'b' } }, { language: 'pt-BR' });
  assert.ok(read(path.join(root, 'pt.po')).includes('"Plural-Forms: nplurals=2; plural=(n > 1);\\n"'));
});

test('the rule lookup tries the locale before the Taia language', () => {
  assert.equal(po.ruleTag('pt-BR', 'pt'), 'pt-BR');
  assert.equal(po.pluralRule(po.ruleTag('pt-BR', 'pt')), po.GETTEXT_PLURALS.get('pt-br'));
  assert.equal(po.pluralRule(po.ruleTag('de-AT', 'de')), po.GETTEXT_PLURALS.get('de'));
  assert.equal(po.ruleTag('pt', 'pt-BR'), 'pt-BR');
  assert.equal(po.ruleTag('pt_BR', 'pt'), 'pt_BR');
  for (const locale of ['pt-PT', 'pt_PT', 'pt-AO']) {
    assert.equal(po.pluralRule(po.ruleTag(locale, 'pt-BR')), po.GETTEXT_PLURALS.get('pt'), locale);
  }
  assert.equal(po.ruleTag('de-AT', 'de'), 'de-AT');
  assert.equal(po.ruleTag('custom', 'fr'), 'fr');
  assert.equal(po.ruleTag('xx', null), 'xx');
});

// --- plural table and expression evaluator -----------------------------------------------

for (const [tag, nplurals] of [['ja', 1], ['de', 2], ['fr', 2], ['pt-BR', 2], ['sl', 4], ['pl', 3], ['ru', 3], ['hr', 3], ['cs', 3], ['ar', 6], ['ga', 5], ['sr-Latn', 3], ['zh-Hans', 1], ['lv', 3]]) {
  test(`the gettext table covers ${tag} with ${nplurals} forms`, () => {
    const rule = po.pluralRule(tag);
    assert.ok(rule !== null);
    assert.equal(rule[0], nplurals);
    assert.equal(rule[2].length, nplurals);
    assert.ok(rule[2].every((c) => po.CLDR_ORDER.includes(c)));
  });
}

test('the table does not guess Hebrew', () => {
  assert.equal(po.pluralRule('he'), null);
});

test('the table has the CLDR-checked rows for Icelandic, Macedonian and Hindi-style languages', () => {
  assert.equal(po.pluralRule('is')[1], '(n%10!=1 || n%100==11)');
  assert.equal(po.pluralRule('mk')[1], '(n%10==1 && n%100!=11 ? 0 : 1)');
  for (const tag of ['hi', 'bn', 'fa', 'gu', 'kn', 'am', 'zu', 'hy']) assert.equal(po.pluralRule(tag)[1], '(n > 1)', tag);
});

test('every table expression is readable and stays within its forms', () => {
  for (const [tag, [count, expr, cats]] of po.GETTEXT_PLURALS) {
    const f = po.compilePluralExpression(expr);
    const seen = new Set();
    for (let n = 0; n < 2000; n++) seen.add(Number(f(n)));
    assert.ok([...seen].every((i) => i >= 0 && i < count) && count === cats.length, tag);
  }
});

for (const [expr, n, want] of [
  ['n != 1', 3, 1], ['n == 1 ? 0 : 1', 1, 0], ['!n', 0, 1], ['-n + 5', 2, 3],
  ['n % 10 == 1 && n % 100 != 11 ? 0 : 1', 21, 0], ['7 / 2', 0, 3], ['n * 2 + 1', 4, 9],
  ['(n >= 2 && n <= 4) || n == 9', 9, 1], ['n < 2 ? n : n > 5 ? 5 : 2', 8, 5],
]) {
  test(`the plural expression evaluator follows C: ${expr} at n=${n}`, () => {
    assert.equal(Number(po.compilePluralExpression(expr)(n)), want);
  });
}

for (const junk of ["__import__('os').system('x')", 'n.real', 'n ** 2', 'n << 1', 'lambda: 1', 'n; 1', '', '1 +', '(n', 'n ? 1', '1 2', 'nn', 'x']) {
  test(`the plural expression evaluator rejects ${JSON.stringify(junk)}`, () => {
    assert.throws(() => po.compilePluralExpression(junk), po.PluralExpressionError);
  });
}

test('the plural expression evaluator rejects overlong and deeply nested input', () => {
  assert.throws(() => po.compilePluralExpression('1+'.repeat(300) + '1'), (e) => e instanceof po.PluralExpressionError && /500/.test(e.message));
  assert.throws(() => po.compilePluralExpression('('.repeat(200) + 'n' + ')'.repeat(200)), (e) => e instanceof po.PluralExpressionError && /deeply/.test(e.message));
  assert.throws(() => po.compilePluralExpression('!'.repeat(400) + 'n'), (e) => e instanceof po.PluralExpressionError && /deeply/.test(e.message));
  assert.throws(() => po.compilePluralExpression('1 ? '.repeat(100) + '1' + ' : 1'.repeat(100)), po.PluralExpressionError);
});

test('the plural expression evaluator reports division by zero as an error', () => {
  const f = po.compilePluralExpression('1 / (n - 1)');
  assert.throws(() => f(1), po.PluralExpressionError);
});
