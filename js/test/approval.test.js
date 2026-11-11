// `pull` and `status` say how many strings wait for approval (taia-ops #665)
// (port of tests/test_approval_counts.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { run as statusRun } from '../src/commands/status.js';
import { setSinks } from '../src/io.js';
import { Raw } from '../src/pyjson.js';
import { PROJECT_ID, assert, cwdWithToml, scene } from './helpers.js';

const NOTE_55 =
  'note: 55 string(s) are translated but not approved yet (de 55). ' +
  'Approve them in Taia; a plain pull writes only approved strings.\n';

const summaryRequests = (fake) =>
  fake.requestLog.filter(([m, p]) => m === 'GET' && p.endsWith('/summary'));

function seed(fake, language = 'de', approved = 1) {
  fake.addJob(PROJECT_ID, language);
  for (let i = 0; i < approved; i++) fake.setTranslation(PROJECT_ID, `ok.${i}`, language, `Ja ${i}`, 'approved');
}

function walk(root) {
  const out = {};
  const visit = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, e.name);
      if (e.isDirectory()) visit(p);
      else out[path.relative(root, p)] = fs.readFileSync(p).toString('base64');
    }
  };
  visit(root);
  return out;
}

test('pull text shows the counts and the note', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { draft: 50, in_review: 5, approved: 1, untranslated: 2 } };
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.exitCode, 0);
  assert.equal(
    result.stdout,
    `de: written=1 reported_removed=0 not_ready=0 awaiting_approval=55 untranslated=2\n${NOTE_55}`,
  );
  assert.equal(result.stderr, '');
});

test('pull json carries the counts', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { draft: 50, in_review: 5, approved: 1, untranslated: 2 } };
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.json().de.awaiting_approval, 55);
  assert.equal(result.json().de.untranslated, 2);
  assert.equal(result.stderr, '');
});

test('the note appears only when something awaits approval', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { approved: 1 } };
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.stdout, 'de: written=1 reported_removed=0 not_ready=0 awaiting_approval=0 untranslated=0\n');
});

test('the note lists only locales with waiting strings, in config order, from one summary call', async (t) => {
  const { fake, run } = await scene(t);
  for (const lang of ['sl', 'de', 'fr']) seed(fake, lang);
  fake.state.summaryCounts = { fr: { draft: 4 }, de: { draft: 0 }, sl: { draft: 1, in_review: 2 } };
  const result = await run(['pull', '--locale', 'sl', '--locale', 'de', '--locale', 'fr']);
  const lines = result.stdout.trimEnd().split('\n');
  assert.equal(
    lines.at(-1),
    'note: 7 string(s) are translated but not approved yet (sl 3, fr 4). Approve them in Taia; a plain pull writes only approved strings.',
  );
  assert.equal(lines.length, 4);
  assert.equal(summaryRequests(fake).length, 1);
});

test('unchanged locales still show the counts', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { draft: 3, approved: 1 } };
  await run(['pull', '--locale', 'de']);
  const result = await run(['pull', '--locale', 'de']);
  assert.equal(result.stdout.split('\n')[0], 'de: unchanged awaiting_approval=3 untranslated=0');
});

test('locale_map and case-insensitive matching', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake, 'de-DE');
  fake.state.summaryCounts = { 'de-de': { draft: 55, approved: 1 } };
  const cwd = cwdWithToml(t, '[locale_map]\nde = "de-DE"\n');
  const result = await run(['pull', '--locale', 'de', '--json'], {}, { cwd });
  assert.equal(result.exitCode, 0);
  assert.equal(result.json().de.awaiting_approval, 55);
});

test('a language with no summary entry has unknown counts', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { fr: { draft: 9 } };
  const text = await run(['pull', '--locale', 'de']);
  const json = await run(['pull', '--locale', 'de', '--full', '--json']);
  assert.equal(text.stdout, 'de: written=1 reported_removed=0 not_ready=0\n');
  assert.equal(text.stderr, '');
  assert.equal(json.json().de.awaiting_approval, null);
  assert.equal(json.json().de.untranslated, null);
});

test('--dry-run still reports counts and writes nothing', async (t) => {
  const { fake, repo, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { draft: 55 } };
  const before = fs.existsSync(path.join(repo, 'i18n', 'de'));
  const result = await run(['pull', '--locale', 'de', '--dry-run']);
  assert.ok(result.stdout.includes('awaiting_approval=55'));
  assert.ok(result.stdout.endsWith(NOTE_55));
  assert.equal(fs.existsSync(path.join(repo, 'i18n', 'de')), before);
  assert.ok(!fs.existsSync(path.join(repo, '.taia-strings')));
});

