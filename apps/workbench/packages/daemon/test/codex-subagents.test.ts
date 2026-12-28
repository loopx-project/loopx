import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { appendFileSync, chmodSync, mkdirSync, mkdtempSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { zstdCompressSync } from 'node:zlib';
import type { IncomingMessage, Server, ServerResponse } from 'node:http';
import { CodexAppServerAdapter, mapCodexItemEnd, mapCodexItemStart, turnsFromCodexHistory } from '../src/adapters/codex.js';
import {
  clearCodexSubagentObserverCache, codexSubagentObserverCacheStats, CodexLiveSubagentStore,
  mapCodexSubagentStatus, mergeObservedCodexSubagents, normalizeCodexCollabItem, observeCodexSubagentsFromDisk,
  readCodexSubagentHistory,
} from '../src/adapters/codex-subagents.js';
import { conversationIdOf, isSubagentRefreshTool, isSubagentSpawnTool, projectSubagentTool } from '../src/subagent-tool.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const here = dirname(fileURLToPath(import.meta.url));
const parentId = 'synthetic-parent-session-001';
const childId = 'synthetic-child-session-001';
const childId2 = 'synthetic-child-session-002';
const childId3 = 'synthetic-child-session-003';
const stamp = (second: number) => new Date(Date.parse('2026-12-15T00:00:00.000Z') + second * 1000).toISOString();

function fixture() {
  const root = mkdtempSync(join(tmpdir(), 'codex-observer-synthetic-'));
  const configDir = join(root, 'codex-home');
  const workdir = join(root, 'synthetic-project');
  mkdirSync(workdir, { recursive: true });
  return { root, configDir, workdir, close: () => rmSync(root, { recursive: true, force: true }) };
}

function rolloutFile(configDir: string, sessionId = parentId) {
  const dir = join(configDir, 'sessions', '2026', '12', '15');
  mkdirSync(dir, { recursive: true });
  return join(dir, `rollout-synthetic-${sessionId}.jsonl`);
}

function writeRollout(path: string, records: unknown[]) {
  writeFileSync(path, records.map(record => JSON.stringify(record)).join('\n') + '\n');
}

function collab(type: 'collabAgentToolCall' | 'collab_tool_call', tool = 'spawnAgent', extra: Record<string, unknown> = {}) {
  return { type, callId: `call_${type}_synthetic_001`, tool, senderThreadId: parentId,
    prompt: 'SYNTHETIC_PROMPT_SECRET', message: 'SYNTHETIC_MESSAGE_SECRET', role: 'Synthetic Researcher',
    agentType: 'synthetic', receiverThreadIds: [childId], ...extra };
}

test('Codex collab event and history projections support both wire names with prompt and path redaction', () => {
  for (const tool of ['invoke_subagent', 'spawn_agent', 'spawnAgent']) assert.equal(isSubagentSpawnTool(tool), true);
  for (const tool of ['collabAgentToolCall', 'collab_tool_call', 'send_input', 'sendInput', 'resume_agent', 'resumeAgent',
    'wait', 'wait_agent', 'waitAgent', 'close_agent', 'closeAgent', 'send_message', 'sendMessage', 'followup_task',
    'followupTask', 'interrupt_agent', 'interruptAgent', 'list_agents', 'listAgents']) assert.equal(isSubagentRefreshTool(tool), true, tool);
  assert.equal(isSubagentSpawnTool('wait'), false);
  assert.equal(isSubagentRefreshTool('shell'), false);
  assert.equal(projectSubagentTool('tool.start', { id: 'call_non_spawn_001', tool: 'wait', status: 'in_progress' }, stamp(0)), undefined);
  assert.equal(projectSubagentTool('tool.start', { id: 'call_non_spawn_002', tool: 'close_agent', status: 'in_progress' }, stamp(0)), undefined);
  const sharedProjection = projectSubagentTool('tool.start', { id: 'call_shared_spawn_001', tool: 'spawnAgent', status: 'in_progress',
    input: { role: 'Synthetic Reviewer', agent_type: 'synthetic', prompt: 'SYNTHETIC_PROMPT_SECRET' }, output: { agentId: childId } }, stamp(0));
  assert.deepEqual([sharedProjection?.role, sharedProjection?.typeName, sharedProjection?.conversationId],
    ['Synthetic Reviewer', 'synthetic', childId]);
  for (const type of ['collabAgentToolCall', 'collab_tool_call'] as const) {
    const item = collab(type, 'spawnAgent', { role: '/synthetic/private/role', agentType: 'C:\\synthetic\\private' });
    const start = mapCodexItemStart(item)!;
    const end = mapCodexItemEnd(item)!;
    assert.equal(start.type, 'tool.start');
    assert.equal(start.data.tool, 'spawn_agent');
    assert.deepEqual(start.data.input, undefined, 'path-like labels are discarded');
    assert.equal(end.type, 'tool.end');
    assert.equal(end.data.tool, 'spawn_agent');
    assert.equal(end.data.status, 'completed');
    assert.deepEqual(end.data.output, { receiverThreadIds: [childId] });
    const history = turnsFromCodexHistory([{ id: 'synthetic-turn-001', items: [item] }]);
    assert.deepEqual(history[0]?.events.map(event => event.type), ['tool.start', 'tool.end']);
    assert.equal(history[0]?.events[0]?.data.tool, 'spawn_agent');
    assert.doesNotMatch(JSON.stringify({ start, end, history }), /SYNTHETIC_.*SECRET|synthetic\/private|C:\\\\synthetic/);
  }
  const snake = mapCodexItemStart(collab('collab_tool_call', 'spawn_agent', { role: 'Synthetic Builder', agentType: undefined, agent_type: 'synthetic-test' }))!;
  assert.deepEqual(snake.data.input, { Role: 'Synthetic Builder', TypeName: 'synthetic-test' });
  assert.equal(conversationIdOf('I saw conversationId: invalid-01'), undefined);
  assert.equal(conversationIdOf({ conversationId: '/synthetic/path' }), undefined);
  assert.equal(conversationIdOf({ conversation_id: 'tiny' }), undefined);
  assert.equal(conversationIdOf({ agentId: childId }), childId);
  assert.equal(conversationIdOf({ threadId: childId }), undefined);
  assert.equal(conversationIdOf({ receiver_thread_ids: ['short', childId] }), childId);
  const parsed = normalizeCodexCollabItem(collab('collabAgentToolCall', 'sendInput', {
    senderThreadId: parentId, role: 'Synthetic role', agentType: '/synthetic/private/type',
  }));
  assert.equal(parsed?.action, 'followup');
  assert.equal(parsed?.tool, 'send_input');
  assert.equal(parsed?.role, 'Synthetic role');
  assert.equal(parsed?.typeName, undefined);
  assert.doesNotMatch(JSON.stringify(parsed), /SYNTHETIC_.*SECRET|synthetic\/private/);
  const aliases: Array<[string, string, string]> = [
    ['spawn_agent', 'spawn', 'spawn_agent'], ['spawnAgent', 'spawn', 'spawn_agent'],
    ['send_input', 'followup', 'send_input'], ['sendInput', 'followup', 'send_input'],
    ['resume_agent', 'followup', 'resume_agent'], ['resumeAgent', 'followup', 'resume_agent'],
    ['send_message', 'followup', 'send_message'], ['sendMessage', 'followup', 'send_message'],
    ['followup_task', 'followup', 'followup_task'], ['followupTask', 'followup', 'followup_task'],
    ['wait', 'wait', 'wait'], ['wait_agent', 'wait', 'wait'], ['waitAgent', 'wait', 'wait'],
    ['close_agent', 'close', 'close_agent'], ['closeAgent', 'close', 'close_agent'],
    ['interrupt_agent', 'close', 'interrupt_agent'], ['interruptAgent', 'close', 'interrupt_agent'],
    ['list_agents', 'list', 'list_agents'], ['listAgents', 'list', 'list_agents'],
  ];
  for (const [tool, action, canonical] of aliases) {
    const value = normalizeCodexCollabItem({ type: 'collab_tool_call', tool, call_id: 'call_alias_synthetic_001' });
    assert.deepEqual([value?.action, value?.tool], [action, canonical], tool);
  }
});

test('Codex status normalization accepts app-server and externally tagged lifecycle states', () => {
  const cases: Array<[unknown, string]> = [
    ['completed', 'completed'], ['ERRORED', 'failed'], ['failed', 'failed'], ['shutdown', 'cancelled'],
    ['not_found', 'cancelled'], ['notFound', 'cancelled'], ['interrupted', 'cancelled'], ['canceled', 'cancelled'],
    ['pendingInit', 'running'], ['pending_init', 'running'], ['inProgress', 'running'],
    [{ status: 'running' }, 'running'], [{ completed: 'synthetic result' }, 'completed'],
    [{ errored: 'synthetic error' }, 'failed'], [{ closed: null }, 'cancelled'], [{ notFound: null }, 'cancelled'],
  ];
  for (const [raw, expected] of cases) assert.equal(mapCodexSubagentStatus(raw), expected, String(raw));
  assert.equal(mapCodexSubagentStatus('unknown'), null);
});

test('live Codex stdio notifications preserve child state across parent turns and reject foreign senders', async t => {
  const f = fixture();
  const adapter = new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex-collab.mjs')], { CODEX_HOME: f.configDir });
  const session = await adapter.start({ cwd: f.workdir });
  t.after(async () => { await session.close(); f.close(); });
  const allEvents: Array<{ type: string; data: Record<string, any> }> = [];
  const run = async (scenario: string) => {
    const events: Array<{ type: string; data: Record<string, any> }> = [];
    const result = await session.prompt({ text: `scenario:${scenario}`, images: [] }, {
      emit: event => { events.push(event as typeof events[number]); allEvents.push(event as typeof events[number]); },
      requestApproval: async () => ({ cancelled: true }),
    });
    assert.equal(result.stopReason, 'end_turn');
    return events;
  };

  const spawnEvents = await run('spawn');
  assert.ok(spawnEvents.some(event => event.type === 'tool.start' && event.data.tool === 'spawn_agent'));
  assert.ok(spawnEvents.some(event => event.type === 'tool.end' && event.data.tool === 'spawn_agent' &&
    Array.isArray(event.data.output?.receiverThreadIds) && event.data.output.receiverThreadIds[0] === childId));
  // Write a stale on-disk rollout showing the child as running earlier; live wait/close must supersede it.
  writeRollout(rolloutFile(f.configDir, parentId), [
    { type: 'session_meta', payload: { id: parentId } },
    { timestamp: new Date(Date.now() - 60_000).toISOString(), type: 'response_item', payload: { type: 'collab_tool_call', phase: 'completed', ...collab('collab_tool_call', 'spawn_agent', { callId: 'call_synthetic_spawn_001' }) } },
  ]);
  const { rows: afterSpawn, complete } = await adapter.observeSubagents(parentId, f.workdir);
  assert.equal(complete, true);
  assert.equal(afterSpawn.length, 1);
  assert.equal(afterSpawn[0]?.conversationId, childId);
  assert.equal(afterSpawn[0]?.status, 'running');
  assert.ok(typeof afterSpawn[0]?.updatedAt === 'string' && afterSpawn[0].updatedAt.length > 0);
  const wrongEvents = await run('wrong-sender');
  assert.ok(!wrongEvents.some(event => event.data.id === 'call_wrong_sender_001'));
  assert.equal((await adapter.observeSubagents(parentId, f.workdir)).rows.length, 1);

  await run('wait-completed');
  assert.equal((await adapter.observeSubagents(parentId, f.workdir)).rows[0]?.status, 'completed');
  await run('send-input');
  assert.equal((await adapter.observeSubagents(parentId, f.workdir)).rows[0]?.status, 'running');
  await run('resume-agent');
  assert.equal((await adapter.observeSubagents(parentId, f.workdir)).rows[0]?.status, 'running');
  await run('wait-errored');
  assert.equal((await adapter.observeSubagents(parentId, f.workdir)).rows[0]?.status, 'failed');
  await run('close-shutdown');
  assert.equal((await adapter.observeSubagents(parentId, f.workdir)).rows[0]?.status, 'cancelled');
  await run('failed-spawn');
  assert.ok((await adapter.observeSubagents(parentId, f.workdir)).rows.some(row => row.callId === 'call_synthetic_failed_spawn_001' && row.status === 'failed'));
  assert.doesNotMatch(JSON.stringify({ allEvents, rows: await adapter.observeSubagents(parentId, f.workdir) }), /SYNTHETIC_.*SECRET/);
});

test('Codex rollout observer merges collab items, tool call pairs, wait states, and known child notices', async () => {
  const f = fixture();
  clearCodexSubagentObserverCache();
  try {
    const path = rolloutFile(f.configDir);
    const records = [
      { type: 'session_meta', payload: { id: parentId } },
      { timestamp: stamp(1), type: 'response_item', payload: { type: 'collab_tool_call', phase: 'started', ...collab('collab_tool_call') } },
      { timestamp: stamp(2), type: 'event_msg', payload: { type: 'collab_tool_call', phase: 'completed', ...collab('collab_tool_call', 'spawn_agent', { role: '/synthetic/private/role' }) } },
      { timestamp: stamp(3), type: 'response_item', payload: { type: 'function_call', name: 'functions.spawn_agent', call_id: 'call_spawn_rollout_002', arguments: JSON.stringify({ task: 'SYNTHETIC_TASK_SECRET', nickname: 'Synthetic Analyst' }) } },
      { timestamp: stamp(4), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_spawn_rollout_002', output: JSON.stringify({ agent_id: childId2, status: { running: null }, nickname: 'Synthetic Analyst' }) } },
      { timestamp: stamp(4.5), type: 'response_item', payload: { type: 'custom_tool_call', name: 'list_agents', call_id: 'call_list_rollout_001', arguments: '{}' } },
      { timestamp: stamp(4.6), type: 'response_item', payload: { type: 'custom_tool_call_output', call_id: 'call_list_rollout_001',
        output: JSON.stringify({ agents_states: { [childId2]: { status: 'running', message: 'SYNTHETIC_LIST_SECRET' } } }) } },
      { timestamp: stamp(5), type: 'response_item', payload: { type: 'function_call', name: 'wait', call_id: 'call_wait_rollout_001', arguments: JSON.stringify({ ids: [childId2] }) } },
      { timestamp: stamp(6), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_wait_rollout_001', output: JSON.stringify({ status: { [childId2]: { completed: 'SYNTHETIC_RESULT_SECRET' } }, timed_out: false }) } },
      { timestamp: stamp(6.5), type: 'response_item', payload: { type: 'function_call', name: 'wait', call_id: 'call_wait_tagged_001', arguments: JSON.stringify({ receiver_thread_ids: [childId2] }) } },
      { timestamp: stamp(6.6), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_wait_tagged_001', output: JSON.stringify({ completed: 'SYNTHETIC_TAGGED_RESULT_SECRET' }) } },
      { timestamp: stamp(7), type: 'response_item', payload: { type: 'function_call', name: 'send_input', call_id: 'call_followup_rollout_001', arguments: JSON.stringify({ id: childId2, message: 'SYNTHETIC_FOLLOWUP_SECRET' }) } },
      { timestamp: stamp(8), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_followup_rollout_001', output: 'accepted' } },
      { timestamp: stamp(9), type: 'response_item', payload: { type: 'function_call', name: 'resume_agent', call_id: 'call_resume_rollout_001', arguments: JSON.stringify({ id: childId2 }) } },
      { timestamp: stamp(10), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_resume_rollout_001', output: 'accepted' } },
      { timestamp: stamp(11), type: 'response_item', payload: { type: 'function_call', name: 'wait_agent', call_id: 'call_wait_rollout_002', arguments: JSON.stringify({ ids: [childId2] }) } },
      { timestamp: stamp(12), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_wait_rollout_002', output: JSON.stringify({ status: { [childId2]: { errored: 'SYNTHETIC_ERROR_SECRET' } }, timed_out: false }) } },
      { timestamp: stamp(13), type: 'response_item', payload: { type: 'function_call', name: 'close_agent', call_id: 'call_close_rollout_001', arguments: JSON.stringify({ id: childId2 }) } },
      { timestamp: stamp(14), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_close_rollout_001', output: JSON.stringify({ status: { shutdown: 'synthetic' } }) } },
      { timestamp: stamp(14.5), type: 'response_item', payload: { type: 'function_call', name: 'spawn_agent', call_id: 'call_failed_spawn_rollout_001',
        arguments: JSON.stringify({ task: 'SYNTHETIC_FAILED_TASK_SECRET', role: '/synthetic/private/failed-role' }) } },
      { timestamp: stamp(14.6), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_failed_spawn_rollout_001',
        output: JSON.stringify({ status: 'failed', error: 'SYNTHETIC_FAILED_SPAWN_SECRET' }) } },
      { timestamp: stamp(15), type: 'event_msg', payload: { type: 'collab_agent_spawn_begin', sender_thread_id: parentId,
        call_id: 'call_native_spawn_001', agent_nickname: 'Synthetic Event Worker' } },
      { timestamp: stamp(16), type: 'event_msg', payload: { type: 'collab_agent_spawn_end', sender_thread_id: parentId,
        call_id: 'call_native_spawn_001', new_thread_id: childId3, agent_nickname: 'Synthetic Event Worker' } },
      { timestamp: stamp(17), type: 'event_msg', payload: { type: 'collab_agent_interaction_begin', sender_thread_id: parentId,
        call_id: 'call_native_interaction_001', receiver_thread_id: childId3, message: 'SYNTHETIC_INTERACTION_SECRET' } },
      { timestamp: stamp(18), type: 'event_msg', payload: { type: 'collab_agent_interaction_end', sender_thread_id: parentId,
        call_id: 'call_native_interaction_001', receiver_thread_id: childId3 } },
      { timestamp: stamp(19), type: 'event_msg', payload: { type: 'collab_waiting_begin', sender_thread_id: parentId,
        call_id: 'call_native_wait_001', agents_states: { [childId3]: { status: 'completed', message: 'SYNTHETIC_WAIT_SECRET' } } } },
      { timestamp: stamp(20), type: 'event_msg', payload: { type: 'collab_waiting_end', sender_thread_id: parentId,
        call_id: 'call_native_wait_001', agents_states: { [childId3]: { status: 'completed' } } } },
      { timestamp: stamp(21), type: 'event_msg', payload: { type: 'collab_close_begin', sender_thread_id: parentId,
        call_id: 'call_native_close_001', receiver_thread_id: childId3 } },
      { timestamp: stamp(22), type: 'event_msg', payload: { type: 'collab_close_end', sender_thread_id: parentId,
        call_id: 'call_native_close_001', receiver_thread_id: childId3, agents_states: { [childId3]: { shutdown: 'synthetic' } } } },
      { timestamp: stamp(23), type: 'response_item', payload: { type: 'message', role: 'user', content: [{ type: 'input_text',
        text: `<subagent_notification>{"agent_id":"${childId}","status":{"completed":"SYNTHETIC_NOTICE_SECRET"}}</subagent_notification> <subagent_notification>{"agent_id":"synthetic-unknown-child-001","status":"failed","message":"SYNTHETIC_UNKNOWN_SECRET"}</subagent_notification>` }] } },
    ];
    for (const [endIndex, expected] of [
      [4, 'running'],     // after spawn_agent output
      [8, 'completed'],   // after wait output with { status: { [childId2]: { completed } } }
      [12, 'running'],    // after send_input { id }
      [14, 'running'],    // after resume_agent { id }
      [16, 'failed'],     // after wait_agent output with { status: { [childId2]: { errored } } }
      [18, 'cancelled'],  // after close_agent { id }
    ] as const) {
      clearCodexSubagentObserverCache();
      writeRollout(path, records.slice(0, endIndex + 1));
      const snap = await observeCodexSubagentsFromDisk(f.configDir, parentId);
      assert.equal(snap?.find(row => row.conversationId === childId2)?.status, expected, `rollout step ${endIndex}`);
    }
    clearCodexSubagentObserverCache();
    writeRollout(path, records);
    const rows = await observeCodexSubagentsFromDisk(f.configDir, parentId);
    assert.ok(rows);
    assert.deepEqual(rows.map(row => [row.conversationId ?? row.callId, row.status]).sort(),
      [[childId, 'completed'], [childId2, 'cancelled'], [childId3, 'cancelled'], ['call_failed_spawn_rollout_001', 'failed']].sort());
    assert.equal(rows.find(row => row.conversationId === childId2)?.role, 'Synthetic Analyst');
    assert.doesNotMatch(JSON.stringify(rows), /SYNTHETIC_.*SECRET|synthetic\/private|private\/role/);
    assert.equal(codexSubagentObserverCacheStats().parses, 1);
    await observeCodexSubagentsFromDisk(f.configDir, parentId);
    assert.equal(codexSubagentObserverCacheStats().parses, 1);
    appendFileSync(path, '{synthetic malformed line}\n');
    await observeCodexSubagentsFromDisk(f.configDir, parentId);
    assert.equal(codexSubagentObserverCacheStats().parses, 2);
  } finally { f.close(); }
});

test('Codex task paths correlate host replies without granting a child conversation or exposing names', async t => {
  const f = fixture();
  t.after(() => { clearCodexSubagentObserverCache(); f.close(); });
  const path = rolloutFile(f.configDir);
  const call = (call_id: string, name = 'spawn_agent', args = {}) => ({
    type: 'function_call', call_id, name, arguments: JSON.stringify(args),
  });
  const result = (call_id: string, output: unknown) => ({
    type: 'function_call_output', call_id, output: typeof output === 'string' ? output : JSON.stringify(output),
  });
  const alpha = '/root/private_alpha';
  const beta = '/root/private_beta';
  const reply = (author: string, kind = 'FINAL_ANSWER', recipient = '/root') => ({
    type: 'agent_message', author, recipient, content: [{ type: 'input_text',
      text: `Message Type: ${kind}\nTask name: ${recipient}\nSender: ${author}\nPayload:\nprivate_result` }],
  });
  const records = (...items: unknown[]) => items.map(payload => ({ type: 'response_item', payload }));
  const observe = async (id = parentId) => {
    const rows = await observeCodexSubagentsFromDisk(f.configDir, id);
    assert.ok(rows);
    assert.doesNotMatch(JSON.stringify(rows), /private_|taskKey/);
    assert.ok(rows.every(row => !row.conversationId || row.conversationId === childId));
    return Object.fromEntries(rows.map(row => [row.callId, row.status]));
  };
  const append = (...items: unknown[]) => appendFileSync(path, records(...items).map(r => JSON.stringify(r)).join('\n') + '\n');
  writeRollout(path, records(call('a'), call('b'), result('b', { task_name: beta }), result('a', { task_name: alpha }),
    call('c'), result('c', 'collab spawn failed: capacity'), call('d'), result('d', {}),
    call('e'), result('e', { agent_id: childId, task_name: '/root/dual' }),
    reply(beta, 'MESSAGE'), reply(alpha, 'FINAL_ANSWER', '/root/other'), reply('/root/unknown'),
    { ...reply(beta), type: 'message', role: 'assistant' }, { ...reply(alpha), author: beta }));
  const initial = { a: 'running', b: 'running', c: 'failed', d: 'running', e: 'running' };
  assert.deepEqual(await observe(), initial);
  append(reply(alpha), reply(alpha), call('a'), result('a', { task_name: alpha }), reply('/root/dual'));
  assert.deepEqual(await observe(), { ...initial, a: 'completed', e: 'completed' });
  append(call('follow', 'followup_task', { target: 'private_alpha' }), result('follow', ''));
  assert.equal((await observe()).a, 'running');
  append(call('list', 'list_agents'), result('list', { agents: [
    { agent_name: beta, agent_status: { errored: 'private_result' } },
    { agent_name: '/root/unknown', agent_status: 'running' },
  ] }), reply(alpha));
  const ended = { ...initial, a: 'completed', b: 'failed', e: 'completed' };
  assert.deepEqual(await observe(), ended);
  const other = 'synthetic-parent-other';
  writeRollout(rolloutFile(f.configDir, other), records(call('a'), result('a', { task_name: alpha })));
  assert.deepEqual(await observe(other), { a: 'running' });
  append(call('x'), result('x', { task_name: '/root/shared' }), call('y'), result('y', { task_name: '/root/shared' }),
    reply('/root/shared'));
  assert.deepEqual(await observe(), { ...ended, x: 'running', y: 'running' });
  const archived = 'synthetic-parent-archive';
  const large = records(call('z'), result('z', { task_name: beta }), { type: 'message', text: 'x'.repeat(1100000) }, reply(beta));
  writeFileSync(rolloutFile(f.configDir, archived) + '.zst', zstdCompressSync(Buffer.from(large.map(r => JSON.stringify(r)).join('\n') + '\n')));
  assert.deepEqual(await observe(archived), { z: 'completed' });
});

test('Codex rollout observer rejects traversal, symlinks, wrong sessions, and foreign senders', async () => {
  const f = fixture();
  clearCodexSubagentObserverCache();
  try {
    for (const id of ['../escape', '.', '..', 'nested/id', 'nested\\id']) {
      assert.deepEqual(await observeCodexSubagentsFromDisk(f.configDir, id), null);
    }
    const wrongSession = rolloutFile(f.configDir, 'synthetic-wrong-session-001');
    writeRollout(wrongSession, [
      { type: 'session_meta', payload: { id: 'synthetic-other-session-001' } },
      { type: 'response_item', payload: { type: 'collab_tool_call', phase: 'started', ...collab('collab_tool_call') } },
    ]);
    assert.deepEqual(await observeCodexSubagentsFromDisk(f.configDir, 'synthetic-wrong-session-001'), null);

    const parentDir = join(f.configDir, 'sessions', '2026', '12', '15');
    const symlinkId = 'synthetic-symlink-session-001';
    const target = join(parentDir, 'rollout-target.jsonl');
    writeRollout(target, [{ type: 'session_meta', payload: { id: symlinkId } }]);
    symlinkSync(target, join(parentDir, `rollout-link-${symlinkId}.jsonl`));
    assert.deepEqual(await observeCodexSubagentsFromDisk(f.configDir, symlinkId), null);

    const archivedId = 'synthetic-archived-session-001';
    const archivedDir = join(f.configDir, 'archived_sessions', '2026', '12', '15');
    mkdirSync(archivedDir, { recursive: true });
    writeRollout(join(archivedDir, `rollout-synthetic-${archivedId}.jsonl`), [
      { type: 'session_meta', payload: { id: archivedId } },
      { timestamp: stamp(1), type: 'response_item', payload: { type: 'collab_tool_call', phase: 'started',
        ...collab('collab_tool_call', 'spawn_agent', { senderThreadId: archivedId }) } },
    ]);
    assert.equal((await observeCodexSubagentsFromDisk(f.configDir, archivedId))?.[0]?.status, 'running');

    const foreignId = 'synthetic-foreign-session-001';
    const foreignFile = rolloutFile(f.configDir, foreignId);
    writeRollout(foreignFile, [
      { timestamp: stamp(1), type: 'event_msg', payload: { type: 'collab_agent_spawn_begin', sender_thread_id: 'synthetic-other-session-001', call_id: 'call_foreign_001', receiver_thread_ids: [childId] } },
    ]);
    assert.deepEqual(await observeCodexSubagentsFromDisk(f.configDir, foreignId), []);
  } finally { f.close(); }
});

test('live store promotes pending calls, enforces sender scope, and merge favors newer live status', () => {
  const store = new CodexLiveSubagentStore();
  const pending = collab('collabAgentToolCall', 'spawnAgent', { receiverThreadIds: [], callId: 'call_promote_synthetic_001' });
  store.recordItem(parentId, pending, 'started', stamp(1));
  assert.equal(store.snapshot(parentId)[0]?.conversationId, undefined, 'call IDs stay pending until a child receiver appears');
  store.recordItem(parentId, collab('collabAgentToolCall', 'spawnAgent', { callId: 'call_promote_synthetic_001' }), 'completed', stamp(2));
  store.recordItem(parentId, collab('collabAgentToolCall', 'spawnAgent', { senderThreadId: 'synthetic-foreign-parent-001' }), 'started', stamp(3));
  const rows = store.snapshot(parentId);
  assert.equal(rows.length, 1);
  assert.equal(rows[0]?.conversationId, childId);
  assert.equal(rows[0]?.callId, 'call_promote_synthetic_001');
  const merged = mergeObservedCodexSubagents([{ callId: 'call_merge_001', status: 'running', role: 'Worker', updatedAt: stamp(1) }],
    [{ callId: 'call_merge_001', conversationId: childId, status: 'completed', updatedAt: stamp(2), role: 'Synthetic Worker' }]);
  assert.equal(merged.length, 1, 'promoting a pending disk callId onto a live conversationId never leaves a duplicate row');
  assert.equal(merged[0]?.status, 'completed');
  assert.equal(merged[0]?.role, 'Synthetic Worker');
  assert.equal(merged[0]?.conversationId, childId);
  assert.deepEqual(Object.keys(merged[0]!).sort(), ['callId', 'conversationId', 'role', 'status', 'updatedAt'].sort());
});

test('live Codex observer bounds both session and per-session row caches', () => {
  const store = new CodexLiveSubagentStore();
  for (let index = 0; index < 129; index++) {
    const sessionId = `synthetic-session-${String(index).padStart(3, '0')}`;
    store.recordItem(sessionId, { type: 'collab_tool_call', tool: 'spawn_agent', call_id: `call_session_${index}`,
      receiver_thread_ids: [`synthetic-child-${String(index).padStart(3, '0')}`] }, 'started');
  }
  assert.deepEqual(store.snapshot('synthetic-session-000'), []);
  assert.equal(store.snapshot('synthetic-session-128').length, 1);
  for (let index = 0; index < 130; index++) {
    store.recordItem('synthetic-row-session-001', { type: 'collab_tool_call', tool: 'spawn_agent',
      call_id: `call_row_${String(index).padStart(3, '0')}`,
      receiver_thread_ids: [`synthetic-child-row-${String(index).padStart(3, '0')}`] }, 'started');
  }
  assert.equal(store.snapshot('synthetic-row-session-001').length, 128);
});

test('Codex history projection retains spawn metadata through compaction but excludes wait and close calls', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'codex-history-synthetic-'));
  const store = new Store(dir);
  try {
    store.createThread({ id: 'synthetic-history-thread-001', agent: 'codex', cwd: dir, title: 'Synthetic history',
      agentSessionId: parentId, permissionMode: 'default', model: null, effort: null });
    const threadId = 'synthetic-history-thread-001';
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'turn.started', { text: 'Synthetic question' });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'tool.start', { id: 'call_history_spawn_001', tool: 'spawn_agent', status: 'in_progress',
      input: { Role: 'Synthetic Worker', Prompt: 'SYNTHETIC_PROMPT_SECRET', workspace: '/synthetic/private/path' } });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'tool.end', { id: 'call_history_spawn_001', tool: 'spawn_agent', status: 'completed',
      output: { agentId: childId, message: 'SYNTHETIC_MESSAGE_SECRET', uri: 'file:///synthetic/private' } });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'tool.start', { id: 'call_history_wait_001', tool: 'wait', status: 'in_progress' });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'tool.end', { id: 'call_history_wait_001', tool: 'wait', status: 'completed' });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'tool.start', { id: 'call_history_close_001', tool: 'close_agent', status: 'in_progress' });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'tool.end', { id: 'call_history_close_001', tool: 'close_agent', status: 'completed' });
    store.appendEvent(threadId, 'synthetic-history-turn-001', 'turn.done', {});
    const page = await store.history.page(threadId);
    const work = page.events.find(event => event.type === 'history.work');
    assert.ok(work);
    const calls = work.data.subagents as Array<Record<string, unknown>>;
    assert.equal(calls.length, 1);
    assert.equal(calls[0]?.conversationId, childId);
    assert.equal(calls[0]?.role, 'Synthetic Worker');
    assert.doesNotMatch(JSON.stringify(page), /SYNTHETIC_.*SECRET|synthetic\/private|file:\/\//);
  } finally { store.close(); rmSync(dir, { recursive: true, force: true }); }
});

