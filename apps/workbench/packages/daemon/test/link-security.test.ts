import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer, normalizePreviewOrigins, workbenchSpaCsp } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const here = dirname(fileURLToPath(import.meta.url));
const TOKEN = 'permanent-security-token-0123456789';

let server: Server;
let base: string;
let dataDir: string;
let workdir: string;
let webDir: string;
let homeSecretPath: string;
let threadNotePath: string;
let prevNotesDir: string | undefined;
let manager: ThreadManager;
let store: Store;
let linkTokens: LinkTokens;

async function req(path: string, bearer: string | undefined, init: RequestInit = {}): Promise<Response> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(bearer ? { Authorization: `Bearer ${bearer}` } : {}),
    ...(init.headers as Record<string, string> | undefined),
  };
  return fetch(base + path, { ...init, headers });
}

before(async () => {
  dataDir = mkdtempSync(join(tmpdir(), 'workbench-sec-data-'));
  workdir = mkdtempSync(join(tmpdir(), 'workbench-sec-work-'));
  webDir = mkdtempSync(join(tmpdir(), 'workbench-sec-web-'));
  mkdirSync(join(webDir, 'assets'));
  writeFileSync(join(webDir, 'index.html'), '<!doctype html><head><script src="/bootstrap.js"></script></head><body><script type="module" src="/assets/index-sec.js"></script></body>');
  writeFileSync(join(webDir, 'bootstrap.js'), 'window.__boot=1;');
  writeFileSync(join(webDir, 'assets', 'index-sec.js'), 'console.log("ok");');
  writeFileSync(join(workdir, 'hello.txt'), 'workspace readable');
  // Test harness home-env.mjs isolates HOME under a temp dir; drop a secret file there.
  homeSecretPath = join(homedir(), 'workbench-home-secret.txt');
  writeFileSync(homeSecretPath, 'host-home-secret');
  const notesDir = join(dataDir, 'notes');
  mkdirSync(notesDir, { recursive: true });
  threadNotePath = join(notesDir, 'private-note.md');
  writeFileSync(threadNotePath, '# private note');
  prevNotesDir = process.env.LOOPX_WORKBENCH_NOTES_DIR;
  process.env.LOOPX_WORKBENCH_NOTES_DIR = notesDir;

  const adapters = new Map<string, AgentAdapter>();
  adapters.set('claude', new ClaudeAcpAdapter([process.execPath, join(here, 'fixtures', 'fake-acp.mjs')]));
  store = new Store(dataDir);
  manager = new ThreadManager(
    store,
    adapters,
    new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch')),
    new AttachmentStore(dataDir),
  );
  linkTokens = new LinkTokens(dataDir);
  await linkTokens.load();
  server = createHttpServer({
    manager,
    linkTokens,
    token: TOKEN,
    webDir,
    version: 'test',
    previewPort: 8799,
    previewAllowedOrigins: [
      'https://preview.dev.example:8443',
      'http://[::1]:5173',
      'https://[fe80::1]:8443',
      'https://bad.example/with-path',
      'http://user:pass@cred.example:8080',
      'https://*.wildcard.example',
      'javascript:alert(1)',
    ],
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', () => r()));
  const { port } = server.address() as AddressInfo;
  base = `http://127.0.0.1:${port}`;
});

after(async () => {
  server.close();
  await linkTokens.flush();
  await manager.shutdown();
  store.close();
  if (prevNotesDir === undefined) delete process.env.LOOPX_WORKBENCH_NOTES_DIR;
  else process.env.LOOPX_WORKBENCH_NOTES_DIR = prevNotesDir;
  rmSync(homeSecretPath, { force: true });
  rmSync(dataDir, { recursive: true, force: true });
  rmSync(workdir, { recursive: true, force: true });
  rmSync(webDir, { recursive: true, force: true });
});

test('link tokens default to read-only, reject invalid scopes, and report scope on /api/auth/kind', async () => {
  const badScope = await req('/api/auth/link-tokens', TOKEN, {
    method: 'POST',
    body: JSON.stringify({ scope: 'superadmin' }),
  });
  assert.equal(badScope.status, 400);

  const issuedRes = await req('/api/auth/link-tokens', TOKEN, { method: 'POST', body: JSON.stringify({}) });
  assert.equal(issuedRes.status, 200);
  const issued = await issuedRes.json() as { token: string; id: string; scope: string; expiresAt: string };
  assert.match(issued.token, /^wl_[0-9a-f]{48}$/);
  assert.equal(issued.scope, 'read');

  const kindRes = await req('/api/auth/kind', issued.token);
  assert.equal(kindRes.status, 200);
  assert.deepEqual(await kindRes.json(), {
    kind: 'link',
    linkId: issued.id,
    expiresAt: issued.expiresAt,
    scope: 'read',
  });

  // Read-only link token can read threads, cannot mutate state, and cannot manage links.
  assert.equal((await req('/api/threads', issued.token)).status, 200);
  assert.equal((await req('/api/sections', issued.token, { method: 'POST', body: JSON.stringify({ name: 'nope' }) })).status, 403);
  assert.equal((await req('/api/threads', issued.token, { method: 'POST', body: JSON.stringify({ agent: 'claude', cwd: workdir }) })).status, 403);
  assert.equal((await req('/api/loopx/launch/join', issued.token, { method: 'POST', body: JSON.stringify({ goalId: 'demo', agent: 'claude' }) })).status, 403);
  assert.equal((await req('/api/loopx/launch/join-managed', issued.token, { method: 'POST', body: JSON.stringify({ goalId: 'demo', agent: 'codex' }) })).status, 403);
  assert.equal((await req('/api/loopx/launch/rebind', issued.token, { method: 'POST', body: JSON.stringify({ threadId: 'demo' }) })).status, 403);
  assert.equal((await req('/api/loopx/goal-surfaces/demo/generate', issued.token, { method: 'POST', body: JSON.stringify({}) })).status, 403);
  assert.equal((await req('/api/loopx/goal-surfaces/demo/actions', issued.token, { method: 'POST', body: JSON.stringify({ actionId: 'reset_surface' }) })).status, 403);
  assert.equal((await req('/api/loopx/api/actions/preview', issued.token, { method: 'POST', body: JSON.stringify({
    action_kind: 'goal.update', normalized_parameters: { goal_id: 'demo', title: 'Release checks' },
    context: { kind: 'goal', goal_id: 'demo' }, summary: 'Rename goal', idempotency_key: 'rename-demo',
  }) })).status, 403);
  assert.equal((await req('/api/loopx/api/actions/prop-1/apply', issued.token, { method: 'POST', body: '{}' })).status, 403);
  for (const path of ['/api/loopx/goals/demo/gates/task%3Aa/resolve', '/api/loopx/goal/parent/permission']) {
    assert.equal((await req(path, issued.token, { method: 'POST', body: JSON.stringify({
      decision: 'approve', parentThreadId: 'parent', goalId: 'demo', goalInstanceId: null,
      expectedPermission: 'read_only', permission: 'full_access',
    }) })).status, 403);
  }
  assert.equal((await req('/api/loopx/goals/demo/permission', issued.token, { method: 'POST', body: JSON.stringify({ permission: 'full_access' }) })).status, 403);
  assert.equal((await req('/api/loopx/goals/demo/git/fetch', issued.token, { method: 'POST', body: '{}' })).status, 403);
  assert.equal((await req('/api/loopx/goals/demo/git/pull', issued.token, { method: 'POST', body: '{}' })).status, 403);
  assert.equal((await req('/api/auth/link-tokens', issued.token)).status, 403);
  assert.equal((await req('/api/auth/link-tokens', issued.token, { method: 'POST', body: '{}' })).status, 403);
});

test('only live link credentials replace a per-file download grant', async t => {
  const thread = await (await req('/api/threads', TOKEN, {
    method: 'POST', body: JSON.stringify({ agent: 'claude', cwd: workdir }),
  })).json() as { id: string };
  const url = `/api/threads/${thread.id}/download?path=hello.txt`;
  assert.equal((await req(url, undefined)).status, 401);
  assert.equal((await req(url + '&sig=invalid', undefined)).status, 403);
  const revoked = await linkTokens.issue();
  await linkTokens.revoke(revoked.record.id);
  assert.equal((await req(url, revoked.token)).status, 401);
  const expired = await linkTokens.issue(1);
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse(expired.record.expiresAt) });
  assert.equal((await req(url, expired.token)).status, 401);
});

