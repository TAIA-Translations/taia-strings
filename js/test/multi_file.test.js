// #407: every JSON translation file under i18n/<locale>/, not just code.json
// (port of tests/test_multi_file.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import * as codeJson from '../src/formats/code_json.js';
import { PROJECT_ID, assert, plain, readJson, scene, tmpDir, writeJson } from './helpers.js';

const NAVBAR = 'docusaurus-theme-classic/navbar.json';
const FOOTER = 'docusaurus-theme-classic/footer.json';
const DOCS = 'docusaurus-plugin-content-docs/current.json';

function sourceFiles(repo) {
  const dir = path.join(repo, 'i18n', 'en');
  writeJson(path.join(dir, NAVBAR), {
    title: { message: 'Volta Air', description: 'The title in the navbar' },
    'item.label.About us': { message: 'About us', description: 'Navbar item' },
  });
  writeJson(path.join(dir, FOOTER), { title: { message: 'Footer title' } });
  writeJson(path.join(dir, DOCS), { 'version.label': { message: 'Next', description: 'Version label' } });
  // Docs content, not UI strings: must not be read.
  writeJson(path.join(dir, 'docusaurus-plugin-content-docs', 'current', 'intro', '_category_.json'), { label: 'Getting started' });
  fs.writeFileSync(path.join(dir, 'notes.txt'), 'hello');
}

const pushed = (fake) =>
  Object.fromEntries(
    fake.requestLog.filter(([m]) => m === 'POST').flatMap(([, , b]) => b.get('segments').map((s) => [s.get('key'), plain(s)])),
  );

test('push reads every JSON file with path-prefixed keys', async (t) => {
  const { repo, fake, run } = await scene(t);
  sourceFiles(repo);
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push']);
  assert.equal(result.exitCode, 0, result.stderr);
  const p = pushed(fake);
  assert.ok('homepage.title' in p);
  for (const k of [`${NAVBAR}#title`, `${NAVBAR}#item.label.About us`, `${FOOTER}#title`, `${DOCS}#version.label`]) assert.ok(k in p, k);
  assert.equal(p[`${NAVBAR}#title`].source_text, 'Volta Air');
  assert.equal(p[`${FOOTER}#title`].source_text, 'Footer title');
  assert.equal(p[`${NAVBAR}#item.label.About us`].context, 'Navbar item');
  assert.ok(!Object.keys(p).some((k) => k.includes('_category_') || k.includes('notes') || k.startsWith('current/')));
});

test('push --dry-run lists the prefixed keys', async (t) => {
  const { repo, fake, run } = await scene(t);
  sourceFiles(repo);
  const result = await run(['push', '--dry-run']);
  assert.equal(result.exitCode, 0);
  assert.ok(result.stdout.includes(`  ${NAVBAR}#title`));
  assert.deepEqual(fake.requestLog, []);
});

test('existing code.json keys stay updates when other files are added', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  assert.ok((await run(['push', '--json'])).json().created > 0);
  sourceFiles(repo);
  const second = (await run(['push', '--json'])).json();
  assert.equal(second.created, 4);
  assert.equal(second.updated, 12);
});

test('pull writes each key to its own file and creates missing ones', async (t) => {
  const { repo, fake, run } = await scene(t);
  sourceFiles(repo);
  fake.addJob(PROJECT_ID, 'de');
  for (const [key, text] of Object.entries({
    'homepage.title': 'Uebersetze alles',
    [`${NAVBAR}#title`]: 'Volta Luft',
    [`${NAVBAR}#item.label.About us`]: 'Ueber uns',
    [`${FOOTER}#title`]: 'Fusszeile',
    [`${DOCS}#version.label`]: 'Naechste',
  })) fake.setTranslation(PROJECT_ID, key, 'de', text);
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  const de = path.join(repo, 'i18n', 'de');
  assert.equal(readJson(path.join(de, 'code.json'))['homepage.title'].message, 'Uebersetze alles');
  assert.deepEqual(readJson(path.join(de, NAVBAR)), { 'item.label.About us': { message: 'Ueber uns' }, title: { message: 'Volta Luft' } });
  assert.deepEqual(readJson(path.join(de, FOOTER)), { title: { message: 'Fusszeile' } });
  assert.deepEqual(readJson(path.join(de, DOCS)), { 'version.label': { message: 'Naechste' } });
  assert.ok(!('homepage.title' in readJson(path.join(de, NAVBAR))));
});

