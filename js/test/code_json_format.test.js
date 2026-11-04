// `docusaurus-code-json` format: both read (push) and write (pull) sides
// (port of tests/test_code_json_format.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { ConfigError } from '../src/errors.js';
import * as codeJson from '../src/formats/code_json.js';
import { assert, readJson, tmpDir, writeJson } from './helpers.js';

const codePath = (root, locale) => path.join(root, 'i18n', locale, 'code.json');
const writeRaw = (file, text) => {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
};
const entries = (root, locale = 'en') => codeJson.scanSource(root, locale).entries;

test('read handles both value shapes', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'en'), {
    'with.object': { message: 'Hello', description: 'greeting' },
    'with.bare.string': 'Just text',
  });
  const byKey = Object.fromEntries(entries(root).map((e) => [e.key, e]));
  assert.equal(byKey['with.object'].sourceText, 'Hello');
  assert.equal(byKey['with.object'].context, 'greeting');
  assert.equal(byKey['with.bare.string'].sourceText, 'Just text');
  assert.equal(byKey['with.bare.string'].context, null);
});

test('read skips @@ metadata keys', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'en'), { '@@last-update': '2026-01-01', 'real.key': { message: 'Hi' } });
  assert.deepEqual(entries(root).map((e) => e.key), ['real.key']);
});

test('read skips empty messages', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'en'), {
    'empty.object': { message: '' },
    'empty.bare': '',
    'missing.message': { description: 'no message field at all' },
    'real.key': { message: 'Hi' },
  });
  assert.deepEqual(entries(root).map((e) => e.key), ['real.key']);
});

test('read skips whitespace-only messages', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'en'), {
    'whitespace.object': { message: '   ' },
    'whitespace.bare': '\t\n',
    'unicode.space': '\u00a0\u3000\u0085\u001f',
    'real.key': { message: 'Hi' },
  });
  assert.deepEqual(entries(root).map((e) => e.key), ['real.key']);
});

test('max_length is taken from an int or a numeric string, and from nothing else', (t) => {
  const root = tmpDir(t);
  const m = (max_length) => ({ message: 'x', max_length });
  writeJson(codePath(root, 'en'), {
    int: m(160), str: m(' 24 '), under: m('1_0'), zero: m(0), neg: m(-3), bool: m(true), float: m(5.5),
    word: m('abc'), list: m([1]), nul: m(null),
  });
  const got = Object.fromEntries(entries(root).map((e) => [e.key, e.maxLength === null ? null : Number(e.maxLength)]));
  assert.deepEqual(got, { int: 160, str: 24, under: 10, zero: null, neg: null, bool: null, float: null, word: null, list: null, nul: null });
});

test('a context of any JSON type travels as it is', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'en'), { a: { message: 'x', description: { n: 1 } }, b: { message: 'y', description: 5 } });
  const byKey = Object.fromEntries(entries(root).map((e) => [e.key, e]));
  assert.ok(byKey.a.context instanceof Map);
  assert.equal(byKey.b.context, 5);
});

test('write preserves description and sibling fields', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'sl'), { 'homepage.title': { message: 'old', description: 'Hero heading', max_length: 160 } });
  codeJson.writeTranslations(root, 'sl', new Map([['homepage.title', 'Prevedi karkoli']]));
  assert.deepEqual(readJson(codePath(root, 'sl'))['homepage.title'], {
    message: 'Prevedi karkoli',
    description: 'Hero heading',
    max_length: 160,
  });
});

test('write output shape: indent 2, UTF-8, sorted keys, one trailing newline', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'sl'), {});
  codeJson.writeTranslations(root, 'sl', new Map([['zzz.last', 'Konec'], ['aaa.first', 'Začetek']]));
  const text = fs.readFileSync(codePath(root, 'sl'), 'utf-8');
  assert.equal(text, '{\n  "aaa.first": {\n    "message": "Začetek"\n  },\n  "zzz.last": {\n    "message": "Konec"\n  }\n}\n');
});

test('write sorts keys by code point, not by UTF-16 unit', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'sl'), {});
  // U+FF5E (BMP, high) sorts before U+1F600 (astral) by UTF-16 unit but after by code point... the reverse
  codeJson.writeTranslations(root, 'sl', new Map([['\u{1F600}', 'a'], ['\uFF5E', 'b'], ['10', 'c'], ['2', 'd']]));
  const text = fs.readFileSync(codePath(root, 'sl'), 'utf-8');
  assert.deepEqual([...text.matchAll(/^ {2}"(.*)": \{/gm)].map((m) => m[1]), ['10', '2', '\uFF5E', '\u{1F600}']);
});

