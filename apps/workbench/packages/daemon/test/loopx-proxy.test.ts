import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, request as httpRequest } from 'node:http';
import { createServer as createNetServer } from 'node:net';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { CORE_URL_DEFAULT, corePath, coreUrl, isAsyncSubagentMutation, isAsyncSubagentSpawn, proxyToCore } from '../src/adapters/loopx/proxy.js';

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

test('async subagent reads forward openly while spawn and cancel require local owner on loopback core', async (t) => {
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents', 'GET'), false);
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents', 'POST'), true);
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents/', 'POST'), true);
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents;x=1', 'POST'), true);
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents/child-1/cancel', 'POST'), true);
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents/child-1/cancel/', 'POST'), true);
  assert.equal(isAsyncSubagentMutation('/api/chat/sessions/parent-1/subagents/child-1', 'GET'), false);
  assert.equal(isAsyncSubagentMutation('//api/chat/sessions//parent-1/subagents', 'POST'), true);
  assert.equal(isAsyncSubagentSpawn('//api/chat/sessions//parent-1/subagents/', 'POST'), true);
  assert.equal(isAsyncSubagentSpawn('/api/chat/sessions/parent-1/subagents/child-1/cancel', 'POST'), false);

  const rootDir = mkdtempSync(join(tmpdir(), 'lx-subagent-allow-'));
  const allowedDir = join(rootDir, 'repo');
  const outsideDir = mkdtempSync(join(tmpdir(), 'lx-subagent-outside-'));
  const runtimeDir = mkdtempSync(join(tmpdir(), 'lx-subagent-rt-'));
  const secretHex = 'ab'.repeat(32);
  const secretPath = join(runtimeDir, 'chat', '.async-subagent-secret');
  mkdirSync(allowedDir, { recursive: true });
  mkdirSync(join(runtimeDir, 'chat'), { recursive: true, mode: 0o700 });
  writeFileSync(secretPath, `${secretHex}\n`, { mode: 0o600 });
  chmodSync(secretPath, 0o600);
  t.after(() => {
    rmSync(rootDir, { recursive: true, force: true });
    rmSync(outsideDir, { recursive: true, force: true });
    rmSync(runtimeDir, { recursive: true, force: true });
  });

  const seen: Array<{ method?: string; url?: string; owner?: string; token?: string }> = [];
  const core = createServer((req, res) => {
    seen.push({
      method: req.method,
      url: req.url,
      owner: req.headers['x-loopx-local-owner'] as string | undefined,
      token: req.headers['x-loopx-subagent-token'] as string | undefined,
    });
    req.resume();
    req.on('end', () => {
      res.writeHead(req.method === 'POST' && req.url?.endsWith('/subagents') ? 201 : 200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
    });
  });
  await new Promise<void>((r) => core.listen(0, '127.0.0.1', r));
  t.after(() => core.close());
  const loopbackCore = new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`);
  const remoteCore = new URL('https://example.invalid');

  let localOwner = false;
  let target = loopbackCore;
  let activeRuntimeRoot: string | undefined = runtimeDir;
  const front = createServer((req, res) => {
    const mapped = corePath(req.url ?? '');
    if (!mapped) { res.writeHead(404); res.end(); return; }
    void proxyToCore(req, res, mapped, '', target, {
      localOwner,
      allowedWorkdirs: [realpathSync(rootDir)],
      runtimeRoot: activeRuntimeRoot,
    });
  });
  await new Promise<void>((r) => front.listen(0, '127.0.0.1', r));
  t.after(() => front.close());
  const base = `http://127.0.0.1:${(front.address() as AddressInfo).port}`;

  // Reads forward cleanly without owner header and strip spoofed subagent token.
  assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents`, {
    headers: { 'x-loopx-subagent-token': 'spoofed.token' },
  })).status, 200);
  assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1`)).status, 200);
  assert.equal(seen[0]!.owner, undefined);
  assert.equal(seen[0]!.token, undefined);
  assert.equal(seen[1]!.owner, undefined);
  assert.equal(seen[1]!.token, undefined);

  // Non-owner mutations fail closed with 403 even if caller spoofs X-LoopX-Local-Owner or X-LoopX-Subagent-Token.
  for (const path of ['/api/loopx/api/chat/sessions/p1/subagents', '/api/loopx/api/chat/sessions/p1/subagents/c1/cancel']) {
    const denied = await fetch(`${base}${path}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-loopx-local-owner': '1',
        'x-loopx-subagent-token': 'spoofed.token',
      },
      body: '{}',
    });
    assert.equal(denied.status, 403);
    assert.equal((await denied.json()).code, 'owner_required');
  }
  assert.equal(seen.length, 2);

  // Local owner on remote (non-loopback) Core also fails closed.
  localOwner = true;
  target = remoteCore;
  const remoteDenied = await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  });
  assert.equal(remoteDenied.status, 403);
  assert.equal((await remoteDenied.json()).code, 'owner_required');

  // Missing secret or unsafe secret permissions fail closed without sending x-loopx-local-owner.
  target = loopbackCore;
  activeRuntimeRoot = join(runtimeDir, 'missing');
  const missingSecretDenied = await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  });
  assert.equal(missingSecretDenied.status, 403);
  assert.equal((await missingSecretDenied.json()).code, 'owner_required');
  activeRuntimeRoot = runtimeDir;
  chmodSync(secretPath, 0o644);
  const unsafeModeDenied = await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  });
  assert.equal(unsafeModeDenied.status, 403);
  chmodSync(secretPath, 0o600);
  assert.equal(seen.length, 2);

  // Local owner on loopback Core signs a short-lived owner x-loopx-subagent-token, does NOT send x-loopx-local-owner, and enforces allowedWorkdirs.
  const escapeRes = await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ role: 'Reviewer', prompt: 'Check diff', workspace_path: outsideDir }),
  });
  assert.equal(escapeRes.status, 403);
  assert.equal((await escapeRes.json()).error_code, 'workspace_not_allowed');

  assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ role: 'Reviewer', prompt: 'Check diff', workspace_path: allowedDir }),
  })).status, 201);
  assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  })).status, 200);
  for (const idx of [2, 3]) {
    assert.equal(seen[idx]!.owner, undefined);
    const tok = seen[idx]!.token;
    assert.ok(tok);
    const [payloadB64, sigB64] = tok.split('.');
    const expectedSig = createHmac('sha256', Buffer.from(secretHex, 'hex'))
      .update(payloadB64!, 'ascii')
      .digest('base64')
      .replaceAll('+', '-')
      .replaceAll('/', '_')
      .replace(/=+$/, '');
    assert.equal(sigB64, expectedSig);
    const decoded = JSON.parse(Buffer.from(payloadB64!, 'base64url').toString('utf8'));
    assert.equal(decoded.scope, 'owner');
    assert.equal(decoded.sid, 'p1');
    assert.ok(decoded.exp > decoded.iat && decoded.exp - decoded.iat <= 60);
  }

  // P1 #2: fallback chain resolves LOOPX_RUNTIME_ROOT, registryPath dirname, and HOME/.loopx when options.runtimeRoot is unset.
  activeRuntimeRoot = undefined;
  const savedWb = process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT;
  const savedLegacy = process.env.LOOCHAT_LOOPX_RUNTIME_ROOT;
  const savedRt = process.env.LOOPX_RUNTIME_ROOT;
  const savedReg = process.env.LOOPX_REGISTRY;
  const savedHome = process.env.HOME;
  delete process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT;
  delete process.env.LOOCHAT_LOOPX_RUNTIME_ROOT;
  delete process.env.LOOPX_RUNTIME_ROOT;
  delete process.env.LOOPX_REGISTRY;
  const fakeHome = mkdtempSync(join(tmpdir(), 'lx-subagent-home-'));
  const homeSecretDir = join(fakeHome, '.loopx', 'chat');
  mkdirSync(homeSecretDir, { recursive: true, mode: 0o700 });
  const homeSecretPath = join(homeSecretDir, '.async-subagent-secret');
  writeFileSync(homeSecretPath, `${secretHex}\n`, { mode: 0o600 });
  chmodSync(homeSecretPath, 0o600);
  try {
    process.env.LOOPX_RUNTIME_ROOT = runtimeDir;
    assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    })).status, 200);
    delete process.env.LOOPX_RUNTIME_ROOT;

    process.env.LOOPX_REGISTRY = join(runtimeDir, 'registry.global.json');
    assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    })).status, 200);
    delete process.env.LOOPX_REGISTRY;

    process.env.HOME = fakeHome;
    assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    })).status, 200);

    // P2 #5: empty-string env var falls through to LOOCHAT_LOOPX_RUNTIME_ROOT / LOOPX_RUNTIME_ROOT.
    process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT = '';
    process.env.LOOCHAT_LOOPX_RUNTIME_ROOT = '   ';
    process.env.LOOPX_RUNTIME_ROOT = runtimeDir;
    assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    })).status, 200);
    delete process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT;
    delete process.env.LOOCHAT_LOOPX_RUNTIME_ROOT;
    delete process.env.LOOPX_RUNTIME_ROOT;

    // P2 #5: non-global registry filename ignores dirname(registry) and falls back to HOME/.loopx.
    const decDir = mkdtempSync(join(tmpdir(), 'lx-subagent-nonglobal-'));
    try {
      process.env.LOOPX_REGISTRY = join(decDir, 'registry.json');
      process.env.HOME = fakeHome;
      assert.equal((await fetch(`${base}/api/loopx/api/chat/sessions/p1/subagents/c1/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      })).status, 200);
    } finally {
      delete process.env.LOOPX_REGISTRY;
      rmSync(decDir, { recursive: true, force: true });
    }
  } finally {
    if (savedWb === undefined) delete process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT; else process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT = savedWb;
    if (savedLegacy === undefined) delete process.env.LOOCHAT_LOOPX_RUNTIME_ROOT; else process.env.LOOCHAT_LOOPX_RUNTIME_ROOT = savedLegacy;
    if (savedRt === undefined) delete process.env.LOOPX_RUNTIME_ROOT; else process.env.LOOPX_RUNTIME_ROOT = savedRt;
    if (savedReg === undefined) delete process.env.LOOPX_REGISTRY; else process.env.LOOPX_REGISTRY = savedReg;
    if (savedHome === undefined) delete process.env.HOME; else process.env.HOME = savedHome;
    rmSync(fakeHome, { recursive: true, force: true });
  }
});
