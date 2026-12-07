import assert from 'node:assert/strict';
import test from 'node:test';
import { OriginalTaskDeclined, originalConversations, originalHistory, readOriginalHistory, originalOarStatus, originalTaskTurn } from '../src/loopx/original-conversations.js';
import { parseLoopxStatus } from '../src/loopx/status.js';

const session = { session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer', agent_id: 'codex',
  goal_instance_id: 'lifetime', channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'active' };
const directory = { ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'goal',
  managed_agent_id: 'writer', goal_instance_id: 'lifetime', sessions: [{ ...session, session_id: 'first' }, session] };
const snapshot = { ok: true, schema_version: 'loopx_chat_store_v1', session,
  messages: [{ role: 'user', text: 'Only the selected history', message_id: 'm' }] };
const target = { goalId: 'goal', agentId: 'writer', instance: 'lifetime', sessionId: 'second', updatedAt: null };
const signal = new AbortController().signal;

test('original conversations use registered identities independent of host eligibility', () => {
  const row = { id: 'goal', zcode_goal_eligible_agent_ids: ['host'], coordination: { registered_agents: ['writer'] } };
  const goal = parseLoopxStatus({ run_history: { goals: [row] } }).goals[0]!;
  assert.deepEqual(goal.registeredAgents, ['writer']);
  assert.deepEqual(goal.agents, ['host']);
});

test('selecting a sibling verifies its registration and requests only its history', async t => {
  const reads: string[] = [];
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(init.method ?? 'GET', 'GET');
    reads.push(url);
    return Response.json(reads.length === 1 ? directory : snapshot);
  });
  assert.deepEqual((await originalHistory(target, undefined, signal)).map(row => row.text), ['Only the selected history']);
  assert.deepEqual(reads, ['/api/loopx/api/chat/sessions?goal_id=goal&managed_agent_id=writer', '/api/loopx/api/chat/sessions/second']);
});

test('a visible reader skips unchanged transcripts and revalidates the selected lifetime on every poll', async t => {
  const revised = { ...directory, sessions: [{ ...session, updated_at: 'rev2' }] };
  const replies = [revised, revised, snapshot, { ...directory, sessions: [] }];
  t.mock.method(globalThis, 'fetch', async () => Response.json(replies.shift()));
  assert.equal(await readOriginalHistory(target, undefined, signal, 'rev2'), null);
  const result = await readOriginalHistory(target, undefined, signal, 'rev1');
  assert.equal(result?.updatedAt, 'rev2');
  assert.equal(result?.messages[0]?.text, 'Only the selected history');
  await assert.rejects(readOriginalHistory(target, undefined, signal, 'rev2'));
  assert.equal(replies.length, 0);
});

test('a replaced registration or lifetime cannot open an earlier selection', async t => {
  const replacement = { ...directory, goal_instance_id: 'new', sessions: [{ ...session, goal_instance_id: 'new' }] };
  const read = t.mock.method(globalThis, 'fetch', async () => Response.json(replacement));
  await assert.rejects(originalHistory(target, undefined, signal));
  assert.equal(read.mock.callCount(), 1);
});

test('reject an old unscoped directory and a snapshot returned for the other sibling', async t => {
  const replies = [{ ok: true, sessions: [session] }, directory, { ...snapshot, session: { ...session, session_id: 'first' } }];
  t.mock.method(globalThis, 'fetch', async () => Response.json(replies.shift()));
  await assert.rejects(originalConversations('goal', 'writer', undefined, signal));
  await assert.rejects(originalHistory(target, undefined, signal));
});

const attempt = { todo: 'verify', operation: 'first-request' };
const accepted = { session_id: 'second', turn_id: 'native', client_turn_id: 'managed.first-request', status: 'running',
  origin: 'native_loopx', loopx_execution: true, loopx_request: { operation: 'native_turn', todo_id: 'verify',
    actor: { session_id: 'second', goal_id: 'goal', agent_id: 'writer', goal_instance_id: 'lifetime' } } };
const preview = { ok: true, available: true, session_id: 'second', registered_agents: ['writer'], managed_agent_id: 'writer' };

test('an accepted task is read back by operation without a second submission', async t => {
  const replies = [directory, snapshot, { ...preview, turn: accepted }];
  t.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
    assert.equal(init.method ?? 'GET', 'GET');
    return Response.json(replies.shift());
  });
  assert.deepEqual(await originalTaskTurn(target, undefined, signal, attempt, true),
    { turnId: 'native', status: 'running', validated: false });
  assert.equal(replies.length, 0);
});

test('a sibling task receipt cannot be displayed as the selected task', async t => {
  const replies = [directory, snapshot, { ...preview, turn: null },
    { ok: true, created: true, session_id: 'second', turn: { ...accepted, loopx_request: { ...accepted.loopx_request,
      actor: { ...accepted.loopx_request.actor, session_id: 'first' } } } }];
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      assert.equal(url, '/api/loopx/api/chat/sessions/second/native-turn');
      assert.deepEqual(JSON.parse(String(init.body)), { agent_id: 'writer', todo_id: 'verify', operation_id: 'first-request' });
    }
    return Response.json(replies.shift());
  });
  await assert.rejects(originalTaskTurn(target, undefined, signal, attempt, true), /identity mismatch/);
  assert.equal(replies.length, 0);
});

