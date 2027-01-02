import assert from 'node:assert/strict';
import test from 'node:test';
import {
  OriginalSessionUnavailableError,
  OriginalTaskDeclined,
  formatManagedOriginalLabel,
  originalConversations, managedSidebarSessions,
  readManagedDirectory,
  originalHistory,
  probeOriginalConversations,
  readOriginalHistory,
  originalOarStatus,
  originalTaskTurn,
} from '../src/loopx/original-conversations.js';
import { parseLoopxStatus } from '../src/loopx/status.js';
import { t } from '../src/i18n/index.js';
import { openOriginalTools } from './popover-test-utils';

const session = { session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer', agent_id: 'codex',
  goal_instance_id: 'lifetime', channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'active' };
const directory = { ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'goal',
  managed_agent_id: 'writer', goal_instance_id: 'lifetime', sessions: [{ ...session, session_id: 'first' }, session] };
const snapshot = { ok: true, schema_version: 'loopx_chat_store_v1', session,
  messages: [{ role: 'user', text: 'Only the selected history', message_id: 'm' }] };
const target = { goalId: 'goal', agentId: 'writer', instance: 'lifetime', sessionId: 'second', updatedAt: null };
const signal = new AbortController().signal;

test('managed session labels use friendly executor names and preserve custom member roles', () => {
  assert.equal(formatManagedOriginalLabel({ agentId: 'antigravity', executorId: 'codex' }),
    t('loopx.original.managedSessionNamed', 'Codex'));
  assert.equal(formatManagedOriginalLabel({ agentId: 'release-reviewer', executorId: 'codex' }),
    'release-reviewer · Codex');
  assert.equal(formatManagedOriginalLabel({ agentId: 'writer', executorId: 'claude-code' }, [
    { id: 'claude-code', label: 'Claude Enterprise' },
  ]), 'writer · Claude Enterprise');
});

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
  assert.deepEqual(reads, ['/api/loopx/api/chat/sessions?goal_id=goal&managed_agent_id=writer&session_id=second',
    '/api/loopx/api/chat/sessions/second']);
});

test('the managed directory preserves continue_goal on every row, not only the selected session', async t => {
  const { readManagedDirectory } = await import('../src/loopx/original-conversations.js');
  t.mock.method(globalThis, 'fetch', async () => Response.json({
    ...directory,
    sessions: [
      { ...session, session_id: 'auto', continue_goal: true },
      { ...session, session_id: 'paused', continue_goal: false },
      { ...session, session_id: 'legacy' },
      { ...session, session_id: 'malformed', continue_goal: 'false' },
    ],
  }));
  const { rows } = await readManagedDirectory('goal', 'writer', undefined, signal);
  assert.deepEqual(rows.map(row => [row.sessionId, row.continueGoal]), [
    ['auto', true], ['paused', undefined], ['legacy', undefined], ['malformed', undefined],
  ]);
});

