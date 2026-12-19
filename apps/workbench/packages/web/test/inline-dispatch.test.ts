import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { setLoopxHostId } from '../src/loopx/host-url.js';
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

test('a read-only binding is rejected before directory or Todo requests', async () => {
  const previousFetch = globalThis.fetch;
  let requests = 0;
  globalThis.fetch = (async () => { requests += 1; return new Response('unexpected'); }) as typeof fetch;
  try {
    await assert.rejects(dispatchInlineTask({
      token: undefined, binding: binding({ permission: 'read_only' }), text: '不得写入',
      signal: new AbortController().signal,
    }), assertCode('read_only'));
    assert.equal(requests, 0);
  } finally {
    globalThis.fetch = previousFetch;
  }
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

type Call = { url: string; method: string; body?: Record<string, unknown> };
type Reply = 'directory' | 'dryRun' | 'apply' | 'session' | 'nativeTurn' | 'nativePost';

/** Each write as `machine:endpoint`. A request without a host prefix went to the local daemon. */
function writes(calls: Call[]): string[] {
  return calls.filter(call => call.method === 'POST').map(call =>
    `${call.url.match(/^\/api\/hosts\/([^/]+)\//)?.[1] ?? 'local'}:${call.url.slice(call.url.lastIndexOf('/') + 1)}`);
}

/** A Core that answers a whole dispatch. A hook runs just before its named reply is returned. */
function fakeCore(t: TestContext, hooks: Partial<Record<Reply, () => void>> = {}) {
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
  const replies: Record<Reply, (body?: Record<string, unknown>) => Response> = {
    directory: () => Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'goal-1',
      managed_agent_id: 'member-1', goal_instance_id: 'instance-1', sessions: [row] }),
    dryRun: () => Response.json({ ok: true, dry_run: true, preview_id: 'preview-1' }),
    apply: body => Response.json({ ok: true, applied: true, todo: {
      todo_id: `todo-${nextTodoId++}`, text: body?.text, goal_id: 'goal-1', status: 'open', role: 'agent', claimed_by: 'member-1',
    } }),
    session: () => Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: row, messages: [] }),
    nativeTurn: () => Response.json({ ok: true, session_id: 'core-1', managed_agent_id: 'member-1',
      registered_agents: ['member-1'], available: true, turn: null }),
    nativePost: body => Response.json({ ok: true, session_id: 'core-1', created: true, turn: {
      session_id: 'core-1', turn_id: 'turn-1', status: 'queued', origin: 'native_loopx', loopx_execution: true,
      client_turn_id: `managed.${body?.operation_id}`,
      loopx_request: { actor: { goal_id: 'goal-1', session_id: 'core-1', agent_id: 'member-1', goal_instance_id: 'instance-1' },
        operation: 'native_turn', todo_id: body?.todo_id },
    } }),
  };
  const calls: Call[] = [];
  let nextTodoId = 1;
  t.mock.method(globalThis, 'fetch', async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : undefined;
    calls.push({ url, method, body });
    const reply: Reply | null = url.includes('/api/chat/sessions?') ? 'directory'
      : url.endsWith('/api/chat/todo/dry-run') ? 'dryRun'
      : url.endsWith('/api/chat/todo/apply') ? 'apply'
      : url.includes('/native-turn') ? (method === 'POST' ? 'nativePost' : 'nativeTurn')
      : url.includes('/api/chat/sessions/') && method === 'GET' ? 'session' : null;
    if (!reply) return new Response(`unexpected request ${method} ${url}`, { status: 500 });
    hooks[reply]?.();
    return replies[reply](body);
  });
  return { calls, store };
}

function dispatch(text = '补齐截图') {
  return dispatchInlineTask({ token: undefined, binding: binding(), text, signal: new AbortController().signal });
}

