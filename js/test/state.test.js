// StateStore: the version-2, locale-keyed state schema (port of tests/test_state.py), plus
// the on-disk bytes, which must equal what the Python CLI writes.

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { StateStore } from '../src/state.js';
import { setSinks } from '../src/io.js';
import { PROJECT_ID, assert, readJson, tmpDir } from './helpers.js';

function captured(fn) {
  let err = '';
  const restore = setSinks(() => {}, (s) => {
    err += s;
  });
  try {
    fn();
  } finally {
    restore();
  }
  return err;
}

const stateFile = (root) => path.join(root, '.taia-strings', 'state.json');
function plant(root, text) {
  fs.mkdirSync(path.join(root, '.taia-strings'), { recursive: true });
  fs.writeFileSync(stateFile(root), typeof text === 'string' ? text : JSON.stringify(text));
}

test('a cursor round-trips through save and reload', (t) => {
  const root = tmpDir(t);
  const store = new StateStore(root);
  store.setCursor(PROJECT_ID, 'sl', 42);
  store.save();
  assert.equal(new StateStore(root).getCursor(PROJECT_ID, 'sl'), 42);
});

test('an unknown locale cursor is null', (t) => {
  assert.equal(new StateStore(tmpDir(t)).getCursor(PROJECT_ID, 'sl'), null);
});

test('the saved file is schema version 2, keyed by project then locale', (t) => {
  const root = tmpDir(t);
  const store = new StateStore(root);
  store.setCursor(PROJECT_ID, 'sl', 7);
  store.save();
  const raw = readJson(stateFile(root));
  assert.equal(raw.version, 2);
  assert.equal(raw.projects[PROJECT_ID].sl.cursor, 7);
});

test('the saved bytes: indent 2, sorted keys, trailing newline', (t) => {
  const root = tmpDir(t);
  const store = new StateStore(root);
  store.setCursor('zeta', 'sl', 7);
  store.setCursor('10', 'pt-BR', 3);
  store.setCursor('10', 'de', 1);
  store.setCursor('2', 'de', 9);
  store.save();
  assert.equal(
    fs.readFileSync(stateFile(root), 'utf-8'),
    '{\n  "projects": {\n    "10": {\n      "de": {\n        "cursor": 1\n      },\n      "pt-BR": {\n        "cursor": 3\n      }\n    },\n    "2": {\n      "de": {\n        "cursor": 9\n      }\n    },\n    "zeta": {\n      "sl": {\n        "cursor": 7\n      }\n    }\n  },\n  "version": 2\n}\n',
  );
  assert.deepEqual(fs.readdirSync(path.join(root, '.taia-strings')), ['state.json']);
});

test('two locales are independent even with the same project', (t) => {
  const root = tmpDir(t);
  const store = new StateStore(root);
  store.setCursor(PROJECT_ID, 'pt-BR', 10);
  store.save();
  const reloaded = new StateStore(root);
  assert.equal(reloaded.getCursor(PROJECT_ID, 'pt-PT'), null);
  assert.equal(reloaded.getCursor(PROJECT_ID, 'pt-BR'), 10);
});

test('a version 1 file is discarded with a warning', (t) => {
  const root = tmpDir(t);
  plant(root, { version: 1, cursors: { [PROJECT_ID]: { sl: 999 } } });
  let store;
  const err = captured(() => {
    store = new StateStore(root);
  });
  assert.equal(store.getCursor(PROJECT_ID, 'sl'), null);
  assert.equal(err, `warning: ${stateFile(root)} is version 1, not 2; discarding it (the next pull will be a full download)\n`);
});

test('an unrecognised version is discarded with a warning', (t) => {
  const root = tmpDir(t);
  plant(root, { version: 99, projects: {} });
  const err = captured(() => new StateStore(root));
  assert.ok(err.toLowerCase().includes('warning'));
});

test('a missing version is reported as None, as Python does', (t) => {
  const root = tmpDir(t);
  plant(root, { projects: {} });
  assert.ok(captured(() => new StateStore(root)).includes('is version None, not 2'));
});

test('corrupt JSON is discarded with a warning', (t) => {
  const root = tmpDir(t);
  plant(root, '{not valid json');
  let store;
  const err = captured(() => {
    store = new StateStore(root);
  });
  assert.equal(store.getCursor(PROJECT_ID, 'sl'), null);
  assert.equal(err, `warning: could not read ${stateFile(root)}, starting with no state (the next pull will be a full download)\n`);
});

test('a non-integer cursor is discarded with a warning, the others are kept', (t) => {
  const root = tmpDir(t);
  plant(root, { version: 2, projects: { [PROJECT_ID]: { sl: { cursor: 'abc' }, de: { cursor: 5 } } } });
  let store;
  const err = captured(() => {
    store = new StateStore(root);
  });
  assert.equal(store.getCursor(PROJECT_ID, 'sl'), null);
  assert.equal(store.getCursor(PROJECT_ID, 'de'), 5);
  assert.equal(err, `warning: ${stateFile(root)}: cursor for project 'proj-1' locale 'sl' is not a number ('abc'); discarding it\n`);
});

for (const bad of ['true', '1.5', '2.0', '[1]', '{"n": 1}']) {
  test(`other non-integer cursor shapes are also discarded: ${bad}`, (t) => {
    const root = tmpDir(t);
    plant(root, `{"version": 2, "projects": {"${PROJECT_ID}": {"sl": {"cursor": ${bad}}}}}`);
    let store;
    captured(() => {
      store = new StateStore(root);
    });
    assert.equal(store.getCursor(PROJECT_ID, 'sl'), null);
  });
}

test('a version written as 2.0 is accepted, as Python accepts it', (t) => {
  const root = tmpDir(t);
  plant(root, `{"version": 2.0, "projects": {"${PROJECT_ID}": {"sl": {"cursor": 4}}}}`);
  assert.equal(new StateStore(root).getCursor(PROJECT_ID, 'sl'), 4);
});

test('a project id that looks like an integer keeps the sorted order Python writes', (t) => {
  const root = tmpDir(t);
  const store = new StateStore(root);
  store.setCursor('7', 'sl', 1);
  store.setCursor('abc', 'sl', 1);
  store.setCursor('1', 'sl', 1);
  store.save();
  assert.deepEqual(Object.keys(readJson(stateFile(root)).projects), ['1', '7', 'abc']);
  const text = fs.readFileSync(stateFile(root), 'utf-8');
  assert.ok(text.indexOf('"1"') < text.indexOf('"7"') && text.indexOf('"7"') < text.indexOf('"abc"'));
});
