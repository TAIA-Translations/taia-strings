// `taia-strings status`, and the API key never appearing in any output
// (port of tests/test_status.py and tests/test_security.py).

import net from 'node:net';
import test from 'node:test';

import { TaiaClient } from '../src/api.js';
import { PROJECT_ID, assert, runCli, scene } from './helpers.js';

test('status with no locales is a config error like pull', async (t) => {
  const { run } = await scene(t);
  const result = await run(['status']);
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('No locales'));
});

test('status reports a full export before any pull', async (t) => {
  const { run } = await scene(t);
  const result = await run(['status', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 0);
  const row = result.json().locales.find((r) => r.locale === 'sl');
  assert.equal(row.cursor, null);
  assert.ok(row.next_pull.includes('full export'));
  assert.deepEqual(Object.keys(result.json()), ['project_id', 'locales']);
  assert.deepEqual(Object.keys(row), ['locale', 'language', 'cursor', 'next_pull', 'awaiting_approval', 'untranslated']);
});

test('status reports a delta after a real cursor is stored', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  assert.equal((await run(['pull', '--locale', 'sl', '--json'])).exitCode, 0);
  const result = await run(['status', '--locale', 'sl', '--json']);
  const row = result.json().locales.find((r) => r.locale === 'sl');
  assert.notEqual(row.cursor, null);
  assert.ok(row.next_pull.includes('delta'));
});

test('status text output and locale_map', async (t) => {
  const { run } = await scene(t);
  const result = await run(['status', '--locale', 'pt-BR'], {}, {});
  assert.equal(result.stdout, 'project proj-1\n  pt-BR (pt-BR): full export\n');
});

test('the API key never leaks on an API error', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const result = await run(['pull', '--locale', 'sl'], { TAIA_API_KEY: 'wrong-key-should-fail-but-still-not-leak' });
  assert.equal(result.exitCode, 2);
  assert.ok(!result.stdout.includes('wrong-key-should-fail-but-still-not-leak'));
  assert.ok(!result.stderr.includes('wrong-key-should-fail-but-still-not-leak'));
});

test('the API key never leaks on a network error', async (t) => {
  const { env } = await scene(t);
  // A port nothing listens on: bind one, close it, use its number.
  const port = await new Promise((resolve) => {
    const srv = net.createServer().listen(0, '127.0.0.1', () => {
      const { port: p } = srv.address();
      srv.close(() => resolve(p));
    });
  });
  const result = await runCli(['pull', '--locale', 'sl'], { ...env, TAIA_BASE_URL: `http://127.0.0.1:${port}`, TAIA_API_KEY: 'super-secret-network-key' });
  assert.equal(result.exitCode, 2);
  assert.ok(result.stdout.includes('failed: [Errno 111] Connection refused'));
  assert.ok(!(result.stdout + result.stderr).includes('super-secret-network-key'));
});

test("the API key is not in an ApiError's text or fields", async (t) => {
  const { fake } = await scene(t);
  const client = new TaiaClient(fake.baseUrl, 'totally-secret-value');
  await assert.rejects(client.exportTranslations(PROJECT_ID, 'xx'), (e) => {
    assert.ok(!e.message.includes('totally-secret-value'));
    assert.ok(!JSON.stringify(e).includes('totally-secret-value'));
    assert.ok(!String(e.stack).includes('totally-secret-value'));
    return true;
  });
});