test('an older Core can reject the selector, but access errors do not widen the directory request', async t => {
  const reads: string[] = [];
  let status = 400;
  t.mock.method(globalThis, 'fetch', async (url: string) => {
    reads.push(url);
    if (url.includes('session_id=')) return new Response('', { status });
    return Response.json(url.includes('?') ? directory : snapshot);
  });
  const scope = '/api/loopx/api/chat/sessions?goal_id=goal&managed_agent_id=writer';
  assert.equal((await originalHistory(target, undefined, signal)).length, 1);
  assert.deepEqual(reads, [scope + '&session_id=second', scope, '/api/loopx/api/chat/sessions/second']);
  status = 403;
  reads.length = 0;
  await assert.rejects(originalHistory(target, undefined, signal));
  assert.deepEqual(reads, [scope + '&session_id=second']);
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
    session_id: 'managed-new-1', status: 'ready', updated_at: 'created',
    managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: 'unrestricted_explicit' },
    agent_id: 'agy-cli',
    executor_endpoint_id: 'agy-cli', agent_model_id: 'native', agent_reasoning_effort: 'high',
    transcript_revision: 'rev0',
  };

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url === '/api/loopx/api/chat/sessions') {
        created = true;
        return Response.json({ ok: true, resumed: false, session: openedSession }, { status: 201 });
      }
      if (url === '/api/loopx/api/chat/sessions/managed-new-1/native-turn') {
        if ('continue_goal' in body) {
          return Response.json({ ok: true, session_id: 'managed-new-1', managed_agent_id: 'writer', continue_goal: body.continue_goal === true, reply_routes: [] }, { status: 200 });
        }
        return Response.json({
          ok: true,
          session_id: 'managed-new-1',
          created: true,
          turn: { turn_id: 'turn-launch-1', session_id: 'managed-new-1', status: 'running',
            client_turn_id: 'managed.' + body.operation_id, origin: 'native_loopx', loopx_execution: true,
            loopx_request: { operation: 'native_turn', todo_id: null, actor: {
              goal_id: 'goal', goal_instance_id: 'lifetime', agent_id: 'writer', session_id: 'managed-new-1',
            } },
          },
        }, { status: 202 });
      }
    }
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [
      { agent: 'agy', goalAgentId: 'agy-cli', reviewedLaunch: { executorId: 'agy-cli' }, available: true },
    ] });
    if (url === '/api/agents/agy/models?refresh=1') return Response.json([
      { id: 'native', label: 'Native', efforts: ['medium', 'high'] },
    ]);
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
  const menu = (label: string) => ui.root.findAllByType(Popover).find(p => p.props.label === label)!;
  const picker = menu(t('loopx.original.executor'));
  const options = picker.props.children(() => {});
  assert.equal(options[0].props.disabled, true);
  assert.equal(options[1].props['aria-checked'], true);
  assert.equal(options[2].props.disabled, false);
  const executor = options.find((option: React.ReactElement) => option.key === 'agy-cli');
  assert.ok(executor && !executor.props.disabled);
  await act(async () => { executor.props.onClick(); });
  await act(async () => { menu(t('loopx.goal.model')).findByType('button').props.onClick(); });
  const high = ui.root.findAllByProps({ role: 'menuitemradio' }).find(row =>
    row.findAllByType('span').some(s => s.children.includes('Native · high')));
  assert.ok(high);
  await act(async () => high.props.onClick());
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
  assert.deepEqual(posts[0]!.body, { goal_id: 'goal', managed_agent_id: 'writer', agent_id: 'agy-cli', mode: 'new',
    agent_model_id: 'native', agent_reasoning_effort: 'high',
    if_no_managed_session: { goal_instance_id: 'lifetime', subscription_slot: null } });
  assert.equal(posts[1]!.url, '/api/loopx/api/chat/sessions/managed-new-1/native-turn');
  assert.equal(posts[1]!.body.agent_id, 'writer');
  assert.equal(typeof posts[1]!.body.operation_id, 'string');
  await openOriginalTools(ui);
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
  let inspection: 'ok' | 'missing' | 'different' = 'ok';
  const encoder = new TextEncoder();
  const posts: { url: string; body: Record<string, unknown> }[] = [];

  const liveSession = { ...session, steering: true, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev1' };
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
          ok: true, session_id: 'second', managed_agent_id: 'writer',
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
        return Response.json({ ok: true, session_id: 'second', client_ingress_id: body.client_ingress_id,
          turn_id: 'turn-live-99', status: 'delivered', created: true });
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
      if (inspection === 'missing') return new Response('', { status: 503 });
      return Response.json({
        ok: true,
        session_id: inspection === 'different' ? 'other' : 'second',
        managed_agent_id: 'writer',
        available: true,
        continuation: posts.length ? null : {state: 'admission_failed', checked_at_ms: Date.now()},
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
        : [
            { role: 'user', text: 'Initial prompt', message_id: 'm1', turn_id: 't0' },
            { role: 'user', text: 'LoopX 推进一次 LoopX 任务。', origin: 'native_loopx', message_id: 'm-native', turn_id: 't-native' },
          ],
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
  const nativeRow = ui.root.findByProps({ 'data-original-system-turn': 'native_loopx' });
  assert.match(nativeRow.props.className, /original-loopx-system-turn/);
  assert.equal(nativeRow.findAllByProps({ className: 'original-loopx-system' }).length, 1);
  assert.equal(nativeRow.findAllByProps({ className: 'bubble' }).length, 0,
    'automated LoopX wake-ups must not use the human message bubble');
  assert.match(textOf(nativeRow), /∞LoopX/);
  assert.match(textOf(nativeRow), /LoopX 推进一次 LoopX 任务/);
  assert.equal(ui.root.findAllByProps({ className: 'bubble' }).length, 1,
    'the genuine human prompt keeps its bubble');
  await openOriginalTools(ui);
  // Recheck is one guarded advance. A refusal must never rewrite the routes or re-enable a paused loop.
  failNextAdvance = true;
  const note = ui.root.findByProps({ className: 'original-continuation-note' });
  await act(async () => { note.findByType('button').props.onClick(); await flush(); });
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0]!.body, { agent_id: 'writer', operation_id: posts[0]!.body.operation_id, owner_wake: true });
  assert.ok(posts[0]!.body.operation_id);
  assert.match(textOf(ui.root.findByProps({ role: 'alert' })), /quota_paused/);

  const routeTags = ui.root.findByProps({ 'data-managed-routes': 'true' });
  assert.match(textOf(routeTags), /group_a/);
  assert.match(textOf(routeTags), /group_b/);
  const toggleBtn = () => ui.root.findByProps({ 'data-managed-continue': 'true' });
  const headerBtn = () => ui.root.findByProps({ 'data-managed-header-autocontinue': 'true' });
  assert.equal(toggleBtn().props['aria-checked'], true);
  assert.equal(headerBtn().props['aria-checked'], true);
  assert.match(String(headerBtn().props.className), /is-autocontinue/);

  // Toggle auto-continue OFF then ON: preserves reply_routes ['group_a', 'group_b'].
  await act(async () => { toggleBtn().props.onClick(); await flush(); });
  assert.equal(toggleBtn().props['aria-checked'], false);
  assert.equal(headerBtn().props['aria-checked'], false);
  assert.match(String(headerBtn().props.className), /is-paused/);
  await act(async () => { headerBtn().props.onClick(); await flush(); });
  assert.equal(toggleBtn().props['aria-checked'], true);
  assert.equal(headerBtn().props['aria-checked'], true);
  const reenablePost = posts.at(-1)!;
  assert.deepEqual(reenablePost.body, { agent_id: 'writer', continue_goal: true, reply_routes: ['group_a', 'group_b'] });

  // 2. Transient refusal on advance shows inline alert without losing transcript.
  failNextAdvance = true;
  await act(async () => { ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick(); await flush(); });
  assert.match(textOf(ui.root.findByProps({ role: 'alert' })), /quota_paused/);
  assert.equal(ui.root.findAll(node => node.type === 'li').length, 2, 'both human and quiet system rows remain visible');

  // 3. A live turn can be stopped even if its separate continuation read fails.
  inspection = 'missing';
  await openOriginalTools(ui);
  await act(async () => {
    ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick();
    await flush();
    await flush();
    await flush();
  });
  const liveBox = ui.root.findByProps({ 'data-live-turn': 'turn-live-99' });
  assert.match(textOf(liveBox), /Running tests/);
  assert.match(textOf(liveBox), /Streaming partial output/);

  const stop = () => ui.root.findByProps({ className: 'ghost original-managed-stop' });
  const recheck = () => ui.root.findByProps({ 'data-managed-inspect': 'true' });
  const writes = posts.length;
  for (const next of ['different', 'ok'] as const) {
    await openOriginalTools(ui);
    assert.equal(stop().props.disabled, false);
    assert.equal(ui.root.findAllByProps({ 'data-managed-continue': 'true' }).length, 0);
    assert.equal(ui.root.findAllByProps({ 'data-managed-advance': 'true' }).length, 0);
    inspection = next;
    await act(async () => { recheck().props.onClick(); await flush(); });
  }
  assert.equal(posts.length, writes, 'retry reads state without starting or reconfiguring work');
  assert.equal(ui.root.findAllByProps({ 'data-managed-inspect': 'true' }).length, 0);
  assert.equal(toggleBtn().props['aria-checked'], true);
  assert.equal(toggleBtn().props.disabled, false, 'pausing is allowed during a live turn');
  await act(async () => { toggleBtn().props.onClick(); await flush(); });
  assert.equal(toggleBtn().props['aria-checked'], false);
  assert.equal(toggleBtn().props.disabled, true, 'Core cannot enroll a busy session');
  assert.equal(toggleBtn().props.title, t('loopx.original.enableAfterTurn'));
  await act(async () => { toggleBtn().props.onClick(); await flush(); });
  assert.equal(posts.length, writes + 1);
  assert.equal(stop().props.disabled, false);
  assert.deepEqual(posts.at(-1)?.body, { agent_id: 'writer', continue_goal: false });

  // 4. Composer stays queue-first with no steer-default mark; the empty running slot keeps the
  //    Stop control (PR C). Typing mounts the canonical per-turn SplitSendButton chevron, and
  //    Cmd+Enter retains the power-user steering path for /turns/:tid/steer.
  assert.ok(ui.root.findByProps({ 'data-original-composer-mode': 'queue' }));
  assert.ok(ui.root.findByProps({ className: 'ghost original-managed-stop' }));
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-steer': 'true' }).length, 0);
  const textarea = ui.root.findByType('textarea');
  await act(async () => { textarea.props.onChange({ target: { value: 'Prioritize regression tests' } }); });
  assert.ok(ui.root.findByProps({ className: 'split-send-toggle' }),
    'a session-projected steering turn exposes the split chevron once there is draft content');
  await act(async () => {
    textarea.props.onKeyDown({ key: 'Enter', metaKey: true, shiftKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {} });
    await flush();
  });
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
  await openOriginalTools(ui);
  assert.equal(toggleBtn().props.disabled, false);
  assert.equal(toggleBtn().props.title, undefined);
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
        ok: true, session_id: 'sess-two', managed_agent_id: 'writer',
        continue_goal: true,
        reply_routes: [],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/native-turn?')) {
      const sid = url.includes('sess-two') ? 'sess-two' : 'sess-one';
      return new Response(JSON.stringify({
        ok: true,
        session_id: sid, managed_agent_id: 'writer',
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

  // Back navigation stays above the transcript; the collapsed technical drawer stays below it.
  const reader = ui.root.findByProps({ className: 'goal-files-reader' });
  const childIndex = (className: string) => reader.children
    .findIndex(child => typeof child !== 'string' && child.props?.className === className);
  assert.ok(childIndex('original-session-nav') >= 0);
  assert.ok(childIndex('original-session-nav') < childIndex('original-messages'));
  assert.equal(childIndex('original-selection'), -1, 'technical details no longer dangle below the stream');
  await openOriginalTools(ui);
  assert.ok(ui.root.findByProps({ 'data-managed-controls': 'true' })
    .findByProps({ className: 'original-selection' }));
  assert.equal(reader.findByProps({ className: 'original-selection' }).findByType('details').props.open, undefined);

  // 2. Trigger delayed advance on sess-one -> controls become busy while in-flight.
  await act(async () => {
    ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick();
    await flush();
  });
  await openOriginalTools(ui);
  assert.equal(ui.root.findByProps({ 'data-managed-advance': 'true' }).props.disabled, true);
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props.disabled, true);

  // 3. Click Back and switch to sess-two while sess-one's advance is still pending.
  const backButton = ui.root.findByProps({ className: 'original-session-nav' }).findByType('button');
  await act(async () => { backButton.props.onClick(); await flush(); await flush(); });
  assert.equal(abortedFirstAdvance, true, 'switching back must abort in-flight sess-one request');

  const secondRow = ui.root.findAllByProps({ className: 'goal-files-row' })[1]!;
  await act(async () => { secondRow.props.onClick(); await flush(); await flush(); });

  // 4. sess-two loads available=true with advance and auto-continue immediately enabled & operable.
  await openOriginalTools(ui);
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
      : Response.json({ ok: true, session_id: 'second', managed_agent_id: 'writer', continue_goal: true, reply_route: 'updates' });
  });
  await configureManagedContinuation(target, undefined, signal, { continueGoal: true, replyRoutes: ['updates', 'reports'] });
  assert.deepEqual(paths, Array(2).fill('/api/hosts/studio/proxy/loopx/api/chat/sessions/second/native-turn'));
});

