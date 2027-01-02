import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync } from 'node:fs';
import { createServer, request as httpRequest, type IncomingMessage } from 'node:http';
import { createServer as createNetServer } from 'node:net';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { createGunzip, gunzipSync } from 'node:zlib';
import { CORE_URL_DEFAULT, corePath, coreUrl, proxyToCore } from '../src/adapters/loopx/proxy.js';

test('default core port is 8767 and respects LOOPX_WORKBENCH_LOOPX_CORE_URL (with legacy LOOCHAT_LOOPX_CORE_URL fallback)', () => {
  assert.equal(CORE_URL_DEFAULT, 'http://127.0.0.1:8767');
  assert.equal(coreUrl({}).origin, 'http://127.0.0.1:8767');
  assert.equal(coreUrl({ LOOPX_WORKBENCH_LOOPX_CORE_URL: 'http://127.0.0.1:9999' }).origin, 'http://127.0.0.1:9999');
  assert.equal(coreUrl({ LOOCHAT_LOOPX_CORE_URL: 'http://127.0.0.1:9998' }).origin, 'http://127.0.0.1:9998');
  assert.equal(coreUrl({ LOOPX_WORKBENCH_LOOPX_CORE_URL: 'http://127.0.0.1:9999', LOOCHAT_LOOPX_CORE_URL: 'http://127.0.0.1:9998' }).origin, 'http://127.0.0.1:9999');
});

test('only the core namespaces and unified status routes are forwarded', () => {
  assert.equal(corePath('/api/loopx/status.json'), '/status.json');
  assert.equal(corePath('/api/loopx/healthz'), '/healthz');
  assert.equal(corePath('/api/loopx/api/actions/preview'), '/api/actions/preview');
  assert.equal(corePath('/api/loopx/periodic-report-workspace'), '/periodic-report-workspace');
  assert.equal(corePath('/api/loopx/periodic-report-workspace-projection'), '/periodic-report-workspace-projection');
  assert.equal(corePath('/api/loopx/review-material'), '/review-material');
  assert.equal(corePath('/api/loopx/reward/dry-run'), '/reward/dry-run');
  assert.equal(corePath('/api/loopx/reward/append'), '/reward/append');
  assert.equal(corePath('/api/loopx/control-plane/configure-goal/dry-run'), '/control-plane/configure-goal/dry-run');
  assert.equal(corePath('/api/loopx/control-plane/configure-goal/apply'), '/control-plane/configure-goal/apply');
  assert.equal(corePath('/api/loopx/extension-presentation-surfaces'), '/extension-presentation-surfaces');
  assert.equal(corePath('/api/loopx/extension-projection'), '/extension-projection');
  assert.equal(corePath('/api/loopx/ssh-hosts'), '/ssh-hosts');
  assert.equal(corePath('/api/loopx/launch'), null);
  assert.equal(corePath('/api/threads'), null);
  assert.equal(corePath('/api/loopx/../x'), null);
  assert.equal(corePath('/api/loopx/reward/../secret'), null);
});

test('reports and chat reach the same Core with a stale status URL configured', async (t) => {
  const core = createServer((req, res) => res.end(req.url));
  await new Promise<void>((resolve) => core.listen(0, '127.0.0.1', resolve));
  const keys = ['LOOPX_WORKBENCH_LOOPX_CORE_URL', 'LOOPX_WORKBENCH_LOOPX_STATUS_URL', 'LOOCHAT_LOOPX_CORE_URL', 'LOOCHAT_LOOPX_STATUS_URL'] as const;
  const previous = keys.map((key) => process.env[key]);
  process.env.LOOPX_WORKBENCH_LOOPX_CORE_URL = `http://127.0.0.1:${(core.address() as AddressInfo).port}`;
  process.env.LOOPX_WORKBENCH_LOOPX_STATUS_URL = 'http://127.0.0.1:1';
  process.env.LOOCHAT_LOOPX_STATUS_URL = 'http://127.0.0.1:1';
  delete process.env.LOOCHAT_LOOPX_CORE_URL;
  const front = createServer((req, res) => void proxyToCore(req, res, corePath(req.url!)!, ''));
  t.after(() => {
    for (const [i, key] of keys.entries()) {
      if (previous[i] === undefined) delete process.env[key];
      else process.env[key] = previous[i];
    }
    front.close();
    core.close();
  });
  await new Promise<void>((resolve) => front.listen(0, '127.0.0.1', resolve));
  for (const path of ['/periodic-report-workspace', '/ssh-hosts', '/api/chat/projects']) {
    const response = await fetch(`http://127.0.0.1:${(front.address() as AddressInfo).port}/api/loopx${path}`);
    assert.equal(response.status, 200);
    assert.equal(await response.text(), path);
  }
});

