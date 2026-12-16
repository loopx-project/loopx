import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  InlineDispatchError,
  canDispatchInline,
  dispatchInlineTask,
  explicitCoreSessionId,
  selectInlineDispatchTarget,
  type InlineDispatchBinding,
} from '../src/loopx/inline-dispatch.js';
import type { OriginalConversation } from '../src/loopx/original-conversations.js';

function conversation(sessionId: string, instance: string | null = 'instance-1'): OriginalConversation {
  return {
    sessionId,
    goalId: 'goal-1',
    agentId: 'member-1',
    instance,
    updatedAt: null,
  };
}

function binding(overrides: Partial<InlineDispatchBinding> = {}): InlineDispatchBinding {
  return {
    goalId: 'goal-1',
    managedAgentId: 'member-1',
    goalInstanceId: 'instance-1',
    permission: 'workspace',
    ...overrides,
  };
}

function assertCode(code: string) {
  return (error: unknown) => error instanceof InlineDispatchError && error.code === code;
}

test('inline dispatch requires a writable Goal member binding', () => {
  assert.equal(canDispatchInline(binding()), true);
  assert.equal(canDispatchInline(binding({ permission: 'read_only' })), false);
  assert.equal(canDispatchInline(binding({ managedAgentId: null })), false);
  assert.equal(canDispatchInline(null), false);
});

test('an explicit completed handoff wins over the launch session pointer', () => {
  assert.equal(explicitCoreSessionId(binding({
    handoff: { phase: 'completed', sessionId: 'handoff-session' },
    managedLaunch: { sessionId: 'launch-session' },
  })), 'handoff-session');
  assert.equal(explicitCoreSessionId(binding({ managedLaunch: { sessionId: 'launch-session' } })), 'launch-session');
  assert.equal(explicitCoreSessionId(binding({ handoff: { phase: 'running', sessionId: 'old-session' } })), null);
});

test('a unique live member Session can be used without a local session pointer', () => {
  const selected = selectInlineDispatchTarget([conversation('only')], 'instance-1', binding());
  assert.equal(selected.sessionId, 'only');
});

test('an explicit pointer selects its Session among several member conversations', () => {
  const selected = selectInlineDispatchTarget(
    [conversation('one'), conversation('two')],
    'instance-1',
    binding({ managedLaunch: { sessionId: 'two' } }),
  );
  assert.equal(selected.sessionId, 'two');
});

test('missing and ambiguous Session identities fail closed', () => {
  assert.throws(() => selectInlineDispatchTarget([], 'instance-1', binding()), assertCode('no_session'));
  assert.throws(
    () => selectInlineDispatchTarget([conversation('one'), conversation('two')], 'instance-1', binding()),
    assertCode('ambiguous_session'),
  );
  assert.throws(
    () => selectInlineDispatchTarget([conversation('one')], 'instance-1', binding({ managedLaunch: { sessionId: 'missing' } })),
    assertCode('no_session'),
  );
});

test('a changed Goal instance is rejected even when a Session row exists', () => {
  assert.throws(
    () => selectInlineDispatchTarget([conversation('one', 'instance-2')], 'instance-2', binding()),
    assertCode('instance_changed'),
  );
});

test('overlong task text is rejected before any Core request', async () => {
  await assert.rejects(
    dispatchInlineTask({ token: undefined, binding: binding(), text: '任'.repeat(401), signal: new AbortController().signal }),
    assertCode('text_too_long'),
  );
});

test('one dispatch creates and assigns a Todo, then submits its managed task turn', async t => {
  const store = new Map<string, string>();
  const previousStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => { store.set(key, value); },
      removeItem: (key: string) => { store.delete(key); },
    },
  });
  t.after(() => {
    if (previousStorage) Object.defineProperty(globalThis, 'sessionStorage', previousStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  const row = {
    session_id: 'core-1', goal_id: 'goal-1', managed_agent_id: 'member-1', goal_instance_id: 'instance-1',
    channel_id: 'agent.member-1', session_mode: 'managed_runtime', status: 'idle',
    agent_id: 'pi', executor_endpoint_id: 'pi', updated_at: '2026-12-16T10:00:00Z',
  };
  const calls: Array<{ url: string; method: string; body?: Record<string, unknown> }> = [];
  t.mock.method(globalThis, 'fetch', async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : undefined;
    calls.push({ url, method, body });
    if (url.includes('/api/chat/sessions?')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'goal-1',
        managed_agent_id: 'member-1', goal_instance_id: 'instance-1', sessions: [row] });
    }
    if (url.endsWith('/api/chat/todo/dry-run')) {
      return Response.json({ ok: true, dry_run: true, preview_id: 'preview-1' });
    }
    if (url.endsWith('/api/chat/todo/apply')) {
      return Response.json({ ok: true, applied: true, todo: {
        todo_id: 'todo-1', text: body?.text, goal_id: 'goal-1', status: 'open', role: 'agent', claimed_by: 'member-1',
      } });
    }
    if (url.endsWith('/api/chat/sessions/core-1') && method === 'GET') {
      return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: row, messages: [] });
    }
    if (url.includes('/native-turn') && method === 'GET') {
      return Response.json({ ok: true, session_id: 'core-1', managed_agent_id: 'member-1', registered_agents: ['member-1'],
        available: true, turn: null });
    }
    if (url.includes('/native-turn') && method === 'POST') {
      return Response.json({ ok: true, session_id: 'core-1', created: true, turn: {
        session_id: 'core-1', turn_id: 'turn-1', status: 'queued', origin: 'native_loopx', loopx_execution: true,
        client_turn_id: `managed.${body?.operation_id}`,
        loopx_request: { actor: { goal_id: 'goal-1', session_id: 'core-1', agent_id: 'member-1', goal_instance_id: 'instance-1' },
          operation: 'native_turn', todo_id: body?.todo_id },
      } });
    }
    return new Response(`unexpected request ${method} ${url}`, { status: 500 });
  });

  const result = await dispatchInlineTask({ token: undefined, binding: binding(), text: '补齐截图', signal: new AbortController().signal });
  const { target, ...receipt } = result;
  assert.deepEqual(receipt, { todoId: 'todo-1', turnId: 'turn-1', status: 'queued' });
  assert.equal(target.goalId, 'goal-1', 'the receipt can open the conversation the task went to');
  assert.equal(target.agentId, 'member-1');
  assert.equal(target.sessionId, 'core-1');
  const apply = calls.find(call => call.url.endsWith('/api/chat/todo/apply'));
  assert.equal(apply?.body?.claimed_by, 'member-1');
  const turn = calls.find(call => call.url.includes('/native-turn') && call.method === 'POST');
  assert.equal(turn?.body?.todo_id, 'todo-1');
  assert.equal(typeof turn?.body?.operation_id, 'string');
  assert.equal([...store.keys()].length, 0, 'the acknowledged operation is cleared');
});
