import assert from 'node:assert/strict';
import test from 'node:test';
import {
  OriginalSessionUnavailableError,
  OriginalTaskDeclined,
  originalConversations,
  originalHistory,
  probeOriginalConversations,
  readOriginalHistory,
  originalOarStatus,
  originalTaskTurn,
} from '../src/loopx/original-conversations.js';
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

test('a visible reader keys polling on transcript_revision, fetches when updated_at is unchanged, and falls back when revision is absent', async t => {
  const rev1Session = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev1' };
  const rev2Session = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev2' };
  const legacySession = { ...session, updated_at: '2026-12-08T10:00:00Z' };
  const snapshotRev2 = {
    ...snapshot,
    session: rev2Session,
    messages: [
      { role: 'user', text: 'Only the selected history', message_id: 'm1' },
      { role: 'agent', text: 'Appended without changing updated_at', message_id: 'm2' },
    ],
  };
  const reads: string[] = [];
  const replies = [
    { ...directory, sessions: [rev2Session] },
    { ...directory, sessions: [rev2Session] },
    snapshotRev2,
    { ...directory, sessions: [legacySession] },
    snapshot,
    { ...directory, sessions: [rev1Session] },
    { ...directory, sessions: [] },
  ];
  t.mock.method(globalThis, 'fetch', async (url: string) => {
    reads.push(url);
    return Response.json(replies.shift());
  });
  // Unchanged transcript_revision skips the snapshot fetch.
  assert.equal(await readOriginalHistory(target, undefined, signal, 'rev2'), null);
  // Same updated_at with a new transcript_revision fetches the appended transcript.
  const result = await readOriginalHistory(target, undefined, signal, 'rev1');
  assert.equal(result?.transcriptRevision, 'rev2');
  assert.equal(result?.updatedAt, '2026-12-08T10:00:00Z');
  assert.deepEqual(result?.messages.map(m => m.text), ['Only the selected history', 'Appended without changing updated_at']);
  // Legacy Core without transcript_revision conservatively fetches snapshot instead of skipping.
  const legacy = await readOriginalHistory(target, undefined, signal, 'rev2');
  assert.equal(legacy?.transcriptRevision, null);
  assert.equal(legacy?.messages[0]?.text, 'Only the selected history');
  // Unchanged rev1 skips again; deregistered session throws OriginalSessionUnavailableError.
  assert.equal(await readOriginalHistory(target, undefined, signal, 'rev1'), null);
  await assert.rejects(
    readOriginalHistory(target, undefined, signal, 'rev1'),
    (err: unknown) => err instanceof OriginalSessionUnavailableError,
  );
  assert.equal(replies.length, 0);
  assert.equal(reads.filter(url => url.endsWith('/second')).length, 2);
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

test('newestTurnsFirst keeps prompt-before-reply causality for null, empty, and mixed turn IDs', async () => {
  const { newestTurnsFirst, originalPollDelayMs } = await import('../src/components/OriginalConversations');
  const msg = (id: string, role: 'user' | 'agent', turnId: string | null) => ({
    id, role, text: id, createdAt: null, turnId,
  });

  // Single untagged exchange must never invert agent reply above user prompt.
  assert.deepEqual(
    newestTurnsFirst([msg('u1', 'user', null), msg('a1', 'agent', null)]).map(m => m.id),
    ['u1', 'a1'],
  );

  // Multiple untagged exchanges order newest-first while preserving prompt -> reply inside each group.
  assert.deepEqual(
    newestTurnsFirst([
      msg('u1', 'user', null),
      msg('a1a', 'agent', null),
      msg('a1b', 'agent', null),
      msg('u2a', 'user', null),
      msg('u2b', 'user', null),
      msg('a2', 'agent', null),
    ]).map(m => m.id),
    ['u2a', 'u2b', 'a2', 'u1', 'a1a', 'a1b'],
  );

  // Empty/whitespace turnId is treated as untagged rather than merged into one shared bucket.
  assert.deepEqual(
    newestTurnsFirst([
      msg('u1', 'user', ''),
      msg('a1', 'agent', '   '),
      msg('u2', 'user', ''),
      msg('a2', 'agent', ''),
    ]).map(m => m.id),
    ['u2', 'a2', 'u1', 'a1'],
  );

  // Mixed explicit turnId and untagged exchanges preserve both explicit grouping and causality.
  assert.deepEqual(
    newestTurnsFirst([
      msg('u1', 'user', 't1'),
      msg('a1', 'agent', 't1'),
      msg('u2', 'user', null),
      msg('a2', 'agent', null),
      msg('u3', 'user', 't3'),
      msg('a3', 'agent', 't3'),
    ]).map(m => m.id),
    ['u3', 'a3', 'u2', 'a2', 'u1', 'a1'],
  );

  // Backoff schedule doubles from 10s up to 60s.
  assert.equal(originalPollDelayMs(0), 10_000);
  assert.equal(originalPollDelayMs(1), 20_000);
  assert.equal(originalPollDelayMs(2), 40_000);
  assert.equal(originalPollDelayMs(3), 60_000);
  assert.equal(originalPollDelayMs(5), 60_000);
});

test('OriginalConversations preserves visible transcript and composer draft on transient poll errors with backoff, and exits on deregistration', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  const { t } = await import('../src/i18n');
  Object.assign(globalThis, { React });

  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
      removeItem: (k: string) => { store.delete(k); },
    },
  });
  ctx.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  // Intercept setTimeout to observe scheduled backoff delays and fire polls deterministically.
  const scheduled: { fn: () => void; delay: number; cleared: boolean }[] = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const flush = () => new Promise<void>(resolve => origSetTimeout(resolve, 0));
  ctx.mock.method(globalThis, 'setTimeout', ((fn: () => void, delay = 0) => {
    const entry = { fn, delay, cleared: false };
    scheduled.push(entry);
    return entry as unknown as ReturnType<typeof setTimeout>;
  }) as typeof setTimeout);
  ctx.mock.method(globalThis, 'clearTimeout', ((handle: unknown) => {
    if (handle && typeof handle === 'object' && 'cleared' in handle) {
      (handle as { cleared: boolean }).cleared = true;
    }
  }) as typeof clearTimeout);

  const singleSession = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev1' };
  const updatedSession = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev2' };
  const singleDir = { ...directory, sessions: [singleSession] };
  const initialSnapshot = {
    ...snapshot,
    session: singleSession,
    messages: [
      { role: 'user', text: 'First prompt', message_id: 'm1', turn_id: null },
      { role: 'agent', text: 'First answer', message_id: 'm2', turn_id: null },
    ],
  };
  const updatedSnapshot = {
    ...snapshot,
    session: updatedSession,
    messages: [
      ...initialSnapshot.messages,
      { role: 'agent', text: 'Second answer', message_id: 'm3', turn_id: null },
    ],
  };

  let phase: 'initial' | 'transient-error' | 'recovered' | 'deregistered' = 'initial';
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('/native-turn')) {
      return Response.json({ ...preview, turn: null });
    }
    if (phase === 'transient-error') {
      return Response.json({ ok: false, error: 'temporary gateway error' }, { status: 502 });
    }
    if (phase === 'deregistered') {
      return Response.json({ ...directory, sessions: [] });
    }
    if (url.includes('?')) {
      return Response.json(phase === 'recovered' ? { ...directory, sessions: [updatedSession] } : singleDir);
    }
    return Response.json(phase === 'recovered' ? updatedSnapshot : initialSnapshot);
  });

  const binding = {
    goalId: 'goal',
    goalTitle: 'Goal',
    goalAgentId: 'codex',
    managedAgentId: 'writer',
    goalInstanceId: 'lifetime',
    workspace: '/workspace',
    permission: 'workspace_auto' as const,
  };
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal',
      agents: ['writer'],
      token: 'tok',
      binding,
      directReader: true,
    }));
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  const textOf = (node: unknown): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (!node || typeof node !== 'object') return '';
    const children = (node as { children?: unknown[] }).children;
    return Array.isArray(children) ? children.map(textOf).join('') : '';
  };

  // Prompt stays above reply when turn_id is null.
  const listItems = () => ui.root.findAll(node => node.type === 'li');
  assert.equal(listItems().length, 2);
  assert.match(textOf(listItems()[0]), /First prompt/);
  assert.match(textOf(listItems()[1]), /First answer/);

  // Enter a composer draft and verify it survives transient poll errors.
  const textarea = () => ui.root.findByType('textarea');
  await act(async () => {
    textarea().props.onChange({ target: { value: 'Unsent follow-up draft' } });
  });
  assert.equal(textarea().props.value, 'Unsent follow-up draft');

  // Fire scheduled poll during transient 502 error.
  phase = 'transient-error';
  const poll1 = scheduled.filter(item => !item.cleared && item.delay === 10_000).at(-1)!;
  assert.ok(poll1, 'initial 10s poll should be scheduled');
  await act(async () => {
    poll1.fn();
    await flush();
    await flush();
  });

  // Transcript and composer draft remain intact, inline alert appears, and backoff increases to 20s.
  assert.equal(listItems().length, 2);
  assert.equal(textarea().props.value, 'Unsent follow-up draft');
  const alertBanner = ui.root.findByProps({ 'data-original-refresh-error': 'true' });
  assert.ok(alertBanner);
  const poll2 = scheduled.filter(item => !item.cleared && item.delay === 20_000).at(-1)!;
  assert.ok(poll2, 'transient poll error should back off to 20s');

  // Second consecutive failure backs off to 40s without unmounting draft.
  await act(async () => {
    poll2.fn();
    await flush();
    await flush();
  });
  assert.equal(textarea().props.value, 'Unsent follow-up draft');
  assert.ok(scheduled.some(item => !item.cleared && item.delay === 40_000), 'second failure should back off to 40s');

  // Clicking inline Retry recovers updated transcript (same updated_at, new transcript_revision) without losing draft.
  phase = 'recovered';
  const retryButton = alertBanner.findByType('button');
  assert.equal(retryButton.children.join(''), t('common.retry'));
  await act(async () => {
    retryButton.props.onClick();
    await flush();
    await flush();
  });
  assert.equal(ui.root.findAllByProps({ 'data-original-refresh-error': 'true' }).length, 0);
  assert.equal(textarea().props.value, 'Unsent follow-up draft');
  assert.equal(listItems().length, 3);
  assert.match(textOf(listItems()[2]), /Second answer/);

  // Explicit deregistration exits history view and stops further polling.
  phase = 'deregistered';
  const pollAfterRecover = scheduled.filter(item => !item.cleared && item.delay === 10_000).at(-1)!;
  assert.ok(pollAfterRecover, 'successful retry should reset polling back to 10s');
  const countBeforeDeregister = scheduled.length;
  await act(async () => {
    pollAfterRecover.fn();
    await flush();
    await flush();
  });
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.equal(scheduled.length, countBeforeDeregister, 'deregistered session should stop polling');
});

