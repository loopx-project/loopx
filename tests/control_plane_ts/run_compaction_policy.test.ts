import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
  RUNTIME_RUN_COMPACTION_RESULT_SCHEMA,
  compactControllerReadiness,
  compactHumanReward,
  compactOperatorGate,
  compactOperatorGateResumeContract,
  compactQuotaMonitorEvent,
  compactQuotaMonitorTarget,
  compactReplanAckFeedback,
  compactVisionCheckpoint,
  evaluateRunCompactionPolicy,
} from "../../loopx/control_plane/runtime/run_compaction_policy.ts";

test("compactHumanReward, compactOperatorGate, resumeContract, and controllerReadiness filter fields cleanly", () => {
  assert.deepEqual(
    compactHumanReward({
      recorded_at: "2026-12-20T00:00:00Z",
      actor_kind: "human",
      decision: "approve",
      extra: "ignored",
      lesson: {
        schema_version: "lesson_v0",
        summary: "Keep diffs bounded",
        todo_id: "todo_001",
        scope: "repo",
        dropped_secret: "nope",
      },
    }),
    {
      recorded_at: "2026-12-20T00:00:00Z",
      actor_kind: "human",
      decision: "approve",
      lesson: {
        schema_version: "lesson_v0",
        summary: "Keep diffs bounded",
        todo_id: "todo_001",
        scope: "repo",
      },
    },
  );
  assert.equal(compactHumanReward({unknown: 1}), null);
  assert.equal(compactOperatorGate(null), null);

  assert.deepEqual(
    compactOperatorGateResumeContract({
      version: "v1",
      gate_id: "gate_1",
      interrupt_payload: {question: "Proceed?", choices: ["yes", "no"], extra: "dropped"},
      ignored: true,
    }),
    {
      version: "v1",
      gate_id: "gate_1",
      interrupt_payload: {question: "Proceed?", choices: ["yes", "no"]},
    },
  );

  assert.deepEqual(
    compactControllerReadiness({
      classification: "ready",
      write_controller_ready: true,
      gates: [
        {id: "g1", ok: true, review: "passed", extra: 1},
        "skip-non-dict",
      ],
    }),
    {
      classification: "ready",
      write_controller_ready: true,
      gates: [{id: "g1", ok: true, review: "passed"}],
    },
  );
});

test("compactVisionCheckpoint omits default semantic_closeout boundary and caps lists at 5", () => {
  const compacted = compactVisionCheckpoint({
    schema_version: "goal_vision_checkpoint_v0",
    agent_id: "agent_a",
    delivery_boundary: "semantic_closeout",
    triggers: [
      {kind: "t1", todo_id: "todo_1", extra: "x"},
      {kind: "t2"},
      {kind: "t3"},
      {kind: "t4"},
      {kind: "t5"},
      {kind: "t6"},
    ],
    continuity_basis: {kind: "previous_vision", vision_generated_at: "2026-12-20T00:00:00Z", raw: "drop"},
    required_resolution: ["a", "  ", null, "b", "c", "d"],
    repair_delta_kinds: ["delta_1", ""],
  });
  assert.deepEqual(compacted, {
    schema_version: "goal_vision_checkpoint_v0",
    agent_id: "agent_a",
    triggers: [{kind: "t1", todo_id: "todo_1"}, {kind: "t2"}, {kind: "t3"}, {kind: "t4"}, {kind: "t5"}],
    continuity_basis: {kind: "previous_vision", vision_generated_at: "2026-12-20T00:00:00Z"},
    required_resolution: ["a", "b", "c"],
    repair_delta_kinds: ["delta_1"],
  });

  const nonDefault = compactVisionCheckpoint({delivery_boundary: "in_flight_checkpoint"});
  assert.deepEqual(nonDefault, {delivery_boundary: "in_flight_checkpoint"});
});

test("compactQuotaMonitorEvent projects flat and nested poll fields without leaking payload", () => {
  assert.equal(compactQuotaMonitorEvent({classification: "normal_run", todo_id: "todo_1"}), null);
  assert.deepEqual(
    compactQuotaMonitorEvent({
      classification: "quota_monitor_poll",
      todo_id: "  todo_flat  ",
      monitor_target: {monitor_mode: "poll"},
      material_change: false,
      monitor_event: {
        todo_id: "todo_nested",
        monitor_mode: "watch",
        material_change: true,
        payload: {secret: "never"},
      },
    }),
    {
      todo_id: "todo_flat",
      monitor_mode: "poll",
      material_change: true,
    },
  );
  assert.deepEqual(
    compactQuotaMonitorEvent({
      classification: "quota_monitor_poll",
      todo_id: "x".repeat(129),
      monitor_event: {
        monitor_mode: "  watch  ",
        material_change: false,
      },
    }),
    {
      monitor_mode: "watch",
      material_change: false,
    },
  );
  assert.equal(
    compactQuotaMonitorEvent({
      classification: "quota_monitor_poll",
      todo_id: "   ",
      material_change: "not-a-bool",
    }),
    null,
  );
});

