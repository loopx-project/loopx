import assert from 'node:assert/strict';
import test from 'node:test';
import { failureLabel, loopxFailureOf } from '../src/loopx/status.js';

import {
  fetchGoalDetail,
  parseGoalDetail,
} from '../src/loopx/goal-detail.js';

const goalId = 'goal-26a400f5-e498-4100-8e7f-292fc9dd1c88';

/** The scoped status the core serves for one Goal; rows carry the todo items themselves. */
const scoped = (row: Record<string, unknown>) => ({
  ok: true,
  goal_filter: goalId,
  attention_queue: { items: [{ goal_id: goalId, ...row }] },
});

test('the detail carries the todo rows, not only the counts', () => {
  const detail = parseGoalDetail(scoped({
    status: 'active_state_agent_todo',
    activation_state: 'active',
    waiting_on: 'user',
    recommended_action: '确认推进方向',
    goal_channel_projection: { display_name: 'v10 验证' },
    user_todos: { open_count: 1, done_count: 2, total_count: 4, items: [{ todo_id: 'u1', text: '看一眼报告', status: 'open' }] },
    agent_todos: { open_count: 2, done_count: 0, total_count: 2, items: [{ todo_id: 'a1', text: '继续跑构建', status: 'open' }, { todo_id: 'a2', text: '整理输出', status: 'open' }] },
  }), goalId);
  assert.equal(detail.title, 'v10 验证');
  assert.equal(detail.activationState, 'active');
  assert.equal(detail.userTodos.open, 1);
  assert.deepEqual(detail.userTodos.items.map(item => item.text), ['看一眼报告']);
  assert.equal(detail.userTodos.complete, false, 'one row of four listed');
  assert.equal(detail.agentTodos.complete, true);
});

test('missing rows still count: the core said how many, it just did not list them', () => {
  const detail = parseGoalDetail(scoped({
    activation_state: 'active',
    user_todos: { open_count: 3, total_count: 3 },
    agent_todos: {},
  }), goalId);
  assert.deepEqual(detail.userTodos.items, []);
  assert.equal(detail.userTodos.open, 3);
  assert.equal(detail.userTodos.complete, false);
  assert.deepEqual(detail.agentTodos, { total: 0, open: 0, done: 0, items: [], complete: true });
});

test('a status row that failed collection does not stand in for the Goal', () => {
  const payload = {
    goal_filter: goalId,
    attention_queue: { items: [
      { goal_id: goalId, status: 'status_collection_failed', user_todos: {}, agent_todos: {} },
      { goal_id: goalId, activation_state: 'active', user_todos: { open_count: 0, total_count: 0 }, agent_todos: {} },
    ] },
  };
  const detail = parseGoalDetail(payload, goalId);
  assert.equal(detail.activationState, 'active');
});

test('an answer scoped elsewhere, or missing the Goal, is an error — never a guess', () => {
  assert.throws(() => parseGoalDetail({ goal_filter: 'goal-other' }, goalId), /not scoped/);
  assert.throws(() => parseGoalDetail({ goal_filter: goalId, attention_queue: { items: [] } }, goalId), /attention queue/);
  assert.throws(() => parseGoalDetail('nope', goalId));
});

const observedAt = '2026-05-01T10:00:00Z';
const host = (state: string) => ({ agent_id: 'reviewer', host_surface: 'codex-app', state });
const activity = (threads: unknown[], completeness = 'complete') => ({
  schema_version: 'loopx_host_thread_activity_v0', observed_at: observedAt, completeness, threads,
});
const withHistory = (goals: unknown[]) => parseGoalDetail({ ...scoped({}), run_history: { goals } }, goalId).hostTurns;

test('host observations belong to the selected Goal and expose only the display fields', () => {
  const selected = activity([{ ...host('turn_open'), last_event_at: observedAt, thread_id: 'opaque' }, host('idle'), host('archived')]);
  assert.deepEqual(withHistory([{ id: 'other', host_thread_activity: activity([]) }, { id: goalId, host_thread_activity: selected }]), {
    observedAt, complete: true, bindingsComplete: true, threads: ['turn_open', 'idle', 'archived'].map((state, i) => ({
      agent: 'reviewer', host: 'codex-app', state, lastEventAt: i === 0 ? observedAt : null,
    })),
  });
  assert.equal(withHistory([{ id: 'other', host_thread_activity: selected }]), null);
  assert.equal(withHistory([{ id: goalId, host_thread_activity: { ...selected, observed_at: 'invalid' } }]), null);
});

test('unknown, unrecognized, malformed and capped host rows leave coverage incomplete', () => {
  for (const [observation, bindingsComplete] of [
    [activity([host('unknown')]), true], [activity([host('future-state')]), true],
    [activity([{}]), false], [activity([host('idle')], 'incomplete'), false],
  ] as const) {
    const result = withHistory([{ id: goalId, host_thread_activity: observation }]);
    assert.equal(result?.complete, false);
    assert.equal(result?.bindingsComplete, bindingsComplete);
  }
  assert.equal(withHistory([{ id: goalId, host_thread_activity: activity([]) }]), null);
  assert.equal(withHistory([{ id: goalId }]), null);
});

