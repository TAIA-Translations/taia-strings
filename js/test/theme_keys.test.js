// #406, #666: Docusaurus' own theme.* labels, on push and on pull (`--theme skip` is the #406 behaviour)
// (port of tests/test_theme_keys.py).

import path from 'node:path';
import test from 'node:test';

import * as codeJson from '../src/formats/code_json.js';
import { PROJECT_ID, assert, cwdWithToml, en, readJson, scene, tmpDir, writeJson } from './helpers.js';

const THEME_EN = {
  'theme.common.skipToMainContent': { message: 'Skip to main content', description: 'a11y' },
  'theme.CodeBlock.copy': { message: 'Copy' },
};
const DOCUSAURUS_DE = 'Zum Hauptinhalt springen';

async function themedScene(t) {
  const s = await scene(t);
  writeJson(en(s.repo), { ...readJson(en(s.repo)), ...THEME_EN });
  writeJson(path.join(s.repo, 'i18n', 'de', 'code.json'), { 'theme.common.skipToMainContent': { message: DOCUSAURUS_DE } });
  return s;
}

const pushedKeys = (fake) => new Set(fake.requestLog.filter(([m]) => m === 'POST').flatMap(([, , b]) => b.get('segments').map((s) => s.get('key'))));

test('push --theme skip skips theme keys and says so', async (t) => {
  const { fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push', '--theme', 'skip']);
  assert.equal(result.exitCode, 0, result.stderr);
  const keys = pushedKeys(fake);
  assert.ok(keys.has('homepage.title'));
  assert.ok(![...keys].some((k) => k.startsWith('theme.')));
  assert.ok(result.stderr.includes('2 theme.* key(s)') && result.stderr.includes('--include-theme'));
});

test('--include-theme sends them', async (t) => {
  const { fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push', '--include-theme']);
  assert.equal(result.exitCode, 0, result.stderr);
  const keys = pushedKeys(fake);
  assert.ok(keys.has('theme.common.skipToMainContent') && keys.has('theme.CodeBlock.copy'));
  assert.ok(!result.stderr.includes('theme.*'));
});

test('include_theme comes from the TOML', async (t) => {
  const { fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  const cwd = cwdWithToml(t, null);
  await run(['push', '--theme', 'skip'], {}, { cwd });
  assert.ok(!pushedKeys(fake).has('theme.CodeBlock.copy'));
  const withToml = cwdWithToml(t, 'include_theme = true\n');
  const result = await run(['push'], {}, { cwd: withToml });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(pushedKeys(fake).has('theme.CodeBlock.copy'));
});

test('include_theme in the TOML must be a bool', async (t) => {
  const { run } = await themedScene(t);
  const result = await run(['push'], {}, { cwd: cwdWithToml(t, 'include_theme = "yes"\n') });
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('include_theme'));
});

test('a file with only theme keys explains itself', async (t) => {
  const { repo, fake, run } = await scene(t);
  writeJson(en(repo), THEME_EN);
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push', '--theme', 'skip']);
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('no translatable entries') && result.stderr.includes('--include-theme'));
});

test('pull never overwrites a theme translation', async (t) => {
  const { repo, fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'theme.common.skipToMainContent', 'de', 'OURS');
  fake.setTranslation(PROJECT_ID, 'homepage.title', 'de', 'Uebersetze alles');
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  const de = readJson(path.join(repo, 'i18n', 'de', 'code.json'));
  assert.equal(de['theme.common.skipToMainContent'].message, DOCUSAURUS_DE);
  assert.equal(de['homepage.title'].message, 'Uebersetze alles');
  assert.equal(result.json().de.written, 1);
  assert.equal(result.json().de.skipped_theme, 1);
});

test('pull --include-theme writes them', async (t) => {
  const { repo, fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'theme.common.skipToMainContent', 'de', 'OURS');
  const result = await run(['pull', '--locale', 'de', '--include-theme']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(readJson(path.join(repo, 'i18n', 'de', 'code.json'))['theme.common.skipToMainContent'].message, 'OURS');
});

test('pull --dry-run does not count skipped theme keys', async (t) => {
  const { fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'theme.CodeBlock.copy', 'de', 'Kopieren');
  const result = await run(['pull', '--locale', 'de', '--theme', 'skip', '--dry-run', '--json']);
  assert.equal(result.json().de.written, 0);
});

test('the pull text report shows skipped_theme', async (t) => {
  const { fake, run } = await themedScene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'theme.CodeBlock.copy', 'de', 'Kopieren');
  const result = await run(['pull', '--locale', 'de', '--theme', 'skip']);
  assert.ok(result.stdout.includes('de: written=0 reported_removed=0 not_ready=0 skipped_theme=1 awaiting_approval=0 untranslated=0\n'));
});

test('the writer itself refuses theme keys', (t) => {
  const root = tmpDir(t);
  const file = path.join(root, 'i18n', 'de', 'code.json');
  writeJson(file, { 'theme.CodeBlock.copy': { message: 'Kopieren' } });
  codeJson.writeTranslations(root, 'de', new Map([['theme.CodeBlock.copy', 'X'], ['a', 'b']]));
  const data = readJson(file);
  assert.equal(data['theme.CodeBlock.copy'].message, 'Kopieren');
  assert.equal(data.a.message, 'b');
});
