// TaiaClient._request: the timeout, the headers, and every failure shape turned into an
// ApiError instead of a bare exception (port of tests/test_api_client.py, over real HTTP).

import http from 'node:http';
import test from 'node:test';

import { DEFAULT_TIMEOUT, TaiaClient, TRANSLATE_TIMEOUT, VERSION, urlencode } from '../src/api.js';
import { ApiError } from '../src/errors.js';
import { PROJECT_ID, assert, runCli, scene } from './helpers.js';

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

// --- failures before a response, redirects, and the shape of the timeout -----------

test('any failure before a response is an ApiError (exit 2), TLS included', async (t) => {
  const { url } = await stub(t, reply(200, '{}'));
  const tls = await new TaiaClient(url.replace('http:', 'https:'), 'k').listKeys('p').catch((e) => e);
  assert.ok(tls instanceof ApiError, String(tls?.stack));
  assert.match(tls.message, /^GET \/api\/v1\/strings\/p\/keys\?state=active failed: .+/);
  const bad = await new TaiaClient('not a url', 'k').listKeys('p').catch((e) => e);
  assert.ok(bad instanceof ApiError);
  assert.equal(bad.exitCode, 2);
});

test('pull reports a failure before the response per locale and carries on', async (t) => {
  const { fake, env } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  const tlsEnv = { ...env, TAIA_BASE_URL: fake.baseUrl.replace('http:', 'https:') };
  const result = await runCli(['pull', '--locale', 'sl', '--locale', 'de', '--json'], tlsEnv);
  assert.equal(result.exitCode, 2);
  assert.deepEqual(Object.keys(result.json()), ['sl', 'de']);
  assert.match(result.json().sl.error, /^GET \/api\/v1\/strings\/proj-1\/export\?language=sl&status=approved failed: /);
  assert.match(result.json().de.error, /failed: /);
  assert.ok(result.stderr.includes('error: 2 locale(s) failed'));
});

/** A server whose reply depends on the path: /start redirects, /final records and answers. */
async function redirecting(t, status, extra = {}) {
  const hits = [];
  const { url, seen } = await stub(t, (req, res, body) => {
    hits.push(req.url);
    if (req.url.endsWith('/start') || req.url.includes('/keys') || req.url.includes('/segments')) {
      res.writeHead(status, { Location: extra.location ?? '/final', ...(extra.noLocation ? { Location: undefined } : {}) });
      res.end(extra.body ?? '');
    } else {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(`{"final": true, "body": ${JSON.stringify(body)}}`);
    }
  });
  return { url, seen, hits };
}

for (const status of [301, 302, 303, 307, 308]) {
  test(`a GET follows a ${status}`, async (t) => {
    const { url, hits } = await redirecting(t, status);
    const body = await new TaiaClient(url, 'k').listKeys('p');
    assert.equal(body.get('final'), true);
    assert.deepEqual(hits.map((h) => h.split('?')[0]), ['/api/v1/strings/p/keys', '/final']);
  });
}

for (const status of [301, 302, 303]) {
  test(`a POST that gets a ${status} is repeated as a GET without a body or content type`, async (t) => {
    const { url, seen } = await redirecting(t, status);
    const body = await new TaiaClient(url, 'k').pushBatch('p', [{ key: 'a', source_text: 'b' }]);
    assert.equal(body.get('final'), true);
    assert.equal(seen[0].method, 'POST');
    assert.equal(seen[1].method, 'GET');
    assert.equal(seen[1].body, '');
    assert.equal(seen[1].headers['content-type'], undefined);
    assert.equal(seen[1].headers.authorization, 'Api-Key k');
  });
}

for (const [status, phrase] of [[307, 'Temporary Redirect'], [308, 'Permanent Redirect']]) {
  test(`a POST that gets a ${status} is an ApiError, as in urllib`, async (t) => {
    const { url, hits } = await redirecting(t, status);
    const err = await new TaiaClient(url, 'k').pushBatch('p', [{ key: 'a', source_text: 'b' }]).catch((e) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.message, `POST /api/v1/strings/p/segments/batch failed (${status}): ${phrase}`);
    assert.equal(err.status, status);
    assert.equal(hits.length, 1);
  });
}

