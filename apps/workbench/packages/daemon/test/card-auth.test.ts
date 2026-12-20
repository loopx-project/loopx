import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import type { Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { AttachmentStore } from '../src/attachments.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import {
  CARD_TICKET_PREFIX, CARD_TICKET_TTL_S, SHORT_SESSION_PREFIX, SHORT_SESSION_TTL_S,
  checkShortSessionToken, createOwnerCardUrlSigner, isShortSessionToken, makeCardLinkTicket,
  makeShortSessionToken, tokenMatches, verifyCardLinkTicket,
} from '../src/card-auth.js';
import { createHttpServer, TicketExchangeRateLimit } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const SECRET = 'card-auth-test-secret-0123456789';
const OTHER = 'another-secret-0123456789';
const NOW = 1_700_000_000_000;

test('tickets and sessions are domain separated, expiring, and strict about malformed signatures', () => {
  const ticket = makeCardLinkTicket(SECRET, NOW, 60);
  const session = makeShortSessionToken(SECRET, NOW, 60);
  assert.ok(ticket.startsWith(CARD_TICKET_PREFIX));
  assert.ok(session.token.startsWith(SHORT_SESSION_PREFIX));
  const exp = Math.floor(NOW / 1000) + 60;
  assert.deepEqual(verifyCardLinkTicket(SECRET, ticket, exp * 1000 - 1), { ok: true, exp });
  assert.deepEqual(verifyCardLinkTicket(SECRET, ticket, exp * 1000), { ok: false, reason: 'ticket_expired' });
  assert.equal(verifyCardLinkTicket(OTHER, ticket, NOW).ok, false);
  assert.deepEqual(verifyCardLinkTicket(SECRET, makeCardLinkTicket(SECRET, 0, -1), 0), { ok: false, reason: 'ticket_expired' });
  assert.deepEqual(verifyCardLinkTicket(SECRET, session.token, NOW), { ok: false, reason: 'invalid_ticket' });
  assert.equal(checkShortSessionToken(SECRET, ticket, NOW), null);
  assert.equal(checkShortSessionToken(OTHER, session.token, NOW), null);
  assert.deepEqual(checkShortSessionToken(SECRET, session.token, NOW), { ok: true, expiresAt: session.expiresAt });
  assert.deepEqual(checkShortSessionToken(SECRET, session.token, exp * 1000), { ok: false, reason: 'expired' });
  assert.equal(checkShortSessionToken(SECRET, undefined), null);
  assert.equal(isShortSessionToken(session.token), true);
  assert.equal(isShortSessionToken('wl_not-a-card'), false);
  const sig = session.token.lastIndexOf('.') + 1;
  const tampered = `${session.token.slice(0, sig)}${session.token[sig] === 'A' ? 'B' : 'A'}${session.token.slice(sig + 1)}`;
  assert.equal(checkShortSessionToken(SECRET, tampered, NOW), null);
  for (const malformed of ['', 'ct1.', 'ct1.123', 'ct1.not-a-number.sig', 'ct1.123.sig.extra', 'cs1.123.sig']) {
    assert.equal(verifyCardLinkTicket(SECRET, malformed, NOW).ok, false);
  }
  assert.equal(CARD_TICKET_TTL_S, 86_400);
  assert.equal(SHORT_SESSION_TTL_S, 86_400);
});

test('tokenMatches compares hashes and rejects missing values', () => {
  assert.equal(tokenMatches(SECRET, SECRET), true);
  assert.equal(tokenMatches(`${SECRET}x`, SECRET), false);
  assert.equal(tokenMatches(undefined, SECRET), false);
  assert.equal(tokenMatches('', SECRET), false);
  assert.equal(tokenMatches('anything', ''), false);
});

