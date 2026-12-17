// #666: `theme = "missing"`, Docusaurus plurals and the config spellings around them
// (port of tests/test_theme_missing.py; see its header for what the fixture holds).
//
// The JavaScript fake has no plural keys, so the plural pull side is tested on the format
// functions; the cross-implementation tests run it end to end against the Python fake.

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { resolveConfig } from '../src/config.js';
import { ConfigError } from '../src/errors.js';
import * as codeJson from '../src/formats/code_json.js';
import { CLDR_CATEGORIES } from '../src/formats/po_files.js';
import { setSinks } from '../src/io.js';
import { StateStore } from '../src/state.js';
import { PROJECT_ID, assert, cwdWithToml, plain, readJson, scene, tmpDir, writeJson } from './helpers.js';

const GAP_KEYS = [
  'theme.docs.breadcrumbs.navAriaLabel',
  'theme.SearchBar.label',
  'theme.tags.tagsPageTitle',
  'theme.SearchPage.documentsFound.plurals',
];
const LEFT_OUT = [
  'theme.blog.paginator.navAriaLabel',
  'theme.common.skipToMainContent',
  'theme.CodeBlock.copy',
  'theme.blog.author.pageTitle',
  'theme.blog.post.plurals',
];
const USER_KEYS = ['homepage.title', 'nav.pricing', 'footer.links', 'blog.postCount.plurals', 'catalog.itemCount.plurals'];
const KEY_BREADCRUMBS = 'theme.docs.breadcrumbs.navAriaLabel';
const KEY_TAGS = 'theme.tags.tagsPageTitle';
const KEY_SEARCH_LABEL = 'theme.SearchBar.label';
const KEY_DOCS_FOUND = 'theme.SearchPage.documentsFound.plurals';

const themeScene = async (t) => {
  const s = await scene(t, { fixture: 'docusaurus-theme' });
  s.fake.addJob(PROJECT_ID, 'de');
  s.fake.addJob(PROJECT_ID, 'sl');
  return s;
};

const segments = (fake) =>
  new Map(
    fake.requestLog
      .filter(([m, , b]) => m === 'POST' && b instanceof Map && b.has('segments'))
      .flatMap(([, , b]) => b.get('segments').map((s) => [s.get('key'), plain(s)])),
  );
const keysOf = (fake) => [...segments(fake).keys()].sort();
const sorted = (...lists) => lists.flat().sort();
const message = (repo, locale, key) => readJson(path.join(repo, 'i18n', locale, 'code.json'))[key].message;
const tomlCwd = (t, toml) => cwdWithToml(t, toml);

// --- config ---------------------------------------------------------------------------

const args = (over = {}) => ({ apiKey: 'k', project: 'p', baseUrl: null, dir: null, sourceLocale: null, locale: null, ...over });
function theme(t, toml, over = {}) {
  const cwd = cwdWithToml(t, toml);
  const before = process.cwd();
  const restore = setSinks(() => {}, () => {});
  process.chdir(cwd);
  try {
    return resolveConfig(args(over), {}).theme;
  } finally {
    process.chdir(before);
    restore();
  }
}
const themeError = (t, toml, over = {}) => {
  try {
    theme(t, toml, over);
  } catch (e) {
    assert.ok(e instanceof ConfigError, e.stack);
    return e.message;
  }
  return assert.fail('expected a ConfigError');
};

test('theme defaults to missing', (t) => {
  assert.equal(theme(t, null), 'missing');
});

test('theme comes from the TOML and from the flag, which wins', (t) => {
  for (const mode of ['skip', 'missing', 'all']) {
    assert.equal(theme(t, `theme = "${mode}"\n`), mode);
    assert.equal(theme(t, 'theme = "skip"\n', { theme: mode }), mode);
  }
});

test('include_theme keeps meaning all, an explicit false means skip', (t) => {
  assert.equal(theme(t, 'include_theme = true\n'), 'all');
  assert.equal(theme(t, 'include_theme = false\n'), 'skip');
  assert.equal(theme(t, null, { includeTheme: true }), 'all');
  assert.equal(theme(t, 'include_theme = false\n', { includeTheme: true }), 'all');
});

