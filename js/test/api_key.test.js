// API key resolution: every source is trimmed, then chosen (port of tests/test_api_key.py).

import test from 'node:test';

import { API_KEY, assert, cwdWithToml, scene } from './helpers.js';

const noEnvKey = { TAIA_API_KEY: '' };

for (const value of ['12345', 'true', '1.5', '[1]']) {
  test(`a non-string toml api_key (${value}) is a config error`, async (t) => {
    const { run } = await scene(t);
    const cwd = cwdWithToml(t, `api_key = ${value}\n`);
    const result = await run(['status', '--locale', 'de'], {}, { cwd });
    assert.equal(result.exitCode, 1);
    assert.ok(result.stderr.includes('api_key in taia-strings.toml must be a string'));
  });
}

const LITERALS = {
  padded: `"  ${API_KEY}\\n"`,
  literal: `'  ${API_KEY}\t'`,
};
for (const [label, literal] of Object.entries(LITERALS)) {
  test(`a toml key is trimmed (${label})`, async (t) => {
    const { fake, run } = await scene(t);
    const cwd = cwdWithToml(t, `api_key = ${literal}\n`);
    const result = await run(['status', '--locale', 'de'], noEnvKey, { cwd });
    assert.equal(result.exitCode, 0, result.stderr);
    assert.ok(result.stderr.includes('api_key found in taia-strings.toml'));
    assert.ok(!(result.stdout + result.stderr).includes(API_KEY));
    assert.ok(fake.requestLog.length > 0);
  });
}

test('a whitespace-only flag falls through to the env key', async (t) => {
  const { fake, run } = await scene(t);
  const result = await run(['status', '--locale', 'de', '--api-key', ' \n']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(fake.requestLog.length > 0);
});

test('a padded flag key is trimmed and wins over env', async (t) => {
  const { fake, run } = await scene(t);
  const result = await run(['status', '--locale', 'de', '--api-key', `  ${API_KEY}\r\n`], { TAIA_API_KEY: 'wrong-key' });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(fake.requestLog.length > 0);
});

test('a whitespace-only toml key is missing', async (t) => {
  const { run } = await scene(t);
  const cwd = cwdWithToml(t, 'api_key = "  "\n');
  const result = await run(['status', '--locale', 'de'], noEnvKey, { cwd });
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('Missing API key'));
});

test('a NUL in a toml key is refused and never printed', async (t) => {
  const { fake, run } = await scene(t);
  const cwd = cwdWithToml(t, 'api_key = "tk_live_\\u0000X"\n');
  const result = await run(['status', '--locale', 'de'], noEnvKey, { cwd });
  const out = result.stdout + result.stderr;
  assert.ok(out.includes('cannot be sent in a header'));
  assert.ok(!out.includes('tk_live'));
  assert.equal(fake.requestLog.length, 0);
});