test('a request is forwarded without the hub credentials, and a down core is a 502', async () => {
  let seen: { auth?: string; host?: string; url?: string; body: string; length?: string; encoding?: string } = { body: '' };
  const core = createServer((req, res) => {
    seen = { auth: req.headers.authorization, host: req.headers.host, url: req.url, body: '', length: req.headers['content-length'], encoding: req.headers['transfer-encoding'] };
    req.on('data', (c) => (seen.body += c));
    req.on('end', () => { res.writeHead(201, { 'Content-Type': 'application/json' }); res.end('{"ok":true}'); });
  });
  await new Promise<void>((r) => core.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);
  const front = createServer((req, res) => void proxyToCore(req, res, '/api/actions/preview', '?a=1', coreUrl));
  await new Promise<void>((r) => front.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${(front.address() as AddressInfo).port}`;
  const answer = await fetch(`${base}/x`, { method: 'POST', body: '{"k":1}', headers: { authorization: 'Bearer secret', 'content-type': 'application/json' } });
  assert.equal(answer.status, 201);
  assert.deepEqual(await answer.json(), { ok: true });
  assert.equal(seen.auth, undefined);
  assert.equal(seen.host, coreUrl.host);
  assert.equal(seen.url, '/api/actions/preview?a=1');
  assert.equal(seen.body, '{"k":1}');
  // Python's http.server cannot read a chunked body: the length must be sent, never chunked.
  assert.equal(seen.length, '7');
  assert.equal(seen.encoding, undefined);
  core.close();
  const down = await fetch(`${base}/x`);
  assert.equal(down.status, 502);
  assert.equal((await down.json()).error, 'loopx_core_unavailable');
  front.close();
});

test('a chunked request reaches the core as plain bytes with their length, and named hop-by-hop headers stay behind', async () => {
  // A raw socket sees exactly what Python's http.server would: headers, then content-length bytes.
  let raw = '';
  const got = new Promise<void>((resolve) => {
    const core = createNetServer((socket) => {
      socket.on('data', (c) => {
        raw += c;
        const [head, body = ''] = raw.split('\r\n\r\n');
        const length = Number(/content-length: (\d+)/i.exec(head!)?.[1] ?? -1);
        if (length >= 0 && Buffer.byteLength(body) >= length) {
          socket.end('HTTP/1.1 201 Created\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{"ok":true}');
          core.close();
          resolve();
        }
      });
    });
    core.listen(0, '127.0.0.1', () => {
      const coreUrl = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);
      const front = createServer((req, res) => void proxyToCore(req, res, '/api/actions/preview', '', coreUrl).then(() => front.close()));
      front.listen(0, '127.0.0.1', () => {
        const out = httpRequest({ port: (front.address() as AddressInfo).port, method: 'POST', path: '/x',
          headers: { 'content-type': 'application/json', connection: 'keep-alive, x-hop', 'x-hop': '1', te: 'trailers' } });
        out.write('{"kind":');
        out.end('"goal.create"}');
        out.on('response', (r) => r.resume());
      });
    });
  });
  await got;
  const [head, body] = raw.split('\r\n\r\n');
  assert.equal(body, '{"kind":"goal.create"}');
  assert.match(head!, /content-length: 22/i);
  assert.doesNotMatch(head!, /transfer-encoding|x-hop|^te:/im);
});

test('proxy blocks goal.create previews whose workspace_path or workspace_subpath escapes allowedWorkdirs', async (t) => {
  const baseDir = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-proxy-guard-')));
  t.after(() => rmSync(baseDir, { recursive: true, force: true }));
  const allowedRoot = join(baseDir, 'allowed');
  const insideProject = join(allowedRoot, 'proj');
  const outsideDir = join(baseDir, 'outside');
  mkdirSync(insideProject, { recursive: true });
  mkdirSync(outsideDir, { recursive: true });
  const escapeLink = join(allowedRoot, 'escape-link');
  symlinkSync(outsideDir, escapeLink);

  let upstreamHits = 0;
  const core = createServer((req, res) => {
    upstreamHits++;
    req.resume();
    req.on('end', () => {
      res.writeHead(201, { 'Content-Type': 'application/json' });
      res.end('{"ok":true}');
    });
  });
  await new Promise<void>((r) => core.listen(0, '127.0.0.1', r));
  t.after(() => core.close());
  const coreTarget = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);

  let currentWorkdirs: string[] | undefined = [allowedRoot];
  const front = createServer((req, res) =>
    void proxyToCore(req, res, '/api/actions/preview', '', coreTarget, currentWorkdirs ? { allowedWorkdirs: currentWorkdirs } : undefined),
  );
  await new Promise<void>((r) => front.listen(0, '127.0.0.1', r));
  t.after(() => front.close());
  const frontBase = `http://127.0.0.1:${(front.address() as AddressInfo).port}`;

  const postPreview = (params: Record<string, unknown>) =>
    fetch(`${frontBase}/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action_kind: 'goal.create',
        summary: 'Create goal',
        context: { kind: 'manager', goal_id: null },
        normalized_parameters: { goal_id: 'g-1', title: 'G', objective: 'Ship', open_session: false, ...params },
        idempotency_key: 'k-1',
      }),
    });

  // 1. Out-of-bounds workspace_path is rejected with 403 and never reaches Core.
  const outRes = await postPreview({ workspace_path: outsideDir });
  assert.equal(outRes.status, 403);
  assert.equal((await outRes.json()).error_code, 'workspace_not_allowed');
  assert.equal(upstreamHits, 0);

  // 2. Symlink inside allowedWorkdirs pointing outside is also rejected with 403.
  const linkRes = await postPreview({ workspace_path: escapeLink });
  assert.equal(linkRes.status, 403);
  assert.equal((await linkRes.json()).error_code, 'workspace_not_allowed');
  assert.equal(upstreamHits, 0);

  // 3. Traversal workspace_subpath is rejected with 400 and never reaches Core.
  const travRes = await postPreview({ workspace_root_ref: 'workspace-deadbeef1234', workspace_subpath: '../outside' });
  assert.equal(travRes.status, 400);
  assert.equal((await travRes.json()).error_code, 'invalid_workspace_path');
  assert.equal(upstreamHits, 0);

  // 4. Default deny when allowedWorkdirs is unset.
  currentWorkdirs = undefined;
  const noDirsRes = await postPreview({ workspace_path: insideProject });
  assert.equal(noDirsRes.status, 403);
  assert.equal((await noDirsRes.json()).error_code, 'workspace_not_allowed');
  assert.equal(upstreamHits, 0);

  // 5. Valid in-bounds workspace_path is forwarded to Core.
  currentWorkdirs = [allowedRoot];
  const okRes = await postPreview({ workspace_path: insideProject });
  assert.equal(okRes.status, 201);
  assert.equal(upstreamHits, 1);
});

test('proxyToCore forwards configuration-backup JSON and state-recovery binary octet-stream with exact Content-Length', async (t) => {
  const seen: Array<{ path: string; contentType: string | undefined; contentLength: string | undefined; transferEncoding: string | undefined; bytes: Buffer }> = [];
  const core = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on('data', (c: Buffer) => chunks.push(c));
    req.on('end', () => {
      const bytes = Buffer.concat(chunks);
      seen.push({
        path: req.url ?? '',
        contentType: req.headers['content-type'],
        contentLength: req.headers['content-length'],
        transferEncoding: req.headers['transfer-encoding'],
        bytes,
      });
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, received_bytes: bytes.length }));
    });
  });
  await new Promise<void>((r) => core.listen(0, '127.0.0.1', r));
  t.after(() => core.close());
  const coreTarget = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);

  const front = createServer((req, res) => {
    const mapped = corePath(req.url ?? '');
    if (!mapped) { res.writeHead(404); res.end(); return; }
    void proxyToCore(req, res, mapped, '', coreTarget);
  });
  await new Promise<void>((r) => front.listen(0, '127.0.0.1', r));
  t.after(() => front.close());
  const frontBase = `http://127.0.0.1:${(front.address() as AddressInfo).port}`;

  const exportRes = await fetch(`${frontBase}/api/loopx/api/chat/configuration-backup/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ goal_ids: ['demo-goal'] }),
  });
  assert.equal(exportRes.status, 200);

  const binaryPayload = Buffer.from([0x1f, 0x8b, 0x08, 0x00, 0xde, 0xad, 0xbe, 0xef]);
  const uploadRes = await fetch(`${frontBase}/api/loopx/api/chat/state-recovery/archive`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: binaryPayload,
  });
  assert.equal(uploadRes.status, 200);
  assert.equal((await uploadRes.json()).received_bytes, binaryPayload.length);

  assert.equal(seen.length, 2);
  assert.equal(seen[0]!.path, '/api/chat/configuration-backup/export');
  assert.equal(seen[1]!.path, '/api/chat/state-recovery/archive');
  assert.equal(seen[1]!.contentType, 'application/octet-stream');
  assert.equal(seen[1]!.contentLength, String(binaryPayload.length));
  assert.equal(seen[1]!.transferEncoding, undefined);
  assert.deepEqual(seen[1]!.bytes, binaryPayload);
});

test('POST /api/chat/goals/<id>/todo-supervise requires localOwner and localCore and attaches X-LoopX-Local-Owner', async (t) => {
  let seenOwnerHeader: string | string[] | undefined;
  const core = createServer((req, res) => {
    seenOwnerHeader = req.headers['x-loopx-local-owner'];
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ok: true }));
  });
  await new Promise<void>((r) => core.listen(0, '127.0.0.1', r));
  t.after(() => core.close());
  const localTarget = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);
  const remoteTarget = new URL('https://example.invalid');

  const front = createServer((req, res) => {
    const mapped = corePath(req.url ?? '');
    if (!mapped) { res.writeHead(404); res.end(); return; }
    const isRemote = req.headers['x-test-remote'] === '1';
    const isOwner = req.headers['x-test-owner'] === '1';
    void proxyToCore(req, res, mapped, '', isRemote ? remoteTarget : localTarget, { localOwner: isOwner });
  });
  await new Promise<void>((r) => front.listen(0, '127.0.0.1', r));
  t.after(() => front.close());
  const base = `http://127.0.0.1:${(front.address() as AddressInfo).port}/api/loopx/api/chat/goals/goal-1/todo-supervise`;

  // Missing localOwner -> 403 owner_required.
  const r1 = await fetch(base, { method: 'POST', headers: { 'x-loopx-local-owner': '1' }, body: '{}' });
  assert.equal(r1.status, 403);
  assert.equal((await r1.json()).code, 'owner_required');

  // Remote core even with localOwner -> 403 owner_required.
  const r2 = await fetch(base, { method: 'POST', headers: { 'x-test-owner': '1', 'x-test-remote': '1' }, body: '{}' });
  assert.equal(r2.status, 403);
  assert.equal((await r2.json()).code, 'owner_required');

  // Local owner + local core -> 200 with daemon-attached x-loopx-local-owner: 1.
  const r3 = await fetch(base, { method: 'POST', headers: { 'x-test-owner': '1' }, body: '{}' });
  assert.equal(r3.status, 200);
  assert.equal(seenOwnerHeader, '1');

  // Read-only GET plan works without localOwner and does not attach x-loopx-local-owner.
  seenOwnerHeader = undefined;
  const r4 = await fetch(base, { method: 'GET' });
  assert.equal(r4.status, 200);
  assert.equal(seenOwnerHeader, undefined);
});

test('core text is compressed for a page that takes it; events are not held back and other bytes are untouched', async (t) => {
  const status = JSON.stringify({ ok: true, run_history: { goals: Array.from({ length: 400 }, (_, i) => ({ id: `goal-${i}`, title: `Goal ${i}`, todos: [] })) } });
  const binary = Buffer.alloc(5000, 'a');
  let events: import('node:http').ServerResponse;
  const core = createServer((req, res) => {
    const reply = (type: string, body: string | Buffer, status = 200) => { res.writeHead(status, { 'Content-Type': type, 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-store' }); res.end(body); };
    if (req.url === '/status.json') reply('application/json; charset=utf-8', status);
    else if (req.url === '/healthz') reply('application/json', '{"ok":true}');
    else if (req.url === '/api/file') reply('application/octet-stream', binary);
    else { res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8' }); events = res; res.write('data: one\n\n'); }
  });
  await new Promise<void>((r) => core.listen(0, '127.0.0.1', r));
  const target = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);
  let observed: unknown;
  const front = createServer((req, res) => void proxyToCore(req, res, req.url!, '', target, { onDirectory: (value) => { observed = value; } }));
  await new Promise<void>((r) => front.listen(0, '127.0.0.1', r));
  t.after(() => { for (const server of [front, core]) { server.closeAllConnections(); server.close(); } });
  // node:http hands over the bytes as sent; fetch would decode them.
  const get = (path: string, encoding?: string) => new Promise<IncomingMessage>((resolve, reject) => {
    httpRequest({ port: (front.address() as AddressInfo).port, host: '127.0.0.1', path, headers: encoding ? { 'accept-encoding': encoding } : {} }, resolve).on('error', reject).end();
  });
  const read = async (res: IncomingMessage) => { const chunks: Buffer[] = []; for await (const c of res) chunks.push(c as Buffer); return Buffer.concat(chunks); };

  const packed = await get('/status.json', 'gzip, deflate, br');
  const bytes = await read(packed);
  assert.equal(packed.headers['content-encoding'], 'gzip');
  assert.equal(packed.headers['content-length'], undefined);
  assert.equal(packed.headers.vary, 'Accept-Encoding');
  assert.equal(packed.headers['cache-control'], 'no-store');
  assert.equal(gunzipSync(bytes).toString(), status);
  assert.ok(bytes.length * 5 < status.length, `${bytes.length} of ${status.length}`);
  assert.deepEqual(observed, JSON.parse(status), 'the daemon still reads what passes through');

  for (const [path, encoding, body] of [['/status.json', undefined, status], ['/healthz', 'gzip', '{"ok":true}'], ['/api/file', 'gzip', binary.toString()]] as const) {
    const plain = await get(path, encoding);
    assert.equal(plain.headers['content-encoding'], undefined, path);
    assert.equal(plain.headers['content-length'], String(body.length), path);
    assert.equal((await read(plain)).toString(), body, path);
  }

  const stream = await get('/api/stream', 'gzip');
  assert.equal(stream.headers['content-encoding'], 'gzip');
  const text = stream.pipe(createGunzip()).setEncoding('utf8');
  const next = async () => { for (;;) { const chunk = text.read() as string | null; if (chunk !== null) return chunk; await new Promise((r) => text.once('readable', r)); } };
  assert.equal(await next(), 'data: one\n\n');
  events!.write('data: two\n\n');
  assert.equal(await next(), 'data: two\n\n');
});