test('owner URL signing stays in the fragment and rejects cross-origin or invalid URLs', () => {
  const sign = createOwnerCardUrlSigner(SECRET, () => NOW);
  const signed = sign('https://workbench.example/#/thread/abc?x=1', 'https://workbench.example/settings');
  const url = new URL(signed);
  assert.equal(url.origin, 'https://workbench.example');
  assert.equal(url.search, '');
  assert.equal(url.hash.split('?')[0], '#/thread/abc');
  const params = new URLSearchParams(url.hash.slice(url.hash.indexOf('?') + 1));
  assert.equal(params.get('x'), '1');
  assert.match(params.get('auth') ?? '', /^ct1\./);
  assert.equal(verifyCardLinkTicket(SECRET, params.get('auth')!, NOW).ok, true);
  const desk = new URL(sign('http://workbench.example:8080/#/desk?tab=goals', 'http://workbench.example:8080/'));
  assert.equal(desk.hash.split('?')[0], '#/desk');
  assert.equal(desk.searchParams.has('auth'), false);
  assert.ok(new URLSearchParams(desk.hash.slice(desk.hash.indexOf('?') + 1)).has('auth'));
  for (const rejected of ['https://other.example/#/thread/abc', 'http://workbench.example/#/thread/abc', 'javascript:alert(1)', 'not a URL']) {
    assert.equal(sign(rejected, 'https://workbench.example'), rejected);
  }
  assert.equal(sign('https://workbench.example/#/desk', 'bad base'), 'https://workbench.example/#/desk');
  assert.equal(createOwnerCardUrlSigner('')('https://workbench.example/#/desk', 'https://workbench.example'), 'https://workbench.example/#/desk');
});

test('rate limiting is a sliding window with bounded keys and full expiry sweeps', () => {
  let now = 10_000;
  const limiter = new TicketExchangeRateLimit(2, 1000, 3, () => now);
  assert.equal(limiter.allow('a'), true);
  assert.equal(limiter.allow('a'), true);
  assert.equal(limiter.allow('a'), false);
  assert.equal(limiter.allow('b'), true);
  assert.equal(limiter.allow('c'), true);
  assert.equal(limiter.allow('d'), true);
  assert.equal(limiter.size, 3);
  assert.equal(limiter.has('a'), false);
  now += 1001;
  assert.equal(limiter.allow('e'), true);
  assert.equal(limiter.size, 1);
  const large = new TicketExchangeRateLimit(30, 60_000, 1000, () => now);
  for (let i = 0; i < 1000; i++) assert.equal(large.allow(`ip-${i}`), true);
  assert.equal(large.allow('ip-1000'), true);
  assert.equal(large.size, 1000);
  assert.equal(large.has('ip-0'), false);
});

let dataDir = '', workdir = '', base = '';
let store: Store;
let manager: ThreadManager;
let linkTokens: LinkTokens;
const servers = new Set<Server>();