test('OriginalConversations pauses polling when active=false and resumes with transcript_revision check when active=true', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });

  const scheduled: { fn: () => void; delay: number; cleared: boolean }[] = [];
  const origSetTimeout = globalThis.setTimeout;
  const flush = () => new Promise<void>(resolve => origSetTimeout(resolve, 0));
  ctx.mock.method(globalThis, 'setTimeout', ((fn: () => void, delay = 0) => {
    const entry = { fn, delay, cleared: false };
    scheduled.push(entry);
    return entry as unknown as ReturnType<typeof setTimeout>;
  }) as typeof setTimeout);
  ctx.mock.method(globalThis, 'clearTimeout', ((handle: unknown) => {
    if (handle && typeof handle === 'object' && 'cleared' in handle) {
      (handle as { cleared: boolean }).cleared = true;
    }
  }) as typeof clearTimeout);

  const s1 = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev1' };
  const s2 = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev2' };
  let rev = 1;
  let fetchCount = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    fetchCount += 1;
    if (url.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('?')) return Response.json({ ...directory, sessions: [rev === 1 ? s1 : s2] });
    return Response.json({
      ...snapshot,
      session: rev === 1 ? s1 : s2,
      messages: rev === 1
        ? [{ role: 'user', text: 'Initial message', message_id: 'm1', turn_id: null }]
        : [
            { role: 'user', text: 'Initial message', message_id: 'm1', turn_id: null },
            { role: 'agent', text: 'Arrived while hidden', message_id: 'm2', turn_id: null },
          ],
    });
  });

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal',
      agents: ['writer'],
      token: 'tok',
      directReader: true,
      active: true,
    }));
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  const activeTimers = () => scheduled.filter(entry => !entry.cleared);
  assert.equal(activeTimers().length, 1, 'active reader schedules a poll timer');

  // Hide panel: timer is cleared and no background fetches happen.
  await act(async () => {
    ui.update(React.createElement(OriginalConversations, {
      goalId: 'goal',
      agents: ['writer'],
      token: 'tok',
      directReader: true,
      active: false,
    }));
    await flush();
  });
  assert.equal(activeTimers().length, 0, 'hidden reader clears pending poll timer');
  const fetchesWhileHidden = fetchCount;

  // Return to panel: immediately checks transcript_revision, loads new message, and resumes 10s poll timer.
  rev = 2;
  await act(async () => {
    ui.update(React.createElement(OriginalConversations, {
      goalId: 'goal',
      agents: ['writer'],
      token: 'tok',
      directReader: true,
      active: true,
    }));
    await flush();
    await flush();
  });
  assert.ok(fetchCount > fetchesWhileHidden, 'returning to conversations immediately refreshes');
  assert.equal(ui.root.findAll(node => node.type === 'li').length, 2);
  assert.equal(activeTimers().length, 1, 'poll timer resumes when visible again');
});

test('probeOriginalConversations distinguishes available, confirmed empty, and Core read failure without swallowing errors', async ctx => {
  assert.equal(await probeOriginalConversations('goal', undefined, 'tok', signal), 'empty');
  assert.equal(await probeOriginalConversations('goal', ['  ', ''], 'tok', signal), 'empty');

  const aborted = new AbortController();
  aborted.abort();
  assert.equal(await probeOriginalConversations('goal', ['writer'], 'tok', aborted.signal), 'error');

  let mode: 'empty' | 'error' | 'partial-error' | 'recovered-second' = 'empty';
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (mode === 'error') {
      return Response.json({ ok: false, error: 'upstream unavailable' }, { status: 503 });
    }
    if (mode === 'partial-error') {
      if (url.includes('managed_agent_id=writer')) {
        return Response.json({ ...directory, sessions: [] });
      }
      return Response.json({ ok: false, error: 'timeout' }, { status: 504 });
    }
    if (mode === 'recovered-second') {
      if (url.includes('managed_agent_id=broken')) {
        return Response.json({ ok: false, error: 'unavailable' }, { status: 503 });
      }
      return Response.json(directory);
    }
    return Response.json({ ...directory, sessions: [] });
  });

  assert.equal(await probeOriginalConversations('goal', ['writer'], 'tok', signal), 'empty');

  mode = 'error';
  assert.equal(await probeOriginalConversations('goal', ['writer'], 'tok', signal), 'error');

  mode = 'partial-error';
  assert.equal(
    await probeOriginalConversations('goal', ['writer', 'reviewer'], 'tok', signal),
    'error',
    'partial read failure must not collapse into confirmed empty',
  );

  mode = 'recovered-second';
  assert.equal(
    await probeOriginalConversations('goal', ['broken', 'writer'], 'tok', signal),
    'available',
    'confirmed session on a healthy agent still resolves available',
  );
});

