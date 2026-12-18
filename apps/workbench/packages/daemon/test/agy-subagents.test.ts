import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync, appendFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { Server } from 'node:http';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { AgyAdapter } from '../src/adapters/agy.js';
import { clearAgySubagentObserverCache, agySubagentObserverCacheStats, observeAgySubagents } from '../src/adapters/agy-subagents.js';
import { conversationIdOf, sanitizeSubagentLabel } from '../src/subagent-tool.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const parentId = '00000000-0000-4000-8000-000000000001';
const childId = '00000000-0000-4000-8000-000000000002';
const childId2 = '00000000-0000-4000-8000-000000000003';
const startMs = Date.parse('2026-12-14T02:00:00.000Z');
const stamp = (seconds: number) => new Date(startMs + seconds * 1000).toISOString();

function fixture() {
  const root = mkdtempSync(join(tmpdir(), 'agy-observer-synthetic-'));
  const storeDir = join(root, 'agy-store');
  const workdir = join(root, 'synthetic-project');
  const parentDir = join(storeDir, 'brain', parentId, '.system_generated', 'logs');
  mkdirSync(parentDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });
  const transcript = join(parentDir, 'transcript.jsonl');
  writeFileSync(transcript, '');
  return { root, storeDir, workdir, transcript, storeDirs: [storeDir], close: () => rmSync(root, { recursive: true, force: true }) };
}

function writeRecords(path: string, records: unknown[]) {
  writeFileSync(path, records.map(record => JSON.stringify(record)).join('\n') + '\n');
}

function invokeRecord(step: number, id = childId, role: unknown = JSON.stringify('P1/P2 Fixer'), typeName: unknown = JSON.stringify('self')) {
  return [
    { step_index: step, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'DONE', created_at: stamp(step), tool_calls: [
      { name: 'invoke_subagent', args: { Role: role, TypeName: typeName, Prompt: JSON.stringify('SYNTHETIC_PROMPT_SENTINEL') } },
    ] },
    { step_index: step + 1, source: 'MODEL', type: 'GENERIC', status: 'DONE', created_at: stamp(step + 1), content:
      `Created At: ${stamp(step)}\nCompleted At: ${stamp(step + 1)}\nCreated the following subagent:\n{\n  "conversationId": "${id}",\n  "logAbsoluteUri": "https://synthetic.invalid/log"\n}` },
  ];
}

function appendTool(records: unknown[], step: number, name: string, args: Record<string, unknown>, opts: {
  status?: string; error?: unknown; content?: string; createdAt?: string;
} = {}) {
  records.push({ step_index: step, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'DONE', created_at: stamp(step), tool_calls: [{ name, args }] });
  records.push({ step_index: step + 1, source: 'MODEL', type: 'GENERIC', status: opts.status ?? 'DONE',
    ...(opts.error !== undefined ? { error: opts.error } : {}), created_at: opts.createdAt ?? stamp(step + 1),
    content: opts.content ?? 'OK' });
}

function systemMessage(step: number, sender: string, body: string, timestamp = stamp(step)) {
  return { step_index: step, source: 'SYSTEM', type: 'SYSTEM_MESSAGE', status: 'DONE',
    content: `[Message] timestamp=${timestamp} sender=${sender} priority=normal content=${body}` };
}

test('shared subagent labels and AGY result parsing redact paths and accept only real conversation ids', () => {
  assert.equal(sanitizeSubagentLabel('P1/P2 Fixer', 80), 'P1/P2 Fixer');
  assert.equal(sanitizeSubagentLabel('UI/UX Auditor', 80), 'UI/UX Auditor');
  assert.equal(sanitizeSubagentLabel('Live UI/UX Verifier', 80), 'Live UI/UX Verifier');
  assert.equal(sanitizeSubagentLabel('Release v2.1 Verifier', 80), 'Release v2.1 Verifier');
  for (const label of ['/Users/example/private', '/data00/secret', 'Audit /home/user/repo', 'C:\\secret', 'src/app.ts', 'a/b/c', 'file:///synthetic/item', '../private', '~/private']) {
    assert.equal(sanitizeSubagentLabel(label, 80), undefined, label);
  }
  const output = `Created At: ${stamp(1)}\nCompleted At: ${stamp(2)}\nCreated the following subagent:\n{\n  "conversationId": "${childId}"\n}`;
  assert.equal(conversationIdOf(output), childId);
  assert.equal(conversationIdOf('I saw conversationId: bad-01'), undefined);
  assert.equal(conversationIdOf({ conversationId: '/Users/example' }), undefined);
  assert.equal(conversationIdOf({ conversation_id: 'tiny' }), undefined);
});