test('only the structured Core refusal distinguishes a rejected submission from an unknown outcome', async t => {
  const conflict = { ok: false, error_code: 'managed_turn_unavailable' };
  const replies = [Response.json(conflict, { status: 409 }), Response.json(conflict, { status: 502 }),
    Response.json({ ok: false, error: 'proxy conflict' }, { status: 409 })];
  let posts = 0;
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') return replies.shift();
    return Response.json(url.includes('/native-turn?') ? { ...preview, turn: null } : url.includes('?') ? directory : snapshot);
  });
  for (const expected of [true, false, false]) {
    await assert.rejects(originalTaskTurn(target, undefined, signal, attempt, true, () => { posts++; }),
      (error: unknown) => expected === (error instanceof OriginalTaskDeclined));
  }
  assert.equal(posts, 3);
});

test('reopening a declined attempt allows reselection only after scoped absence is confirmed', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversationTask } = await import('../src/components/OriginalConversationTask');
  const { t } = await import('../src/i18n');
  Object.assign(globalThis, { React });
  let record: string | null = JSON.stringify({ ...attempt, declined: true });
  const storage = { getItem: () => record, setItem: (_key: string, value: string) => { record = value; }, removeItem: () => { record = null; } };
  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: storage });
  ctx.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });
  let current: unknown = { ...preview, session_id: 'wrong-session', turn: null };
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.includes('/status.json')) return Response.json({ goal_filter: 'goal', attention_queue: { items: [] } });
    return Response.json(url.includes('/native-turn?') ? current : url.includes('?') ? directory : snapshot);
  });
  const ui = create(React.createElement(OriginalConversationTask, { target }));
  ctx.after(() => ui.unmount());
  const refresh = async () => act(async () => {
    ui.root.findByType('details').props.onToggle({ currentTarget: { open: true } });
    await new Promise(resolve => setImmediate(resolve));
  });
  const choices = () => ui.root.findAllByType('button').filter(b => b.children.includes(t('loopx.original.chooseTask')));
  await refresh();
  assert.equal(choices().length, 0);
  current = { ...preview, turn: accepted };
  await refresh();
  assert.equal(choices().length, 0);
  current = { ...preview, turn: null };
  assert.deepEqual(JSON.parse(record!), attempt);
  await refresh();
  assert.equal(choices().length, 0);
  record = JSON.stringify({ ...attempt, declined: true });
  await refresh();
  assert.equal(choices().length, 1);
  await act(async () => { choices()[0]!.props.onClick(); });
  assert.equal(record, null);
  assert.equal(ui.root.findAllByType('select').length, 1);
});

test('originalOarStatus reads bound Core session OAR telemetry and rejects sibling mismatches', async t => {
  const calls: string[] = [];
  const replies = [
    {
      ok: true,
      session_id: 'second',
      observation: { kind: 'running', phase: 'thinking', context_percent: 42.5, persistence_degraded: true },
    },
    { ok: true, session_id: 'second', observation: null },
    { ok: true, session_id: 'first', observation: { kind: 'idle', last_outcome: 'completed' } },
  ];
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(init.method ?? 'GET', 'GET');
    calls.push(url);
    return Response.json({ goal_id: target.goalId, managed_agent_id: target.agentId, goal_instance_id: target.instance, ...replies.shift() });
  });
  const live = await originalOarStatus(target, 'tok', signal);
  assert.deepEqual(live, {
    kind: 'running',
    phase: 'thinking',
    contextPercent: 42.5,
    persistenceDegraded: true,
  });
  assert.equal(await originalOarStatus(target, 'tok', signal), null);
  await assert.rejects(originalOarStatus(target, 'tok', signal), /identity mismatch/);
  assert.deepEqual(calls, [
    '/api/loopx/api/chat/sessions/second/oar-status',
    '/api/loopx/api/chat/sessions/second/oar-status',
    '/api/loopx/api/chat/sessions/second/oar-status',
  ]);
});

test('original OAR status refuses a removed, reassigned or unverified managed selection', async ctx => {
  const response = { ok: true, session_id: target.sessionId, goal_id: target.goalId, managed_agent_id: target.agentId,
    goal_instance_id: target.instance, observation: { kind: 'idle', model: 'old-agent-model' } };
  const replies = [{ ...response, goal_id: 'replacement' }, { ...response, managed_agent_id: 'peer' },
    { ...response, goal_instance_id: null }, { ...response, goal_instance_id: 'replacement' }, { ...response, goal_instance_id: undefined }];
  ctx.mock.method(globalThis, 'fetch', async () => Response.json(replies.shift()));
  while (replies.length) await assert.rejects(originalOarStatus(target, 'tok', signal), /identity mismatch/);
});
