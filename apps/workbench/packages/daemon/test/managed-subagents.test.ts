import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { zstdCompressSync } from 'node:zlib';
import { AgyAdapter } from '../src/adapters/agy.js';
import { clearAgySubagentObserverCache } from '../src/adapters/agy-subagents.js';
import { CodexAppServerAdapter } from '../src/adapters/codex.js';
import { clearCodexSubagentObserverCache } from '../src/adapters/codex-subagents.js';
import {
  daemonSubagentAdapterId,
  isValidManagedSubagentId,
} from '../src/adapters/loopx/managed-subagents.js';
import { isSubagentSpawnTool, normalizeSubagentToolName } from '../src/subagent-tool.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const coreSessionId = 'sess_managed_agy_0001';
const otherCoreSessionId = 'sess_managed_other_0002';
const parentUpstreamId = '11111111-1111-4111-8111-111111111101';
const childConvId = '22222222-2222-4222-8222-222222222202';
const foreignChildConvId = '33333333-3333-4333-8333-333333333303';
const startMs = Date.parse('2026-12-20T08:00:00.000Z');
const stamp = (seconds: number) => new Date(startMs + seconds * 1000).toISOString();
const creationNotice = 'The subagent will send you a message when it has completed its task or requires guidance. There is no need to poll for its response.';

function writeRecords(path: string, records: unknown[]) {
  writeFileSync(path, records.map(record => JSON.stringify(record)).join('\n') + '\n');
}

function listen(server: Server): Promise<string> {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      if (!addr || typeof addr === 'string') return reject(new Error('bad address'));
      resolve(`http://127.0.0.1:${addr.port}`);
    });
  });
}

function closeServer(server: Server): Promise<void> {
  server.closeAllConnections?.();
  return new Promise(resolve => server.close(() => resolve()));
}

test('daemonSubagentAdapterId strictly maps adapter_kind, oar_runtime, executor_endpoint_id, and managed_agent_id', () => {
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'antigravity_ls', managedAgentId: 'researcher' }), 'agy');
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'antigravity', managedAgentId: 'custom' }), 'agy');
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'codex_app_server', managedAgentId: 'coder' }), 'codex');
  // Real Core oar_runtime managed sessions.
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'agy-cli' }), 'agy');
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'codex' }), 'codex');
  assert.equal(
    daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'worker-1', executorEndpointId: 'agy-cli' }),
    'agy',
  );
  assert.equal(
    daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'worker-2', executorEndpointId: 'codex-cli' }),
    'codex',
  );
  // Negative oar_runtime hosts fail closed.
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'claude-code' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'pi' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'opencode' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'oar_runtime', managedAgentId: 'agy-cli', executorEndpointId: 'claude-code' }), null);
  // Explicit unsupported adapter_kind always fails closed.
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'acp', managedAgentId: 'agy' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'claude_code', managedAgentId: 'agy-cli' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'claude_code_cli', managedAgentId: 'agy-cli' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'kiro_cli', managedAgentId: 'agy' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: 'deepseek_harness_segment', managedAgentId: 'codex' }), null);
  // Absent adapter_kind fallback.
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'agy' }), 'agy');
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'agy-cli' }), 'agy');
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'antigravity' }), 'agy');
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'codex' }), 'codex');
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'codex-cli' }), 'codex');
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'claude' }), null);
  assert.equal(daemonSubagentAdapterId({ adapterKind: null, managedAgentId: 'unknown' }), null);
});

test('isValidManagedSubagentId rejects traversal, slashes, NUL, and short values', () => {
  assert.equal(isValidManagedSubagentId(coreSessionId), true);
  assert.equal(isValidManagedSubagentId(childConvId), true);
  assert.equal(isValidManagedSubagentId('..'), false);
  assert.equal(isValidManagedSubagentId('foo..bar'), false);
  assert.equal(isValidManagedSubagentId('foo/bar123'), false);
  assert.equal(isValidManagedSubagentId('foo\\bar123'), false);
  assert.equal(isValidManagedSubagentId('foo\0bar123'), false);
  assert.equal(isValidManagedSubagentId('abc'), false);
  assert.equal(isValidManagedSubagentId(''), false);
});

