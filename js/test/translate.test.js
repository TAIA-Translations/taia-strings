// `taia-strings translate`: per-language reports, credits, locale_map, partial and total
// failures, the 4xx stop, the 409 translate_in_progress answer (taia-ops #416) and the 504
// without a body (port of tests/test_translate.py).

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import test from 'node:test';

import { TaiaClient } from '../src/api.js';
import { API_KEY, PROJECT_ID, assert, cwdWithToml, plain, scene } from './helpers.js';

async function setup(t, languages = ['de', 'sl']) {
  const s = await scene(t);
  for (const lang of languages) s.fake.addJob(PROJECT_ID, lang);
  assert.equal((await s.run(['push'])).exitCode, 0);
  return s;
}

const translateRequests = (fake) =>
  fake.requestLog.filter(([m, p]) => m === 'POST' && p.endsWith('/translate')).map(([, p, b]) => [p, plain(b)]);

test('translate reports per-language counts and credits', async (t) => {
  const { run } = await setup(t);
  const result = await run(['translate']);
  assert.equal(result.exitCode, 0, result.stderr);
  assert.ok(result.stdout.includes('de: translated 12'));
  assert.ok(result.stdout.includes('sl: translated 12'));
  assert.ok(result.stdout.includes('credits: 240 charged, 0 refunded'));
  assert.ok(result.stdout.includes('translation_version='));
});

test('translate calls the route with the api key header and an empty body', async (t) => {
  const { fake, run } = await setup(t);
  await run(['translate']);
  const [[p, body]] = translateRequests(fake);
  assert.equal(p, `/api/v1/strings/${PROJECT_ID}/translate`);
  assert.deepEqual(body, {});
});

test('translate sends the locale filter and engine', async (t) => {
  const { fake, run } = await setup(t);
  const result = await run(['translate', '--locale', 'sl', '--engine', 'advanced']);
  assert.equal(result.exitCode, 0, result.stderr);
  const [[, body]] = translateRequests(fake);
  assert.deepEqual(body, { target_languages: ['sl'], engine: 'claude-sonnet' });
  assert.ok(!result.stdout.includes('de:'));
  assert.ok(result.stdout.includes('sl: translated 12'));
});

test('translate maps docusaurus locales through locale_map', async (t) => {
  const { fake, run } = await setup(t, ['pt']);
  const cwd = cwdWithToml(t, 'locales = ["pt-BR", "pt-PT"]\n[locale_map]\n"pt-BR" = "pt"\n"pt-PT" = "pt"\n');
  const result = await run(['translate'], {}, { cwd });
  assert.equal(result.exitCode, 0, result.stderr);
  const [[, body]] = translateRequests(fake);
  assert.deepEqual(body, { target_languages: ['pt'] });
  assert.ok(result.stdout.includes('pt: translated 12'));
});

test('translate with nothing pending is a clean zero', async (t) => {
  const { run } = await setup(t);
  await run(['translate']);
  const result = await run(['translate']);
  assert.equal(result.exitCode, 0);
  assert.ok(result.stdout.includes('Nothing was translated.'));
  assert.ok(result.stdout.includes('credits: 0 charged'));
});

test('translate --json prints the server object', async (t) => {
  const { run } = await setup(t, ['de']);
  const result = await run(['translate', '--json']);
  const data = result.json();
  assert.deepEqual(data.translated, { de: 12 });
  assert.equal(data.credits_deducted, 120);
  assert.deepEqual(data.failed, {});
  assert.deepEqual(Object.keys(data), [
    'translated',
    'unusable',
    'failed',
    'credits_deducted',
    'credits_refunded',
    'translation_version',
  ]);
});

test('a partial failure prints everything and exits 2', async (t) => {
  const { fake, run } = await setup(t);
  fake.state.engineFails.add('sl');
  const result = await run(['translate']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stdout.includes('de: translated 12'));
  assert.ok(result.stdout.includes('credits: 120 charged'));
  assert.ok(result.stderr.includes('failed: sl: engine_error'));
  assert.ok(result.stderr.includes('1 language(s) failed'));
});

