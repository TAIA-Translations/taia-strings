// `taia-strings pull`: --preview, the per-locale cursor, removed/not_ready, unchanged, the
// hard-delete hole, cursor-only-advances-on-success, per-locale isolation, corrupt state,
// --dry-run and --json, and --preview never deleting anything (port of tests/test_pull.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { PROJECT_ID, assert, readJson, scene, writeJson } from './helpers.js';

const file = (repo, locale) => path.join(repo, 'i18n', locale, 'code.json');
const statePath = (repo) => path.join(repo, '.taia-strings', 'state.json');
const cursor = (repo, locale) => readJson(statePath(repo)).projects[PROJECT_ID][locale].cursor;
const exportPaths = (fake) => fake.requestLog.map((r) => r[1]).filter((p) => p.includes('export'));
const msg = (repo, locale, key) => readJson(file(repo, locale))[key].message;

test('--preview sends status=all, never status=draft', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  await run(['pull', '--locale', 'sl', '--preview', '--json']);
  const paths = exportPaths(fake);
  assert.ok(paths.length > 0);
  for (const p of paths) {
    assert.ok(p.includes('status=all'));
    assert.ok(!p.includes('status=draft'));
  }
});

test('a plain pull writes only approved strings', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'approved.key', 'sl', 'Odobreno', 'approved');
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 0);
  assert.equal(msg(repo, 'sl', 'approved.key'), 'Odobreno');
  assert.ok(!('draft.key' in readJson(file(repo, 'sl'))));
});

test('--preview writes both approved and draft', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'approved.key', 'sl', 'Odobreno', 'approved');
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  assert.equal((await run(['pull', '--locale', 'sl', '--preview', '--json'])).exitCode, 0);
  assert.equal(msg(repo, 'sl', 'approved.key'), 'Odobreno');
  assert.equal(msg(repo, 'sl', 'draft.key'), 'Osnutek');
});

test('the cursor is per locale: de receives its own change after sl advances', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.equal((await run(['pull', '--locale', 'de', '--json'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'de.only', 'de', 'Deutscher Wert');
  fake.setTranslation(PROJECT_ID, 'sl.only', 'sl', 'Slovenska vrednost');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.equal(msg(repo, 'sl', 'sl.only'), 'Slovenska vrednost');
  assert.equal(cursor(repo, 'sl'), fake.currentVersion(PROJECT_ID));
  assert.equal(cursor(repo, 'de'), 0);
  assert.equal((await run(['pull', '--locale', 'de', '--json'])).exitCode, 0);
  assert.equal(msg(repo, 'de', 'de.only'), 'Deutscher Wert');
});

test('since_version sent for de is des own cursor, not sls', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.addJob(PROJECT_ID, 'de');
  await run(['pull', '--locale', 'sl', '--json']);
  await run(['pull', '--locale', 'de', '--json']);
  fake.setTranslation(PROJECT_ID, 'de.only', 'de', 'Wert');
  fake.setTranslation(PROJECT_ID, 'sl.only', 'sl', 'Vrednost');
  await run(['pull', '--locale', 'sl', '--json']);
  await run(['pull', '--locale', 'de', '--json']);
  const de = exportPaths(fake).filter((p) => p.includes('language=de'));
  assert.ok(de[de.length - 1].includes('since_version=0'));
});

test('two locales mapping to the same language track separate cursors', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'pt');
  fake.setTranslation(PROJECT_ID, 'greeting', 'pt', 'Ola');
  fs.writeFileSync(path.join(repo, 'taia-strings.toml'), '[locale_map]\n"pt-BR" = "pt"\n"pt-PT" = "pt"\n');
  for (const locale of ['pt-BR', 'pt-PT']) writeJson(file(repo, locale), {});
  let r = await run(['pull', '--locale', 'pt-BR', '--json'], {}, { cwd: repo });
  assert.equal(r.exitCode, 0);
  assert.equal(msg(repo, 'pt-BR', 'greeting'), 'Ola');
  r = await run(['pull', '--locale', 'pt-PT', '--json'], {}, { cwd: repo });
  assert.equal(r.exitCode, 0);
  assert.notEqual(r.json()['pt-PT'].unchanged, true);
  assert.equal(msg(repo, 'pt-PT', 'greeting'), 'Ola');
});