test('both read and operator link tokens are barred from host exec/admin/proxy, terminals, desktop, and homedir browse', async () => {
  const created = await req('/api/threads', TOKEN, {
    method: 'POST',
    body: JSON.stringify({ agent: 'claude', cwd: workdir }),
  });
  assert.equal(created.status, 201);
  const thread = await created.json() as { id: string };

  const readIssued = await (await req('/api/auth/link-tokens', TOKEN, { method: 'POST', body: '{}' })).json() as { token: string };
  const opIssued = await (await req('/api/auth/link-tokens', TOKEN, {
    method: 'POST',
    body: JSON.stringify({ scope: 'operator' }),
  })).json() as { token: string };

  // Operator link token can perform ordinary non-privileged writes (e.g. create/delete section).
  const secRes = await req('/api/sections', opIssued.token, { method: 'POST', body: JSON.stringify({ name: 'op-section' }) });
  assert.equal(secRes.status, 201);
  const sec = await secRes.json() as { id: string };
  assert.equal((await req(`/api/sections/${sec.id}`, opIssued.token, { method: 'DELETE' })).status, 204);

  // Privileged routes are hard-banned for BOTH read and operator link tokens.
  for (const linkToken of [readIssued.token, opIssued.token]) {
    assert.equal((await req('/api/hosts/devbox/exec', linkToken, { method: 'POST', body: JSON.stringify({ command: 'id' }) })).status, 403);
    assert.equal((await req('/api/hosts/devbox/proxy/threads', linkToken)).status, 403);
    assert.equal((await req('/api/hosts', linkToken, { method: 'POST', body: JSON.stringify({ label: 'x' }) })).status, 403);
    assert.equal((await req('/api/hosts/devbox', linkToken, { method: 'DELETE' })).status, 403);
    assert.equal((await req('/api/hosts/devbox/reconnect', linkToken, { method: 'POST' })).status, 403);
    assert.equal((await req('/api/terminals', linkToken)).status, 403);
    assert.equal((await req('/api/terminals', linkToken, { method: 'POST', body: JSON.stringify({ cwd: workdir }) })).status, 403);
    assert.equal((await req('/api/agents/claude/login-terminal', linkToken, { method: 'POST' })).status, 403);
    assert.equal((await req('/api/desktop', linkToken)).status, 403);
    assert.equal((await req('/api/desktop/ticket', linkToken)).status, 403);

    // Workspace files remain readable, including read-only POST /paths for message linkification.
    const download = await req(`/api/threads/${thread.id}/download?path=hello.txt`, linkToken);
    assert.equal(download.status, 200);
    assert.equal(await download.text(), 'workspace readable');
    const wsText = await req(`/api/threads/${thread.id}/text?path=hello.txt`, linkToken);
    assert.equal(wsText.status, 200);
    assert.equal((await wsText.json() as { text: string }).text, 'workspace readable');
    const wsPaths = await req(`/api/threads/${thread.id}/paths`, linkToken, {
      method: 'POST',
      body: JSON.stringify({ paths: ['hello.txt', '~/workbench-home-secret.txt'] }),
    });
    assert.equal(wsPaths.status, 200);
    const pathKinds = (await wsPaths.json() as { paths: Array<{ path: string; kind: string }> }).paths;
    assert.equal(pathKinds[0]?.kind, 'file');
    assert.equal(pathKinds[1]?.kind, 'denied');

    // homedir() is NOT exposed in browse roots and cannot be browsed, searched, read, or downloaded.
    const rootsRes = await req(`/api/threads/${thread.id}/roots`, linkToken);
    assert.equal(rootsRes.status, 200);
    const roots = (await rootsRes.json() as { roots: Array<{ path: string; kind: string }> }).roots;
    assert.ok(!roots.some((r) => r.kind === 'home' || r.path === realpathSync(homedir())), 'link tokens must not receive home browse root');
    assert.equal((await req(`/api/threads/${thread.id}/tree?path=${encodeURIComponent(homedir())}`, linkToken)).status, 404);
    assert.equal((await req(`/api/threads/${thread.id}/tree?path=~`, linkToken)).status, 404);
    assert.equal((await req(`/api/threads/${thread.id}/find?q=secret&path=~`, linkToken)).status, 404);
    assert.equal((await req(`/api/threads/${thread.id}/text?path=${encodeURIComponent(homeSecretPath)}`, linkToken)).status, 403);
    assert.equal((await req(`/api/threads/${thread.id}/text?path=${encodeURIComponent(threadNotePath)}`, linkToken)).status, 403);
    assert.equal((await req(`/api/threads/${thread.id}/download-link?path=${encodeURIComponent(homeSecretPath)}`, linkToken)).status, 403);
    assert.equal((await req(`/api/threads/${thread.id}/download?path=${encodeURIComponent(homeSecretPath)}`, linkToken)).status, 403);
  }

  // Permanent token retains local operator home browsing and notes access.
  const permRoots = (await (await req(`/api/threads/${thread.id}/roots`, TOKEN)).json() as { roots: Array<{ kind: string }> }).roots;
  assert.ok(permRoots.some((r) => r.kind === 'home'));
  assert.equal((await req(`/api/threads/${thread.id}/text?path=${encodeURIComponent(homeSecretPath)}`, TOKEN)).status, 200);
  assert.equal((await req(`/api/threads/${thread.id}/text?path=${encodeURIComponent(threadNotePath)}`, TOKEN)).status, 200);
});

