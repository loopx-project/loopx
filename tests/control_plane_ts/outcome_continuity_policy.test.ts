import assert from "node:assert/strict";
import test from "node:test";

import { createEffectRuntimeHandlers } from "../../loopx/control_plane/effect_runtime_handlers.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  GOAL_OUTCOME_CONTINUITY_REQUEST_SCHEMA,
  GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
  VISION_CHECKPOINT_MISSING_TRIGGER,
  VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER,
  acceptanceGapsFromOutcomeCheckpoint,
  acceptanceGapsFromTodoCompletionCheckpoint,
  acceptanceGapsFromVisionCheckpoint,
  evaluateGoalOutcomeContinuityPolicy,
  latestOutcomeVisionCheckpointFromStatusPayload,
  outcomeVisionCheckpointFromRun,
} from "../../loopx/control_plane/goals/goal_frontier/outcome_continuity_policy.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";

test("outcomeVisionCheckpointFromRun and latestOutcomeVisionCheckpointFromStatusPayload respect agent scoping and semantic slot", () => {
  const checkpointRun: JsonObject = {
    generated_at: "2026-12-20T10:00:00Z",
    agent_id: "worker-a",
    vision_checkpoint: {
      schema_version: "vision_checkpoint_v0",
      agent_id: "worker-a",
      required: true,
      satisfied: true,
      decision: "patched",
      triggers: [{ kind: "material_delivery_outcome", delivery_outcome: "outcome_progress" }],
      continuity_basis: { kind: "existing_vision_unchanged", vision_generated_at: "2026-12-20T09:00:00Z" },
    },
    agent_vision: {
      agent_id: "worker-a",
      state: "vision_patch_proposed",
      vision_patch: { acceptance_summary: "verified goal outcome" },
      path_delta: { outcome: "continue", evidence_refs: ["ref-1"] },
    },
  };

  const projected = outcomeVisionCheckpointFromRun(checkpointRun, "goal-1", "worker-a");
  assert.ok(projected !== null);
  assert.equal(projected.goal_id, "goal-1");
  assert.equal(projected.agent_id, "worker-a");
  assert.equal(projected.required, true);
  assert.equal(projected.satisfied, true);
  assert.equal(
    (projected.qualification_agent_vision as JsonObject).generated_at,
    "2026-12-20T10:00:00Z",
  );

  // Wrong agent_id or unscoped lookup with agent-bound checkpoint returns null.
  assert.equal(outcomeVisionCheckpointFromRun(checkpointRun, "goal-1", "worker-b"), null);
  assert.equal(outcomeVisionCheckpointFromRun(checkpointRun, "goal-1", null), null);

  // Per-agent semantic slot takes precedence over latest_runs.
  const statusWithSemanticSlot: JsonObject = {
    run_history: {
      goals: [
        {
          id: "goal-1",
          semantic_history: {
            agents: [
              {
                agent_id: "worker-a",
                latest_outcome_vision_checkpoint_run: checkpointRun,
              },
            ],
          },
          latest_runs: [],
        },
      ],
    },
  };
  const fromSlot = latestOutcomeVisionCheckpointFromStatusPayload(
    statusWithSemanticSlot,
    "goal-1",
    "worker-a",
  );
  assert.deepEqual(fromSlot, projected);

  // Absent checkpoint in semantic slot does not fall back to legacy latest_runs.
  const statusEmptySlot: JsonObject = {
    run_history: {
      goals: [
        {
          id: "goal-1",
          semantic_history: {
            agents: [{ agent_id: "worker-a", latest_outcome_vision_checkpoint_run: null }],
          },
          latest_runs: [checkpointRun],
        },
      ],
    },
  };
  assert.equal(
    latestOutcomeVisionCheckpointFromStatusPayload(statusEmptySlot, "goal-1", "worker-a"),
    null,
  );
});

