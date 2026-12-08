import assert from 'node:assert/strict';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import { test } from 'node:test';
import { sessionEnvironment } from '../src/adapters/types.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { StewardDispatchService } from '../src/steward-dispatch.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import {
  OPENVIKING_SCRUB_ENV_KEYS,
  resolveRegistryFallbackRuntimeRoot,
  STEWARD_MEMORY_SCHEMA,
  StewardMemoryService,
} from '../src/steward-memory.js';

interface MockOpenVikingServer {
  url: string;
  store: Map<string, string>;
  requests: Array<{ method: string; path: string; headers: Record<string, string | string[] | undefined> }>;
  setDelayMs(ms: number): void;
  close(): Promise<void>;
}

async function startMockOpenViking(apiKey = 'ov-mock-secret'): Promise<MockOpenVikingServer> {
  const store = new Map<string, string>();
  const requests: MockOpenVikingServer['requests'] = [];
  let delayMs = 0;

  const readBody = (req: IncomingMessage) => new Promise<string>((resolveBody) => {
    let data = '';
    req.setEncoding('utf8');
    req.on('data', chunk => { data += chunk; });
    req.on('end', () => resolveBody(data));
  });

  const server = createServer(async (req: IncomingMessage, res: ServerResponse) => {
    if (delayMs > 0) await new Promise(r => setTimeout(r, delayMs));
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    requests.push({ method: req.method ?? 'GET', path: url.pathname, headers: req.headers });

    if (url.pathname === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', healthy: true, version: '0.5.0' }));
      return;
    }
    if (req.headers['x-api-key'] !== apiKey) {
      res.writeHead(401, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'error', error: 'unauthorized' }));
      return;
    }
    if (url.pathname === '/api/v1/system/status') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: { initialized: true, user: 'steward' } }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/v1/content/write') {
      const body = JSON.parse(await readBody(req)) as { uri: string; content: string };
      store.set(body.uri, body.content);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok' }));
      return;
    }
    if (req.method === 'GET' && url.pathname === '/api/v1/fs/ls') {
      const prefix = `${(url.searchParams.get('uri') ?? '').replace(/\/$/, '')}/`;
      const entries = [...store.keys()]
        .filter(uri => uri.startsWith(prefix))
        .sort()
        .map(uri => ({ uri, name: uri.split('/').pop(), mtime: '2026-12-08T07:00:00Z' }));
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: entries }));
      return;
    }
    if (req.method === 'GET' && url.pathname === '/api/v1/content/read') {
      const uri = url.searchParams.get('uri') ?? '';
      if (!store.has(uri)) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ status: 'error', error: 'not_found' }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: store.get(uri) }));
      return;
    }
    if (req.method === 'DELETE' && url.pathname === '/api/v1/fs') {
      const uri = url.searchParams.get('uri') ?? '';
      store.delete(uri);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok' }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/v1/search/find') {
      const body = JSON.parse(await readBody(req)) as { target_uri: string; score_threshold?: number };
      const base = body.target_uri.replace(/\/$/, '');
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        status: 'ok',
        result: {
          memories: [
            { uri: `${base}/low.md`, score: 0.2, content: 'below threshold' },
            { uri: `${base}/hit.md`, score: 0.78, content: 'prior delegation outcome' },
          ],
        },
      }));
      return;
    }
    res.writeHead(404, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ status: 'error' }));
  });

  await new Promise<void>(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  const addr = server.address();
  assert.ok(addr && typeof addr === 'object');
  return {
    url: `http://127.0.0.1:${addr.port}`,
    store,
    requests,
    setDelayMs(ms: number) { delayMs = ms; },
    close: () => new Promise<void>((resolveClose, reject) => server.close(err => (err ? reject(err) : resolveClose()))),
  };
}