test('AGY transcript lifecycle remains live after parent completion and follows cancellation, revival, completion, and failure notices', async () => {
  const f = fixture();
  clearAgySubagentObserverCache();
  try {
    const records: unknown[] = [...invokeRecord(1)];
    writeRecords(f.transcript, records);
    let rows = await observeAgySubagents(f.storeDirs, parentId);
    assert.deepEqual(rows.map(row => [row.conversationId, row.role, row.typeName, row.status]), [[childId, 'P1/P2 Fixer', 'self', 'running']]);
    assert.deepEqual(Object.keys(rows[0]!).sort(), ['callId', 'conversationId', 'role', 'startedAt', 'status', 'typeName', 'updatedAt'].sort());
    assert.doesNotMatch(JSON.stringify(rows), /SYNTHETIC_PROMPT_SENTINEL|logAbsoluteUri|synthetic\.invalid/);

    records.push(systemMessage(3, 'system', 'All your subagents and background tasks have been stopped'));
    appendTool(records, 4, 'send_message', { Recipient: JSON.stringify(childId), Message: JSON.stringify('SYNTHETIC_MESSAGE_SENTINEL') });
    records.push({ step_index: 6, source: 'SYSTEM', type: 'SYSTEM_MESSAGE', status: 'DONE', content:
      `[Message] timestamp=${stamp(7)} sender=${childId} priority=normal content=First synthetic reply\n` +
      `[Message] timestamp=${stamp(8)} sender=system priority=high content=with id "${childId}" encountered an error` });
    appendTool(records, 9, 'send_message', { Recipient: JSON.stringify(childId), Message: 'follow up' });
    appendTool(records, 11, 'manage_subagents', { Action: JSON.stringify('kill'), ConversationIds: JSON.stringify([childId]) });
    appendTool(records, 13, 'send_message', { Recipient: JSON.stringify(childId), Message: 'revive' });
    appendTool(records, 15, 'manage_subagents', { Action: JSON.stringify('kill_all') });
    writeRecords(f.transcript, records);
    rows = await observeAgySubagents(f.storeDirs, parentId);
    assert.equal(rows[0]!.status, 'cancelled');

    for (const [index, expected] of [[3, 'cancelled'], [4, 'running'], [6, 'failed'], [8, 'running'], [10, 'cancelled'], [12, 'running'], [14, 'cancelled']] as const) {
      const snapshot = records.slice(0, index + 1);
      writeRecords(f.transcript, snapshot);
      rows = await observeAgySubagents(f.storeDirs, parentId);
      assert.equal(rows[0]?.status, expected, `lifecycle step ${index}`);
    }
    const completion = [...invokeRecord(1), systemMessage(3, childId, 'completed response')];
    writeRecords(f.transcript, completion);
    rows = await observeAgySubagents(f.storeDirs, parentId);
    assert.equal(rows[0]!.status, 'completed');
  } finally { f.close(); }
});

test('AGY observer redacts path-like roles and rejects invalid session ids', async () => {
  const f = fixture();
  clearAgySubagentObserverCache();
  try {
    assert.deepEqual(await observeAgySubagents(f.storeDirs, '../escape'), []);
    assert.deepEqual(await observeAgySubagents(f.storeDirs, '.'), []);
    const records: unknown[] = [];
    records.push(...invokeRecord(1, childId, '/Users/example/private', JSON.stringify('self')));
    records.push(...invokeRecord(3, childId2, 'C:\\secret', JSON.stringify('self')));
    const childId3 = '00000000-0000-4000-8000-000000000004';
    records.push(...invokeRecord(5, childId3, '/data00/secret', JSON.stringify('self')));
    writeRecords(f.transcript, records);
    const rows = await observeAgySubagents(f.storeDirs, parentId);
    assert.equal(rows.length, 3);
    assert.ok(rows.every(row => row.role === undefined));
    assert.ok(rows.every(row => row.typeName === 'self'));
    assert.doesNotMatch(JSON.stringify(rows), /Users|data00|secret/);
  } finally { f.close(); }
});