test('pull preserves other entries, descriptions and the file format', async (t) => {
  const { repo, fake, run } = await scene(t);
  const deNavbar = path.join(repo, 'i18n', 'de', NAVBAR);
  writeJson(deNavbar, { title: { message: 'alt', description: 'The title in the navbar' }, untouched: { message: 'bleibt' } });
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, `${NAVBAR}#title`, 'de', 'neu');
  await run(['pull', '--locale', 'de']);
  assert.deepEqual(readJson(deNavbar), { title: { message: 'neu', description: 'The title in the navbar' }, untouched: { message: 'bleibt' } });
  // 2-space indent, sorted keys, trailing newline
  assert.equal(
    fs.readFileSync(deNavbar, 'utf-8'),
    '{\n  "title": {\n    "description": "The title in the navbar",\n    "message": "neu"\n  },\n  "untouched": {\n    "message": "bleibt"\n  }\n}\n',
  );
});

test('pull never writes outside the locale folder', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  for (const key of [
    '../../evil.json#k',
    'docusaurus-theme-classic/../../evil.json#k',
    '/etc/evil.json#k',
    'a/b/c.json#k',
    'docusaurus-plugin-content-docs/current/_category_.json#label',
  ]) fake.setTranslation(PROJECT_ID, key, 'de', 'pwned');
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('ignored 5 key(s)'));
  assert.ok(!fs.existsSync(path.join(repo, 'evil.json')));
  assert.ok(!fs.existsSync(path.join(path.dirname(repo), 'evil.json')));
  assert.ok(!fs.existsSync(path.join(repo, 'i18n', 'de', 'a')));
  assert.ok(!fs.existsSync(path.join(repo, 'i18n', 'de', 'docusaurus-plugin-content-docs')));
});

test('a symlink pointing out of the locale folder is not written through', async (t) => {
  const { repo, fake, run, root } = await scene(t);
  const outside = path.join(root, 'outside');
  fs.mkdirSync(outside);
  fs.mkdirSync(path.join(repo, 'i18n', 'de'), { recursive: true });
  fs.symlinkSync(outside, path.join(repo, 'i18n', 'de', 'docusaurus-theme-classic'));
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, `${NAVBAR}#title`, 'de', 'pwned');
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('ignored 1 key(s)'));
  assert.deepEqual(fs.readdirSync(outside), []);
});

test('the pull cursor delta picks up newly pushed file keys', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  await run(['push']);
  await run(['pull', '--locale', 'de']);
  assert.notEqual(readJson(path.join(repo, '.taia-strings', 'state.json')).projects[PROJECT_ID].de.cursor, null);
  sourceFiles(repo);
  await run(['push']);
  fake.setTranslation(PROJECT_ID, `${NAVBAR}#title`, 'de', 'Volta Luft');
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.json().de.delta, true);
  assert.deepEqual(readJson(path.join(repo, 'i18n', 'de', NAVBAR)), { title: { message: 'Volta Luft' } });
});

test('key helpers round-trip', () => {
  assert.equal(codeJson.makeKey('code.json', 'a.b'), 'a.b');
  assert.equal(codeJson.makeKey(NAVBAR, 'title'), `${NAVBAR}#title`);
  assert.deepEqual(codeJson.splitKey('a.b'), ['code.json', 'a.b']);
  assert.deepEqual(codeJson.splitKey(`${NAVBAR}#title`), [NAVBAR, 'title']);
  assert.deepEqual(codeJson.splitKey(`${NAVBAR}#a#b`), [NAVBAR, 'a#b']);
  assert.deepEqual(codeJson.splitKey('see #1'), ['code.json', 'see #1']);
  assert.deepEqual(codeJson.splitKey(`${NAVBAR}#line\nbreak`), [NAVBAR, 'line\nbreak']);
});

test('translation_files order and scope', (t) => {
  const root = tmpDir(t);
  for (const rel of [
    'code.json',
    'docusaurus-theme-classic/navbar.json',
    'docusaurus-theme-classic/footer.json',
    'docusaurus-plugin-content-docs/current.json',
    'docusaurus-plugin-content-docs/current/deep/_category_.json',
    'docusaurus-theme-classic/.footer.json.tmp',
    'stray.json',
  ]) writeJson(path.join(root, 'i18n', 'en', rel), {});
  assert.deepEqual(codeJson.translationFiles(root, 'en'), [
    'code.json',
    'docusaurus-plugin-content-docs/current.json',
    'docusaurus-theme-classic/footer.json',
    'docusaurus-theme-classic/navbar.json',
  ]);
});

