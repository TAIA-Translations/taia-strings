// The safety cap on `push --archive-missing` (port of tests/test_archive_cap.py).
// A wrong --dir, source_locale or folder layout makes every key look like it left the
// files; the cap refuses to archive more than half of a project's active keys (when
// that is also more than 20) unless --force-archive says it is meant.

import test from 'node:test';

import { PROJECT_ID, archivePosts, assert, cwdWithToml, en, scene, seedServer, writeJson } from './helpers.js';

const pad = (i) => String(i).padStart(2, '0');
const gone = (n) => Array.from({ length: n }, (_, i) => `gone.${pad(i)}`);
const keep = (n) => Array.from({ length: n }, (_, i) => `keep.${pad(i)}`);
/** Make the source file hold exactly n keys. */
const local = (repo, n) => writeJson(en(repo), Object.fromEntries(keep(n).map((k, i) => [k, { message: `Keep ${i}` }])));

test('blocked above the cap: nothing archived, exit 2', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.deepEqual(archivePosts(fake), []);
  assert.ok(!fake.isArchived(PROJECT_ID, 'gone.00'));
  assert.ok(result.stderr.includes('refusing to archive 30 of 30 active keys'));
  assert.ok(result.stderr.includes('--dir') && result.stderr.includes('--source-locale') && result.stderr.includes('--force-archive'));
  assert.ok(result.stderr.includes('plain `push`'));
  assert.ok(result.stdout.includes('created=5'));
  assert.ok(result.stdout.includes('archived=0'));
  assert.ok(result.stdout.includes('30 keys in Taia are no longer in your files. Nothing was archived.'));
});

test('small projects are never blocked', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 1);
  seedServer(fake, gone(20));
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=20'));
  assert.ok(fake.isArchived(PROJECT_ID, 'gone.00'));
});

test('exactly half is allowed', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 21);
  seedServer(fake, [...gone(21), ...keep(21)]);
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=21'));
});

test('one over half is blocked', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 22);
  seedServer(fake, [...gone(23), ...keep(22)]);
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('refusing to archive 23 of 45 active keys'));
  assert.deepEqual(archivePosts(fake), []);
});

test('twenty-one missing is over the minimum', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(21));
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('refusing to archive 21 of 21'));
});

test('renamed keys are caught even though the push added as many', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 100);
  seedServer(fake, gone(100));
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('refusing to archive 100 of 100 active keys'));
  assert.deepEqual(archivePosts(fake), []);
});

test('a wrong dir with more keys than the project is caught', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 150);
  seedServer(fake, gone(100));
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.deepEqual(archivePosts(fake), []);
});

test('--force-archive overrides the cap', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push', '--archive-missing', '--force-archive']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=30'));
  assert.ok(fake.isArchived(PROJECT_ID, 'gone.29'));
  assert.ok(!result.stderr.includes('refusing'));
});

test('blocked from the TOML is still blocked', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push'], {}, { cwd: cwdWithToml(t, 'archive_missing = true\n') });
  assert.equal(result.exitCode, 2);
  assert.deepEqual(archivePosts(fake), []);
});

test('without the archive flag nothing is blocked and nothing archived', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('30 keys in Taia are no longer in your files. Run push --archive'));
  assert.deepEqual(archivePosts(fake), []);
});

test('--dry-run reports blocked and changes nothing', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  fake.requestLog.length = 0;
  const result = await run(['push', '--dry-run', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('Would refuse to archive 30 of 30 active keys'));
  assert.ok(result.stdout.includes('--force-archive'));
  assert.ok(!result.stdout.includes('Would archive 30'));
  assert.deepEqual(fake.requestLog.map((r) => r[0]), ['GET']);
});

test('--dry-run with --force-archive says it would archive', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push', '--dry-run', '--archive-missing', '--force-archive']);
  assert.ok(result.stdout.includes('Would archive 30 key(s)'));
  assert.ok(!result.stdout.includes('refuse'));
});

test('--dry-run --json when blocked', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 21);
  seedServer(fake, gone(22));
  const payload = (await run(['push', '--dry-run', '--archive-missing', '--json'])).json();
  assert.equal(payload.archive_blocked, true);
  assert.equal(payload.active_keys, 22);
  assert.equal(payload.would_archive, 22);
});

test('--dry-run --json on an old server', async (t) => {
  const { fake, run } = await scene(t);
  fake.state.archiveSupported = false;
  const payload = (await run(['push', '--dry-run', '--archive-missing', '--json'])).json();
  assert.equal(payload.archive_blocked, false);
  assert.equal(payload.active_keys, null);
});

test('--json when blocked', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push', '--archive-missing', '--json']);
  const payload = result.json();
  assert.equal(result.exitCode, 2);
  assert.equal(payload.archive_blocked, true);
  assert.equal(payload.archived, 0);
  assert.equal(payload.active_keys, 30);
  assert.deepEqual(payload.missing_keys, gone(30));
  assert.ok(result.stderr.includes('refusing to archive'));
});

test('--json when not blocked', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(3));
  const result = await run(['push', '--archive-missing', '--json']);
  const payload = result.json();
  assert.equal(result.exitCode, 0);
  assert.equal(payload.archive_blocked, false);
  assert.equal(payload.archived, 3);
  assert.equal(payload.active_keys, 3);
  assert.deepEqual(payload.unexpected_archived_keys, []);
});

