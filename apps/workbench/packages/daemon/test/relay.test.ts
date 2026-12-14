import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer, request, type Server } from 'node:http';
import { connect, type AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHttpServer } from '../src/http.js';
import { HostRegistry, type HostInfo } from '../src/hosts.js';
import { MAX_WS_PUSH_BYTES, type RelayTaskSpec } from '../src/relay.js';
import { RelayClient } from '../src/relay-client.js';
import type { ThreadManager } from '../src/threads.js';
import WebSocket from 'ws';

const TOKEN = 'hub-token-0123456789';
const auth = { Authorization: `Bearer ${TOKEN}` };

let root: string;
let hosts: HostRegistry;
let hubServer: Server;
let hubBase: string;
let wsServer: Server;
/** The other machine's daemon: a plain server on its private socket, enough to answer what is relayed. */
let nodeServer: Server;
let nodeSocket: string;
let client: RelayClient | null = null;
/** Set when the node saw its event stream closed by the far end. */
let streamClosed = false;

async function waitFor<T>(fn: () => Promise<T | null | undefined | false> | T | null | undefined | false, timeoutMs = 10_000): Promise<T> {
  const start = Date.now();
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() - start > timeoutMs) throw new Error('timed out waiting');
    await new Promise((r) => setTimeout(r, 25));
  }
}

const listHosts = async (): Promise<HostInfo[]> => (await fetch(`${hubBase}/api/hosts`, { headers: auth })).json() as Promise<HostInfo[]>;