test('a corrupt navbar file is a ConfigError naming it', async (t) => {
  const { repo, run } = await scene(t);
  const bad = path.join(repo, 'i18n', 'en', NAVBAR);
  fs.mkdirSync(path.dirname(bad), { recursive: true });
  fs.writeFileSync(bad, '{nope');
  const result = await run(['push']);
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('navbar.json'));
});

test('unsafe keys are each rejected by the path checks', (t) => {
  const root = tmpDir(t);
  for (const rel of ['../evil.json', '.hidden/x.json', 'a\\..\\..\\x/b.json', 'C:/x.json', 'plugin/x.txt', 'plugin/x\u0000.json', '']) {
    assert.equal(codeJson.safeTarget(root, 'de', rel), null, JSON.stringify(rel));
  }
  assert.notEqual(codeJson.safeTarget(root, 'de', 'docusaurus-theme-classic/navbar.json'), null);
  assert.notEqual(codeJson.safeTarget(root, 'de', 'code.json'), null);
});

test('a file standing where a folder is needed is ignored, not a crash', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'code.json/x.json#k', 'de', 'boom');
  fake.setTranslation(PROJECT_ID, 'homepage.title', 'de', 'Hallo');
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(readJson(path.join(repo, 'i18n', 'de', 'code.json'))['homepage.title'].message, 'Hallo');
});

test('a code.json key that looks like a path key is left out with a warning', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  writeJson(path.join(repo, 'i18n', 'en', 'code.json'), { 'See config.json#section': { message: 'x' }, ok: { message: 'y' } });
  const result = await run(['push']);
  assert.ok(result.stderr.includes("key 'See config.json#section' looks like"));
  assert.deepEqual(Object.keys(pushed(fake)), ['ok']);
});

test('files whose names push and pull would disagree on are not pushed', (t) => {
  const root = tmpDir(t);
  writeJson(path.join(root, 'i18n', 'en', 'plug', 'a#b.json'), { k: { message: 'x' } });
  writeJson(path.join(root, 'i18n', 'en', 'plug', 'ok.json'), { k: { message: 'y' } });
  assert.deepEqual(codeJson.translationFiles(root, 'en'), ['plug/ok.json']);
});

test('a dangling symlink in the locale folder is followed to where it points, and refused', async (t) => {
  const { repo, fake, run, root } = await scene(t);
  const missing = path.join(root, 'missing', 'dir'); // outside the repo, and not there
  fs.mkdirSync(path.join(repo, 'i18n', 'de'), { recursive: true });
  fs.symlinkSync(missing, path.join(repo, 'i18n', 'de', 'dangling'));
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'dangling/x.json#k', 'de', 'boom');
  fake.setTranslation(PROJECT_ID, 'homepage.title', 'de', 'Hallo');
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('ignored 1 key(s)'));
  assert.ok(!fs.existsSync(path.join(root, 'missing')));
  assert.equal(readJson(path.join(repo, 'i18n', 'de', 'code.json'))['homepage.title'].message, 'Hallo');
});

test('a symlink loop fails the locale before anything is written, like Path.resolve', async (t) => {
  for (const make of [
    (de) => fs.symlinkSync('loop', path.join(de, 'loop')),
    (de) => {
      fs.symlinkSync('b', path.join(de, 'loop'));
      fs.symlinkSync('loop', path.join(de, 'b'));
    },
  ]) {
    const { repo, fake, run } = await scene(t);
    const de = path.join(repo, 'i18n', 'de');
    fs.mkdirSync(de, { recursive: true });
    make(de);
    fake.addJob(PROJECT_ID, 'de');
    fake.addJob(PROJECT_ID, 'sl');
    fake.setTranslation(PROJECT_ID, 'loop/x.json#k', 'de', 'boom');
    fake.setTranslation(PROJECT_ID, 'homepage.title', 'de', 'Hallo');
    fake.setTranslation(PROJECT_ID, 'homepage.title', 'sl', 'Zdravo');
    const before = fs.readFileSync(path.join(de, 'code.json'));
    const result = await run(['pull', '--locale', 'de', '--locale', 'sl', '--json']);
    assert.equal(result.exitCode, 2);
    assert.match(result.json().de.error, /^RuntimeError: Symlink loop from '.*\/i18n\/de\/(loop|b)\/x\.json'$/);
    assert.ok(fs.readFileSync(path.join(de, 'code.json')).equals(before), 'nothing of the locale was written');
    assert.equal(result.json().sl.written, 1); // the other locale is unaffected
  }
});