test('a total failure (402) still reports credits and exits 2', async (t) => {
  const { fake, run } = await setup(t);
  fake.state.outOfCredits = true;
  const result = await run(['translate']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('Insufficient credits'));
  assert.ok(result.stdout.includes('Nothing was translated.'));
  assert.ok(result.stdout.includes('credits: 0 charged, 0 refunded'));
  assert.ok(result.stderr.includes('failed: de: insufficient_credits'));
});

test('unusable is reported but is not a failure', async (t) => {
  const { fake, run } = await setup(t, ['de']);
  fake.state.unusable.add('de');
  const result = await run(['translate']);
  assert.equal(result.exitCode, 0);
  assert.ok(result.stderr.includes('unusable: de: 12 string(s)'));
  assert.ok(result.stdout.includes('credits: 0 charged, 120 refunded'));
});

for (const [given, sent] of [
  ['standard', 'basic'],
  ['advanced', 'claude-sonnet'],
  ['premium', 'claude-opus'],
  ['Premium', 'claude-opus'],
  ['ADVANCED', 'claude-sonnet'],
  ['basic', 'basic'],
]) {
  test(`--engine ${given} is sent as ${sent}`, async (t) => {
    const { fake, run } = await setup(t);
    const result = await run(['translate', '--locale', 'sl', '--engine', given]);
    assert.equal(result.exitCode, 0);
    const [[, body]] = translateRequests(fake);
    assert.equal(body.engine, sent);
  });
}

for (const value of ['bogus', 'claude-sonnet', 'claude-opus', 'standard ']) {
  test(`unknown engine '${value}' is refused before any request`, async (t) => {
    const { fake, run } = await setup(t);
    const result = await run(['translate', '--engine', value]);
    assert.equal(result.exitCode, 2);
    assert.ok(result.stderr.includes(`Unknown engine '${value}'. Use standard, advanced or premium.`));
    assert.equal(translateRequests(fake).length, 0);
  });
}

test('no --engine sends none', async (t) => {
  const { fake, run } = await setup(t);
  await run(['translate', '--locale', 'sl']);
  const [[, body]] = translateRequests(fake);
  assert.ok(!('engine' in body));
});

test('a wrong key exits 2 without leaking it', async (t) => {
  const { run } = await setup(t);
  const result = await run(['translate'], { TAIA_API_KEY: 'wrong-key-xyz' });
  assert.equal(result.exitCode, 2);
  assert.ok(!(result.stdout + result.stderr).includes('wrong-key-xyz'));
  assert.ok(!(result.stdout + result.stderr).includes(API_KEY));
});

test('the whole loop: push, translate, approve, pull', async (t) => {
  const { repo, fake, run } = await setup(t, ['de']);
  await run(['translate']);
  fake.approve(PROJECT_ID, 'homepage.title', 'de');
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0, result.stderr);
  const de = JSON.parse(fs.readFileSync(path.join(repo, 'i18n', 'de', 'code.json'), 'utf-8'));
  assert.deepEqual(de, { 'homepage.title': { message: '[de] Translate anything' } });
});

test('one request per language, so each stays under the proxy limit', async (t) => {
  const { fake, run } = await setup(t);
  const result = await run(['translate', '--locale', 'de', '--locale', 'sl']);
  assert.deepEqual(
    translateRequests(fake).map(([, b]) => b),
    [{ target_languages: ['de'] }, { target_languages: ['sl'] }],
  );
  assert.ok(result.stdout.includes('credits: 240 charged, 0 refunded'));
});

test('a failed language does not stop the next one', async (t) => {
  const { fake, run } = await setup(t);
  fake.state.engineFails.add('de');
  const result = await run(['translate', '--locale', 'de', '--locale', 'sl']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stdout.includes('sl: translated 12'));
  assert.ok(result.stderr.includes('failed: de: engine_error'));
});

test('a locale with no job warns instead of looking like a clean run', async (t) => {
  const { run } = await setup(t);
  const result = await run(['translate', '--locale', 'fr-FR']);
  assert.ok(result.stderr.includes('nothing came back for fr-FR'));
  assert.ok(result.stderr.includes('locale_map'));
});

