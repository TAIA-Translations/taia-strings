// `taia-strings push`: chunking, the skip/exit-3 contract, dry-run, --json, --chunk-size
// validation and a mid-chunk failure's partial summary (port of tests/test_push.py).

import fs from 'node:fs';
import test from 'node:test';

import { PROJECT_ID, assert, en, plain, readJson, scene } from './helpers.js';

const manyEntries = (n) => Object.fromEntries(Array.from({ length: n }, (_, i) => [`key.${i}`, { message: `value ${i}` }]));
const pushRequests = (fake) => fake.requestLog.filter(([m]) => m === 'POST');

test('push of 2500 entries is reported as all created', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fs.writeFileSync(en(repo), JSON.stringify(manyEntries(2500)));
  const result = await run(['push', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(result.json().created, 2500);
  assert.deepEqual(result.json().skipped, []);
});

test('2500 entries go out as three chunks of 1000, 1000, 500', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fs.writeFileSync(en(repo), JSON.stringify(manyEntries(2500)));
  await run(['push', '--json']);
  const posts = pushRequests(fake);
  assert.deepEqual(posts.map((r) => r[2].get('segments').length), [1000, 1000, 500]);
});

test('a chunk size above 1000 is capped, not 400d', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fs.writeFileSync(en(repo), JSON.stringify(manyEntries(1500)));
  const result = await run(['push', '--json', '--chunk-size', '5000']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.deepEqual(pushRequests(fake).map((r) => r[2].get('segments').length), [1000, 500]);
});

test('chunk size zero or negative is a config error', async (t) => {
  const { run } = await scene(t);
  for (const bad of ['-1', '0']) {
    const result = await run(['push', '--json', '--chunk-size', bad]);
    assert.equal(result.exitCode, 1, `${bad}: ${result.stderr}`);
    assert.match(result.stderr, /--chunk-size/);
  }
});

test('the request body is the compact, ASCII-escaped JSON Python sends', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fs.writeFileSync(en(repo), JSON.stringify({ k: { message: 'Začetek 😀', description: 'ctx', max_length: 5 } }));
  let raw = null;
  // The Python client sends `json.dumps(body)`: ", " and ": " separators, \uXXXX for non-ASCII.
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (init.body) raw = Buffer.from(init.body).toString('utf-8');
    return original(url, init);
  };
  t.after(() => {
    globalThis.fetch = original;
  });
  const result = await run(['push'], {});
  assert.equal(result.exitCode, 0, result.stderr);
  assert.equal(
    raw,
    '{"segments": [{"key": "k", "format": "docusaurus-code-json", "source_text": "Za\\u010detek \\ud83d\\ude00", "context": "ctx", "max_length": 5}]}',
  );
});

test('the fake server skips entries missing key or source_text', async (t) => {
  const { fake } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const resp = await fetch(`${fake.baseUrl}/api/v1/strings/${PROJECT_ID}/segments/batch`, {
    method: 'POST',
    headers: { Authorization: 'Api-Key test-api-key', 'Content-Type': 'application/json' },
    body: JSON.stringify({ segments: [{ key: 'no.source' }, { source_text: 'orphan, no key' }, { key: 'ok', source_text: 'Fine' }, 'text', { key: 'blank.one', source_text: '   ' }] }),
  });
  const payload = await resp.json();
  assert.equal(payload.created, 1);
  assert.deepEqual(payload.skipped, [
    { key: 'no.source', reason: 'source_text and key required' },
    { key: null, reason: 'source_text and key required' },
    { reason: 'not an object' },
    { key: 'blank.one', reason: 'source_text and key required' },
  ]);
});

