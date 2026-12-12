import assert from "node:assert/strict";
import test from "node:test";

import {
  OUTCOME_CHECKPOINT_REASON_CLAIM_MISSING,
  OUTCOME_CHECKPOINT_REASON_INCOMPLETE,
  VISION_CHECKPOINT_MISSING_TRIGGER,
  VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER,
  acceptanceGapsFromOutcomeCheckpoint,
  acceptanceGapsFromTodoCompletionCheckpoint,
  acceptanceGapsFromVisionCheckpoint,
  evaluateOutcomeContinuity,
  latestOutcomeVisionCheckpointFromRuns,
  outcomeVisionCheckpointFromRun,
} from "../../loopx/control_plane/goals/goal_frontier/outcome_continuity_policy.ts";

test("outcome continuity projects checkpoints and distinguishes missing claim vs incomplete checkpoint", () => {
  const run = {
    generated_at: "2026-10-12T00:10:00Z",
    agent_id: "agent-a",
    vision_checkpoint: {
      schema_version: "vision_checkpoint_v0",
      agent_id: "agent-a",
      required: true,
      satisfied: true,
      decision: "patched",
      triggers: [{kind: "material_delivery_outcome", delivery_outcome: "outcome_progress"}],
    },
    agent_vision: {
      agent_id: "agent-a",
      state: "vision_patch_proposed",
      vision_patch: {},
      path_delta: {outcome: "continue", evidence_refs: ["evidence:1"]},
    },
  };

  const checkpoint = outcomeVisionCheckpointFromRun(run, "goal-1", "agent-a");
  assert.ok(checkpoint);
  assert.equal(checkpoint.goal_id, "goal-1");
  assert.deepEqual(latestOutcomeVisionCheckpointFromRuns([run], "goal-1", "agent-a"), checkpoint);

  const missingClaim = acceptanceGapsFromOutcomeCheckpoint(
    {agent_id: "agent-a", state: "vision_patch_proposed", vision_patch: {}},
    checkpoint,
  );
  assert.equal(missingClaim.length, 1);
  assert.equal(missingClaim[0]!.kind, VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER);
  assert.equal(missingClaim[0]!.reason_code, OUTCOME_CHECKPOINT_REASON_CLAIM_MISSING);

  const incomplete = acceptanceGapsFromOutcomeCheckpoint(
    {agent_id: "agent-a", state: "vision_patch_proposed", vision_patch: {}},
    {...checkpoint, satisfied: false},
  );
  assert.equal(incomplete.length, 1);
  assert.equal(incomplete[0]!.reason_code, OUTCOME_CHECKPOINT_REASON_INCOMPLETE);

  const missingGaps = acceptanceGapsFromVisionCheckpoint({
    agent_id: "agent-a",
    decision: "missing_required",
    missing_baseline: true,
    triggers: [{kind: "material_delivery_outcome"}],
  });
  assert.equal(missingGaps.length, 1);
  assert.equal(missingGaps[0]!.kind, VISION_CHECKPOINT_MISSING_TRIGGER);
  assert.equal(missingGaps[0]!.missing_baseline, true);
});

test("todo completion checkpoint enforces threshold and closed vision short-circuit", () => {
  const summary = {
    recent_completed_advancement_items: [
      {todo_id: "todo_1", claimed_by: "agent-a", completed_at: "2026-10-12T00:10:00Z"},
      {todo_id: "todo_2", claimed_by: "agent-a", completed_at: "2026-10-12T00:20:00Z"},
    ],
  };
  const gaps = acceptanceGapsFromTodoCompletionCheckpoint(
    {agent_id: "agent-a", state: "vision_patch_proposed", vision_patch: {acceptance_summary: "Ship clean."}},
    null,
    summary,
    "agent-a",
    2,
  );
  assert.equal(gaps.length, 1);
  assert.deepEqual(gaps[0]!.completed_todo_ids, ["todo_2", "todo_1"]);

  assert.deepEqual(
    acceptanceGapsFromTodoCompletionCheckpoint(
      {agent_id: "agent-a", state: "vision_closed"},
      null,
      summary,
      "agent-a",
      2,
    ),
    [],
  );

  const routed = evaluateOutcomeContinuity({
    operation: "acceptance_gaps_from_todo_completion_checkpoint",
    agent_vision: null,
    checkpoint: null,
    agent_todo_summary: summary,
    agent_id: "agent-a",
    completed_todo_threshold: 2,
  });
  assert.equal((routed.gaps as unknown[]).length, 1);
});

test("todo completion checkpoint preserves microsecond ordering across sub-millisecond boundary", () => {
  const checkpoint = {
    agent_id: "agent-a",
    satisfied: true,
    generated_at: "2026-10-12T00:10:00.123050Z",
    triggers: [{kind: "material_delivery_outcome", delivery_outcome: "outcome_progress"}],
  };
  const agentVision = {
    agent_id: "agent-a",
    state: "vision_patch_proposed",
    vision_patch: {acceptance_summary: "Ship clean."},
  };
  const summary = {
    recent_completed_advancement_items: [
      {todo_id: "todo_invalid", claimed_by: "agent-a", completed_at: "not-a-timestamp"},
      {todo_id: "todo_1", claimed_by: "agent-a", completed_at: "2026-10-12T00:10:00.123100Z"},
      {todo_id: "todo_2", claimed_by: "agent-a", completed_at: "2026-10-12T00:11:00Z"},
      {todo_id: "todo_3", claimed_by: "agent-a", completed_at: "2026-10-12T00:12:00Z"},
      {todo_id: "todo_4", claimed_by: "agent-a", completed_at: "2026-10-12T00:13:00Z"},
      {todo_id: "todo_5", claimed_by: "agent-a", completed_at: "2026-10-12T00:14:00Z"},
    ],
  };

  const gaps = acceptanceGapsFromTodoCompletionCheckpoint(
    agentVision,
    checkpoint,
    summary,
    "agent-a",
    5,
  );
  assert.equal(gaps.length, 1);
  assert.equal(gaps[0]!.kind, VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER);
  assert.equal(gaps[0]!.completed_todo_count, 5);
});
