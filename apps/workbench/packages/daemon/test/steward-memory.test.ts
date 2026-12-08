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
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import {
  OPENVIKING_SCRUB_ENV_KEYS,
  OV_MEMORY_TYPES,
  resolveRegistryFallbackRuntimeRoot,
  STEWARD_MEMORY_SCHEMA,
  StewardMemoryService,
} from '../src/steward-memory.js';

interface MockOpenVikingServer {
  url: string;
  store: Map<string, { content: string; modTime: string }>;
  requests: Array<{ method: string; path: string; query: string; body?: unknown; headers: Record<string, string | string[] | undefined> }>;
  setDelayMs(ms: number): void;
  close(): Promise<void>;
}

async function startMockOpenViking(apiKey = 'ov-mock-secret'): Promise<MockOpenVikingServer> {
  const store = new Map<string, { content: string; modTime: string }>();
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
    const rawBody = (req.method === 'POST' || req.method === 'PUT') ? await readBody(req) : '';
    const parsedBody = rawBody ? JSON.parse(rawBody) : undefined;
    requests.push({ method: req.method ?? 'GET', path: url.pathname, query: url.search, body: parsedBody, headers: req.headers });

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
      const body = parsedBody as { uri: string; content: string; mode?: string; wait?: boolean };
      // Simulate Vika OV contract: replace on missing file returns 404 -> client falls back to create.
      if (body.mode === 'replace' && !store.has(body.uri)) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ status: 'error', error: 'not_found' }));
        return;
      }
      store.set(body.uri, {
        content: `${body.content}\n\n<!-- MEMORY_FIELDS {"id":1} -->`,
        modTime: '2026-12-08T08:00:00Z',
      });
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok' }));
      return;
    }
    if (req.method === 'GET' && url.pathname === '/api/v1/fs/ls') {
      const prefix = `${(url.searchParams.get('uri') ?? '').replace(/\/$/, '')}/`;
      const entries = [...store.entries()]
        .filter(([uri]) => uri.startsWith(prefix))
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([uri, meta]) => ({ uri, name: uri.split('/').pop(), modTime: meta.modTime }));
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: entries }));
      return;
    }
    if (req.method === 'GET' && url.pathname === '/api/v1/content/read') {
      const uri = url.searchParams.get('uri') ?? '';
      const entry = store.get(uri);
      if (!entry) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ status: 'error', error: 'not_found' }));
        return;
      }
      let text = entry.content;
      const offset = url.searchParams.get('offset');
      const limit = url.searchParams.get('limit');
      if (offset !== null && limit !== null) {
        const lines = text.split('\n');
        text = lines.slice(Number(offset), Number(offset) + Number(limit)).join('\n');
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: text }));
      return;
    }
    if (req.method === 'DELETE' && url.pathname === '/api/v1/fs') {
      const uri = url.searchParams.get('uri') ?? '';
      store.delete(uri);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok' }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/v1/sessions') {
      const body = parsedBody as { session_id: string };
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: { session_id: body.session_id, uri: `viking://user/steward/sessions/${body.session_id}` } }));
      return;
    }
    if (req.method === 'POST' && url.pathname.startsWith('/api/v1/sessions/') && url.pathname.endsWith('/messages')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: { appended: true } }));
      return;
    }
    if (req.method === 'POST' && url.pathname.startsWith('/api/v1/sessions/') && url.pathname.endsWith('/commit')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', result: { archived: true } }));
      return;
    }
    if (req.method === 'GET' && url.pathname.startsWith('/api/v1/sessions/') && url.pathname.endsWith('/context')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        status: 'ok',
        result: {
          latest_archive_overview: 'stale working memory',
          pre_archive_abstracts: ['old'],
          messages: [
            { role: 'user', content: '[from=owner] check status', message_kind: 'message' },
            { role: 'assistant', content: 'checkpoint', message_kind: 'checkpoint' },
          ],
        },
      }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/v1/search/search') {
      const body = parsedBody as { mode?: string };
      if (body.mode === 'context') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          status: 'ok',
          result: {
            entries: [
              { uri: 'viking://user/steward/memories/events/low.md', category: 'events', score: 0.2, text: 'below threshold' },
              { uri: 'viking://user/steward/memories/events/hit.md', category: 'events', score: 0.78, text: 'prior PR triage note' },
            ],
          },
        }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        status: 'ok',
        result: { memories: [{ uri: 'viking://user/steward/memories/events/hit.md', score: 0.85, abstract: 'keyword match' }], total: 1 },
      }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/v1/search/find') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        status: 'ok',
        result: { memories: [{ uri: 'viking://user/steward/memories/events/hit.md', score: 0.9, abstract: 'semantic match' }], total: 1 },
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