test('the fake server enforces auth, jobs and the batch cap', async (t) => {
  const { fake } = await scene(t);
  const url = `${fake.baseUrl}/api/v1/strings/${PROJECT_ID}/segments/batch`;
  const post = (body, headers = { Authorization: 'Api-Key test-api-key' }) =>
    fetch(url, { method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  assert.equal((await post({ segments: [] }, {})).status, 401);
  assert.equal((await post({ segments: [{ key: 'k', source_text: 'v' }] })).status, 400);
  fake.addJob(PROJECT_ID, 'sl');
  const big = Array.from({ length: 1001 }, (_, i) => ({ key: `k${i}`, source_text: 'x' }));
  assert.equal((await post({ segments: big })).status, 400);
});

const skipping = (skipped) => () => [200, { created: 0, updated: 0, skipped, translation_version: 1 }];

test('skipped entries are all printed with their reason and exit 3', async (t) => {
  const { fake, run } = await scene(t);
  const skipped = [
    { key: 'bad.key', language: null, reason: 'missing source_text' },
    { key: 'worse.key', language: 'de', reason: 'source_text too long' },
  ];
  fake.before.push = skipping(skipped);
  const result = await run(['push']);
  assert.equal(result.exitCode, 3);
  for (const s of ['bad.key', 'missing source_text', 'worse.key (de)', 'source_text too long']) {
    assert.ok(result.stderr.includes(s), s);
  }
  assert.ok(result.stderr.includes('  skipped: bad.key: missing source_text\n'));
  const asJson = await run(['push', '--json']);
  assert.equal(asJson.exitCode, 3);
  assert.deepEqual(asJson.json().skipped, skipped);
});

test('a keyless skip is legible, not the word None', async (t) => {
  const { fake, run } = await scene(t);
  fake.before.push = skipping([{ reason: 'not an object' }]);
  const result = await run(['push']);
  assert.equal(result.exitCode, 3);
  assert.ok(result.stderr.includes('(entry with no key): not an object'));
  assert.ok(!result.stderr.includes('None'));
});

test('--allow-skipped makes the exit code 0', async (t) => {
  const { fake, run } = await scene(t);
  fake.before.push = skipping([{ key: 'bad.key', language: null, reason: 'missing source_text' }]);
  assert.equal((await run(['push', '--allow-skipped'])).exitCode, 0);
});

test('--dry-run makes no request at all', async (t) => {
  const { fake, run } = await scene(t);
  const result = await run(['push', '--dry-run', '--json']);
  assert.equal(result.exitCode, 0);
  assert.equal(result.json().dry_run, true);
  assert.deepEqual(fake.requestLog, []);
});

test('--dry-run text lists every key', async (t) => {
  const { repo, run } = await scene(t);
  const result = await run(['push', '--dry-run']);
  const keys = Object.keys(readJson(en(repo))).filter((k) => !k.startsWith('theme.'));
  assert.ok(result.stdout.startsWith(`Would push ${keys.length} entries in 1 chunk(s).\n`));
  for (const k of keys) assert.ok(result.stdout.includes(`  ${k}\n`));
});

test('--json emits exactly one object with the full key set', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const result = await run(['push', '--json']);
  assert.equal(result.exitCode, 0, result.stderr);
  const lines = result.stdout.split('\n').filter((l) => l.trim());
  assert.equal(lines.length, 1);
  assert.deepEqual(Object.keys(JSON.parse(lines[0])), [
    'created', 'updated', 'skipped', 'translation_version', 'missing_keys', 'archived',
    'archive_supported', 'archive_blocked', 'active_keys', 'unexpected_archived_keys',
  ]);
});

test('text output names created, updated and the version', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const result = await run(['push']);
  assert.match(result.stdout, /^created=12 updated=0 skipped=0\ntranslation_version=1\n/);
});

test('a mid-chunk failure prints partial totals before raising', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fs.writeFileSync(en(repo), JSON.stringify(manyEntries(1500)));
  let calls = 0;
  fake.before.push = () => (++calls === 2 ? [500, { error: 'server exploded' }] : undefined);
  const result = await run(['push', '--chunk-size', '1000']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('push failed on chunk 2/2: 1000 created, 0 updated, 0 skipped before the failure'));
  assert.ok(result.stdout.includes('created=1000'));
});

test('a missing source file is a config error naming the path', async (t) => {
  const { repo, run } = await scene(t);
  fs.unlinkSync(en(repo));
  const result = await run(['push', '--json']);
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes(`Source locale file not found: ${repo}/i18n/en/code.json (checked --source-locale 'en' under --dir '${repo}')`));
});

test('a source file with zero entries is a config error', async (t) => {
  const { repo, run } = await scene(t);
  fs.writeFileSync(en(repo), '{}');
  const result = await run(['push', '--json']);
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('no translatable entries'));
});

test('the pushed segments carry context and max_length as the file has them', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  await run(['push']);
  const segments = plain(pushRequests(fake)[0][2].get('segments'));
  const tag = segments.find((s) => s.key === 'editor.tagWarning');
  assert.deepEqual(tag, {
    key: 'editor.tagWarning',
    format: 'docusaurus-code-json',
    source_text: "This segment's tags don't match the source. Fix them before you can approve it.",
    context: 'Warning shown in the CAT editor when tag validation fails',
    max_length: 160,
  });
  assert.deepEqual(segments.find((s) => s.key === 'nav.docs'), { key: 'nav.docs', format: 'docusaurus-code-json', source_text: 'Docs' });
});

test('an API failure is exit 2 with the server message', async (t) => {
  const { run } = await scene(t); // no jobs registered: the server answers 400
  const result = await run(['push']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('error: POST /api/v1/strings/proj-1/segments/batch failed (400): Project has no jobs'));
});

test('a wrong API key is exit 2 and the key is never printed', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const result = await run(['push'], { TAIA_API_KEY: 'wrong-key-should-not-leak' });
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('(401): invalid or missing API key'));
  assert.ok(!(result.stdout + result.stderr).includes('wrong-key-should-not-leak'));
});
