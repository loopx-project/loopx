import assert from 'node:assert/strict';
import test from 'node:test';
import { originalConversations, originalHistory } from '../src/loopx/original-conversations.js';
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
