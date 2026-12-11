import assert from "node:assert/strict";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  ackBindsTriggerCheckpoints,
  ackMatchesAgent,
  ackMatchesFrontier,
  candidatesForObligation,
  compactAutonomousReplanAck,
  evaluateAutonomousReplanAckPolicy,
  latestAckForProjection,
  latestMonitorFrontierIdentity,
  watchLaneContinuationTodoIds,
} from "../../loopx/control_plane/work_items/autonomous_replan_ack_policy.ts";

function buildAck(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: "autonomous_replan_ack_v0",
    recorded: true,
    source: "refresh_state",
    frontier_identity: "f-1",
    semantic_delta: {
      schema_version: "replan_semantic_delta_v0",
      accepted: true,
      outcomes: ["fresh_vision_path_outcome"],
      satisfying_outcomes: [],
      required_any_of: ["fresh_vision_path_outcome"],
      trigger_kinds: ["long_todo_chain"],
      trigger_checkpoints: [
        { kind: "long_todo_chain", frontier_revision: "rev-1" },
      ],
      obligation_id: "replan-0123456789abcdef",
      reason: "",
    },
    ...overrides,
  };
}

test("compactAutonomousReplanAck preserves explicit null run.todo_source, caps auto_evidence at 6, and extracts path_disposition", () => {
  const rawAck = buildAck({
    todo_source: { provider: "ack-src" },
    delta_contract: {
      schema_version: "repair_delta_v0",
      delta_present: true,
      delta_kinds: ["", "watch_lane_continuation"],
      auto_evidence: Array.from({ length: 9 }, (_, i) => ({
        kind: i === 0 ? "watch_lane_continuation" : `extra_${i}`,
        todo_ids: i === 0 ? ["t1", " t1 ", "t2", ""] : [],
      })),
    },
  });

  const compactedWithRunNull = compactAutonomousReplanAck({
    goal_id: "g1",
    agent_id: "antigravity",
    turn_instance_id: "turn:1",
    generated_at: "2026-08-19T12:00:00Z",
    todo_source: null,
    agent_vision: { path_delta: { outcome: "replan" } },
    autonomous_replan_ack: rawAck,
  });
  assert.ok(compactedWithRunNull);
  assert.equal(Object.hasOwn(compactedWithRunNull, "todo_source"), false);
  assert.equal(compactedWithRunNull.path_disposition, "replan");
  const dc = compactedWithRunNull.delta_contract as Record<string, unknown>;
  assert.deepEqual(dc.delta_kinds, ["watch_lane_continuation"]);
  assert.equal((dc.auto_evidence as unknown[]).length, 6);
  assert.deepEqual(watchLaneContinuationTodoIds(rawAck.delta_contract), ["t1", "t2"]);

  const compactedFallback = compactAutonomousReplanAck({
    goal_id: "g1",
    agent_id: "antigravity",
    autonomous_replan_ack: rawAck,
  });
  assert.deepEqual(compactedFallback?.todo_source, { provider: "ack-src" });

  assert.equal(compactAutonomousReplanAck(null), null);
  assert.equal(
    compactAutonomousReplanAck({ autonomous_replan_ack: buildAck({ recorded: false }) }),
    null,
  );
});

test("candidatesForObligation deduplicates by turn, generated_at, obligation_id and validates limit", () => {
  const runs = [1, 2, 2, 3].map((idx) => ({
    goal_id: "g1",
    agent_id: "antigravity",
    turn_instance_id: `turn:${idx}`,
    generated_at: `2026-08-19T12:0${idx}:00Z`,
    autonomous_replan_ack: buildAck(),
  }));

  const selected = candidatesForObligation(runs, "g1", "antigravity", "replan-0123456789abcdef", 2);
  assert.equal(selected.length, 2);
  assert.equal(selected[0]?.turn_instance_id, "turn:1");
  assert.equal(selected[1]?.turn_instance_id, "turn:2");

  const allUnique = candidatesForObligation(runs, "g1", "antigravity", "replan-0123456789abcdef", 8);
  assert.equal(allUnique.length, 3);

  assert.deepEqual(candidatesForObligation(runs, "g1", "antigravity", "replan-0123456789abcdef", 0), []);
  assert.deepEqual(candidatesForObligation(runs, "g1", "antigravity", "replan-0123456789abcdef", true), []);
});

