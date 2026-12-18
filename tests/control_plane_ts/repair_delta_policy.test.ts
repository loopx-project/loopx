import assert from "node:assert/strict";
import test from "node:test";

import {
  buildRepairDeltaContract,
  evaluateRepairDelta,
  normalizeRepairDeltaKinds,
  repairDeltaKindsHaveAccountableProgress,
  repairDeltaKindsHaveFrontierDelta,
  validateRepairDeltaClaims,
} from "../../loopx/control_plane/work_items/repair_delta_policy.ts";

const OBSERVED_MICROS = BigInt(Date.parse("2026-08-01T00:00:00Z")) * 1000n;

function blockerAck(evidence: Record<string, unknown>) {
  return {
    agent_id: "quality-agent",
    autonomous_replan_ack: {
      recorded: true,
      delta_contract: {
        delta_present: true,
        delta_kinds: ["blocker"],
        auto_evidence: [evidence],
      },
    },
  };
}

test("normalize and classify repair delta kinds", () => {
  assert.deepEqual(
    normalizeRepairDeltaKinds([" blocker ", "blocker", "user_gate"]),
    ["blocker", "user_gate"],
  );
  assert.throws(
    () => normalizeRepairDeltaKinds(["not_a_real_kind"]),
    /repair_delta_kind must be one of/,
  );
  assert.equal(repairDeltaKindsHaveFrontierDelta(["user_gate"]), false);
  assert.equal(repairDeltaKindsHaveFrontierDelta(["blocker"]), true);
  assert.equal(repairDeltaKindsHaveAccountableProgress(["user_gate", "active_state_next_action"]), false);
  assert.equal(repairDeltaKindsHaveAccountableProgress(["runnable_todo_set"]), true);
});

test("validateRepairDeltaClaims rejects unknown kinds and deduplicates valid repeated claims", () => {
  const result = validateRepairDeltaClaims(
    ["  user_gate ", "user_gate", "bogus_kind", ""],
    {
      agentTodoSummary: { items: [] },
      agentId: "quality-agent",
      advancementPolicy: "as_needed",
      nextActionChanged: false,
      visionPatchWritten: false,
      observedAtMicros: OBSERVED_MICROS,
    },
  );
  assert.deepEqual(result.accepted, ["user_gate"]);
  assert.equal(result.evidence.length, 0);
  assert.deepEqual(result.rejected, [
    { kind: "bogus_kind", reason: "unknown repair_delta_kind" },
    { kind: "", reason: "unknown repair_delta_kind" },
  ]);
});

test("successor_or_supersede resolves both declared and inferred links and scopes repeated stalls", () => {
  const blocker = {
    todo_id: "todo_blocker1234",
    status: "open",
    task_class: "blocker",
    claimed_by: "quality-agent",
    reason: "same dependency is still unavailable",
    evidence: "probe-result-v1",
  };
  const oldSource = {
    todo_id: "todo_old_src1234",
    status: "done",
    done: true,
    task_class: "advancement_task",
    successor_todo_ids: ["todo_old_dir1234"],
  };
  const oldDirection = {
    todo_id: "todo_old_dir1234",
    status: "open",
    task_class: "advancement_task",
    claimed_by: "quality-agent",
    action_kind: "probe",
    title: "中文旧方向排查",
  };
  const initialBlocker = validateRepairDeltaClaims(["blocker"], {
    agentTodoSummary: { items: [blocker, oldSource, oldDirection] },
    agentId: "quality-agent",
    advancementPolicy: "as_needed",
    nextActionChanged: false,
    visionPatchWritten: false,
    observedAtMicros: OBSERVED_MICROS,
    selectedTodoId: "todo_selected123",
  });
  const prior = blockerAck(initialBlocker.evidence[0]);
  const fingerprint = String(initialBlocker.evidence[0].stall_fingerprint);

  // While repeated stall has no new direction, successor_or_supersede rejects old-direction successor.
  const stalled = validateRepairDeltaClaims(["successor_or_supersede"], {
    agentTodoSummary: { items: [blocker, oldSource, oldDirection] },
    agentId: "quality-agent",
    advancementPolicy: "as_needed",
    nextActionChanged: false,
    visionPatchWritten: false,
    observedAtMicros: OBSERVED_MICROS,
    selectedTodoId: "todo_selected123",
    newestFirstRuns: [prior],
  });
  assert.deepEqual(stalled.accepted, []);
  assert.match(stalled.rejected[0].reason, /different direction/);

  // Adding a new inferred successor resolves the repeated stall without retaining old-direction pairs.
  const newSource = {
    todo_id: "todo_new_src1234",
    status: "done",
    done: true,
    task_class: "advancement_task",
  };
  const newDirection = {
    todo_id: "todo_new_dir1234",
    status: "open",
    task_class: "advancement_task",
    claimed_by: "quality-agent",
    action_kind: "local_fallback",
    text: "Run local fallback path",
    resume_when: "todo_done:todo_new_src1234",
    resume_ready: true,
  };
  const resolved = validateRepairDeltaClaims(["successor_or_supersede"], {
    agentTodoSummary: { items: [blocker, oldSource, oldDirection, newSource, newDirection] },
    agentId: "quality-agent",
    advancementPolicy: "as_needed",
    nextActionChanged: false,
    visionPatchWritten: false,
    observedAtMicros: OBSERVED_MICROS,
    selectedTodoId: "todo_selected123",
    newestFirstRuns: [prior],
  });
  assert.deepEqual(resolved.accepted, ["successor_or_supersede"]);
  assert.deepEqual(resolved.evidence[0].todo_ids, ["todo_new_src1234", "todo_new_dir1234"]);
  assert.equal(resolved.evidence[0].resolves_stall_fingerprint, fingerprint);
});

test("buildRepairDeltaContract treats empty agent_vision object as unwritten", () => {
  const contract = buildRepairDeltaContract({
    requestedDeltaKinds: ["goal_vision_patch"],
    activeStateNextActionUpdate: { updated: false, would_update: false },
    agentVision: {},
    existingAgentVision: null,
    agentTodoSummary: { items: [] },
    agentId: "quality-agent",
    dryRun: false,
    observedAtMicros: OBSERVED_MICROS,
  });
  assert.equal(contract.delta_present, false);
  assert.deepEqual(contract.delta_kinds, []);
  assert.deepEqual(contract.rejected_claims, [
    { kind: "goal_vision_patch", reason: "no vision patch was written" },
  ]);
});

test("evaluateRepairDelta handles validate, build, and rejects unknown operation", () => {
  const built = evaluateRepairDelta({
    operation: "build",
    requested_delta_kinds: ["active_state_next_action"],
    active_state_next_action_update: { updated: true, would_update: true },
    agent_vision: null,
    existing_agent_vision: null,
    agent_todo_summary: { items: [] },
    agent_id: "quality-agent",
    dry_run: false,
    observed_at: "2026-08-01T00:00:00Z",
  });
  assert.equal(built.schema_version, "repair_delta_contract_v0");
  assert.equal(built.delta_present, true);
  assert.deepEqual(built.delta_kinds, ["active_state_next_action"]);
  assert.throws(() => evaluateRepairDelta({ operation: "unknown" }), /unsupported repair_delta/);
});
