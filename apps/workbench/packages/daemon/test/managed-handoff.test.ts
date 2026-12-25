import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { proxyToCore } from '../src/adapters/loopx/proxy.js';

test('managed handoff requires a local owner and does not change ordinary session access', async ctx => {
  const run = async (server: Server) => {
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
    ctx.after(() => { server.close(); });
    return 'http://127.0.0.1:' + (server.address() as AddressInfo).port;
  };
  const received: string[] = [];
  const historyHeaders: unknown[] = [];
  const coreUrl = new URL(await run(createServer((req, res) => {
    assert.equal(req.headers.authorization, undefined);
    if (req.url === '/api/chat/todo/returns?offset=0') historyHeaders.push(req.headers['x-loopx-local-owner']);
    if (req.url === '/api/chat/todo/handoff') assert.equal(req.headers['x-loopx-local-owner'], '1');
    received.push(req.url!);
    res.writeHead(409).end();
  })));
  const dir = mkdtempSync(join(tmpdir(), 'workbench-managed-'));
  const linkTokens = new LinkTokens(dir);
  ctx.after(async () => { await linkTokens.flush(); rmSync(dir, { recursive: true, force: true }); });
  const { token: reader } = await linkTokens.issue();
  const { token: operator } = await linkTokens.issue(1, 'operator');
  const token = randomUUID();
  const remote = ctx.mock.fn(() => { throw new Error('unexpected remote handoff'); });
  const options = { token, coreUrl, linkTokens, version: 'test', webDir: null, manager: {},
    hosts: { proxy: remote } } as unknown as Parameters<typeof createHttpServer>[0];
  const hub = await run(createHttpServer(options));
  const node = await run(createHttpServer({ ...options, trusted: true }));
  const session = '/api/chat/sessions/member';
  const handoff = session + '/managed-handoff';
  const path = '/api/loopx' + handoff;
  const post = async (url: string, bearer?: string) => (await fetch(url, {
    method: 'POST', headers: bearer ? { Authorization: 'Bearer ' + bearer } : {}, body: '{}',
  })).status;
  for (const link of [reader, operator]) {
    assert.equal(await post(hub + path, link), 403);
    assert.equal(await post(hub + path + '/?view=current', link), 403);
  }
  assert.equal(await post(node + path), 403);
  assert.equal(await post(node + path, token), 403);
  assert.equal(await post(hub + '/api/hosts/other/proxy' + path.slice(4), token), 403);
  const attached = '/api/loopx/agent-handoff/thread/managed-handoff';
  assert.equal(await post(node + attached, token), 403);
  assert.equal(await post(hub + attached, operator), 403);
  assert.equal(await post(hub + '/api/hosts/other/proxy' + attached.slice(4), token), 403);
  const preview = '/api/loopx/api/chat/todo/handoff';
  const read = async (url: string, bearer: string) =>
    (await fetch(url, { headers: { Authorization: 'Bearer ' + bearer } })).status;
  for (const link of [reader, operator]) {
    assert.equal(await read(hub + preview + '?goal_id=book', link), 403);
    assert.equal(await read(hub + preview + ';view', link), 403);
    assert.equal(await post(hub + preview, link), 403);
  }
  assert.equal(await read(node + preview, token), 403);
  assert.equal(await read(hub + '/api/hosts/other/proxy' + preview.slice(4), token), 403);
  const history = '/api/loopx/api/chat/todo/returns';
  const get = async (url: string, bearer: string) => (await fetch(url, {
    headers: { Authorization: 'Bearer ' + bearer, 'X-LoopX-Local-Owner': '1' },
  })).status;
  for (const link of [reader, operator]) {
    assert.equal(await get(hub + history + '?offset=0', link), 403);
    assert.equal(await get(hub + history + ';view', link), 403);
  }
  assert.equal(await get(node + history, token), 403);
  assert.equal(await get(hub + '/api/hosts/other/proxy' + history.slice(4), token), 403);
  const external = await run(createHttpServer({ ...options, coreUrl: new URL('https://localhost') }));
  assert.equal(await get(external + history, token), 403);
  const requestInventory = '/api/loopx/api/chat/request-inventory';
  const requestControl = '/api/loopx/api/chat/request-control';
  for (const route of [requestInventory, requestControl]) {
    for (const link of [reader, operator]) {
      assert.equal(await get(hub + route + '?session_id=s1', link), 403);
      assert.equal(await get(hub + route + ';view', link), 403);
    }
    assert.equal(await get(node + route, token), 403);
    assert.equal(await get(hub + '/api/hosts/other/proxy' + route.slice(4), token), 403);
    assert.equal(await get(external + route, token), 403);
  }
  for (const link of [reader, operator]) {
    assert.equal(await post(hub + requestControl, link), 403);
  }
  assert.equal(await post(node + requestControl, token), 403);
  assert.equal(await post(external + requestControl, token), 403);
  const reports = '/api/loopx/api/chat/goal-results';
  for (const suffix of ['', '/todo_book', '/todo_book/', ';view', '/todo_book;view']) {
    const route = reports + suffix + '?goal_id=book';
    for (const link of [reader, operator]) assert.equal(await get(hub + route, link), 403);
    assert.equal(await get(node + route, token), 403);
    assert.equal(await get(hub + '/api/hosts/other/proxy' + route.slice(4), token), 403);
    assert.equal(await get(external + route, token), 403);
  }
  assert.equal(remote.mock.callCount(), 0);
  const bare = await run(createServer((req, res) => void proxyToCore(req, res, handoff, '', coreUrl)));
  assert.equal(await post(bare), 403);
  assert.deepEqual(received, []);
  assert.equal(await post(hub + path, token), 409);
  assert.equal(await post(hub + '/api/loopx' + session + '/turns', operator), 409);
  assert.equal(await read(hub + preview, token), 409);
  assert.equal(await post(hub + preview, token), 409);
  assert.equal(await read(hub + history + '?offset=0', token), 409);
  assert.equal(await read(hub + requestInventory + '?session_id=s1', token), 409);
  assert.equal(await read(hub + requestControl + '?request_id=r1', token), 409);
  assert.equal(await post(hub + requestControl, token), 409);
  assert.equal(await read(hub + reports + '?goal_id=book', token), 409);
  assert.equal(await read(hub + reports + '/todo_book?goal_id=book', token), 409);
  assert.deepEqual(historyHeaders, ['1']);
  assert.deepEqual(received, [handoff, session + '/turns', '/api/chat/todo/handoff', '/api/chat/todo/handoff',
    '/api/chat/todo/returns?offset=0', '/api/chat/request-inventory?session_id=s1',
    '/api/chat/request-control?request_id=r1', '/api/chat/request-control',
    '/api/chat/goal-results?goal_id=book', '/api/chat/goal-results/todo_book?goal_id=book']);
});
