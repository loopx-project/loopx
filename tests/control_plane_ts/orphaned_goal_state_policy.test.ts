import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  ORPHANED_GOAL_STATE_CONNECTION_KIND,
  ORPHANED_GOAL_STATE_GATE_SCHEMA,
  ORPHANED_GOAL_STATE_POLICY_REQUEST_SCHEMA,
  ORPHANED_GOAL_STATE_POLICY_RESULT_SCHEMA,
  buildCommandPackFencePatch,
  buildGlobalRegistrationProjection,
  buildGuidedFence,
  buildOrphanedGoalStateGate,
  buildOrphanedGoalStateProjection,
  composeAbsentGoalConnection,
  evaluateOrphanedGoalStatePolicy,
  renderFencedStandaloneMessage,
  renderGuidedLines,
} from "../../loopx/control_plane/goals/orphaned_goal_state_policy.ts";

test("projection, absent connection, gate, and command-pack fence preserve safety invariants", () => {
  assert.equal(buildOrphanedGoalStateProjection("goal-1", []), null);
  const projection = buildOrphanedGoalStateProjection("goal-1", [
    ".loopx/goals/goal-1/ACTIVE_GOAL_STATE.md",
  ]);
  assert.ok(projection !== null);
  assert.equal(projection.schema_version, ORPHANED_GOAL_STATE_GATE_SCHEMA);
  assert.deepEqual(projection.state_file_routes, [".loopx/goals/goal-1/ACTIVE_GOAL_STATE.md"]);

  const ordinary = composeAbsentGoalConnection({
    baseConnection: {project: "/tmp/demo", registry: "/tmp/demo/registry.json"},
    goalId: "goal-1",
    stateFile: "/tmp/demo/.loopx/goals/goal-1/ACTIVE_GOAL_STATE.md",
    stateFileExists: false,
    registryExists: true,
    absenceConnection: "goal_not_in_registry",
    absenceReason: "missing",
    knownGoalIds: ["goal-other"],
    projection: null,
  });
  assert.equal(ordinary.connection_state, "goal_not_in_registry");
  assert.deepEqual(ordinary.known_goal_ids, ["goal-other"]);
  assert.equal("orphaned_goal_state" in ordinary, false);

  const fencedConn = composeAbsentGoalConnection({
    baseConnection: {project: "/tmp/demo", registry: "/tmp/demo/registry.json"},
    goalId: "goal-1",
    stateFile: "/tmp/demo/.loopx/goals/goal-1/ACTIVE_GOAL_STATE.md",
    stateFileExists: true,
    registryExists: true,
    absenceConnection: "goal_not_in_registry",
    absenceReason: "missing",
    knownGoalIds: null,
    projection,
  });
  assert.equal(fencedConn.connection_state, ORPHANED_GOAL_STATE_CONNECTION_KIND);
  assert.equal(fencedConn.bootstrap_continuation_allowed, false);
  assert.equal("known_goal_ids" in fencedConn, false);

  const patch = buildCommandPackFencePatch({
    projection,
    commandKeys: ["status", "connect", "bootstrap"],
    statusCommand: "loopx status --goal-id goal-1",
    quotedProject: "'/tmp/demo'",
    commandPrefix: "loopx",
  });
  assert.ok(patch !== null);
  assert.deepEqual(patch.cleared_command_keys, ["connect", "bootstrap"]);
  assert.equal((patch.safety_updates as JsonObject).host_loop_activation_allowed, false);
  assert.equal((patch.recommended_next_step as JsonObject).kind, "resolve_orphaned_goal_state");
});

test("guided fence and markdown renderers match standalone and guided output", () => {
  const globalProj = buildGlobalRegistrationProjection("goal-2");
  const gate = buildOrphanedGoalStateGate(globalProj, {
    quotedProject: "'/tmp/demo'",
    commandPrefix: "loopx",
    statusCommand: "loopx status --goal-id goal-2",
  });
  const guided = buildGuidedFence(gate);
  assert.equal(guided.blocked_by, ORPHANED_GOAL_STATE_CONNECTION_KIND);
  assert.equal((guided.ordered_steps as JsonObject[]).length, 2);

  const standalone = renderFencedStandaloneMessage({
    project: "/tmp/demo",
    goal_id: "goal-2",
    orphaned_goal_state: gate,
  });
  assert.match(standalone, /# LoopX Bootstrap Command Pack/);
  assert.match(standalone, /connection_state: `orphaned_goal_state`/);
  assert.match(standalone, /backup-state --project \. --current-project-only/);

  assert.equal(renderGuidedLines({}), "");
  const guidedMd = renderGuidedLines({orphaned_goal_state_gate: gate});
  assert.match(guidedMd, /## Orphaned Goal State Gate/);
  assert.doesNotMatch(guidedMd, /orphaned state:/);
});

test("goal.orphaned_state.evaluate handler dispatches and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("goal.orphaned_state.evaluate");
  assert.ok(handler, "goal.orphaned_state.evaluate handler must be registered");

  const resp = (await handler({
    schema_version: ORPHANED_GOAL_STATE_POLICY_REQUEST_SCHEMA,
    operation: "build_global_projection",
    goal_id: "goal-x",
  })) as JsonObject;
  assert.equal(resp.schema_version, ORPHANED_GOAL_STATE_POLICY_RESULT_SCHEMA);
  assert.equal((resp.result as JsonObject).goal_id, "goal-x");

  assert.throws(
    () =>
      evaluateOrphanedGoalStatePolicy({
        schema_version: "wrong_schema",
        operation: "build_global_projection",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateOrphanedGoalStatePolicy({
        schema_version: ORPHANED_GOAL_STATE_POLICY_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
