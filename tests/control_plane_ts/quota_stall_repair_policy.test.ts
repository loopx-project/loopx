import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  QUOTA_STALL_REPAIR_REQUEST_SCHEMA,
  QUOTA_STALL_REPAIR_RESULT_SCHEMA,
  RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER,
  applyStallRepairDeliveryGuard,
  buildRuntimeCapabilityUserGateRepairHint,
  evaluateControlPlaneStallRepairHint,
  evaluateQuotaStallRepairPolicy,
  stallRepairBlockedActionScope,
  stallRepairPayload,
} from "../../loopx/control_plane/quota/stall_repair_policy.ts";

test("buildRuntimeCapabilityUserGateRepairHint detects restore_local_runtime_endpoint overreach and respects owner gates", () => {
  const hint = buildRuntimeCapabilityUserGateRepairHint({
    openUserGates: [
      {
        todo_id: "todo_gate_1",
        action_kind: "restore_local_runtime_endpoint",
        unblocks_todo_id: "todo_agent_1",
        blocks_agent: "agent_a",
      },
    ],
    agentTodoSummary: {
      items: [
        {
          todo_id: "todo_agent_1",
          claimed_by: "agent_a",
          required_capabilities: ["cli_bridge"],
        },
      ],
    },
    agentTodoSourceItems: null,
    agentId: "agent_a",
    availableCapabilities: ["cli_bridge"],
  });
  assert.ok(hint !== null);
  assert.equal(hint.trigger, RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER);
  assert.equal(hint.effective_action, "runtime_user_gate_projection_repair");
  assert.equal(hint.gate_todo_id, "todo_gate_1");
  assert.equal(hint.target_todo_id, "todo_agent_1");

  const ownerGated = buildRuntimeCapabilityUserGateRepairHint({
    openUserGates: [
      {
        todo_id: "todo_gate_2",
        action_kind: "restore_local_runtime_endpoint",
        unblocks_todo_id: "todo_agent_2",
      },
    ],
    agentTodoSummary: {
      items: [
        {
          todo_id: "todo_agent_2",
          required_capabilities: ["credentials"],
        },
      ],
    },
    agentTodoSourceItems: null,
    agentId: "agent_a",
    availableCapabilities: ["credentials"],
  });
  assert.equal(ownerGated, null);

  for (const globalGate of [true, "yes", "y", "global_gate", "global-gate", " Global-Gate "]) {
    const globalGated = buildRuntimeCapabilityUserGateRepairHint({
      openUserGates: [
        {
          todo_id: "todo_gate_global",
          action_kind: "restore_local_runtime_endpoint",
          unblocks_todo_id: "todo_agent_1",
          blocks_agent: "agent_a",
          global_gate: globalGate,
        },
      ],
      agentTodoSummary: {
        items: [
          {
            todo_id: "todo_agent_1",
            claimed_by: "agent_a",
            required_capabilities: ["cli_bridge"],
          },
        ],
      },
      agentTodoSourceItems: null,
      agentId: "agent_a",
      availableCapabilities: ["cli_bridge"],
    });
    assert.equal(globalGated, null, `global_gate=${String(globalGate)} must block repair hint`);
  }

  const nonGlobal = buildRuntimeCapabilityUserGateRepairHint({
    openUserGates: [
      {
        todo_id: "todo_gate_local",
        action_kind: "restore_local_runtime_endpoint",
        unblocks_todo_id: "todo_agent_1",
        blocks_agent: "agent_a",
        global_gate: false,
      },
    ],
    agentTodoSummary: {
      items: [
        {
          todo_id: "todo_agent_1",
          claimed_by: "agent_a",
          required_capabilities: ["cli_bridge"],
        },
      ],
    },
    agentTodoSourceItems: null,
    agentId: "agent_a",
    availableCapabilities: ["cli_bridge"],
  });
  assert.ok(nonGlobal !== null);
  assert.equal(nonGlobal.trigger, RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER);
});

test("evaluateControlPlaneStallRepairHint selects health_blocker and waiting_without_owner_projection", () => {
  const healthRepair = evaluateControlPlaneStallRepairHint({
    item: {goal_id: "goal_1"},
    state: "waiting",
    planOk: false,
    healthItems: [
      {goal_id: "goal_1", status: "error", severity: "high", ignored: true},
      {goal_id: "goal_2", status: "error"},
      {goal_id: "goal_3", status: "error"},
      {goal_id: "goal_4", status: "error"},
    ],
    controlPlane: {self_repair: {enabled: true}},
    allowHealthBlockerRepair: true,
    allowWaitingProjectionRepair: true,
    hasUserTodos: false,
    hasAgentTodos: true,
  });
  assert.ok(healthRepair !== null);
  assert.equal(healthRepair.trigger, "health_blocker");
  assert.equal((healthRepair.blocking_health_items as JsonObject[]).length, 3);

  const waitingRepair = evaluateControlPlaneStallRepairHint({
    item: {goal_id: "goal_1", waiting_on: "unknown", recommended_action: "Advance backlog"},
    state: "waiting",
    planOk: true,
    healthItems: [],
    controlPlane: {self_repair: {enabled: true}},
    allowHealthBlockerRepair: true,
    allowWaitingProjectionRepair: true,
    hasUserTodos: false,
    hasAgentTodos: false,
  });
  assert.ok(waitingRepair !== null);
  assert.equal(waitingRepair.trigger, "waiting_without_owner_projection");
  assert.equal(waitingRepair.effective_action, "control_plane_projection_repair");
});

test("delivery guard, blocked_action_scope, repair_payload, and runtime dispatch fail closed", async () => {
  const repair: JsonObject = {
    trigger: RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER,
    reason: "repair gate first",
    blocked_action_scope: "user_gate_projection",
    consistency: {drift_count: 1},
  };
  assert.deepEqual(
    applyStallRepairDeliveryGuard({
      repair,
      normalDeliveryAllowed: true,
      recoveryAllowed: true,
      reason: "original",
    }),
    {normal_delivery_allowed: false, recovery_allowed: false, reason: "repair gate first"},
  );
  assert.equal(stallRepairBlockedActionScope(repair), "user_gate_projection");
  assert.deepEqual(stallRepairPayload(repair), {
    todo_decision_scope_consistency: {drift_count: 1},
  });

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("quota.stall_repair.evaluate");
  assert.ok(handler, "quota.stall_repair.evaluate handler must be registered");
  const resp = (await handler({
    schema_version: QUOTA_STALL_REPAIR_REQUEST_SCHEMA,
    operation: "blocked_action_scope",
    repair,
  })) as JsonObject;
  assert.equal(resp.schema_version, QUOTA_STALL_REPAIR_RESULT_SCHEMA);
  assert.equal(resp.result, "user_gate_projection");

  assert.throws(
    () =>
      evaluateQuotaStallRepairPolicy({
        schema_version: "wrong_schema",
        operation: "blocked_action_scope",
      }),
    EffectRuntimeRequestError,
  );
});