test("acceptanceGapsFromVisionCheckpoint formats missing baseline vs standard missing checkpoint", () => {
  assert.deepEqual(acceptanceGapsFromVisionCheckpoint(null), []);

  const baselineGaps = acceptanceGapsFromVisionCheckpoint({
    agent_id: "worker-a",
    decision: "missing_required",
    missing_baseline: true,
    generated_at: "2026-12-20T10:00:00Z",
    triggers: [
      { kind: "material_delivery_outcome" },
      { kind: "todo_chain" },
    ],
  });
  assert.equal(baselineGaps.length, 1);
  assert.equal(baselineGaps[0].kind, VISION_CHECKPOINT_MISSING_TRIGGER);
  assert.equal(baselineGaps[0].missing_baseline, true);
  assert.equal(baselineGaps[0].generated_at, "2026-12-20T10:00:00Z");
  assert.match(String(baselineGaps[0].replan_trigger_summary), /without a persisted per-agent baseline/);

  const regularGaps = acceptanceGapsFromVisionCheckpoint({
    agent_id: "worker-a",
    decision: "missing_required",
    triggers: [],
  });
  assert.equal(regularGaps.length, 1);
  assert.equal("missing_baseline" in regularGaps[0], false);
  assert.equal("generated_at" in regularGaps[0], false);
  assert.match(String(regularGaps[0].replan_trigger_summary), /triggers=required vision checkpoint/);
});

test("acceptanceGapsFromOutcomeCheckpoint distinguishes valid, claim-missing, incomplete, unchanged revision, and closed vision", () => {
  const validVision: JsonObject = {
    agent_id: "worker-a",
    state: "vision_patch_proposed",
    generated_at: "2026-12-20T10:00:00Z",
    vision_patch: {
      acceptance_summary: "Primary metric reached target.",
      advancement_policy: "as_needed",
    },
    path_delta: {
      outcome: "continue",
      evidence_refs: ["report-1"],
    },
  };
  const validCheckpoint: JsonObject = {
    agent_id: "worker-a",
    satisfied: true,
    decision: "patched",
    generated_at: "2026-12-20T10:00:00Z",
    triggers: [{ kind: "material_delivery_outcome", delivery_outcome: "outcome_progress" }],
  };
  assert.deepEqual(acceptanceGapsFromOutcomeCheckpoint(validVision, validCheckpoint), []);

  // Unchanged vision revision matching continuity_basis also satisfies freshness.
  const unchangedCheckpoint: JsonObject = {
    agent_id: "worker-a",
    satisfied: true,
    decision: "unchanged_with_reason",
    generated_at: "2026-12-20T11:00:00Z",
    continuity_basis: {
      kind: "existing_vision_unchanged",
      vision_generated_at: "2026-12-20T10:00:00Z",
    },
    triggers: [{ kind: "material_delivery_outcome", delivery_outcome: "primary_goal_outcome" }],
  };
  assert.deepEqual(acceptanceGapsFromOutcomeCheckpoint(validVision, unchangedCheckpoint), []);

  // Missing only vision_patch.acceptance_summary yields final_outcome_claim_missing.
  const noClaimVision: JsonObject = {
    ...validVision,
    vision_patch: { advancement_policy: "as_needed" },
  };
  const claimMissing = acceptanceGapsFromOutcomeCheckpoint(noClaimVision, validCheckpoint);
  assert.equal(claimMissing.length, 1);
  assert.equal(claimMissing[0].kind, VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER);
  assert.equal(claimMissing[0].reason_code, "final_outcome_claim_missing");

  // Reported outcome_gap yields final_outcome_checkpoint_incomplete.
  const gapCheckpoint: JsonObject = {
    ...validCheckpoint,
    triggers: [{ kind: "material_delivery_outcome", delivery_outcome: "outcome_gap" }],
  };
  const incomplete = acceptanceGapsFromOutcomeCheckpoint(validVision, gapCheckpoint);
  assert.equal(incomplete.length, 1);
  assert.equal(incomplete[0].reason_code, "final_outcome_checkpoint_incomplete");
  assert.equal((incomplete[0].component_checks as JsonObject).no_reported_outcome_gap, false);

  // Closed vision state (canonical or alias) suppresses gaps.
  assert.deepEqual(
    acceptanceGapsFromOutcomeCheckpoint({ ...noClaimVision, state: "vision_closed" }, gapCheckpoint),
    [],
  );
  assert.deepEqual(
    acceptanceGapsFromOutcomeCheckpoint({ ...noClaimVision, state: "satisfied" }, gapCheckpoint),
    [],
  );
});