test('--json when forced', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push', '--archive-missing', '--force-archive', '--json']);
  assert.equal(result.exitCode, 0);
  assert.equal(result.json().archive_blocked, false);
  assert.equal(result.json().archived, 30);
});

test('a server archiving keys we did not ask for warns', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.state.archiveAlso = ['homepage.title'];
  const result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stderr.includes('warning: Taia says it archived 1 key(s) this push did not ask for: homepage.title'));
  assert.deepEqual(result.json().unexpected_archived_keys, ['homepage.title']);
  assert.equal(result.json().archived, 2);
});

test('matching archived keys raise no warning', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(!result.stderr.includes('did not ask for'));
});

test('an older server without archived_keys is tolerated', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one', 'old.two']);
  fake.state.archiveReplyNamesKeys = false;
  fake.state.archiveAlso = ['homepage.title'];
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(!result.stderr.includes('did not ask for'));
  assert.ok(result.stdout.includes('archived=3'));
});

test('a malformed archived_keys field is ignored', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.after.archive = (payload) => {
    payload.archived_keys = 'old.one';
  };
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=1'));
});

test('non-string entries in archived_keys are ignored', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, ['old.one']);
  fake.after.archive = (payload) => {
    payload.archived_keys = [{ key: 'old.one' }, ['x'], 7, 'old.one'];
  };
  const result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(result.json().archived, 1);
  assert.deepEqual(result.json().unexpected_archived_keys, []);
});

for (const flag of [[], ['--force-archive']]) {
  test(`--force-archive without --archive-missing does nothing (${flag.join('') || 'no flag'})`, async (t) => {
    const { repo, fake, run } = await scene(t);
    local(repo, 5);
    seedServer(fake, gone(30));
    const result = await run(['push', ...flag]);
    assert.equal(result.exitCode, 0, result.stderr);
    assert.deepEqual(archivePosts(fake), []);
  });
}

test('unexpected keys survive a partial archive failure', async (t) => {
  const { fake, run } = await scene(t);
  seedServer(fake, Array.from({ length: 1500 }, (_, i) => `gone.${String(i).padStart(4, '0')}`));
  fake.state.failArchiveCalls = new Set([2]);
  fake.state.archiveAlso = ['homepage.title'];
  const result = await run(['push', '--archive-missing', '--force-archive']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('did not ask for: homepage.title'));
});

test('an old server without /keys reports no active count', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  fake.state.archiveSupported = false;
  const result = await run(['push', '--archive-missing', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(result.json().active_keys, null);
  assert.equal(result.json().archive_blocked, false);
});

/** Make the first /keys call fail with a 503 (the read taken before the upload). */
function failFirstListing(fake) {
  let calls = 0;
  fake.before.keys = () => (++calls === 1 ? [503, { error: 'unavailable' }] : undefined);
}

test('a failed read before the upload fails closed on renamed keys', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 100);
  seedServer(fake, gone(100));
  failFirstListing(fake);
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('could not be read'));
  assert.ok(result.stderr.includes("could not read the project's key count"));
  assert.deepEqual(archivePosts(fake), []);
});

test('a failed read before the upload still allows a small archive', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(20));
  failFirstListing(fake);
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('archived=20'));
});

test('active_keys is only reported when archiving was asked for', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 10);
  seedServer(fake, gone(3));
  const plain = (await run(['push', '--json'])).json();
  const asked = (await run(['push', '--archive-missing', '--json'])).json();
  assert.equal(plain.active_keys, null);
  assert.equal(asked.active_keys, 13);
});

test('--force-archive skips the pre-upload read', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  fake.requestLog.length = 0;
  const result = await run(['push', '--archive-missing', '--force-archive']);
  assert.equal(result.exitCode, 0, result.stderr);
  const gets = fake.requestLog.flatMap(([m], i) => (m === 'GET' ? [i] : []));
  const posts = fake.requestLog.flatMap(([, p], i) => (p.includes('segments/batch') ? [i] : []));
  assert.ok(gets.length === 1 && gets[0] > posts[0]);
  assert.ok(!result.stderr.includes('could not read'));
});

function themeProject(repo, fake) {
  const theme = Array.from({ length: 25 }, (_, i) => `theme.Key${pad(i)}`);
  writeJson(en(repo), Object.fromEntries([...keep(2), ...theme].map((k) => [k, { message: k }])));
  seedServer(fake, theme);
}

test('the blocked error mentions --include-theme when theme keys are missing', async (t) => {
  const { repo, fake, run } = await scene(t);
  themeProject(repo, fake);
  const result = await run(['push', '--theme', 'skip', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('25 of them are theme.* keys this push leaves out'));
  assert.ok(result.stderr.includes('--include-theme'));
});

test('the blocked dry run mentions --include-theme', async (t) => {
  const { repo, fake, run } = await scene(t);
  themeProject(repo, fake);
  const result = await run(['push', '--theme', 'skip', '--dry-run', '--archive-missing']);
  assert.ok(result.stdout.includes('Would refuse to archive 25'));
  assert.ok(result.stdout.includes('25 of them are theme.* keys this push leaves out'));
});

test('the blocked error has no theme hint without theme keys', async (t) => {
  const { repo, fake, run } = await scene(t);
  local(repo, 5);
  seedServer(fake, gone(30));
  const result = await run(['push', '--archive-missing']);
  assert.equal(result.exitCode, 2);
  assert.ok(!result.stderr.includes('theme'));
});