test('theme and include_theme that disagree are an error naming the file', (t) => {
  const m = themeError(t, 'theme = "missing"\ninclude_theme = false\n');
  assert.ok(m.includes('taia-strings.toml') && m.includes('include_theme'));
  assert.ok(themeError(t, 'theme = "skip"\ninclude_theme = true\n').includes('taia-strings.toml'));
  assert.equal(theme(t, 'theme = "all"\ninclude_theme = true\n'), 'all');
});

test('conflicting flags and a bad value are errors', (t) => {
  assert.ok(themeError(t, null, { theme: 'skip', includeTheme: true }).includes('--include-theme'));
  assert.ok(themeError(t, 'theme = "everything"\n').includes('theme in taia-strings.toml'));
});

test('--theme rejects an unknown mode like argparse does', async (t) => {
  const { run } = await themeScene(t);
  const result = await run(['push', '--theme', 'everything']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes("argument --theme: invalid choice: 'everything' (choose from 'skip', 'missing', 'all')"));
  assert.equal((await run(['push', '--theme', 'skip', '--allow-skipped'])).exitCode, 0);
});

// --- push -----------------------------------------------------------------------------

// `--allow-skipped`: the JavaScript fake does not take plural `forms`, but it logs the body.
test('push missing sends exactly the gap keys and counts them', async (t) => {
  const { fake, run } = await themeScene(t);
  const result = await run(['push', '--allow-skipped'], {}, { cwd: tomlCwd(t, 'locales = ["de", "sl"]\n') });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(keysOf(fake), sorted(USER_KEYS, GAP_KEYS));
  assert.ok(
    result.stderr.includes(
      'note: theme.* keys: sent 4 that Docusaurus leaves untranslated in at least one language, left out 5 it already translates. (set theme = "skip" in taia-strings.toml to send none)',
    ),
  );
  assert.ok(!result.stderr.includes('--include-theme'));
});

test('push missing looks only at the configured locales', async (t) => {
  const { fake, run } = await themeScene(t);
  const result = await run(['push', '--allow-skipped'], {}, { cwd: tomlCwd(t, 'locales = ["de"]\n') });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(keysOf(fake).filter((k) => k.startsWith('theme.')), sorted([KEY_BREADCRUMBS, KEY_TAGS, KEY_DOCS_FOUND]));
  assert.ok(result.stderr.includes('sent 3 that') && result.stderr.includes('left out 6 it'));
});

test('push missing with no configured locales uses the locale folders', async (t) => {
  const { fake, run } = await themeScene(t);
  await run(['push', '--allow-skipped']);
  assert.deepEqual(keysOf(fake), sorted(USER_KEYS, GAP_KEYS));
});

test('a theme key absent from the target file is not a gap', async (t) => {
  const { fake, run } = await themeScene(t);
  await run(['push', '--allow-skipped'], {}, { cwd: tomlCwd(t, 'locales = ["sl"]\n') });
  assert.deepEqual(keysOf(fake).filter((k) => k.startsWith('theme.')), sorted([KEY_SEARCH_LABEL, KEY_DOCS_FOUND]));
});

test('a locale with no theme keys is noted once and nothing is sent for it', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  writeJson(path.join(repo, 'i18n', 'sl', 'code.json'), { 'homepage.title': { message: 'Prevedi karkoli' } });
  const result = await run(['push', '--allow-skipped'], {}, { cwd: tomlCwd(t, 'locales = ["sl", "fr"]\n') });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(keysOf(fake).filter((k) => k.startsWith('theme.')), []);
  for (const locale of ['sl', 'fr']) {
    assert.ok(result.stderr.includes(`note: ${locale}: i18n/${locale}/code.json is missing or has no theme.* keys`));
    assert.ok(result.stderr.includes(`npm run write-translations -- --locale ${locale}\`, then \`taia-strings pull --full\``));
  }
  assert.equal(result.stderr.split('write-translations').length - 1, 2);
});

test('a corrupt target file is treated as having no theme keys, and the warning says so', async (t) => {
  const { repo, run } = await themeScene(t);
  fs.writeFileSync(path.join(repo, 'i18n', 'sl', 'code.json'), '{not json');
  const result = await run(['push', '--allow-skipped']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('treating it as having no theme.* keys'));
});

