// TaiaClient._request: the timeout, the headers, and every failure shape turned into an
// ApiError instead of a bare exception (port of tests/test_api_client.py, over real HTTP).

import http from 'node:http';
import test from 'node:test';

import { DEFAULT_TIMEOUT, TaiaClient, TRANSLATE_TIMEOUT, VERSION, urlencode } from '../src/api.js';
import { ApiError } from '../src/errors.js';
import { assert } from './helpers.js';

/** A server that answers every request with `handler(req, res, body)`. */
async function stub(t, handler) {
  const seen = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      const body = Buffer.concat(chunks).toString('utf-8');
      seen.push({ method: req.method, url: req.url, headers: req.headers, body });
      handler(req, res, body);
    });
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  return { url: `http://127.0.0.1:${server.address().port}`, seen };
}

const reply = (status, body, headers = {}) => (req, res) => {
  res.writeHead(status, { 'Content-Type': 'application/json', ...headers });
  res.end(body);
};

test('the default timeout is 60 seconds, translate allows 290', () => {
  assert.equal(DEFAULT_TIMEOUT, 60.0);
  assert.equal(TRANSLATE_TIMEOUT, 290.0);
  assert.equal(new TaiaClient('http://x', 'k').timeout, 60.0);
  assert.equal(new TaiaClient('http://x', 'k', 5).timeout, 5);
});

test('the request carries the Python CLI headers plus an implementation marker', async (t) => {
  const { url, seen } = await stub(t, reply(200, '{}'));
  await new TaiaClient(url, 'secret-key').exportTranslations('proj', 'sl');
  const h = seen[0].headers;
  assert.equal(h.authorization, 'Api-Key secret-key');
  assert.equal(h['content-type'], 'application/json');
  assert.equal(h['user-agent'], `taia-strings/${VERSION} (js)`);
  assert.equal(h.connection, 'close');
});

test('every endpoint, query string and body matches the Python client', async (t) => {
  const { url, seen } = await stub(t, reply(200, '{"ok": true}'));
  const client = new TaiaClient(`${url}///`, 'k');
  await client.pushBatch('p1', [{ key: 'a', source_text: 'é' }]);
  await client.listKeys('p1');
  await client.listKeys('p1', 'all');
  await client.archiveKeys('p1', ['a', 'b']);
  await client.exportTranslations('p1', 'pt-BR');
  await client.exportTranslations('p1', 'sl', 'approved', 12);
  await client.exportTranslations('p1', 'x y&z', 'all', 0);
  assert.deepEqual(
    seen.map((s) => [s.method, s.url, s.body]),
    [
      ['POST', '/api/v1/strings/p1/segments/batch', '{"segments": [{"key": "a", "source_text": "\\u00e9"}]}'],
      ['GET', '/api/v1/strings/p1/keys?state=active', ''],
      ['GET', '/api/v1/strings/p1/keys?state=all', ''],
      ['POST', '/api/v1/strings/p1/keys/archive', '{"keys": ["a", "b"], "reason": "removed_from_source"}'],
      ['GET', '/api/v1/strings/p1/export?language=pt-BR', ''],
      ['GET', '/api/v1/strings/p1/export?language=sl&status=approved&since_version=12', ''],
      ['GET', '/api/v1/strings/p1/export?language=x+y%26z&status=all&since_version=0', ''],
    ],
  );
});

test('urlencode follows urllib quote_plus', () => {
  assert.equal(urlencode([['a', 'x y'], ['b', "!'()*~-._é/"]]), 'a=x+y&b=%21%27%28%29%2A~-._%C3%A9%2F');
});

test('a timeout is an ApiError that says so', async (t) => {
  const { url } = await stub(t, () => {}); // never answers
  const err = await new TaiaClient(url, 'k', 0.1).exportTranslations('p', 'sl').catch((e) => e);
  assert.ok(err instanceof ApiError);
  assert.equal(err.message, 'GET /api/v1/strings/p/export?language=sl timed out after 0.1s');
  const whole = await new TaiaClient(url, 'k', 1).exportTranslations('p', 'sl').catch((e) => e);
  assert.equal(whole.message, 'GET /api/v1/strings/p/export?language=sl timed out after 1.0s');
});

