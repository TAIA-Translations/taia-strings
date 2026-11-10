// Key archiving: `push` reports keys that left the files, `--archive-missing` archives
// them (port of tests/test_archive.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { PROJECT_ID, archivePosts, assert, cwdWithToml, en, keyGets, plain, readJson, scene, seedServer, writeJson } from './helpers.js';

const NAVBAR = 'docusaurus-theme-classic/navbar.json';
const FOOTER = 'docusaurus-theme-classic/footer.json';
const localKeys = (repo) => new Set(Object.keys(readJson(en(repo))));

test('push reports missing keys and archives nothing', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  const result = await run(['push']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('2 keys in Taia are no longer in your files.'));
  assert.ok(result.stdout.includes('Run push --archive-missing to archive them.'));
  assert.ok(result.stdout.includes('  old.one') && result.stdout.includes('  old.two'));
  assert.deepEqual(archivePosts(fake), []);
  assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
});

test('nothing missing prints no notice and costs one listing', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  const result = await run(['push']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(!result.stdout.includes('no longer in your files'));
  assert.equal(keyGets(fake).length, 1);
});

test('the missing list is capped at ten with "and n more"', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, Array.from({ length: 12 }, (_, i) => `gone.${String(i).padStart(2, '0')}`));
  const result = await run(['push']);
  assert.ok(result.stdout.includes('12 keys in Taia are no longer in your files.'));
  assert.ok(result.stdout.includes('  gone.00') && result.stdout.includes('  gone.09'));
  assert.ok(!result.stdout.includes('gone.10'));
  assert.ok(result.stdout.includes('  and 2 more'));
});

test('--archive-missing archives and prints the count', async (t) => {
  const { repo, fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=2'));
  assert.ok(!result.stdout.includes('Run push --archive-missing'));
  assert.ok(fake.isArchived(PROJECT_ID, 'old.one') && fake.isArchived(PROJECT_ID, 'old.two'));
  assert.deepEqual(archivePosts(fake).map(plain), [{ keys: ['old.one', 'old.two'], reason: 'removed_from_source' }]);
  for (const key of localKeys(repo)) assert.ok(!fake.isArchived(PROJECT_ID, key));
});

test('the translation version from the archive call is printed', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  const result = await run(['push', '--archive-missing']);
  assert.ok(result.stdout.includes(`translation_version=${fake.currentVersion(PROJECT_ID)}`));
});

test('archive_missing comes from the TOML file', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  const result = await run(['push'], {}, { cwd: cwdWithToml(t, 'archive_missing = true\n') });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=1'));
  assert.ok(fake.isArchived(PROJECT_ID, 'old.one'));
});

test('archive_missing in the TOML must be a bool', async (t) => {
  const { run } = await scene(t);
  const result = await run(['push'], {}, { cwd: cwdWithToml(t, 'archive_missing = "yes"\n') });
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('archive_missing in taia-strings.toml must be true or false, got \'yes\''));
});

test('--no-archive-missing overrides the TOML', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  const result = await run(['push', '--no-archive-missing'], {}, { cwd: cwdWithToml(t, 'archive_missing = true\n') });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('Run push --archive-missing to archive them.'));
  assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
});

test('archiving goes out in batches of 1000', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, Array.from({ length: 2300 }, (_, i) => `gone.${String(i).padStart(4, '0')}`));
  const result = await run(['push', '--archive-missing', '--force-archive']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=2300'));
  assert.deepEqual(archivePosts(fake).map((b) => b.get('keys').length), [1000, 1000, 300]);
  assert.ok(result.stdout.includes('  and 2290 more'));
});

test('--dry-run without the archive flag makes no request', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.requestLog.length = 0;
  assert.equal((await run(['push', '--dry-run'])).exitCode, 0);
  assert.deepEqual(fake.requestLog, []);
});

test('--dry-run --archive-missing only reports (one GET)', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  fake.requestLog.length = 0;
  const result = await run(['push', '--dry-run', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('Would archive 2 key(s) that are no longer in your files:'));
  assert.deepEqual(fake.requestLog.map((r) => r[0]), ['GET']);
  assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
});

test('--dry-run --json lists the missing keys', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  const payload = (await run(['push', '--dry-run', '--archive-missing', '--json'])).json();
  assert.equal(payload.dry_run, true);
  assert.deepEqual(payload.missing_keys, ['old.one']);
  assert.equal(payload.would_archive, 1);
});

test('an old server (404 on /keys) continues with one line and exit 0', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.state.archiveSupported = false;
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(result.stderr.split('does not support archiving keys yet').length - 1, 1);
  assert.ok(result.stdout.includes('created='));
  assert.deepEqual(archivePosts(fake), []);
  const payload = (await run(['push', '--json'])).json();
  assert.equal(payload.archive_supported, false);
  assert.equal(payload.missing_keys, null);
});