test('one dispatch creates and assigns a Todo, then submits its managed task turn', async t => {
  const { calls, store } = fakeCore(t);
  const result = await dispatch();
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

test('without a switch every request of one dispatch names the selected machine', async t => {
  setLoopxHostId('host-a');
  t.after(() => setLoopxHostId(null));
  const { calls } = fakeCore(t);
  const result = await dispatch();
  assert.equal(result.turnId, 'turn-1');
  assert.deepEqual(writes(calls), ['host-a:dry-run', 'host-a:apply', 'host-a:native-turn']);
  assert.ok(calls.length > 0 && calls.every(call => call.url.startsWith('/api/hosts/host-a/proxy/')));
});

// Every reply of one dispatch, in order, is a place to switch machines.
for (const [pending, sent, kept] of [
  ['directory', [], 0],
  ['dryRun', ['host-a:dry-run'], 0],
  ['apply', ['host-a:dry-run', 'host-a:apply'], 1],
  ['session', ['host-a:dry-run', 'host-a:apply'], 1],
  ['nativeTurn', ['host-a:dry-run', 'host-a:apply'], 1],
  ['nativePost', ['host-a:dry-run', 'host-a:apply', 'host-a:native-turn'], 1],
] as const) {
  test(`a machine switch while the ${pending} reply is pending cancels the rest of the dispatch`, async t => {
    setLoopxHostId('host-a');
    t.after(() => setLoopxHostId(null));
    const { calls, store } = fakeCore(t, { [pending]: () => setLoopxHostId('host-b') });
    await assert.rejects(dispatch(), assertCode('host_changed'));
    assert.deepEqual(writes(calls), sent, 'no write follows the switch');
    assert.equal(calls.filter(call => call.url.includes('/api/hosts/host-b/')).length, 0, 'the other machine is never asked');
    assert.equal(store.size, kept, 'only a Todo that was created keeps a retry record');
  });
}

test('unavailable browser storage still cannot duplicate a Todo on same-page retry', async t => {
  const text = `storage-down-${Date.now()}`;
  let failFirstPost = true;
  const { calls } = fakeCore(t, { nativePost: () => {
    if (failFirstPost) { failFirstPost = false; throw new Error('network response lost'); }
  } });
  globalThis.sessionStorage.getItem = () => { throw new Error('storage blocked'); };
  globalThis.sessionStorage.setItem = () => { throw new Error('storage blocked'); };

  await assert.rejects(dispatch(text), /network response lost/);
  const result = await dispatch(text);
  assert.equal(result.todoId, 'todo-1');
  assert.equal(calls.filter(call => call.url.endsWith('/api/chat/todo/dry-run')).length, 1);
  assert.equal(calls.filter(call => call.url.endsWith('/api/chat/todo/apply')).length, 1);
  assert.equal(calls.filter(call => call.url.includes('/native-turn') && call.method === 'POST').length, 2);
});

for (const storageMode of ['sessionStorage', 'memory'] as const) {
  test(`interleaved dispatches retain separate operations in ${storageMode} and clear only the acknowledged one`, async t => {
    let nativePosts = 0;
    const { calls } = fakeCore(t, { nativePost: () => {
      nativePosts += 1;
      if (nativePosts === 1) throw new Error('connection lost after A was submitted');
    } });
    if (storageMode === 'memory') {
      globalThis.sessionStorage.getItem = () => { throw new Error('storage blocked'); };
      globalThis.sessionStorage.setItem = () => { throw new Error('storage blocked'); };
      globalThis.sessionStorage.removeItem = () => { throw new Error('storage blocked'); };
    }
    const textA = `interleaved-A-${storageMode}`;
    const textB = `interleaved-B-${storageMode}`;

    await assert.rejects(dispatch(textA), /connection lost/);
    const resultB = await dispatch(textB);
    const resultA = await dispatch(textA);
    assert.equal(resultA.todoId, 'todo-1');
    assert.equal(resultB.todoId, 'todo-2');

    const applies = calls.filter(call => call.url.endsWith('/api/chat/todo/apply'));
    assert.equal(applies.length, 2, 'retrying A never creates a third Todo');
    assert.deepEqual(applies.map(call => call.body?.text), [textA, textB]);

    const posts = calls.filter(call => call.url.includes('/native-turn') && call.method === 'POST');
    assert.equal(posts.length, 3, 'A fails once, B acknowledges, then A retries');
    const [firstA, b, retryA] = posts;
    assert.equal(firstA?.body?.todo_id, 'todo-1');
    assert.equal(retryA?.body?.todo_id, 'todo-1');
    assert.equal(retryA?.body?.operation_id, firstA?.body?.operation_id);
    assert.equal(b?.body?.todo_id, 'todo-2');
    assert.notEqual(b?.body?.operation_id, firstA?.body?.operation_id);
  });
}

test('a quota failure while appending B keeps the newer in-memory operation for B and A retries', async t => {
  let nativePosts = 0;
  const { calls, store } = fakeCore(t, { nativePost: () => {
    nativePosts += 1;
    if (nativePosts <= 2) throw new Error(`connection lost ${nativePosts}`);
  } });
  const textA = 'quota-A';
  const textB = 'quota-B';

  await assert.rejects(dispatch(textA), /connection lost 1/);
  const storage = globalThis.sessionStorage;
  const originalSetItem = storage.setItem;
  storage.setItem = () => { throw new DOMException('storage full', 'QuotaExceededError'); };

  await assert.rejects(dispatch(textB), /connection lost 2/);
  const key = [...store.keys()][0]!;
  assert.deepEqual((JSON.parse(store.get(key)!) as PendingAttemptForTest[]).map(row => row.text), [textA],
    'the browser store still contains only A while memory has A and B');

  const resultB = await dispatch(textB);
  assert.equal(resultB.todoId, 'todo-2', 'B retries its original Todo');
  const applies = calls.filter(call => call.url.endsWith('/api/chat/todo/apply'));
  assert.equal(applies.length, 2, 'retrying B must not create a third Todo');

  const posts = calls.filter(call => call.url.includes('/native-turn') && call.method === 'POST');
  const [firstA, firstB, retryB] = posts;
  assert.equal(firstA?.body?.todo_id, 'todo-1');
  assert.equal(firstB?.body?.todo_id, 'todo-2');
  assert.equal(retryB?.body?.todo_id, 'todo-2');
  assert.equal(retryB?.body?.operation_id, firstB?.body?.operation_id, 'B keeps its second-request operation id');
  assert.notEqual(retryB?.body?.operation_id, firstA?.body?.operation_id);

  // Once persistence succeeds again, storage becomes authoritative and A still reconciles once.
  storage.setItem = originalSetItem;
  const resultA = await dispatch(textA);
  assert.equal(resultA.todoId, 'todo-1');
  assert.equal(calls.filter(call => call.url.endsWith('/api/chat/todo/apply')).length, 2);
  const retryA = calls.filter(call => call.url.includes('/native-turn') && call.method === 'POST').at(-1);
  assert.equal(retryA?.body?.todo_id, 'todo-1');
  assert.equal(retryA?.body?.operation_id, firstA?.body?.operation_id);
  assert.equal(store.size, 0, 'both acknowledged operations are cleared after storage recovers');
});

test('a SecurityError from the sessionStorage getter falls back to memory before any request', async t => {
  const { calls } = fakeCore(t);
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    get() { throw new DOMException('Storage access denied', 'SecurityError'); },
  });
  const result = await dispatch('getter-security-error');
  assert.equal(result.todoId, 'todo-1');
  assert.equal(calls.filter(call => call.url.endsWith('/api/chat/todo/apply')).length, 1);
  assert.equal(calls.filter(call => call.url.includes('/native-turn') && call.method === 'POST').length, 1);
});