test('normalizeAgentIdDraft matches Core agent registration token rules', async () => {
  const { normalizeAgentIdDraft } = await import('../src/loopx/original-conversations.js');
  assert.equal(normalizeAgentIdDraft('  Bench Pi  '), 'bench-pi');
  assert.equal(normalizeAgentIdDraft('worker_01:v2@host.local'), 'worker_01:v2@host.local');
  assert.equal(normalizeAgentIdDraft('123-starts-digit'), null);
  assert.equal(normalizeAgentIdDraft('../escape'), null);
  assert.equal(normalizeAgentIdDraft('a,b'), null);
  assert.equal(normalizeAgentIdDraft('   '), null);
  assert.equal(normalizeAgentIdDraft('a' + 'b'.repeat(80)), null);
});

for (const launch of ['continue', 'once', 'rejected']) test(
  'OriginalConversations registers and starts an employee with continuation ' + launch, async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { t: tr } = await import('../src/i18n');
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
  let changedCalls = 0;

  const newSession = {
    ...session,
    session_id: 'managed-bench-pi-1', status: 'ready', updated_at: 'created',
    managed_agent_id: 'bench-pi',
    channel_id: 'agent.bench-pi',
    agent_id: 'codex',
    executor_endpoint_id: 'codex',
    transcript_revision: 'rev-bp-1',
  };

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url === '/api/loopx/api/chat/goals/agents') {
        return Response.json({
          ok: true,
          schema_version: 'loopx_chat_goal_agent_register_v1',
          goal_id: 'goal',
          agent_id: 'bench-pi',
          registered_agents: ['writer', 'bench-pi'],
          changed: true,
          written: true,
        }, { status: 201 });
      }
      if (url === '/api/loopx/api/chat/sessions') {
        return Response.json({ ok: true, resumed: false, session: newSession }, { status: 201 });
      }
      if (url === '/api/loopx/api/chat/sessions/managed-bench-pi-1/native-turn') {
        if ('continue_goal' in body) {
          if (launch === 'rejected') return Response.json({ error: 'Cannot arm this session' }, { status: 409 });
          return Response.json({ ok: true, session_id: 'managed-bench-pi-1', managed_agent_id: 'bench-pi', continue_goal: body.continue_goal, reply_routes: [] });
        }
        return Response.json({
          ok: true,
          session_id: 'managed-bench-pi-1',
          created: true,
          turn: { turn_id: 'turn-bp-1', session_id: 'managed-bench-pi-1', status: 'running',
            client_turn_id: 'managed.' + body.operation_id, origin: 'native_loopx', loopx_execution: true,
            loopx_request: { operation: 'native_turn', todo_id: null, actor: {
              goal_id: 'goal', goal_instance_id: 'lifetime', agent_id: 'bench-pi', session_id: 'managed-bench-pi-1',
            } },
          },
        }, { status: 202 });
      }
    }
    if (url === '/api/loopx/api/chat/capabilities') {
      return Response.json({
        ok: true,
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: true, steering: true },
          { agent_id: 'agy-cli', display_name: 'AGY CLI', available: true, steering: true },
        ],
      });
    }
    if (url.includes('/events')) {
      const encoder = new TextEncoder();
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode('id: 1\nevent: turn.completed\ndata: {"payload":{"response":{"message":"Bench Pi booted"}}}\n\n'));
          controller.close();
        },
      });
      return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'managed-bench-pi-1', goal_id: 'goal', managed_agent_id: 'bench-pi', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('/native-turn?')) {
      return Response.json({ ok: true, session_id: 'managed-bench-pi-1', managed_agent_id: 'bench-pi', available: true, continue_goal: launch === 'continue', reply_routes: [] });
    }
    if (url.includes('/api/loopx/api/chat/sessions/managed-bench-pi-1')) {
      return Response.json({
        ...snapshot,
        session: newSession,
        messages: [{ role: 'agent', text: 'Bench Pi booted', message_id: 'm-bp-1', turn_id: 'turn-bp-1' }],
      });
    }
    if (url.includes('managed_agent_id=bench-pi')) {
      return Response.json({ ...directory, managed_agent_id: 'bench-pi',
        sessions: posts.some(p => p.url.endsWith('/sessions')) ? [{
          ...newSession, continue_goal: launch === 'continue' && posts.some(p => p.url.endsWith('/native-turn')),
        }] : [] });
    }
    return Response.json({ ...directory, sessions: [] });
  });

  let ui!: ReturnType<typeof create>;
  try {
    await act(async () => {
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: ['writer'],
        token: 'tok',
        directReader: true,
        onAgentsChanged: () => { changedCalls += 1; },
      }));
      await flush();
      await flush();
    });

    // Open inline register form.
    const openBtn = ui.root.findByProps({ 'data-register-agent-open': 'true' });
    await act(async () => { openBtn.props.onClick(); await flush(); await flush(); });

    const toggle = ui.root.findByProps({ 'data-register-agent-form': 'true' })
      .findByProps({ 'data-managed-start-continue': 'true' });
    assert.equal(toggle.props['aria-checked'], true);
    if (launch === 'once') await act(async () => toggle.props.onClick());

    // Type new agent_id and submit Register & start.
    const input = ui.root.findByProps({ 'data-register-agent-input': 'true' });
    await act(async () => { input.props.onChange({ target: { value: 'Bench Pi' } }); });

    const form = ui.root.findByProps({ 'data-register-agent-form': 'true' });
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
      await flush();
      await flush();
      await flush();
    });

    assert.equal(changedCalls, 1, 'onAgentsChanged fires after Core confirms registration');
    assert.deepEqual(posts.map(p => p.url), [
      '/api/loopx/api/chat/goals/agents',
      '/api/loopx/api/chat/sessions',
      '/api/loopx/api/chat/sessions/managed-bench-pi-1/native-turn',
    ]);
    assert.deepEqual(posts[0]!.body, { goal_id: 'goal', agent_id: 'bench-pi', require_new: true });
    assert.equal(posts[1]!.body.managed_agent_id, 'bench-pi');
    assert.deepEqual(posts[1]!.body.if_no_managed_session, { goal_instance_id: 'lifetime', subscription_slot: null });
    if (launch !== 'once') assert.deepEqual(posts[2]!.body, { agent_id: 'bench-pi', continue_goal: true, if_session_updated_at: 'created' });
    assert.equal('operation_id' in posts.at(-1)!.body, launch === 'once');
    assert.equal(JSON.stringify(ui.toJSON()).includes(tr('loopx.original.launchChanged')), launch === 'rejected');
    assert.equal(posts[1]!.body.agent_id, 'codex');

    const rendered = JSON.stringify(ui.toJSON());
    assert.ok(rendered.includes('bench-pi'), 'newly registered agent chip is visible');
    assert.ok(rendered.includes('Bench Pi booted'), 'launched managed session history is visible');
    assert.equal(ui.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 0, 'form closes after success');
  } finally {
    await act(async () => ui?.unmount());
  }
});

