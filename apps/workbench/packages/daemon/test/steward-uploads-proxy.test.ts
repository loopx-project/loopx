import assert from 'node:assert/strict';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { test } from 'node:test';
import { isStewardUploads, proxyToCore } from '../src/adapters/loopx/proxy.js';

async function listen(server: Server): Promise<URL> {
  await new Promise<void>((resolve, reject) => server.listen(0, '127.0.0.1', resolve).once('error', reject));
  return new URL(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
}

test('steward upload routes are exact and owner-only', () => {
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads'), true);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads/'), true);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads/abc123'), true);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads/abc123/'), true);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads;foo'), true);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads/abc123;foo'), true);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/turns'), false);
  assert.equal(isStewardUploads('/api/chat/sessions/s1/uploads/abc/extra'), false);
  assert.equal(isStewardUploads('/api/loopx/api/chat/sessions/s1/uploads'), false);
});

test('upload proxy rejects non-owners and forwards filename/type/raw bytes for owners', async t => {
  let received: { url?: string; filename?: string; contentType?: string; localOwner?: string; body: Buffer } | null = null;
  const core = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on('data', chunk => chunks.push(chunk));
    req.on('end', () => {
      received = {
        url: req.url,
        filename: req.headers['x-filename'] as string | undefined,
        contentType: req.headers['content-type'],
        localOwner: req.headers['x-loopx-local-owner'] as string | undefined,
        body: Buffer.concat(chunks),
      };
      res.writeHead(201, { 'Content-Type': 'application/json' });
      res.end('{"ok":true}');
    });
  });
  const coreUrl = await listen(core);
  t.after(() => core.close());

  const front = createServer((req, res) => {
    const path = new URL(req.url!, 'http://local').pathname;
    void proxyToCore(req, res, path, '', coreUrl, { localOwner: false });
  });
  const frontUrl = await listen(front);
  t.after(() => front.close());
  const denied = await fetch(new URL('/api/chat/sessions/s1/uploads', frontUrl), {
    method: 'POST', headers: { 'X-Filename': 'secret.txt', 'Content-Type': 'text/plain' }, body: 'secret',
  });
  assert.equal(denied.status, 403);
  assert.equal(received, null);

  const owner = createServer((req, res) => {
    const path = new URL(req.url!, 'http://local').pathname;
    void proxyToCore(req, res, path, '', coreUrl, { localOwner: true });
  });
  const ownerUrl = await listen(owner);
  t.after(() => owner.close());
  const response = await fetch(new URL('/api/chat/sessions/s1/uploads', ownerUrl), {
    method: 'POST',
    headers: { 'X-Filename': encodeURIComponent('季度 report.txt'), 'Content-Type': 'text/plain; charset=utf-8' },
    body: 'file-bytes',
  });
  assert.equal(response.status, 201);
  await response.text();
  assert.deepEqual(received, {
    url: '/api/chat/sessions/s1/uploads',
    filename: encodeURIComponent('季度 report.txt'),
    contentType: 'text/plain; charset=utf-8',
    localOwner: '1',
    body: Buffer.from('file-bytes'),
  });
});

test('operator link scope permits uploads and owner-marked turns but not managed handoff', async t => {
  const received: { method?: string; url?: string; localOwner?: string }[] = [];
  const core = createServer((req, res) => {
    req.resume();
    req.on('end', () => {
      received.push({ method: req.method, url: req.url, localOwner: req.headers['x-loopx-local-owner'] as string | undefined });
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end('{"ok":true}');
    });
  });
  const coreUrl = await listen(core);
  t.after(() => core.close());

  const front = createServer((req, res) => {
    const path = new URL(req.url!, 'http://local').pathname;
    void proxyToCore(req, res, path, '', coreUrl, { localOwner: false, stewardOperator: true });
  });
  const frontUrl = await listen(front);
  t.after(() => front.close());

  const post = await fetch(new URL('/api/chat/sessions/s1/uploads', frontUrl), {
    method: 'POST', headers: { 'Content-Type': 'text/plain', 'x-loopx-local-owner': 'spoofed' }, body: 'bytes',
  });
  assert.equal(post.status, 200);
  await post.text();
  const get = await fetch(new URL('/api/chat/sessions/s1/uploads/u1', frontUrl));
  assert.equal(get.status, 200);
  await get.text();
  const turn = await fetch(new URL('/api/chat/sessions/s1/turns', frontUrl), {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"message":""}',
  });
  assert.equal(turn.status, 200);
  await turn.text();
  const status = await fetch(new URL('/status.json', frontUrl), { headers: { 'x-loopx-local-owner': '1' } });
  assert.equal(status.status, 200);
  await status.text();
  assert.deepEqual(received, [
    { method: 'POST', url: '/api/chat/sessions/s1/uploads', localOwner: '1' },
    { method: 'GET', url: '/api/chat/sessions/s1/uploads/u1', localOwner: '1' },
    { method: 'POST', url: '/api/chat/sessions/s1/turns', localOwner: '1' },
    { method: 'GET', url: '/status.json', localOwner: undefined },
  ]);

  const handoff = await fetch(new URL('/api/chat/sessions/s1/managed-handoff', frontUrl), { method: 'POST' });
  assert.equal(handoff.status, 403);
  assert.equal((await handoff.json() as { code: string }).code, 'handoff_owner');
  assert.equal(received.length, 4);
});

test('read-only steward scope is denied uploads including path-parameter variants', async t => {
  let coreRequests = 0;
  const core = createServer((req, res) => {
    coreRequests += 1;
    req.resume();
    res.writeHead(200);
    res.end('{}');
  });
  const coreUrl = await listen(core);
  t.after(() => core.close());

  const front = createServer((req, res) => {
    const path = new URL(req.url!, 'http://local').pathname;
    void proxyToCore(req, res, path, '', coreUrl, { localOwner: false, stewardOperator: false });
  });
  const frontUrl = await listen(front);
  t.after(() => front.close());

  for (const path of [
    '/api/chat/sessions/s1/uploads',
    '/api/chat/sessions/s1/uploads;foo',
    '/api/chat/sessions/s1/uploads/u1;foo',
  ]) {
    const response = await fetch(new URL(path, frontUrl));
    assert.equal(response.status, 403, path);
    assert.equal((await response.json() as { code: string }).code, 'steward_upload_owner', path);
  }
  assert.equal(coreRequests, 0);
});