test('a redirect without a Location, and a 304, are errors with the reason phrase', async (t) => {
  const statuses = [302, 304];
  const { url } = await stub(t, (req, res) => {
    res.writeHead(statuses.shift());
    res.end();
  });
  const c = new TaiaClient(url, 'k');
  const msgs = [];
  for (let i = 0; i < 2; i++) msgs.push((await c.exportTranslations('p', 'sl').catch((e) => e)).message);
  const head = 'GET /api/v1/strings/p/export?language=sl failed';
  assert.deepEqual(msgs, [`${head} (302): Found`, `${head} (304): Not Modified`]);
});

test('a redirect loop on one URL stops on its fifth request (urllib: 4 repeats)', async (t) => {
  const { url, hits } = await redirecting(t, 302, { location: '/api/v1/strings/p/keys?state=active' });
  const err = await new TaiaClient(url, 'k').listKeys('p').catch((e) => e);
  assert.ok(err instanceof ApiError);
  assert.equal(
    err.message,
    'GET /api/v1/strings/p/keys?state=active failed (302): The HTTP server returned a redirect error that would lead to an infinite loop.\nThe last 30x error message was:\nFound',
  );
  assert.equal(hits.length, 5);
});

/** /c/0 .. /c/<n-1>: each redirects to the next, the last answers; the entry point redirects to /c/0. */
async function chain(t, redirects) {
  const hits = [];
  const { url } = await stub(t, (req, res) => {
    hits.push(req.url);
    const m = /^\/c\/(\d+)$/.exec(req.url);
    const k = m ? Number(m[1]) + 1 : 0; // redirects made so far, counting this one
    if (k < redirects) {
      res.writeHead(302, { Location: `/c/${k}` });
      res.end();
    } else {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end('{"final": true}');
    }
  });
  return { url, hits };
}

test('a chain of exactly ten redirects succeeds, the eleventh fails (urllib: max 10)', async (t) => {
  const ten = await chain(t, 10);
  assert.equal((await new TaiaClient(ten.url, 'k').listKeys('p')).get('final'), true);
  assert.equal(ten.hits.length, 11);
  const eleven = await chain(t, 11);
  const err = await new TaiaClient(eleven.url, 'k').listKeys('p').catch((e) => e);
  assert.match(err.message, /^GET .* failed \(302\): The HTTP server returned a redirect error that would lead to an infinite loop\./);
  assert.equal(eleven.hits.length, 11);
});

test('a refused redirect reports the 3xx body like any HTTP error, the loop text only when it has none', async (t) => {
  const { url } = await redirecting(t, 302, { location: '/api/v1/strings/p/keys?state=active', body: '{"error": "moved away", "n": 1}' });
  const err = await new TaiaClient(url, 'k').listKeys('p').catch((e) => e);
  assert.equal(err.message, 'GET /api/v1/strings/p/keys?state=active failed (302): moved away');
  assert.deepEqual([...err.payload.keys()], ['error', 'n']);
  const { url: url2 } = await redirecting(t, 308, { body: '{"error": "no"}' });
  const post = await new TaiaClient(url2, 'k').pushBatch('p', []).catch((e) => e);
  assert.equal(post.message, 'POST /api/v1/strings/p/segments/batch failed (308): no');
});

