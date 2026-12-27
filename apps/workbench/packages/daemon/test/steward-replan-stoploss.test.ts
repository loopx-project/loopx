import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { Store } from '../src/store.js';
import {
  DEFAULT_PLAN_FAILURE_STOP_LOSS_THRESHOLD,
  StewardDispatchService,
  evaluatePlanStopLoss,
} from '../src/steward-dispatch.js';

test('evaluatePlanStopLoss trips only when terminal failures reach threshold and queued siblings exist', () => {
  assert.equal(DEFAULT_PLAN_FAILURE_STOP_LOSS_THRESHOLD, 2);

  const singleFailure = evaluatePlanStopLoss([
    { id: 't1', status: 'failed' },
    { id: 't2', status: 'queued_workspace' },
  ]);
  assert.equal(singleFailure.tripped, false);
  assert.equal(singleFailure.failedCount, 1);

  const cascading = evaluatePlanStopLoss([
    { id: 't1', status: 'failed' },
    { id: 't2', status: 'failed' },
    { id: 't3', status: 'queued_workspace' },
    { id: 't4', status: 'queued_workspace' },
  ]);
  assert.equal(cascading.tripped, true);
  assert.equal(cascading.failedCount, 2);
  assert.deepEqual(cascading.queuedSiblingIds, ['t3', 't4']);

  const noQueued = evaluatePlanStopLoss([
    { id: 't1', status: 'failed' },
    { id: 't2', status: 'failed' },
    { id: 't3', status: 'idle' },
  ]);
  assert.equal(noQueued.tripped, false);
});

test('StewardDispatchService.tripPlanStopLoss halts only tripped plan siblings and preserves other plans in SQLite', () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-stoploss-'));
  const store = new Store(join(dir, 'state.db'));
  const fakeManager = {
    allowedWorkdirs: [dir],
    workdirsConfig: () => ({ workdirs: [dir] }),
    subscribe: () => () => {},
    notifyCoordination: () => {},
    getThread: () => null,
  };
  const dispatch = new StewardDispatchService({
    store,
    manager: fakeManager as never,
    agents: { get: () => null, list: () => [] } as never,
    getGeneralSettings: () => ({ workdirs: [dir] }) as never,
  });

  try {
    const now = '2026-12-07T08:00:00Z';
    const insert = store.db.prepare(
      `INSERT INTO steward_tasks (
        id, plan_id, title, objective, done_when_json, readonly, agent,
        source_cwd, resolved_cwd, lock_dir, workspace_policy, workspace_resolved_json,
        status, queue_seq, client_request_id, created_at, updated_at
      ) VALUES (?, ?, ?, 'objective', '[]', 0, 'codex', ?, ?, ?, 'direct', '{}', ?, ?, ?, ?, ?)`,
    );
    // Plan A: 2 failed + 2 queued_workspace siblings
    insert.run('a1', 'plan_A', 'A1', dir, dir, dir, 'failed', 1, null, now, now);
    insert.run('a2', 'plan_A', 'A2', dir, dir, dir, 'failed', 2, null, now, now);
    insert.run('a3', 'plan_A', 'A3', dir, dir, dir, 'queued_workspace', 3, 'req-a3', now, now);
    insert.run('a4', 'plan_A', 'A4', dir, dir, dir, 'queued_workspace', 4, 'req-a4', now, now);
    // Plan B (unrelated): 1 queued_workspace on the same lockDir
    insert.run('b1', 'plan_B', 'B1', dir, dir, dir, 'queued_workspace', 5, 'req-b1', now, now);

    assert.equal(dispatch.isPlanStopLossTripped('plan_A'), true);
    assert.equal(dispatch.isPlanStopLossTripped('plan_B'), false);

    const halted = dispatch.tripPlanStopLoss('plan_A', 'a2', 'compile failed');
    assert.deepEqual(halted, ['a3', 'a4']);

    const row = (id: string) =>
      store.db.prepare(`SELECT status, error_message, client_request_id FROM steward_tasks WHERE id = ?`).get(id) as {
        status: string;
        error_message: string | null;
        client_request_id: string | null;
      };
    assert.equal(row('a3').status, 'cancelled');
    assert.ok(row('a3').error_message?.startsWith('stop_loss_tripped:'));
    assert.equal(row('a3').client_request_id, null);
    assert.equal(row('a4').status, 'cancelled');
    // Unrelated Plan B remains completely untouched.
    assert.equal(row('b1').status, 'queued_workspace');
    assert.equal(row('b1').client_request_id, 'req-b1');

    // Second invocation is idempotent (no remaining queued siblings).
    assert.deepEqual(dispatch.tripPlanStopLoss('plan_A', 'a2', 'compile failed'), []);
  } finally {
    dispatch.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
