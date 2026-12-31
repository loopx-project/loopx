import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  AUTONOMOUS_REPLAN_ACK_HISTORY_REQUEST_SCHEMA,
  AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
  dropUnownedRecordedReplanAcks,
  evaluateAutonomousReplanAckHistoryPolicy,
  resolveWritebackOrderAttachments,
} from "../../loopx/control_plane/work_items/autonomous_replan_ack_history_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

const GOAL_ID = "goal-ack-ts";
const AGENT_ID = "agent-codex";
const OBLIGATION_ID = "replan-0123456789abcdef";
const GINST_A = `ginst_${"a".repeat(32)}`;
const GINST_B = `ginst_${"b".repeat(32)}`;

test("dropUnownedRecordedReplanAcks enforces alias vs exact GoalRef ownership and rejects mismatched owner", () => {
  const refA = { goal_id: GOAL_ID, goal_instance_id: GINST_A };
  const refB = { goal_id: GOAL_ID, goal_instance_id: GINST_B };
  const runs = [
    { has_goal_ref: false, goal_ref: null, ack_recorded: true },
    { has_goal_ref: true, goal_ref: null, ack_recorded: true },
    { has_goal_ref: true, goal_ref: refA, ack_recorded: true },
    { has_goal_ref: true, goal_ref: refB, ack_recorded: true },
    { has_goal_ref: true, goal_ref: refB, ack_recorded: false },
  ];

  // Alias owner keeps no-goal_ref ACK + non-ACK rows, drops null-goal_ref and exact-ref ACKs.
  assert.deepEqual(dropUnownedRecordedReplanAcks(runs, GOAL_ID, null), {
    kept_indexes: [0, 4],
    changed: true,
  });

  // Exact owner A keeps refA ACK + non-ACK rows, drops alias/null/refB ACKs.
  assert.deepEqual(dropUnownedRecordedReplanAcks(runs, GOAL_ID, refA), {
    kept_indexes: [2, 4],
    changed: true,
  });

  assert.throws(
    () => dropUnownedRecordedReplanAcks(runs, "other-goal", refA),
    /does not match goal_id/,
  );
});

test("resolveWritebackOrderAttachments binds by obligation id or retained todo/effect receipt and checks admission order", () => {
  const refA = { goal_id: GOAL_ID, goal_instance_id: GINST_A };
  const attachments = resolveWritebackOrderAttachments({
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    obligation_id: OBLIGATION_ID,
    guard_recorded_at: "2026-08-19T12:00:00Z",
    guard_turn_instance_id: "guard-1",
    admission_event_id: "evt-adm",
    owner_goal_ref: refA,
    candidate_turns: ["turn:early", "turn:direct", "turn:receipt"],
    owned_runs: [
      {
        has_goal_ref: true,
        goal_ref: refA,
        turn_instance_id: "turn:receipt",
        ack_obligation_id: OBLIGATION_ID,
        todo_id: "todo-5",
        settlement_effect_id: "eff-5",
      },
    ],
    events: [
      {
        has_goal_ref: true,
        goal_ref: refA,
        event_kind: "refresh_state",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: "turn:early",
        recorded_at: "2026-08-19T11:59:00Z",
        details: {
          autonomous_replan_recorded: true,
          replan_obligation_id: OBLIGATION_ID,
        },
      },
      {
        has_goal_ref: true,
        goal_ref: refA,
        event_kind: "quota_should_run",
        event_id: "evt-adm",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: "guard-1",
        recorded_at: "2026-08-19T12:00:00Z",
      },
      {
        has_goal_ref: true,
        goal_ref: refA,
        event_kind: "refresh_state",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: "turn:direct",
        recorded_at: "2026-08-19T12:00:05Z",
        details: {
          autonomous_replan_recorded: true,
          replan_obligation_id: OBLIGATION_ID,
        },
      },
      {
        has_goal_ref: true,
        goal_ref: refA,
        event_kind: "refresh_state",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: "turn:receipt",
        todo_id: "todo-5",
        recorded_at: "2026-08-19T12:00:06Z",
        details: {
          autonomous_replan_recorded: true,
          replan_obligation_id: null,
          settlement_effect_id: "eff-5",
        },
      },
    ],
  });

  assert.equal(attachments[0]?.writeback_follows_admission, false);
  assert.equal(attachments[1]?.writeback_follows_admission, true);
  assert.equal(attachments[2]?.writeback_follows_admission, true);
  assert.equal(attachments[2]?.writeback_turn_instance_id, "turn:receipt");
});

test("work_item.autonomous_replan_ack_history.project handler dispatches and fails closed", async () => {
  const response = (await dispatchEffectRuntimeMethod(
    handlers,
    "work_item.autonomous_replan_ack_history.project",
    {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_REQUEST_SCHEMA,
      operation: "drop_unowned",
      goal_id: GOAL_ID,
      goal_ref: null,
      runs: [{ has_goal_ref: false, ack_recorded: true }],
    },
  )) as Record<string, unknown>;
  assert.equal(
    response.schema_version,
    AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
  );
  assert.deepEqual(response.kept_indexes, [0]);
  assert.equal(response.changed, false);

  assert.throws(
    () =>
      evaluateAutonomousReplanAckHistoryPolicy({
        schema_version: "wrong_v0",
        operation: "drop_unowned",
        runs: [],
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateAutonomousReplanAckHistoryPolicy({
        schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_REQUEST_SCHEMA,
        operation: "drop_unowned",
        runs: "not-array",
      }),
    /runs must be an array/,
  );
});