test("acceptanceGapsFromTodoCompletionCheckpoint enforces scoped completion chain cadence and coverage", () => {
  const summary: JsonObject = {
    recent_completed_advancement_items: [
      { todo_id: "todo_1", claimed_by: "worker-a", completed_at: "2026-12-20T09:00:00Z" },
      { todo_id: "todo_2", claimed_by: "worker-a", completed_at: "2026-12-20T10:00:00Z" },
      { todo_id: "todo_other", claimed_by: "worker-b", completed_at: "2026-12-20T11:00:00Z" },
      { todo_id: "todo_3", claimed_by: "worker-a", completed_at: "2026-12-20T12:00:00Z" },
    ],
  };

  // Below threshold (3 < 5) -> no gap.
  assert.deepEqual(
    acceptanceGapsFromTodoCompletionCheckpoint(null, null, summary, "worker-a", 5),
    [],
  );

  // Meets threshold (3 >= 2) -> emits gap ordered newest-first with top `threshold` ids.
  const gaps = acceptanceGapsFromTodoCompletionCheckpoint(null, null, summary, "worker-a", 2);
  assert.equal(gaps.length, 1);
  assert.equal(gaps[0].kind, VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER);
  assert.equal(gaps[0].completed_todo_id, "todo_3");
  assert.equal(gaps[0].completed_todo_count, 3);
  assert.deepEqual(gaps[0].completed_todo_ids, ["todo_3", "todo_2"]);

  // Valid later checkpoint covering completed todos clears the gap.
  const vision: JsonObject = {
    agent_id: "worker-a",
    state: "vision_patch_proposed",
    generated_at: "2026-12-20T13:00:00Z",
    vision_patch: { acceptance_summary: "All 3 todos verified." },
    path_delta: { outcome: "continue", evidence_refs: ["ev-1"] },
  };
  const coveringCheckpoint: JsonObject = {
    agent_id: "worker-a",
    satisfied: true,
    decision: "patched",
    generated_at: "2026-12-20T13:00:00Z",
    triggers: [{ kind: "material_delivery_outcome", delivery_outcome: "outcome_progress" }],
  };
  assert.deepEqual(
    acceptanceGapsFromTodoCompletionCheckpoint(vision, coveringCheckpoint, summary, "worker-a", 2),
    [],
  );
});

test("goal.outcome_continuity.evaluate handler supports batch collection and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("goal.outcome_continuity.evaluate");
  assert.ok(handler !== undefined);

  const batch = (await handler({
    schema_version: GOAL_OUTCOME_CONTINUITY_REQUEST_SCHEMA,
    operation: "collect_outcome_continuity_gaps",
    status_payload: { run_history: { goals: [] } },
    goal_id: "goal-1",
    agent_id: "worker-a",
    agent_vision: null,
    missing_checkpoint: { agent_id: "worker-a", decision: "missing_required", triggers: [] },
    agent_todo_summary: {
      recent_completed_advancement_items: [
        { todo_id: "todo_a", claimed_by: "worker-a", completed_at: "2026-12-20T10:00:00Z" },
      ],
    },
    include_todo_completion: true,
    completed_todo_threshold: 1,
  })) as JsonObject;
  assert.equal(batch.schema_version, GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA);
  assert.equal((batch.vision_checkpoint_gaps as JsonObject[]).length, 1);
  assert.equal((batch.outcome_checkpoint_gaps as JsonObject[]).length, 0);
  assert.equal((batch.todo_completion_gaps as JsonObject[]).length, 1);

  assert.throws(
    () =>
      evaluateGoalOutcomeContinuityPolicy({
        schema_version: "wrong_schema",
        operation: "acceptance_gaps_from_vision_checkpoint",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateGoalOutcomeContinuityPolicy({
        schema_version: GOAL_OUTCOME_CONTINUITY_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