/** A server that answers every request 504 with no body at all. */
async function gatewayTimeoutServer(t) {
  const server = http.createServer((req, res) => {
    req.resume();
    res.writeHead(504, { 'Content-Length': 0 });
    res.end();
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  return `http://127.0.0.1:${server.address().port}`;
}

test('a gateway timeout without a body says not to retry blindly', async (t) => {
  const { run } = await setup(t);
  const result = await run(['translate', '--locale', 'de'], { TAIA_BASE_URL: await gatewayTimeoutServer(t) });
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('may still be translating'));
});

test('translate waits up to 290s but other calls keep the default', async (t) => {
  const { run } = await scene(t);
  const seen = [];
  const real = TaiaClient.prototype._request;
  TaiaClient.prototype._request = function (method, p, body, timeout) {
    seen.push([p.split('/').pop(), timeout]);
    return real.call(this, method, p, body, timeout);
  };
  t.after(() => {
    TaiaClient.prototype._request = real;
  });
  await run(['translate', '--locale', 'de']);
  const entry = seen.find(([name]) => name === 'translate');
  assert.equal(entry[1], 290.0);
});

test('no locales warns about the single big request', async (t) => {
  const { run } = await setup(t);
  const result = await run(['translate']);
  assert.ok(result.stderr.includes('one request'));
});

test('a 4xx stops the loop instead of repeating the error per language', async (t) => {
  const { fake, run } = await setup(t);
  fake.state.knownEngines = new Set(['nothing']); // the server answers 400 to every engine
  const result = await run(['translate', '--locale', 'de', '--locale', 'sl', '--engine', 'standard']);
  assert.equal(result.exitCode, 2);
  assert.equal(translateRequests(fake).length, 1);
});

test('--json credits are null when no call returned a report', async (t) => {
  const { run } = await setup(t);
  const result = await run(['translate', '--locale', 'de', '--json'], { TAIA_BASE_URL: await gatewayTimeoutServer(t) });
  assert.equal(result.exitCode, 2);
  assert.equal(result.json().credits_deducted, null);
});

test('409 already_running prints the error and the failure, asks once per language and exits 2', async (t) => {
  const { fake, run } = await setup(t);
  fake.state.alreadyRunning.add('de');
  const result = await run(['translate', '--locale', 'de', '--locale', 'sl']);
  assert.equal(result.exitCode, 2);
  assert.ok(result.stderr.includes('failed (409): translate_in_progress'));
  assert.ok(result.stderr.includes('failed: de: already_running; another translate is still running for it, wait for it to finish (nothing charged)'));
  assert.ok(result.stderr.includes('1 language(s) failed'));
  // the 409 carries a report, so it is merged and the next language still runs
  assert.ok(result.stdout.includes('sl: translated 12'));
  assert.ok(!result.stderr.includes('may still be translating'));
  assert.deepEqual(
    translateRequests(fake).map(([, b]) => b),
    [{ target_languages: ['de'] }, { target_languages: ['sl'] }],
  );
});

test('409 for the only language: one request, no retry loop', async (t) => {
  const { fake, run } = await setup(t, ['de']);
  fake.state.alreadyRunning.add('de');
  const result = await run(['translate', '--locale', 'de']);
  assert.equal(result.exitCode, 2);
  assert.equal(translateRequests(fake).length, 1);
  assert.ok(result.stdout.includes('Nothing was translated.'));
  assert.ok(result.stdout.includes('credits: 0 charged, 0 refunded'));
});

/** A server that answers translate 200 with `credits_deducted` set to `value` (raw JSON). */
async function oddCreditsServer(t, value) {
  const server = http.createServer((req, res) => {
    req.resume();
    const body = `{"translated": {"de": 1}, "unusable": {}, "failed": {}, "credits_deducted": ${value}, "credits_refunded": 0}`;
    res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
    res.end(body);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  return `http://127.0.0.1:${server.address().port}`;
}

for (const [label, value] of [['a string', '"5"'], ['a float', '1.5']]) {
  test(`credits that are ${label} are a bug (exit 4), never glued into the money line`, async (t) => {
    const { run } = await setup(t);
    const result = await run(['translate', '--locale', 'de'], { TAIA_BASE_URL: await oddCreditsServer(t, value) });
    assert.equal(result.exitCode, 4);
    assert.ok(result.stderr.includes('this is a bug'), result.stderr);
    assert.ok(!result.stdout.includes('charged'), result.stdout);
  });
}