test('AGY generic tool results classify failed and cancelled launches', async () => {
  const f = fixture();
  clearAgySubagentObserverCache();
  try {
    const failed = invokeRecord(1);
    (failed[1] as { status: string; error?: unknown }).status = 'ERROR';
    (failed[1] as { status: string; error?: unknown }).error = { message: 'SYNTHETIC_FAILURE' };
    writeRecords(f.transcript, failed);
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'failed');

    const cancelled = invokeRecord(1);
    (cancelled[1] as { status: string }).status = 'CANCELLED';
    writeRecords(f.transcript, cancelled);
    clearAgySubagentObserverCache();
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'cancelled');

    const interrupted = [
      { step_index: 1, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'CANCELED', created_at: stamp(1), tool_calls: [
        { name: 'read_file', args: { Path: JSON.stringify('synthetic') } },
        { name: 'invoke_subagent', args: { Role: JSON.stringify('Interrupted Launch'), TypeName: JSON.stringify('self') } },
      ] },
      ...invokeRecord(3, childId2, JSON.stringify('Recovered Verifier')),
    ];
    writeRecords(f.transcript, interrupted);
    clearAgySubagentObserverCache();
    const recovered = await observeAgySubagents(f.storeDirs, parentId);
    assert.deepEqual(recovered.map(row => [row.conversationId, row.role, row.status]), [[childId2, 'Recovered Verifier', 'running']]);
  } finally { f.close(); }
});

test('transcript cache skips unchanged reads and reparses after stat changes', async () => {
  const f = fixture();
  clearAgySubagentObserverCache();
  try {
    writeRecords(f.transcript, invokeRecord(1));
    await observeAgySubagents(f.storeDirs, parentId);
    assert.equal(agySubagentObserverCacheStats().parses, 1);
    await observeAgySubagents(f.storeDirs, parentId);
    assert.equal(agySubagentObserverCacheStats().parses, 1);
    appendFileSync(f.transcript, '{malformed synthetic line}\n');
    await observeAgySubagents(f.storeDirs, parentId);
    assert.equal(agySubagentObserverCacheStats().parses, 2);
  } finally { f.close(); }
});

test('conversation summaries only settle a running child when their timestamp is fresh', async () => {
  const f = fixture();
  clearAgySubagentObserverCache();
  const dbPath = join(f.storeDir, 'conversation_summaries.db');
  mkdirSync(f.storeDir, { recursive: true });
  const db = new DatabaseSync(dbPath);
  try {
    db.exec(`CREATE TABLE conversation_summaries (
      parent_conversation_id TEXT, conversation_id TEXT, status TEXT, killed INTEGER,
      not_fully_idle INTEGER, step_count INTEGER, last_modified_time TEXT
    )`);
    const records: unknown[] = [...invokeRecord(1)];
    writeRecords(f.transcript, records);
    const put = (status: string, killed: number, notFullyIdle: number, stepCount: number, modified: string) => {
      db.prepare('DELETE FROM conversation_summaries').run();
      db.prepare(`INSERT INTO conversation_summaries
        (parent_conversation_id, conversation_id, status, killed, not_fully_idle, step_count, last_modified_time)
        VALUES (?, ?, ?, ?, ?, ?, ?)`).run(parentId, childId, status, killed, notFullyIdle, stepCount, modified);
    };
    put('CASCADE_RUN_STATUS_RUNNING', 1, 1, 2, stamp(4));
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'cancelled');
    put('CASCADE_RUN_STATUS_IDLE', 0, 0, 2, stamp(4));
    clearAgySubagentObserverCache();
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'completed');
    put('CASCADE_RUN_STATUS_RUNNING', 0, 1, 2, stamp(1));
    appendTool(records, 3, 'send_message', { Recipient: JSON.stringify(childId), Message: 'revive' }, { createdAt: stamp(4) });
    writeRecords(f.transcript, records);
    clearAgySubagentObserverCache();
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'running');
  } finally { db.close(); f.close(); }
});

