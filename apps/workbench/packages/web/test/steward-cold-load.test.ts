import assert from 'node:assert/strict';
import { test } from 'node:test';
import { scheduleStewardTasksRead } from '../src/loopx/steward-tasks-loader';
import { stabilizeSidebarGoals } from '../src/loopx/use-managed-sidebar';
import { managedSidebarSessions } from '../src/loopx/original-conversations';
import type { LoopxGoal } from '../src/loopx/status';

const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms));

test('scheduleStewardTasksRead skips empty threads, coalesces bursts, and aborts superseded requests', async () => {
  let calls = 0;
  let cleared = 0;
  let received: string[] = [];
  const signals: AbortSignal[] = [];
  let releaseFirst!: () => void;
  const api = {
    stewardTasks(_opts: { limit: number }, signal?: AbortSignal) {
      calls += 1;
      if (signal) signals.push(signal);
      if (calls === 1) {
        return new Promise<{ tasks: string[] }>(resolve => {
          releaseFirst = () => resolve({ tasks: ['stale'] });
        });
      }
      return Promise.resolve({ tasks: ['fresh'] });
    },
  };

  // No threads -> never fetches, clears existing state.
  const stop0 = scheduleStewardTasksRead({
    api, token: 'tok', threadCount: 0, delayMs: 20,
    onTasks: tasks => { received = tasks; },
    onClear: () => { cleared += 1; },
  });
  await sleep(35);
  stop0();
  assert.equal(calls, 0);
  assert.equal(cleared, 1);

  // Rapid burst of 4 updates collapses into a single fetch.
  let cleanup = () => {};
  for (const count of [1, 4, 9, 12]) {
    cleanup();
    cleanup = scheduleStewardTasksRead({
      api, token: 'tok', threadCount: count, delayMs: 30,
      onTasks: tasks => { received = tasks; },
      onClear: () => { cleared += 1; },
    });
  }
  await sleep(45);
  assert.equal(calls, 1);

  // Superseded update aborts the in-flight request and ignores stale response.
  cleanup();
  assert.equal(signals[0]?.aborted, true);
  releaseFirst();
  const finalStop = scheduleStewardTasksRead({
    api, token: 'tok', threadCount: 15, delayMs: 20,
    onTasks: tasks => { received = tasks; },
    onClear: () => { cleared += 1; },
  });
  await sleep(40);
  finalStop();
  assert.equal(calls, 2);
  assert.deepEqual(received, ['fresh']);
});

test('stabilizeSidebarGoals preserves array identity when only unrelated metadata changes', () => {
  const goal = (title: string, registeredAgents: string[], extra?: string): LoopxGoal => ({
    goalId: 'g-1',
    title,
    status: extra ?? 'active',
    registeredAgents,
  } as unknown as LoopxGoal);

  const initial = stabilizeSidebarGoals(null, [goal('Alpha', ['writer'], 'idle')]);
  assert.ok(initial);
  const sameMeta = stabilizeSidebarGoals(initial, [goal('Alpha', ['writer'], 'running')]);
  assert.equal(sameMeta, initial, 'status-only changes must not trigger a sidebar rescan');

  const renamed = stabilizeSidebarGoals(initial, [goal('Alpha v2', ['writer'], 'running')]);
  assert.notEqual(renamed, initial);

  const rosterChanged = stabilizeSidebarGoals(renamed, [goal('Alpha v2', ['writer', 'editor'], 'running')]);
  assert.notEqual(rosterChanged, renamed);

  assert.equal(stabilizeSidebarGoals(rosterChanged, undefined), null);
});

test('managedSidebarSessions coalesces concurrent index fetches and isolates caller aborts', async ctx => {
  let indexCalls = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  ctx.after(() => release());

  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    const parsed = new URL(String(url), 'http://localhost');
    if (parsed.searchParams.get('managed_agent_id')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'g-shared',
        managed_agent_id: 'writer',
        goal_instance_id: 'inst-1',
        sessions: [],
      });
    }
    indexCalls += 1;
    await gate;
    return Response.json({
      ok: true,
      schema_version: 'loopx_chat_session_list_v1',
      sessions: [{
        session_id: 's-1',
        goal_id: 'g-shared',
        managed_agent_id: 'writer',
        session_mode: 'managed_runtime',
        status: 'ready',
      }],
    });
  });

  const c1 = new AbortController();
  const c2 = new AbortController();
  const p1 = managedSidebarSessions('g-shared', ['writer'], 'owner', c1.signal);
  const p2 = managedSidebarSessions('g-shared', ['writer'], 'owner', c2.signal);
  assert.equal(indexCalls, 1, 'concurrent callers share one goal index lookup');

  c1.abort();
  await assert.rejects(p1);
  release();
  await p2;
  assert.equal(indexCalls, 1, 'aborting one caller must not abort the sibling caller');
});