test('theme keys a push leaves out count as missing and say so', async (t) => {
  const { repo, fake, run } = await scene(t);
  writeJson(en(repo), { ...readJson(en(repo)), 'theme.CodeBlock.copy': { message: 'Copy' }, 'theme.Other.x': { message: 'X' } });
  seedServer(fake, ['theme.CodeBlock.copy', 'theme.Other.x', 'old.one']);
  const result = await run(['push', '--theme', 'skip']);
  assert.ok(result.stdout.includes('3 keys in Taia are no longer in your files.'));
  assert.ok(result.stdout.includes('2 of them are theme.* keys this push leaves out'));
  assert.ok(result.stdout.includes('--include-theme'));
});

test('--include-theme keeps theme keys out of the missing list', async (t) => {
  const { repo, fake, run } = await scene(t);
  writeJson(en(repo), { ...readJson(en(repo)), 'theme.CodeBlock.copy': { message: 'Copy' } });
  seedServer(fake, ['theme.CodeBlock.copy']);
  const result = await run(['push', '--include-theme', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(!fake.isArchived(PROJECT_ID, 'theme.CodeBlock.copy'));
  assert.deepEqual(archivePosts(fake), []);
});

test('--archive-missing archives theme keys a default push leaves out', async (t) => {
  const { repo, fake, run } = await scene(t);
  writeJson(en(repo), { ...readJson(en(repo)), 'theme.CodeBlock.copy': { message: 'Copy' } });
  seedServer(fake, ['theme.CodeBlock.copy']);
  const result = await run(['push', '--theme', 'skip', '--archive-missing']);
  assert.ok(result.stdout.includes('archived=1'));
  assert.ok(fake.isArchived(PROJECT_ID, 'theme.CodeBlock.copy'));
});

test('multi-file keys use the push identity', async (t) => {
  const { repo, fake, run } = await scene(t);
  const dir = path.join(repo, 'i18n', 'en');
  writeJson(path.join(dir, NAVBAR), { title: { message: 'Volta Air' }, 'item.a': { message: 'A' } });
  writeJson(path.join(dir, FOOTER), { title: { message: 'Footer' } });
  seedServer(fake, [
    `${NAVBAR}#title`,
    `${FOOTER}#title`,
    `${NAVBAR}#item.gone`,
    'docusaurus-plugin-content-docs/current.json#version.label',
    'title',
  ]);
  const result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(archivePosts(fake)[0].get('keys').sort(), [`${NAVBAR}#item.gone`, 'docusaurus-plugin-content-docs/current.json#version.label', 'title'].sort());
  assert.equal(result.json().archived, 3);
  assert.ok(!fake.isArchived(PROJECT_ID, `${NAVBAR}#title`));
  assert.ok(!fake.isArchived(PROJECT_ID, `${FOOTER}#title`));
});

test('a push failure means no archive', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.before.push = () => [500, { error: 'boom' }];
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.equal(keyGets(fake).length, 1); // only the read taken before the upload (the cap)
  assert.deepEqual(archivePosts(fake), []);
  assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
});

test('a failure on a later chunk means no archive', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  let calls = 0;
  fake.before.push = () => (++calls === 2 ? [500, { error: 'boom' }] : undefined);
  const result = await run(['push', '--archive-missing', '--chunk-size', '1']);
  assert.equal(result.exitCode, 2);
  assert.deepEqual(archivePosts(fake), []);
  assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
});

test('skipped entries mean no check and no archive', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.after.push = (payload) => {
    payload.skipped = [{ key: 'x', reason: 'nope' }];
  };
  const result = await run(['push', '--archive-missing', '--allow-skipped', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('nothing was archived'));
  assert.equal(result.json().missing_keys, null);
  assert.deepEqual(archivePosts(fake), []);
});

test('an archive failure midway reports the partial count and exits 2', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, Array.from({ length: 1500 }, (_, i) => `gone.${String(i).padStart(4, '0')}`));
  fake.state.failArchiveCalls = new Set([2]);
  const result = await run(['push', '--archive-missing', '--force-archive']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('archiving failed after 1000 of 1500 key(s)'));
  assert.ok(result.stdout.includes('archived=1000'));
});

test('a listing failure after a clean push exits 2 when archiving was asked for', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.before.keys = () => [500, { error: 'boom' }];
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stdout.includes('created='));
  assert.ok(result.stderr.includes('listing the keys in Taia failed'));
});

test('a listing failure without the flag does not fail the push', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.before.keys = () => [403, { error: 'no' }];
  const result = await run(['push']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('created='));
  assert.ok(result.stderr.includes('check for keys that left your files was skipped'));
});

test('--json carries missing_keys and archived', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  const reportOnly = (await run(['push', '--json'])).json();
  assert.deepEqual(reportOnly.missing_keys, ['old.one', 'old.two']);
  assert.equal(reportOnly.archived, 0);
  assert.equal(reportOnly.archive_supported, true);
  const archived = (await run(['push', '--archive-missing', '--json'])).json();
  assert.deepEqual(archived.missing_keys, ['old.one', 'old.two']);
  assert.equal(archived.archived, 2);
});

