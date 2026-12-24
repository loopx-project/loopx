import assert from "node:assert/strict";
import test from "node:test";

import { createEffectRuntimeHandlers } from "../../loopx/control_plane/effect_runtime_handlers.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import {
  GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
  RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
  RUN_CONTEXT_RETENTION_RESULT_SCHEMA,
  evaluateRunContextRetentionPolicy,
  goalSemanticHistoryFromRuns,
  latestRunsWithAgentContext,
  selectGoalSemanticHistoryFromRuns,
} from "../../loopx/control_plane/runtime/run_context_retention_policy.ts";

test("goalSemanticHistoryFromRuns selects per-agent slots, vision retirement, owner correction, and evidence delivery", () => {
  const runs: JsonObject[] = [
    {
      generated_at: "2026-12-20T12:00:00Z",
      agent_id: "worker-a",
      human_reward: { decision: "accept", reward: 1 },
      recommended_action_resolution: {
        recommended_action_source: "explicit_arg",
        recommended_action: "ship fix",
      },
      vision_checkpoint: {
        satisfied: true,
        decision: "retired_or_superseded",
        triggers: [{ kind: "material_delivery_outcome" }],
      },
    },
    {
      generated_at: "2026-12-20T11:00:00Z",
      agent_id: "worker-a",
      run_id: "run-ev",
      goal_id: "goal-1",
      todo_id: "todo_alpha",
      delivery_outcome: "outcome_progress",
      progress_observation: {
        schema_version: "typed_progress_observation_v0",
        result_class: "advanced",
        work_item_id: "todo_alpha",
        evidence_ids: ["ev-1"],
      },
      agent_vision: { state: "vision_patch_proposed" },
      autonomous_replan_ack: {
        recorded: true,
        semantic_delta: { accepted: true, obligation_id: "obl-1" },
      },
      replan_ack_feedback: { reason: "rejected earlier" },
    },
    {
      generated_at: "2026-12-20T10:00:00Z",
      agent_id: "worker-b",
      agent_vision: { state: "vision_patch_proposed" },
    },
  ];

  const history = goalSemanticHistoryFromRuns(runs, "2026-12-20T12:05:00Z");
  assert.equal(history.schema_version, GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION);
  assert.equal(
    (history.latest_owner_correction_run as JsonObject).generated_at,
    "2026-12-20T12:00:00Z",
  );
  const agents = history.agents as JsonObject[];
  assert.equal(agents.length, 2);

  const workerA = agents.find((a) => a.agent_id === "worker-a")!;
  assert.equal(workerA.vision_retired_at, "2026-12-20T12:00:00Z");
  assert.equal("latest_agent_vision_run" in workerA, false);
  assert.equal((workerA.latest_lane_step_run as JsonObject).generated_at, "2026-12-20T12:00:00Z");
  assert.equal((workerA.latest_vision_checkpoint_run as JsonObject).generated_at, "2026-12-20T12:00:00Z");
  assert.equal((workerA.latest_outcome_vision_checkpoint_run as JsonObject).generated_at, "2026-12-20T12:00:00Z");
  assert.equal((workerA.latest_autonomous_replan_ack_run as JsonObject).generated_at, "2026-12-20T11:00:00Z");
  assert.equal((workerA.latest_replan_ack_feedback_run as JsonObject).generated_at, "2026-12-20T11:00:00Z");
  assert.equal((workerA.latest_material_milestone_run as JsonObject).generated_at, "2026-12-20T11:00:00Z");
  assert.equal((workerA.latest_evidence_delivery_run as JsonObject).run_id, "run-ev");

  const workerB = agents.find((a) => a.agent_id === "worker-b")!;
  assert.equal((workerB.latest_agent_vision_run as JsonObject).generated_at, "2026-12-20T10:00:00Z");
});

test("selectGoalSemanticHistoryFromRuns qualifies active blocked retries in-process", () => {
  const runs: JsonObject[] = [
    {
      generated_at: "2026-12-20T12:00:00Z",
      agent_id: "worker-a",
      todo_id: "todo_retry1",
      turn_instance_id: "turn-1",
      delivery_outcome: "outcome_gap",
      progress_observation: {
        schema_version: "typed_progress_observation_v0",
        result_class: "blocked",
      },
      blocked_retry: {
        schema_version: "quota_blocked_retry_v0",
        source: "turn_settlement",
        todo_id: "todo_retry1",
        observed_at: "2026-12-20T12:00:00Z",
        due_at: "2026-12-20T12:10:00Z",
        resume_when: "resume_at:2026-12-20T12:10:00Z",
      },
    },
  ];

  const active = selectGoalSemanticHistoryFromRuns(runs, "2026-12-20T12:05:00Z");
  assert.deepEqual(active.active_blocked_retry_indexes, [0]);
  assert.equal(active.qualified_candidate_count, 1);

  const expired = selectGoalSemanticHistoryFromRuns(runs, "2026-12-20T12:15:00Z");
  assert.deepEqual(expired.active_blocked_retry_indexes, []);
  assert.equal(expired.qualified_candidate_count, 1);
});