before(async () => {
  root = mkdtempSync(join(tmpdir(), 'loochat-relay-'));
  nodeSocket = join(root, 'node.sock');
  nodeServer = createServer((req, res) => {
    if (req.url === '/api/health') return void res.end(JSON.stringify({ ok: true, version: 'node-test' }));
    if (req.url === '/api/agents') return void res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify([{ id: 'pi', seen: req.headers.authorization ?? null }]));
    if (req.url === '/api/echo' && req.method === 'POST') {
      const chunks: Buffer[] = [];
      req.on('data', (c: Buffer) => chunks.push(c));
      req.on('end', () => res.writeHead(201, { 'Content-Type': 'application/octet-stream', 'x-node': 'yes' }).end(Buffer.concat(chunks)));
      return;
    }
    if (req.url === '/api/stream') {
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      res.write('data: first\n\n');
      res.on('close', () => (streamClosed = true));
      return;
    }
    res.writeHead(404, { 'Content-Type': 'application/json' }).end(JSON.stringify({ error: 'not here' }));
  });
  // The desktop's WebSocket stands in as an echo of raw bytes after a 101.
  nodeServer.on('upgrade', (req, socket) => {
    socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: echo\r\nConnection: Upgrade\r\nx-path: ${req.url}\r\n\r\n`);
    socket.pipe(socket);
  });
  await new Promise<void>((r) => nodeServer.listen(nodeSocket, r));

  hosts = new HostRegistry({ file: join(root, 'hosts.json') });
  // The hub's own threads are not what this is about; the routes under test never reach them.
  hubServer = createHttpServer({ manager: {} as ThreadManager, hosts, token: TOKEN, webDir: null, version: 'hub-test' });
  await new Promise<void>((r) => hubServer.listen(0, '127.0.0.1', r));
  // A WebSocket route that passes on to a machine, as the hub's desktop route does.
  wsServer = createServer();
  wsServer.on('upgrade', (req, socket, head) => {
    const m = /^\/test-ws\/([^/]+)$/.exec(req.url ?? '');
    if (!m || !hosts.upgrade(m[1], '/api/desktop/vnc', req, socket, head)) socket.destroy();
  });
  await new Promise<void>((r) => wsServer.listen(0, '127.0.0.1', r));
  hubBase = `http://127.0.0.1:${(hubServer.address() as AddressInfo).port}`;
});

after(async () => {
  client?.stop();
  hosts.dispose();
  hubServer.closeAllConnections();
  nodeServer.closeAllConnections();
  wsServer.closeAllConnections();
  await new Promise((r) => wsServer.close(r));
  await new Promise((r) => hubServer.close(r));
  await new Promise((r) => nodeServer.close(r));
  rmSync(root, { recursive: true, force: true });
});

let machine: HostInfo & { token: string };

test('adding a relay machine returns a join token once and keeps only its hash', async () => {
  const res = await fetch(`${hubBase}/api/hosts`, { method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: JSON.stringify({ label: 'Build box' }) });
  assert.equal(res.status, 201);
  machine = (await res.json()) as HostInfo & { token: string };
  assert.equal(machine.id, 'build-box');
  assert.equal(machine.status, 'offline');
  assert.equal(machine.code, 'not_joined');
  assert.match(machine.token, /^build-box\.[A-Za-z0-9_-]{40,}$/);
  const saved = readFileSync(join(root, 'hosts.json'), 'utf8');
  assert.ok(!saved.includes(machine.token.split('.')[1]), 'the secret is not written down');
  assert.ok((await listHosts()).every((h) => !('token' in h)));
});

test('a machine that is not connected is refused at once, not after a timeout', async () => {
  const res = await fetch(`${hubBase}/api/hosts/build-box/proxy/agents`, { headers: auth });
  assert.equal(res.status, 502);
  assert.equal(((await res.json()) as { code: string }).code, 'host_offline');
});

test('a wrong join token cannot connect or claim work, and a join token is not the hub token', async () => {
  const bad = new RelayClient({ hubUrl: hubBase, token: 'build-box.wrong', socket: nodeSocket, version: 'x', retryMs: 60_000 });
  bad.start();
  await waitFor(() => bad.error);
  assert.match(bad.error!, /does not know/);
  bad.stop();
  assert.equal((await fetch(`${hubBase}/api/relay/poll`, { method: 'POST', headers: { Authorization: 'Bearer build-box.wrong' } })).status, 401);
  assert.equal((await fetch(`${hubBase}/api/hosts`, { headers: { Authorization: `Bearer ${machine.token}` } })).status, 401);
});

test('the machine connects out and comes online with its version and name', async () => {
  client = new RelayClient({ hubUrl: hubBase, token: machine.token, socket: nodeSocket, version: 'node-test', retryMs: 50 });
  client.start();
  const online = await waitFor(async () => (await listHosts()).find((h) => h.id === 'build-box' && h.status === 'online'));
  assert.equal(online.version, 'node-test');
  assert.ok(online.target);
});

test('requests pass through without the hub token, bodies and headers both ways', async () => {
  const agents = await fetch(`${hubBase}/api/hosts/build-box/proxy/agents`, { headers: auth });
  assert.equal(agents.status, 200);
  assert.deepEqual(await agents.json(), [{ id: 'pi', seen: null }]);

  const big = Buffer.alloc(3 * 1024 * 1024, 7);
  const echo = await fetch(`${hubBase}/api/hosts/build-box/proxy/echo`, { method: 'POST', headers: auth, body: big });
  assert.equal(echo.status, 201);
  assert.equal(echo.headers.get('x-node'), 'yes');
  assert.ok(Buffer.from(await echo.arrayBuffer()).equals(big));

  const missing = await fetch(`${hubBase}/api/hosts/build-box/proxy/nothing`, { headers: auth });
  assert.equal(missing.status, 404);
});

test('an event stream arrives as it is written, and closing it closes it on the machine', async () => {
  streamClosed = false;
  const controller = new AbortController();
  const res = await fetch(`${hubBase}/api/hosts/build-box/proxy/stream`, { headers: auth, signal: controller.signal });
  assert.equal(res.headers.get('content-type'), 'text/event-stream');
  const reader = res.body!.getReader();
  const { value } = await reader.read();
  assert.equal(Buffer.from(value!).toString(), 'data: first\n\n');
  controller.abort();
  await waitFor(() => streamClosed);
});

test('call and exec reach the machine for collaboration', async () => {
  assert.deepEqual(await hosts.call('build-box', 'GET', '/api/agents'), [{ id: 'pi', seen: null }]);
  await assert.rejects(hosts.call('build-box', 'GET', '/api/nothing'), /not here/);
  const run = await hosts.exec('build-box', 'read -r line; printf "got %s" "$line"; echo oops >&2; exit 3', { input: 'hello\n' });
  assert.equal(run.stdout.toString(), 'got hello');
  assert.equal(run.stderr.trim(), 'oops');
  assert.equal(run.code, 3);
  await assert.rejects(hosts.exec('build-box', 'head -c 5000 /dev/zero', { maxBytes: 1000 }), /more than/);
});

test('a WebSocket upgrade is tunnelled byte for byte', async () => {
  const port = (wsServer.address() as AddressInfo).port;
  const socket = connect(port, '127.0.0.1');
  socket.write('GET /test-ws/build-box HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: echo\r\n\r\n');
  let got = '';
  socket.on('data', (c: Buffer) => {
    got += c.toString();
    if (got.includes('\r\n\r\n') && !got.includes('ping')) socket.write('ping');
  });
  await waitFor(() => got.includes('ping'));
  assert.match(got, /^HTTP\/1.1 101/);
  assert.match(got, /x-path: \/api\/desktop\/vnc/);
  socket.destroy();
});

test('the machine reconnects after the hub drops it, and removing it shuts it out', async () => {
  // Cut the machine's connection from the hub's side, as the hub shutting down does.
  const before = client!.connections;
  hosts.dispose();
  await waitFor(() => client!.connections > before);
  await waitFor(async () => (await listHosts()).find((h) => h.id === 'build-box' && h.status === 'online'));
  const res = await new Promise<number>((resolve) => {
    request(`${hubBase}/api/hosts/build-box/proxy/agents`, { headers: auth }, (r) => (r.resume(), resolve(r.statusCode ?? 0))).end();
  });
  assert.equal(res, 200);

  assert.equal((await fetch(`${hubBase}/api/hosts/build-box`, { method: 'DELETE', headers: auth })).status, 204);
  assert.equal((await fetch(`${hubBase}/api/relay/poll`, { method: 'POST', headers: { Authorization: `Bearer ${machine.token}` } })).status, 401);
  await waitFor(() => client!.status !== 'online');
});

test('direct WS task push eliminates steady-state poll RTTs, reuses keep-alive connections, and falls back for oversized tasks', async () => {
  const added = (await (await fetch(`${hubBase}/api/hosts`, {
    method: 'POST',
    headers: { ...auth, 'Content-Type': 'application/json' },
    body: JSON.stringify({ label: 'Fast box' }),
  })).json()) as HostInfo & { token: string };

  let pollCount = 0;
  const resultRemotePorts = new Set<number>();
  const observer = (req: import('node:http').IncomingMessage) => {
    if (req.url === '/api/relay/poll') pollCount += 1;
    if (req.url?.startsWith('/api/relay/tasks/') && req.url.endsWith('/result') && req.socket.remotePort) {
      resultRemotePorts.add(req.socket.remotePort);
    }
  };
  hubServer.on('request', observer);

  const fastClient = new RelayClient({ hubUrl: hubBase, token: added.token, socket: nodeSocket, version: 'node-fast', retryMs: 50 });
  try {
    fastClient.start();
    await waitFor(async () => (await listHosts()).find((h) => h.id === added.id && h.status === 'online'));
    // Wait briefly for the initial connect drain poll to settle before measuring steady state.
    await new Promise((r) => setTimeout(r, 80));
    const pollsAfterConnect = pollCount;

    for (let i = 0; i < 4; i++) {
      const res = await fetch(`${hubBase}/api/hosts/${added.id}/proxy/agents`, { headers: auth });
      assert.equal(res.status, 200);
      assert.deepEqual(await res.json(), [{ id: 'pi', seen: null }]);
    }
    assert.equal(pollCount, pollsAfterConnect, 'steady-state direct-pushed requests perform zero /api/relay/poll round-trips');
    assert.ok(resultRemotePorts.size < 4, `expected keep-alive socket reuse across 4 result posts, saw ${resultRemotePorts.size} distinct ports`);

    // Oversized task spec (> MAX_WS_PUSH_BYTES) falls back to wakeup + /api/relay/poll without failing the WS frame cap.
    const bigInput = 'a'.repeat(MAX_WS_PUSH_BYTES + 4096);
    const run = await hosts.exec(added.id, 'wc -c', { input: bigInput });
    assert.equal(run.code, 0);
    assert.equal(Number(run.stdout.toString().trim()), bigInput.length);
    assert.ok(pollCount > pollsAfterConnect, 'oversized task fell back to /api/relay/poll');
  } finally {
    hubServer.off('request', observer);
    fastClient.stop();
    await fetch(`${hubBase}/api/hosts/${added.id}`, { method: 'DELETE', headers: auth });
  }
});

test('replacing a relay retires only daemon reads pushed on the old socket', async () => {
  const box = hosts.add({ label: 'Disconnect' });
  const headers = { Authorization: `Bearer ${box.token}` };
  const url = `${hubBase.replace(/^http/, 'ws')}/api/relay/connect`;
  const ws = new WebSocket(url, { headers });
  let successor: WebSocket | undefined;
  const ids = new Map<string, string>();
  ws.on('message', raw => {
    const { tasks } = JSON.parse(String(raw)) as { tasks?: RelayTaskSpec[] };
    for (const task of tasks ?? []) if (task.kind === 'http') ids.set(task.path, task.id);
  });
  const reply = async (path: string) => {
    assert.ok(ids.has(path));
    const result = await fetch(`${hubBase}/api/relay/tasks/${ids.get(path)}/result`, {
      method: 'POST', headers: { ...headers, 'x-relay-status': '200' }, body: '{"ok":true}',
    });
    await result.arrayBuffer();
    return result.status;
  };
  try {
    ws.on('open', () => ws.send(JSON.stringify({ type: 'hello', push: true })));
    const current = () => hosts.list().find(h => h.id === box.id);
    await waitFor(() => current()?.status === 'online');
    // Hold all replies across loss of the control socket, just after direct dispatch.
    const read = hosts.call(box.id, 'GET', '/api/threads/member').catch(error => error);
    const write = hosts.call(box.id, 'POST', '/api/threads/member/cancel');
    const withBody = hosts.call(box.id, 'GET', '/api/query', { q: 1 });
    const browser = fetch(`${hubBase}/api/hosts/${box.id}/proxy/agents`, { headers: auth });
    await waitFor(() => ids.size === 4);
    // Reconnect before the hub observes the close. This node uses HTTP polling.
    const next = new WebSocket(url, { headers });
    successor = next;
    next.on('open', () => next.send(JSON.stringify({ type: 'hello', version: 'next' })));
    await waitFor(() => current()?.version === 'next' && ws.readyState === WebSocket.CLOSED);
    const polled = hosts.call(box.id, 'GET', '/api/threads/next');
    const poll = await fetch(`${hubBase}/api/relay/poll`, { method: 'POST', headers });
    const { tasks } = await poll.json() as { tasks: RelayTaskSpec[] };
    assert.equal(tasks.length, 1);
    assert.ok(tasks[0].kind === 'http' && tasks[0].path === '/api/threads/next');
    ids.set(tasks[0].path, tasks[0].id);
    next.terminate();
    await waitFor(() => current()?.status === 'offline');

    const late = await reply('/api/threads/member');
    assert.equal(await reply('/api/threads/member/cancel'), 204);
    assert.equal(await reply('/api/query'), 204);
    assert.equal(await reply('/api/agents'), 204);
    assert.equal(await reply('/api/threads/next'), 204);
    assert.deepEqual(await polled, { ok: true });
    assert.deepEqual(await write, { ok: true });
    assert.deepEqual(await withBody, { ok: true });
    assert.deepEqual(await (await browser).json(), { ok: true });
    assert.equal(late, 404, 'the stale read result can no longer settle the request');
    assert.equal((await read).details?.code, 'host_offline');
  } finally {
    successor?.terminate();
    ws.terminate();
    hosts.remove(box.id);
  }
});

test('legacy nodes without push capability still receive wakeup nudges and claim via poll', async () => {
  const added = (await (await fetch(`${hubBase}/api/hosts`, {
    method: 'POST',
    headers: { ...auth, 'Content-Type': 'application/json' },
    body: JSON.stringify({ label: 'Legacy box' }),
  })).json()) as HostInfo & { token: string };

  const wsUrl = `${hubBase.replace(/^http/, 'ws')}/api/relay/connect`;
  const ws = new WebSocket(wsUrl, { headers: { Authorization: `Bearer ${added.token}` }, perMessageDeflate: false });
  const receivedTypes: string[] = [];
  try {
    await new Promise<void>((resolve, reject) => {
      ws.once('open', () => {
        ws.send(JSON.stringify({ type: 'hello', version: 'legacy-node', hostname: 'legacy' }));
        resolve();
      });
      ws.once('error', reject);
    });
    await waitFor(async () => (await listHosts()).find((h) => h.id === added.id && h.status === 'online'));

    const wakeupSeen = new Promise<void>((resolve) => {
      ws.on('message', (raw) => {
        const msg = JSON.parse(String(raw)) as { type?: string };
        if (msg.type) receivedTypes.push(msg.type);
        if (msg.type === 'wakeup') resolve();
      });
    });

    const pendingReq = fetch(`${hubBase}/api/hosts/${added.id}/proxy/agents`, { headers: auth });
    await wakeupSeen;
    assert.deepEqual(receivedTypes, ['wakeup'], 'legacy node gets wakeup nudge instead of direct task push');

    const pollRes = await fetch(`${hubBase}/api/relay/poll`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${added.token}` },
    });
    assert.equal(pollRes.status, 200);
    const { tasks } = (await pollRes.json()) as { tasks: Array<{ id: string }> };
    assert.equal(tasks.length, 1);

    const postRes = await fetch(`${hubBase}/api/relay/tasks/${tasks[0]!.id}/result`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${added.token}`,
        'x-relay-status': '200',
        'x-relay-headers': Buffer.from(JSON.stringify({ 'content-type': 'application/json' })).toString('base64'),
      },
      body: JSON.stringify([{ id: 'legacy-ok' }]),
    });
    assert.equal(postRes.status, 204);

    const clientRes = await pendingReq;
    assert.equal(clientRes.status, 200);
    assert.deepEqual(await clientRes.json(), [{ id: 'legacy-ok' }]);
  } finally {
    ws.terminate();
    await fetch(`${hubBase}/api/hosts/${added.id}`, { method: 'DELETE', headers: auth });
  }
});