test('a growing Codex rollout reads only new complete records and retains pending calls', async t => {
  const f = fixture();
  t.after(() => { clearCodexSubagentObserverCache(); f.close(); });
  clearCodexSubagentObserverCache();
  const path = rolloutFile(f.configDir);
  const session = { type: 'session_meta', payload: { id: parentId } };
  const pending = { timestamp: stamp(1), type: 'response_item', payload: {
    type: 'function_call', name: 'functions.spawn_agent', call_id: 'call_fixture_pending',
    arguments: JSON.stringify({ nickname: 'Analyst', task: 'SYNTHETIC_PROMPT_SECRET' }),
  } };
  writeRollout(path, [session, { type: 'padding', value: 'x'.repeat(120_000) }, pending]);
  const read = () => observeCodexSubagentsFromDisk(f.configDir, parentId);
  await read();
  const before = codexSubagentObserverCacheStats();
  const output = JSON.stringify({ timestamp: stamp(2), type: 'response_item', payload: {
    type: 'function_call_output', call_id: 'call_fixture_pending', output: JSON.stringify({ agent_id: childId }),
  } }) + '\n';
  appendFileSync(path, output);
  const [one, two] = await Promise.all([read(), read()]);
  assert.equal(codexSubagentObserverCacheStats().bytes - before.bytes, Buffer.byteLength(output));
  assert.deepEqual(one, two);
  assert.equal(one?.find(row => row.conversationId === childId)?.role, 'Analyst');
  assert.doesNotMatch(JSON.stringify(one), /SYNTHETIC_PROMPT_SECRET/);
  const end = JSON.stringify({ timestamp: stamp(3), type: 'event_msg', payload: {
    type: 'agent_message', message: `<subagent_notification>{"agent_id":"${childId}","status":"completed"}</subagent_notification>`,
  } });
  appendFileSync(path, end.slice(0, 25));
  await read();
  appendFileSync(path, end.slice(25) + '\n');
  const completed = await read();
  assert.equal(completed?.find(row => row.conversationId === childId)?.status, 'completed');
  clearCodexSubagentObserverCache();
  assert.deepEqual(await read(), completed);
  // Truncate and regrow on the same inode. The previous child must not survive.
  writeRollout(path, [session, { type: 'padding', value: 'y'.repeat(150_000) }]);
  assert.deepEqual(await read(), []);
  writeRollout(path, [session]);
  assert.deepEqual(await read(), []);
  writeRollout(path, [{ type: 'session_meta', payload: { id: childId } }, pending]);
  assert.equal(await read(), null);
});