test('bound external host threads render honestly as read-only rows alongside or without Core managed sessions', async t => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations.js');
  const { t: tr } = await import('../src/i18n/index.js');
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));

  const parsed = parseLoopxStatus({
    run_history: {
      goals: [{
        id: 'loopx-meta',
        display_name: 'LoopX Meta',
        status: 'running',
        activation_state: 'active',
        coordination: { registered_agents: ['codex-workbench-supervisor'] },
        host_thread_activity: {
          schema_version: 'loopx_host_thread_activity_v0',
          observed_at: '2026-12-08T10:45:03Z',
          completeness: 'complete',
          threads: [
            {
              agent_id: 'codex-workbench-supervisor',
              host_surface: 'agy',
              state: 'turn_open',
              thread_id: 'opaque-should-stay-redacted',
              last_event_at: '2026-12-08T10:44:59Z',
            },
            {
              agent_id: 'other-agent',
              host_surface: 'codex-app',
              state: 'idle',
              last_event_at: '2026-12-08T09:00:00Z',
            },
          ],
        },
      }],
    },
  }).goals[0]!;
  assert.equal(parsed.hostTurns?.threads.length, 2);
  assert.equal('threadId' in (parsed.hostTurns?.threads[0] ?? {}), false, 'opaque thread_id stays redacted');

  let coreSessions: unknown[] = [];
  t.mock.method(globalThis, 'fetch', async () => Response.json({
    ok: true,
    schema_version: 'loopx_chat_session_list_v1',
    goal_id: 'loopx-meta',
    managed_agent_id: 'codex-workbench-supervisor',
    goal_instance_id: null,
    sessions: coreSessions,
  }));

  let ui!: ReturnType<typeof create>;
  try {
    // Case 1: No Core managed session, only bound external AGY thread -> renders honest read-only row, never empty state, never clickable button.
    await act(async () => {
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'loopx-meta',
        agents: ['codex-workbench-supervisor'],
        hostTurns: parsed.hostTurns,
        token: 'tok',
        directReader: true,
      }));
      await flush();
    });
    const externalRows = ui.root.findAllByProps({ 'data-external-conversation': 'true' });
    assert.equal(externalRows.length, 1, 'only the selected agent external thread is shown');
    assert.equal(externalRows[0]!.type, 'div', 'external thread is non-interactive read-only, not a clickable Core session button');
    const rendered = JSON.stringify(ui.toJSON());
    assert.match(rendered, /agy/);
    assert.ok(rendered.includes(tr('loopx.hostTurns.turn_open')));
    assert.ok(rendered.includes(tr('loopx.original.externalReadOnly')));
    assert.ok(!rendered.includes('opaque-should-stay-redacted'), 'raw opaque thread id is never leaked into UI');
    assert.ok(!rendered.includes(tr('loopx.original.empty')), 'does not show empty state when external bound thread exists');
    assert.ok(!rendered.includes('other-agent'));

    // Case 2: Both a Core managed session (in list mode) and an external thread coexist cleanly.
    coreSessions = [{
      session_id: 'core-1',
      goal_id: 'loopx-meta',
      managed_agent_id: 'codex-workbench-supervisor',
      agent_id: 'agy-cli',
      goal_instance_id: null,
      channel_id: 'agent.codex-workbench-supervisor',
      session_mode: 'managed_runtime',
      status: 'active',
    }];
    await act(async () => {
      ui.update(React.createElement(OriginalConversations, {
        goalId: 'loopx-meta',
        agents: ['codex-workbench-supervisor'],
        hostTurns: parsed.hostTurns,
        token: 'tok',
        directReader: false,
      }));
      await flush();
    });
    const buttons = ui.root.findAll(node => node.type === 'button' && node.props.className === 'goal-files-row');
    assert.equal(buttons.length, 1, 'Core managed session stays interactive');
    assert.equal(ui.root.findAllByProps({ 'data-external-conversation': 'true' }).length, 1, 'external bound thread coexists');
  } finally {
    await act(async () => ui?.unmount());
  }
});

test('observed external host threads stay visible when directReader auto-opens a Core session and when Core directory returns 502', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations.js');
  const { t: tr } = await import('../src/i18n/index.js');
  Object.assign(globalThis, { React });

  const origSetTimeout = globalThis.setTimeout;
  const flush = () => new Promise<void>(resolve => origSetTimeout(resolve, 0));
  ctx.mock.method(globalThis, 'setTimeout', ((_fn: () => void, _delay = 0) => ({ cleared: false }) as unknown as ReturnType<typeof setTimeout>) as typeof setTimeout);
  ctx.mock.method(globalThis, 'clearTimeout', (() => {}) as typeof clearTimeout);

  const parsed = parseLoopxStatus({
    run_history: {
      goals: [{
        id: 'goal',
        display_name: 'Goal',
        status: 'running',
        activation_state: 'active',
        coordination: { registered_agents: ['writer'] },
        host_thread_activity: {
          schema_version: 'loopx_host_thread_activity_v0',
          observed_at: '2026-12-08T10:45:03Z',
          completeness: 'complete',
          threads: [{
            agent_id: 'writer',
            host_surface: 'agy',
            state: 'turn_open',
            thread_id: 'opaque-external-secret',
            last_event_at: '2026-12-08T10:44:59Z',
          }],
        },
      }],
    },
  }).goals[0]!;

  // Case 1: directReader auto-opens the sole Core session into history view -> external thread row stays visible on first screen.
  const singleSession = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev1' };
  let mode: 'auto-open' | 'core-502' = 'auto-open';
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (mode === 'core-502') {
      return new Response('Bad Gateway', { status: 502 });
    }
    if (url.includes('/oar-status')) {
      return Response.json({ ok: true, session_id: singleSession.session_id, goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('/api/chat/sessions/second')) {
      return Response.json({
        ...snapshot,
        session: singleSession,
        messages: [{ role: 'agent', text: 'Core managed answer', message_id: 'm1', turn_id: 't1' }],
      });
    }
    return Response.json({ ...directory, sessions: [singleSession] });
  });

  let ui!: ReturnType<typeof create>;
  try {
    await act(async () => {
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: ['writer'],
        hostTurns: parsed.hostTurns,
        token: 'tok',
        directReader: true,
      }));
      await flush();
      await flush();
      await flush();
    });
    const externalInHistory = ui.root.findAllByProps({ 'data-external-conversation': 'true' });
    assert.equal(externalInHistory.length, 1, 'external thread stays visible on first screen even when directReader auto-opens Core history');
    assert.equal(externalInHistory[0]!.type, 'div');
    const historyRendered = JSON.stringify(ui.toJSON());
    assert.ok(historyRendered.includes('Core managed answer'), 'auto-opened Core session history is rendered');
    assert.ok(historyRendered.includes(tr('loopx.original.externalReadOnly')));
    assert.ok(!historyRendered.includes('opaque-external-secret'), 'opaque thread_id stays redacted');

    // Case 2: Core directory returns 502 -> both the read-only external thread row AND the real Core error remain visible.
    mode = 'core-502';
    await act(async () => {
      ui.unmount();
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: ['writer'],
        hostTurns: parsed.hostTurns,
        token: 'tok',
        directReader: true,
      }));
      await flush();
      await flush();
    });
    const externalOn502 = ui.root.findAllByProps({ 'data-external-conversation': 'true' });
    assert.equal(externalOn502.length, 1, 'external thread stays visible when Core directory returns 502');
    const alerts = ui.root.findAllByProps({ role: 'alert' });
    assert.equal(alerts.length, 1, 'real Core error remains visible alongside external thread');
    const errorRendered = JSON.stringify(ui.toJSON());
    assert.ok(errorRendered.includes(tr('loopx.original.error')));
    assert.ok(errorRendered.includes(tr('loopx.original.externalReadOnly')));
    assert.ok(!errorRendered.includes('opaque-external-secret'));
  } finally {
    await act(async () => ui?.unmount());
  }
});