test('a failing summary changes neither files nor exit code', async (t) => {
  const { fake, repo, run, root } = await scene(t);
  seed(fake);
  const twin = path.join(root, 'twin');
  fs.cpSync(repo, twin, { recursive: true });
  const good = await run(['pull', '--locale', 'de']);
  fake.state.summaryMode = 500;
  const bad = await run(['pull', '--locale', 'de'], { TAIA_STRINGS_DIR: twin });
  assert.equal(bad.exitCode, good.exitCode);
  assert.equal(bad.exitCode, 0);
  assert.equal(bad.stdout, 'de: written=1 reported_removed=0 not_ready=0\n');
  assert.equal(bad.stderr, 'note: could not read approval counts from Taia (HTTP 500)\n');
  assert.deepEqual(walk(repo), walk(twin));
});

test('summary failures give nulls and no stderr in json mode', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  for (const [mode, reason] of [[500, 'HTTP 500'], [404, 'HTTP 404'], ['bad_shape', 'unexpected response shape']]) {
    fake.state.summaryMode = mode;
    const json = await run(['pull', '--locale', 'de', '--full', '--json']);
    const text = await run(['pull', '--locale', 'de', '--full']);
    assert.equal(json.json().de.awaiting_approval, null);
    assert.equal(json.json().de.untranslated, null);
    assert.equal(json.stderr, '');
    assert.equal(json.exitCode, 0);
    assert.equal(text.exitCode, 0);
    assert.equal(text.stderr, `note: could not read approval counts from Taia (${reason})\n`);
    assert.ok(!text.stdout.includes('awaiting_approval'));
  }
});

test('nothing worked: exit 2 and no summary call', async (t) => {
  const { fake, run } = await scene(t);
  const result = await run(['pull', '--locale', 'sl', '--json']);
  assert.equal(result.exitCode, 2);
  assert.ok('error' in result.json().sl);
  assert.equal(summaryRequests(fake).length, 0);
});

test('a failed locale still exits 2 and the good one gets counts', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake, 'de');
  fake.state.summaryCounts = { de: { draft: 2 } };
  const result = await run(['pull', '--locale', 'sl', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 2);
  assert.ok(!('awaiting_approval' in result.json().sl));
  assert.equal(result.json().de.awaiting_approval, 2);
  assert.equal(summaryRequests(fake).length, 1);
});

test('status with a key shows counts', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { draft: 50, in_review: 5, untranslated: 2 } };
  const text = await run(['status', '--locale', 'de']);
  const json = await run(['status', '--locale', 'de', '--json']);
  assert.equal(text.stdout, `project ${PROJECT_ID}\n  de (de): full export, awaiting approval 55, untranslated 2\n${NOTE_55}`);
  const row = json.json().locales[0];
  assert.deepEqual([row.awaiting_approval, row.untranslated], [55, 2]);
  assert.deepEqual(Object.keys(row), ['locale', 'language', 'cursor', 'next_pull', 'awaiting_approval', 'untranslated']);
});

test('status summary failure gives nulls, a note and the same exit code', async (t) => {
  const { fake, run } = await scene(t);
  fake.state.summaryMode = 404;
  const text = await run(['status', '--locale', 'sl']);
  const json = await run(['status', '--locale', 'sl', '--json']);
  assert.equal(text.exitCode, 0);
  assert.equal(json.exitCode, 0);
  assert.equal(text.stdout, `project ${PROJECT_ID}\n  sl (sl): full export\n`);
  assert.equal(text.stderr, 'note: could not read approval counts from Taia (HTTP 404)\n');
  const row = json.json().locales[0];
  assert.deepEqual([row.awaiting_approval, row.untranslated], [null, null]);
  assert.equal(json.stderr, '');
});

