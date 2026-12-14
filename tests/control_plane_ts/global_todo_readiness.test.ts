import assert from "node:assert/strict";
import {test} from "node:test";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {projectGlobalTodoReadiness} from "../../loopx/control_plane/todos/decision_scope.ts";

const scope = {kind: "write_scope", granularity: "action", scope_key: "sample"};
const item = {todo_id: "todo_sample", status: "deferred", resume_ready: true, required_decision_scopes: [scope]};
const gate = {todo_id: "todo_gate", unblocks_todo_id: "todo_sample"};
const request = {
  schema_version: "global_todo_readiness_request_v0",
  payload: {selected_todo: item, normal_delivery_allowed: true},
  gates: [{...gate, is_gate: true, target_text: gate.unblocks_todo_id}],
  decoded: {
    "/selected_todo": {todo_id: item.todo_id, required_decision_scopes: [scope],
      identity_text: item.todo_id, status_text: item.status},
  },
};

test("blocked beats deferred and selected; dependency evidence grants no execution authority", () => {
  const result = projectGlobalTodoReadiness(request);
  assert.deepEqual(result, {
    schema_version: "global_todo_readiness_v0",
    candidates: [{item, readiness: "blocked"}],
    warnings: [{reason_code: "conflicting_readiness_projection", todo_id: "todo_sample",
      detail: "Multiple structured readiness signals were projected."}],
  });
  const denied = projectGlobalTodoReadiness({...request,
    decoded: {...request.decoded, "/selected_todo": {...request.decoded["/selected_todo"], status_text: "open"}},
    gates: [],
    payload: {
    selected_todo: {...item, status: "open", resume_ready: false}, normal_delivery_allowed: false,
  }});
  assert.deepEqual(denied.candidates, []);
});

test("a scope covering a different exact target cannot block this candidate", () => {
  const otherGate = {...gate, unblocks_todo_id: "todo_other", decision_scope: scope};
  const result = projectGlobalTodoReadiness({...request,
    gates: [{...otherGate, is_gate: true, target_text: otherGate.unblocks_todo_id}],
  });
  assert.deepEqual(result.candidates, [{item, readiness: "deferred_ready"}]);
});

test("malformed protocol envelopes and codecs fail closed", () => {
  for (const value of [null, {}, {...request, schema_version: "wrong"},
    {...request, decoded: {}}, {...request, payload: []}]) {
    assert.throws(() => projectGlobalTodoReadiness(value), error =>
      error instanceof TypeError || error instanceof EffectRuntimeRequestError);
  }
});

test("unscoped advancement goal selects only first_executable_items[0] as runnable", () => {
  const first = {todo_id: "todo_exec_1", status: "open", priority: "P1", text: "First executable"};
  const second = {todo_id: "todo_exec_2", status: "open", priority: "P2", text: "Second executable"};
  const openOnly = {todo_id: "todo_open_only", status: "open", priority: "P0", text: "Open only"};
  const result = projectGlobalTodoReadiness({
    schema_version: "global_todo_readiness_request_v0",
    payload: {
      selected_todo: null,
      agent_lane_next_action: null,
      normal_delivery_allowed: true,
      agent_identity: null,
      work_lane_contract: {lane: "advancement_task", must_attempt_work: true},
      agent_todo_summary: {
        first_executable_items: [first, second],
        first_open_items: [openOnly, first],
      },
      agent_scope_frontier: {},
    },
    gates: [],
    decoded: {
      "/agent_todo_summary/first_executable_items/0": {
        todo_id: first.todo_id, status: "open", done: false, identity_text: first.todo_id, status_text: "open", target_text: "",
      },
      "/agent_todo_summary/first_executable_items/1": {
        todo_id: second.todo_id, status: "open", done: false, identity_text: second.todo_id, status_text: "open", target_text: "",
      },
      "/agent_todo_summary/first_open_items/0": {
        todo_id: openOnly.todo_id, status: "open", done: false, identity_text: openOnly.todo_id, status_text: "open", target_text: "",
      },
      "/agent_todo_summary/first_open_items/1": {
        todo_id: first.todo_id, status: "open", done: false, identity_text: first.todo_id, status_text: "open", target_text: "",
      },
    },
  });
  assert.deepEqual(result, {
    schema_version: "global_todo_readiness_v0",
    candidates: [{item: first, readiness: "runnable"}],
    warnings: [],
  });
});