test('a delta removed key is reported but never deleted locally', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'orphaned.key', 'sl', 'Ostane kljub temu');
  fake.setTranslation(PROJECT_ID, 'reopened.key', 'sl', 'Ostane');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  fake.orphanTranslationUnit(PROJECT_ID, 'orphaned.key', 'sl');
  fake.reopen(PROJECT_ID, 'reopened.key', 'sl');
  const r = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(r.exitCode, 0);
  const report = r.json().sl;
  assert.equal(report.delta, true);
  assert.equal(report.reported_removed, 1);
  assert.equal(report.not_ready, 1);
  assert.ok(r.stderr.includes('orphaned.key') && r.stderr.includes('never deletes'));
  assert.equal(msg(repo, 'sl', 'orphaned.key'), 'Ostane kljub temu');
  assert.equal(msg(repo, 'sl', 'reopened.key'), 'Ostane');
});

test('an unchanged pull writes nothing', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'stable.key', 'sl', 'Mirno');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  const p = file(repo, 'sl');
  const bytes = fs.readFileSync(p);
  const stat = fs.statSync(p);
  const r = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(r.exitCode, 0);
  assert.equal(r.json().sl.unchanged, true);
  assert.ok(fs.readFileSync(p).equals(bytes));
  assert.equal(fs.statSync(p).size, stat.size);
  assert.equal(fs.statSync(p).mtimeMs, stat.mtimeMs);
});

test('a hard-deleted key is invisible to every pull shape', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'deleted.key', 'sl', 'Bo izbrisano');
  fake.setTranslation(PROJECT_ID, 'keeper.key', 'sl', 'Ostane tu');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  fake.hardDelete(PROJECT_ID, 'deleted.key');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.ok('deleted.key' in readJson(file(repo, 'sl')));
  assert.equal((await run(['pull', '--locale', 'sl', '--full', '--json'])).exitCode, 0);
  assert.ok('deleted.key' in readJson(file(repo, 'sl')));
  assert.equal(msg(repo, 'sl', 'keeper.key'), 'Ostane tu');
});

test('the cursor is not saved when the write fails', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'some.key', 'sl', 'Vrednost');
  // A directory where the file belongs: the rename over it fails with an OS error.
  fs.rmSync(file(repo, 'sl'));
  fs.mkdirSync(file(repo, 'sl'));
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 2);
  assert.match(result.json().sl.error, /^(IsADirectoryError|NotADirectoryError|FileExistsError|OSError|ConfigError|PermissionError)/);
  assert.ok(!fs.existsSync(statePath(repo)));
});

test('one locale with a corrupt local file does not abort the other', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'sl.key', 'sl', 'Vrednost');
  fake.setTranslation(PROJECT_ID, 'de.key', 'de', 'Deutsch');
  fs.writeFileSync(file(repo, 'sl'), '<<<<<<< HEAD\n{"a": 1}\n=======\n{"b": 2}\n>>>>>>> branch\n');
  const result = await run(['pull', '--locale', 'sl', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 2);
  const payload = result.json();
  assert.ok('error' in payload.sl);
  assert.ok(payload.sl.error.startsWith('ConfigError: '));
  assert.ok(payload.sl.error.includes(file(repo, 'sl')));
  assert.equal(payload.de.written, 1);
  assert.equal(msg(repo, 'de', 'de.key'), 'Deutsch');
});

test('one locale 404s, the other still pulls, exit 2', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.setTranslation(PROJECT_ID, 'de.key', 'de', 'Deutsch');
  const result = await run(['pull', '--locale', 'sl', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 2);
  const payload = result.json();
  assert.ok(payload.sl.error.includes('No job for target language sl'));
  assert.equal(payload.de.written, 1);
  assert.equal(msg(repo, 'de', 'de.key'), 'Deutsch');
  const state = readJson(statePath(repo));
  assert.ok(!('sl' in (state.projects[PROJECT_ID] ?? {})));
  assert.ok('de' in state.projects[PROJECT_ID]);
});

test('the text report shows the per-locale error line and the failure count', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['pull', '--locale', 'sl', '--locale', 'de']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stdout.includes('sl: error: GET /api/v1/strings/proj-1/export?language=sl&status=approved failed (404): No job for target language sl\n'));
  assert.ok(result.stdout.includes('de: written=0 reported_removed=0 not_ready=0 awaiting_approval=0 untranslated=0\n'));
  assert.ok(result.stderr.includes('error: 1 locale(s) failed'));
});

