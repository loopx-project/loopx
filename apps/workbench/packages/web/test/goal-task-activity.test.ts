import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { useGoalTaskActivity } from '../src/loopx/use-goal-task-activity';
import { setLoopxHostId } from '../src/loopx/host-url';
import { deriveGoalDispatchedAgents } from '../src/loopx/goal-dispatch-activity';

for (const includeTasks of [false, true]) {
  test(`session polling marks retained turns stale after repeated 5xx and recovers (includeTasks=${includeTasks})`, async t => {
    t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
    setLoopxHostId('host-a');
    t.after(() => setLoopxHostId(null));
    const advance = (ms: number) => act(async () => t.mock.timers.tick(ms));
    let latest!: ReturnType<typeof useGoalTaskActivity>;
    let reads = 0;
    let taskReads = 0;
    t.mock.method(globalThis, 'fetch', async (path: string) => {
      if (path.endsWith('/status.json?goal_id=g')) {
        taskReads++;
        return Response.json({ goal_filter: 'g', attention_queue: { items: [{
          goal_id: 'g', agent_todos: { items: [{
            todo_id: 'todo-1', text: 'Verify the draft', status: 'open', claimed_by: 'worker-a',
          }] },
        }] } });
      }
      assert.ok(path.endsWith('/api/chat/sessions?goal_id=g'));
      reads++;
      if (reads === 2 || reads === 3) return Response.json({ ok: false }, { status: 500 });
      return Response.json({ ok: true, sessions: [{
        session_id: 's-1', goal_id: 'g', channel_id: 'task.todo-1', agent_id: 'worker-a',
        status: 'ready', active_turn_id: reads === 1 ? 'turn-old' : 'turn-new',
      }] });
    });
    function Probe() {
      latest = useGoalTaskActivity({ token: 'tok', goalId: 'g', enabled: true, includeTasks,
        pollMs: 10, failurePollMs: 25 });
      return null;
    }
    let renderer!: ReactTestRenderer;
    await act(async () => { renderer = create(React.createElement(Probe)); });
    t.after(async () => { await act(async () => renderer.unmount()); });

    function check(turn: string, stale: boolean) {
      assert.equal(latest.sessionsLoaded, true);
      assert.equal(latest.sessionsError, stale);
      assert.equal(latest.sessions.length, 1);
      assert.equal(latest.sessions[0].activeTurnId, turn);
      assert.equal(latest.sessions[0].stale, stale ? true : undefined);
      assert.equal(taskReads, includeTasks ? reads : 0);
      assert.equal(latest.taskDispatches.length, includeTasks ? 1 : 0);
      if (!includeTasks) return;
      assert.equal(latest.taskDispatches[0].title, 'Verify the draft');
      assert.equal(latest.taskDispatches[0].turnId, turn);
      const summary = deriveGoalDispatchedAgents({ goalId: 'g', taskDispatches: latest.taskDispatches });
      assert.equal(summary.liveCount, stale ? 0 : 1);
      assert.deepEqual(summary.entries[0].target, { kind: 'task', goalId: 'g', todoId: 'todo-1', sessionId: 's-1' });
    }

    assert.equal(reads, 1);
    check('turn-old', false);
    const observed = latest.observedAt;
    assert.ok(observed);
    await advance(10);
    for (const attempt of [2, 3]) {
      assert.equal(reads, attempt);
      check('turn-old', true);
      assert.equal(latest.observedAt, observed, 'failed reads must not renew the observation');
      await advance(24);
      assert.equal(reads, attempt, 'retry waits for the failure interval');
      await advance(1);
    }
    assert.equal(reads, 4);
    check('turn-new', false);
    assert.notEqual(latest.observedAt, observed);
    await advance(10);
    assert.equal(reads, 5, 'success restores the normal interval');
  });
}

test('sessions survive a transient failure only within the same viewer and host', async () => {
  const original = globalThis.fetch;
  let view: ReactTestRenderer | undefined;
  let latest!: ReturnType<typeof useGoalTaskActivity>;
  let status = 200;
  function Probe({ token, refreshNonce }: { token: string; refreshNonce: number }) {
    latest = useGoalTaskActivity({ token, refreshNonce, goalId: 'g', enabled: true, includeTasks: false });
    return null;
  }
  globalThis.fetch = async () => Response.json({ ok: true, sessions: [{
    session_id: 's-1', goal_id: 'g', channel_id: 'task.todo-1', agent_id: 'worker',
    status: 'ready', active_turn_id: 'observed', updated_at: '2026-12-18T01:00:00Z',
  }] }, { status });
  async function show(token: string, refreshNonce: number, code: number) {
    status = code;
    const element = React.createElement(Probe, { token, refreshNonce });
    await act(async () => { if (view) view.update(element); else view = create(element); });
  }
  try {
    await show('first', 0, 200);
    assert.equal(latest.sessions.length, 1);
    await show('first', 1, 500);
    assert.equal(latest.sessions[0].stale, true);
    await show('second', 1, 500);
    assert.equal(latest.sessions.length, 0);
    assert.equal(latest.observedAt, null);
    await show('second', 2, 200);
    await show('second', 3, 403);
    assert.equal(latest.sessions.length, 0);
    assert.equal(latest.sessionsLoaded, false);
    await show('first', 3, 200);
    setLoopxHostId('other');
    await show('first', 3, 500);
    assert.equal(latest.sessions.length, 0);
  } finally {
    await act(async () => view?.unmount());
    setLoopxHostId(null);
    globalThis.fetch = original;
  }
});