test('a rollout changed during a poll cannot confirm no children; the next stable scan recovers', async t => {
  const f = fixture();
  const dir = join(f.root, 'data');
  mkdirSync(dir);
  const store = new Store(dir);
  const adapter = new CodexAppServerAdapter(['never-launched'], { CODEX_HOME: f.configDir });
  const manager = new ThreadManager(store, new Map([['codex', adapter]]),
    new Workdirs([f.workdir], join(dir, 'workdirs.json'), join(dir, 'scratch')), new AttachmentStore(dir));
  t.after(async () => { await manager.shutdown(); store.close(); clearCodexSubagentObserverCache(); f.close(); });
  store.createThread({ id: 'owner', agent: 'codex', cwd: f.workdir, title: 'Owner', permissionMode: 'full_access', model: null, effort: null });
  store.updateThread('owner', { agentSessionId: parentId });
  const path = rolloutFile(f.configDir);
  const stable = [{ type: 'session_meta', payload: { id: parentId } },
    { type: 'response_item', payload: { ...collab('collab_tool_call'), phase: 'started' } }];
  for (const replace of [true, false]) {
    clearCodexSubagentObserverCache();
    writeRollout(path, [...stable, ...Array(48).fill({ type: 'padding', value: 'y'.repeat(32_768) })]);
    const reading = manager.listThreadSubagents(['owner']);
    const until = Date.now() + 2000;
    while (!codexSubagentObserverCacheStats().parses && Date.now() < until) {
      await new Promise<void>(resolve => setImmediate(resolve));
    }
    assert.equal(codexSubagentObserverCacheStats().parses, 1);
    if (replace) {
      writeRollout(path + '.new', stable);
      renameSync(path + '.new', path);
    } else writeRollout(path, stable);
    const incomplete = await reading;
    assert.deepEqual(incomplete.observedThreadIds, []);
    assert.deepEqual((incomplete.byThread.owner ?? []).map(row => row.conversationId), replace ? [] : [childId2]);
    const next = await manager.listThreadSubagents(['owner']);
    assert.deepEqual(next.observedThreadIds, ['owner']);
    assert.equal(next.byThread.owner.find(row => row.conversationId === childId)?.status, 'running');
    // The second pass also has a live child. Its presence proves nothing
    // about a different child visible only in the invalidated rollout.
    if (replace) adapter['liveSubagents'].recordItem(parentId, collab('collab_tool_call', 'spawnAgent', {
      callId: 'call_live_synthetic_new', receiverThreadIds: [childId2],
    }), 'completed');
  }
});

