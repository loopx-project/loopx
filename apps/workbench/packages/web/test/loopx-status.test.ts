import assert from 'node:assert/strict';
import test from 'node:test';

import { parseGoalDetail } from '../src/loopx/goal-detail.js';
import { parseLoopxStatus, sortGoalTree } from '../src/loopx/status.js';

const payload = (goals: unknown[]) => ({ run_history: { goals }, attention_queue: { items: [] } });

test('the narrow slice parses goals and the attention rows', () => {
  const status = parseLoopxStatus(payload([
    { id: 'g1', display_name: '一个 Goal', status: 'active', activation_state: 'active', parent_goal_id: null },
    { id: 'g2', display_name: '子 Goal', status: 'active', activation_state: 'active', parent_goal_id: 'g1' },
  ]));
  assert.equal(status.goals.length, 2);
  assert.equal(status.goals[1]!.parentId, 'g1');
  const sorted = sortGoalTree(status.goals);
  assert.ok(sorted[0]!.goalId === 'g1' && sorted[1]!.goalId === 'g2', 'the parent sorts before its child');
});

test('run-history ghosts of a deleted Goal stay out of the workbench lists', () => {
  const status = parseLoopxStatus(payload([
    { id: 'gone', activation_state: 'active', status: 'legacy-runtime' },
    { id: 'kept', display_name: '还在', status: 'active', activation_state: 'active' },
  ]));
  assert.deepEqual(status.goals.map(goal => goal.goalId), ['kept']);
});

test('a missing goals array is refused, not guessed into empty', () => {
  assert.throws(() => parseLoopxStatus({ run_history: {}, attention_queue: { items: [] } }), /run_history.goals/);
});

test('directory and scoped detail project only this Goal’s typed observations', () => {
  const at = '2026-06-01T10:00:00Z';
  const row = {
    id: 'g', host_thread_activity: {
      schema_version: 'loopx_host_thread_activity_v0', observed_at: at, completeness: 'partial',
      threads: [{ agent_id: 'a', host_surface: 'acp', state: 'unknown', reason: 'record_unrecognized',
        turn_started_at: at, last_turn_ended_at: at, thread_id: 'private' }],
    },
    subagent_activity: { source: 'run_history', parent_goal_id: 'g', visible_child_count: 1, child_count: 2,
      active_count: 1, completed_count: 1, quota_spend_slots: 3, items: [{ run_id: 'r', goal_id: 'child',
        parent_run_id: 'p', spawned_by_goal_id: 'g', agent_role: 'audit', state: 'active', claim_id: 'c',
        approval_state: 'ready', handoff_summary: 'Review', quota_spend_slots: 2, touched_paths: ['private'] }] },
    host_worker_observations: { goal_id: 'g', read_status: 'read', rows: [{ agent_id: 'a', status: 'replan_paused',
      obligation_id: 'o', turn_instance_id: 't', observed_at: at }] },
  };
  function reads(value: object) {
    const data = { ...payload([{ id: 'other' }, value]), goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g' }] } };
    return [parseLoopxStatus(data).goals[1]!, parseGoalDetail(data, 'g')];
  }
  for (const goal of reads(row)) {
    assert.deepEqual(goal.hostTurns?.threads, [{ agent: 'a', host: 'acp', state: 'unknown', reason: 'record_unrecognized',
      turnStartedAt: at, lastTurnEndedAt: at, lastEventAt: null }]);
    assert.deepEqual(goal.subagentActivity, { source: 'run_history', parentGoalId: 'g', visibleChildCount: 1, childCount: 2,
      activeCount: 1, completedCount: 1, quotaSpendSlots: 3, items: [{ runId: 'r', goalId: 'child', parentRunId: 'p',
        spawnedByGoalId: 'g', agentRole: 'audit', state: 'active', claimId: 'c', approvalState: 'ready',
        handoffSummary: 'Review', quotaSpendSlots: 2 }] });
    assert.deepEqual(goal.hostWorkerObservations, { goalId: 'g', readStatus: 'read', rows: [{ agentId: 'a',
      status: 'replan_paused', obligationId: 'o', turnInstanceId: 't', observedAt: at }] });
  }
  for (const value of [undefined, null, {}, { ...row.subagent_activity, items: [] },
    { ...row.host_worker_observations, rows: [null] }]) {
    for (const goal of reads({ id: 'g', subagent_activity: value, host_worker_observations: value })) {
      assert.equal(goal.hostTurns, null);
      assert.equal(goal.subagentActivity, null);
      assert.equal(goal.hostWorkerObservations, null);
    }
  }
});
