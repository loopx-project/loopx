import assert from 'node:assert/strict';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { createHttpServer } from '../src/http.js';
import type { ThreadManager } from '../src/threads.js';

test('Workbench HTML and SPA fallback enforce the same bounded frame ancestors, regardless of request hints', async t => {
  const server = createHttpServer({ manager: {} as ThreadManager, version: 'test', token: 'local-test',
    webDir: fileURLToPath(new URL('../../web', import.meta.url)) });
  t.after(() => server.close());
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const address = server.address();
  assert.ok(address && typeof address === 'object');
  const base = 'http://127.0.0.1:' + address.port;
  const policy = ["frame-ancestors", "'self'", 'http://localhost:*', 'https://localhost:*',
    'http://127.0.0.1:*', 'https://127.0.0.1:*', 'vscode-webview:', 'vscode-file://vscode-app', 'chrome-extension:', 'moz-extension:'];
  for (const [path, headers, surface, framed] of [
    ['/', {}, null, false],
    ['/goals/one', { 'Sec-Fetch-Dest': 'iframe' }, 'iframe', true],
    ['/index.html?cwd=/private/project', { 'X-LoopX-Surface': 'plugin', 'Sec-Fetch-Dest': 'iframe' }, 'plugin', true],
    ['/?embed=plugin', { 'X-LoopX-Surface': 'https://outside.example', Origin: 'https://outside.example' }, null, true],
  ] as const) {
    const res = await fetch(base + path, { headers });
    assert.equal(res.status, 200);
    const csp = res.headers.get('Content-Security-Policy') ?? '';
    const directives = csp.split(';').map(part => part.trim()).filter(Boolean);
    assert.ok(directives.includes("default-src 'self'"), csp);
    assert.ok(directives.includes("script-src 'self'"), csp);
    const frameAncestors = directives.find(directive => directive.startsWith('frame-ancestors '));
    assert.deepEqual(frameAncestors?.split(/\s+/), framed ? policy : ['frame-ancestors', "'none'"]);
    assert.equal(res.headers.get('X-Frame-Options'), framed ? null : 'DENY');
    assert.equal(res.headers.get('Referrer-Policy'), 'no-referrer');
    assert.equal(res.headers.get('X-LoopX-Surface'), surface);
    assert.doesNotMatch(JSON.stringify([...res.headers]), /private|outside/);
    await res.text();
  }
  const api = await fetch(base + '/api/threads', { headers: { 'X-LoopX-Surface': 'plugin' } });
  assert.equal(api.status, 401);
  assert.equal(api.headers.get('Content-Security-Policy'), null);
});