test('SPA HTML static responses enforce strict CSP and security headers without inline scripts', async () => {
  for (const path of ['/', '/thread/deep-link']) {
    const res = await fetch(base + path);
    assert.equal(res.status, 200);
    const csp = res.headers.get('content-security-policy') ?? '';
    assert.ok(csp.includes("default-src 'self'"), csp);
    assert.ok(csp.includes("script-src 'self';"), csp);
    assert.ok(!/script-src[^;]*(unsafe-inline|unsafe-eval)/.test(csp), csp);
    assert.ok(csp.includes("object-src 'none'"), csp);
    assert.ok(csp.includes("base-uri 'self'"), csp);
    assert.ok(csp.includes("frame-ancestors 'none'"), csp);
    assert.ok(csp.includes("frame-src 'self' blob: http://127.0.0.1:* https://127.0.0.1:* http://localhost:* https://localhost:* http://127.0.0.1:8799 https://127.0.0.1:8799 https://preview.dev.example:8443"), csp);
    assert.ok(!csp.includes('bad.example'), csp);
    assert.ok(!csp.includes('[::1]'), csp);
    assert.ok(!csp.includes('[fe80::1]'), csp);
    assert.ok(!csp.includes('cred.example'), csp);
    assert.ok(!csp.includes('wildcard.example'), csp);
    assert.ok(!csp.includes('javascript:'), csp);
    assert.equal(res.headers.get('x-content-type-options'), 'nosniff');
    assert.equal(res.headers.get('x-frame-options'), 'DENY');
    assert.equal(res.headers.get('referrer-policy'), 'no-referrer');
  }

  // /api/preview-policy mirrors the daemon CSP allowlist for both permanent and read-only link tokens.
  const policyPerm = await req('/api/preview-policy', TOKEN);
  assert.equal(policyPerm.status, 200);
  assert.deepEqual(await policyPerm.json(), {
    loopback: true,
    previewPort: 8799,
    allowedOrigins: ['https://preview.dev.example:8443'],
  });
  const issued = await (await req('/api/auth/link-tokens', TOKEN, { method: 'POST', body: JSON.stringify({}) })).json() as { token: string };
  const policyLink = await req('/api/preview-policy', issued.token);
  assert.equal(policyLink.status, 200);
  assert.deepEqual(await policyLink.json(), {
    loopback: true,
    previewPort: 8799,
    allowedOrigins: ['https://preview.dev.example:8443'],
  });
  assert.equal((await req('/api/preview-policy', undefined)).status, 401);

  assert.deepEqual(
    normalizePreviewOrigins('https://a.example:3000, http://[::1]:5173 https://b.example https://bad.example/p http://u:p@c.example'),
    ['https://a.example:3000', 'https://b.example'],
  );

  // IPv6 host headers cannot be represented as valid CSP3 host-source literals.
  const ipv6HostCsp = workbenchSpaCsp('[::1]:4800', 8799, ['http://[::1]:5173']);
  assert.ok(!ipv6HostCsp.includes('[::1]'), ipv6HostCsp);

  const assetRes = await fetch(base + '/bootstrap.js');
  assert.equal(assetRes.status, 200);
  assert.equal(assetRes.headers.get('x-content-type-options'), 'nosniff');
  assert.equal(assetRes.headers.get('content-security-policy'), null);

  // Malformed URI encoding returns 400 cleanly instead of throwing 500.
  assert.equal((await fetch(base + '/%E0%A4%A')).status, 400);

  // Malicious Host header must never inject extra directives into CSP.
  const hostileCsp = workbenchSpaCsp("evil.example; script-src 'unsafe-inline'", 8799);
  assert.ok(!hostileCsp.includes('evil.example'), hostileCsp);
  assert.ok(!/script-src[^;]*unsafe-inline/.test(hostileCsp), hostileCsp);

  // Explicit opt-in frameAncestors: default stays 'none' + X-Frame-Options: DENY; wildcards/invalid fail closed.
  assert.match(workbenchSpaCsp('127.0.0.1:4800', 8799, [], ['*', 'javascript:alert(1)', 'https://bad.example/path']), /frame-ancestors 'none'/);
  const optedInCsp = workbenchSpaCsp('127.0.0.1:4800', 8799, [], ['https://embed-host.example', 'http://127.0.0.1:4173']);
  assert.match(optedInCsp, /frame-ancestors 'self' http:\/\/127\.0\.0\.1:4173 https:\/\/embed-host\.example(?:;|$)/);

  // Real HTTP server response with explicit frameAncestors emits CSP frame-ancestors and omits X-Frame-Options: DENY.
  const embedServer = createHttpServer({
    manager,
    token: TOKEN,
    webDir,
    version: 'test',
    frameAncestors: ['http://127.0.0.1:4173', '*'],
  });
  await new Promise<void>((r) => embedServer.listen(0, '127.0.0.1', r));
  try {
    const embedBase = `http://127.0.0.1:${(embedServer.address() as AddressInfo).port}`;
    const embedRes = await fetch(embedBase + '/');
    assert.equal(embedRes.status, 200);
    assert.equal(embedRes.headers.get('x-frame-options'), null, 'opted-in frameAncestors must not send contradictory X-Frame-Options: DENY');
    const embedCsp = embedRes.headers.get('content-security-policy') ?? '';
    const frameAncestorsDirective = embedCsp.split(';').map((part) => part.trim()).find((part) => part.startsWith('frame-ancestors '));
    assert.equal(frameAncestorsDirective, "frame-ancestors 'self' http://127.0.0.1:4173", 'wildcards are rejected fail-closed');
  } finally {
    await new Promise<void>((r) => embedServer.close(() => r()));
  }
});