test('only http and https locations are followed; the URI header stands in for Location', async (t) => {
  const locations = ['ftp://example.org/x', 'file:///etc/passwd', 'javascript:alert(1)', 'gopher://h/x'];
  // fetch strips tabs and newlines from a URL, so a tab inside the scheme must not hide data:
  locations.push('da\tta:application/json,{"keys":[]}', 'DATA:application/json,{}');
  for (const location of locations) {
    const { url, hits } = await redirecting(t, 302, { location });
    const err = await new TaiaClient(url, 'k').listKeys('p').catch((e) => e);
    assert.equal(err.message, `GET /api/v1/strings/p/keys?state=active failed (302): Found - Redirection to url '${location}' is not allowed`);
    assert.equal(hits.length, 1);
  }
  // not allowed even when the verb could not follow it anyway (urllib checks the scheme first),
  // and before the URL is parsed (urlsplit does not validate the port)
  const { url } = await redirecting(t, 307, { location: 'gopher://h/x' });
  const post = await new TaiaClient(url, 'k').pushBatch('p', []).catch((e) => e);
  assert.match(post.message, /failed \(307\): Temporary Redirect - Redirection to url 'gopher:\/\/h\/x' is not allowed$/);
  const { url: badPort } = await redirecting(t, 302, { location: 'gopher://h:99999/x' });
  const got = await new TaiaClient(badPort, 'k').listKeys('p').catch((e) => e);
  assert.match(got.message, /failed \(302\): Found - Redirection to url 'gopher:\/\/h:99999\/x' is not allowed$/);
  // ftp passes urllib's scheme check, so a POST is refused for its verb, as for http
  for (const location of ['ftp://h/x', 'http://exa mple.com/']) {
    const { url: u } = await redirecting(t, 307, { location });
    const refused = await new TaiaClient(u, 'k').pushBatch('p', []).catch((e) => e);
    assert.equal(refused.message, 'POST /api/v1/strings/p/segments/batch failed (307): Temporary Redirect');
  }
  const hits = [];
  const { url: viaUri } = await stub(t, (req, res) => {
    hits.push(req.url);
    if (req.url === '/final') return reply(200, '{"final": true}')(req, res);
    res.writeHead(301, { URI: '/final' });
    res.end();
  });
  assert.equal((await new TaiaClient(viaUri, 'k').listKeys('p')).get('final'), true);
  assert.equal(hits.length, 2);
});

test('an API key that cannot be a header value is never echoed', async (t) => {
  const { fake, env } = await scene(t);
  fake.addJob(PROJECT_ID, 'de');
  for (const key of ['SECRET\rKEY', 'SECRET\u0000KEY', 'SECRET\nKEY', 'SECRET\u2603KEY']) {
    const err = await new TaiaClient(fake.baseUrl, key).listKeys('p').catch((e) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.message, 'GET /api/v1/strings/p/keys?state=active failed: the API key contains characters that cannot be sent in a header');
    for (const argv of [['pull', '--locale', 'de', '--json'], ['push'], ['pull', '--locale', 'de']]) {
      const r = await runCli(argv, { ...env, TAIA_API_KEY: key });
      assert.equal(r.exitCode, 2, argv.join(' '));
      assert.ok(!(r.stdout + r.stderr).includes('SECRET'), key);
      assert.ok(!(r.stdout + r.stderr).includes('KEY'), key);
    }
  }
});

test('the API key is not sent to another host on a redirect', async (t) => {
  const other = await stub(t, reply(200, '{"final": true}'));
  const first = await stub(t, (req, res) => {
    res.writeHead(302, { Location: `${other.url}/x` });
    res.end();
  });
  const body = await new TaiaClient(first.url, 'secret').listKeys('p');
  assert.equal(body.get('final'), true);
  assert.equal(first.seen[0].headers.authorization, 'Api-Key secret');
  assert.equal(other.seen[0].headers.authorization, undefined);
});

test('the timeout covers connect and headers, then silence between chunks, not the whole body', async (t) => {
  const slow = (gap, chunks) => async (req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.write('{"a": [');
    for (let i = 0; i < chunks; i++) {
      await new Promise((r) => setTimeout(r, gap));
      res.write(i ? ', 1' : '1');
    }
    res.end(']}');
  };
  // 6 chunks 100 ms apart: 600 ms in all, over the 400 ms limit, but never silent for 400 ms
  const ok = await stub(t, slow(100, 6));
  const body = await new TaiaClient(ok.url, 'k', 0.4).listKeys('p');
  assert.equal(body.get('a').length, 6);
  // one pause longer than the limit is a timeout, even though the headers came at once
  const stalled = await stub(t, slow(700, 1));
  const err = await new TaiaClient(stalled.url, 'k', 0.4).listKeys('p').catch((e) => e);
  assert.equal(err.message, 'GET /api/v1/strings/p/keys?state=active timed out after 0.4s');
});