test('push keeps sending a key pull filled and follows a changed source', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  const cwd = tomlCwd(t, 'locales = ["sl"]\n');
  await run(['push', '--allow-skipped'], {}, { cwd });
  fake.setTranslation(PROJECT_ID, KEY_SEARCH_LABEL, 'sl', 'Iskanje');
  await run(['pull', '--locale', 'sl'], {}, { cwd });
  assert.equal(message(repo, 'sl', KEY_SEARCH_LABEL), 'Iskanje');

  fake.requestLog.length = 0;
  const result = await run(['push', '--allow-skipped', '--archive-missing'], {}, { cwd });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(keysOf(fake).includes(KEY_SEARCH_LABEL));
  assert.ok(!fake.isArchived(PROJECT_ID, KEY_SEARCH_LABEL));

  const enFile = path.join(repo, 'i18n', 'en', 'code.json');
  const data = readJson(enFile);
  data[KEY_SEARCH_LABEL].message = 'Search the docs';
  writeJson(enFile, data);
  fake.requestLog.length = 0;
  await run(['push', '--allow-skipped'], {}, { cwd });
  assert.equal(segments(fake).get(KEY_SEARCH_LABEL).source_text, 'Search the docs');
  fake.setTranslation(PROJECT_ID, KEY_SEARCH_LABEL, 'sl', 'Iskanje po dokumentih');
  await run(['pull', '--locale', 'sl'], {}, { cwd });
  assert.equal(message(repo, 'sl', KEY_SEARCH_LABEL), 'Iskanje po dokumentih');
});

test('the theme note says how to opt out', async (t) => {
  const { run } = await themeScene(t);
  const result = await run(['push']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('set theme = "skip" in taia-strings.toml to send none'));
});

test('a plural Taia holds as a single string is resent plain and not skipped', async (t) => {
  const { fake, run } = await themeScene(t);
  fake.setTranslation(PROJECT_ID, KEY_DOCS_FOUND, 'de', 'x'); // already a single string in Taia
  fake.setTranslation(PROJECT_ID, 'old.gone', 'de', 'weg');
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('skipped=0'));
  const posts = fake.requestLog.filter(([m, , b]) => m === 'POST' && b instanceof Map && b.has('segments'));
  assert.equal(posts.length, 2);
  assert.deepEqual(plain(posts[1][2].get('segments')), [
    { key: KEY_DOCS_FOUND, format: 'docusaurus-code-json', source_text: '1 document found|{count} documents found', context: 'Pluralized label for the number of documents found' },
  ]);
  assert.ok(fake.isArchived(PROJECT_ID, 'old.gone'));
  assert.ok(result.stderr.includes(`note: 1 key(s) are plurals in your files but single strings in Taia, which cannot convert them: '${KEY_DOCS_FOUND}'.`));
  assert.ok(result.stderr.includes('push them under a new key') && !result.stderr.includes('Taia editor'));
});

test('a plural the server also skips as a plain string is not named as sent', async (t) => {
  const { fake, run } = await themeScene(t);
  fake.setTranslation(PROJECT_ID, KEY_DOCS_FOUND, 'de', 'x');
  fake.state.refusePlainKeys.add(KEY_DOCS_FOUND);
  const result = await run(['push']);
  assert.equal(result.exitCode, 3, result.stderr);
  assert.ok(result.stdout.includes('skipped=1'));
  assert.ok((result.stdout + result.stderr).includes(`skipped: ${KEY_DOCS_FOUND}`));
  assert.ok(!result.stderr.includes('plurals in your files but single strings'));
});

test('push skip and all are what they were', async (t) => {
  const { fake, run } = await themeScene(t);
  let result = await run(['push', '--theme', 'skip', '--allow-skipped']);
  assert.deepEqual(keysOf(fake), sorted(USER_KEYS));
  assert.ok(result.stderr.includes('note: left out 9 theme.* key(s): Docusaurus translates those itself.'));
  result = await run(['push', '--theme', 'all', '--allow-skipped']);
  assert.deepEqual(keysOf(fake), sorted(USER_KEYS, GAP_KEYS, LEFT_OUT));
  assert.ok(!result.stderr.includes('theme.*'));
});