test("latestRunsWithAgentContext retains lane-scoped material rows and accepted ACKs past interleaved peers", () => {
  const runs: JsonObject[] = [
    { id: "r0", agent_id: "peer-1", classification: "progress" },
    { id: "r1", agent_id: "peer-2", classification: "progress" },
    { id: "r2", agent_id: "worker-a", classification: "quota_slot_spent" },
    {
      id: "r3",
      agent_id: "worker-a",
      classification: "replan_noop",
      autonomous_replan_ack: { recorded: true, semantic_delta: { accepted: true } },
    },
    { id: "r4", agent_id: "worker-a", classification: "progress" },
    { id: "r5", agent_id: "worker-a", classification: "progress" },
  ];

  // Goal window only (limit=2) keeps r0, r1, plus lane window (lookback=2) keeps r3 (accepted ACK) and r4, skipping neutral r2.
  const selected = latestRunsWithAgentContext(runs, 2, "worker-a", 2);
  assert.deepEqual(
    selected.map((r) => r.id),
    ["r0", "r1", "r3", "r4"],
  );

  // Absent lane falls back to strict goal window.
  const absentLane = latestRunsWithAgentContext(runs, 2, "worker-z", 2);
  assert.deepEqual(
    absentLane.map((r) => r.id),
    ["r0", "r1"],
  );
});

test("runtime.run_context_retention.project handler dispatches cleanly and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("runtime.run_context_retention.project");
  assert.ok(handler !== undefined);

  const res = (await handler({
    schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
    operation: "select_latest_runs_window",
    runs: [{ agent_id: "worker-a", classification: "progress" }],
    limit: 1,
    agent_lane_id: "worker-a",
  })) as JsonObject;
  assert.equal(res.schema_version, RUN_CONTEXT_RETENTION_RESULT_SCHEMA);
  assert.deepEqual(res.selected_indexes, [0]);

  assert.throws(
    () =>
      evaluateRunContextRetentionPolicy({
        schema_version: "wrong_schema",
        operation: "select_semantic_history",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateRunContextRetentionPolicy({
        schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});

test("retained vision projection strips unrelated fields and preserves absent slots", () => {
  const project = (runs: unknown[]) => evaluateRunContextRetentionPolicy({
    schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
    operation: "compact_semantic_visions",
    runs,
  });
  assert.deepEqual(project([
    { agent_vision: { agent_id: "a", secret_detail: "omit" }, note: "omit" },
    { vision_checkpoint: { satisfied: false, delivery_boundary: "semantic_closeout" } },
    { agent_vision: {}, vision_checkpoint: null },
  ]).runs, [
    { agent_vision: { agent_id: "a" } },
    { vision_checkpoint: { satisfied: false } },
    {},
  ]);
  assert.throws(() => project([{}, null]), EffectRuntimeRequestError);
});

test("select_window_and_semantic_history matches separate operations and fails closed", () => {
  const observedAt = "2026-08-09T00:05:00Z";
  const runs: JsonObject[] = [
    {
      agent_id: "peer-agent",
      classification: "state_refreshed",
      human_reward: { decision: "correct_direction" },
    },
    {
      monitor_target: { agent_id: "worker-a" },
      classification: "state_refreshed",
    },
    {
      agent_id: "worker-a",
      classification: "quota_slot_spent",
    },
    {
      agent_id: "worker-a",
      todo_id: "todo_blocked001",
      turn_instance_id: "turn-blocked-1",
      classification: "state_refreshed",
      delivery_outcome: "outcome_gap",
      progress_observation: { result_class: "blocked" },
      blocked_retry: {
        schema_version: "quota_blocked_retry_v0",
        source: "turn_settlement",
        todo_id: "todo_blocked001",
        observed_at: "2026-08-09T00:04:00Z",
        due_at: "2026-08-09T00:10:00Z",
        resume_when: "resume_at:2026-08-09T00:10:00Z",
      },
      vision_checkpoint: {
        agent_id: "worker-a",
        decision: "patched",
        satisfied: true,
        triggers: [{ kind: "material_delivery_outcome" }],
      },
    },
  ];

  const separateWindow = evaluateRunContextRetentionPolicy({
    schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
    operation: "select_latest_runs_window",
    runs,
    limit: 1,
    agent_lane_id: "worker-a",
    periodic_lookback: 2,
  });
  const separateSemantic = evaluateRunContextRetentionPolicy({
    schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
    operation: "select_semantic_history",
    runs,
    observed_at: observedAt,
  });
  const combined = evaluateRunContextRetentionPolicy({
    schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
    operation: "select_window_and_semantic_history",
    runs,
    observed_at: observedAt,
    limit: 1,
    agent_lane_id: "worker-a",
    periodic_lookback: 2,
  });

  assert.equal(combined.schema_version, RUN_CONTEXT_RETENTION_RESULT_SCHEMA);
  assert.equal(combined.operation, "select_window_and_semantic_history");
  assert.deepEqual(combined.selected_indexes, separateWindow.selected_indexes);
  assert.equal(
    combined.latest_owner_correction_index,
    separateSemantic.latest_owner_correction_index,
  );
  assert.deepEqual(
    combined.active_blocked_retry_indexes,
    separateSemantic.active_blocked_retry_indexes,
  );
  assert.equal(
    combined.qualified_candidate_count,
    separateSemantic.qualified_candidate_count,
  );
  assert.deepEqual(combined.agents, separateSemantic.agents);

  assert.throws(
    () =>
      evaluateRunContextRetentionPolicy({
        schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
        operation: "select_window_and_semantic_history",
        runs,
        limit: 1,
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateRunContextRetentionPolicy({
        schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
        operation: "select_window_and_semantic_history",
        runs,
        observed_at: observedAt,
        limit: "1",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateRunContextRetentionPolicy({
        schema_version: RUN_CONTEXT_RETENTION_REQUEST_SCHEMA,
        operation: "select_window_and_semantic_history",
        runs: [null],
        observed_at: observedAt,
        limit: 1,
      }),
    EffectRuntimeRequestError,
  );
});