test('OriginalConversations handles register validation, server 409, partial launch failure, empty Goal, and stopped/read-only hiding', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { t: tr } = await import('../src/i18n');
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
  const posts: string[] = [];
  let mode: 'conflict' | 'launch-fail' | 'empty-register-only' = 'conflict';
  let changedCalls = 0;

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') {
      posts.push(url);
      if (url === '/api/loopx/api/chat/goals/agents') {
        if (mode === 'conflict') {
          return Response.json({
            ok: false,
            schema_version: 'loopx_chat_goal_agent_register_v1',
            goal_id: 'goal',
            error_kind: 'agent_identity_already_registered',
            error: 'already registered',
            registered_agents: ['writer', 'taken-peer'],
          }, { status: 409 });
        }
        const body = JSON.parse(String(init.body ?? '{}')) as { agent_id: string };
        return Response.json({
          ok: true,
          schema_version: 'loopx_chat_goal_agent_register_v1',
          goal_id: 'goal',
          agent_id: body.agent_id,
          registered_agents: mode === 'empty-register-only' ? [body.agent_id] : ['writer', body.agent_id],
          changed: true,
          written: true,
        }, { status: 201 });
      }
      if (url === '/api/loopx/api/chat/sessions') {
        return Response.json({ ok: false, error: 'Project root unavailable on host' }, { status: 424 });
      }
    }
    if (url === '/api/loopx/api/chat/capabilities') {
      return Response.json({ ok: true, adapters: [{ agent_id: 'codex', display_name: 'Codex', available: true }] });
    }
    const queriedAgent = new URL(url, 'http://127.0.0.1:8796').searchParams.get('managed_agent_id') ?? 'writer';
    return Response.json({ ...directory, managed_agent_id: queriedAgent, sessions: [] });
  });

  let ui!: ReturnType<typeof create>;
  try {
    // 1. Stopped Goal and read-only viewer never show the register button.
    await act(async () => {
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: ['writer'],
        token: 'tok',
        directReader: true,
        goalStopped: true,
      }));
      await flush();
    });
    assert.equal(ui.root.findAllByProps({ 'data-register-agent-open': 'true' }).length, 0);

    await act(async () => {
      ui.unmount();
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: ['writer'],
        token: 'tok',
        directReader: false,
      }));
      await flush();
    });
    assert.equal(ui.root.findAllByProps({ 'data-register-agent-open': 'true' }).length, 0);

    // 2. Server 409 conflict stays in form with duplicate alert and does NOT call /sessions.
    await act(async () => {
      ui.unmount();
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: ['writer'],
        token: 'tok',
        directReader: true,
        onAgentsChanged: () => { changedCalls += 1; },
      }));
      await flush();
      await flush();
    });
    await act(async () => { ui.root.findByProps({ 'data-register-agent-open': 'true' }).props.onClick(); await flush(); });
    await act(async () => { ui.root.findByProps({ 'data-register-agent-input': 'true' }).props.onChange({ target: { value: 'taken-peer' } }); });
    await act(async () => { await ui.root.findByProps({ 'data-register-agent-form': 'true' }).props.onSubmit({ preventDefault() {} }); await flush(); });
    assert.deepEqual(posts, ['/api/loopx/api/chat/goals/agents']);
    assert.equal(ui.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 1);
    assert.ok(JSON.stringify(ui.toJSON()).includes(tr('loopx.original.registerAgentDuplicate')));

    assert.equal(changedCalls, 1, 'a duplicate refreshes the roster without claiming the member');

    // 3. Register succeeds + startManagedSession fails (424) -> keeps newly registered agent selected and shows exact launch error.
    mode = 'launch-fail';
    posts.length = 0;
    await act(async () => { ui.root.findByProps({ 'data-register-agent-input': 'true' }).props.onChange({ target: { value: 'fresh-peer' } }); });
    await act(async () => { await ui.root.findByProps({ 'data-register-agent-form': 'true' }).props.onSubmit({ preventDefault() {} }); await flush(); await flush(); });
    assert.equal(changedCalls, 2);
    assert.equal(ui.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 0);
    const partialJson = JSON.stringify(ui.toJSON());
    assert.ok(partialJson.includes('fresh-peer'), 'newly registered agent stays visible even when session launch fails');
    assert.ok(partialJson.includes('Project root unavailable on host'), 'launch failure is surfaced honestly');

    // 4. Empty Goal (agents: []) supports Register-only flow cleanly.
    mode = 'empty-register-only';
    posts.length = 0;
    await act(async () => {
      ui.unmount();
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal',
        agents: [],
        token: 'tok',
        directReader: true,
        onAgentsChanged: () => { changedCalls += 1; },
      }));
      await flush();
    });
    await act(async () => { ui.root.findByProps({ 'data-register-agent-open': 'true' }).props.onClick(); await flush(); });
    await act(async () => { ui.root.findByProps({ 'data-register-agent-input': 'true' }).props.onChange({ target: { value: 'first-worker' } }); });
    await act(async () => { await ui.root.findByProps({ 'data-register-agent-submit': 'register' }).props.onClick(); await flush(); await flush(); });
    assert.deepEqual(posts, ['/api/loopx/api/chat/goals/agents']);
    assert.equal(changedCalls, 3);
    assert.ok(JSON.stringify(ui.toJSON()).includes('first-worker'));
    await act(async () => ui.update(React.createElement(OriginalConversations, {
      goalId: 'goal', agents: [], token: 'tok', directReader: true,
    })));
    assert.equal(JSON.stringify(ui.toJSON()).includes('first-worker'), false, 'a fresh roster supersedes the receipt');
    assert.equal(ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
  } finally {
    await act(async () => ui?.unmount());
  }
});

test('open the exact registered history in one GET and keep revision polls metadata only', async t => {
  const row = { ...session, transcript_revision: 'v1' };
  const reads: (string | null)[] = [];
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, '/api/loopx/api/chat/sessions?goal_id=goal&managed_agent_id=writer&session_id=second');
    assert.equal(init.method ?? 'GET', 'GET');
    const preference = new Headers(init.headers).get('X-LoopX-Managed-History');
    reads.push(preference);
    return Response.json({ ...directory, sessions: [row], ...(preference ? { history: snapshot } : {}) });
  });
  const loaded = await readOriginalHistory(target, 'test', signal);
  assert.deepEqual(loaded?.messages.map(m => m.text), ['Only the selected history']);
  assert.equal(loaded?.transcriptRevision, 'v1');
  assert.equal(await readOriginalHistory(target, 'test', signal, loaded?.transcriptRevision), null);
  assert.deepEqual(reads, ['"lifetime"', null]);
});

test('reject mismatched inline history without fetching another transcript', async t => {
  const replies = [
    { ...directory, sessions: [], history: snapshot },
    ...[null, { ...snapshot, ok: false }, { ...snapshot, messages: null },
      ...[{ session_id: 'first' }, { goal_instance_id: 'old' }, { managed_agent_id: 'other' },
        { status: 'closed' }, { channel_id: 'manager' }, { goal_id: 'other' }].map(change =>
        ({ ...snapshot, session: { ...session, ...change } })),
    ].map(history => ({ ...directory, sessions: [session], history })),
  ];
  for (const reply of replies) {
    const read = t.mock.method(globalThis, 'fetch', async () => Response.json(reply));
    await assert.rejects(originalHistory(target, 'test', signal), OriginalSessionUnavailableError);
    assert.equal(read.mock.callCount(), 1);
    read.mock.restore();
  }
});

test('an explicit executor or subscription requires a separate binding check before history', async t => {
  const headers: (string | null)[] = [];
  t.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
    headers.push(new Headers(init.headers).get('X-LoopX-Managed-History'));
    return Response.json(directory);
  });
  for (const binding of [{ executorId: 'other' }, { subscriptionSlot: 'other' }]) {
    await assert.rejects(originalHistory({ ...target, ...binding }, 'test', signal), OriginalSessionUnavailableError);
  }
  assert.deepEqual(headers, [null, null]);
});

