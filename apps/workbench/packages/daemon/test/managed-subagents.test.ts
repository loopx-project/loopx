import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AgyAdapter } from '../src/adapters/agy.js';
import { clearAgySubagentObserverCache } from '../src/adapters/agy-subagents.js';
import {
  daemonSubagentAdapterId,
  isValidManagedSubagentId,
} from '../src/adapters/loopx/managed-subagents.js';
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
    // Incomplete scan returns 503 (never false 404) and is NOT cached.
    const r1 = await fetch(
      `${baseUrl}/api/loopx/managed-sessions/${encodeURIComponent(coreSessionId)}/subagents/${encodeURIComponent(childConvId)}/history`,
      { headers: authHeaders },
    );
    assert.equal(r1.status, 503);
    assert.equal(calls, 2); // initial fetch + forced refresh both ran because incomplete wasn't cached.

    // Next list() must refetch (not serve cached incomplete snapshot) and see the recovered session.
    complete = true;
    const r2 = await fetch(`${baseUrl}/api/loopx/managed-sessions/subagents`, { headers: authHeaders });
    assert.equal(r2.status, 200);
    assert.equal(calls, 3);
    const body = await r2.json() as { sessionMeta: Record<string, { goalId: string | null }> };
    assert.equal(body.sessionMeta[coreSessionId]?.goalId, 'goal-managed-agy');
  } finally {
    await closeServer(httpServer);
    await closeServer(coreServer);
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});