test('OriginalConversations starts a managed session from empty state with chosen executor and launches first turn', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://127.0.0.1:8796/') });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const origSetTimeout = globalThis.setTimeout;
  const flush = () => new Promise<void>(resolve => origSetTimeout(resolve, 0));
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  let created = false;
  const openedSession = {
    ...session,
    session_id: 'managed-new-1',
    agent_id: 'agy-cli',
    executor_endpoint_id: 'agy-cli',
    transcript_revision: 'rev0',
  };

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url === '/api/loopx/api/chat/sessions') {
        created = true;
        return Response.json({ ok: true, session: openedSession }, { status: 201 });
      }
      if (url === '/api/loopx/api/chat/sessions/managed-new-1/native-turn') {
        if ('continue_goal' in body) {
          return Response.json({ ok: true, continue_goal: body.continue_goal === true, reply_routes: [] }, { status: 200 });
        }
        return Response.json({
          ok: true,
          session_id: 'managed-new-1',
          created: true,
          turn: { turn_id: 'turn-launch-1', session_id: 'managed-new-1', status: 'running' },
        }, { status: 202 });
      }
    }
    if (url === '/api/loopx/api/chat/capabilities') {
      return Response.json({
        ok: true,
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false },
          ...['pi', 'opencode', 'agy-cli'].map(agent_id => ({
            agent_id, available: false, managed_unrestricted_available: true,
            unavailable_reason: 'oar_read_only_unavailable',
          })),
        ],
      });
    }
    if (url.includes('/events')) {
      const encoder = new TextEncoder();
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode('id: 1\nevent: turn.completed\ndata: {"payload":{"response":{"message":"Bootstrapped"}}}\n\n'));
          controller.close();
        },
      });
      return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'managed-new-1', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('/native-turn?')) {
      return Response.json({ ok: true, session_id: 'managed-new-1', managed_agent_id: 'writer', available: true, continue_goal: false, reply_routes: [] });
    }
    if (url.includes('/api/loopx/api/chat/sessions?')) {
      return Response.json({ ...directory, sessions: created ? [openedSession] : [] });
    }
    return Response.json({
      ...snapshot,
      session: openedSession,
      messages: [{ role: 'agent', text: 'Bootstrapped', message_id: 'm-boot', turn_id: 'turn-launch-1' }],
    });
  });

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal',
      agents: ['writer'],
      token: 'tok',
      directReader: true,
      active: true,
    }));
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // Select agy-cli executor and click Start managed turn.
  const { t } = await import('../src/i18n');
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.noSandbox')));
  const { Popover } = await import('../src/components/Popover');
  const picker = ui.root.findByType(Popover);
  const options = picker.props.children(() => {});
  assert.equal(options[0].props.disabled, true);
  assert.equal(options[1].props['aria-checked'], true);
  assert.equal(options[2].props.disabled, false);
  const executor = options.find((option: React.ReactElement) => option.key === 'agy-cli');
  assert.ok(executor && !executor.props.disabled);
  await act(async () => { executor.props.onClick(); });
  // Toggle auto-continue OFF explicitly to verify opt-out skips continue_goal and only posts session + turn.
  const optOutSwitch = ui.root.findByProps({ 'data-managed-start-continue': 'true' });
  assert.equal(optOutSwitch.props['aria-checked'], true);
  await act(async () => { optOutSwitch.props.onClick(); });
  assert.equal(ui.root.findByProps({ 'data-managed-start-continue': 'true' }).props['aria-checked'], false);
  const startBtn = ui.root.findByProps({ 'data-managed-start': 'true' });
  await act(async () => {
    startBtn.props.onClick();
    await flush();
    await flush();
    await flush();
  });

  assert.equal(posts.length, 2);
  assert.equal(posts[0]!.url, '/api/loopx/api/chat/sessions');
  assert.deepEqual(posts[0]!.body, { goal_id: 'goal', managed_agent_id: 'writer', agent_id: 'agy-cli', mode: 'resume_latest' });
  assert.equal(posts[1]!.url, '/api/loopx/api/chat/sessions/managed-new-1/native-turn');
  assert.equal(posts[1]!.body.agent_id, 'writer');
  assert.equal(typeof posts[1]!.body.operation_id, 'string');
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], false);
  assert.equal(ui.root.findByProps({ 'data-managed-controls': 'true' }).findAllByProps({ role: 'alert' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-managed-start-continue-error': 'true' }).length, 0);
});

test('OriginalConversations streams active turns live via SSE, steers running turns, toggles auto-continue preserving reply_routes, and recovers from errors', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://127.0.0.1:8796/') });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const storageMap = new Map<string, string>();
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => storageMap.get(k) ?? null,
      setItem: (k: string, v: string) => { storageMap.set(k, v); },
      removeItem: (k: string) => { storageMap.delete(k); },
    },
  });
  ctx.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  const origSetTimeout = globalThis.setTimeout;
  const flush = () => new Promise<void>(resolve => origSetTimeout(resolve, 0));

  let continueGoal = true;
  let replyRoutes = ['group_a', 'group_b'];
  let streamControllerRef: ReadableStreamDefaultController<Uint8Array> | null = null;
  let completedTranscript = false;
  let failNextAdvance = false;
  const encoder = new TextEncoder();
  const posts: { url: string; body: Record<string, unknown> }[] = [];

  const liveSession = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev1' };
  const doneSession = { ...session, updated_at: '2026-12-08T10:01:00Z', transcript_revision: 'rev2' };

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url.endsWith('/native-turn') && 'continue_goal' in body) {
        continueGoal = body.continue_goal === true;
        replyRoutes = continueGoal
          ? (Array.isArray(body.reply_routes) ? body.reply_routes.map(String) : typeof body.reply_route === 'string' ? [body.reply_route] : [])
          : [];
        return Response.json({
          ok: true,
          continue_goal: continueGoal,
          reply_route: replyRoutes[0] ?? null,
          reply_routes: replyRoutes,
        });
      }
      if (url.endsWith('/native-turn')) {
        if (failNextAdvance) {
          failNextAdvance = false;
          return Response.json({ ok: false, error_code: 'managed_turn_unavailable', error: 'quota_paused' }, { status: 409 });
        }
        return Response.json({
          ok: true,
          session_id: 'second',
          created: true,
          turn: { turn_id: 'turn-live-99', session_id: 'second', status: 'running' },
        }, { status: 202 });
      }
      if (url.endsWith('/turns/turn-live-99/steer')) {
        return Response.json({ ok: true, turn_id: 'turn-live-99', status: 'delivered', created: true });
      }
    }
    if (url.includes('/turns/turn-live-99/events')) {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          streamControllerRef = controller;
          controller.enqueue(encoder.encode('id: 1\nevent: agent.phase\ndata: {"payload":{"label":"Running tests"}}\n\n'));
          controller.enqueue(encoder.encode('id: 2\nevent: answer.delta\ndata: {"payload":{"text":"Streaming partial output"}}\n\n'));
        },
      });
      return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('/native-turn?')) {
      return Response.json({
        ok: true,
        session_id: 'second',
        managed_agent_id: 'writer',
        available: true,
        continue_goal: continueGoal,
        reply_route: replyRoutes[0] ?? null,
        reply_routes: replyRoutes,
      });
    }
    if (url.includes('?')) {
      return Response.json({ ...directory, sessions: [completedTranscript ? doneSession : liveSession] });
    }
    return Response.json({
      ...snapshot,
      session: completedTranscript ? doneSession : liveSession,
      messages: completedTranscript
        ? [
            { role: 'user', text: 'Initial prompt', message_id: 'm1', turn_id: 't0' },
            { role: 'agent', text: 'Final persisted output', message_id: 'm2', turn_id: 'turn-live-99' },
          ]
        : [{ role: 'user', text: 'Initial prompt', message_id: 'm1', turn_id: 't0' }],
    });
  });

  const textOf = (node: unknown): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (!node || typeof node !== 'object') return '';
    const children = (node as { children?: unknown[] }).children;
    return Array.isArray(children) ? children.map(textOf).join('') : '';
  };

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal',
      agents: ['writer'],
      token: 'tok',
      directReader: true,
      active: true,
    }));
    await flush();
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // 1. Control strip displays bound reply routes and auto-continue switch ON.
  const routeTags = ui.root.findByProps({ 'data-managed-routes': 'true' });
  assert.match(textOf(routeTags), /group_a/);
  assert.match(textOf(routeTags), /group_b/);
  const toggleBtn = () => ui.root.findByProps({ 'data-managed-continue': 'true' });
  assert.equal(toggleBtn().props['aria-checked'], true);

  // Toggle auto-continue OFF then ON: preserves reply_routes ['group_a', 'group_b'].
  await act(async () => { toggleBtn().props.onClick(); await flush(); });
  assert.equal(toggleBtn().props['aria-checked'], false);
  await act(async () => { toggleBtn().props.onClick(); await flush(); });
  assert.equal(toggleBtn().props['aria-checked'], true);
  const reenablePost = posts.at(-1)!;
  assert.deepEqual(reenablePost.body, { agent_id: 'writer', continue_goal: true, reply_routes: ['group_a', 'group_b'] });

  // 2. Transient refusal on advance shows inline alert without losing transcript.
  failNextAdvance = true;
  await act(async () => { ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick(); await flush(); });
  assert.match(textOf(ui.root.findByProps({ role: 'alert' })), /quota_paused/);
  assert.equal(ui.root.findAll(node => node.type === 'li').length, 1);

  // 3. Advance turn succeeds -> attaches SSE stream immediately without 10s wait.
  await act(async () => {
    ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick();
    await flush();
    await flush();
    await flush();
  });
  const liveBox = ui.root.findByProps({ 'data-live-turn': 'turn-live-99' });
  assert.match(textOf(liveBox), /Running tests/);
  assert.match(textOf(liveBox), /Streaming partial output/);

  // 4. Composer switches to steer mode during active turn and posts to /turns/:tid/steer.
  const form = ui.root.findByProps({ 'data-original-composer-mode': 'steer' });
  const textarea = ui.root.findByType('textarea');
  await act(async () => { textarea.props.onChange({ target: { value: 'Prioritize regression tests' } }); });
  await act(async () => { form.props.onSubmit({ preventDefault() {} }); await flush(); });
  const steerPost = posts.find(p => p.url.endsWith('/turns/turn-live-99/steer'));
  assert.ok(steerPost, 'active turn message must call /steer endpoint');
  assert.equal(steerPost.body.message, 'Prioritize regression tests');
  assert.equal(ui.root.findByType('textarea').props.value, '');

  // 5. SSE emits turn.completed -> live box clears and canonical history reloads immediately.
  completedTranscript = true;
  await act(async () => {
    streamControllerRef!.enqueue(encoder.encode('id: 3\nevent: turn.completed\ndata: {"payload":{"response":{"message":"Final persisted output"}}}\n\n'));
    streamControllerRef!.close();
    await flush();
    await flush();
    await flush();
  });
  assert.equal(ui.root.findAllByProps({ 'data-live-turn': 'turn-live-99' }).length, 0);
  const items = ui.root.findAll(node => node.type === 'li');
  assert.equal(items.length, 2);
  assert.match(textOf(items[0]), /Final persisted output/);
});