test('a corrupt state file degrades to a full download with a warning', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'some.key', 'sl', 'Vrednost');
  fs.mkdirSync(path.join(repo, '.taia-strings'), { recursive: true });
  fs.writeFileSync(statePath(repo), '{not valid json');
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 0);
  assert.ok(result.stderr.toLowerCase().includes('warning'));
  assert.equal(msg(repo, 'sl', 'some.key'), 'Vrednost');
});

test('a version 1 state file is discarded with a warning', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'some.key', 'sl', 'Vrednost');
  fs.mkdirSync(path.join(repo, '.taia-strings'), { recursive: true });
  writeJson(statePath(repo), { version: 1, cursors: { [PROJECT_ID]: { sl: 999 } } });
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 0);
  assert.ok(result.stderr.toLowerCase().includes('warning') && result.stderr.toLowerCase().includes('version'));
  assert.equal(msg(repo, 'sl', 'some.key'), 'Vrednost');
  const paths = exportPaths(fake);
  assert.ok(!paths[paths.length - 1].includes('since_version'));
});

test('--dry-run requests but writes no file and no cursor', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'some.key', 'sl', 'Vrednost');
  const before = fs.readFileSync(file(repo, 'sl'));
  const result = await run(['pull', '--locale', 'sl', '--dry-run', '--json']);
  assert.equal(result.exitCode, 0);
  assert.ok(exportPaths(fake).length > 0);
  assert.ok(fs.readFileSync(file(repo, 'sl')).equals(before));
  assert.ok(!fs.existsSync(statePath(repo)));
});

test('--json emits exactly one parseable object', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 0);
  const lines = result.stdout.split('\n').filter((l) => l.trim());
  assert.equal(lines.length, 1);
  assert.ok('sl' in JSON.parse(lines[0]));
});

test('a delta with nothing for this language is a delta, not unchanged', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.addJob(PROJECT_ID, 'de');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  const before = fs.readFileSync(file(repo, 'sl'));
  fake.setTranslation(PROJECT_ID, 'de.only', 'de', 'Wert');
  const r = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(r.exitCode, 0);
  const report = r.json().sl;
  assert.notEqual(report.unchanged, true);
  assert.equal(report.delta, true);
  assert.equal(report.written, 0);
  assert.ok(fs.readFileSync(file(repo, 'sl')).equals(before));
  assert.equal(cursor(repo, 'sl'), fake.currentVersion(PROJECT_ID));
});

test('pull with no locales is a config error', async (t) => {
  const { run } = await scene(t);
  const result = await run(['pull']);
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('No locales'));
});

test('--preview leaves the stored cursor untouched', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'approved.key', 'sl', 'Odobreno');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  const before = cursor(repo, 'sl');
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  assert.equal((await run(['pull', '--locale', 'sl', '--preview', '--json'])).exitCode, 0);
  assert.equal(msg(repo, 'sl', 'draft.key'), 'Osnutek');
  assert.equal(cursor(repo, 'sl'), before);
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Odobren osnutek', 'approved');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.equal(msg(repo, 'sl', 'draft.key'), 'Odobren osnutek');
});

test('a plain pull never removes a preview-written draft', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'approved.key', 'sl', 'Odobreno');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  assert.equal((await run(['pull', '--locale', 'sl', '--preview', '--json'])).exitCode, 0);
  for (const flags of [[], ['--full']]) {
    const r = await run(['pull', '--locale', 'sl', '--json', ...flags]);
    assert.equal(r.exitCode, 0);
    assert.ok(!('deleted' in r.json().sl));
    assert.equal(msg(repo, 'sl', 'draft.key'), 'Osnutek');
    assert.equal(msg(repo, 'sl', 'approved.key'), 'Odobreno');
  }
});

test('preview then reopen never deletes a delivered translation', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'live.key', 'sl', 'Dostavljeno');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.equal((await run(['pull', '--locale', 'sl', '--preview', '--full', '--json'])).exitCode, 0);
  fake.reopen(PROJECT_ID, 'live.key', 'sl');
  for (const flags of [[], ['--full']]) {
    assert.equal((await run(['pull', '--locale', 'sl', '--json', ...flags])).exitCode, 0);
    assert.ok('live.key' in readJson(file(repo, 'sl')));
  }
});