test('managed-sessions subagent endpoints observe real agy transcripts and enforce fail-closed auth & scoping', async () => {
  clearAgySubagentObserverCache();
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-subagents-'));
  const home = join(root, 'home');
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  const brainDir = join(home, '.gemini', 'antigravity-cli', 'brain');
  const parentLogs = join(brainDir, parentUpstreamId, '.system_generated', 'logs');
  const childLogs = join(brainDir, childConvId, '.system_generated', 'logs');
  const foreignLogs = join(brainDir, foreignChildConvId, '.system_generated', 'logs');
  mkdirSync(parentLogs, { recursive: true });
  mkdirSync(childLogs, { recursive: true });
  mkdirSync(foreignLogs, { recursive: true });
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  // Parent transcript invokes childConvId and leaves it running.
  writeRecords(join(parentLogs, 'transcript.jsonl'), [
    {
      step_index: 1,
      source: 'MODEL',
      type: 'PLANNER_RESPONSE',
      status: 'DONE',
      created_at: stamp(1),
      tool_calls: [
        {
          name: 'invoke_subagent',
          args: {
            Role: JSON.stringify('Codebase Researcher'),
            TypeName: JSON.stringify('research'),
            Prompt: JSON.stringify('SYNTHETIC_SECRET_PROMPT'),
          },
        },
      ],
    },
    {
      step_index: 2,
      source: 'MODEL',
      type: 'GENERIC',
      status: 'DONE',
      created_at: stamp(2),
      content: `Created At: ${stamp(1)}\nCompleted At: ${stamp(2)}\nCreated the following subagent:\n{\n  "conversationId": "${childConvId}"\n}\n${creationNotice}`,
    },
  ]);

  // Child transcript has a realistic user prompt, tool call, and assistant message.
  writeRecords(join(childLogs, 'transcript.jsonl'), [
    {
      step_index: 0,
      source: 'USER_EXPLICIT',
      type: 'USER_INPUT',
      status: 'DONE',
      created_at: stamp(3),
      content: '<USER_REQUEST>Inspect the managed session routes</USER_REQUEST>',
    },
    {
      step_index: 1,
      source: 'MODEL',
      type: 'PLANNER_RESPONSE',
      status: 'DONE',
      created_at: stamp(4),
      content: 'Checking route handler now.',
      tool_calls: [
        { name: 'read_file', args: { Path: JSON.stringify(join(workdir, 'index.ts')) } },
      ],
    },
    {
      step_index: 2,
      source: 'MODEL',
      type: 'GENERIC',
      status: 'DONE',
      created_at: stamp(5),
      content: `Created At: ${stamp(4)}\nCompleted At: ${stamp(5)}\nexport const ok = true;\n`,
    },
  ]);

  // Foreign child transcript exists on disk, but is NOT invoked by coreSessionId.
  writeRecords(join(foreignLogs, 'transcript.jsonl'), [
    {
      step_index: 0,
      source: 'USER_EXPLICIT',
      type: 'USER_INPUT',
      status: 'DONE',
      created_at: stamp(1),
      content: '<USER_REQUEST>SECRET_FOREIGN_CONVERSATION</USER_REQUEST>',
    },
  ]);

  // Mock Core /api/attached-sessions server.
  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: true,
        managed_upstream_sessions: [
          {
            session_id: parentUpstreamId,
            core_session_id: coreSessionId,
            goal_id: 'goal-managed-agy',
            managed_agent_id: 'worker-agy',
            executor_endpoint_id: 'agy-cli',
            adapter_kind: 'oar_runtime',
          },
          {
            session_id: '99999999-9999-4999-8999-999999999999',
            core_session_id: otherCoreSessionId,
            goal_id: 'goal-managed-other',
            managed_agent_id: 'agy',
            adapter_kind: 'acp',
          },
        ],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const store = new Store(dataDir);
  const workdirs = new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch'));
  const adapters = new Map([['agy', new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: join(home, '.gemini', 'antigravity-cli') })]]);
  const loopx = new LoopxService({ dataDir, adapters, dirs: workdirs, core: coreUrl });
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
  loopx.attach(manager);
  const token = 'synthetic-token-12345';
  const httpServer = createHttpServer({
    manager,
    token,
    linkTokens: new LinkTokens(dataDir),
    loopx,
    coreUrl,
    webDir: null,
    version: 'test',
  });
  const baseUrl = await listen(httpServer);
  const authHeaders = { Authorization: `Bearer ${token}` };

  try {
    // 1. Unauthenticated request is rejected.
    const unauth = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`);
    assert.equal(unauth.status, 401);

    // 2. Filtered list returns observed subagent and sessionMeta.
    const listRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`,
      { headers: authHeaders },
    );
    assert.equal(listRes.status, 200);
    const listJson = await listRes.json() as {
      bySession: Record<string, Array<{ callId: string; conversationId?: string; role?: string; typeName?: string; status: string }>>;
      observedSessionIds: string[];
      sessionMeta: Record<string, { goalId: string | null; managedAgentId: string | null }>;
    };
    assert.deepEqual(listJson.observedSessionIds, [coreSessionId]);
    assert.deepEqual(listJson.sessionMeta[coreSessionId], {
      goalId: 'goal-managed-agy',
      managedAgentId: 'worker-agy',
    });
    assert.equal(listJson.bySession[coreSessionId]?.length, 1);
    assert.equal(listJson.bySession[coreSessionId]?.[0]?.conversationId, childConvId);
    assert.equal(listJson.bySession[coreSessionId]?.[0]?.role, 'Codebase Researcher');
    assert.equal(listJson.bySession[coreSessionId]?.[0]?.typeName, 'research');
    assert.equal(listJson.bySession[coreSessionId]?.[0]?.status, 'running');
    assert.equal(JSON.stringify(listJson).includes('SYNTHETIC_SECRET_PROMPT'), false);

    // 3. Unfiltered list skips unsupported adapter_kind='acp' even when managed_agent_id='agy'.
    const allRes = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`, { headers: authHeaders });
    assert.equal(allRes.status, 200);
    const allJson = await allRes.json() as typeof listJson;
    assert.deepEqual(allJson.observedSessionIds, [coreSessionId]);
    assert.equal(allJson.bySession[otherCoreSessionId], undefined);

    // 4. Child transcript history returns real events.
    const histRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(childConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(histRes.status, 200);
    const histJson = await histRes.json() as {
      threadId: string;
      conversationId: string;
      subagent: { status: string; role?: string };
      events: Array<{ type: string; data: Record<string, unknown> }>;
      truncated: boolean;
    };
    assert.equal(histJson.threadId, coreSessionId);
    assert.equal(histJson.conversationId, childConvId);
    assert.equal(histJson.subagent.status, 'running');
    assert.equal(histJson.subagent.role, 'Codebase Researcher');
    assert.equal(histJson.truncated, false);
    assert.ok(histJson.events.some(ev => ev.type === 'message.delta' && String(ev.data.text).includes('Checking route handler now.')));
    assert.ok(histJson.events.some(ev => ev.type === 'tool.start'));
    assert.ok(histJson.events.some(ev => ev.type === 'tool.end'));

    // 5. Foreign conversationId not observed on this managed session fails closed with 404.
    const foreignRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(foreignChildConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(foreignRes.status, 404);

    // 6. Unknown coreSessionId returns 404.
    const missingSession = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/sess_unknown_9999/subagents/${encodeURIComponent(childConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(missingSession.status, 404);

    // 7. Traversal / malformed IDs return 400.
    const badList = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent('../escape')}`,
      { headers: authHeaders },
    );
    assert.equal(badList.status, 400);

    const badConv = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent('..%2fbad')}/history`,
      { headers: authHeaders },
    );
    assert.equal(badConv.status, 400);

    const badSess = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent('..%2fbad')}/subagents/${encodeURIComponent(childConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(badSess.status, 400);
  } finally {
    clearAgySubagentObserverCache();
    await closeServer(httpServer);
    await closeServer(coreServer);
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('managed-sessions does not cache incomplete scans and returns 503 for missing session on incomplete history()', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-incomplete-'));
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  let calls = 0;
  let complete = false;
  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      calls++;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: complete,
        managed_upstream_sessions: complete
          ? [{
            session_id: parentUpstreamId,
            core_session_id: coreSessionId,
            goal_id: 'goal-managed-agy',
            managed_agent_id: 'agy-cli',
            executor_endpoint_id: 'agy-cli',
            adapter_kind: 'oar_runtime',
          }]
          : [],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const store = new Store(dataDir);
  const workdirs = new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch'));
  const adapters = new Map([['agy', new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: join(root, 'agy-empty') })]]);
  const loopx = new LoopxService({ dataDir, adapters, dirs: workdirs, core: coreUrl });
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
  loopx.attach(manager);
  const token = 'synthetic-token-incomplete';
  const httpServer = createHttpServer({
    manager,
    token,
    linkTokens: new LinkTokens(dataDir),
    loopx,
    coreUrl,
    webDir: null,
    version: 'test',
  });
  const baseUrl = await listen(httpServer);
  const authHeaders = { Authorization: `Bearer ${token}` };

  try {
    // P1-1: Incomplete scan without requested session MUST fail closed with 503 on list() (never 200 empty).
    const listMissing = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`,
      { headers: authHeaders },
    );
    assert.equal(listMissing.status, 503);
    assert.equal(calls, 1);

    // Unfiltered list() also fails closed with 503 when scan is incomplete and is NOT cached.
    const listAllIncomplete = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`, { headers: authHeaders });
    assert.equal(listAllIncomplete.status, 503);
    assert.equal(calls, 2);

    // Incomplete scan returns 503 (never false 404) and is NOT cached.
    const r1 = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(childConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(r1.status, 503);
    assert.equal(calls, 4); // initial fetch + forced refresh both ran because incomplete wasn't cached.

    // Next list() must refetch (not serve cached incomplete snapshot), succeed, and cache.
    complete = true;
    const r2 = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`, { headers: authHeaders });
    assert.equal(r2.status, 200);
    assert.equal(calls, 5);
    const body = await r2.json() as { sessionMeta: Record<string, { goalId: string | null }> };
    assert.equal(body.sessionMeta[coreSessionId]?.goalId, 'goal-managed-agy');

    // Subsequent call within cache TTL reuses cached complete snapshot.
    const r3 = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`,
      { headers: authHeaders },
    );
    assert.equal(r3.status, 200);
    assert.equal(calls, 5);
  } finally {
    await closeServer(httpServer);
    await closeServer(coreServer);
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('managed-sessions history() reads older finished subagents past the 16-row list cap while keeping foreign 404', async () => {
  clearAgySubagentObserverCache();
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-17-finished-'));
  const home = join(root, 'home');
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  const brainDir = join(home, '.gemini', 'antigravity-cli', 'brain');
  const parentLogs = join(brainDir, parentUpstreamId, '.system_generated', 'logs');
  mkdirSync(parentLogs, { recursive: true });
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const childIds = Array.from({ length: 17 }, (_, i) => `44444444-4444-4444-8444-${String(i + 1).padStart(12, '0')}`);
  const oldestChildId = childIds[0]!;
  const newestChildId = childIds[childIds.length - 1]!;

  const parentRecords: unknown[] = [];
  let stepIndex = 1;
  for (let i = 0; i < childIds.length; i++) {
    const cid = childIds[i]!;
    const tCall = stamp(i * 10 + 1);
    const tCreate = stamp(i * 10 + 2);
    const tDone = stamp(i * 10 + 5);
    parentRecords.push(
      {
        step_index: stepIndex++,
        source: 'MODEL',
        type: 'PLANNER_RESPONSE',
        status: 'DONE',
        created_at: tCall,
        tool_calls: [{ name: 'invoke_subagent', args: { Role: JSON.stringify(`Worker ${i + 1}`), TypeName: JSON.stringify('research') } }],
      },
      {
        step_index: stepIndex++,
        source: 'MODEL',
        type: 'GENERIC',
        status: 'DONE',
        created_at: tCreate,
        content: `Created At: ${tCall}\nCompleted At: ${tCreate}\nCreated the following subagent:\n{\n  "conversationId": "${cid}"\n}\n${creationNotice}`,
      },
      {
        step_index: stepIndex++,
        source: 'SYSTEM',
        type: 'SYSTEM_MESSAGE',
        status: 'DONE',
        created_at: tDone,
        content: `[Message] timestamp=${tDone} sender=${cid} priority=MESSAGE_PRIORITY_HIGH content=completed task ${i + 1}`,
      },
    );
    const childLogs = join(brainDir, cid, '.system_generated', 'logs');
    mkdirSync(childLogs, { recursive: true });
    writeRecords(join(childLogs, 'transcript.jsonl'), [
      {
        step_index: 0,
        source: 'USER_EXPLICIT',
        type: 'USER_INPUT',
        status: 'DONE',
        created_at: tCreate,
        content: `<USER_REQUEST>Task ${i + 1}</USER_REQUEST>`,
      },
      {
        step_index: 1,
        source: 'MODEL',
        type: 'PLANNER_RESPONSE',
        status: 'DONE',
        created_at: tDone,
        content: `Result from worker ${i + 1}.`,
      },
    ]);
  }
  writeRecords(join(parentLogs, 'transcript.jsonl'), parentRecords);

  // Foreign child exists on disk but does NOT belong to this parent session.
  const foreignLogs = join(brainDir, foreignChildConvId, '.system_generated', 'logs');
  mkdirSync(foreignLogs, { recursive: true });
  writeRecords(join(foreignLogs, 'transcript.jsonl'), [
    { step_index: 0, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'DONE', created_at: stamp(1), content: 'FOREIGN_SECRET' },
  ]);

  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: true,
        managed_upstream_sessions: [{
          session_id: parentUpstreamId,
          core_session_id: coreSessionId,
          goal_id: 'goal-managed-agy',
          managed_agent_id: 'agy-cli',
          executor_endpoint_id: 'agy-cli',
          adapter_kind: 'oar_runtime',
        }],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const store = new Store(dataDir);
  const workdirs = new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch'));
  const adapters = new Map([['agy', new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: join(home, '.gemini', 'antigravity-cli') })]]);
  const loopx = new LoopxService({ dataDir, adapters, dirs: workdirs, core: coreUrl });
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
  loopx.attach(manager);
  const token = 'synthetic-token-17';
  const httpServer = createHttpServer({
    manager,
    token,
    linkTokens: new LinkTokens(dataDir),
    loopx,
    coreUrl,
    webDir: null,
    version: 'test',
  });
  const baseUrl = await listen(httpServer);
  const authHeaders = { Authorization: `Bearer ${token}` };

  try {
    // List projection remains bounded to 16 terminal rows (excluding oldest).
    const listRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`,
      { headers: authHeaders },
    );
    assert.equal(listRes.status, 200);
    const listBody = await listRes.json() as { bySession: Record<string, Array<{ conversationId?: string }>> };
    const listed = listBody.bySession[coreSessionId] ?? [];
    assert.equal(listed.length, 16);
    assert.equal(listed.some(row => row.conversationId === newestChildId), true);
    assert.equal(listed.some(row => row.conversationId === oldestChildId), false);

    // Newest finished subagent history succeeds.
    const newestRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(newestChildId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(newestRes.status, 200);
    const newestBody = await newestRes.json() as { events: Array<{ data: Record<string, unknown> }> };
    assert.ok(newestBody.events.some(ev => String(ev.data.text ?? '').includes('Result from worker 17.')));

    // Oldest finished subagent history ALSO succeeds (not blocked by 16-row list cap).
    const oldestRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(oldestChildId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(oldestRes.status, 200);
    const oldestBody = await oldestRes.json() as { events: Array<{ data: Record<string, unknown> }> };
    assert.ok(oldestBody.events.some(ev => String(ev.data.text ?? '').includes('Result from worker 1.')));

    // Unrelated foreign conversationId STILL fails closed with 404.
    const foreignRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(foreignChildConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(foreignRes.status, 404);
  } finally {
    clearAgySubagentObserverCache();
    await closeServer(httpServer);
    await closeServer(coreServer);
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('normalizeSubagentToolName matches namespaced spawn tool variants consistently with Core Python', () => {
  const cases: Array<[string, string, boolean]> = [
    ['invoke_subagent', 'invoke_subagent', true],
    ['spawn_agent', 'spawn_agent', true],
    ['spawnAgent', 'spawnagent', true],
    ['default_api:invoke_subagent', 'invoke_subagent', true],
    ['ns/spawn_agent', 'spawn_agent', true],
    ['ns/default_api:spawnAgent', 'spawnagent', true],
    ['agy · default_api:invoke_subagent', 'invoke_subagent', true],
    ['agy · invoke_subagent', 'invoke_subagent', true],
    ['ns/ctx · invoke_subagent', 'invoke_subagent', true],
    ['invoke_subagent · status', 'status', false],
    ['default_api:ns/invoke_subagent', 'invoke_subagent', true],
    ['invoke_subagent/', '', false],
    ['default_api:read_file', 'read_file', false],
    ['wait', 'wait', false],
  ];
  for (const [input, normalized, isSpawn] of cases) {
    assert.equal(normalizeSubagentToolName(input), normalized, input);
    assert.equal(isSubagentSpawnTool(input), isSpawn, input);
  }
});

test('managed-sessions list() fails closed with 502/503 on Core failure instead of stale complete cache or 200 empty', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-core-fail-'));
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  let mode: 'fail502' | 'fail503' | 'ok' | 'partial' = 'fail502';
  let calls = 0;
  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      calls++;
      if (mode === 'fail502') {
        res.writeHead(502, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'core down' }));
        return;
      }
      if (mode === 'fail503') {
        res.writeHead(503, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'core busy' }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: mode === 'ok',
        managed_upstream_sessions: [{
          session_id: parentUpstreamId,
          core_session_id: coreSessionId,
          goal_id: 'goal-managed-agy',
          managed_agent_id: 'agy-cli',
          executor_endpoint_id: 'agy-cli',
          adapter_kind: 'oar_runtime',
        }],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const store = new Store(dataDir);
  const workdirs = new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch'));
  const adapters = new Map([['agy', new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: join(root, 'agy-empty') })]]);
  const loopx = new LoopxService({ dataDir, adapters, dirs: workdirs, core: coreUrl });
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
  loopx.attach(manager);
  const token = 'synthetic-token-core-fail';
  const httpServer = createHttpServer({
    manager,
    token,
    linkTokens: new LinkTokens(dataDir),
    loopx,
    coreUrl,
    webDir: null,
    version: 'test',
  });
  const baseUrl = await listen(httpServer);
  const authHeaders = { Authorization: `Bearer ${token}` };

  // Also test short cacheTtlMs directly on ManagedSessionSubagents for expired cache + Core failure.
  const { ManagedSessionSubagents } = await import('../src/adapters/loopx/managed-subagents.js');
  const shortBridge = new ManagedSessionSubagents({
    core: coreUrl,
    adapters,
    cacheTtlMs: 25,
    fallbackCwd: () => workdir,
  });

  try {
    // 1. Cold start + Core failure MUST return 502 (never 200 empty).
    const coldRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`,
      { headers: authHeaders },
    );
    assert.equal(coldRes.status, 502);

    const coldAll = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`, { headers: authHeaders });
    assert.equal(coldAll.status, 502);

    // 2. Core 503 propagates as 503.
    mode = 'fail503';
    const busyRes = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`, { headers: authHeaders });
    assert.equal(busyRes.status, 503);

    // 3. Populate cache, verify repeated polls within TTL reuse cache (no linear Core scans).
    mode = 'ok';
    const callsBefore = calls;
    const warm1 = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`, { headers: authHeaders });
    const warm2 = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`, { headers: authHeaders });
    const warm3 = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents?sessionIds=${encodeURIComponent(coreSessionId)}`, { headers: authHeaders });
    assert.equal(warm1.status, 200);
    assert.equal(warm2.status, 200);
    assert.equal(warm3.status, 200);
    assert.equal(calls - callsBefore, 1);
    const warmBody = await warm1.json() as { complete?: boolean };
    assert.equal(warmBody.complete, true);

    // 4. Stale cache + Core failure MUST throw 502/503 (never return stale cache with complete: true).
    const seeded = await shortBridge.list([coreSessionId]);
    assert.equal(seeded.complete, true);
    await new Promise(resolve => setTimeout(resolve, 40));
    mode = 'fail502';
    await assert.rejects(
      () => shortBridge.list([coreSessionId]),
      (err: unknown) => (err as { status?: number })?.status === 502,
    );

    // 5. Partial scan containing requested session returns complete: false (honest degradation).
    mode = 'partial';
    const partialRes = await shortBridge.list([coreSessionId]);
    assert.equal(partialRes.complete, false);
    assert.equal(partialRes.sessionMeta[coreSessionId]?.goalId, 'goal-managed-agy');
  } finally {
    await closeServer(httpServer);
    await closeServer(coreServer);
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('managed-sessions Codex sibling HOME history reads events while keeping foreign id 404', async () => {
  clearCodexSubagentObserverCache();
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-codex-sibling-'));
  const home = join(root, 'home');
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  const primarySessions = join(home, '.codex', 'sessions');
  const siblingSessions = join(home, '.codex-other', 'sessions');
  mkdirSync(primarySessions, { recursive: true });
  mkdirSync(siblingSessions, { recursive: true });
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const codexParentId = 'codex-parent-sibling-0001';
  const codexChildId = 'codex-child-sibling-0002';
  const codexForeignId = 'codex-foreign-sibling-0003';
  const codexCoreId = 'sess_managed_codex_0001';

  writeRecords(join(siblingSessions, `rollout-2026-12-20T08-00-00-${codexParentId}.jsonl`), [
    { timestamp: stamp(0), type: 'session_meta', payload: { id: codexParentId, cwd: workdir } },
    {
      timestamp: stamp(1),
      type: 'response_item',
      payload: {
        type: 'collab_tool_call',
        tool: 'spawn_agent',
        callId: 'call-codex-child-1',
        sender_thread_id: codexParentId,
        receiver_thread_ids: [codexChildId],
        role: 'Sibling Worker',
        agent_type: 'default',
        phase: 'completed',
      },
    },
  ]);

  writeRecords(join(siblingSessions, `rollout-2026-12-20T08-00-02-${codexChildId}.jsonl`), [
    { timestamp: stamp(2), type: 'session_meta', payload: { id: codexChildId, cwd: workdir } },
    { timestamp: stamp(3), type: 'event_msg', payload: { type: 'user_message', message: 'Check sibling rollout' } },
    { timestamp: stamp(4), type: 'event_msg', payload: { type: 'agent_message', message: 'Sibling history loaded.' } },
    { timestamp: stamp(5), type: 'event_msg', payload: { type: 'task_complete' } },
  ]);

  writeRecords(join(siblingSessions, `rollout-2026-12-20T08-00-02-${codexForeignId}.jsonl`), [
    { timestamp: stamp(2), type: 'session_meta', payload: { id: codexForeignId, cwd: workdir } },
    { timestamp: stamp(3), type: 'event_msg', payload: { type: 'agent_message', message: 'FOREIGN_CODEX_SECRET' } },
  ]);

  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: true,
        managed_upstream_sessions: [{
          session_id: codexParentId,
          core_session_id: codexCoreId,
          goal_id: 'goal-managed-codex',
          managed_agent_id: 'codex-cli',
          executor_endpoint_id: 'codex-cli',
          adapter_kind: 'oar_runtime',
        }],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const prevCodexHome = process.env.CODEX_HOME;
  const prevLoopxCodexHomes = process.env.LOOPX_CODEX_HOMES;
  delete process.env.CODEX_HOME;
  delete process.env.LOOPX_CODEX_HOMES;

  const coreUrl = new URL(await listen(coreServer));
  const store = new Store(dataDir);
  const workdirs = new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch'));
  const adapters = new Map([['codex', new CodexAppServerAdapter(['codex'], { HOME: home })]]);
  const loopx = new LoopxService({ dataDir, adapters, dirs: workdirs, core: coreUrl });
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
  loopx.attach(manager);
  const token = 'synthetic-token-codex-sibling';
  const httpServer = createHttpServer({
    manager,
    token,
    linkTokens: new LinkTokens(dataDir),
    loopx,
    coreUrl,
    webDir: null,
    version: 'test',
  });
  const baseUrl = await listen(httpServer);
  const authHeaders = { Authorization: `Bearer ${token}` };

  try {
    const histRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(codexCoreId)}/subagents/${encodeURIComponent(codexChildId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(histRes.status, 200);
    const histJson = await histRes.json() as { events: Array<{ type: string; data: Record<string, unknown> }>; unavailable?: string };
    assert.equal(histJson.unavailable, undefined);
    assert.ok(histJson.events.some(ev => ev.type === 'message.delta' && String(ev.data.text).includes('Sibling history loaded.')));

    const foreignRes = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(codexCoreId)}/subagents/${encodeURIComponent(codexForeignId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(foreignRes.status, 404);
  } finally {
    if (prevCodexHome === undefined) delete process.env.CODEX_HOME;
    else process.env.CODEX_HOME = prevCodexHome;
    if (prevLoopxCodexHomes === undefined) delete process.env.LOOPX_CODEX_HOMES;
    else process.env.LOOPX_CODEX_HOMES = prevLoopxCodexHomes;
    clearCodexSubagentObserverCache();
    await closeServer(httpServer);
    await closeServer(coreServer);
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('managed-sessions list() refreshes warm cache for newly attached session and negative-caches absent IDs', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-cache-miss-'));
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const newlyAttachedId = 'sess_managed_new_0003';
  const ghostId = 'sess_managed_ghost_0004';
  const rows: Array<Record<string, unknown>> = [{
    session_id: parentUpstreamId,
    core_session_id: coreSessionId,
    goal_id: 'goal-managed-agy',
    managed_agent_id: 'agy-cli',
    executor_endpoint_id: 'agy-cli',
    adapter_kind: 'oar_runtime',
  }];
  let calls = 0;
  let coreStatus: 200 | 503 = 200;
  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      calls++;
      if (coreStatus === 503) {
        res.writeHead(503, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'core busy' }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: true,
        managed_upstream_sessions: rows,
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const adapters = new Map([['agy', new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: join(root, 'agy-empty') })]]);
  const { ManagedSessionSubagents } = await import('../src/adapters/loopx/managed-subagents.js');
  const bridge = new ManagedSessionSubagents({
    core: coreUrl,
    adapters,
    cacheTtlMs: 15_000,
    fallbackCwd: () => workdir,
  });

  try {
    // 1. Warm cache with coreSessionId.
    const initial = await bridge.list([coreSessionId]);
    assert.equal(calls, 1);
    assert.equal(initial.sessionMeta[coreSessionId]?.goalId, 'goal-managed-agy');

    // 2. Attach S_new after warm cache; requesting S_new forces refresh and discovers it immediately.
    rows.push({
      session_id: '88888888-8888-4888-8888-888888888808',
      core_session_id: newlyAttachedId,
      goal_id: 'goal-managed-new',
      managed_agent_id: 'agy-cli',
      executor_endpoint_id: 'agy-cli',
      adapter_kind: 'oar_runtime',
    });
    const refreshed = await bridge.list([newlyAttachedId]);
    assert.equal(calls, 2);
    assert.equal(refreshed.sessionMeta[newlyAttachedId]?.goalId, 'goal-managed-new');

    // 3. Truly nonexistent ghostId triggers one refresh, gets recorded in checkedMissing,
    //    and subsequent polls within TTL do NOT thrash Core.
    const miss1 = await bridge.list([ghostId]);
    assert.equal(calls, 3);
    assert.equal(miss1.sessionMeta[ghostId], undefined);

    const miss2 = await bridge.list([ghostId]);
    const miss3 = await bridge.list([ghostId, newlyAttachedId]);
    assert.equal(calls, 3);
    assert.equal(miss2.sessionMeta[ghostId], undefined);
    assert.equal(miss3.sessionMeta[newlyAttachedId]?.goalId, 'goal-managed-new');

    // 3b. Alternating missing IDs keep per-ID expiry instead of wiping each other on refresh.
    const ghostA = 'sess_managed_ghost_aaa1';
    const ghostB = 'sess_managed_ghost_bbb2';
    const callsBeforeAlt = calls;
    await bridge.list([ghostA]);
    await bridge.list([ghostB]);
    assert.equal(calls - callsBeforeAlt, 2);
    await bridge.list([ghostA]);
    await bridge.list([ghostB]);
    await bridge.list([ghostA, ghostB]);
    assert.equal(calls - callsBeforeAlt, 2);

    // 4. history() maps Core 503 to 503 with loopx_core_unavailable code (aligned with list()).
    coreStatus = 503;
    await assert.rejects(
      () => bridge.history('sess_unknown_503_check', childConvId),
      (err: unknown) => {
        const httpErr = err as { status?: number; details?: { code?: string } };
        return httpErr?.status === 503 && httpErr.details?.code === 'loopx_core_unavailable';
      },
    );

    // 4b. history() on a cold complete miss does only 1 fetch (no redundant double-fetch).
    coreStatus = 200;
    const coldBridge = new ManagedSessionSubagents({
      core: coreUrl,
      adapters,
      cacheTtlMs: 15_000,
      fallbackCwd: () => workdir,
    });
    const callsBeforeColdMiss = calls;
    await assert.rejects(
      () => coldBridge.history('sess_unknown_cold_miss', childConvId),
      (err: unknown) => (err as { status?: number })?.status === 404,
    );
    assert.equal(calls - callsBeforeColdMiss, 1);
  } finally {
    await closeServer(coreServer);
    rmSync(root, { recursive: true, force: true });
  }
});

test('managed-sessions Codex history pins owning parent configDir so primary mismatch cannot mask sibling rollout or bleed across homes', async () => {
  clearCodexSubagentObserverCache();
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-codex-pin-'));
  const home = join(root, 'home');
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  const primarySessions = join(home, '.codex', 'sessions');
  const siblingSessions = join(home, '.codex-other', 'sessions');
  mkdirSync(primarySessions, { recursive: true });
  mkdirSync(siblingSessions, { recursive: true });
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const codexParentId = 'codex-parent-pinned-0001';
  const codexChildId = 'codex-child-pinned-0002';
  const codexBleedId = 'codex-child-bleed-0003';
  const codexCoreId = 'sess_managed_codex_pin_1';

  // Mismatched/corrupt rollout in primary ~/.codex for codexChildId.
  writeRecords(join(primarySessions, `rollout-2026-12-20T08-00-02-${codexChildId}.jsonl`), [
    { timestamp: stamp(2), type: 'session_meta', payload: { id: 'wrong-session-id', cwd: workdir } },
    { timestamp: stamp(3), type: 'event_msg', payload: { type: 'agent_message', message: 'PRIMARY_MISMATCH' } },
  ]);
  // Unrelated rollout in primary ~/.codex that must NOT bleed when missing in sibling.
  writeRecords(join(primarySessions, `rollout-2026-12-20T08-00-02-${codexBleedId}.jsonl`), [
    { timestamp: stamp(2), type: 'session_meta', payload: { id: codexBleedId, cwd: workdir } },
    { timestamp: stamp(3), type: 'event_msg', payload: { type: 'agent_message', message: 'UNRELATED_PRIMARY_DATA' } },
  ]);

  // Valid parent + child rollouts live in sibling ~/.codex-other.
  writeRecords(join(siblingSessions, `rollout-2026-12-20T08-00-00-${codexParentId}.jsonl`), [
    { timestamp: stamp(0), type: 'session_meta', payload: { id: codexParentId, cwd: workdir } },
    {
      timestamp: stamp(1),
      type: 'response_item',
      payload: {
        type: 'collab_tool_call',
        tool: 'spawn_agent',
        callId: 'call-pinned-child',
        sender_thread_id: codexParentId,
        receiver_thread_ids: [codexChildId, codexBleedId],
        role: 'Pinned Worker',
        agent_type: 'default',
        phase: 'completed',
      },
    },
  ]);
  writeRecords(join(siblingSessions, `rollout-2026-12-20T08-00-02-${codexChildId}.jsonl`), [
    { timestamp: stamp(2), type: 'session_meta', payload: { id: codexChildId, cwd: workdir } },
    { timestamp: stamp(3), type: 'event_msg', payload: { type: 'agent_message', message: 'Pinned sibling rollout won.' } },
    { timestamp: stamp(4), type: 'event_msg', payload: { type: 'task_complete' } },
  ]);

  const prevCodexHome = process.env.CODEX_HOME;
  const prevLoopxCodexHomes = process.env.LOOPX_CODEX_HOMES;
  delete process.env.CODEX_HOME;
  delete process.env.LOOPX_CODEX_HOMES;

  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: true,
        managed_upstream_sessions: [{
          session_id: codexParentId,
          core_session_id: codexCoreId,
          goal_id: 'goal-managed-codex',
          managed_agent_id: 'codex-cli',
          executor_endpoint_id: 'codex-cli',
          adapter_kind: 'oar_runtime',
        }],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const adapters = new Map([['codex', new CodexAppServerAdapter(['codex'], { HOME: home })]]);
  const { ManagedSessionSubagents } = await import('../src/adapters/loopx/managed-subagents.js');
  const bridge = new ManagedSessionSubagents({ core: coreUrl, adapters, fallbackCwd: () => workdir });

  try {
    const ok = await bridge.history(codexCoreId, codexChildId);
    assert.equal(ok.unavailable, undefined);
    assert.ok(ok.events.some(ev => String((ev as { data?: { text?: string } }).data?.text ?? '').includes('Pinned sibling rollout won.')));

    const noBleed = await bridge.history(codexCoreId, codexBleedId);
    assert.equal(noBleed.unavailable, 'transcript_not_found');
    assert.equal(noBleed.events.length, 0);
  } finally {
    if (prevCodexHome === undefined) delete process.env.CODEX_HOME;
    else process.env.CODEX_HOME = prevCodexHome;
    if (prevLoopxCodexHomes === undefined) delete process.env.LOOPX_CODEX_HOMES;
    else process.env.LOOPX_CODEX_HOMES = prevLoopxCodexHomes;
    clearCodexSubagentObserverCache();
    await closeServer(coreServer);
    rmSync(root, { recursive: true, force: true });
  }
});

test('managed-sessions list() returns complete=true across mixed .jsonl, .jsonl.zst, and pruned Codex rollouts', async () => {
  clearCodexSubagentObserverCache();
  const root = mkdtempSync(join(tmpdir(), 'loopx-managed-codex-mixed-'));
  const codexHome = join(root, 'codex-home');
  const workdir = join(root, 'workspace');
  const recentDir = join(codexHome, 'sessions', '2026', '12', '26');
  const compressedDir = join(codexHome, 'sessions', '2026', '12', '04');
  mkdirSync(recentDir, { recursive: true });
  mkdirSync(compressedDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const recentParent = 'codex-parent-recent-0001';
  const recentChild = 'codex-child-recent-0001';
  const zstParent = 'codex-parent-zst-0002';
  const zstChild = 'codex-child-zst-0002';
  const prunedParent = 'codex-parent-pruned-0003';

  writeRecords(join(recentDir, `rollout-2026-12-26T10-00-00-${recentParent}.jsonl`), [
    { timestamp: stamp(0), type: 'session_meta', payload: { id: recentParent, cwd: workdir } },
    {
      timestamp: stamp(1),
      type: 'response_item',
      payload: {
        type: 'collab_tool_call',
        tool: 'spawn_agent',
        call_id: 'call_recent_001',
        sender_thread_id: recentParent,
        receiver_thread_ids: [recentChild],
        role: 'Recent Worker',
        phase: 'completed',
      },
    },
  ]);

  const zstLines = [
    { timestamp: stamp(0), type: 'session_meta', payload: { id: zstParent, cwd: workdir } },
    {
      timestamp: stamp(1),
      type: 'response_item',
      payload: {
        type: 'collab_tool_call',
        tool: 'spawn_agent',
        call_id: 'call_zst_001',
        sender_thread_id: zstParent,
        receiver_thread_ids: [zstChild],
        role: 'Archived Zst Worker',
        phase: 'completed',
      },
    },
  ].map(r => JSON.stringify(r)).join('\n') + '\n';
  writeFileSync(join(compressedDir, `rollout-2026-12-04T00-34-33-${zstParent}.jsonl.zst`), zstdCompressSync(Buffer.from(zstLines, 'utf8')));

  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/attached-sessions') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        bindings: [],
        managed_upstream_complete: true,
        managed_upstream_sessions: [
          {
            session_id: recentParent,
            core_session_id: 'sess_codex_recent_0001',
            goal_id: 'goal-mixed',
            managed_agent_id: 'codex',
            executor_endpoint_id: 'codex',
            adapter_kind: 'codex_app_server',
          },
          {
            session_id: zstParent,
            core_session_id: 'sess_codex_zst_0002',
            goal_id: 'goal-mixed',
            managed_agent_id: 'codex',
            executor_endpoint_id: 'codex',
            adapter_kind: 'codex_app_server',
          },
          {
            session_id: prunedParent,
            core_session_id: 'sess_codex_pruned_0003',
            goal_id: 'goal-mixed',
            managed_agent_id: 'codex',
            executor_endpoint_id: 'codex',
            adapter_kind: 'codex_app_server',
          },
        ],
      }));
      return;
    }
    res.writeHead(404).end();
  });

  const coreUrl = new URL(await listen(coreServer));
  const adapters = new Map([['codex', new CodexAppServerAdapter(['codex'], { CODEX_HOME: codexHome })]]);
  const { ManagedSessionSubagents } = await import('../src/adapters/loopx/managed-subagents.js');
  const bridge = new ManagedSessionSubagents({ core: coreUrl, adapters, fallbackCwd: () => workdir });

  try {
    const res = await bridge.list(['sess_codex_recent_0001', 'sess_codex_zst_0002', 'sess_codex_pruned_0003']);
    assert.equal(res.complete, true);
    assert.deepEqual(res.observedSessionIds.sort(), ['sess_codex_pruned_0003', 'sess_codex_recent_0001', 'sess_codex_zst_0002']);
    assert.equal(res.bySession.sess_codex_recent_0001?.[0]?.role, 'Recent Worker');
    assert.equal(res.bySession.sess_codex_zst_0002?.[0]?.role, 'Archived Zst Worker');
    assert.deepEqual(res.bySession.sess_codex_pruned_0003, []);
  } finally {
    clearCodexSubagentObserverCache();
    await closeServer(coreServer);
    rmSync(root, { recursive: true, force: true });
  }
});
