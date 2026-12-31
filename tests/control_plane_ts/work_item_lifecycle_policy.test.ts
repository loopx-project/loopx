import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA,
  WORK_ITEM_LIFECYCLE_RESULT_SCHEMA,
  evaluateWorkItemLifecyclePolicy,
  goalLifecycleFields,
  orderedLifecycleFlags,
  primaryLifecyclePhase,
  runLifecycleFlags,
} from "../../loopx/control_plane/work_items/lifecycle_policy.ts";

const PRIORITY = [
  "controller_ready",
  "operator_approved",
  "operator_gated",
  "controller_gated",
  "reward_judged",
  "refreshed",
  "mapped",
  "adapter_inspected",
  "run_recorded",
  "connected",
  "planned",
  "registered",
] as const;

test("orderedLifecycleFlags deduplicates and orders by lifecycle_priority with stable unknown tail", () => {
  assert.deepEqual(
    orderedLifecycleFlags(["", "unknown_b", "refreshed", "unknown_a", "refreshed", "operator_approved"], PRIORITY),
    ["operator_approved", "refreshed", "unknown_b", "unknown_a"],
  );
  assert.equal(primaryLifecyclePhase([], PRIORITY, "fallback_phase"), "fallback_phase");
  assert.equal(primaryLifecyclePhase(["mapped", "reward_judged"], PRIORITY), "reward_judged");
});

test("runLifecycleFlags derives classification, reward, operator gate, and controller readiness flags", () => {
  assert.deepEqual(
    runLifecycleFlags({
      run: {classification: "state_refreshed"},
      lifecyclePriority: PRIORITY,
      humanReward: {decision: "approve"},
      operatorGate: {decision: "approve"},
      controllerReadiness: {write_controller_ready: true},
    }),
    ["controller_ready", "operator_approved", "reward_judged", "refreshed"],
  );
  assert.deepEqual(
    runLifecycleFlags({
      run: {project_map: {files: 3}},
      lifecyclePriority: PRIORITY,
      operatorGate: {decision: "hold"},
      controllerReadiness: {read_only_observer_ready: true},
    }),
    ["operator_gated", "controller_gated", "mapped"],
  );
});

test("goalLifecycleFields derives connected, planned, registered, and run-backed phases", () => {
  assert.deepEqual(
    goalLifecycleFields({
      goal: {adapter_status: "ready", status: "active"},
      currentRun: null,
      lifecyclePriority: PRIORITY,
      connectedAdapterStatuses: new Set(["ready"]),
    }),
    {lifecycle_phase: "connected", lifecycle_flags: ["connected"]},
  );
  assert.deepEqual(
    goalLifecycleFields({
      goal: {adapter_status: "pending", status: "planned_next"},
      currentRun: null,
      lifecyclePriority: PRIORITY,
      connectedAdapterStatuses: new Set(["ready"]),
    }),
    {lifecycle_phase: "planned", lifecycle_flags: ["planned"]},
  );
  assert.deepEqual(
    goalLifecycleFields({
      goal: {status: "active"},
      currentRun: {classification: "delivery"},
      lifecyclePriority: PRIORITY,
      connectedAdapterStatuses: new Set(["ready"]),
    }),
    {lifecycle_phase: "adapter_inspected", lifecycle_flags: ["adapter_inspected"]},
  );
});

test("work_item.lifecycle.evaluate handler dispatches cleanly and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("work_item.lifecycle.evaluate");
  assert.ok(handler, "work_item.lifecycle.evaluate handler must be registered");

  const result = (await handler({
    schema_version: WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA,
    operation: "run_phase",
    run: {classification: "state_refreshed"},
    lifecycle_priority: [...PRIORITY],
  })) as JsonObject;
  assert.equal(result.schema_version, WORK_ITEM_LIFECYCLE_RESULT_SCHEMA);
  assert.equal(result.result, "refreshed");

  assert.throws(
    () =>
      evaluateWorkItemLifecyclePolicy({
        schema_version: "wrong_schema",
        operation: "ordered_flags",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateWorkItemLifecyclePolicy({
        schema_version: WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