test('thread subagent HTTP reads accept hub and read-link tokens and return prompt-redacted projections', async t => {
  const f = fixture();
  const dataDir = join(f.root, 'daemon-data');
  mkdirSync(dataDir, { recursive: true });
  const threadId = 'thread-parent-synthetic-001';
    const archivedThreadId = 'thread-archived-synthetic-001';
  const token = 'synthetic-hub-token-0123456789';
  let server: Server | undefined;
  const store = new Store(dataDir);
  const adapter = new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: f.storeDir });
  const manager = new ThreadManager(store, new Map([['agy', adapter]]),
    new Workdirs([f.workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch')), new AttachmentStore(dataDir));
  const linkTokens = new LinkTokens(dataDir);
  try {
    store.createThread({ id: threadId, agent: 'agy', cwd: f.workdir, title: 'Synthetic parent', permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(threadId, { agentSessionId: parentId });
    store.createThread({ id: archivedThreadId, agent: 'agy', cwd: f.workdir, title: 'Synthetic archived', permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(archivedThreadId, { agentSessionId: parentId, archivedAt: stamp(20) });
    writeRecords(f.transcript, invokeRecord(1));
    const link = await linkTokens.issue(7, 'read');
    server = createHttpServer({ manager, linkTokens, token, webDir: null, version: 'test' });
    const get = (path: string, bearer: string) => new Promise<{ status: number; json: () => unknown }>(resolve => {
      let status = 0;
      const req = { url: path, method: 'GET', headers: { authorization: `Bearer ${bearer}` } } as unknown as IncomingMessage;
      const res = {
        req,
        writeHead(code: number) { status = code; return this; },
        end(body?: Buffer | string) { resolve({ status, json: () => JSON.parse(String(body ?? '')) }); return this; },
      } as unknown as ServerResponse;
      server!.emit('request', req, res);
    });
    for (const bearer of [token, link.token]) {
      for (const path of ['/api/threads/subagents', `/api/threads/subagents?ids=${threadId},${archivedThreadId},unknown-thread`]) {
        const response = await get(path, bearer);
        assert.equal(response.status, 200);
        const body = response.json() as { byThread: Record<string, Array<Record<string, unknown>>>; observedThreadIds: string[] };
        assert.deepEqual(body.observedThreadIds, [threadId]);
        assert.equal(body.byThread[threadId]?.[0]?.conversationId, childId);
        assert.deepEqual(Object.keys(body.byThread[threadId]![0]!).sort(),
          ['callId', 'conversationId', 'role', 'typeName', 'status', 'startedAt', 'updatedAt'].sort());
        assert.doesNotMatch(JSON.stringify(body), /SYNTHETIC_PROMPT_SENTINEL|logAbsoluteUri|synthetic\.invalid/);
      }
      const direct = await get(`/api/threads/${threadId}/subagents`, bearer);
      assert.equal(direct.status, 200);
      const directBody = direct.json() as { threadId: string; subagents: Array<Record<string, unknown>> };
      assert.equal(directBody.threadId, threadId);
      assert.equal(directBody.subagents[0]?.status, 'running');
      assert.deepEqual(Object.keys(directBody.subagents[0]!).sort(),
        ['callId', 'conversationId', 'role', 'typeName', 'status', 'startedAt', 'updatedAt'].sort());
    }
    const unknown = await get('/api/threads/subagents?ids=unknown-thread', token);
    assert.deepEqual(unknown.json(), { byThread: {}, observedThreadIds: [] });

    // Write a subagent transcript initialized via SYSTEM_MESSAGE (async subagent / swarm assignment)
    // followed by tool execution and markdown output, and verify authorized read-only history readback.
    const childLogsDir = join(f.storeDir, 'brain', childId, '.system_generated', 'logs');
    mkdirSync(childLogsDir, { recursive: true });
    writeRecords(join(childLogsDir, 'transcript_full.jsonl'), [
      { step_index: 0, source: 'SYSTEM', type: 'SYSTEM_MESSAGE', status: 'DONE', created_at: stamp(2),
        content: `<SYSTEM_MESSAGE>\n[Message] timestamp=${stamp(2)} sender=system priority=HIGH content=[swarm] new board message #1\n</SYSTEM_MESSAGE>` },
      { step_index: 1, source: 'SYSTEM', type: 'SYSTEM_MESSAGE', status: 'DONE', created_at: stamp(2),
        content: `<SYSTEM_MESSAGE>\n[Message] timestamp=${stamp(2)} sender=${parentId} priority=HIGH content=Review exact PR head and check tests\n</SYSTEM_MESSAGE>` },
      { step_index: 2, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'DONE', created_at: stamp(3),
        thinking: 'Checking the diff and unit test coverage.',
        tool_calls: [{ name: 'run_command', args: { CommandLine: 'npm test', toolSummary: 'Run unit tests' } }] },
      { step_index: 3, source: 'MODEL', type: 'GENERIC', status: 'DONE', created_at: stamp(4),
        content: `Created At: ${stamp(3)}\nCompleted At: ${stamp(4)}\nAll tests passed.` },
      { step_index: 4, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'DONE', created_at: stamp(5),
        content: 'Exact head verified with passing unit tests.' },
    ]);

    for (const bearer of [token, link.token]) {
      const historyRes = await get(`/api/threads/${threadId}/subagents/history?callId=agy-step-1-0&conversationId=${childId}`, bearer);
      assert.equal(historyRes.status, 200);
      const historyBody = historyRes.json() as {
        threadId: string;
        parentTitle: string;
        subagent: { callId: string; conversationId: string; role: string; status: string };
        events: Array<{ type: string; data: Record<string, unknown> }>;
      };
      assert.equal(historyBody.threadId, threadId);
      assert.equal(historyBody.parentTitle, 'Synthetic parent');
      assert.equal(historyBody.subagent.conversationId, childId);
      assert.equal(historyBody.subagent.role, 'P1/P2 Fixer');
      assert.equal(historyBody.subagent.status, 'running');
      assert.equal(historyBody.events[0]?.type, 'turn.started');
      assert.equal(historyBody.events[0]?.data.text, 'Review exact PR head and check tests');
      assert.ok(historyBody.events.some(ev => ev.type === 'reasoning.delta' && ev.data.text === 'Checking the diff and unit test coverage.'));
      assert.ok(historyBody.events.some(ev => ev.type === 'tool.start' && ev.data.tool === 'run_command'));
      assert.ok(historyBody.events.some(ev => ev.type === 'tool.end' && ev.data.output === 'All tests passed.'));
      assert.ok(historyBody.events.some(ev => ev.type === 'message.delta' && ev.data.text === 'Exact head verified with passing unit tests.'));
      assert.equal(historyBody.events.some(ev => ev.type === 'turn.done'), false, 'active tail turn stays open while subagent is running');
    }

    // Foreign or unowned conversationId must fail closed with 404 even if a transcript exists on disk.
    const foreignLogsDir = join(f.storeDir, 'brain', childId2, '.system_generated', 'logs');
    mkdirSync(foreignLogsDir, { recursive: true });
    writeRecords(join(foreignLogsDir, 'transcript_full.jsonl'), [
      { step_index: 0, source: 'USER_EXPLICIT', type: 'USER_INPUT', content: 'UNOWNED_SUBAGENT_SECRET' },
    ]);
    const forbidden = await get(`/api/threads/${threadId}/subagents/history?conversationId=${childId2}`, token);
    assert.equal(forbidden.status, 404);
    assert.doesNotMatch(JSON.stringify(forbidden.json()), /UNOWNED_SUBAGENT_SECRET/);
    const mismatched = await get(`/api/threads/${threadId}/subagents/history?callId=agy-step-1-0&conversationId=${childId2}`, token);
    assert.equal(mismatched.status, 404);
    const missingQuery = await get(`/api/threads/${threadId}/subagents/history`, token);
    assert.equal(missingQuery.status, 400);
  } finally {
    if (server?.listening) await new Promise<void>(resolve => server!.close(() => resolve()));
    await manager.shutdown();
    await linkTokens.flush();
    store.close();
    f.close();
  }
  t.diagnostic('read-only endpoint fixtures contain synthetic thread and conversation ids only');
});