test("unscoped fallback stays fail-closed for scoped, denied, non-advancement, malformed, or non-open inputs", () => {
  const first = {todo_id: "todo_exec_1", status: "open", text: "First executable"};
  const base = {
    schema_version: "global_todo_readiness_request_v0",
    payload: {
      selected_todo: null,
      agent_lane_next_action: null,
      normal_delivery_allowed: true,
      agent_identity: null,
      work_lane_contract: {lane: "advancement_task", must_attempt_work: true},
      agent_todo_summary: {first_executable_items: [first]},
      agent_scope_frontier: {},
    },
    gates: [],
    decoded: {
      "/agent_todo_summary/first_executable_items/0": {
        todo_id: first.todo_id, status: "open", done: false, identity_text: first.todo_id, status_text: "open", target_text: "",
      },
    },
  };
  for (const patch of [
    {normal_delivery_allowed: false},
    {agent_identity: {agent_id: "agent-a"}},
    {agent_identity: {agent_id: 123}},
    {agent_identity: "agent-a"},
    {work_lane_contract: {lane: "continuous_monitor", must_attempt_work: true}},
    {work_lane_contract: {lane: "lark_event_inbox", must_attempt_work: true}},
    {work_lane_contract: {lane: "advancement_task", must_attempt_work: false}},
    {work_lane_contract: {}},
    {work_lane_contract: "advancement_task"},
    {selected_todo: "malformed"},
    {agent_lane_next_action: "malformed"},
  ]) {
    const res = projectGlobalTodoReadiness({...base, payload: {...base.payload, ...patch}});
    assert.deepEqual(res.candidates, [], `expected empty candidates for ${JSON.stringify(patch)}`);
  }

  // Malformed selected_todo object without todo_id warns and does not fall back.
  const missingSelectedId = projectGlobalTodoReadiness({
    ...base,
    payload: {...base.payload, selected_todo: {status: "open"}},
    decoded: {
      ...base.decoded,
      "/selected_todo": {todo_id: null, status: "open", done: false, identity_text: "", status_text: "open", target_text: ""},
    },
  });
  assert.deepEqual(missingSelectedId.candidates, []);
  assert.equal((missingSelectedId.warnings as Array<{reason_code: string}>)[0]?.reason_code, "todo_identity_missing");

  // Done, cancelled, or unready deferred heads are never classified runnable.
  for (const [statusText, extraItem, extraFacts] of [
    ["done", {status: "done"}, {done: false}],
    ["open", {status: "open", done: true}, {done: true}],
    ["cancelled", {status: "cancelled"}, {done: false}],
    ["deferred", {status: "deferred", resume_ready: false}, {done: false}],
  ] as const) {
    const res = projectGlobalTodoReadiness({
      ...base,
      payload: {...base.payload, agent_todo_summary: {first_executable_items: [{...first, ...extraItem}]}},
      decoded: {
        "/agent_todo_summary/first_executable_items/0": {
          todo_id: first.todo_id, status: statusText, ...extraFacts,
          identity_text: first.todo_id, status_text: statusText, target_text: "",
        },
      },
    });
    assert.deepEqual(res.candidates, [], `expected empty candidates for status=${statusText}`);
  }

  // A formal gate targeting the unscoped head fails closed to blocked with a conflict warning.
  const gated = projectGlobalTodoReadiness({
    ...base,
    gates: [{todo_id: "gate_1", unblocks_todo_id: first.todo_id, is_gate: true, target_text: first.todo_id}],
  });
  assert.deepEqual(gated.candidates, [{item: first, readiness: "blocked"}]);
  assert.equal((gated.warnings as Array<{reason_code: string}>)[0]?.reason_code, "conflicting_readiness_projection");
});