test('status without an API key makes no request', async (t) => {
  // Config resolution requires a key today; this pins the command's own behaviour for a
  // config that has none: nulls, and no request reaches the server.
  const { fake, repo } = await scene(t);
  let out = '';
  const restore = setSinks((s) => { out += s; }, () => {});
  try {
    const code = await statusRun(
      { locale: null, json: true },
      { apiKey: '', projectId: PROJECT_ID, baseUrl: fake.baseUrl, dir: repo, sourceLocale: 'en', locales: ['sl'], localeMap: new Map() },
    );
    assert.equal(code, 0);
  } finally {
    restore();
  }
  const row = JSON.parse(out).locales[0];
  assert.deepEqual([row.awaiting_approval, row.untranslated], [null, null]);
  assert.equal(fake.requestLog.length, 0);
});

// -- malformed summary entries, odd keys, odd locale_map values --------------------

const GOOD = { untranslated: 0, draft: 3, in_review: 0, approved: 1 };
const { in_review: _dropped, ...MISSING_KEY } = GOOD;
const BAD_ENTRIES = {
  'string-count': { ...GOOD, draft: '5' },
  'bool-count': { ...GOOD, draft: true },
  'float-count': { ...GOOD, draft: new Raw('5.0', 'float', true) },
  'negative-count': { ...GOOD, draft: -1 },
  'missing-key': MISSING_KEY,
};

test('malformed counts are unknown, not guessed', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  for (const [label, bad] of Object.entries(BAD_ENTRIES)) {
    fake.state.summaryRawLanguages = [{ language: 'de', ...bad }];
    const text = await run(['pull', '--locale', 'de', '--full']);
    const json = await run(['pull', '--locale', 'de', '--full', '--json']);
    assert.equal(text.stdout, 'de: written=1 reported_removed=0 not_ready=0\n', label);
    assert.equal(text.stderr, '', label);
    assert.equal(json.json().de.awaiting_approval, null, label);
    assert.equal(json.json().de.untranslated, null, label);
  }
});

test('non-object entries and non-string languages are skipped', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryRawLanguages = ['de', 5, null, { language: 5, ...GOOD }, { language: null, ...GOOD }, { language: 'de', ...GOOD }];
  const result = await run(['pull', '--locale', 'de', '--json']);
  assert.equal(result.exitCode, 0);
  assert.equal(result.json().de.awaiting_approval, 3);
  fake.state.summaryRawLanguages = ['de', 5, null, { language: 5, ...GOOD }];
  const none = await run(['pull', '--locale', 'de', '--full', '--json']);
  assert.equal(none.exitCode, 0);
  assert.equal(none.json().de.awaiting_approval, null);
});

test('a non-string locale_map value does not break the counts', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake, '5');
  fake.state.summaryCounts = { 5: { draft: 4 } };
  const cwd = cwdWithToml(t, '[locale_map]\nde = 5\n');
  const result = await run(['pull', '--locale', 'de', '--json'], {}, { cwd });
  assert.equal(result.exitCode, 0);
  assert.equal(result.json().de.awaiting_approval, 4);
});

test('a key with surrounding whitespace is trimmed and works', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  fake.state.summaryCounts = { de: { draft: 2 } };
  for (const padded of ['test-api-key\n', 'test-api-key\r\n', ' \ttest-api-key \n']) {
    for (const argv of [['status', '--locale', 'de'], ['pull', '--locale', 'de', '--full']]) {
      const result = await run(argv, { TAIA_API_KEY: padded });
      assert.equal(result.exitCode, 0, padded + result.stderr);
      assert.ok(result.stdout.includes('awaiting'));
      assert.ok(!(result.stdout + result.stderr).includes('test-api-key'));
    }
  }
  assert.ok(fake.requestLog.length > 0);
});

test('a key that is only whitespace is missing', async (t) => {
  const { run } = await scene(t);
  const result = await run(['status', '--locale', 'de'], { TAIA_API_KEY: ' \n' });
  assert.equal(result.exitCode, 1);
  assert.ok(result.stderr.includes('Missing API key'));
});

test('an API key with an interior line break is refused and never printed', async (t) => {
  const { fake, run } = await scene(t);
  seed(fake);
  const env = { TAIA_API_KEY: 'tk_live_A\nB' };
  for (const argv of [['status', '--locale', 'de'], ['pull', '--locale', 'de'], ['status', '--locale', 'de', '--json']]) {
    const result = await run(argv, env);
    const out = result.stdout + result.stderr;
    assert.ok(!out.includes('tk_live'), argv.join(' '));
    // JSON mode prints no note, only nulls
    if (!argv.includes('--json')) assert.ok(out.includes('cannot be sent in a header'), argv.join(' '));
  }
  assert.equal(fake.requestLog.length, 0);
});