test('preview and plain pull never remove a hand-written key', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  const existing = readJson(file(repo, 'sl'));
  existing['hand.written.key'] = { message: 'Written by a person, not the CLI' };
  writeJson(file(repo, 'sl'), existing);
  assert.equal((await run(['pull', '--locale', 'sl', '--preview', '--json'])).exitCode, 0);
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.equal(msg(repo, 'sl', 'hand.written.key'), 'Written by a person, not the CLI');
});

test('--preview ignores the cursor a plain pull saved', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.ok(!('draft.key' in readJson(file(repo, 'sl'))));
  const r = await run(['pull', '--locale', 'sl', '--preview', '--json']);
  assert.equal(r.exitCode, 0);
  assert.notEqual(r.json().sl.unchanged, true);
  assert.equal(msg(repo, 'sl', 'draft.key'), 'Osnutek');
  const paths = exportPaths(fake);
  assert.ok(!paths[paths.length - 1].includes('since_version'));
});

test('--preview prints every key it wrote and leaves state alone', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'a.key', 'sl', 'A');
  fake.setTranslation(PROJECT_ID, 'b.key', 'sl', 'B', 'draft');
  const r = await run(['pull', '--locale', 'sl', '--preview']);
  assert.equal(r.exitCode, 0);
  assert.ok(r.stderr.includes('--preview wrote 2 key(s)'));
  assert.ok(r.stderr.includes("'a.key', 'b.key'"));
  assert.ok(r.stderr.includes('will not remove them'));
  assert.ok(!fs.existsSync(statePath(repo)));
});

test('the preview warning names the first 20 keys and counts the rest', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  for (let i = 0; i < 25; i++) fake.setTranslation(PROJECT_ID, `k${String(i).padStart(2, '0')}`, 'sl', `T${i}`, 'draft');
  const r = await run(['pull', '--locale', 'sl', '--preview']);
  assert.equal(r.exitCode, 0);
  assert.ok(r.stderr.includes('--preview wrote 25 key(s)'));
  assert.ok(r.stderr.includes("'k19'") && !r.stderr.includes("'k20'"));
  assert.ok(r.stderr.includes('and 5 more'));
});

test('--preview --dry-run writes nothing', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'draft.key', 'sl', 'Osnutek', 'draft');
  const before = fs.readFileSync(file(repo, 'sl'), 'utf-8');
  const r = await run(['pull', '--locale', 'sl', '--preview', '--dry-run', '--json']);
  assert.equal(r.exitCode, 0);
  assert.equal(r.json().sl.written, 1);
  assert.equal(fs.readFileSync(file(repo, 'sl'), 'utf-8'), before);
  assert.ok(!fs.existsSync(statePath(repo)));
});

test('an old state file with preview_keys deletes nothing and keeps its cursor', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'live.key', 'sl', 'Dostavljeno');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  const c = cursor(repo, 'sl');
  const raw = readJson(statePath(repo));
  raw.projects[PROJECT_ID].sl.preview_keys = ['live.key'];
  writeJson(statePath(repo), raw);
  fake.reopen(PROJECT_ID, 'live.key', 'sl');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  assert.ok('live.key' in readJson(file(repo, 'sl')));
  const paths = exportPaths(fake);
  assert.ok(paths[paths.length - 1].includes(`since_version=${c}`));
});

test('the export wire contract: non-integer since_version is a 400, unchanged beats the 404', async (t) => {
  const { fake } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const get = (q) => fetch(`${fake.baseUrl}/api/v1/strings/${PROJECT_ID}/export?${q}`, { headers: { Authorization: 'Api-Key test-api-key' } });
  const bad = await get('language=sl&since_version=abc');
  assert.equal(bad.status, 400);
  assert.ok((await bad.json()).error.includes('since_version'));
  assert.equal((await (await get('language=made-up&since_version=0')).json()).unchanged, true);
  fake.setTranslation(PROJECT_ID, 'sl.key', 'sl', 'Vrednost');
  assert.equal((await get('language=made-up&since_version=0')).status, 404);
});