test('the sidebar verifies each member once for bound and unbound receivers without reading transcripts', async t => {
  const requests: string[] = [];
  const index = { ...directory, sessions: [
    ...directory.sessions, { ...session, session_id: 'old', goal_instance_id: 'stale' },
    { ...session, session_id: 'closed', status: 'closed', managed_agent_id: 'reader' },
    { ...session, managed_agent_id: 'unknown' }, { ...session, goal_id: 'other' },
  ] };
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(init.method ?? 'GET', 'GET');
    requests.push(url);
    return Response.json(requests.length === 1 ? index : directory);
  });
  const rows = await managedSidebarSessions('goal', ['reader', 'writer'], 'owner', signal);
  assert.deepEqual(rows.map(row => [row.sessionId, row.agentId, row.instance]), [
    ['first', 'writer', 'lifetime'], ['second', 'writer', 'lifetime'],
  ]);
  assert.deepEqual(requests, ['/api/loopx/api/chat/sessions?goal_id=goal',
    '/api/loopx/api/chat/sessions?goal_id=goal&managed_agent_id=writer']);
});

test('an explicit original cannot drift to the sole remaining agent', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    reads.push(url);
    if (url.includes('managed_agent_id=editor')) return Response.json({
      ...directory, managed_agent_id: 'editor',
      sessions: [{ ...session, session_id: 'other', managed_agent_id: 'editor', channel_id: 'agent.editor' }],
    });
    if (url.includes('managed_agent_id=writer')) return Response.json(directory);
    return url.endsWith('/second') ? Response.json(snapshot) : new Response('', { status: 404 });
  });
  const render = (agents: string[]) => React.createElement(OriginalConversations, {
    goalId: 'goal', agents, token: 'owner', directReader: true, original: target,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(['writer'])); });
  ctx.after(() => act(() => ui.unmount()));
  assert.ok(reads.some(url => url.endsWith('/second')));
  await act(async () => ui.update(render(['editor'])));
  await act(async () => ui.update(React.cloneElement(render(['editor']), { key: 'fresh' })));
  assert.ok(!reads.some(url => url.includes('managed_agent_id=editor') || url.endsWith('/other')));
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length);
  const select = ui.root.findByProps({ 'aria-pressed': false });
  await act(async () => select.props.onClick());
  assert.ok(reads.some(url => url.includes('managed_agent_id=editor')));
});

test('an owner sees a verified receiver before the board or an unrelated Goal settles', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const requests: string[] = [];
  const scope = (id: string) => ({ id, display_name: 'Drafts', registry_member: true, activation_state: 'active' });
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    requests.push(url);
    assert.equal(init.method ?? 'GET', 'GET');
    if (url.endsWith('?view=workspace-directory')) return Response.json({
      ok: true, schema_version: 'loopx_workspace_directory_v1',
      goals: [scope('slow'), scope('goal'), { ...scope('deleted'), registry_member: false },
        { ...scope('linked'), source_access: { read_only: true } }, { ...scope('stopped'), activation_state: 'stopped' }],
    });
    if (url.includes('goal_id=slow')) return new Promise<Response>((_, reject) =>
      init.signal!.addEventListener('abort', () => reject(init.signal!.reason)));
    if (url.includes('managed_agent_id=writer')) return Response.json(directory);
    if (url.includes('managed_agent_id=removed')) return new Response(null, { status: 409 });
    return Response.json({ ...directory, sessions: [
      { ...session, managed_agent_id: 'removed', channel_id: 'agent.removed' }, session,
    ] });
  });
  const board = parseLoopxStatus({ run_history: { goals: [{ id: 'goal', coordination: { registered_agents: [] } }] } });
  function List({ token, loaded }: { token?: string; loaded?: boolean }) {
    const { originals } = useManagedSidebar(token, loaded ? board.goals : undefined, []);
    return React.createElement('ol', {}, originals?.get('goal')?.map(row => row.sessionId));
  }
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(List)); });
  ctx.after(() => act(() => ui.unmount()));
  assert.equal(requests.length, 0);
  await act(async () => ui.update(React.createElement(List, { token: 'owner' })));
  assert.deepEqual(ui.root.findByType('ol').children, ['second']);
  assert.ok(requests.every(url => !/(deleted|linked|stopped|session_id=)/.test(url)));
  await act(async () => ui.update(React.createElement(List, { token: 'owner', loaded: true })));
  assert.deepEqual(ui.root.findByType('ol').children, []);
  await act(async () => ui.update(React.createElement(List)));
  assert.deepEqual(ui.root.findByType('ol').children, []);
});

test('an isolated link cannot hide a verified original from another Goal instance', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar, verifiedSidebarReceiver } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: ['writer'] } },
  ] } });
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ...directory, sessions: [session] }));
  type Threads = Parameters<typeof useManagedSidebar>[2];
  const link = (instance: string | null, missing: boolean) => ({ loopx: {
    goalId: 'goal', goalInstanceId: instance, goalMissing: missing, managedAgentId: 'writer',
    managedLaunch: { sessionId: 'second', confirmed: true },
  } }) as Threads[number];
  const retired = link('retired', true);
  const current = link('lifetime', false);
  let state!: ReturnType<typeof useManagedSidebar>;
  function List({ threads }: { threads: Threads }) {
    state = useManagedSidebar('owner', goals, threads);
    return null;
  }
  const render = (...threads: Threads) => React.createElement(List, { threads });
  const originals = () => state.originals?.get('goal')?.map(row => row.instance) ?? [];
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(retired)); });
  ctx.after(() => act(() => ui.unmount()));
  assert.deepEqual(originals(), ['lifetime']);
  assert.equal(verifiedSidebarReceiver(retired, state.managedSessions), undefined);
  for (const hidden of [link('lifetime', true), link(null, true)]) {
    await act(async () => ui.update(render(hidden, retired)));
    assert.deepEqual(originals(), []);
    assert.equal(verifiedSidebarReceiver(hidden, state.managedSessions), undefined);
  }
  for (const threads of [[retired, current], [current, retired]]) {
    await act(async () => ui.update(render(...threads)));
    assert.deepEqual(originals(), []);
    assert.equal(verifiedSidebarReceiver(current, state.managedSessions)?.instance, 'lifetime');
    assert.equal(verifiedSidebarReceiver(retired, state.managedSessions), undefined);
  }
});

for (const enabled of [false, true]) {
  test(`a late receiver lookup preserves the latest auto-continue change to ${enabled}`, async ctx => {
    const React = await import('react');
    const { act, create } = await import('react-test-renderer');
    const { useManagedSidebar, verifiedSidebarReceiver } = await import('../src/loopx/use-managed-sidebar');
    const { goals } = parseLoopxStatus({ run_history: { goals: [
      { id: 'goal', coordination: { registered_agents: ['writer'] } },
    ] } });
    const threads = [{ loopx: {
      goalId: 'goal', goalInstanceId: 'lifetime', managedAgentId: 'writer',
      managedLaunch: { sessionId: 'second', confirmed: true },
    } }] as unknown as Parameters<typeof useManagedSidebar>[2];
    let release!: () => void;
    ctx.mock.method(globalThis, 'fetch', async (url: string) => {
      if (!url.includes('session_id=')) return Response.json({ ...directory, sessions: [] });
      await new Promise<void>(resolve => { release = resolve; });
      return Response.json({ ...directory, sessions: [{ ...session, continue_goal: !enabled }] });
    });
    let state!: ReturnType<typeof useManagedSidebar>;
    function List() {
      state = useManagedSidebar('owner', goals, threads);
      return null;
    }
    let ui!: ReturnType<typeof create>;
    await act(async () => { ui = create(React.createElement(List)); });
    ctx.after(() => act(() => ui.unmount()));
    const receiver = () => verifiedSidebarReceiver(threads[0]!, state.managedSessions);
    await act(async () => {
      state.observe!({ ...target, activeTurnId: null, continueGoal: !enabled });
      state.observe!({ ...target, activeTurnId: null, continueGoal: enabled });
      state.observe!({ ...target, instance: 'retired', activeTurnId: 'unrelated', continueGoal: !enabled });
    });
    assert.equal(receiver(), undefined, 'activity alone cannot verify a receiver');
    await act(async () => release());
    assert.equal(receiver()?.continueGoal, enabled);
    assert.equal(receiver()?.activeTurnId, null);
  });
}

