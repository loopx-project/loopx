import assert from "node:assert/strict";
import test from "node:test";

import { createEffectRuntimeHandlers } from "../../loopx/control_plane/effect_runtime_handlers.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import {
  GOAL_VISION_READ_MODEL_REQUEST_SCHEMA,
  GOAL_VISION_READ_MODEL_RESULT_SCHEMA,
  VISION_ACCEPTANCE_GAP_TRIGGER,
  VISION_SUCCESSOR_GAP_TRIGGER,
  acceptanceGapsFromAgentVision,
  cliVisionAuditView,
  evaluateGoalVisionReadModelPolicy,
  latestAgentVisionFromRuns,
  parseVisionTodoDeltaEntries,
} from "../../loopx/control_plane/goals/goal_vision_read_model_policy.ts";

test("parseVisionTodoDeltaEntries filters actions, trims whitespace, and enforces 120-code-point limit", () => {
  const overLimit = "a".repeat(121);
  const exactLimit = "b".repeat(120);
  const parsed = parseVisionTodoDeltaEntries([
    "  RETAIN : todo_alpha  ",
    "activate:todo_beta",
    "unknown:todo_gamma",
    `create:${overLimit}`,
    `resume:${exactLimit}`,
    "no-colon",
    42,
  ]);
  assert.deepEqual(parsed, [
    ["retain", "todo_alpha"],
    ["activate", "todo_beta"],
    ["resume", exactLimit],
  ]);
});

test("latestAgentVisionFromRuns respects agent scoping, skips empty patches, and preserves optional blocks", () => {
  const runs: JsonObject[] = [
    {
      generated_at: "2026-12-20T12:00:00Z",
      agent_id: "worker-b",
      agent_vision: {
        schema_version: "goal_vision_replan_contract_v0",
        agent_id: "worker-b",
        state: "vision_patch_proposed",
        vision_patch: { acceptance_summary: "other agent" },
      },
    },
    {
      generated_at: "2026-12-20T11:30:00Z",
      agent_id: "worker-a",
      agent_vision: {
        schema_version: "goal_vision_replan_contract_v0",
        agent_id: "worker-a",
        state: "vision_patch_proposed",
        vision_patch: {},
      },
    },
    {
      generated_at: "2026-12-20T11:00:00Z",
      agent_id: "worker-a",
      agent_vision: {
        schema_version: "goal_vision_replan_contract_v0",
        agent_id: "worker-a",
        state: "vision_patch_proposed",
        vision_patch: { acceptance_summary: "ship feature" },
        todo_delta: ["retain:todo_1"],
        vision_budget: { max_turns: 4 },
        stride_decision: { axis: "scope" },
        path_delta: { outcome: "continue" },
        fallback_declarations: [{ target_todo_id: "todo_2" }],
      },
    },
  ];

  const vision = latestAgentVisionFromRuns(runs, "goal-1", "worker-a");
  assert.ok(vision !== null);
  assert.equal(vision.goal_id, "goal-1");
  assert.equal(vision.agent_id, "worker-a");
  assert.equal(vision.generated_at, "2026-12-20T11:00:00Z");
  assert.deepEqual(vision.stride_decision, { axis: "scope" });
  assert.deepEqual(vision.path_delta, { outcome: "continue" });
  assert.deepEqual(vision.fallback_declarations, [{ target_todo_id: "todo_2" }]);

  for (const nestedAgentId of [[], {}, null, "other"] as const) {
    const fallbackRuns: JsonObject[] = [
      {
        generated_at: "2026-12-23T12:00:00Z",
        agent_id: "other",
        agent_vision: {
          schema_version: "goal_vision_replan_contract_v0",
          agent_id: nestedAgentId as unknown as JsonObject,
          state: "vision_patch_proposed",
          vision_patch: {
            vision_summary: "other summary",
            acceptance_summary: "other acceptance",
          },
        },
      },
      {
        generated_at: "2026-12-23T11:00:00Z",
        agent_id: "worker",
        agent_vision: {
          schema_version: "goal_vision_replan_contract_v0",
          agent_id: "worker",
          state: "vision_patch_proposed",
          vision_patch: {
            vision_summary: "worker summary",
            acceptance_summary: "worker acceptance",
          },
        },
      },
    ];
    const selected = latestAgentVisionFromRuns(fallbackRuns, "goal-1", "worker");
    assert.ok(selected !== null);
    assert.equal(selected.agent_id, "worker");
    assert.deepEqual(selected.vision_patch, {
      vision_summary: "worker summary",
      acceptance_summary: "worker acceptance",
    });
  }
});