test('OriginalConversations resets canceled controlBusy on session switch so the next available session stays operable', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  Object.assign(globalThis, { React });

  const sessions = [
    {
      session_id: 'sess-one',
      goal_id: 'goal-switch',
      managed_agent_id: 'writer',
      goal_instance_id: null,
      channel_id: 'agent.writer',
      session_mode: 'managed_runtime',
      updated_at: '2026-12-08T01:00:00Z',
      transcript_revision: 'rev-s1',
      status: 'idle',
    },
    {
      session_id: 'sess-two',
      goal_id: 'goal-switch',
      managed_agent_id: 'writer',
      goal_instance_id: null,
      channel_id: 'agent.writer',
      session_mode: 'managed_runtime',
      updated_at: '2026-12-08T02:00:00Z',
      transcript_revision: 'rev-s2',
      status: 'idle',
    },
  ];
  let abortedFirstAdvance = false;
  let secondContinuePosts = 0;

  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method ?? 'GET').toUpperCase();
    if (url.includes('/api/chat/sessions?goal_id=goal-switch')) {
      return new Response(JSON.stringify({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'goal-switch',
        managed_agent_id: 'writer',
        goal_instance_id: null,
        sessions,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/api/chat/sessions/sess-one/native-turn') && method === 'POST') {
      return await new Promise<Response>((_resolve, reject) => {
        const signal = init?.signal;
        if (signal) {
          signal.addEventListener('abort', () => {
            abortedFirstAdvance = true;
            reject(new DOMException('aborted', 'AbortError'));
          });
        }
      });
    }
    if (url.includes('/api/chat/sessions/sess-two/native-turn') && method === 'POST') {
      secondContinuePosts += 1;
      return new Response(JSON.stringify({
        ok: true,
        continue_goal: true,
        reply_routes: [],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/native-turn?')) {
      const sid = url.includes('sess-two') ? 'sess-two' : 'sess-one';
      return new Response(JSON.stringify({
        ok: true,
        session_id: sid,
        available: true,
        continue_goal: false,
        reply_routes: [],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/api/chat/sessions/sess-one')) {
      return new Response(JSON.stringify({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessions[0],
        messages: [{ role: 'agent', text: 'First session reply', message_id: 'm1', turn_id: 't1', created_at: '2026-12-08T01:00:00Z' }],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/api/chat/sessions/sess-two')) {
      return new Response(JSON.stringify({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessions[1],
        messages: [{ role: 'agent', text: 'Second session reply', message_id: 'm2', turn_id: 't2', created_at: '2026-12-08T02:00:00Z' }],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    return new Response(JSON.stringify({ ok: true, tasks: [], observation: null }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }) as typeof fetch;

  const ui = create(React.createElement(OriginalConversations, {
    goalId: 'goal-switch',
    agents: ['writer'],
    token: 'tok',
    directReader: true,
  }));
  ctx.after(async () => {
    await act(async () => { ui.unmount(); });
    globalThis.fetch = originalFetch;
  });

  // 1. Directory shows both sessions; select sess-one.
  await act(async () => { await flush(); await flush(); });
  const listButtons = ui.root.findAllByProps({ className: 'goal-files-row' });
  assert.equal(listButtons.length, 2);
  await act(async () => { listButtons[0]!.props.onClick(); await flush(); await flush(); });

  // 2. Trigger delayed advance on sess-one -> controls become busy while in-flight.
  await act(async () => {
    ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick();
    await flush();
  });
  assert.equal(ui.root.findByProps({ 'data-managed-advance': 'true' }).props.disabled, true);
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props.disabled, true);

  // 3. Click Back and switch to sess-two while sess-one's advance is still pending.
  const backButton = ui.root.findByProps({ className: 'original-selection' }).findByType('button');
  await act(async () => { backButton.props.onClick(); await flush(); await flush(); });
  assert.equal(abortedFirstAdvance, true, 'switching back must abort in-flight sess-one request');

  const secondRow = ui.root.findAllByProps({ className: 'goal-files-row' })[1]!;
  await act(async () => { secondRow.props.onClick(); await flush(); await flush(); });

  // 4. sess-two loads available=true with advance and auto-continue immediately enabled & operable.
  const secondAdvance = ui.root.findByProps({ 'data-managed-advance': 'true' });
  const secondContinue = ui.root.findByProps({ 'data-managed-continue': 'true' });
  assert.equal(secondAdvance.props.disabled, false, 'sess-two advance must not inherit canceled sess-one controlBusy');
  assert.equal(secondContinue.props.disabled, false, 'sess-two auto-continue must not inherit canceled sess-one controlBusy');

  // Trigger auto-continue on sess-two and verify it succeeds cleanly.
  await act(async () => { secondContinue.props.onClick(); await flush(); });
  assert.equal(secondContinuePosts, 1);
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], true);
});

test('managed continuation stays on the selected host during a compatibility retry', async ctx => {
  const { setLoopxHostId } = await import('../src/loopx/host-url.js');
  const { configureManagedContinuation } = await import('../src/loopx/original-conversations.js');
  setLoopxHostId('studio');
  ctx.after(() => setLoopxHostId(null));
  const paths: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
    paths.push(String(input));
    setLoopxHostId(null);
    return paths.length === 1 ? Response.json({}, { status: 409 })
      : Response.json({ ok: true, continue_goal: true, reply_route: 'updates' });
  });
  await configureManagedContinuation(target, undefined, signal, { continueGoal: true, replyRoutes: ['updates', 'reports'] });
  assert.deepEqual(paths, Array(2).fill('/api/hosts/studio/proxy/loopx/api/chat/sessions/second/native-turn'));
});

test('canLaunchManagedExecutor and selectPreferredManagedExecutor admit managed-unrestricted runtimes like pi', async () => {
  const { canLaunchManagedExecutor, selectPreferredManagedExecutor } = await import('../src/loopx/original-conversations.js');
  const pi = { id: 'pi', label: 'Pi', available: false, steering: true, managedUnrestrictedAvailable: true, reason: 'oar_read_only_unavailable' };
  const kimi = { id: 'kimi', label: 'Kimi', available: false, steering: false, managedUnrestrictedAvailable: false, reason: 'binary_missing' };
  const codex = { id: 'codex', label: 'Codex', available: true, steering: true, managedUnrestrictedAvailable: true, reason: null };

  assert.equal(canLaunchManagedExecutor(pi), true);
  assert.equal(canLaunchManagedExecutor(kimi), false);
  assert.equal(canLaunchManagedExecutor(codex), true);
  assert.equal(selectPreferredManagedExecutor([kimi, pi])?.id, 'pi');
  assert.equal(selectPreferredManagedExecutor([kimi, pi, codex])?.id, 'codex');
  assert.equal(selectPreferredManagedExecutor([kimi]), undefined);
  assert.equal(selectPreferredManagedExecutor([kimi, pi, codex], 'pi')?.id, 'pi');
});

test('OriginalConversations selects managed-unrestricted pi executor and arms auto-continue in one launch click', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  Object.assign(globalThis, { React });

  const posts: Array<{ url: string; body: Record<string, unknown> }> = [];
  const createdSession = {
    session_id: 'sess-pi-1',
    goal_id: 'goal-pi',
    managed_agent_id: 'bench',
    agent_id: 'pi',
    executor_endpoint_id: 'pi',
    goal_instance_id: null,
    channel_id: 'agent.bench',
    session_mode: 'managed_runtime',
    status: 'active',
    updated_at: '2026-12-10T15:00:00Z',
    transcript_revision: 'rev-1',
  };

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url.endsWith('/api/chat/sessions')) {
        return Response.json({ ok: true, session: createdSession });
      }
      if (url.endsWith('/native-turn') && 'continue_goal' in body) {
        return Response.json({ ok: true, continue_goal: body.continue_goal === true, reply_routes: [] });
      }
      if (url.endsWith('/native-turn')) {
        return Response.json({
          ok: true,
          turn: { turn_id: 'turn-pi-1', session_id: 'sess-pi-1', status: 'queued' },
        });
      }
    }
    if (url.includes('/api/chat/capabilities')) {
      return Response.json({
        ok: true,
        adapters: [
          { agent_id: 'kimi', display_name: 'Kimi', available: false, managed_unrestricted_available: false, unavailable_reason: 'missing' },
          { agent_id: 'pi', display_name: 'Pi', available: false, steering: true, managed_unrestricted_available: true, unavailable_reason: 'oar_read_only_unavailable' },
        ],
      });
    }
    if (url.includes('/api/chat/sessions?goal_id=goal-pi')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'goal-pi',
        managed_agent_id: 'bench',
        goal_instance_id: null,
        sessions: posts.some(p => p.url.endsWith('/api/chat/sessions')) ? [createdSession] : [],
      });
    }
    if (url.includes('/api/chat/sessions/sess-pi-1/events')) {
      return new Response('', { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.includes('/api/chat/sessions/sess-pi-1/native-turn?')) {
      return Response.json({ ok: true, session_id: 'sess-pi-1', available: true, continue_goal: true, reply_routes: [] });
    }
    if (url.includes('/api/chat/sessions/sess-pi-1')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: createdSession, messages: [] });
    }
    return Response.json({ ok: true, tasks: [], observation: null });
  });

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal-pi',
      agents: ['bench'],
      token: 'tok',
      directReader: true,
      active: true,
    }));
    await flush();
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  const autoContinueSwitch = ui.root.findByProps({ 'data-managed-start-continue': 'true' });
  assert.equal(autoContinueSwitch.props['aria-checked'], true, 'interactive managed launch defaults auto-continue ON for one-click Loop startup');
  const startBtn = ui.root.findByProps({ 'data-managed-start': 'true' });
  assert.equal(startBtn.props.disabled, false, 'managed-unrestricted pi executor must enable one-click launch');

  await act(async () => {
    startBtn.props.onClick();
    await flush();
    await flush();
    await flush();
  });

  assert.equal(posts.length, 3);
  assert.equal(posts[0]!.url, '/api/loopx/api/chat/sessions');
  assert.equal(posts[0]!.body.agent_id, 'pi');
  assert.equal(posts[1]!.url, '/api/loopx/api/chat/sessions/sess-pi-1/native-turn');
  assert.deepEqual(posts[1]!.body, { agent_id: 'bench', continue_goal: true });
  assert.equal(posts[2]!.url, '/api/loopx/api/chat/sessions/sess-pi-1/native-turn');
  assert.equal(posts[2]!.body.agent_id, 'bench');
  assert.equal(typeof posts[2]!.body.operation_id, 'string');
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], true);
  assert.equal(ui.root.findByProps({ 'data-managed-controls': 'true' }).findAllByProps({ role: 'alert' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-managed-start-continue-error': 'true' }).length, 0);
});

test('OriginalConversations preserves start-phase 503 continuation error alongside running first turn and clears it on explicit retry', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  Object.assign(globalThis, { React });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://127.0.0.1:8796/') });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const encoder = new TextEncoder();
  let streamControllerRef: ReadableStreamDefaultController<Uint8Array> | null = null;
  let streamClosed = false;
  let continueGoal = false;
  let failStartContinue = true;
  let created = false;
  let turnCompleted = false;
  const posts: Array<{ url: string; body: Record<string, unknown> }> = [];

  const createdSession = {
    session_id: 'sess-503-1',
    goal_id: 'goal-503',
    managed_agent_id: 'bench',
    agent_id: 'pi',
    executor_endpoint_id: 'pi',
    goal_instance_id: null,
    channel_id: 'agent.bench',
    session_mode: 'managed_runtime',
    status: 'active',
    updated_at: '2026-12-11T07:00:00Z',
    transcript_revision: 'rev-1',
  };

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url.endsWith('/api/chat/sessions')) {
        created = true;
        return Response.json({ ok: true, session: createdSession }, { status: 201 });
      }
      if (url.endsWith('/api/chat/sessions/sess-503-1/native-turn') && 'continue_goal' in body) {
        if (failStartContinue) {
          failStartContinue = false;
          return Response.json(
            { ok: false, error: 'continuation_backend_unavailable_503' },
            { status: 503 },
          );
        }
        continueGoal = body.continue_goal === true;
        return Response.json({ ok: true, continue_goal: continueGoal, reply_routes: [] }, { status: 200 });
      }
      if (url.endsWith('/api/chat/sessions/sess-503-1/native-turn')) {
        return Response.json({
          ok: true,
          session_id: 'sess-503-1',
          created: true,
          turn: { turn_id: 'turn-503-1', session_id: 'sess-503-1', status: 'running' },
        }, { status: 202 });
      }
    }
    if (url.includes('/api/chat/capabilities')) {
      return Response.json({
        ok: true,
        adapters: [
          { agent_id: 'pi', display_name: 'Pi', available: false, steering: true, managed_unrestricted_available: true, unavailable_reason: 'oar_read_only_unavailable' },
        ],
      });
    }
    if (url.includes('/turns/turn-503-1/events')) {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          streamControllerRef = controller;
          controller.enqueue(encoder.encode('id: 1\nevent: agent.phase\ndata: {"payload":{"label":"Bootstrapping first turn"}}\n\n'));
          controller.enqueue(encoder.encode('id: 2\nevent: answer.delta\ndata: {"payload":{"text":"First turn running"}}\n\n'));
        },
      });
      return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.includes('/api/chat/sessions/sess-503-1/native-turn?')) {
      return Response.json({
        ok: true,
        session_id: 'sess-503-1',
        managed_agent_id: 'bench',
        available: true,
        continue_goal: continueGoal,
        reply_routes: [],
      });
    }
    if (url.includes('/api/chat/sessions?goal_id=goal-503')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'goal-503',
        managed_agent_id: 'bench',
        goal_instance_id: null,
        sessions: created
          ? [{ ...createdSession, transcript_revision: turnCompleted ? 'rev-2' : 'rev-1', active_turn_id: turnCompleted ? null : 'turn-503-1' }]
          : [],
      });
    }
    if (url.includes('/api/chat/sessions/sess-503-1')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: { ...createdSession, transcript_revision: turnCompleted ? 'rev-2' : 'rev-1' },
        messages: turnCompleted
          ? [{ role: 'agent', text: 'First turn completed', message_id: 'm1', turn_id: 'turn-503-1' }]
          : [],
      });
    }
    return Response.json({ ok: true, tasks: [], observation: null });
  });

  const textOf = (node: unknown): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (!node || typeof node !== 'object') return '';
    const children = (node as { children?: unknown[] }).children;
    return Array.isArray(children) ? children.map(textOf).join('') : '';
  };

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal-503',
      agents: ['bench'],
      token: 'tok',
      directReader: true,
      active: true,
    }));
    await flush();
    await flush();
    await flush();
  });
  ctx.after(() => act(() => {
    if (streamControllerRef && !streamClosed) {
      streamClosed = true;
      streamControllerRef.close();
    }
    ui.unmount();
  }));

  // Default auto-continue is ON; clicking Start hits 503 on continue_goal and 202 on first turn.
  assert.equal(ui.root.findByProps({ 'data-managed-start-continue': 'true' }).props['aria-checked'], true);
  await act(async () => {
    ui.root.findByProps({ 'data-managed-start': 'true' }).props.onClick();
    await flush();
    await flush();
    await flush();
    await flush();
  });

  // 1. Both running first turn state AND specific 503 continuation error survive select(opened) + inspectManagedTurn.
  const liveBox = ui.root.findByProps({ 'data-live-turn': 'turn-503-1' });
  assert.match(textOf(liveBox), /Bootstrapping first turn/);
  assert.match(textOf(liveBox), /First turn running/);
  assert.ok(ui.root.findByProps({ 'data-original-composer-mode': 'steer' }));
  const continueToggle = ui.root.findByProps({ 'data-managed-continue': 'true' });
  assert.equal(continueToggle.props['aria-checked'], false);
  const startErrNode = ui.root.findByProps({ 'data-managed-start-continue-error': 'true' });
  assert.equal(startErrNode.props.role, 'alert');
  assert.match(textOf(startErrNode), /continuation_backend_unavailable_503/);

  // 2. Completing the first turn triggers a control re-read with continue_goal=false; error stays visible.
  turnCompleted = true;
  await act(async () => {
    streamControllerRef!.enqueue(encoder.encode('id: 3\nevent: turn.completed\ndata: {"payload":{"response":{"message":"First turn completed"}}}\n\n'));
    streamClosed = true;
    streamControllerRef!.close();
    await flush();
    await flush();
    await flush();
    await flush();
  });
  assert.equal(ui.root.findAllByProps({ 'data-live-turn': 'turn-503-1' }).length, 0);
  assert.match(textOf(ui.root.findByProps({ 'data-managed-start-continue-error': 'true' })), /continuation_backend_unavailable_503/);
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], false);

  // 3. Explicitly retrying/enabling continuation clears the error once continue_goal=true succeeds.
  await act(async () => {
    ui.root.findByProps({ 'data-managed-continue': 'true' }).props.onClick();
    await flush();
    await flush();
  });
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], true);
  assert.equal(ui.root.findAllByProps({ 'data-managed-start-continue-error': 'true' }).length, 0);
  assert.equal(ui.root.findByProps({ 'data-managed-controls': 'true' }).findAllByProps({ role: 'alert' }).length, 0);
  assert.equal(posts.length, 4);
});