test('only matching hosts and credentials share a pending Goal read', async () => {
  const saved = globalThis.fetch;
  const urls: string[] = [];
  globalThis.fetch = async input => {
    urls.push(String(input));
    return Response.json(scoped({ status: 'active' }));
  };
  try {
    await Promise.all([
      fetchGoalDetail('one', goalId, { hostId: 'alpha' }),
      fetchGoalDetail('one', goalId, { hostId: 'alpha' }),
      fetchGoalDetail('one', goalId, { hostId: 'beta' }),
      fetchGoalDetail('two', goalId, { hostId: 'alpha' }),
    ]);
    assert.equal(urls.length, 3);
    assert.match(urls[0], /^\/api\/hosts\/alpha\/proxy\/loopx\/status/);
    assert.match(urls[1], /^\/api\/hosts\/beta\/proxy\/loopx\/status/);
    await fetchGoalDetail('one', goalId, { hostId: 'alpha' });
    assert.equal(urls.length, 4);
  } finally {
    globalThis.fetch = saved;
  }
});

test('fetchGoalDetail keeps shared transport alive while any caller remains, aborts and evicts on last caller abort, and lets reopen finish before a slow prior fetch settles', async () => {
  const originalFetch = globalThis.fetch;
  try {
    const transportSignals: (AbortSignal | undefined)[] = [];
    let releaseFirst!: () => void;
    const firstGate = new Promise<void>(resolve => { releaseFirst = resolve; });
    let releaseSecond!: () => void;
    const secondGate = new Promise<void>(resolve => { releaseSecond = resolve; });
    const makeResponse = (title: string) =>
      new Response(
        JSON.stringify(scoped({
          status: 'active_state_agent_todo',
          activation_state: 'active',
          recommended_action: title,
          goal_channel_projection: { display_name: title },
          user_todos: { open_count: 0, done_count: 0, total_count: 0, items: [] },
          agent_todos: { open_count: 0, done_count: 0, total_count: 0, items: [] },
        })),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );

    let callIndex = 0;
    globalThis.fetch = (async (_input: string | URL | Request, init?: RequestInit) => {
      const idx = callIndex++;
      transportSignals.push(init?.signal ?? undefined);
      if (idx === 0) {
        // Deliberately wait on firstGate even after abort to prove late settlement
        // cannot clobber the reopened request's entry.
        await firstGate;
        return makeResponse('Stale First Response');
      }
      await secondGate;
      return makeResponse('Fresh Reopened Response');
    }) as typeof fetch;

    // 1. Pre-aborted caller never starts a transport.
    const preAborted = new AbortController();
    preAborted.abort();
    await assert.rejects(() => fetchGoalDetail('tok', goalId, { signal: preAborted.signal }), { name: 'AbortError' });
    assert.equal(callIndex, 0);

    // 2. Two callers share one transport; aborting the first keeps the shared transport alive.
    const c1 = new AbortController();
    const c2 = new AbortController();
    const p1 = fetchGoalDetail('tok', goalId, { signal: c1.signal });
    const p2 = fetchGoalDetail('tok', goalId, { signal: c2.signal });
    assert.equal(callIndex, 1);
    assert.equal(transportSignals[0]?.aborted, false);

    c1.abort();
    await assert.rejects(() => p1, { name: 'AbortError' });
    assert.equal(transportSignals[0]?.aborted, false, 'shared transport must stay alive while caller 2 remains');

    // A third caller joining while caller 2 is still alive still shares transport 0.
    const c3 = new AbortController();
    const p3 = fetchGoalDetail('tok', goalId, { signal: c3.signal });
    assert.equal(callIndex, 1);

    // 3. Aborting the remaining callers cancels transport 0 and evicts it immediately.
    c2.abort();
    await assert.rejects(() => p2, { name: 'AbortError' });
    assert.equal(transportSignals[0]?.aborted, false, 'shared transport must stay alive while caller 3 remains');

    c3.abort();
    await assert.rejects(() => p3, { name: 'AbortError' });
    assert.equal(transportSignals[0]?.aborted, true, 'last caller abort must cancel shared transport');

    // 4. Reopening the same Goal opens a fresh second GET and resolves BEFORE transport 0 settles.
    const c4 = new AbortController();
    const p4 = fetchGoalDetail('tok', goalId, { signal: c4.signal });
    assert.equal(callIndex, 2);
    assert.equal(transportSignals[1]?.aborted, false);

    releaseSecond();
    const reopened = await p4;
    assert.equal(reopened.title, 'Fresh Reopened Response');

    releaseFirst();
    await new Promise(resolve => setTimeout(resolve, 10));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('only the structured storage refusal on a scoped 503 offers migration guidance', async () => {
  const saved = globalThis.fetch;
  assert.doesNotMatch(failureLabel(loopxFailureOf(new Error('canonical_authority_required'))), /prepare-import/);
  const upgrade = { error_code: 'canonical_authority_required', error: 'private diagnostic' };
  try {
    for (const [body, status, expected] of [
      [JSON.stringify(upgrade), 503, true],
      [JSON.stringify(upgrade), 500, false],
      [JSON.stringify({ error: upgrade.error_code }), 503, false],
      ['not JSON', 503, false],
    ] as const) {
      globalThis.fetch = async () => new Response(body, { status });
      await assert.rejects(fetchGoalDetail('test', goalId), error => {
        const label = failureLabel(loopxFailureOf(error));
        assert.equal(label.includes('coordination-shadow prepare-import --help'), expected);
        assert.doesNotMatch(label, /private diagnostic/);
        if (!expected) assert.match(label, new RegExp('status answered ' + status));
        return true;
      });
    }
  } finally {
    globalThis.fetch = saved;
  }
});