async function listen(trusted = false, token = SECRET): Promise<string> {
  const server = createHttpServer({ manager, linkTokens, token, version: 'test', webDir: null, ...(trusted ? { trusted } : {}) });
  servers.add(server);
  await new Promise<void>(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  const at = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  base ||= at;
  return at;
}

async function api(at: string, path: string, bearer?: string, init: RequestInit = {}): Promise<Response> {
  return fetch(at + path, { ...init, headers: {
    'Content-Type': 'application/json', ...(bearer ? { Authorization: `Bearer ${bearer}` } : {}),
    ...(init.headers as Record<string, string> | undefined),
  } });
}

before(async () => {
  dataDir = mkdtempSync(join(tmpdir(), 'card-auth-data-'));
  workdir = mkdtempSync(join(tmpdir(), 'card-auth-work-'));
  writeFileSync(join(workdir, 'hello.txt'), 'card download');
  const adapters = new Map([['claude', new ClaudeAcpAdapter([process.execPath, resolve('test/fixtures/fake-acp.mjs')])]]);
  store = new Store(dataDir);
  manager = new ThreadManager(store, adapters, new Workdirs([workdir], join(dataDir, 'dirs.json'), join(dataDir, 'scratch')), new AttachmentStore(dataDir));
  linkTokens = new LinkTokens(dataDir);
  await linkTokens.load();
  await listen();
});

after(async () => {
  for (const server of servers) {
    server.closeAllConnections?.();
    await new Promise<void>(resolveClose => server.close(() => resolveClose()));
  }
  await manager.shutdown();
  store.close();
  rmSync(dataDir, { recursive: true, force: true });
  rmSync(workdir, { recursive: true, force: true });
});

test('ticket HTTP route handles method, expiry, trust, tokenless hubs, and 429', async () => {
  const method = await api(base, '/api/auth/ticket', undefined, { method: 'GET' });
  assert.equal(method.status, 405);
  assert.equal(method.headers.get('allow'), 'POST');
  assert.equal(method.headers.get('cache-control'), 'no-store');
  const expired = makeCardLinkTicket(SECRET, Date.now() - (CARD_TICKET_TTL_S + 1) * 1000);
  const expiredRes = await api(base, '/api/auth/ticket', undefined, { method: 'POST', body: JSON.stringify({ ticket: expired }) });
  assert.equal(expiredRes.status, 401);
  assert.equal(expiredRes.headers.get('cache-control'), 'no-store');
  assert.deepEqual(await expiredRes.json(), { error: 'ticket_expired' });
  const invalidRes = await api(base, '/api/auth/ticket', undefined, { method: 'POST', body: JSON.stringify({ ticket: 'ct1.invalid' }) });
  assert.equal(invalidRes.status, 401);
  assert.deepEqual(await invalidRes.json(), { error: 'invalid_ticket' });
  const trusted = await listen(true);
  const trustedRes = await api(trusted, '/api/auth/ticket', undefined, { method: 'POST', body: '{}' });
  assert.equal(trustedRes.status, 404);
  assert.deepEqual(await trustedRes.json(), { error: 'ticket_unavailable' });
  const tokenless = await listen(false, '');
  assert.equal((await api(tokenless, '/api/auth/ticket', undefined, { method: 'POST', body: '{}' })).status, 404);
  const limited = await listen();
  for (let i = 0; i < 30; i++) {
    assert.equal((await api(limited, '/api/auth/ticket', undefined, { method: 'POST', body: '{}' })).status, 401);
  }
  const blocked = await api(limited, '/api/auth/ticket', undefined, { method: 'POST', body: '{}' });
  assert.equal(blocked.status, 429);
  assert.deepEqual(await blocked.json(), { error: 'rate_limited' });
});

test('cs1 sessions allow ordinary operator routes and downloads but remain barred from privileged endpoints', async () => {
  const thread = await manager.createThread({ agent: 'claude', cwd: workdir, title: 'card session' });
  const ticket = makeCardLinkTicket(SECRET);
  const exchanged = await api(base, '/api/auth/ticket', undefined, { method: 'POST', body: JSON.stringify({ ticket }) });
  assert.equal(exchanged.status, 200);
  assert.equal(exchanged.headers.get('cache-control'), 'no-store');
  const session = await exchanged.json() as { token: string; expiresAt: string };
  assert.ok(session.token.startsWith(SHORT_SESSION_PREFIX));
  const kind = await api(base, '/api/auth/kind', session.token);
  assert.deepEqual(await kind.json(), { kind: 'link', linkId: 'card-session', expiresAt: session.expiresAt, scope: 'operator' });
  assert.equal((await api(base, '/api/threads', session.token)).status, 200);
  assert.equal((await api(base, '/api/sections', session.token, { method: 'POST', body: JSON.stringify({ name: 'card operator' }) })).status, 201);
  const download = await api(base, `/api/threads/${thread.id}/download?path=hello.txt`, session.token);
  assert.equal(download.status, 200);
  assert.equal(await download.text(), 'card download');
  for (const [path, method] of [
    ['/api/auth/link-tokens', 'GET'], ['/api/terminals', 'GET'], ['/api/desktop', 'GET'],
    ['/api/hosts/devbox/exec', 'POST'], ['/api/hosts/devbox/proxy/threads', 'GET'],
  ] as const) {
    assert.equal((await api(base, path, session.token, { method, body: method === 'POST' ? '{}' : undefined })).status, 403, `${method} ${path}`);
  }
  const expiredToken = makeShortSessionToken(SECRET, Date.now() - (SHORT_SESSION_TTL_S + 60) * 1000).token;
  const expired = await api(base, '/api/threads', expiredToken);
  assert.equal(expired.status, 401);
  assert.deepEqual(await expired.json(), { error: 'unauthorized', auth_error: 'link_expired' });
  const forged = await api(base, '/api/threads', 'cs1.123.not-a-signature');
  assert.equal(forged.status, 401);
  assert.equal((await forged.json() as { auth_error?: string }).auth_error, undefined);
});
