// The JSON layer: reads and writes JSON the way Python's json module does. The expected
// strings below were produced by CPython 3.12 (tests/test_cross_impl.py re-checks a larger
// corpus against the live interpreter).

import test from 'node:test';

import { dumps, loads } from '../src/pyjson.js';
import { assert } from './helpers.js';

const errorOf = (text) => {
  try {
    loads(text);
  } catch (e) {
    return e.message;
  }
  return null;
};

test('error messages and positions match json.JSONDecodeError', () => {
  const cases = {
    '': 'Expecting value: line 1 column 1 (char 0)',
    '{"a" 1}': "Expecting ':' delimiter: line 1 column 6 (char 5)",
    '[1,]': 'Expecting value: line 1 column 4 (char 3)',
    '{"a":1,}': 'Expecting property name enclosed in double quotes: line 1 column 8 (char 7)',
    '{': 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)',
    '[1 2]': "Expecting ',' delimiter: line 1 column 4 (char 3)",
    '"abc': 'Unterminated string starting at: line 1 column 1 (char 0)',
    '"\\x"': 'Invalid \\escape: line 1 column 2 (char 1)',
    '"\\u12g4"': 'Invalid \\uXXXX escape: line 1 column 3 (char 2)',
    '"a\nb"': 'Invalid control character at: line 1 column 3 (char 2)',
    '[1] x': 'Extra data: line 1 column 5 (char 4)',
    '01': 'Extra data: line 1 column 2 (char 1)',
    '﻿{}': 'Unexpected UTF-8 BOM (decode using utf-8-sig): line 1 column 1 (char 0)',
    '{\n  "a": 1,\n  "b": ?\n}': 'Expecting value: line 3 column 8 (char 19)',
    '["😀", x]': 'Expecting value: line 1 column 7 (char 6)',
  };
  for (const [text, message] of Object.entries(cases)) assert.equal(errorOf(text), message, JSON.stringify(text));
});

test('dumps: separators, indent, escapes', () => {
  const v = loads('{"b": [1, 2.5, null, true], "a": {"z": "é😀\\n\\u0001\\u007f"}, "e": {}, "l": []}');
  assert.equal(dumps(v), '{"b": [1, 2.5, null, true], "a": {"z": "\\u00e9\\ud83d\\ude00\\n\\u0001\\u007f"}, "e": {}, "l": []}');
  assert.equal(
    dumps(v, { indent: 2, ensureAscii: false }),
    '{\n  "b": [\n    1,\n    2.5,\n    null,\n    true\n  ],\n  "a": {\n    "z": "é😀\\n\\u0001\u007f"\n  },\n  "e": {},\n  "l": []\n}',
  );
  assert.equal(dumps(v, { indent: '\t', sortKeys: true }), '{\n\t"a": {\n\t\t"z": "\\u00e9\\ud83d\\ude00\\n\\u0001\\u007f"\n\t},\n\t"b": [\n\t\t1,\n\t\t2.5,\n\t\tnull,\n\t\ttrue\n\t],\n\t"e": {},\n\t"l": []\n}');
});

test('objects keep insertion order even for integer-like keys, duplicates keep the first position', () => {
  const v = loads('{"b": 1, "2": 2, "1": 3, "b": 4}');
  assert.equal(dumps(v), '{"b": 4, "2": 2, "1": 3}');
  assert.equal(dumps(v, { sortKeys: true }), '{"1": 3, "2": 2, "b": 4}');
});

test('sort_keys orders by code point, not UTF-16 unit', () => {
  assert.equal(dumps(new Map([['\u{1F600}', 1], ['～', 2]]), { sortKeys: true }), '{"\\uff5e": 2, "\\ud83d\\ude00": 1}');
});

test('numbers: native mode, big integers and floats print as Python prints them', () => {
  assert.equal(dumps(loads('[12345678901234567890, 1e5, 1.10, -0, -0.0, 1e400, NaN, 100000000000000000000.0, 0.00001]')), '[12345678901234567890, 100000.0, 1.1, 0, -0.0, Infinity, NaN, 1e+20, 1e-05]');
});

test('numbers: raw mode keeps the file text', () => {
  assert.equal(dumps(loads('[1e400, 1e3, -0, 1.10, NaN, 7]', { numbers: 'raw' })), '[1e400, 1e3, -0, 1.10, NaN, 7]');
});

test('a duplicate key can be turned into an error once the object has parsed', () => {
  const opts = { onDuplicate: (k) => new Error(`dup ${k}`) };
  assert.throws(() => loads('{"a": 1, "b": 2, "a": 3, "b": 4}', opts), /dup a/);
  // a syntax error later in the object wins over the duplicate, as in Python
  assert.throws(() => loads('{"a": 1, "a": 2, !}', opts), /Expecting property name/);
});
