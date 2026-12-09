import assert from 'node:assert/strict';
import test from 'node:test';

import {
  clearGoalDetailCache,
  fetchGoalDetail,
  parseGoalDetail,
  peekGoalDetail,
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
    observedAt, complete: true, threads: ['turn_open', 'idle', 'archived'].map((state, i) => ({
      agent: 'reviewer', host: 'codex-app', state, lastEventAt: i === 0 ? observedAt : null,
    })),
  });
  assert.equal(withHistory([{ id: 'other', host_thread_activity: selected }]), null);
  assert.equal(withHistory([{ id: goalId, host_thread_activity: { ...selected, observed_at: 'invalid' } }]), null);
});

test('unknown, unrecognized, malformed and capped host rows leave coverage incomplete', () => {
  for (const observation of [activity([host('unknown')]), activity([host('future-state')]), activity([{}]), activity([host('idle')], 'incomplete')]) {
    assert.equal(withHistory([{ id: goalId, host_thread_activity: observation }])?.complete, false);
  }
  assert.equal(withHistory([{ id: goalId, host_thread_activity: activity([]) }]), null);
  assert.equal(withHistory([{ id: goalId }]), null);
});

test('fetchGoalDetail requests goal-overview view, deduplicates in-flight reads, caches for SWR, and falls back on 400', async () => {
  clearGoalDetailCache();
  const originalFetch = globalThis.fetch;
  try {
    const urls: string[] = [];
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const payload = scoped({
      status: 'active_state_agent_todo',
      activation_state: 'active',
      recommended_action: 'Inspect PR',
      goal_channel_projection: { display_name: 'Fast Overview' },
      user_todos: { open_count: 0, done_count: 1, total_count: 1, items: [] },
      agent_todos: { open_count: 1, done_count: 2, total_count: 3, items: [] },
    });

    globalThis.fetch = (async (input: string | URL | Request) => {
      const url = String(input);
      urls.push(url);
      await gate;
      return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }) as typeof fetch;

    // Concurrent calls coalesce onto one network request.
    const p1 = fetchGoalDetail('tok', goalId);
    const p2 = fetchGoalDetail('tok', goalId);
    release();
    const [d1, d2] = await Promise.all([p1, p2]);
    assert.equal(urls.length, 1);
    assert.match(urls[0], /\/api\/loopx\/status\.json\?goal_id=.*&view=goal-overview$/);
    assert.equal(d1.title, 'Fast Overview');
    assert.equal(d2.title, 'Fast Overview');
    assert.equal(peekGoalDetail('tok', goalId)?.title, 'Fast Overview');

    // Legacy Core returning 400 on view=goal-overview falls back cleanly to plain goal_id read.
    clearGoalDetailCache();
    urls.length = 0;
    globalThis.fetch = (async (input: string | URL | Request) => {
      const url = String(input);
      urls.push(url);
      if (url.includes('view=goal-overview')) {
        return new Response(JSON.stringify({ ok: false, error: 'unsupported workspace status view' }), { status: 400 });
      }
      return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }) as typeof fetch;

    const fallback = await fetchGoalDetail('tok', goalId);
    assert.equal(fallback.title, 'Fast Overview');
    assert.equal(urls.length, 2);
    assert.ok(urls[0].includes('view=goal-overview'));
    assert.ok(!urls[1].includes('view=goal-overview'));
  } finally {
    globalThis.fetch = originalFetch;
    clearGoalDetailCache();
  }
});

test('fetchGoalDetail keeps shared transport alive while any caller remains, aborts and evicts on last caller abort, and lets reopen finish before a slow prior fetch settles', async () => {
  clearGoalDetailCache();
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
        // cannot clobber the reopened request's entry or SWR cache.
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
    assert.equal(peekGoalDetail('tok', goalId)?.title, 'Fresh Reopened Response');

    // 5. Even when the abandoned first transport eventually resolves, it must not overwrite the fresh SWR cache.
    releaseFirst();
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(peekGoalDetail('tok', goalId)?.title, 'Fresh Reopened Response');
  } finally {
    globalThis.fetch = originalFetch;
    clearGoalDetailCache();
  }
});