test("acceptanceGapsFromAgentVision handles closed successor-required, retired, explicit, and implicit triggers", () => {
  // Closed stage on active goal requires successor vision.
  const successor = acceptanceGapsFromAgentVision(
    {
      agent_id: "worker-a",
      state: "vision_closed",
      generated_at: "2026-12-20T10:00:00Z",
      vision_patch: {},
    },
    "active-delivering",
  );
  assert.equal(successor.length, 1);
  assert.equal(successor[0].kind, VISION_SUCCESSOR_GAP_TRIGGER);
  assert.equal(successor[0].goal_status, "active-delivering");

  // Retired or inactive goal yields no gap.
  assert.deepEqual(
    acceptanceGapsFromAgentVision(
      { agent_id: "worker-a", state: "retired", vision_patch: {} },
      "active",
    ),
    [],
  );
  assert.deepEqual(
    acceptanceGapsFromAgentVision(
      { agent_id: "worker-a", state: "vision_closed", vision_patch: {} },
      "paused",
    ),
    [],
  );

  // BOM-prefixed closed token is NOT valid in Python str.strip() and must retain the gap;
  // U+0085 NEL IS Python whitespace and closes normally.
  const bomGaps = acceptanceGapsFromAgentVision(
    {
      agent_id: "worker-a",
      state: "\ufeffno_followup",
      vision_patch: { acceptance_summary: "test" },
    },
    "active",
  );
  assert.equal(bomGaps.length, 1);
  assert.equal(bomGaps[0].kind, VISION_ACCEPTANCE_GAP_TRIGGER);
  assert.deepEqual(
    acceptanceGapsFromAgentVision(
      {
        agent_id: "worker-a",
        state: "\u0085no_followup",
        vision_patch: { acceptance_summary: "test" },
      },
      "active",
    ),
    [],
  );

  // Open vision with implicit acceptance trigger and deduplicated todo_delta IDs.
  const openGaps = acceptanceGapsFromAgentVision({
    agent_id: "worker-a",
    state: "vision_patch_proposed",
    generated_at: "2026-12-20T10:00:00Z",
    vision_patch: {
      acceptance_summary: "Verify benchmark delta.",
      advancement_policy: "as_needed",
    },
    todo_delta: ["retain:todo_1", "activate:todo_2", "resume:todo_1"],
  });
  assert.equal(openGaps.length, 1);
  assert.equal(openGaps[0].kind, VISION_ACCEPTANCE_GAP_TRIGGER);
  assert.equal(openGaps[0].replan_trigger_source, "implicit_open_acceptance");
  assert.deepEqual(openGaps[0].vision_todo_ids, ["todo_1", "todo_2"]);
  assert.equal(openGaps[0].advancement_policy, "as_needed");
});

test("cliVisionAuditView projects required fields and optional vision_gap_judge", () => {
  const minimal = cliVisionAuditView({
    recommended_action: "continue",
  });
  assert.deepEqual(minimal, {
    required: true,
    required_before_closeout: [],
    recommended_action: "continue",
  });

  const withJudge = cliVisionAuditView({
    required_before_closeout: ["evidence"],
    recommended_action: "replan",
    vision_gap_judge: {
      done: false,
      decision: "continue",
      reason: "open gap",
      done_only_when: ["verified"],
      otherwise: "retry",
    },
  });
  assert.equal(withJudge.required, true);
  assert.deepEqual(withJudge.required_before_closeout, ["evidence"]);
  assert.deepEqual((withJudge.vision_gap_judge as JsonObject).done_only_when, ["verified"]);
  assert.deepEqual((withJudge.vision_gap_judge as JsonObject).continue_when, []);
  assert.equal((withJudge.vision_gap_judge as JsonObject).otherwise, "retry");
});

test("goal.vision_read_model.project handler dispatches cleanly and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("goal.vision_read_model.project");
  assert.ok(handler !== undefined);

  const res = (await handler({
    schema_version: GOAL_VISION_READ_MODEL_REQUEST_SCHEMA,
    operation: "parse_vision_todo_delta_entries",
    entries: ["retain:todo_1"],
  })) as JsonObject;
  assert.equal(res.schema_version, GOAL_VISION_READ_MODEL_RESULT_SCHEMA);
  assert.deepEqual(res.entries, [["retain", "todo_1"]]);

  assert.throws(
    () =>
      evaluateGoalVisionReadModelPolicy({
        schema_version: "wrong_schema",
        operation: "parse_vision_todo_delta_entries",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateGoalVisionReadModelPolicy({
        schema_version: GOAL_VISION_READ_MODEL_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
