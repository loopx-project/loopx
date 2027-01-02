import assert from "node:assert/strict";
import test from "node:test";

import {
  QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
  QUOTA_RECENT_RUNS_RESULT_SCHEMA,
  agentDeliveryHistory,
  buildMonitorDebtArbitration,
  consecutiveUnchangedMonitorObservations,
  evaluateQuotaRecentRunsPolicy,
  latestUnchangedMonitorObservation,
  recentExternalMonitorObservationUnchanged,
} from "../../loopx/control_plane/quota/recent_runs_policy.ts";

test("consecutiveUnchangedMonitorObservations skips bookkeeping and peers, stops at work, and preserves Python whitespace", () => {
  const runs = [
    {classification: "quota_scheduler_ack", history_owner: "agent-a"},
    {
      classification: "quota_monitor_poll",
      history_owner: "agent-b",
      monitor_event: {monitor_mode: "monitor_observed_without_material_transition"},
    },
    {
      classification: "quota_monitor_poll",
      history_owner: "agent-a",
      generated_at: "2026-12-28T01:00:00Z",
      monitor_event: {
        monitor_mode: "\u0085monitor_quiet_until_material_transition",
        todo_id: "todo_mon_1",
        target_key: "pr#1",
      },
    },
    {classification: "state_refreshed", history_owner: "agent-a"},
    {
      classification: "quota_monitor_poll",
      history_owner: "agent-a",
      generated_at: "2026-12-28T00:50:00Z",
      health_check: "monitor observation unchanged",
      todo_id: "todo_mon_2",
    },
    {classification: "bounded_progress", history_owner: "agent-a"},
  ];

  const obs = consecutiveUnchangedMonitorObservations({
    runs,
    agentId: "agent-a",
    scanLimit: 12,
  });
  assert.equal(obs.length, 2);
  assert.equal(obs[0].todo_id, "todo_mon_1");
  assert.equal(obs[0].monitor_mode, "monitor_quiet_until_material_transition");
  assert.equal(obs[1].todo_id, "todo_mon_2");

  const debt = buildMonitorDebtArbitration({
    runs,
    agentId: "agent-a",
    threshold: 2,
  });
  assert.equal(debt.schema_version, "monitor_debt_arbitration_v0");
  assert.equal(debt.active, true);
  assert.equal(debt.consecutive_unchanged_monitor_turns, 2);

  // BOM prefix must NOT be stripped as Python whitespace
  const bomRuns = [
    {
      classification: "quota_monitor_poll",
      history_owner: "agent-a",
      monitor_event: {monitor_mode: "\ufeffmonitor_quiet_until_material_transition"},
    },
  ];
  assert.deepEqual(
    consecutiveUnchangedMonitorObservations({
      runs: bomRuns,
      agentId: "agent-a",
      scanLimit: 12,
    }),
    [],
  );
});

test("agentDeliveryHistory builds anchor with checkpoint/path_delta and counts distinct progress turns", () => {
  const runs = [
    {
      classification: "quota_slot_spent",
      raw_owner: "agent-a",
    },
    {
      classification: "bounded_progress",
      raw_owner: "agent-a",
      todo_id: "TODO_ALPHA",
      delivery_outcome: "outcome_progress",
      generated_at: "2026-12-28T02:00:00Z",
      progress_turn_instance_id: "turn-2",
      vision_checkpoint: {
        agent_id: "agent-a",
        schema_version: "vision_checkpoint_v0",
      },
      agent_vision: {
        agent_id: "agent-a",
        path_delta: {outcome: "continue"},
      },
    },
    {
      classification: "quota_monitor_poll",
      raw_owner: "agent-a",
    },
    {
      classification: "bounded_progress",
      raw_owner: "agent-a",
      todo_id: "todo_alpha",
      delivery_outcome: "primary_goal_outcome",
      progress_turn_instance_id: "turn-1",
    },
  ];
  const {anchor, progress} = agentDeliveryHistory({
    runs,
    agentId: "agent-a",
    scanLimit: 12,
  });
  assert.deepEqual(anchor, {
    todo_id: "todo_alpha",
    delivery_outcome: "outcome_progress",
    generated_at: "2026-12-28T02:00:00Z",
    delivery_boundary: "semantic_closeout",
    path_delta: {outcome: "continue"},
  });
  assert.deepEqual(progress, ["todo_alpha", "todo_alpha"]);
});

test("recent and latest unchanged monitor observation respect material_change and newer work", () => {
  const runsWithLaterWork = [
    {classification: "bounded_progress", history_owner: "agent-a"},
    {
      classification: "quota_monitor_poll",
      history_owner: "agent-a",
      generated_at: "2026-12-28T00:00:00Z",
      monitor_event: {monitor_mode: "pr_observed_without_material_transition"},
    },
  ];
  assert.equal(
    latestUnchangedMonitorObservation({runs: runsWithLaterWork, agentId: "agent-a"}),
    null,
  );
  const recent = recentExternalMonitorObservationUnchanged({
    runs: runsWithLaterWork,
    agentId: "agent-a",
    scanLimit: 8,
  });
  assert.equal(recent?.reason, "recent monitor observation was unchanged");
});

test("handler dispatches operations and fails closed on invalid requests", () => {
  const res = evaluateQuotaRecentRunsPolicy({
    schema_version: QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
    operation: "latest_unchanged_monitor_observation",
    runs: [],
    agent_id: null,
  });
  assert.equal(res.schema_version, QUOTA_RECENT_RUNS_RESULT_SCHEMA);
  assert.equal(res.observation, null);

  assert.throws(
    () =>
      evaluateQuotaRecentRunsPolicy({
        schema_version: "bad",
        operation: "latest_unchanged_monitor_observation",
        runs: [],
      }),
    /schema_version/,
  );
  assert.throws(
    () =>
      evaluateQuotaRecentRunsPolicy({
        schema_version: QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
        operation: "bad_op",
        runs: [],
      }),
    /unsupported operation/,
  );
});
