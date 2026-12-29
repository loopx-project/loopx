import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { useGoalTaskActivity } from '../src/loopx/use-goal-task-activity';
import { setLoopxHostId } from '../src/loopx/host-url';

const tick = (ms = 0) => new Promise<void>(resolve => setTimeout(resolve, ms));

test('continuous session-read 5xx preserves the last observation but marks every old turn stale', async () => {
  const savedFetch = globalThis.fetch;
  let calls = 0;
  let latest: any = null;
  let renderer: ReactTestRenderer | undefined;
  setLoopxHostId('host-a');
  globalThis.fetch = async () => {
    calls++;
    if (calls === 1) {
      return Response.json({ ok: true, sessions: [{
        session_id: 's-1', goal_id: 'g', channel_id: 'task.todo-1', agent_id: 'worker-a',
        status: 'ready', active_turn_id: 'turn-old', updated_at: '2026-12-18T01:00:00Z',
      }] });
    }
    return Response.json({ ok: false, error: 'temporary' }, { status: 500 });
  };
  function Probe() {
    latest = useGoalTaskActivity({
      token: 'tok', goalId: 'g', enabled: true, includeTasks: false,
      pollMs: 10, failurePollMs: 10,
    });
    return null;
  }
  try {
    await act(async () => { renderer = create(React.createElement(Probe)); await tick(); });
    for (let i = 0; i < 30 && !latest?.observedAt; i++) {
      await act(async () => { await tick(10); });
    }
    assert.equal(latest.sessions.length, 1);
    assert.equal(latest.sessions[0].stale, undefined);
    const observedAt = latest.observedAt as string;
    assert.ok(observedAt);

    for (let i = 0; i < 30 && calls < 3; i++) {
      await act(async () => { await tick(10); });
    }
    assert.ok(calls >= 3, 'polling continues after repeated failures');
    assert.equal(latest.observedAt, observedAt, 'failure is not recorded as a successful observation');
    assert.equal(latest.sessions[0].stale, true);
    assert.equal(latest.taskDispatches.length, 0, 'includeTasks=false does not fabricate Todo joins');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    setLoopxHostId(null);
  }
});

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