test('StewardMemoryService: Vika dual-path writes, three-layer reads, omitted-topics hint, telemetry, and active openviking_* tools', async () => {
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
    assert.equal(await service.recallForTurn({ sessionId: 't1', message: 'check open PRs' }), null);
    assert.equal((await service.syncSessionExchange({ sessionId: 't1', userText: 'hello' })).synced, false);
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

    // Path 2: Generic preference write uses replace -> 404 -> create (both wait=false) & strips MEMORY_FIELDS on readback.
    const afterUpsert = await service.upsertPreference(
      'pr-monitor-strategy-and-mergeability',
      'Prioritize mergeable PRs and report concise daily summaries.',
    );
    assert.equal(afterUpsert.health.status, 'healthy');
    assert.equal(afterUpsert.health.version, '0.5.0');
    assert.equal(afterUpsert.preferences.length, 1);
    assert.equal(afterUpsert.preferences[0].topic, 'pr-monitor-strategy-and-mergeability');
    assert.equal(afterUpsert.preferences[0].content.includes('MEMORY_FIELDS'), false);
    assert.equal(JSON.stringify(afterUpsert).includes('ov-mock-secret'), false);
    assert.equal(JSON.stringify(afterUpsert).includes(mock.url), false);
    const writeCalls = mock.requests.filter(r => r.path === '/api/v1/content/write').map(r => r.body as { mode: string; wait: boolean });
    assert.deepEqual(writeCalls, [
      { ...(writeCalls[0]), mode: 'replace', wait: false },
      { ...(writeCalls[1]), mode: 'create', wait: false },
    ]);

    // Path 1: Session sync locks memory_types=['profile','entities','events'] and skips /control lines.
    const skippedCtrl = await service.syncSessionExchange({ sessionId: 'thread-1', userText: '/status' });
    assert.equal(skippedCtrl.synced, false);
    const synced = await service.syncSessionExchange({
      sessionId: 'thread-1',
      userText: 'Review open PR readiness across repos',
      assistantText: 'Checked 3 repos and surfaced mergeable PRs.',
    });
    assert.equal(synced.synced, true);
    const createReq = mock.requests.find(r => r.method === 'POST' && r.path === '/api/v1/sessions');
    assert.ok(createReq);
    assert.deepEqual((createReq.body as { memory_policy: { memory_types: string[] } }).memory_policy.memory_types, [...OV_MEMORY_TYPES]);

    // Seed an older oversized topic to verify explicit Vika omitted-topics notice.
    mock.store.set(
      'viking://user/steward/peers/steward-bind42/memories/preferences/owner/older-archive-rule.md',
      { content: 'A'.repeat(3100), modTime: '2026-12-01T00:00:00Z' },
    );
    service.clearCache();

    // Layer 1 + Layer 2: context-mode /api/v1/search/search (score>=0.35, dedup_turns=5) + standing preferences + telemetry.
    const turn1 = await service.recallForTurn({ sessionId: 'thread-1', message: 'Check open PR readiness' });
    assert.ok(turn1);
    assert.equal(turn1.status, 'completed');
    assert.equal(turn1.ownerPreferences.length, 1);
    assert.deepEqual(turn1.omittedTopics, ['older-archive-rule']);
    assert.ok(turn1.formattedPreferences.includes('Not shown, older: older-archive-rule. Read them with openviking_read under'));
    assert.deepEqual(turn1.recalledEvents.map(e => e.uri), ['viking://user/steward/memories/events/hit.md']);
    assert.equal(turn1.telemetry.search, 'hits');
    assert.equal(turn1.telemetry.ownerFiles, 1);
    const block = service.formatTurnContextBlock(turn1);
    assert.ok(block.includes('<memory who="owner" type="preferences">'));
    assert.ok(block.includes('[daemon recall:'));
    assert.ok(block.includes('Policy priority:'));
    assert.equal(block.includes('delegation-'), false);

    // Search request used mode='context', score_threshold=0.35, max_tokens=1600, session_id, dedup_turns=5, query_expansion='off'.
    const searchReq = mock.requests.find(r => r.path === '/api/v1/search/search');
    assert.ok(searchReq);
    const sb = searchReq.body as Record<string, unknown>;
    assert.equal(sb.mode, 'context');
    assert.equal(sb.score_threshold, 0.35);
    assert.equal(sb.max_tokens, 1600);
    assert.equal(sb.dedup_turns, 5);
    assert.equal(sb.query_expansion, 'off');
    assert.ok(typeof sb.session_id === 'string' && sb.session_id.length > 0);

    // Deduplicated on turn 2 in same session.
    const turn2 = await service.recallForTurn({ sessionId: 'thread-1', message: 'Check PR readiness again' });
    assert.ok(turn2);
    assert.deepEqual(turn2.recalledEvents, []);
    assert.equal(turn2.telemetry.search, 'none');

    // auto_recall=false skips /api/v1/search/search while retaining standing preferences.
    service.saveSettings({ ...saved, auto_recall: false });
    const searchCountBefore = mock.requests.filter(r => r.path === '/api/v1/search/search').length;
    const noAuto = await service.recallForTurn({ sessionId: 'thread-2', message: 'Another PR check' });
    assert.ok(noAuto);
    assert.equal(noAuto.ownerPreferences.length, 1);
    assert.equal(noAuto.telemetry.search, 'off');
    assert.equal(mock.requests.filter(r => r.path === '/api/v1/search/search').length, searchCountBefore);

    // Layer 3: Core active openviking_* tools.
    assert.ok((await service.openvikingFind({ query: 'PR' })).text.includes('semantic match'));
    assert.ok((await service.openvikingSearch({ query: 'PR', search_type: 'keywords' })).text.includes('keyword match'));
    const listed = await service.openvikingList({ uri: 'viking://user/steward/peers/steward-bind42/memories/preferences/owner' });
    assert.ok(listed.text.includes('pr-monitor-strategy-and-mergeability.md'));
    const readRes = await service.openvikingRead({
      uri: 'viking://user/steward/peers/steward-bind42/memories/preferences/owner/pr-monitor-strategy-and-mergeability.md',
      offset: 0,
      limit: 1,
    });
    assert.equal(readRes.data.lines, 1);
    const ctxRes = await service.readSessionContext({ sessionId: 'thread-1' });
    assert.equal('latest_archive_overview' in ctxRes.data, false);
    assert.equal((ctxRes.data.messages as unknown[]).length, 1);

    // Delete uses DELETE /api/v1/fs?uri=...&recursive=false.
    const afterDelete = await service.deletePreference('pr-monitor-strategy-and-mergeability');
    const delReq = mock.requests.find(r => r.method === 'DELETE' && r.path === '/api/v1/fs');
    assert.ok(delReq && delReq.query.includes('recursive=false'));
    assert.equal(afterDelete.preferences.some(p => p.topic === 'pr-monitor-strategy-and-mergeability'), false);
  } finally {
    await mock.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('StewardMemoryService: fallback common_runtime_root, timeout fail-open, and full OPENVIKING_* worker env scrubbing', async () => {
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

    const isolated = new StewardMemoryService({ runtimeRoot: canary });
    assert.equal(isolated.loadSettings().enabled, false);

    const fb = resolveRegistryFallbackRuntimeRoot(registryPath, canary);
    assert.equal(fb, common);
    const bridged = new StewardMemoryService({ runtimeRoot: canary, fallbackRuntimeRoot: fb });
    assert.equal(bridged.loadSettings().enabled, true);

    mock.setDelayMs(1500);
    const timedOut = await bridged.recallForTurn({ sessionId: 's-to', message: 'timeout test message' });
    assert.ok(timedOut);
    assert.equal(timedOut.status, 'timeout');
    assert.deepEqual(timedOut.ownerPreferences, []);
    assert.equal(timedOut.telemetry.search, 'timeout');

    const baseEnv: Record<string, string> = { OPENVIKING_PLUGIN_PATH: '/wild/plugin', OPENVIKING_CUSTOM_URL: 'http://bad' };
    for (const key of OPENVIKING_SCRUB_ENV_KEYS) baseEnv[key] = 'should-not-leak';
    const workerEnv = sessionEnvironment(baseEnv);
    for (const key of [...OPENVIKING_SCRUB_ENV_KEYS, 'OPENVIKING_PLUGIN_PATH', 'OPENVIKING_CUSTOM_URL']) {
      assert.equal(workerEnv[key], undefined, `${key} must be scrubbed from worker env`);
    }
  } finally {
    await mock.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('Workbench HTTP /api/personal/memory endpoints expose telemetry + generic preferences and never leak secrets', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-steward-mem-http-'));
  const runtimeRoot = join(dir, 'runtime');
  const repoDir = join(dir, 'repo');
  mkdirSync(runtimeRoot, { recursive: true });
  mkdirSync(repoDir, { recursive: true });
  const mock = await startMockOpenViking('ov-http-top-secret');
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map(), new Workdirs([repoDir], join(dir, 'roots')), new AttachmentStore(dir));
  manager.personal.stewardMemory = new StewardMemoryService({ runtimeRoot });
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

    const resOff = await req('/api/personal/memory');
    assert.equal(resOff.status, 200);
    const bodyOff = await resOff.text();
    assert.equal(bodyOff.includes('ov-http-top-secret'), false);
    assert.equal(bodyOff.includes(mock.url), false);
    assert.equal(JSON.parse(bodyOff).health.status, 'disabled');
    assert.equal(mock.requests.length, 0);

    await req('/api/personal/memory/settings', 'PUT', {
      enabled: true,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 4,
    });
    const resPut = await req('/api/personal/memory/preferences/reply-style', 'PUT', {
      content: 'Lead with conclusions and include clickable links.',
    });
    assert.equal(resPut.status, 200);
    const putBody = await resPut.text();
    assert.equal(putBody.includes('ov-http-top-secret'), false);
    assert.equal(putBody.includes(mock.url), false);

    // Human turn digest injects preference & records telemetry; non-human ('lark') returns empty.
    const digest = await manager.personal.stewardMemoryDigest('thread-demo', 'Summarize today status', 'person');
    assert.ok(digest.includes('reply-style'));
    assert.equal(await manager.personal.stewardMemoryDigest('thread-demo', 'External channel message', 'lark'), '');

    // GET /api/personal/memory now surfaces lastRecall telemetry + sessionSync summary.
    const resView = await req('/api/personal/memory');
    const view = await resView.json() as {
      lastRecall: { ownerFiles: number; search: string; hits: unknown[] } | null;
      sessionSync: { memoryTypes: string[] };
    };
    assert.ok(view.lastRecall);
    assert.equal(view.lastRecall.ownerFiles, 1);
    assert.equal(view.lastRecall.search, 'hits');
    assert.equal(view.lastRecall.hits.length, 1);
    assert.deepEqual(view.sessionSync.memoryTypes, ['profile', 'entities', 'events']);

    // Delete & disable -> zero further requests.
    await req('/api/personal/memory/preferences/reply-style', 'DELETE');
    await req('/api/personal/memory/settings', 'PUT', {
      enabled: false,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 4,
    });
    const countBefore = mock.requests.length;
    assert.equal(await manager.personal.stewardMemoryDigest('thread-demo', 'Follow up', 'person'), '');
    assert.equal(mock.requests.length, countBefore);
  } finally {
    await manager.shutdown();
    await new Promise<void>(resolveClose => server.close(() => resolveClose()));
    store.close();
    await mock.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