test('a message with no letters is never missing', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  const file = path.join(repo, 'i18n', 'de', 'code.json');
  const de = readJson(file);
  delete de['theme.blog.author.pageTitle'];
  writeJson(file, de);
  await run(['push', '--allow-skipped']);
  assert.ok(keysOf(fake).includes(KEY_BREADCRUMBS)); // the missing mode is on
  assert.ok(!keysOf(fake).includes('theme.blog.author.pageTitle'));
});

test('a pipe plural goes as forms, a part-count mismatch as a plain string with a warning', async (t) => {
  const { fake, run } = await themeScene(t);
  const result = await run(['push', '--allow-skipped']);
  const segs = segments(fake);
  assert.deepEqual(segs.get(KEY_DOCS_FOUND).forms, { one: '1 document found', other: '{count} documents found' });
  assert.ok(!('source_text' in segs.get(KEY_DOCS_FOUND)));
  assert.deepEqual(segs.get('blog.postCount.plurals').forms, { one: '{count} post', other: '{count} posts' });
  const mismatch = segs.get('catalog.itemCount.plurals');
  assert.equal(mismatch.source_text, '{count} item|{count} items|{count} many items');
  assert.ok(!('forms' in mismatch));
  assert.ok(result.stderr.includes("'catalog.itemCount.plurals'") && result.stderr.includes('3 forms'));
  assert.equal(segs.get('footer.links').source_text, 'Terms|Privacy');
  assert.ok(!result.stderr.includes('footer.links'));
});

test('plural forms follow the source locale categories', (t) => {
  const root = tmpDir(t);
  writeJson(path.join(root, 'i18n', 'sl', 'code.json'), { 'x.plurals': { message: 'a|b|c|d' } });
  const scan = codeJson.scanSource(root, 'sl', false, { theme: 'skip' });
  assert.deepEqual(plain(scan.entries[0].forms), { one: 'a', two: 'b', few: 'c', other: 'd' });
});

// --- pull -----------------------------------------------------------------------------

function seedDe(fake) {
  fake.setTranslation(PROJECT_ID, 'nav.pricing', 'de', 'Preise');
  fake.setTranslation(PROJECT_ID, KEY_BREADCRUMBS, 'de', 'Brotkrümelnavigation');
  fake.setTranslation(PROJECT_ID, KEY_TAGS, 'de', 'Schlagwörter');
  fake.setTranslation(PROJECT_ID, KEY_SEARCH_LABEL, 'de', 'OURS');
  fake.setTranslation(PROJECT_ID, 'theme.common.skipToMainContent', 'de', 'OURS');
  fake.setTranslation(PROJECT_ID, 'theme.blog.author.pageTitle', 'de', 'OURS {authorName}');
}

test('pull writes theme keys only where the locale still lacks them', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  seedDe(fake);
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(result.json().de.written, 3);
  assert.equal(result.json().de.skipped_theme, 3);
  assert.equal(message(repo, 'de', 'nav.pricing'), 'Preise');
  assert.equal(message(repo, 'de', KEY_BREADCRUMBS), 'Brotkrümelnavigation');
  assert.equal(message(repo, 'de', KEY_TAGS), 'Schlagwörter');
  assert.equal(message(repo, 'de', KEY_SEARCH_LABEL), 'Suche');
  assert.equal(message(repo, 'de', 'theme.common.skipToMainContent'), 'Zum Hauptinhalt springen');
  assert.equal(message(repo, 'de', 'theme.blog.author.pageTitle'), '{authorName} - {nPosts}');
});

test('pull skip writes no theme key and all writes every one', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  seedDe(fake);
  const skipped = await run(['pull', '--locale', 'de', '--theme', 'skip', '--json']);
  assert.equal(skipped.json().de.written, 1);
  assert.equal(skipped.json().de.skipped_theme, 5);
  assert.equal(message(repo, 'de', KEY_BREADCRUMBS), 'Breadcrumbs');
  const all = await run(['pull', '--locale', 'de', '--theme', 'all', '--full', '--json']);
  assert.equal(all.json().de.written, 6);
  assert.equal(message(repo, 'de', KEY_SEARCH_LABEL), 'OURS');
});