test("latestMonitorFrontierIdentity handles single vs multiple watch todos and conflicting agent_ids", () => {
  const watchRuns = [
    { agent_id: "antigravity", classification: "bounded_progress" },
    {
      agent_id: "antigravity",
      classification: "quota_monitor_poll",
      monitor_target: {
        monitor_mode: "monitor_quiet_until_material_transition",
        target_id: "watch-1",
      },
    },
  ];
  assert.equal(latestMonitorFrontierIdentity(watchRuns, "antigravity", false, []), null);
  assert.equal(latestMonitorFrontierIdentity(watchRuns, "antigravity", true, ["t1"]), "watch-1");
  assert.equal(latestMonitorFrontierIdentity(watchRuns, "antigravity", true, ["t1", "t2"]), null);

  const mismatchRuns = [
    {
      agent_id: "antigravity",
      classification: "quota_monitor_poll",
      monitor_target: {
        agent_id: "other-agent",
        monitor_mode: "blocked_successor_wait_without_material_transition",
        frontier_identity: "blocked:1",
      },
    },
  ];
  assert.equal(latestMonitorFrontierIdentity(mismatchRuns, "antigravity", false, []), null);
});

test("ackMatchesFrontier compares microsecond precision and handles invalid inputs", () => {
  const obl = {
    frontier_identity: "f-1",
    triggers: [{ latest_generated_at: "2026-08-19T12:00:00.000002Z" }],
  };
  assert.equal(
    ackMatchesFrontier({ frontier_identity: "f-1", generated_at: "2026-08-19T12:00:00.000002Z" }, obl),
    true,
  );
  assert.equal(
    ackMatchesFrontier({ frontier_identity: "f-1", generated_at: "2026-08-19T12:00:00.000001Z" }, obl),
    false,
  );
  assert.equal(
    ackMatchesFrontier({ frontier_identity: "f-1", generated_at: "not-a-timestamp" }, obl),
    true,
  );
  assert.equal(ackMatchesAgent({ agent_id: "antigravity" }, "antigravity"), true);
  assert.equal(ackMatchesAgent({ agent_id: "other" }, "antigravity"), false);
});

test("latestAckForProjection respects 6-material-run window for legacy ACKs and preserves checkpointed ACKs", () => {
  const belowWindow = Array.from({ length: 5 }, (_, i) => ({
    agent_id: "antigravity",
    classification: `step_${i}`,
  }));
  const material = Array.from({ length: 6 }, (_, i) => ({
    agent_id: "antigravity",
    classification: `step_${i}`,
  }));
  const neutral = Array.from({ length: 12 }, () => ({
    agent_id: "antigravity",
    classification: "quota_slot_spent",
  }));
  const legacyAckRun = {
    goal_id: "g1",
    agent_id: "antigravity",
    autonomous_replan_ack: buildAck({
      semantic_delta: { accepted: true, outcomes: ["x"] },
    }),
  };
  const checkpointedRun = {
    goal_id: "g1",
    agent_id: "antigravity",
    autonomous_replan_ack: buildAck(),
  };

  assert.equal(ackBindsTriggerCheckpoints(buildAck()), true);
  assert.equal(latestAckForProjection([...neutral, legacyAckRun], ["quota_slot_spent"]) !== null, true);
  assert.equal(latestAckForProjection([...belowWindow, legacyAckRun], ["quota_slot_spent"]) !== null, true);
  assert.equal(latestAckForProjection([...material, legacyAckRun], ["quota_slot_spent"]), null);
  assert.equal(latestAckForProjection([...material, checkpointedRun], ["quota_slot_spent"]) !== null, true);
});

test("evaluateAutonomousReplanAckPolicy rejects malformed requests", () => {
  assert.throws(() => evaluateAutonomousReplanAckPolicy("bad"), EffectRuntimeRequestError);
  assert.throws(() => evaluateAutonomousReplanAckPolicy({ operation: "unknown_op" }), EffectRuntimeRequestError);
});
