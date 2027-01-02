import assert from "node:assert/strict";
import test from "node:test";

import {
  SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
  SUBAGENT_TOPOLOGY_RESULT_SCHEMA,
  bindChildOperationsToTopology,
  buildSubagentExecutionTopology,
  evaluateSubagentTopologyPolicy,
  subagentExecutionPayloadProjection,
  subagentHostRequestProjection,
} from "../../loopx/control_plane/turn_driver/subagent_execution_topology_policy.ts";

test("buildSubagentExecutionTopology enforces max_children, sorts allowed_effect_classes, and tracks rejections", () => {
  const topology = buildSubagentExecutionTopology({
    goalId: "goal-1",
    bundleId: "bundle-1",
    coordinatorAgentId: "coord-1",
    sourceStateRef: "state-ref-1",
    configuredMaxChildren: 1,
    candidates: [
      {
        lane: {
          todo_id: "todo-1",
          lane_id: "lane-1",
          execution_kind: "worker",
          task_packet_digest: "dig-1",
          task_packet: {goal: "g1"},
          effect_boundary: "read_only",
          workspace_ref: "ws-1",
          allowed_effect_classes: ["write_file", "read_file"],
        },
        incomplete_rejection: null,
        capacity_rejection: {todo_id: "todo-1", reason_code: "child_capacity_exceeded"},
      },
      {
        lane: {
          todo_id: "todo-2",
          lane_id: "lane-2",
          allowed_effect_classes: ["run_cmd"],
        },
        incomplete_rejection: null,
        capacity_rejection: {todo_id: "todo-2", reason_code: "child_capacity_exceeded"},
      },
    ],
  });
  assert.equal(topology.topology, "ephemeral_children");
  assert.deepEqual(topology.rationale_codes, [
    "admitted_ephemeral_child_lanes",
    "child_launch_rejected",
  ]);
  assert.deepEqual(
    (topology.execution_envelope as {allowed_effect_classes: string[]})
      .allowed_effect_classes,
    ["read_file", "write_file"],
  );
  assert.equal((topology.lanes as unknown[]).length, 1);
  assert.equal((topology.pre_spawn_rejections as unknown[]).length, 1);

  const serial = buildSubagentExecutionTopology({
    goalId: "goal-1",
    bundleId: "bundle-2",
    coordinatorAgentId: "coord-1",
    sourceStateRef: "state-ref-1",
    configuredMaxChildren: null,
    candidates: [
      {
        lane: null,
        incomplete_rejection: {
          todo_id: "todo-bad",
          reason_code: "child_task_packet_incomplete",
        },
        capacity_rejection: {
          todo_id: "todo-bad",
          reason_code: "child_capacity_exceeded",
        },
      },
    ],
  });
  assert.equal(serial.topology, "serial");
  assert.deepEqual(serial.rationale_codes, [
    "parent_serial_fallback",
    "child_launch_rejected",
  ]);
});

test("bindChildOperationsToTopology and request/payload projections match contract", () => {
  const topology = {
    bundle_id: "bundle-1",
    source_state_ref: "ref-1",
    lanes: [
      {
        todo_id: "todo-1",
        lane_id: "lane-1",
        execution_kind: "worker",
        task_packet_digest: "dig-1",
        task_packet: {prompt: "go"},
        effect_boundary: "bounded",
        workspace_ref: "ws-1",
      },
    ],
  };
  const bound = bindChildOperationsToTopology(
    [{todo_id: "todo-1", title: "ok"}, {todo_id: "todo-2", title: "dropped"}],
    topology,
  );
  assert.equal(bound.length, 1);
  assert.equal(bound[0].lane_id, "lane-1");
  assert.equal(bound[0].bundle_id, "bundle-1");

  assert.deepEqual(
    subagentHostRequestProjection({
      delegation_context: {role: "coord"},
      child_operations: [{todo_id: "todo-1"}],
      subagent_execution_topology: topology,
    }),
    {
      delegation_context: {role: "coord"},
      child_operations: [{todo_id: "todo-1"}],
      subagent_execution_topology: topology,
    },
  );
  assert.deepEqual(
    subagentExecutionPayloadProjection({
      subagent_reconciliation: {ok: true},
      agent_context: {phase: "after_delegate_result"},
    }),
    {
      subagent_reconciliation: {ok: true},
      agent_context: {phase: "after_delegate_result"},
    },
  );
  assert.deepEqual(subagentExecutionPayloadProjection({}), {});
});

test("handler dispatches and fails closed on invalid requests", () => {
  const res = evaluateSubagentTopologyPolicy({
    schema_version: SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
    operation: "execution_payload_projection",
    host_result: {},
  });
  assert.equal(res.schema_version, SUBAGENT_TOPOLOGY_RESULT_SCHEMA);
  assert.deepEqual(res.projection, {});

  assert.throws(
    () =>
      evaluateSubagentTopologyPolicy({
        schema_version: "bad",
        operation: "host_request_projection",
        plan: {},
      }),
    /schema_version/,
  );
  assert.throws(
    () =>
      evaluateSubagentTopologyPolicy({
        schema_version: SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
        operation: "unknown",
      }),
    /unsupported operation/,
  );
});