test('a connection dropped mid-response is an ApiError', async (t) => {
  const { url } = await stub(t, (req, res) => {
    res.writeHead(200, { 'Content-Length': '100' });
    res.write('{"a"');
    setTimeout(() => res.destroy(), 20);
  });
  const err = await new TaiaClient(url, 'k').exportTranslations('p', 'sl').catch((e) => e);
  assert.ok(err instanceof ApiError);
  assert.equal(err.message, 'GET /api/v1/strings/p/export?language=sl failed: connection dropped mid-response');
});

test('a non-JSON 200 is an ApiError with the decoder message', async (t) => {
  const { url } = await stub(t, reply(200, '<html>Service Unavailable</html>'));
  const err = await new TaiaClient(url, 'k').exportTranslations('p', 'sl').catch((e) => e);
  assert.ok(err instanceof ApiError);
  assert.equal(err.message, 'GET /api/v1/strings/p/export?language=sl returned a non-JSON body: Expecting value: line 1 column 1 (char 0)');
  assert.equal(err.status, null);
});

test('an empty 200 body is an empty object', async (t) => {
  const { url } = await stub(t, reply(200, ''));
  const body = await new TaiaClient(url, 'k').exportTranslations('p', 'sl');
  assert.ok(body instanceof Map && body.size === 0);
});

test('an HTTP error carries the server error field, the whole payload and the status', async (t) => {
  const { url } = await stub(t, reply(402, '{"error": "Insufficient credits", "failed": {"de": "x"}}'));
  const err = await new TaiaClient(url, 'k').exportTranslations('p', 'sl').catch((e) => e);
  assert.equal(err.message, 'GET /api/v1/strings/p/export?language=sl failed (402): Insufficient credits');
  assert.equal(err.status, 402);
  assert.equal(err.exitCode, 2);
  assert.deepEqual([...err.payload.keys()], ['error', 'failed']);
});

test('an HTTP error without an error field shows the body; a non-object shows the body too', async (t) => {
  let n = 0;
  const bodies = ['{"detail": "nope"}', '["a"]', 'plain text', ''];
  const { url } = await stub(t, (req, res) => {
    res.writeHead(502, { 'Content-Type': 'text/plain' });
    res.end(bodies[n++]);
  });
  const c = new TaiaClient(url, 'k');
  const msgs = [];
  for (let i = 0; i < bodies.length; i++) msgs.push((await c.listKeys('p').catch((e) => e)).message);
  const head = 'GET /api/v1/strings/p/keys?state=active failed (502): ';
  // JSON object without "error": the body text. Any other JSON: the body text. Not JSON or empty: the reason phrase.
  assert.deepEqual(msgs, [`${head}{"detail": "nope"}`, `${head}["a"]`, `${head}Bad Gateway`, `${head}Bad Gateway`]);
});

test('a non-string error field is shown as Python str() would', async (t) => {
  const { url } = await stub(t, reply(400, '{"error": {"a": [1, null, true]}}'));
  const err = await new TaiaClient(url, 'k').listKeys('p').catch((e) => e);
  assert.equal(err.message, "GET /api/v1/strings/p/keys?state=active failed (400): {'a': [1, None, True]}");
});

test('a refused connection reads like the Python one', async (t) => {
  const { url } = await stub(t, reply(200, '{}'));
  const server = http.createServer().listen(0, '127.0.0.1');
  await new Promise((resolve) => server.once('listening', resolve));
  const dead = `http://127.0.0.1:${server.address().port}`;
  await new Promise((resolve) => server.close(resolve));
  assert.ok(url);
  const err = await new TaiaClient(dead, 'k').listKeys('p').catch((e) => e);
  assert.ok(err instanceof ApiError);
  assert.equal(err.message, 'GET /api/v1/strings/p/keys?state=active failed: [Errno 111] Connection refused');
});

test('a body that is not UTF-8 is not an ApiError (Python: exit 4)', async (t) => {
  const { url } = await stub(t, (req, res) => {
    res.writeHead(200);
    res.end(Buffer.from([0x7b, 0xff, 0x7d]));
  });
  const err = await new TaiaClient(url, 'k').listKeys('p').catch((e) => e);
  assert.ok(!(err instanceof ApiError));
  assert.equal(err.name, 'UnicodeDecodeError');
});