function writeCreds(runtimeRoot: string, serviceUrl: string, apiKey = 'ov-mock-secret') {
  const credDir = join(runtimeRoot, 'machine', 'credentials');
  mkdirSync(credDir, { recursive: true });
  writeFileSync(
    join(credDir, 'steward-openviking.json'),
    JSON.stringify({
      service_url: serviceUrl,
      api_key: apiKey,
      account_id: 'loopx-steward',
      user_id: 'steward',
      pass_actor_peer_id: true,
    }),
    'utf8',
  );
}

test('StewardMemoryService: default-off makes zero requests, persists single-authority schema, supports preference CRUD and delegation recall', async () => {
  const root = mkdtempSync(join(tmpdir(), 'wb-steward-mem-'));
  const mock = await startMockOpenViking();
  try {
    writeCreds(root, mock.url);
    mkdirSync(join(root, 'steward-monitors', 'steward-agent-bind42'), { recursive: true });

    const service = new StewardMemoryService({ runtimeRoot: root });
    // Default-off: ZERO HTTP calls!
    const offState = await service.getState();
    assert.equal(offState.settings.enabled, false);
    assert.equal(offState.health.status, 'disabled');
    assert.equal(offState.actorPeerId, 'steward-bind42');
    assert.equal(await service.recallForTurn({ sessionId: 't1', message: 'clean up legacy module' }), null);
    assert.deepEqual(await service.recallForDispatch(), []);
    assert.equal(mock.requests.length, 0);

    // Enable via single-authority machine/configuration.json (preserving sibling namespaces).
    const configDir = join(root, 'machine');
    mkdirSync(configDir, { recursive: true });
    writeFileSync(
      join(configDir, 'configuration.json'),
      JSON.stringify({ schema_version: 'machine_configuration_v0', namespaces: { unrelated: { keep: true } } }),
      'utf8',
    );
    const saved = service.saveSettings({
      schema_version: STEWARD_MEMORY_SCHEMA,
      enabled: true,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 3,
    });
    assert.equal(saved.enabled, true);
    const persisted = JSON.parse(readFileSync(join(configDir, 'configuration.json'), 'utf8'));
    assert.deepEqual(persisted.namespaces.unrelated, { keep: true });
    assert.equal(persisted.namespaces.steward_memory.schema_version, STEWARD_MEMORY_SCHEMA);

    // Upsert delegation preference & non-delegation preference.
    const afterUpsert = await service.upsertPreference(
      'delegation-refactoring-and-cleanup',
      'Prefer the architecture seat for refactoring and cleanup work; require deletions >= additions.',
    );
    assert.equal(afterUpsert.health.status, 'healthy');
    assert.equal(afterUpsert.health.version, '0.5.0');
    assert.equal(afterUpsert.preferences.length, 1);
    assert.equal(afterUpsert.preferences[0].topic, 'delegation-refactoring-and-cleanup');
    assert.equal(afterUpsert.preferences[0].isDelegation, true);
    // Never leaks URL or API key in view payload.
    assert.equal(JSON.stringify(afterUpsert).includes('ov-mock-secret'), false);
    assert.equal(JSON.stringify(afterUpsert).includes(mock.url), false);

    // Recall on turn: filters score < 0.35 and deduplicates across 5 turns in same session.
    const turn1 = await service.recallForTurn({ sessionId: 'thread-1', message: 'Please plan a cleanup refactor' });
    assert.ok(turn1);
    assert.equal(turn1.status, 'completed');
    assert.equal(turn1.ownerPreferences.length, 1);
    assert.deepEqual(turn1.recalledEvents.map(e => e.eventRef), ['hit.md']);
    const block = service.formatTurnContextBlock(turn1);
    assert.ok(block.includes('delegation-refactoring-and-cleanup'));
    assert.ok(block.includes('<loopx-context kind="steward-memory">'));

    const turn2 = await service.recallForTurn({ sessionId: 'thread-1', message: 'Continue cleanup refactor' });
    assert.ok(turn2);
    assert.deepEqual(turn2.recalledEvents, []);

    // Dispatch recall returns delegation preference cleanly.
    const dispatchPrefs = await service.recallForDispatch();
    assert.equal(dispatchPrefs.length, 1);
    assert.equal(dispatchPrefs[0].topic, 'delegation-refactoring-and-cleanup');

    // auto_recall=false skips /api/v1/search/find while retaining standing preferences.
    service.saveSettings({ ...saved, auto_recall: false });
    const searchCountBefore = mock.requests.filter(r => r.path === '/api/v1/search/find').length;
    const noAuto = await service.recallForTurn({ sessionId: 'thread-2', message: 'Another refactor request' });
    assert.ok(noAuto);
    assert.equal(noAuto.ownerPreferences.length, 1);
    assert.deepEqual(noAuto.recalledEvents, []);
    assert.equal(mock.requests.filter(r => r.path === '/api/v1/search/find').length, searchCountBefore);

    // Delete preference removes it cleanly.
    const afterDelete = await service.deletePreference('delegation-refactoring-and-cleanup');
    assert.equal(afterDelete.preferences.length, 0);
  } finally {
    await mock.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('StewardMemoryService: fallback common_runtime_root resolution, timeout fail-open, and worker env scrubbing', async () => {
  const root = mkdtempSync(join(tmpdir(), 'wb-steward-mem-fb-'));
  const canary = join(root, 'canary');
  const common = join(root, 'common');
  mkdirSync(canary, { recursive: true });
  mkdirSync(common, { recursive: true });
  const mock = await startMockOpenViking();
  try {
    writeCreds(common, mock.url);
    const commonService = new StewardMemoryService({ runtimeRoot: common });
    commonService.saveSettings({
      schema_version: STEWARD_MEMORY_SCHEMA,
      enabled: true,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 1,
    });
    const registryPath = join(common, 'registry.global.json');
    writeFileSync(registryPath, JSON.stringify({ common_runtime_root: common, goals: [] }), 'utf8');

    // Without fallback, canary stays isolated & disabled.
    const isolated = new StewardMemoryService({ runtimeRoot: canary });
    assert.equal(isolated.loadSettings().enabled, false);

    // With bound registry fallback, canary reads common_runtime_root settings & credentials.
    const fb = resolveRegistryFallbackRuntimeRoot(registryPath, canary);
    assert.equal(fb, common);
    const bridged = new StewardMemoryService({ runtimeRoot: canary, fallbackRuntimeRoot: fb });
    assert.equal(bridged.loadSettings().enabled, true);

    // Timeout fails open without throwing or leaking secrets.
    mock.setDelayMs(1500);
    const timedOut = await bridged.recallForTurn({ sessionId: 's-to', message: 'timeout test message' });
    assert.ok(timedOut);
    assert.equal(timedOut.status, 'timeout');
    assert.deepEqual(timedOut.ownerPreferences, []);

    // Worker subprocess environment strictly scrubs all OPENVIKING_* keys.
    const baseEnv: Record<string, string> = {};
    for (const key of OPENVIKING_SCRUB_ENV_KEYS) baseEnv[key] = 'should-not-leak';
    const workerEnv = sessionEnvironment(baseEnv);
    for (const key of OPENVIKING_SCRUB_ENV_KEYS) {
      assert.equal(workerEnv[key], undefined, `${key} must be scrubbed from worker env`);
    }
  } finally {
    await mock.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('Workbench HTTP /api/personal/memory endpoints and StewardDispatchService honor enabled toggle and never leak secrets', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-steward-mem-http-'));
  const runtimeRoot = join(dir, 'runtime');
  const repoDir = join(dir, 'repo');
  mkdirSync(runtimeRoot, { recursive: true });
  mkdirSync(repoDir, { recursive: true });
  const mock = await startMockOpenViking('ov-http-top-secret');
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map(), new Workdirs([repoDir], join(dir, 'roots')), new AttachmentStore(dir));
  manager.personal.stewardMemory = new StewardMemoryService({ runtimeRoot });
  const dispatch = new StewardDispatchService({ store, manager, adapters: new Map() });
  const server = createHttpServer({ manager, token: 'mem-token', webDir: null, version: 'test' });
  await new Promise<void>(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const req = (path: string, method = 'GET', body?: unknown) =>
    fetch(base + path, {
      method,
      headers: { Authorization: 'Bearer mem-token', 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
  try {
    writeCreds(runtimeRoot, mock.url, 'ov-http-top-secret');

    // Disabled by default: GET returns disabled view & zero requests hit OpenViking.
    const resOff = await req('/api/personal/memory');
    assert.equal(resOff.status, 200);
    const bodyOff = await resOff.text();
    assert.equal(bodyOff.includes('ov-http-top-secret'), false);
    assert.equal(bodyOff.includes(mock.url), false);
    const viewOff = JSON.parse(bodyOff) as { settings: { enabled: boolean }; health: { status: string } };
    assert.equal(viewOff.settings.enabled, false);
    assert.equal(viewOff.health.status, 'disabled');
    assert.equal(mock.requests.length, 0);

    // Enable settings via PUT /api/personal/memory/settings.
    const resOn = await req('/api/personal/memory/settings', 'PUT', {
      enabled: true,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 4,
    });
    assert.equal(resOn.status, 200);
    const viewOn = await resOn.json() as { settings: { enabled: boolean; recall_timeout_seconds: number }; health: { status: string } };
    assert.equal(viewOn.settings.enabled, true);
    assert.equal(viewOn.settings.recall_timeout_seconds, 4);
    assert.equal(viewOn.health.status, 'healthy');

    // Upsert delegation preference via PUT /api/personal/memory/preferences/:topic.
    const resPut = await req('/api/personal/memory/preferences/delegation-refactoring-and-cleanup', 'PUT', {
      content: 'Route cleanup refactors to the architecture seat with net-subtraction checks.',
    });
    assert.equal(resPut.status, 200);
    const putBody = await resPut.text();
    assert.equal(putBody.includes('ov-http-top-secret'), false);
    assert.equal(putBody.includes(mock.url), false);
    const viewPut = JSON.parse(putBody) as { preferences: Array<{ topic: string; isDelegation: boolean }> };
    assert.equal(viewPut.preferences.length, 1);
    assert.equal(viewPut.preferences[0].topic, 'delegation-refactoring-and-cleanup');
    assert.equal(viewPut.preferences[0].isDelegation, true);

    // PersonalService.stewardMemoryDigest surfaces the saved preference ONLY for human ('person') turns.
    const digest = await manager.personal.stewardMemoryDigest('thread-demo', 'Please plan a cleanup refactor', 'person');
    assert.ok(digest.includes('delegation-refactoring-and-cleanup'));
    assert.equal(await manager.personal.stewardMemoryDigest('thread-demo', 'External channel message', 'lark'), '');

    // StewardDispatchService.recallDispatchPreferences returns the same delegation preference.
    const dispatchPrefs = await dispatch.recallDispatchPreferences();
    assert.equal(dispatchPrefs.length, 1);
    assert.equal(dispatchPrefs[0].topic, 'delegation-refactoring-and-cleanup');

    // Delete preference via DELETE /api/personal/memory/preferences/:topic.
    const resDel = await req('/api/personal/memory/preferences/delegation-refactoring-and-cleanup', 'DELETE');
    assert.equal(resDel.status, 200);
    const viewDel = await resDel.json() as { preferences: unknown[] };
    assert.equal(viewDel.preferences.length, 0);

    // Disable again -> digest & dispatch recall make zero additional requests.
    await req('/api/personal/memory/settings', 'PUT', {
      enabled: false,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 4,
    });
    const reqCountBefore = mock.requests.length;
    assert.equal(await manager.personal.stewardMemoryDigest('thread-demo', 'Another cleanup task', 'person'), '');
    assert.deepEqual(await dispatch.recallDispatchPreferences(), []);
    assert.equal(mock.requests.length, reqCountBefore);
  } finally {
    await manager.shutdown();
    await new Promise<void>(resolveClose => server.close(() => resolveClose()));
    store.close();
    await mock.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