test('pending operations per conversation stay bounded without dropping newer attempts', async t => {
  const { store } = fakeCore(t, { nativePost: () => { throw new Error('still unconfirmed'); } });
  for (let index = 0; index < 9; index++) {
    await assert.rejects(dispatch(`bounded-${index}`), /still unconfirmed/);
  }
  const raw = [...store.values()][0];
  const rows = JSON.parse(raw) as PendingAttemptForTest[];
  assert.equal(rows.length, 8);
  assert.equal(rows.at(-1)?.text, 'bounded-8');
  assert.ok(rows.every(row => row.text !== 'bounded-0'));
});

type PendingAttemptForTest = { text: string; todo: string; operation: string };

test('a retry record stays with its machine, Goal instance and conversation', async t => {
  setLoopxHostId('host-a');
  t.after(() => setLoopxHostId(null));
  let switched = false;
  const { calls, store } = fakeCore(t, { nativeTurn: () => {
    if (!switched) { switched = true; setLoopxHostId('host-b'); }
  } });
  await assert.rejects(dispatch(), assertCode('host_changed'));
  const key = [...store.keys()][0]!;
  assert.deepEqual(JSON.parse(key), ['loopx.inlineDispatch', 'host-a', 'goal-1', 'member-1', 'instance-1', 'core-1']);

  // The same words on the other machine start their own dispatch there.
  calls.length = 0;
  await dispatch();
  assert.deepEqual(writes(calls), ['host-b:dry-run', 'host-b:apply', 'host-b:native-turn']);
  assert.equal(store.size, 1, 'the first machine keeps its record');

  // Back on the first machine, the same words reuse the Todo that was created there.
  setLoopxHostId('host-a');
  calls.length = 0;
  const result = await dispatch();
  assert.equal(result.todoId, 'todo-1');
  assert.deepEqual(writes(calls), ['host-a:native-turn']);
  assert.equal(store.size, 0);
});
