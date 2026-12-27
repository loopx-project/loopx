import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA,
  GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA,
  compactFallbackDeclarations,
  compactGoalPathDelta,
  compactGoalVisionPacket,
  evaluateGoalVisionPacketCompact,
} from "../../loopx/control_plane/goals/goal_vision_packet_policy.ts";

test("compactGoalPathDelta validates outcome, caps lists, and drops empty deltas", () => {
  assert.equal(compactGoalPathDelta({schema_version: "goal_path_delta_v0", outcome: "invalid"}), null);
  assert.deepEqual(
    compactGoalPathDelta({
      outcome: "replan",
      prior_assumption: "  old   plan  ",
      retained: ["a", "b", "c", "d"],
      unresolved_questions: ["q1", "  ", "q2", "q3"],
    }),
    {
      schema_version: "goal_path_delta_v0",
      outcome: "replan",
      prior_assumption: "old plan",
      retained: ["a", "b", "c"],
      unresolved_questions: ["q1"],
    },
  );
});

test("compactFallbackDeclarations deduplicates declaration_id and caps at 4 raw entries", () => {
  const declarations = compactFallbackDeclarations([
    {declaration_id: "d1", target_todo_id: "todo_1", ignored: "x"},
    {declaration_id: "d1", target_todo_id: "todo_dup"},
    {declaration_id: "d2", successor_todo_id: "todo_2"},
    {declaration_id: "d3"},
    {declaration_id: "d4"},
  ]);
  assert.deepEqual(declarations, [
    {declaration_id: "d1", target_todo_id: "todo_1"},
    {declaration_id: "d2", successor_todo_id: "todo_2"},
    {declaration_id: "d3"},
  ]);
});

test("compactGoalVisionPacket projects bounded patch, todo_delta, stride_decision, budget, and validation", () => {
  const originalStride = {mode: "focused", nested: {step: 1}};
  const compacted = compactGoalVisionPacket({
    schema_version: "goal_vision_replan_contract_v0",
    goal_id: "goal_1",
    agent_id: "agent_a",
    state: "open",
    vision_patch: {
      vision_summary: "  Ship TS policy  ",
      advancement_policy: "a".repeat(50),
      unknown_field: "drop",
    },
    todo_delta: ["t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8", "t9"],
    stride_decision: originalStride,
    vision_budget: {status: "ok", total_limit: 1800, extra: 1},
    validation: {budget_checked: true, budget_status: "ok", extra: false},
  });
  assert.ok(compacted !== null);
  assert.equal((compacted.vision_patch as JsonObject).vision_summary, "Ship TS policy");
  assert.equal(((compacted.vision_patch as JsonObject).advancement_policy as string).length, 32);
  assert.equal((compacted.todo_delta as string[]).length, 8);
  assert.deepEqual(compacted.stride_decision, originalStride);
  assert.notEqual(compacted.stride_decision, originalStride);
  assert.deepEqual(compacted.vision_budget, {status: "ok", total_limit: 1800});
  assert.deepEqual(compacted.validation, {budget_checked: true, budget_status: "ok"});
  assert.equal(compactGoalVisionPacket({}), null);
});

test("goal.vision_packet.compact handler dispatches cleanly and fails closed on invalid schema", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("goal.vision_packet.compact");
  assert.ok(handler, "goal.vision_packet.compact handler must be registered");

  const result = (await handler({
    schema_version: GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA,
    packet: {goal_id: "goal_1", state: "open"},
  })) as JsonObject;
  assert.equal(result.schema_version, GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA);
  assert.deepEqual(result.packet, {goal_id: "goal_1", state: "open"});

  assert.throws(
    () =>
      evaluateGoalVisionPacketCompact({
        schema_version: "wrong_schema",
        packet: {},
      }),
    EffectRuntimeRequestError,
  );
});