test('a second archive run finds nothing left', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  await run(['push', '--archive-missing']);
  const again = await run(['push', '--archive-missing']);
  assert.equal(again.exitCode, 0);
  assert.ok(again.stdout.includes('archived=0'));
  assert.equal(archivePosts(fake).length, 1);
});

test('an archived key returns when it comes back in the files', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  await run(['push']);
  const full = readJson(en(repo));
  const removed = { ...full };
  const gone = Object.keys(removed)[0];
  delete removed[gone];
  writeJson(en(repo), removed);
  await run(['push', '--archive-missing']);
  assert.ok(fake.isArchived(PROJECT_ID, gone));
  writeJson(en(repo), full);
  const again = await run(['push']);
  assert.equal(again.exitCode, 0, again.stderr);
  assert.ok(!fake.isArchived(PROJECT_ID, gone));
  assert.ok(!again.stdout.includes('no longer in your files'));
});

test('pull reports an archived key like a removal and keeps the local translation', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.setTranslation(PROJECT_ID, 'kept.key', 'sl', 'Ostane');
  const first = await run(['pull', '--locale', 'sl']);
  assert.equal(first.exitCode, 0, first.stderr);
  const sl = path.join(repo, 'i18n', 'sl', 'code.json');
  assert.equal(readJson(sl)['kept.key'].message, 'Ostane');
  fake.archiveKey(PROJECT_ID, 'kept.key');
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(result.json().sl.reported_removed, 1);
  assert.ok(result.stderr.includes('kept.key') && result.stderr.includes('archived in Taia'));
  assert.equal(readJson(sl)['kept.key'].message, 'Ostane');
  const full = await run(['pull', '--locale', 'sl', '--full']);
  assert.equal(full.exitCode, 0, full.stderr);
  assert.equal(readJson(sl)['kept.key'].message, 'Ostane');
});

test('a key list in another shape archives nothing and exits 2 with the flag', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.after.keys = (payload) => {
    for (const item of payload.keys) item.key = `job1:${item.key}`;
  };
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('nothing was archived'));
  assert.deepEqual(archivePosts(fake), []);
  assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
});

test('a key list in another shape is only a warning without the flag', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.after.keys = (payload) => {
    payload.keys = payload.keys.map((i) => ({ ...i, key: `job1:${i.key}` }));
  };
  const result = await run(['push', '--json']);
  assert.equal(result.exitCode, 0);
  assert.equal(result.json().missing_keys, null);
  assert.ok(result.stderr.includes('cannot be compared'));
});

test('already_archived and not_found are reported', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  fake.after.archive = (payload) => Object.assign(payload, { archived: 1, already_archived: 1, not_found: ['old.two'], translation_version: 99 });
  const result = await run(['push', '--archive-missing']);
  assert.ok(result.stdout.includes('archived=1'));
  assert.ok(result.stdout.includes('already_archived=1'));
  assert.ok(result.stdout.includes('translation_version=99'));
  assert.ok(result.stderr.includes('not found in Taia when archiving: old.two'));
});

test('a malformed archive reply still reports', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.after.archive = (payload) => {
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, { archived: ['old.one'], not_found: 'x' });
  };
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=1'));
});

test('--json on the failed check paths still carries the archive fields', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.before.keys = () => [500, { error: 'boom' }];
  let result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 2);
  assert.equal(result.json().missing_keys, null);
  assert.equal(result.json().archived, 0);
  fake.before.keys = undefined;
  fake.after.keys = (payload) => {
    payload.keys = [];
  };
  result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 2);
  assert.equal(result.json().missing_keys, null);
});

for (const flag of [[], ['--archive-missing']]) {
  test(`a non-object key list never crashes the CLI (${flag.join(' ') || 'no flag'})`, async (t) => {
    const { fake, run } = await scene(t);
    seedServer(fake, ['old.one']);
    fake.after.keys = () => undefined;
    fake.before.keys = () => [200, []];
    const result = await run(['push', ...flag]);
    assert.equal(result.exitCode, flag.length ? 2 : 0, result.stderr);
    assert.ok(result.stdout.includes('created='));
    assert.ok(!fake.isArchived(PROJECT_ID, 'old.one'));
  });
}

test('a non-object archive reply exits 2 with a report', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.before.archive = () => [200, []];
  const result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 2);
  assert.equal(result.json().archived, 0);
});

test('the pull and push outputs survive being run from a TOML-less cwd', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  const cwd = cwdWithToml(t, null);
  assert.ok(!fs.existsSync(path.join(cwd, 'taia-strings.toml')));
  assert.equal((await run(['push'], {}, { cwd })).exitCode, 0);
});