test('OriginalConversations clears start-phase continuation error on session switch and when control readback confirms continue_goal=true', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  Object.assign(globalThis, { React });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://127.0.0.1:8796/') });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const encoder = new TextEncoder();
  const textOf = (node: unknown): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (!node || typeof node !== 'object') return '';
    const children = (node as { children?: unknown[] }).children;
    return Array.isArray(children) ? children.map(textOf).join('') : '';
  };

  // Part A: switching to another session clears/hides the start-phase continuation error.
  {
    let created = false;
    const sessA = {
      session_id: 'sess-fail-a',
      goal_id: 'goal-switch-503',
      managed_agent_id: 'bench',
      agent_id: 'pi',
      executor_endpoint_id: 'pi',
      goal_instance_id: null,
      channel_id: 'agent.bench',
      session_mode: 'managed_runtime',
      status: 'active',
      updated_at: '2026-12-11T07:10:00Z',
      transcript_revision: 'rev-a1',
    };
    const sessB = {
      session_id: 'sess-other-b',
      goal_id: 'goal-switch-503',
      managed_agent_id: 'bench',
      agent_id: 'pi',
      executor_endpoint_id: 'pi',
      goal_instance_id: null,
      channel_id: 'agent.bench',
      session_mode: 'managed_runtime',
      status: 'idle',
      updated_at: '2026-12-11T07:11:00Z',
      transcript_revision: 'rev-b1',
    };
    let streamA: ReadableStreamDefaultController<Uint8Array> | null = null;
    let streamAClosed = false;
    const fetchMock = ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        if (url.endsWith('/api/chat/sessions')) {
          created = true;
          return Response.json({ ok: true, session: sessA }, { status: 201 });
        }
        if (url.endsWith('/api/chat/sessions/sess-fail-a/native-turn') && 'continue_goal' in body) {
          return Response.json({ ok: false, error: 'continuation_write_rejected_503' }, { status: 503 });
        }
        if (url.endsWith('/api/chat/sessions/sess-fail-a/native-turn')) {
          return Response.json({
            ok: true,
            turn: { turn_id: 'turn-fail-a', session_id: 'sess-fail-a', status: 'running' },
          }, { status: 202 });
        }
      }
      if (url.includes('/api/chat/capabilities')) {
        return Response.json({
          ok: true,
          adapters: [{ agent_id: 'pi', display_name: 'Pi', available: false, steering: true, managed_unrestricted_available: true }],
        });
      }
      if (url.includes('/turns/turn-fail-a/events')) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            streamA = controller;
            controller.enqueue(encoder.encode('id: 1\nevent: agent.phase\ndata: {"payload":{"label":"Working"}}\n\n'));
          },
        });
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
      }
      if (url.includes('/native-turn?')) {
        const sid = url.includes('sess-other-b') ? 'sess-other-b' : 'sess-fail-a';
        return Response.json({ ok: true, session_id: sid, available: true, continue_goal: false, reply_routes: [] });
      }
      if (url.includes('/api/chat/sessions?goal_id=goal-switch-503')) {
        return Response.json({
          ok: true,
          schema_version: 'loopx_chat_session_list_v1',
          goal_id: 'goal-switch-503',
          managed_agent_id: 'bench',
          goal_instance_id: null,
          sessions: created ? [sessA, sessB] : [],
        });
      }
      if (url.includes('/api/chat/sessions/sess-fail-a')) {
        return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: sessA, messages: [] });
      }
      if (url.includes('/api/chat/sessions/sess-other-b')) {
        return Response.json({
          ok: true,
          schema_version: 'loopx_chat_store_v1',
          session: sessB,
          messages: [{ role: 'agent', text: 'Other session output', message_id: 'mb1', turn_id: 'tb1' }],
        });
      }
      return Response.json({ ok: true, tasks: [], observation: null });
    });

    let ui: ReturnType<typeof create> | null = null;
    try {
      await act(async () => {
        ui = create(React.createElement(OriginalConversations, {
          goalId: 'goal-switch-503',
          agents: ['bench'],
          token: 'tok',
          directReader: true,
          active: true,
        }));
        await flush();
        await flush();
        await flush();
      });
      await act(async () => {
        ui!.root.findByProps({ 'data-managed-start': 'true' }).props.onClick();
        await flush();
        await flush();
        await flush();
        await flush();
      });
      assert.ok(ui!.root.findByProps({ 'data-live-turn': 'turn-fail-a' }));
      assert.match(textOf(ui!.root.findByProps({ 'data-managed-start-continue-error': 'true' })), /continuation_write_rejected_503/);

      // Switch back to list and open sess-other-b -> start-phase continuation error must clear and stay hidden.
      const backBtn = ui!.root.findByProps({ className: 'original-selection' }).findByType('button');
      await act(async () => {
        backBtn.props.onClick();
        await flush();
        await flush();
      });
      assert.equal(ui!.root.findAllByProps({ 'data-managed-start-continue-error': 'true' }).length, 0);
      const rows = ui!.root.findAllByProps({ className: 'goal-files-row' });
      assert.equal(rows.length, 2);
      await act(async () => {
        rows[1]!.props.onClick();
        await flush();
        await flush();
        await flush();
      });
      assert.equal(ui!.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], false);
      assert.equal(ui!.root.findAllByProps({ 'data-managed-start-continue-error': 'true' }).length, 0);
      assert.equal(ui!.root.findByProps({ 'data-managed-controls': 'true' }).findAllByProps({ role: 'alert' }).length, 0);
    } finally {
      await act(async () => {
        if (streamA && !streamAClosed) {
          streamAClosed = true;
          streamA.close();
        }
        ui?.unmount();
      });
      fetchMock.mock.restore();
    }
  }

  // Part B: control readback confirming continue_goal=true clears the start-phase continuation error.
  {
    let created = false;
    let continueGoalReadback = false;
    let streamC: ReadableStreamDefaultController<Uint8Array> | null = null;
    let streamCClosed = false;
    const sessC = {
      session_id: 'sess-readback-c',
      goal_id: 'goal-readback-503',
      managed_agent_id: 'bench',
      agent_id: 'pi',
      executor_endpoint_id: 'pi',
      goal_instance_id: null,
      channel_id: 'agent.bench',
      session_mode: 'managed_runtime',
      status: 'active',
      updated_at: '2026-12-11T07:12:00Z',
      transcript_revision: 'rev-c1',
    };
    const fetchMock = ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        if (url.endsWith('/api/chat/sessions')) {
          created = true;
          return Response.json({ ok: true, session: sessC }, { status: 201 });
        }
        if (url.endsWith('/api/chat/sessions/sess-readback-c/native-turn') && 'continue_goal' in body) {
          return Response.json({ ok: false, error: 'continuation_delayed_503' }, { status: 503 });
        }
        if (url.endsWith('/api/chat/sessions/sess-readback-c/native-turn')) {
          return Response.json({
            ok: true,
            turn: { turn_id: 'turn-readback-c', session_id: 'sess-readback-c', status: 'running' },
          }, { status: 202 });
        }
      }
      if (url.includes('/api/chat/capabilities')) {
        return Response.json({
          ok: true,
          adapters: [{ agent_id: 'pi', display_name: 'Pi', available: false, steering: true, managed_unrestricted_available: true }],
        });
      }
      if (url.includes('/turns/turn-readback-c/events')) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            streamC = controller;
            controller.enqueue(encoder.encode('id: 1\nevent: agent.phase\ndata: {"payload":{"label":"Running"}}\n\n'));
          },
        });
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
      }
      if (url.includes('/api/chat/sessions/sess-readback-c/native-turn?')) {
        return Response.json({
          ok: true,
          session_id: 'sess-readback-c',
          available: true,
          continue_goal: continueGoalReadback,
          reply_routes: [],
        });
      }
      if (url.includes('/api/chat/sessions?goal_id=goal-readback-503')) {
        return Response.json({
          ok: true,
          schema_version: 'loopx_chat_session_list_v1',
          goal_id: 'goal-readback-503',
          managed_agent_id: 'bench',
          goal_instance_id: null,
          sessions: created ? [sessC] : [],
        });
      }
      if (url.includes('/api/chat/sessions/sess-readback-c')) {
        return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: sessC, messages: [] });
      }
      return Response.json({ ok: true, tasks: [], observation: null });
    });

    let ui: ReturnType<typeof create> | null = null;
    try {
      await act(async () => {
        ui = create(React.createElement(OriginalConversations, {
          goalId: 'goal-readback-503',
          agents: ['bench'],
          token: 'tok',
          directReader: true,
          active: true,
        }));
        await flush();
        await flush();
        await flush();
      });
      await act(async () => {
        ui!.root.findByProps({ 'data-managed-start': 'true' }).props.onClick();
        await flush();
        await flush();
        await flush();
        await flush();
      });
      assert.ok(ui!.root.findByProps({ 'data-live-turn': 'turn-readback-c' }));
      assert.match(textOf(ui!.root.findByProps({ 'data-managed-start-continue-error': 'true' })), /continuation_delayed_503/);

      // Subsequent control readback confirms continue_goal=true -> error clears automatically.
      continueGoalReadback = true;
      await act(async () => {
        streamC!.enqueue(encoder.encode('id: 2\nevent: turn.completed\ndata: {"payload":{"response":{"message":"Done"}}}\n\n'));
        streamCClosed = true;
        streamC!.close();
        await flush();
        await flush();
        await flush();
        await flush();
      });
      assert.equal(ui!.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], true);
      assert.equal(ui!.root.findAllByProps({ 'data-managed-start-continue-error': 'true' }).length, 0);
      assert.equal(ui!.root.findByProps({ 'data-managed-controls': 'true' }).findAllByProps({ role: 'alert' }).length, 0);
    } finally {
      await act(async () => {
        if (streamC && !streamCClosed) {
          streamCClosed = true;
          streamC.close();
        }
        ui?.unmount();
      });
      fetchMock.mock.restore();
    }
  }
});