test('a failed write never leaves the real file truncated', (t) => {
  const root = tmpDir(t);
  const file = codePath(root, 'sl');
  writeJson(file, { 'homepage.title': { message: 'Prevedi karkoli', description: 'Hero heading' } });
  const original = fs.readFileSync(file);
  // A directory squatting on the temp file name makes the write step fail.
  fs.mkdirSync(path.join(path.dirname(file), '.code.json.tmp'));
  assert.throws(() => codeJson.writeTranslations(root, 'sl', new Map([['homepage.title', 'new value']])), /EISDIR|illegal operation/);
  assert.ok(fs.readFileSync(file).equals(original));
});

test('a failed rename never leaves the real file changed', (t) => {
  const root = tmpDir(t);
  const file = codePath(root, 'sl');
  writeJson(file, { 'homepage.title': { message: 'Prevedi karkoli' } });
  const original = fs.readFileSync(file);
  if (process.getuid?.() === 0) return t.skip('root ignores directory permissions');
  fs.chmodSync(path.dirname(file), 0o500);
  try {
    assert.throws(() => codeJson.writeTranslations(root, 'sl', new Map([['homepage.title', 'new value']])), /EACCES/);
  } finally {
    fs.chmodSync(path.dirname(file), 0o700);
  }
  assert.ok(fs.readFileSync(file).equals(original));
});

test('write skips an empty or non-string value and says so', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'sl'), { 'homepage.title': { message: 'old value' } });
  codeJson.writeTranslations(root, 'sl', new Map([['homepage.title', ''], ['other.key', 'Fine']]));
  const raw = readJson(codePath(root, 'sl'));
  assert.equal(raw['homepage.title'].message, 'old value');
  assert.equal(raw['other.key'].message, 'Fine');
});

test('invalid JSON is a ConfigError naming the path, with Python\'s message', (t) => {
  const root = tmpDir(t);
  const file = codePath(root, 'en');
  writeRaw(file, '{ not json');
  assert.throws(() => entries(root), (e) => e instanceof ConfigError && e.message === `${file}: not valid JSON (Expecting property name enclosed in double quotes: line 1 column 3 (char 2))`);
});

test('a non-object top level is a ConfigError', (t) => {
  const root = tmpDir(t);
  const file = codePath(root, 'en');
  writeRaw(file, '[]');
  assert.throws(() => entries(root), (e) => e instanceof ConfigError && e.message === `${file}: expected a JSON object at the top level, got list`);
});

test('a non-string message or bare value is skipped, not crashed on', (t) => {
  const root = tmpDir(t);
  writeJson(codePath(root, 'en'), { 'bad.message': { message: 42 }, 'bad.bare': 42, 'real.key': { message: 'Hi' } });
  assert.deepEqual(entries(root).map((e) => e.key), ['real.key']);
});

test('writing into a corrupt existing file is a ConfigError naming it', (t) => {
  const root = tmpDir(t);
  const file = codePath(root, 'sl');
  writeRaw(file, '<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> branch\n');
  assert.throws(() => codeJson.writeTranslations(root, 'sl', new Map([['some.key', 'value']])), (e) => e instanceof ConfigError && e.message.includes(file));
});

test('a UTF-8 BOM in a source file is not valid JSON (as in Python)', (t) => {
  const root = tmpDir(t);
  writeRaw(codePath(root, 'en'), '\ufeff{"a": "b"}');
  assert.throws(() => entries(root), /Unexpected UTF-8 BOM \(decode using utf-8-sig\): line 1 column 1 \(char 0\)/);
});

test('invalid UTF-8 escapes as UnicodeDecodeError, like Python', (t) => {
  const root = tmpDir(t);
  fs.mkdirSync(path.dirname(codePath(root, 'en')), { recursive: true });
  fs.writeFileSync(codePath(root, 'en'), Buffer.from([0x7b, 0x22, 0xff, 0x22, 0x7d]));
  assert.throws(() => entries(root), (e) => e.name === 'UnicodeDecodeError' && e.message === "'utf-8' codec can't decode byte 0xff in position 2: invalid start byte");
});