test('a binding moves one verified row without refetching or reviving stale activity', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: ['writer'] } },
  ] } });
  const threads = [
    { loopx: { managedLaunch: { sessionId: 'second', confirmed: true } } },
  ] as unknown as Parameters<typeof useManagedSidebar>[2];
  let state!: ReturnType<typeof useManagedSidebar>;
  let late!: () => void;
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    reads.push(url);
    if (!url.includes('managed_agent_id')) return Response.json({ ...directory,
      sessions: [{ ...session, continue_goal: true, active_turn_id: 'hint' }] });
    if (reads.length === 4) return new Promise<Response>(resolve => {
      late = () => resolve(Response.json({ ...directory,
        sessions: [{ ...session, continue_goal: true, active_turn_id: 'stale' }] }));
    });
    return Response.json({ ...directory, sessions: [session] });
  });
  function List({ token, bound, roster }: { token: string; bound: boolean; roster: typeof goals }) {
    state = useManagedSidebar(token, roster, bound ? threads : []);
    return null;
  }
  const render = (bound: boolean, roster = goals, token = 'owner') => React.createElement(List, { bound, roster, token });
  const boundRow = () => state.managedSessions?.get(target.sessionId);
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(true)); });
  ctx.after(() => act(() => ui.unmount()));
  assert.equal(reads.length, 2);
  assert.equal(state.originals?.size, 0);
  assert.equal(boundRow()?.activeTurnId, null);
  assert.equal(boundRow()?.continueGoal, undefined);
  const observe = state.observe!;
  await act(async () => observe({ ...target, activeTurnId: 'live', continueGoal: true }));
  await act(async () => observe({ ...target, instance: 'other', activeTurnId: null, continueGoal: false }));
  assert.equal(boundRow()?.activeTurnId, 'live');
  assert.equal(boundRow()?.continueGoal, true);
  await act(async () => ui.update(render(false)));
  assert.equal(reads.length, 2);
  assert.equal(boundRow(), undefined);
  assert.deepEqual(state.originals?.get('goal')?.map(row => row.activeTurnId), ['live']);
  const next = goals.slice();
  await act(async () => ui.update(render(true, next)));
  await act(async () => observe({ ...target, activeTurnId: null, continueGoal: false }));
  // A different receiver must not displace the stop while the page is in flight.
  for (const other of [{ instance: 'retired' }, { agentId: 'editor' }, { goalId: 'another' }, { sessionId: 'first' }]) {
    await act(async () => observe({ ...target, ...other, activeTurnId: 'unrelated', continueGoal: true }));
  }
  await act(async () => late());
  assert.equal(boundRow()?.activeTurnId, null);
  assert.equal(boundRow()?.continueGoal, false);
  assert.equal(reads.length, 4);
  await act(async () => ui.update(render(true, next, 'other')));
  await act(async () => observe({ ...target, activeTurnId: 'stale owner' }));
  assert.equal(boundRow()?.activeTurnId, null);
  await act(async () => ui.update(render(true, [], 'other')));
  assert.equal(boundRow(), undefined);
});

test('a slow member cannot erase a verified sibling or publish after a change of owner', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const members = ['writer', 'reader', 'editor'];
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: members } },
  ] } });
  const sessions = members.map(id => ({
    ...session, session_id: id, managed_agent_id: id, channel_id: 'agent.' + id,
  }));
  let failRead!: () => void;
  let late!: () => void;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    const member = new URL(url, 'http://localhost').searchParams.get('managed_agent_id');
    const owner = new Headers(init.headers).get('Authorization');
    if (owner === 'Bearer other') return Response.json({ ...directory, sessions: [] });
    if (!member) return Response.json({ ...directory, sessions });
    if (member === 'reader') return new Promise<Response>((_, reject) => {
      failRead = () => reject(new TypeError('connection closed'));
    });
    const reply = () => Response.json({ ...directory, managed_agent_id: member,
      sessions: sessions.filter(row => row.managed_agent_id === member) });
    if (member === 'editor' && owner === 'Bearer next') {
      return new Promise<Response>(resolve => { late = () => resolve(reply()); });
    }
    return reply();
  });
  function List({ token }: { token: string }) {
    const { originals } = useManagedSidebar(token, goals, []);
    return React.createElement('ol', {}, originals?.get('goal')?.map(row => row.sessionId));
  }
  const render = (token: string) => React.createElement(List, { token });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render('owner')); });
  ctx.after(() => act(() => ui.unmount()));
  const rows = () => ui.root.findByType('ol').children;
  assert.deepEqual(rows(), ['writer']);
  await act(async () => failRead());
  assert.deepEqual(rows(), ['writer', 'editor']);
  await act(async () => ui.update(render('next')));
  await act(async () => failRead());
  assert.deepEqual(rows(), ['writer']);
  await act(async () => ui.update(render('other')));
  await act(async () => late());
  assert.deepEqual(rows(), []);
});

test('a verified executor may retry only an unsupported tail on an older Core', async t => {
  const receiver = { ...target, executorId: 'codex' };
  const registration = '/api/loopx/api/chat/sessions?goal_id=goal&managed_agent_id=writer&session_id=second';
  const detail = '/api/loopx/api/chat/sessions/second';
  const tail = detail + '?message_limit=20&message_order=tail';
  const reads: string[] = [];
  let status = 400;
  let changed = false;
  let cancel = false;
  const deadline = new AbortController();
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(init.signal, deadline.signal);
    assert.equal(init.priority, 'high');
    assert.equal(new Headers(init.headers).has('X-LoopX-Managed-History'), false);
    reads.push(url);
    if (url === registration) return Response.json(directory);
    if (url === detail) return Response.json(changed ? { ...snapshot, session: { ...session, agent_id: 'other' } } : snapshot);
    if (cancel) deadline.abort();
    return new Response(null, { status });
  });
  const read = (cursor?: string) => readOriginalHistory(receiver, 'test', deadline.signal, null, undefined, { limit: 20, cursor });
  assert.deepEqual((await read())?.messages.map(message => message.text), ['Only the selected history']);
  assert.deepEqual(reads.splice(0), [registration, tail, detail]);
  changed = true;
  await assert.rejects(read(), OriginalSessionUnavailableError);
  assert.deepEqual(reads.splice(0), [registration, tail, detail]);
  await assert.rejects(read('earlier'), { status: 400 });
  assert.deepEqual(reads.splice(0), [registration, tail + '&message_cursor=earlier']);
  for (status of [401, 403, 404, 409, 503]) {
    await assert.rejects(read(), { status });
    assert.deepEqual(reads.splice(0), [registration, tail]);
  }
  cancel = true;
  status = 400;
  await assert.rejects(read(), { status });
  assert.deepEqual(reads.splice(0), [registration, tail]);
});

