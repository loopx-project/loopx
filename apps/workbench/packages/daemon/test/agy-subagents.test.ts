import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync, appendFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Server } from 'node:http';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { AgyAdapter } from '../src/adapters/agy.js';
import {
  clearAgySubagentObserverCache,
  agySubagentObserverCacheStats,
  observeAgySubagents,
  readAgySubagentHistory,
} from '../src/adapters/agy-subagents.js';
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

const creationNotice = 'The subagent will send you a message when it has completed its task or requires guidance. There is no need to poll for its response.';

function invokeRecord(step: number, id = childId, role: unknown = JSON.stringify('P1/P2 Fixer'), typeName: unknown = JSON.stringify('self')) {
  return [
    { step_index: step, source: 'MODEL', type: 'PLANNER_RESPONSE', status: 'DONE', created_at: stamp(step), tool_calls: [
      { name: 'invoke_subagent', args: { Role: role, TypeName: typeName, Prompt: JSON.stringify('SYNTHETIC_PROMPT_SENTINEL') } },
    ] },
    { step_index: step + 1, source: 'MODEL', type: 'GENERIC', status: 'DONE', created_at: stamp(step + 1), content:
      `Created At: ${stamp(step)}\nCompleted At: ${stamp(step + 1)}\nCreated the following subagent:\n{\n  "conversationId": "${id}",\n  "logAbsoluteUri": "https://synthetic.invalid/log"\n}\n${creationNotice}` },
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
  assert.equal(conversationIdOf(`${output}\r\n${creationNotice}`), childId);
  for (const extra of ['unrelated text', JSON.stringify({ conversationId: childId2 }), 'conversationId: unrelated-01']) {
    assert.equal(conversationIdOf(`${output}\n${extra}\n${creationNotice}`), undefined);
  }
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
    db.exec(`PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; CREATE TABLE conversation_summaries (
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
    put('CASCADE_RUN_STATUS_IDLE', 0, 0, 2, stamp(3));
    db.prepare('UPDATE conversation_summaries SET parent_conversation_id = ?').run(childId2);
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'running');
    put('CASCADE_RUN_STATUS_RUNNING', 0, 1, 2, stamp(3));
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'running');
    // Only the WAL changes. Neither the parent transcript nor the main DB file advances.
    put('CASCADE_RUN_STATUS_RUNNING', 1, 1, 2, stamp(4));
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'cancelled');
    put('CASCADE_RUN_STATUS_IDLE', 0, 0, 2, stamp(4));
    assert.equal((await observeAgySubagents(f.storeDirs, parentId))[0]!.status, 'completed');
    assert.equal(agySubagentObserverCacheStats().parses, 1);
    put('CASCADE_RUN_STATUS_IDLE', 0, 0, 2, stamp(1));
    appendTool(records, 3, 'send_message', { Recipient: JSON.stringify(childId), Message: 'revive' }, { createdAt: stamp(4) });
    writeRecords(f.transcript, records);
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

test('readAgySubagentHistory parses AGY subagent transcript into StoredEvent[], handles truncation and missing files', async () => {
  const f = fixture();
  try {
    // Missing transcript returns structured empty result without throwing.
    const missing = await readAgySubagentHistory(f.storeDirs, childId, { threadId: 'parent-t' });
    assert.deepEqual(missing, { events: [], truncated: false, unavailable: 'transcript_not_found' });

    // Traversal / invalid id fails closed.
    assert.equal((await readAgySubagentHistory(f.storeDirs, '../escape')).unavailable, 'invalid_id');
    assert.equal((await readAgySubagentHistory(f.storeDirs, '..')).unavailable, 'invalid_id');

    const childLogDir = join(f.storeDir, 'brain', childId, '.system_generated', 'logs');
    mkdirSync(childLogDir, { recursive: true });
    const childTranscript = join(childLogDir, 'transcript.jsonl');
    writeRecords(childTranscript, [
      {
        step_index: 0,
        source: 'SYSTEM',
        type: 'SYSTEM_MESSAGE',
        status: 'DONE',
        created_at: stamp(0),
        content: `[Message] timestamp=${stamp(0)} sender=${parentId} priority=MESSAGE_PRIORITY_HIGH content=Investigate the synthetic bug`,
      },
      {
        step_index: 1,
        source: 'MODEL',
        type: 'PLANNER_RESPONSE',
        status: 'DONE',
        created_at: stamp(1),
        thinking: 'Checking the synthetic file first.',
        content: 'Reading the file now.',
        tool_calls: [
          { name: 'update_focus', args: {} },
          { name: 'update_steps', args: { steps: [{ title: 'Inspect file', status: 'in_progress' }] } },
          { name: 'read_file', args: { Path: JSON.stringify('synthetic/file.ts') } },
          { name: 'run_command', args: { CommandLine: JSON.stringify('npm test') } },
        ],
      },
      { step_index: 2, source: 'MODEL', type: 'GENERIC', status: 'DONE', created_at: stamp(2), content: 'ok' },
      { step_index: 3, source: 'MODEL', type: 'GENERIC', status: 'DONE', created_at: stamp(3), content: 'ok' },
      {
        step_index: 4,
        source: 'MODEL',
        type: 'GENERIC',
        status: 'DONE',
        created_at: stamp(4),
        content: `Created At: ${stamp(1)}\nCompleted At: ${stamp(4)}\nline 1 of synthetic file`,
      },
      {
        step_index: 5,
        source: 'MODEL',
        type: 'GENERIC',
        status: 'ERROR',
        error: { message: 'synthetic command failed' },
        created_at: stamp(5),
        content: '',
      },
      { step_index: 6, source: 'SYSTEM', type: 'CHECKPOINT', status: 'DONE', created_at: stamp(6) },
      {
        step_index: 7,
        source: 'MODEL',
        type: 'PLANNER_RESPONSE',
        status: 'DONE',
        created_at: stamp(7),
        content: 'Done investigating.',
      },
    ]);

    const completed = await readAgySubagentHistory(f.storeDirs, childId, { threadId: 'parent-t', running: false });
    assert.equal(completed.truncated, false);
    assert.equal(completed.unavailable, undefined);
    assert.deepEqual(completed.events.map(e => e.seq), completed.events.map((_, i) => i + 1));
    assert.deepEqual(
      completed.events.map(e => e.type),
      [
        'turn.started',
        'reasoning.delta',
        'message.delta',
        'plan.updated',
        'tool.start',
        'tool.start',
        'tool.end',
        'tool.end',
        'context.compaction',
        'message.delta',
        'turn.done',
      ],
    );
    assert.equal(completed.events[0]!.data.text, 'Investigate the synthetic bug');
    assert.equal(completed.events[4]!.data.tool, 'read_file');
    assert.equal(completed.events[6]!.data.output, 'line 1 of synthetic file');
    assert.equal(completed.events[6]!.data.status, 'completed');
    assert.equal(completed.events[7]!.data.status, 'failed');
    assert.equal(completed.events[7]!.data.output, 'synthetic command failed');

    // Running subagent keeps the latest turn open (no trailing turn.done).
    const live = await readAgySubagentHistory(f.storeDirs, childId, { threadId: 'parent-t', running: true });
    assert.notEqual(live.events.at(-1)?.type, 'turn.done');

    // Bounding maxEvents sets truncated=true and renumbers seq 1..N.
    const bounded = await readAgySubagentHistory(f.storeDirs, childId, { threadId: 'parent-t', maxEvents: 3 });
    assert.equal(bounded.truncated, true);
    assert.equal(bounded.events.length, 3);
    assert.deepEqual(bounded.events.map(e => e.seq), [1, 2, 3]);
  } finally {
    f.close();
  }
});

test('subagent history HTTP endpoint enforces ownership, rejects traversal, and returns read-only history', async () => {
  const f = fixture();
  const dataDir = join(f.root, 'daemon-data');
  mkdirSync(dataDir, { recursive: true });
  const threadId = 'thread-parent-history-001';
  const unrelatedChildId = '00000000-0000-4000-8000-000000000099';
  const token = 'synthetic-hub-token-history-0123';
  let server: Server | undefined;
  const store = new Store(dataDir);
  const adapter = new AgyAdapter(['agy'], { LOOPX_WORKBENCH_AGY_HOME: f.storeDir });
  const manager = new ThreadManager(
    store,
    new Map([['agy', adapter]]),
    new Workdirs([f.workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch')),
    new AttachmentStore(dataDir),
  );
  const linkTokens = new LinkTokens(dataDir);
  try {
    store.createThread({ id: threadId, agent: 'agy', cwd: f.workdir, title: 'Parent', permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(threadId, { agentSessionId: parentId });
    // Parent observed childId and childId2, NOT unrelatedChildId.
    writeRecords(f.transcript, [...invokeRecord(1, childId), ...invokeRecord(3, childId2, JSON.stringify('Missing Transcript'))]);

    // Write transcript for childId AND for unrelatedChildId (to prove unrelated files on disk cannot be read).
    for (const id of [childId, unrelatedChildId]) {
      const dir = join(f.storeDir, 'brain', id, '.system_generated', 'logs');
      mkdirSync(dir, { recursive: true });
      writeRecords(join(dir, 'transcript.jsonl'), [
        { step_index: 0, source: 'USER', type: 'USER_INPUT', created_at: stamp(1), content: `Prompt for ${id}` },
        { step_index: 1, source: 'MODEL', type: 'PLANNER_RESPONSE', created_at: stamp(2), content: `Reply from ${id}` },
      ]);
    }

    const link = await linkTokens.issue(7, 'read');
    server = createHttpServer({ manager, linkTokens, token, webDir: null, version: 'test' });
    const get = (path: string, bearer: string) => new Promise<{ status: number; json: () => any }>(resolve => {
      let status = 0;
      const req = { url: path, method: 'GET', headers: { authorization: `Bearer ${bearer}` } } as unknown as IncomingMessage;
      const res = {
        req,
        writeHead(code: number) { status = code; return this; },
        end(body?: Buffer | string) { resolve({ status, json: () => JSON.parse(String(body ?? '{}')) }); return this; },
      } as unknown as ServerResponse;
      server!.emit('request', req, res);
    });

    // Authorized read with permanent token and read-only link token.
    for (const bearer of [token, link.token]) {
      const ok = await get(`/api/threads/${threadId}/subagents/${childId}/history`, bearer);
      assert.equal(ok.status, 200);
      const body = ok.json();
      assert.equal(body.threadId, threadId);
      assert.equal(body.conversationId, childId);
      assert.equal(body.subagent.conversationId, childId);
      assert.equal(body.subagent.status, 'running');
      assert.equal(body.truncated, false);
      assert.deepEqual(body.events.map((e: any) => e.type), ['turn.started', 'message.delta']);
      assert.equal(body.events[0].data.text, `Prompt for ${childId}`);
      assert.equal(body.events[1].data.text, `Reply from ${childId}`);
    }

    // Observed subagent with missing transcript returns 200 with structured empty events.
    const noFile = await get(`/api/threads/${threadId}/subagents/${childId2}/history`, token);
    assert.equal(noFile.status, 200);
    assert.deepEqual(noFile.json().events, []);
    assert.equal(noFile.json().unavailable, 'transcript_not_found');

    // Unrelated conversationId (even though transcript exists on disk!) MUST be rejected with 404.
    const unrelated = await get(`/api/threads/${threadId}/subagents/${unrelatedChildId}/history`, token);
    assert.equal(unrelated.status, 404);

    // Unknown parent threadId MUST be rejected with 404.
    const badThread = await get(`/api/threads/nonexistent-thread/subagents/${childId}/history`, token);
    assert.equal(badThread.status, 404);

    // Path traversal / malformed conversationId MUST be rejected with 400 (HTTP + direct manager boundary).
    for (const badId of ['..%2Fescape', '..%5Cescape', 'foo..bar-001', 'sub%2Fchild-001', 'sub%5Cchild-001', 'tiny']) {
      const res = await get(`/api/threads/${threadId}/subagents/${badId}/history`, token);
      assert.equal(res.status, 400, `expected 400 for ${badId}, got ${res.status}`);
    }
    for (const badId of ['..', '.', '../escape', '..\\escape', 'a..b-1234', 'bad\0id-1234']) {
      await assert.rejects(() => manager.threadSubagentHistory(threadId, badId), { status: 400 });
    }

    // EACCES unreadable child transcript (while parent transcript remains readable):
    // HTTP returns 200 with unavailable='transcript_unreadable', isolated Node subprocess does not crash,
    // and restoring read permission lets subsequent retries succeed on the same session.
    if (typeof process.getuid !== 'function' || process.getuid() !== 0) {
      const childTranscriptPath = join(f.storeDir, 'brain', childId, '.system_generated', 'logs', 'transcript.jsonl');
      chmodSync(childTranscriptPath, 0o000);
      try {
        const unreadableRes = await get(`/api/threads/${threadId}/subagents/${childId}/history`, token);
        assert.equal(unreadableRes.status, 200);
        assert.deepEqual(unreadableRes.json().events, []);
        assert.equal(unreadableRes.json().unavailable, 'transcript_unreadable');

        const adapterUrl = new URL('../src/adapters/agy-subagents.ts', import.meta.url).href;
        const here = dirname(fileURLToPath(import.meta.url));
        const sub = spawnSync(
          process.execPath,
          [
            '--import',
            'tsx',
            '--input-type=module',
            '-e',
            `import { readAgySubagentHistory } from ${JSON.stringify(adapterUrl)};` +
              `const res = await readAgySubagentHistory([${JSON.stringify(f.storeDir)}], ${JSON.stringify(childId)});` +
              `process.stdout.write(JSON.stringify(res));`,
          ],
          { cwd: join(here, '..'), encoding: 'utf8' },
        );
        assert.equal(sub.status, 0, `isolated subprocess exited ${sub.status}: ${sub.stderr}`);
        assert.deepEqual(JSON.parse(sub.stdout), {
          events: [],
          truncated: false,
          unavailable: 'transcript_unreadable',
        });
      } finally {
        chmodSync(childTranscriptPath, 0o600);
      }
      const recovered = await get(`/api/threads/${threadId}/subagents/${childId}/history`, token);
      assert.equal(recovered.status, 200);
      assert.equal(recovered.json().unavailable, undefined);
      assert.equal(recovered.json().events.length, 2);
    }
  } finally {
    if (server?.listening) await new Promise<void>(resolve => server!.close(() => resolve()));
    await manager.shutdown();
    await linkTokens.flush();
    store.close();
    f.close();
  }
});