test('pull never overwrites a Docusaurus translation, even one that changed', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  seedDe(fake);
  await run(['pull', '--locale', 'de']);
  assert.equal(message(repo, 'de', KEY_TAGS), 'Schlagwörter');
  const file = path.join(repo, 'i18n', 'de', 'code.json');
  const data = readJson(file);
  data[KEY_TAGS].message = 'Docusaurus-Text';
  writeJson(file, data);
  fake.setTranslation(PROJECT_ID, KEY_TAGS, 'de', 'Etiketten');
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.json().de.skipped_theme, 1);
  assert.equal(message(repo, 'de', KEY_TAGS), 'Docusaurus-Text');
});

test('pull writes an updated translation of a key it wrote earlier', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  seedDe(fake);
  await run(['pull', '--locale', 'de']);
  const state = readJson(path.join(repo, '.taia-strings', 'state.json'));
  assert.equal(state.projects[PROJECT_ID].de.theme_written[KEY_BREADCRUMBS], 'Brotkrümelnavigation');
  assert.ok(!(KEY_SEARCH_LABEL in state.projects[PROJECT_ID].de.theme_written));
  fake.setTranslation(PROJECT_ID, KEY_BREADCRUMBS, 'de', 'Brotkrumen');
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.json().de.written, 1);
  assert.equal(message(repo, 'de', KEY_BREADCRUMBS), 'Brotkrumen');
});

test('old state files still load and keep their shape', (t) => {
  const root = tmpDir(t);
  const dir = path.join(root, '.taia-strings');
  fs.mkdirSync(dir);
  const old = { version: 2, projects: { [PROJECT_ID]: { de: { cursor: 7 }, sl: { cursor: null } } } };
  fs.writeFileSync(path.join(dir, 'state.json'), JSON.stringify(old));
  const store = new StateStore(root);
  assert.equal(store.getCursor(PROJECT_ID, 'de'), 7);
  assert.equal(store.getThemeWritten(PROJECT_ID, 'de').size, 0);
  store.save();
  assert.deepEqual(readJson(path.join(dir, 'state.json')), old);
});

test('state keeps theme_written and drops malformed values', (t) => {
  const root = tmpDir(t);
  const dir = path.join(root, '.taia-strings');
  fs.mkdirSync(dir);
  const data = {
    version: 2,
    projects: { [PROJECT_ID]: { de: { cursor: 3, theme_written: { 'theme.a': 'A', 'theme.b': 5 } }, sl: { cursor: 1, theme_written: 'nope' } } },
  };
  fs.writeFileSync(path.join(dir, 'state.json'), JSON.stringify(data));
  const store = new StateStore(root);
  assert.deepEqual([...store.getThemeWritten(PROJECT_ID, 'de')], [['theme.a', 'A']]);
  assert.equal(store.getThemeWritten(PROJECT_ID, 'sl').size, 0);
});

test('pull with an old state file is a delta that still works', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  seedDe(fake);
  fs.mkdirSync(path.join(repo, '.taia-strings'));
  writeJson(path.join(repo, '.taia-strings', 'state.json'), { version: 2, projects: { [PROJECT_ID]: { de: { cursor: 0 } } } });
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(message(repo, 'de', KEY_BREADCRUMBS), 'Brotkrümelnavigation');
});

// --- plurals --------------------------------------------------------------------------

const plurals = (obj) => new Map(Object.entries(obj).map(([k, v]) => [k, new Map(Object.entries(v))]));

test('slovenian forms are joined in one, two, few, other order', (t) => {
  const root = tmpDir(t);
  fs.cpSync(path.join(path.dirname(new URL(import.meta.url).pathname), '../../fixtures/docusaurus-theme'), root, { recursive: true });
  const held = codeJson.writeTranslations(root, 'sl', new Map(), {
    includeTheme: true,
    plurals: plurals({ [KEY_DOCS_FOUND]: { other: '{count} dokumentov', few: '{count} dokumenti', two: '2 dokumenta', one: '1 dokument' } }),
  });
  assert.deepEqual(held, []);
  assert.equal(message(root, 'sl', KEY_DOCS_FOUND), '1 dokument|2 dokumenta|{count} dokumenti|{count} dokumentov');
});

