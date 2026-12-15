import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {evaluateSlotPreviewPolicy} from "../../loopx/control_plane/quota/slot_preview_policy.ts";

const requiredCausality = {
  schema_version: "delivery_workspace_causality_v0",
  todo_id: "todo_alpha",
  requirement: "required",
  source: "todo_contract",
  reason: "declared_repository_or_write_contract",
};

const notRequiredCausality = {
  schema_version: "delivery_workspace_causality_v0",
  todo_id: "todo_alpha",
  requirement: "not_required",
  source: "replan_contract",
  reason: "explicit_non_delivery_without_repository_writes",
};

test("evaluate_workspace_preview handles safe-bypass, missing workspace, guard, repair block, and admission", () => {
  const safeBypass = evaluateSlotPreviewPolicy({
    action: "evaluate_workspace_preview",
    goal_id: "goal-1",
    slots: 1,
    agent_id: "worker",
    causality: null,
    settlement_binding_kind: null,
    legacy_settlement_evidence: null,
    has_delivery_run: false,
    delivery_workspace: null,
    has_delivery_workspace_identity: false,
    delivery_workspace_guard: null,
    safe_bypass_requested: true,
    before_effective_action: "normal_run",
    before_workspace_repair_allowed: false,
  });
  const safeFailure = safeBypass.failure_preview as Record<string, unknown>;
  assert.ok(safeFailure);
  assert.match(String(safeFailure.reason), /safe-bypass quota spend requires/);

  const missingWorkspace = evaluateSlotPreviewPolicy({
    action: "evaluate_workspace_preview",
    goal_id: "goal-1",
    slots: 1,
    agent_id: "worker",
    causality: requiredCausality,
    settlement_binding_kind: "todo",
    legacy_settlement_evidence: null,
    has_delivery_run: true,
    delivery_workspace: null,
    has_delivery_workspace_identity: false,
    delivery_workspace_guard: null,
    safe_bypass_requested: false,
    before_effective_action: "normal_run",
    before_workspace_repair_allowed: false,
  });
  const missingFailure = missingWorkspace.failure_preview as Record<string, unknown>;
  assert.ok(missingFailure);
  assert.match(String(missingFailure.reason), /valid delivery workspace snapshot/);
  assert.equal(
    (missingFailure.delivery_workspace_resolution as Record<string, unknown>).decision,
    "require_snapshot",
  );

  const nonDeliveryAllowed = evaluateSlotPreviewPolicy({
    action: "evaluate_workspace_preview",
    goal_id: "goal-1",
    slots: 1,
    agent_id: "worker",
    causality: notRequiredCausality,
    settlement_binding_kind: "autonomous_replan",
    legacy_settlement_evidence: null,
    has_delivery_run: true,
    delivery_workspace: null,
    has_delivery_workspace_identity: false,
    delivery_workspace_guard: null,
    safe_bypass_requested: false,
    before_effective_action: "agent_workspace_repair",
    before_workspace_repair_allowed: true,
  });
  assert.equal(nonDeliveryAllowed.failure_preview, null);
  assert.equal(nonDeliveryAllowed.delivery_workspace_validated, false);

  const repairBlocked = evaluateSlotPreviewPolicy({
    action: "evaluate_workspace_preview",
    goal_id: "goal-1",
    slots: 1,
    agent_id: "worker",
    causality: null,
    settlement_binding_kind: null,
    legacy_settlement_evidence: null,
    has_delivery_run: false,
    delivery_workspace: null,
    has_delivery_workspace_identity: false,
    delivery_workspace_guard: null,
    safe_bypass_requested: false,
    before_effective_action: "agent_workspace_repair",
    before_workspace_repair_allowed: true,
  });
  assert.match(
    String((repairBlocked.failure_preview as Record<string, unknown>).reason),
    /independent worktree/,
  );
});

test("build_success_payload projects throttling, delivery reason, and rolling window metadata", () => {
  const result = evaluateSlotPreviewPolicy({
    action: "build_success_payload",
    goal_id: "goal-1",
    slots: 2,
    agent_id: "worker",
    before_state: "waiting",
    after_state: "throttled",
    window_hours: "24",
    todo_id: "todo_alpha",
    replan_obligation_id: null,
    turn_instance_id: "turn-1",
    settlement_identity: {turn_instance_id: "turn-1"},
    settlement_result: null,
    safe_bypass_spend: false,
    self_repair_spend: false,
    capability_repair_spend: false,
    delivery_completion_spend: true,
    delivery_completion_run: {
      generated_at: "2026-12-11T00:00:00Z",
      classification: "bounded_delivery",
      recommended_action: "continue",
    },
    delivery_run_agent_id: "worker",
    delivery_workspace: null,
    delivery_workspace_causality: notRequiredCausality,
    settlement_workspace_requirement: null,
    delivery_workspace_validated: false,
  });
  const payload = result.payload as Record<string, unknown>;
  assert.equal(payload.ok, true);
  assert.equal(payload.would_throttle, true);
  assert.match(String(payload.reason), /bounded_delivery after current waiting guard/);
  assert.equal((payload.accounting_projection as Record<string, unknown>).window_hours, 24);
});

test("evaluate_settlement_policy covers binding errors, visible-goal failures, terminal_no_followup, and no-spend closeouts", () => {
  const mismatch = evaluateSlotPreviewPolicy({
    action: "evaluate_settlement_policy",
    operation: "todo_binding_error",
    source: "heartbeat",
    requested_todo_id: "todo_other",
    requested_replan_obligation_id: null,
    has_settlement_identity: true,
    identity_todo_id: "todo_alpha",
    identity_replan_obligation_id: null,
    identity_binding_kind: "todo",
    identity_binding_id: "todo_alpha",
    selected_todo_id: "todo_alpha",
    normal_delivery_allowed: true,
  });
  assert.match(String(mismatch.error), /expected todo=todo_alpha/);

  const unboundVisible = evaluateSlotPreviewPolicy({
    action: "evaluate_settlement_policy",
    operation: "unbound_visible_goal_failure",
    source: "visible-goal",
    normal_delivery_allowed: true,
    selected_todo_id: "todo_alpha",
    requested_todo_id: null,
    requested_replan_obligation_id: null,
    turn_instance_id: null,
  });
  const failure = unboundVisible.failure as Record<string, unknown>;
  assert.equal(failure.kind, "identity_mismatch");
  assert.match(String(failure.reason), /exactly one todo_id or replan_obligation_id/);

  const admittedReplan = evaluateSlotPreviewPolicy({
    action: "evaluate_settlement_policy",
    operation: "admits_delivery_completion_spend_state",
    before_state: "terminal_no_followup",
    binding_kind: "autonomous_replan",
    writeback_committed: true,
    spend_committed: false,
  });
  assert.equal(admittedReplan.admitted, true);

  const retired = evaluateSlotPreviewPolicy({
    action: "evaluate_settlement_policy",
    operation: "closeout_no_spend_reason",
    closeout_kind: "capability_duty_retired_no_spend",
  });
  assert.match(String(retired.reason), /capability duty was retired/);
});

test("evaluateSlotPreviewPolicy rejects unsupported action and operation", () => {
  assert.throws(
    () => evaluateSlotPreviewPolicy({action: "bad_action"}),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () => evaluateSlotPreviewPolicy({action: "evaluate_settlement_policy", operation: "bad_op"}),
    EffectRuntimeRequestError,
  );
});