test('pending spawn observations keep a bounded window across appends', async t => {
  const f = fixture();
  clearCodexSubagentObserverCache();
  t.after(() => { clearCodexSubagentObserverCache(); f.close(); });
  const path = rolloutFile(f.configDir);
  const pending = (i: number) => ({ type: 'response_item', payload: {
    type: 'function_call', name: 'functions.spawn_agent', call_id: 'call_fixture_' + i, arguments: '{}',
  } });
  writeRollout(path, Array.from({ length: 2048 }, (_, i) => pending(i)));
  assert.equal((await observeCodexSubagentsFromDisk(f.configDir, parentId))?.length, 2048);
  appendFileSync(path, JSON.stringify(pending(2048)) + '\n');
  const rows = await observeCodexSubagentsFromDisk(f.configDir, parentId);
  assert.equal(rows?.length, 2048);
  assert.ok(rows.some(row => row.callId === 'call_fixture_2048'));
  assert.ok(!rows.some(row => row.callId === 'call_fixture_0'));
});

test('slow observations share a scan across reordered batches without inventing completion', async t => {
  const f = fixture();
  const dir = join(f.root, 'data');
  mkdirSync(dir);
  const store = new Store(dir);
  const adapter = new CodexAppServerAdapter(['never-launched'], { CODEX_HOME: f.configDir });
  const manager = new ThreadManager(store, new Map([['codex', adapter]]),
    new Workdirs([f.workdir], join(dir, 'workdirs.json'), join(dir, 'scratch')), new AttachmentStore(dir));
  t.after(async () => { await manager.shutdown(); store.close(); f.close(); });
  for (const id of ['slow', 'empty', 'error', 'rebound', 'archived']) {
    store.createThread({ id, agent: 'codex', cwd: f.workdir, title: id, permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(id, { agentSessionId: 'session-' + id });
  }
  let finish!: () => void;
  const gate = new Promise<void>(resolve => { finish = resolve; });
  let slowReads = 0;
  adapter.observeSubagents = async sid => {
    if (sid === 'session-error') throw new Error('unavailable');
    if (sid === 'session-empty') return { rows: [], complete: true };
    if (sid === 'session-slow') slowReads++;
    if (sid !== 'replacement') await gate;
    return { rows: [{ callId: sid, status: 'running' }], complete: true };
  };
  const first = manager.listThreadSubagents(['slow', 'empty', 'error', 'rebound', 'archived']);
  const second = manager.listThreadSubagents(['empty', 'slow']);
  store.updateThread('rebound', { agentSessionId: 'replacement' });
  store.updateThread('archived', { archivedAt: stamp(5) });
  const partial = { byThread: { empty: [] }, observedThreadIds: ['empty'] };
  assert.deepEqual(await first, partial);
  assert.deepEqual(await second, partial);
  assert.equal(slowReads, 1);
  finish();
  await new Promise<void>(resolve => setImmediate(resolve));
  const observed = await manager.listThreadSubagents(['rebound', 'archived', 'slow']);
  assert.deepEqual(observed.observedThreadIds, ['rebound', 'slow']);
  assert.equal(observed.byThread.rebound[0]?.callId, 'replacement');
  assert.equal(observed.byThread.slow[0]?.callId, 'session-slow');
  assert.equal(slowReads, 1);
  await manager.listThreadSubagents(['slow']);
  assert.equal(slowReads, 2);
});

test('Codex subagent HTTP endpoints accept hub and read-link tokens and exclude archived threads', async t => {
  const f = fixture();
  const dataDir = join(f.root, 'daemon-data');
  mkdirSync(dataDir, { recursive: true });
  const threadId = 'synthetic-codex-thread-001';
  const archivedThreadId = 'synthetic-codex-archived-001';
  const token = 'synthetic-codex-hub-token-001';
  const rollout = rolloutFile(f.configDir, parentId);
  writeRollout(rollout, [
    { type: 'session_meta', payload: { id: parentId } },
    { timestamp: stamp(1), type: 'response_item', payload: { type: 'collab_tool_call', phase: 'completed', ...collab('collab_tool_call') } },
  ]);
  const store = new Store(dataDir);
  const adapter = new CodexAppServerAdapter(['never-launch-synthetic-codex'], { CODEX_HOME: f.configDir });
  const manager = new ThreadManager(store, new Map([['codex', adapter]]),
    new Workdirs([f.workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch')), new AttachmentStore(dataDir));
  const linkTokens = new LinkTokens(dataDir);
  let server: Server | undefined;
  try {
    store.createThread({ id: threadId, agent: 'codex', cwd: f.workdir, title: 'Synthetic Codex', permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(threadId, { agentSessionId: parentId });
    store.createThread({ id: archivedThreadId, agent: 'codex', cwd: f.workdir, title: 'Synthetic archived', permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(archivedThreadId, { agentSessionId: parentId, archivedAt: stamp(20) });
    const link = await linkTokens.issue(7, 'read');
    server = createHttpServer({ manager, linkTokens, token, webDir: null, version: 'test' });
    const get = (path: string, bearer: string) => new Promise<{ status: number; json: () => any }>(resolve => {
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
      for (const path of ['/api/threads/subagents', `/api/threads/subagents?ids=${threadId},${archivedThreadId}`]) {
        const response = await get(path, bearer);
        assert.equal(response.status, 200);
        assert.deepEqual(response.json().observedThreadIds, [threadId]);
        const row = response.json().byThread[threadId][0];
        assert.equal(row.conversationId, childId);
        assert.doesNotMatch(JSON.stringify(response.json()), /SYNTHETIC_.*SECRET|synthetic\/private|file:\/\//);
      }
      const direct = await get(`/api/threads/${threadId}/subagents`, bearer);
      assert.equal(direct.status, 200);
      assert.equal(direct.json().subagents[0].status, 'running');
    }

    // Populate child rollout on disk and verify read-only subagent history readback without spawning app-server.
    const childRollout = rolloutFile(f.configDir, childId);
    writeRollout(childRollout, [
      { type: 'session_meta', payload: { id: childId } },
      { timestamp: stamp(2), type: 'event_msg', payload: { type: 'user_message', message: 'Audit PR exact head and verify boundaries' } },
      { timestamp: stamp(3), type: 'event_msg', payload: { type: 'agent_reasoning', text: 'Inspecting changed files.' } },
      { timestamp: stamp(4), type: 'response_item', payload: { type: 'function_call', call_id: 'call_cmd_1', name: 'exec_command', arguments: JSON.stringify({ cmd: 'npm test' }) } },
      { timestamp: stamp(5), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_cmd_1', output: 'PASS' } },
      { timestamp: stamp(6), type: 'event_msg', payload: { type: 'agent_message', message: 'All boundary checks passed.' } },
    ]);
    for (const bearer of [token, link.token]) {
      const historyRes = await get(`/api/threads/${threadId}/subagents/history?conversationId=${childId}`, bearer);
      assert.equal(historyRes.status, 200);
      const body = historyRes.json();
      assert.equal(body.threadId, threadId);
      assert.equal(body.subagent.conversationId, childId);
      assert.equal(body.subagent.status, 'running');
      assert.equal(body.events[0]?.type, 'turn.started');
      assert.equal(body.events[0]?.data.text, 'Audit PR exact head and verify boundaries');
      assert.ok(body.events.some((ev: any) => ev.type === 'reasoning.delta' && ev.data.text === 'Inspecting changed files.'));
      assert.ok(body.events.some((ev: any) => ev.type === 'tool.start' && ev.data.title === 'npm test'));
      assert.ok(body.events.some((ev: any) => ev.type === 'tool.end' && ev.data.output === 'PASS'));
      assert.ok(body.events.some((ev: any) => ev.type === 'message.delta' && ev.data.text === 'All boundary checks passed.'));
    }

    // Foreign rollout on disk must not be readable through a parent thread that never spawned it.
    writeRollout(rolloutFile(f.configDir, childId2), [
      { type: 'session_meta', payload: { id: childId2 } },
      { timestamp: stamp(2), type: 'event_msg', payload: { type: 'user_message', message: 'FOREIGN_CHILD_SECRET' } },
    ]);
    const foreignRes = await get(`/api/threads/${threadId}/subagents/history?conversationId=${childId2}`, token);
    assert.equal(foreignRes.status, 404);
    assert.doesNotMatch(JSON.stringify(foreignRes.json()), /FOREIGN_CHILD_SECRET/);

    // Missing on-disk child rollout returns structured transcript_not_found without spawning app-server.
    rmSync(childRollout, { force: true });
    const missingHistory = await adapter.readSubagentHistory(childId, f.workdir);
    assert.deepEqual(missingHistory, { events: [], truncated: false, unavailable: 'transcript_not_found' });
  } finally {
    if (server?.listening) await new Promise<void>(resolve => server!.close(() => resolve()));
    await manager.shutdown();
    await linkTokens.flush();
    store.close();
    f.close();
  }
});

test('readCodexSubagentHistory parses rollout JSONL into StoredEvent[] and enforces ownership on HTTP endpoint', async () => {
  const f = fixture();
  const dataDir = join(f.root, 'daemon-data');
  mkdirSync(dataDir, { recursive: true });
  const threadId = 'thread-codex-history-001';
  const token = 'synthetic-codex-history-token-0123';
  let server: Server | undefined;
  const store = new Store(dataDir);
  const adapter = new CodexAppServerAdapter(['codex'], { CODEX_HOME: f.configDir });
  const manager = new ThreadManager(
    store,
    new Map([['codex', adapter]]),
    new Workdirs([f.workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch')),
    new AttachmentStore(dataDir),
  );
  try {
    // Missing rollout returns structured empty result.
    assert.deepEqual(
      await readCodexSubagentHistory(f.configDir, childId),
      { events: [], truncated: false, unavailable: 'transcript_not_found' },
    );

    // Parent rollout spawns childId.
    writeRollout(rolloutFile(f.configDir, parentId), [
      { timestamp: stamp(0), type: 'session_meta', payload: { id: parentId } },
      { timestamp: stamp(1), type: 'response_item', payload: { type: 'collab_tool_call', tool: 'spawn_agent', call_id: 'call_codex_hist_1', sender_thread_id: parentId, receiver_thread_ids: [childId], role: 'Codex Worker', phase: 'completed', status: 'completed' } },
    ]);

    // Child rollout has user message, reasoning, tool call/output, assistant message (duplicated in event_msg + response_item), and task_complete.
    writeRollout(rolloutFile(f.configDir, childId), [
      { timestamp: stamp(2), type: 'session_meta', payload: { id: childId } },
      { timestamp: stamp(3), type: 'event_msg', payload: { type: 'user_message', message: 'Check Codex tests' } },
      { timestamp: stamp(4), type: 'event_msg', payload: { type: 'agent_reasoning', text: 'Running unit tests.' } },
      { timestamp: stamp(5), type: 'response_item', payload: { type: 'function_call', call_id: 'call_cmd_1', name: 'shell_command', arguments: '{"command":"npm test"}' } },
      { timestamp: stamp(6), type: 'response_item', payload: { type: 'function_call_output', call_id: 'call_cmd_1', output: 'all tests passed' } },
      { timestamp: stamp(7), type: 'event_msg', payload: { type: 'agent_message', message: 'Tests pass.' } },
      { timestamp: stamp(8), type: 'response_item', payload: { type: 'message', role: 'assistant', content: [{ type: 'output_text', text: 'Tests pass.' }] } },
      { timestamp: stamp(9), type: 'event_msg', payload: { type: 'task_complete' } },
    ]);

    const parsed = await readCodexSubagentHistory(f.configDir, childId, { threadId });
    assert.equal(parsed.truncated, false);
    assert.deepEqual(
      parsed.events.map(e => e.type),
      ['turn.started', 'reasoning.delta', 'tool.start', 'tool.end', 'message.delta', 'turn.done'],
    );
    assert.equal(parsed.events[0]!.data.text, 'Check Codex tests');
    assert.equal(parsed.events[2]!.data.kind, 'execute');
    assert.equal(parsed.events[3]!.data.output, 'all tests passed');
    assert.equal(parsed.events[4]!.data.text, 'Tests pass.');

    store.createThread({ id: threadId, agent: 'codex', cwd: f.workdir, title: 'Codex Parent', permissionMode: 'full_access', model: null, effort: null });
    store.updateThread(threadId, { agentSessionId: parentId });
    server = createHttpServer({ manager, token, webDir: null, version: 'test' });
    const get = (path: string) => new Promise<{ status: number; json: () => any }>(resolve => {
      let status = 0;
      const req = { url: path, method: 'GET', headers: { authorization: `Bearer ${token}` } } as unknown as IncomingMessage;
      const res = {
        req,
        writeHead(code: number) { status = code; return this; },
        end(body?: Buffer | string) { resolve({ status, json: () => JSON.parse(String(body ?? '{}')) }); return this; },
      } as unknown as ServerResponse;
      server!.emit('request', req, res);
    });

    const ok = await get(`/api/threads/${threadId}/subagents/${childId}/history`);
    assert.equal(ok.status, 200);
    assert.equal(ok.json().events.length, 6);

    const notOwned = await get(`/api/threads/${threadId}/subagents/${childId2}/history`);
    assert.equal(notOwned.status, 404);

    // EACCES unreadable child rollout (while parent rollout remains readable):
    // HTTP returns 200 with unavailable='transcript_unreadable', isolated Node subprocess does not crash,
    // and restoring read permission lets subsequent retries succeed on the same session.
    if (typeof process.getuid !== 'function' || process.getuid() !== 0) {
      const childRolloutPath = rolloutFile(f.configDir, childId);
      chmodSync(childRolloutPath, 0o000);
      try {
        const unreadableRes = await get(`/api/threads/${threadId}/subagents/${childId}/history`);
        assert.equal(unreadableRes.status, 200);
        assert.deepEqual(unreadableRes.json().events, []);
        assert.equal(unreadableRes.json().unavailable, 'transcript_unreadable');

        const adapterUrl = new URL('../src/adapters/codex-subagents.ts', import.meta.url).href;
        const sub = spawnSync(
          process.execPath,
          [
            '--import',
            'tsx',
            '--input-type=module',
            '-e',
            `import { readCodexSubagentHistory } from ${JSON.stringify(adapterUrl)};` +
              `const res = await readCodexSubagentHistory(${JSON.stringify(f.configDir)}, ${JSON.stringify(childId)});` +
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
        chmodSync(childRolloutPath, 0o600);
      }
      const recovered = await get(`/api/threads/${threadId}/subagents/${childId}/history`);
      assert.equal(recovered.status, 200);
      assert.equal(recovered.json().unavailable, undefined);
      assert.equal(recovered.json().events.length, 6);
    }
  } finally {
    if (server?.listening) await new Promise<void>(resolve => server!.close(() => resolve()));
    await manager.shutdown();
    store.close();
    f.close();
  }
});

test('Codex rollout observer and history reader decode .jsonl.zst archives, cache them, handle clean absence, and fail closed on corrupt .zst', async () => {
  const f = fixture();
  clearCodexSubagentObserverCache();
  try {
    const dayDir = join(f.configDir, 'sessions', '2026', '12', '16');
    mkdirSync(dayDir, { recursive: true });
    const zstParentId = 'synthetic-zst-parent-001';
    const zstChildId = 'synthetic-zst-child-001';
    const parentLines = [
      { type: 'session_meta', payload: { id: zstParentId, cwd: f.workdir } },
      {
        timestamp: stamp(1),
        type: 'response_item',
        payload: {
          type: 'collab_tool_call',
          tool: 'spawn_agent',
          call_id: 'call_zst_001',
          sender_thread_id: zstParentId,
          receiver_thread_ids: [zstChildId],
          role: 'Compressed Worker',
          agent_type: 'explorer',
          phase: 'completed',
        },
      },
      {
        timestamp: stamp(2),
        type: 'event_msg',
        payload: {
          type: 'agent_message',
          message: `<subagent_notification>{"agent_id":"${zstChildId}","status":"completed"}</subagent_notification>`,
        },
      },
    ].map(r => JSON.stringify(r)).join('\n') + '\n';
    writeFileSync(join(dayDir, `rollout-2026-12-16T14-47-28-${zstParentId}.jsonl.zst`), zstdCompressSync(Buffer.from(parentLines, 'utf8')));

    const childLines = [
      { timestamp: stamp(1), type: 'session_meta', payload: { id: zstChildId, cwd: f.workdir } },
      { timestamp: stamp(2), type: 'event_msg', payload: { type: 'user_message', message: 'Check compressed history' } },
      { timestamp: stamp(3), type: 'event_msg', payload: { type: 'agent_message', message: 'Compressed zst rollout decoded cleanly.' } },
      { timestamp: stamp(4), type: 'event_msg', payload: { type: 'task_complete' } },
    ].map(r => JSON.stringify(r)).join('\n') + '\n';
    writeFileSync(join(dayDir, `rollout-2026-12-16T14-47-29-${zstChildId}.jsonl.zst`), zstdCompressSync(Buffer.from(childLines, 'utf8')));

    const adapter = new CodexAppServerAdapter(['never-launched'], { CODEX_HOME: f.configDir });
    const first = await adapter.observeSubagents(zstParentId, f.workdir);
    assert.equal(first.complete, true);
    assert.equal(first.rows.length, 1);
    assert.equal(first.rows[0]?.conversationId, zstChildId);
    assert.equal(first.rows[0]?.role, 'Compressed Worker');
    assert.equal(first.rows[0]?.status, 'completed');

    // Second observation hits rolloutCache without re-decompressing.
    const parsesBefore = codexSubagentObserverCacheStats().parses;
    const second = await adapter.observeSubagents(zstParentId, f.workdir);
    assert.deepEqual(second, first);
    assert.equal(codexSubagentObserverCacheStats().parses, parsesBefore);

    // Compressed child rollout history decodes cleanly via adapter.
    const history = await adapter.readSubagentHistory(zstChildId, f.workdir, { parentSessionId: zstParentId });
    assert.equal(history.unavailable, undefined);
    assert.ok(history.events.some(ev => String((ev.data as { text?: string }).text ?? '').includes('Compressed zst rollout decoded cleanly.')));

    // Cleanly absent rollout (e.g. pruned old session) completes cleanly with empty disk rows.
    const pruned = await adapter.observeSubagents('synthetic-pruned-session-001', f.workdir);
    assert.deepEqual(pruned, { rows: [], complete: true });

    // Corrupt and 0-byte .jsonl.zst files fail closed (complete: false / transcript_unreadable).
    const corruptId = 'synthetic-corrupt-zst-001';
    writeFileSync(join(dayDir, `rollout-2026-12-16T14-47-30-${corruptId}.jsonl.zst`), Buffer.from('not-valid-zstd-frame'));
    assert.equal(await observeCodexSubagentsFromDisk(f.configDir, corruptId), null);
    assert.equal((await adapter.observeSubagents(corruptId, f.workdir)).complete, false);
    assert.equal((await readCodexSubagentHistory(f.configDir, corruptId)).unavailable, 'transcript_unreadable');

    const emptyZstId = 'synthetic-empty-zst-001';
    writeFileSync(join(dayDir, `rollout-2026-12-16T14-47-31-${emptyZstId}.jsonl.zst`), Buffer.alloc(0));
    assert.equal(await observeCodexSubagentsFromDisk(f.configDir, emptyZstId), null);
    assert.equal((await adapter.observeSubagents(emptyZstId, f.workdir)).complete, false);
  } finally {
    clearCodexSubagentObserverCache();
    f.close();
  }
});