test('a plural that lacks a category is never written and the key is named', (t) => {
  const root = tmpDir(t);
  writeJson(path.join(root, 'i18n', 'sl', 'code.json'), {});
  let err = '';
  const restore = setSinks(() => {}, (s) => {
    err += s;
  });
  let held;
  try {
    held = codeJson.writeTranslations(root, 'sl', new Map(), {
      includeTheme: true,
      plurals: plurals({ [KEY_DOCS_FOUND]: { one: '1 dokument', few: 'x', other: 'y' } }),
    });
  } finally {
    restore();
  }
  assert.deepEqual(held, [KEY_DOCS_FOUND]);
  assert.deepEqual(readJson(path.join(root, 'i18n', 'sl', 'code.json')), {});
  assert.ok(err.includes(`'${KEY_DOCS_FOUND}'`) && err.includes('two'));
});

test('filterTheme treats a plural like any other theme key', (t) => {
  const root = tmpDir(t);
  fs.cpSync(path.join(path.dirname(new URL(import.meta.url).pathname), '../../fixtures/docusaurus-theme'), root, { recursive: true });
  const forms = new Map([['one', '1 Dokument'], ['other', '{count} Dokumente']]);
  const out = codeJson.filterTheme(root, 'de', 'en', new Map(), new Map([[KEY_DOCS_FOUND, forms], ['theme.blog.post.plurals', forms]]), 'missing', new Map());
  assert.deepEqual([...out.plurals.keys()], [KEY_DOCS_FOUND]);
  assert.deepEqual(out.dropped, ['theme.blog.post.plurals']);
  assert.equal(out.texts.get(KEY_DOCS_FOUND), '1 Dokument|{count} Dokumente');
});

test('plural categories are Docusaurus order and match Node Intl.PluralRules', () => {
  const order = ['zero', 'one', 'two', 'few', 'many', 'other'];
  for (const locale of ['sl', 'de', 'en', 'ja', 'ar', 'ru', 'pl', 'fr', 'pt-BR', 'es', 'hr', 'cs']) {
    const intl = order.filter((c) => new Intl.PluralRules(locale).resolvedOptions().pluralCategories.includes(c));
    assert.deepEqual(codeJson.pluralCategories(locale), intl, locale);
  }
  assert.equal(codeJson.pluralCategories('xx'), null);
  assert.ok(CLDR_CATEGORIES.has('sl'));
});

test('a locale with no code.json is not written and gets one note', async (t) => {
  const { repo, fake, run } = await themeScene(t);
  fake.addJob(PROJECT_ID, 'fr');
  fake.setTranslation(PROJECT_ID, 'theme.CodeBlock.copy', 'fr', 'Copier');
  fake.setTranslation(PROJECT_ID, 'nav.pricing', 'fr', 'Tarifs');
  const result = await run(['pull', '--locale', 'fr', '--json']);
  assert.equal(result.json().fr.written, 1);
  assert.equal(result.json().fr.skipped_theme, 1);
  assert.ok(!('theme.CodeBlock.copy' in readJson(path.join(repo, 'i18n', 'fr', 'code.json'))));
  assert.equal(result.stderr.split('note: fr: i18n/fr/code.json is missing or has no theme.* keys').length - 1, 1);
  assert.ok(result.stderr.includes('npm run write-translations -- --locale fr'));
});

test('--preview says theme keys it wrote will not be updated by later pulls', async (t) => {
  const { fake, run } = await themeScene(t);
  fake.setTranslation(PROJECT_ID, KEY_TAGS, 'de', 'Entwurf', 'draft');
  const result = await run(['pull', '--locale', 'de', '--preview']);
  assert.ok(result.stderr.includes('--preview wrote 1 key(s)'));
  assert.ok(result.stderr.includes('Theme keys it wrote will not be updated by later pulls in this checkout.'));
});
