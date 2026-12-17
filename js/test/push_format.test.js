// `push` sends each key's file format (#937, port of tests/test_push_format.py). The server
// lets a single-number plural form drop its count only for some non-PO formats, so every
// key carries `format`, `po` included: a PO push that sent nothing would leave another
// format's marker on a key with the same name.

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { PROJECT_ID, assert, en, scene, tmpDir } from './helpers.js';

const pushedSegments = (fake) =>
  fake.requestLog.filter(([m, p]) => m === 'POST' && p.endsWith('/segments/batch')).flatMap((r) => r[2].get('segments'));

function assertEveryKeyCarries(fake, format) {
  const segments = pushedSegments(fake);
  assert.ok(segments.length > 0, 'nothing was pushed');
  assert.deepEqual([...new Set(segments.map((s) => s.get('format')))], [format]);
}

test('a docusaurus-code-json push sends its format on every key', async (t) => {
  const { fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  const r = await run(['push', '--json']);
  assert.equal(r.exitCode, 0, r.stderr);
  assertEveryKeyCarries(fake, 'docusaurus-code-json');
});

test('a PO push sends format "po" on every key', async (t) => {
  const { fake, run } = await scene(t);
  const dir = tmpDir(t);
  fs.writeFileSync(path.join(dir, 'en.po'), 'msgid ""\nmsgstr ""\n\nmsgid "Open"\nmsgstr ""\n\nmsgid "Save"\nmsgstr ""\n');
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'po', '--json'], { TAIA_STRINGS_DIR: dir });
  assert.equal(r.exitCode, 0, r.stderr);
  assertEveryKeyCarries(fake, 'po');
});

test('an Android push sends format "android" on every key', async (t) => {
  const { fake, run } = await scene(t);
  const dir = tmpDir(t);
  const values = path.join(dir, 'app', 'src', 'main', 'res', 'values');
  fs.mkdirSync(values, { recursive: true });
  fs.writeFileSync(
    path.join(values, 'strings.xml'),
    '<resources>\n  <string name="open">Open</string>\n  <string name="save">Save</string>\n</resources>\n',
  );
  fake.addJob(PROJECT_ID, 'de');
  const r = await run(['push', '--format', 'android', '--json'], { TAIA_STRINGS_DIR: dir });
  assert.equal(r.exitCode, 0, r.stderr);
  assertEveryKeyCarries(fake, 'android');
});

test('a docusaurus plural re-sent as a plain string keeps its format', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fs.writeFileSync(en(repo), JSON.stringify({ 'files.count.plurals': { message: 'One file|{count} files' } }));
  // The server holds this key as a single string, so it skips the plural item.
  fake.before.push = (body) => {
    if (body.get('segments').some((s) => s.get('forms'))) {
      return [200, { created: 0, updated: 0, skipped: [{ key: 'files.count.plurals', reason: 'this key is singular' }], translation_version: 1 }];
    }
    return undefined;
  };
  const r = await run(['push', '--json']);
  assert.equal(r.exitCode, 0, r.stderr);
  const segments = pushedSegments(fake);
  assert.equal(segments.length, 2);
  assert.ok(!segments[1].get('forms'), 'the second request is the plain re-send');
  assertEveryKeyCarries(fake, 'docusaurus-code-json');
});
