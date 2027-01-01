import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  TRAJECTORY_HYGIENE_REQUEST_SCHEMA,
  TRAJECTORY_HYGIENE_RESULT_SCHEMA,
  TRAJECTORY_HYGIENE_SCHEMA_VERSION,
  buildTrajectoryHygieneSummary,
  compactHistoryEventChannel,
  evaluateTrajectoryHygienePolicy,
} from "../../loopx/control_plane/runtime/trajectory_hygiene_policy.ts";

test("compactHistoryEventChannel classifies human_decision, controller, outcome, and task_event", () => {
  assert.equal(compactHistoryEventChannel({human_reward: {decision: "approve"}}), "human_decision");
  assert.equal(compactHistoryEventChannel({operator_gate: {gate: "merge"}}), "human_decision");
  assert.equal(compactHistoryEventChannel({classification: "quota_should_run"}), "controller");
  assert.equal(compactHistoryEventChannel({classification: "state_refreshed"}), "controller");
  assert.equal(
    compactHistoryEventChannel({classification: "delivery", delivery_outcome: "primary_goal_outcome"}),
    "outcome",
  );
  assert.equal(compactHistoryEventChannel({classification: "inspection"}), "task_event");
});

test("buildTrajectoryHygieneSummary computes channel counts, ratios, duplicate actions, and training boundary", () => {
  const summary = buildTrajectoryHygieneSummary({
    goal_filter: "goal_alpha",
    goal_count: 2,
    runs: [
      {classification: "quota_should_run"},
      {
        classification: "delivery",
        delivery_outcome: "primary_goal_outcome",
        recommended_action: "ship   patch",
      },
      {
        classification: "delivery",
        recommended_action: "ship patch",
        material_change: "yes",
      },
      {
        classification: "review",
        human_reward: {decision: "approve"},
        delivery_outcome: "verified_intermediate_milestone",
        recommended_action: "follow up",
      },
    ],
  });
  assert.equal(summary.schema_version, TRAJECTORY_HYGIENE_SCHEMA_VERSION);
  assert.deepEqual(summary.channel_counts, {
    controller: 1,
    human_decision: 1,
    outcome: 1,
    task_event: 1,
  });
  const metrics = summary.metrics as JsonObject;
  assert.equal(metrics.controller_event_ratio, 0.25);
  assert.equal(metrics.non_material_event_ratio, 0.25);
  assert.equal(metrics.learning_candidate_count, 3);
  assert.equal(metrics.learning_action_coverage, 1);
  assert.equal(metrics.learning_outcome_coverage, 0.6667);
  assert.equal(metrics.decision_anchor_coverage, 0.6667);
  assert.equal(metrics.duplicate_learning_action_ratio, 0.3333);
  assert.equal((summary.training_boundary as JsonObject).seed_model_training_eligible, false);
});

test("runtime.trajectory_hygiene.project handler dispatches cleanly and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("runtime.trajectory_hygiene.project");
  assert.ok(handler, "runtime.trajectory_hygiene.project handler must be registered");

  const result = (await handler({
    schema_version: TRAJECTORY_HYGIENE_REQUEST_SCHEMA,
    operation: "build_summary",
    history: {runs: []},
  })) as JsonObject;
  assert.equal(result.schema_version, TRAJECTORY_HYGIENE_RESULT_SCHEMA);
  assert.equal(((result.result as JsonObject).sample as JsonObject).compact_history_row_count, 0);

  assert.throws(
    () =>
      evaluateTrajectoryHygienePolicy({
        schema_version: "wrong_schema",
        operation: "build_summary",
        history: {},
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateTrajectoryHygienePolicy({
        schema_version: TRAJECTORY_HYGIENE_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