test('OriginalConversations advance sends a valid v4 operation_id when crypto.randomUUID is unavailable', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });

  const cryptoObject = globalThis.crypto;
  const originalRandomUuid = Object.getOwnPropertyDescriptor(cryptoObject, 'randomUUID');
  Object.defineProperty(cryptoObject, 'randomUUID', { configurable: true, writable: true, value: undefined });
  ctx.after(() => {
    if (originalRandomUuid) Object.defineProperty(cryptoObject, 'randomUUID', originalRandomUuid);
    else Reflect.deleteProperty(cryptoObject, 'randomUUID');
  });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://plain-http.test:18980/') });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const oldSecureContext = Object.getOwnPropertyDescriptor(globalThis, 'isSecureContext');
  Object.defineProperty(globalThis, 'isSecureContext', { configurable: true, value: false });
  ctx.after(() => {
    if (oldSecureContext) Object.defineProperty(globalThis, 'isSecureContext', oldSecureContext);
    else Reflect.deleteProperty(globalThis, 'isSecureContext');
  });

  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const storage = new Map<string, string>();
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
  });
  ctx.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  const httpSession = { ...session, updated_at: '2026-12-08T10:00:00Z', transcript_revision: 'rev-http' };
  const httpDirectory = { ...directory, sessions: [httpSession] };
  const httpSnapshot = { ...snapshot, session: httpSession };
  const posts: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.endsWith('/native-turn')) {
      const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      return Response.json({
        ok: true,
        session_id: 'second',
        created: true,
        turn: { turn_id: 'turn-http-uuid', session_id: 'second', status: 'running' },
      }, { status: 202 });
    }
    if (url.includes('/turns/turn-http-uuid/events')) {
      return new Response('', { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', observation: null });
    }
    if (url.includes('/native-turn?')) {
      return Response.json({ ...preview, available: true, continue_goal: false, reply_route: null, reply_routes: [] });
    }
    if (url.includes('?')) return Response.json(httpDirectory);
    return Response.json(httpSnapshot);
  });

  const flush = () => new Promise<void>(resolve => globalThis.setTimeout(resolve, 0));
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active: true,
    }));
    await flush();
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  await openOriginalTools(ui);
  const advance = ui.root.findByProps({ 'data-managed-advance': 'true' });
  assert.equal(advance.props.disabled, false);
  await act(async () => {
    advance.props.onClick();
    await flush();
    await flush();
    await flush();
  });

  assert.equal(posts.length, 1);
  assert.match(String(posts[0]!.body.operation_id), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
});

test('a live turn clears a stale busy refusal but keeps a new interrupt failure', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://127.0.0.1:8796/') });
  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const storage = new Map<string, string>();
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => { storage.set(key, value); },
    removeItem: (key: string) => { storage.delete(key); },
  } });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  const busyMessage = 'the original conversation is busy or no longer owns this Turn; retain its current work';
  const interruptMessage = 'interrupt failed; try again';
  let running = false;
  let stream: ReadableStreamDefaultController<Uint8Array> | null = null;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/turns/turn-live/events')) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) { stream = controller; },
      }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/interrupt')) {
      return Response.json({ ok: false, error: interruptMessage }, { status: 500 });
    }
    if (url.endsWith('/native-turn') && method === 'POST') {
      return Response.json({ ok: false, error: busyMessage }, { status: 409 });
    }
    if (url.includes('/native-turn?')) {
      return Response.json({ ok: true, session_id: 'second', managed_agent_id: 'writer',
        available: true, continue_goal: false, reply_routes: [] });
    }
    if (url.includes('?')) {
      return Response.json({ ...directory, sessions: [{ ...session,
        active_turn_id: running ? 'turn-live' : null }] });
    }
    if (url.endsWith('/second')) {
      return Response.json({ ...snapshot,
        session: { ...session, active_turn_id: running ? 'turn-live' : null }, messages: [],
        ...(running ? { active_turn: { turn_id: 'turn-live', session_id: 'second', status: 'running' } } : {}) });
    }
    return Response.json({ ok: true, observation: null, tasks: [] });
  });

  const flush = () => new Promise<void>(resolve => setTimeout(resolve, 0));
  const textOf = (node: unknown): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (!node || typeof node !== 'object') return '';
    return (node as { children?: unknown[] }).children?.map(textOf).join('') ?? '';
  };
  const render = (active: boolean) => React.createElement(OriginalConversations, {
    goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(true)); await flush(); await flush(); await flush(); });
  ctx.after(() => { try { stream?.close(); } catch { /* already closed */ } act(() => ui.unmount()); });

  await openOriginalTools(ui);
  await act(async () => {
    ui.root.findByProps({ 'data-managed-advance': 'true' }).props.onClick();
    await flush(); await flush();
  });
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).some(node => textOf(node).includes(busyMessage)),
    'the failed explicit advance remains visible while no turn is running');

  running = true;
  await act(async () => { ui.update(render(false)); await flush(); });
  await act(async () => { ui.update(render(true)); await flush(); await flush(); await flush(); });
  assert.ok(ui.root.findByProps({ 'data-live-turn': 'turn-live' }));
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).some(node => textOf(node).includes(busyMessage)), false,
    'attaching the live turn clears the stale 409');

  await act(async () => {
    ui.root.findByProps({ className: 'ghost original-managed-stop' }).props.onClick();
    await flush(); await flush();
  });
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).some(node => textOf(node).includes(interruptMessage)),
    'a new interrupt failure on the same live turn stays visible');
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).some(node => textOf(node).includes(busyMessage)), false);
});

test('bound color survives an unavailable general index, never a different Goal lifetime', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: ['writer'] } },
  ] } });
  const threads = [{ loopx: { goalId: 'goal', goalInstanceId: 'lifetime', managedAgentId: 'writer',
    managedLaunch: { sessionId: 'second', confirmed: true } } }] as unknown as Parameters<typeof useManagedSidebar>[2];
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    reads.push(url);
    if (!url.includes('session_id=second')) throw new DOMException('slow', 'TimeoutError');
    const instance = new Headers(init.headers).get('Authorization') === 'Bearer changed' ? 'replaced' : 'lifetime';
    return Response.json({ ...directory, goal_instance_id: instance, sessions: [
      { ...session, goal_instance_id: instance, active_turn_id: 'live', continue_goal: true },
    ] });
  });
  let state!: ReturnType<typeof useManagedSidebar>;
  function List({ token }: { token: string }) {
    state = useManagedSidebar(token, goals, threads);
    return null;
  }
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(List, { token: 'owner' })); });
  ctx.after(() => act(() => ui.unmount()));
  assert.match(reads[0], /managed_agent_id=writer&session_id=second/);
  assert.equal(state.managedSessions?.get('second')?.activeTurnId, 'live');
  assert.equal(state.managedSessions?.get('second')?.continueGoal, true);
  assert.equal(state.originals?.size, 0);
  await act(async () => ui.update(React.createElement(List, { token: 'changed' })));
  assert.equal(state.managedSessions?.size, 0);
});

test('late links bypass stalled indexes and timestamp-only changes do not restart them', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: ['alpha', 'beta', 'goal'].map(id =>
    ({ id, coordination: { registered_agents: ['writer'] } })) } });
  const signals: AbortSignal[] = [];
  let reads = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (url.includes('session_id=second')) {
      reads++;
      if (reads > 1) return Response.json({ ...directory, sessions: [] });
      return Response.json({ ...directory, sessions: [{ ...session, continue_goal: true }] });
    }
    signals.push(init.signal!);
    return new Promise<Response>((_, reject) => init.signal!.addEventListener('abort', () => reject(init.signal!.reason)));
  });
  let state!: ReturnType<typeof useManagedSidebar>;
  const refreshedGoals = goals.slice();
  function List({ tick }: { tick: number }) {
    const threads = tick ? [{ updatedAt: String(tick), loopx: { goalId: 'goal', goalInstanceId: 'lifetime',
      managedAgentId: 'writer', managedLaunch: { sessionId: 'second', confirmed: true } } }] : [];
    state = useManagedSidebar('owner', tick === 3 ? refreshedGoals : goals, threads as unknown as Parameters<typeof useManagedSidebar>[2]);
    return null;
  }
  let ui!: ReturnType<typeof create>;
  const render = (tick: number) => React.createElement(List, { tick });
  await act(async () => { ui = create(render(0)); });
  assert.equal(signals.length, 2);
  await act(async () => ui.update(render(1)));
  assert.equal(state.managedSessions?.get('second')?.continueGoal, true);
  await act(async () => ui.update(render(2)));
  assert.equal(reads, 1);
  await act(async () => ui.update(render(3)));
  assert.equal(reads, 2);
  assert.equal(state.managedSessions?.size, 0);
  await act(async () => ui.unmount());
  assert.ok(signals.every(signal => signal.aborted));
});