test('18+ concurrent open SSE streams never starve short HTTP requests or poll fallback while short replies still reuse keep-alive sockets', async () => {
  const added = (await (await fetch(`${hubBase}/api/hosts`, {
    method: 'POST',
    headers: { ...auth, 'Content-Type': 'application/json' },
    body: JSON.stringify({ label: 'Stream box' }),
  })).json()) as HostInfo & { token: string };

  const controllers: AbortController[] = [];
  const shortResultPorts = new Set<number>();
  let observeShortResults = false;
  const observer = (req: import('node:http').IncomingMessage) => {
    if (observeShortResults && req.url?.startsWith('/api/relay/tasks/') && req.url.endsWith('/result') && req.socket.remotePort) {
      shortResultPorts.add(req.socket.remotePort);
    }
  };
  hubServer.on('request', observer);

  const streamClient = new RelayClient({ hubUrl: hubBase, token: added.token, socket: nodeSocket, version: 'node-stream', retryMs: 50 });
  try {
    streamClient.start();
    await waitFor(async () => (await listHosts()).find((h) => h.id === added.id && h.status === 'online'));

    // Hold 18 concurrent SSE streams open (exceeding the old maxSockets: 16 cap).
    const opened = await Promise.all(Array.from({ length: 18 }, async () => {
      const controller = new AbortController();
      controllers.push(controller);
      const res = await fetch(`${hubBase}/api/hosts/${added.id}/proxy/stream`, { headers: auth, signal: controller.signal });
      assert.equal(res.status, 200);
      assert.equal(res.headers.get('content-type'), 'text/event-stream');
      const reader = res.body!.getReader();
      const { value } = await reader.read();
      assert.equal(Buffer.from(value!).toString(), 'data: first\n\n');
      return reader;
    }));
    assert.equal(opened.length, 18);

    // While all 18 SSE streams remain open, consecutive short HTTP requests complete immediately and reuse keep-alive sockets.
    observeShortResults = true;
    for (let i = 0; i < 4; i++) {
      const res = await fetch(`${hubBase}/api/hosts/${added.id}/proxy/agents`, { headers: auth, signal: AbortSignal.timeout(5_000) });
      assert.equal(res.status, 200);
      assert.deepEqual(await res.json(), [{ id: 'pi', seen: null }]);
    }
    assert.ok(shortResultPorts.size < 4, `expected keep-alive socket reuse across 4 short replies while 18 SSE streams are open, saw ${shortResultPorts.size} distinct ports`);

    // An oversized exec requiring POST /api/relay/poll also completes immediately without head-of-line blocking.
    const bigInput = 'b'.repeat(MAX_WS_PUSH_BYTES + 4096);
    const run = await hosts.exec(added.id, 'wc -c', { input: bigInput, timeoutMs: 5_000 });
    assert.equal(run.code, 0);
    assert.equal(Number(run.stdout.toString().trim()), bigInput.length);
  } finally {
    hubServer.off('request', observer);
    for (const controller of controllers) controller.abort();
    streamClient.stop();
    await fetch(`${hubBase}/api/hosts/${added.id}`, { method: 'DELETE', headers: auth });
  }
});