test("compactQuotaMonitorTarget and compactReplanAckFeedback respect classification and rejected claims", () => {
  assert.equal(compactQuotaMonitorTarget({classification: "normal_run", monitor_target: {target_id: "t1"}}), null);
  assert.deepEqual(
    compactQuotaMonitorTarget({
      classification: "quota_monitor_poll",
      monitor_event: {
        monitor_target: {
          schema_version: "v0",
          target_id: "pr:123",
          monitor_mode: "poll",
          extra: "drop",
        },
      },
    }),
    {schema_version: "v0", target_id: "pr:123", monitor_mode: "poll"},
  );

  assert.deepEqual(
    compactReplanAckFeedback({
      generated_at: "2026-12-20T01:00:00Z",
      agent_id: "agent_a",
      autonomous_replan_noop: {classification: "replan_rejected"},
      autonomous_replan_ack: {
        delta_contract: {
          rejected_claims: [
            {kind: "claim_a", reason: "  stale  "},
            {kind: "", reason: "missing kind"},
            {kind: "claim_b", reason: "missing evidence"},
          ],
        },
      },
    }),
    {
      schema_version: "replan_ack_feedback_v0",
      generated_at: "2026-12-20T01:00:00Z",
      agent_id: "agent_a",
      classification: "replan_rejected",
      rejected_claims: [
        {kind: "claim_a", reason: "stale"},
        {kind: "claim_b", reason: "missing evidence"},
      ],
    },
  );
});

test("runtime.run_compaction.project handler batches fields and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("runtime.run_compaction.project");
  assert.ok(handler, "runtime.run_compaction.project handler must be registered");

  const batched = (await handler({
    schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
    operation: "compact_run_fields",
    include_fields: ["vision_checkpoint", "monitor_event", "human_reward", "operator_gate"],
    run: {
      classification: "quota_monitor_poll",
      todo_id: "todo_batch",
      material_change: false,
      vision_checkpoint: {decision: "patched", delivery_boundary: "semantic_closeout"},
      human_reward: {decision: "approve", ignored: "x"},
      operator_gate: {gate: "merge", decision: "allow"},
    },
  })) as JsonObject;
  assert.equal(batched.schema_version, RUNTIME_RUN_COMPACTION_RESULT_SCHEMA);
  assert.deepEqual(batched.result, {
    vision_checkpoint: {decision: "patched"},
    monitor_event: {todo_id: "todo_batch", material_change: false},
    human_reward: {decision: "approve"},
    operator_gate: {gate: "merge", decision: "allow"},
  });

  assert.throws(
    () =>
      evaluateRunCompactionPolicy({
        schema_version: "wrong_schema",
        operation: "compact_human_reward",
        value: {},
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateRunCompactionPolicy({
        schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});

test("runtime.run_compaction.project compact_run_fields_batch matches single calls and fails closed", () => {
  const runA = {
    vision_checkpoint: {
      schema_version: "vision_checkpoint_v0",
      required: true,
      satisfied: false,
      decision: "missing_required",
      delivery_boundary: "semantic_closeout",
      triggers: [{kind: "material_delivery_outcome", delivery_outcome: "outcome_progress"}],
      required_resolution: ["write_vision_patch"],
      acceptance_gaps: [{kind: "vision_outcome_checkpoint_required", reason_code: "final_outcome_checkpoint_incomplete"}],
    },
    human_reward: {score: 9, feedback: "good", verdict: "accepted", recorded_at: "2026-12-24T00:00:00Z"},
  };
  const runB = {
    classification: "quota_monitor_poll",
    monitor_poll: {todo_id: "todo_1", target_key: "watch-1", material_change: false, no_change_count: 1},
  };
  const singleA = evaluateRunCompactionPolicy({
    schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
    operation: "compact_run_fields",
    run: runA,
    include_fields: ["vision_checkpoint", "human_reward"],
  }).result;
  const singleB = evaluateRunCompactionPolicy({
    schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
    operation: "compact_run_fields",
    run: runB,
    include_fields: ["monitor_target", "monitor_event"],
  }).result;
  const batched = evaluateRunCompactionPolicy({
    schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
    operation: "compact_run_fields_batch",
    items: [
      {run: runA, include_fields: ["vision_checkpoint", "human_reward"]},
      {run: runB, include_fields: ["monitor_target", "monitor_event"]},
    ],
  }).result;
  assert.deepEqual(batched, [singleA, singleB]);
  assert.deepEqual(
    evaluateRunCompactionPolicy({
      schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
      operation: "compact_run_fields_batch",
      items: [],
    }).result,
    [],
  );
  assert.throws(
    () => evaluateRunCompactionPolicy({
      schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
      operation: "compact_run_fields_batch",
      items: [{run: "not-an-object"}],
    }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () => evaluateRunCompactionPolicy({
      schema_version: RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
      operation: "compact_run_fields_batch",
      items: Array.from({length: 513}, () => ({run: {}})),
    }),
    EffectRuntimeRequestError,
  );
});