test('cold start verifies confirmed links before status without scanning goals or trusting an old roster', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const threads = [true, false].map(confirmed => ({ loopx: {
    goalId: 'goal', goalInstanceId: 'lifetime', managedAgentId: 'writer',
    managedLaunch: { sessionId: confirmed ? 'second' : 'unconfirmed', confirmed },
  } })) as unknown as Parameters<typeof useManagedSidebar>[2];
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    reads.push(url);
    return Response.json({ ...directory, sessions: [{ ...session, active_turn_id: 'live' }] });
  });
  let state!: ReturnType<typeof useManagedSidebar>;
  function List({ loaded }: { loaded: boolean }) {
    state = useManagedSidebar('owner', loaded ? empty : null, threads);
    return null;
  }
  const empty: [] = [];
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(List, { loaded: false })); });
  ctx.after(() => act(() => ui.unmount()));
  assert.equal(reads.length, 1);
  assert.match(reads[0], /managed_agent_id=writer&session_id=second/);
  assert.equal(state.managedSessions?.get('second')?.activeTurnId, 'live');
  assert.equal(state.originals?.size, 0);
  await act(async () => ui.update(React.createElement(List, { loaded: true })));
  assert.equal(state.managedSessions?.size, 0);
  assert.equal(reads.length, 1);
});

test('verifying an attached Goal after an outage rediscovers its current managed sibling', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: ['writer'] } },
  ] } });
  let reads = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (++reads === 1) return new Response(null, { status: 503 });
    return Response.json({ ...directory, sessions: [
      { ...session, continue_goal: url.includes('managed_agent_id=writer') },
    ] });
  });
  let state!: ReturnType<typeof useManagedSidebar>;
  function List({ step }: { step: number }) {
    const threads = [
      { loopx: { goalId: 'goal', goalInstanceId: 'old', goalMissing: true, managedAgentId: 'writer',
        managedLaunch: { sessionId: 'second', confirmed: true } } },
      { loopx: { goalId: 'goal', goalInstanceId: 'lifetime' },
        loopxInfo: { instanceUnverified: step === 0 }, updatedAt: String(step) },
    ];
    if (step === 2) threads.reverse();
    state = useManagedSidebar('owner', goals, threads as unknown as Parameters<typeof useManagedSidebar>[2]);
    return null;
  }
  const render = (step: number) => React.createElement(List, { step });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(0)); });
  ctx.after(() => act(() => ui.unmount()));
  assert.equal(state.originals?.size, 0);
  assert.equal(reads, 1);
  await act(async () => ui.update(render(1)));
  assert.deepEqual(state.originals?.get('goal')?.map(row => [row.instance, row.continueGoal]), [['lifetime', true]]);
  assert.equal(state.managedSessions?.size, 0);
  await act(async () => ui.update(render(2)));
  assert.equal(reads, 3, 'one failed index, one recovered index and its member check');
});

test('a replacement attachment never inherits a cached original while its directory loads', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: ['writer'] } },
  ] } });
  let instance = 'lifetime';
  let release!: () => void;
  const ready = new Promise<void>(resolve => { release = resolve; });
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (instance === 'next' && url.includes('managed_agent_id')) await ready;
    return Response.json({ ...directory, goal_instance_id: instance, sessions: [
      { ...session, goal_instance_id: instance, continue_goal: instance === 'lifetime' },
    ] });
  });
  type Threads = Parameters<typeof useManagedSidebar>[2];
  const link = (goalInstanceId: string, goalMissing = false) => ({
    loopx: { goalId: 'goal', goalInstanceId, goalMissing },
  }) as Threads[number];
  const frames: [string | null, boolean | undefined][][] = [];
  let board = goals;
  function List({ threads }: { threads: Threads }) {
    const { originals } = useManagedSidebar('owner', board, threads);
    frames.push(originals?.get('goal')?.map(row => [row.instance, row.continueGoal]) ?? []);
    return null;
  }
  const render = (...threads: Threads) => React.createElement(List, { threads });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(link('lifetime'))); });
  ctx.after(() => act(() => ui.unmount()));
  assert.deepEqual(frames.at(-1), [['lifetime', true]]);
  frames.length = 0;
  instance = 'next';
  const pending = { ...link('lifetime'), loopxInfo: { goalId: 'goal', instanceUnverified: true } } as Threads[number];
  await act(async () => ui.update(render(pending, link('next', true))));
  assert.ok(frames.length && frames.every(rows => rows.length === 0), 'an unverified link must not expose its cached siblings');
  frames.length = 0;
  await act(async () => ui.update(render(link('lifetime', true), link('next', true))));
  assert.ok(frames.length && frames.every(rows => rows.length === 0), 'a retired row cannot create a third group');
  frames.length = 0;
  await act(async () => ui.update(render(link('lifetime', true), link('next'))));
  assert.ok(frames.length && frames.every(rows => rows.length === 0), 'no old activity even on the first render');
  await act(async () => release());
  assert.deepEqual(frames.at(-1), [['next', undefined]]);

  for (const links of [[link('lifetime'), link('next')], [link('next'), link('lifetime')]]) {
    await act(async () => ui.update(render(...links)));
    assert.deepEqual(frames.at(-1), [], 'conflicting active instances cannot identify a group');
  }
  await act(async () => ui.update(render(link('next'), link('lifetime', true))));
  assert.deepEqual(frames.at(-1), [['next', undefined]]);

  // No local pin remains. A directory with the same title and roster still
  // cannot lend the previous receiver its controls while the index catches up.
  frames.length = 0;
  board = goals.map(goal => ({ ...goal, goalInstanceId: 'third' }));
  await act(async () => ui.update(render()));
  assert.ok(frames.length && frames.every(rows => rows.length === 0));
  board = goals.map(goal => ({ ...goal, goalInstanceId: 'next' }));
  await act(async () => ui.update(render()));
  assert.deepEqual(frames.at(-1), [['next', undefined]]);
});

test('a versioned Goal cannot inherit an unversioned sidebar session during directory refresh', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { useManagedSidebar } = await import('../src/loopx/use-managed-sidebar');
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    { id: 'goal', coordination: { registered_agents: ['writer'] } },
  ] } });
  const replacement = goals.map(goal => ({ ...goal, goalInstanceId: 'new' }));
  let release!: () => void;
  const ready = new Promise<void>(resolve => { release = resolve; });
  let instance: string | null = null;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (instance && url.includes('managed_agent_id')) await ready;
    return Response.json({ ...directory, goal_instance_id: instance, sessions: [
      { ...session, goal_instance_id: instance, session_id: instance ?? 'legacy', continue_goal: !instance },
    ] });
  });
  const frames: string[][] = [];
  function List({ board }: { board: typeof goals }) {
    const { originals } = useManagedSidebar('owner', board, []);
    frames.push(originals?.get('goal')?.map(row => row.sessionId) ?? []);
    return null;
  }
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(List, { board: goals })); });
  ctx.after(() => act(() => ui.unmount()));
  assert.deepEqual(frames.at(-1), ['legacy']);
  frames.length = 0;
  instance = 'new';
  await act(async () => ui.update(React.createElement(List, { board: replacement })));
  assert.ok(frames.length);
  for (const rows of frames) assert.deepEqual(rows, []);
  await act(async () => release());
  assert.deepEqual(frames.at(-1), ['new']);
});
