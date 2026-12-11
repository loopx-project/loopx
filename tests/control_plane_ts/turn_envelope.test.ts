import { EFFECTIVE_ACTIONS } from "../../loopx/control_plane/quota/effective_action.generated.ts";
import { AGENT_SCOPE_FRONTIER_ACTIONS } from "../../loopx/control_plane/agents/agent_scope_frontier.generated.ts";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { deflateSync } from "node:zlib";

import {
  TURN_ACTION_ROUTES,
  turnEnvelopeRoute,
  ACTION_SIGNATURE_COVERAGE_V0,
  ACTION_SIGNATURE_COVERAGE_V3,
  buildTurnEnvelope,
  decodeTurnSource,
  assertTurnEnvelopeConsumerVersion,
  evaluateTurnEnvelope,
  quotaActionSignatureDocument,
  turnEnvelopeActionSignatureDocument,
  turnEnvelopeReplanSettlementIdentity,
  turnEnvelopeScopedSettlementIdentity,
} from "../../loopx/control_plane/quota/turn_envelope.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {settlementIdentityPayload, settlementPlanPayload, type JsonObject} from "../../loopx/control_plane/effect_program.ts";
import { TURN_ENVELOPE_SECTION_TARGETS } from "../../loopx/control_plane/quota/turn_envelope_budget.ts";
import { projectPeerOrchestration } from "../../loopx/control_plane/quota/peer_orchestration.ts";
import {projectQuotaDiagnostics, referenceQuotaSummaryLanes, resolveQuotaSummaryLanes}
  from "../../loopx/control_plane/quota/diagnostic_projection.ts";
import { controllerRequest } from "../../loopx/control_plane/turn_driver/loop_controller.ts";
import {turnScopedCliSettlementPlan} from "../../loopx/control_plane/quota/settlement_plan.ts";
import {referenceVisionContinuation, requireVisionAuditReferences}
  from "../../loopx/control_plane/quota/turn_envelope_references.ts";
import { projectTodoBacklogHygieneTriage } from "../../loopx/control_plane/todos/backlog_hygiene.ts";
import {EXECUTION_PREPARATION_FACTS_SCHEMA_VERSION, projectExecutionPreparation}
  from "../../loopx/control_plane/work_items/execution_preparation.ts";

test("normal-work initial navigation stays scoped while other reads keep discovery", () => {
  const source = payload();
  source.normal_delivery_allowed = true;
  const request = {operation: "context_select", select: [""], list_fields: true, include_initial_read_plan: true};
  for (const change of [null, "action", "delivery", "channel", "missing_channel"]) {
    const context = structuredClone(source);
    if (change === "action") context.effective_action = "wait";
    if (change === "delivery") context.normal_delivery_allowed = false;
    const interaction = context.interaction_contract as JsonObject;
    if (change === "channel") (interaction.agent_channel as JsonObject).delivery_allowed = false;
    if (change === "missing_channel") delete interaction.agent_channel;
    const before = structuredClone(context);
    const scoped = evaluateTurnEnvelope({...request, context, normal_work_initial_read: true});
    if (change === null) assert.ok(scoped.initial_read_plan);
    else {
      assert.equal(scoped.initial_read_plan, undefined);
      assert.equal((scoped.selections as JsonObject[])[0].pointer, "");
      assert.ok(Array.isArray(scoped.initial_read_pointers));
    }
    assert.ok(evaluateTurnEnvelope({...request, context}).initial_read_plan);
    assert.deepEqual(evaluateTurnEnvelope({...request, context, normal_work_initial_read: false}),
      evaluateTurnEnvelope({...request, context}));
    assert.deepEqual(context, before);
  }
  assert.throws(() => evaluateTurnEnvelope({...request, context: source, normal_work_initial_read: "true"}),
    /normal_work_initial_read must be a boolean/);
  for (const scope of [{}, {normal_work_initial_read: false}])
    assert.throws(() => evaluateTurnEnvelope({operation: "context_select", context: null,
      select: ["/goal_id"], recover_selection_errors: "true", ...scope}), /recover-selection-errors must be boolean/);
});

test("complete captures reuse progressive presentation only after source validation", () => {
  const source = payload();
  source.planning_horizon = {core_goal: {acceptance_contract: {outcome_requirements: {
    schema_version: "loopx_goal_outcomes_v0", revision: 1, current_lifetime: true,
    outcomes: [{id: "export", objective: "Deliver the complete result and preserve the final stop.",
      requirements: [{id: "tail", description: "Stop before publication.", status: "unverified",
        agent_review: {id: "tail", conclusion: "unmet", basis_current: false, independently_verified: false,
          note: "The previous negative result remains binding. ".repeat(150), evidence_refs: ["original:failure"]}}],
      sources: [{ref: "original", summary: "Supporting history. ".repeat(150)}]}],
  }}}};
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const before = structuredClone(complete);
  const request = {operation: "progressive_context_delivery", surface: "complete_turn", context: complete,
    native_projection: {path: "source.json", sha256: "a".repeat(64)}};
  const present = (input: JsonObject): JsonObject => {
    const result = structuredClone(input);
    const at = (root: unknown, path: (string | number)[]) => path.reduce<unknown>((row, key) =>
      (row as Record<string | number, unknown>)[key], root);
    for (const change of evaluateTurnEnvelope(input).changes as JsonObject[]) {
      const path = change.path as (string | number)[], key = path.at(-1)!;
      const parent = at(result, path.slice(0, -1)) as Record<string | number, unknown>;
      if (change.remove) delete parent[key];
      else parent[key] = structuredClone(change.from ? at(input, change.from as (string | number)[]) : change.value);
    }
    return result;
  };
  const result = present(request);
  assert.equal(result.projected, true);
  const required = result.context as JsonObject;
  const requirements = (((required.planning_horizon as JsonObject).core_goal as JsonObject)
    .acceptance_contract as JsonObject).outcome_requirements as JsonObject;
  const row = (requirements.outcomes as JsonObject[])[0];
  assert.equal(row.sources, undefined);
  const requirement = (row.requirements as JsonObject[])[0];
  assert.equal(requirement.description, "Stop before publication.");
  assert.deepEqual(requirement.agent_review,
    {id: "tail", conclusion: "unmet", basis_current: false, independently_verified: false});
  assert.deepEqual(required.contract_binding, complete.contract_binding);
  assert.deepEqual(complete, before);
  for (const context of [{...complete, reason: "changed after capture"},
    {...complete, schema_version: "future_complete_turn"}, {...complete, contract_binding: {}}])
    assert.throws(() => evaluateTurnEnvelope({...request, context}));
  // The generic owner still leaves unknown signed shapes untouched; only the
  // checked complete-source entry above may plan presentation of that source.
  assert.equal(present({...request, surface: "turn_envelope"}).projected, false);
});

test("complete diagnostic lanes share exact arrays without losing distinct facts or future fields", () => {
  const item = {todo_id: "task", text: "Original requirements and final stop. ".repeat(80),
    status: "blocked", future: {may_publish: false, value: null}};
  const lane = [item, {...item, todo_id: "dependency", status: "open"}];
  const source: JsonObject = {agent_todo_summary: {schema_version: "todo_summary_v0", open_count: 2,
    first_open_items: structuredClone(lane), first_executable_items: lane,
    backlog_items: structuredClone(lane), claimed_open_items: [...lane].reverse(),
    deferred_items: [{...item, future: {may_publish: 0, value: null}}, lane[1]],
    future_items: structuredClone(lane), future_control: {requires_stop: true}},
    user_todo_summary: {first_open_items: lane, gate_open_items: structuredClone(lane)},
    action_portfolio: {suggested_actions: lane}, future: {items: lane}};
  const before = structuredClone(source), shared = referenceQuotaSummaryLanes(source);
  const summary = shared.agent_todo_summary as JsonObject;
  for (const key of ["first_open_items", "backlog_items"]) {
    assert.equal(summary[key], undefined);
    assert.equal(summary[`${key}_ref`], "$.agent_todo_summary.first_executable_items");
  }
  for (const key of ["first_executable_items", "claimed_open_items", "deferred_items", "future_items", "future_control", "open_count"])
    assert.deepEqual(summary[key], (source.agent_todo_summary as JsonObject)[key]);
  assert.deepEqual(resolveQuotaSummaryLanes(shared), source);
  assert.deepEqual(referenceQuotaSummaryLanes(shared), shared);
  assert.deepEqual(projectQuotaDiagnostics(resolveQuotaSummaryLanes(shared), {capture_ref: "$.source_capture"}),
    projectQuotaDiagnostics(source, {capture_ref: "$.source_capture"}));
  assert.deepEqual(source, before);
  assert.deepEqual(referenceQuotaSummaryLanes({agent_todo_summary: {...source.agent_todo_summary as JsonObject,
    schema_version: "future_summary"}}).agent_todo_summary,
    {...source.agent_todo_summary as JsonObject, schema_version: "future_summary"});
  assert.deepEqual(referenceQuotaSummaryLanes({agent_todo_summary: {first_open_items: [1], first_executable_items: [true]}}),
    {agent_todo_summary: {first_open_items: [1], first_executable_items: [true]}});
});

test("diagnostic references reject ambiguity, chains, wrong roots and missing literal owners", () => {
  const lane = [{todo_id: "task", text: "Complete source. ".repeat(40)}];
  const valid = {agent_todo_summary: {first_executable_items: lane,
    backlog_items_ref: "$.agent_todo_summary.first_executable_items"}};
  for (const patch of [{backlog_items: lane}, {backlog_items_ref: null}, {backlog_items_ref: []},
    {backlog_items_ref: "$.user_todo_summary.first_executable_items"},
    {backlog_items_ref: "$.agent_todo_summary.future_items", future_items: lane},
    {backlog_items_ref: "$.agent_todo_summary.backlog_items"},
    {first_executable_items: null}, {first_executable_items_ref: "$.agent_todo_summary.items", items: lane}]) {
    const invalid = {agent_todo_summary: {...valid.agent_todo_summary, ...patch}};
    const before = structuredClone(invalid);
    assert.throws(() => resolveQuotaSummaryLanes(invalid), /summary lane reference/);
    assert.deepEqual(invalid, before);
  }
});

test("complete producer and Host preserve action semantics when diagnostic lanes share a source", () => {
  const source = payload();
  const lane = [{todo_id: "todo-1", text: "Keep complete requirements and stops. ".repeat(80),
    status: "open", priority: "P0", claimed_by: "agent-ts"}];
  source.agent_todo_summary = {schema_version: "todo_summary_v0", first_open_items: lane,
    first_executable_items: structuredClone(lane), backlog_items: structuredClone(lane), open_count: 1};
  const before = structuredClone(source);
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  assert.equal((complete.agent_todo_summary as JsonObject).backlog_items_ref, "$.agent_todo_summary.first_executable_items");
  const restored = resolveQuotaSummaryLanes(complete);
  delete restored.schema_version; delete restored.contract_binding;
  assert.deepEqual(restored, source);
  const legacy = buildTurnEnvelope({payload: source, scheduler_execution_args: ""});
  const current = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
  assert.deepEqual(turnEnvelopeActionSignatureDocument(current), turnEnvelopeActionSignatureDocument(legacy));
  assert.deepEqual(evaluateTurnEnvelope({operation: "compose_complete", payload: complete, scheduler_execution_args: ""}), complete);
  const host = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: complete, envelope: current});
  assert.equal(host.primary_action, (source.interaction_contract as JsonObject).agent_channel.primary_action);
  assert.deepEqual(host.work_identity, {goal_id: "goal-turn-envelope", agent_id: "agent-ts", todo_id: "todo-1"});
  assert.equal(Object.hasOwn(evaluateTurnEnvelope({operation: "host_context", payload: complete, envelope: current}),
    "work_identity"), false);
  assert.equal(evaluateTurnEnvelope({operation: "complete_host_lineage", payload: complete, envelope: current}).goal_id,
    source.goal_id);
  assert.deepEqual(source, before);
});

test("read-only session lineage consumes one complete source without relaxing Host readers", () => {
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: payload(), scheduler_execution_args: ""});
  const before = structuredClone(complete);
  assert.deepEqual(evaluateTurnEnvelope({operation: "complete_host_lineage", payload: complete}),
    {goal_id: "goal-turn-envelope", agent_id: "agent-ts", todo_id: "todo-1"});
  // A supplied adapter/header remains a Host request, including malformed ones.
  for (const extra of [{envelope: {}}, {envelope: null}, {complete_host_request: {}},
    {complete_host_request: null}]) {
    assert.throws(() => evaluateTurnEnvelope({operation: "complete_host_lineage", payload: complete, ...extra}));
  }
  for (const operation of ["host_context", "host_dispatch_context", "driver_lineage", "execution_context"]) {
    assert.throws(() => evaluateTurnEnvelope({operation, payload: complete}));
  }
  for (const source of [null, false, {}, {...complete, reason: "changed"}]) {
    assert.throws(() => evaluateTurnEnvelope({operation: "complete_host_lineage", payload: source}));
  }
  assert.deepEqual(complete, before);
});

test("current Host dispatch refuses a captured selection that still requires reentry", () => {
  const source = payload();
  source.action_selection_qualification = {
    state: "rejected", requested_todo_id: "todo_111111111111111111111111",
    recovery_action: "reenter_guard_without_selection",
  };
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  for (const operation of ["host_context", "host_dispatch_context", "complete_host_lineage"]) {
    assert.throws(() => evaluateTurnEnvelope({operation, payload: complete,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "a".repeat(64)}}),
    /unadmitted action selection cannot carry execution or settlement authority/);
  }
});

test("operation preflight optionally shares the existing normalized session lineage", () => {
  const source = payload();
  (source.goal_boundary as JsonObject).checkpointed_boundary_authority = {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["src/**"],
  };
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const envelope = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
  const before = structuredClone(complete);
  const legacy = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: complete, envelope});
  assert.equal(legacy.checkpointed_write_approval, true);
  for (const carrier of [{envelope}, {complete_host_request: {
    schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"a".repeat(64)}`,
  }}]) {
    const request = {operation: "host_dispatch_context", payload: complete, ...carrier};
    const original = evaluateTurnEnvelope(request);
    assert.deepEqual(original, legacy);
    assert.equal(Object.hasOwn(original, "session_lineage"), false);
    assert.deepEqual(evaluateTurnEnvelope({...request, include_session_lineage: false}), original);
    const shared = evaluateTurnEnvelope({...request, include_session_lineage: true});
    assert.deepEqual(shared.session_lineage,
      evaluateTurnEnvelope({operation: "complete_host_lineage", payload: complete, ...carrier}));
    delete shared.session_lineage;
    assert.deepEqual(shared, original);
    for (const invalid of [null, 0, 1, "true", {}, []]) {
      assert.throws(() => evaluateTurnEnvelope({...request, include_session_lineage: invalid}), /must be a boolean/);
    }
    for (const damaged of [null, {...complete, reason: "changed source"}]) {
      assert.throws(() => evaluateTurnEnvelope({...request, payload: damaged, include_session_lineage: true}));
    }
  }
  assert.deepEqual(complete, before);
});

test("a native write directory agrees with both captured work scopes", () => {
  const scope = "reports/**";
  const source = payload();
  (source.goal_boundary as JsonObject).write_scope = [scope];
  (source.selected_todo as JsonObject).required_write_scopes = [scope];
  const request = {operation: "host_dispatch_context",
    complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"a".repeat(64)}`}};
  const capture = () => evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const complete = capture();
  assert.deepEqual(evaluateTurnEnvelope({...request, payload: complete, required_write_scope: scope}),
    evaluateTurnEnvelope({...request, payload: complete}));
  assert.throws(() => evaluateTurnEnvelope({...request, payload: complete, required_write_scope: "src/**"}),
    /write directory must match the admitted task and goal scope/);
  (source.selected_todo as JsonObject).required_write_scopes = [];
  assert.throws(() => evaluateTurnEnvelope({...request, payload: capture(), required_write_scope: scope}),
    /write directory must match the admitted task and goal scope/);

  const selected = source.selected_todo as JsonObject;
  const agent = (source.interaction_contract as JsonObject).agent_channel as JsonObject;
  const sourceTodo = {todo_id: selected.todo_id, required_write_scopes: [scope]};
  agent.work_context = {
    complete: true,
    selected_todo_ref: "selected_todo",
    instruction: "Read full task requirements.",
    selected_todo_text_verified: true,
    sources: [{source: "selected_todo", content: {todo: sourceTodo}}],
  };
  delete selected.required_write_scopes;
  const compact = capture();
  assert.deepEqual(evaluateTurnEnvelope({...request, payload: compact, required_write_scope: scope}),
    evaluateTurnEnvelope({...request, payload: compact}));

  sourceTodo.required_write_scopes = ["src/**"];
  selected.required_write_scopes = [scope];
  assert.throws(() => evaluateTurnEnvelope({...request, payload: capture(), required_write_scope: scope}),
    /write directory must match the admitted task and goal scope/);
});

test("Host task presentation is source-checked and keeps task and backlog facts", () => {
  const source = payload();
  source.normal_delivery_allowed = true;
  source.future_task_data = {instructions: "Preserve the final stop. ".repeat(200), value: -0};
  source.agent_todo_summary = {
    schema_version: "todo_summary_v0", monitor_due_items: [],
    backlog_items: [{todo_id: "later", text: "Required dependency."}], future_attention: [],
  };
  source.user_todo_summary = {
    schema_version: "todo_summary_v0", gate_open_items: [],
    first_open_items: [{todo_id: "review", text: "Review the unpublished artifact."}],
    payload_compaction: {schema_version: "quota_todo_summary_payload_compaction_v0",
      compacted_lanes: {gate_open_items: {shown: 0, total: 3}}},
  };
  source.heartbeat_recommendation = {recommended_mode: "steering_audit_then_one_step",
    spend_policy: "append exactly one heartbeat spend only after scope-bounded work " +
      "is validated and written back; one_step: mode, not an operation limit; stop after the readback"};
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const envelope = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
  const before = structuredClone(complete);
  for (const operation of ["host_context", "host_dispatch_context"]) {
    const request = {operation, payload: complete, envelope};
    const plain = evaluateTurnEnvelope(request);
    assert.deepEqual(evaluateTurnEnvelope({...request, include_model_context: false}), plain);
    const checked = evaluateTurnEnvelope({...request, include_model_context: true});
    assert.equal(checked.model_context_schema_version, "loopx_turn_model_context_v0");
    assert.equal(checked.ordinary_work_segment_guidance, false);
    assert.equal(checked.owner_blocker_guidance, false);
    const view = structuredClone(complete);
    const at = (root: unknown, path: (string | number)[]) => path.reduce<unknown>((row, key) =>
      (row as Record<string | number, unknown>)[key], root);
    for (const edit of (checked.model_context_changes as JsonObject).changes as JsonObject[]) {
      const path = edit.path as (string | number)[], key = path.at(-1)!;
      const parent = at(view, path.slice(0, -1)) as Record<string | number, unknown>;
      if (edit.remove) delete parent[key];
      else parent[key] = edit.from ? at(complete, edit.from as (string | number)[]) : edit.value;
    }
    assert.deepEqual(view.future_task_data, complete.future_task_data);
    assert.deepEqual(view.agent_todo_summary, {
      schema_version: "todo_summary_v0",
      backlog_items: [{todo_id: "later", text: "Required dependency."}], future_attention: [],
    });
    assert.deepEqual(view.user_todo_summary, complete.user_todo_summary);
    assert.deepEqual(view.heartbeat_recommendation, source.heartbeat_recommendation);
    assert.deepEqual(view.goal_boundary, complete.goal_boundary);
    assert.deepEqual((view.interaction_contract as JsonObject).agent_channel,
      (complete.interaction_contract as JsonObject).agent_channel);
    assert.equal(Object.hasOwn(view.interaction_contract as JsonObject, "cli_channel"), false);
    assert.equal(Object.hasOwn(view, "contract_binding"), false);
    delete checked.model_context_schema_version; delete checked.model_context_changes;
    assert.deepEqual(checked, plain);
    for (const invalid of [null, 0, "true", {}, []])
      assert.throws(() => evaluateTurnEnvelope({...request, include_model_context: invalid}), /must be a boolean/);
    assert.throws(() => evaluateTurnEnvelope({...request, payload: {...complete, reason: "tampered"},
      include_model_context: true}), /integrity mismatch/);
  }
  for (const variant of [
    {...source, normal_delivery_allowed: false},
    {...source, agent_todo_summary: {...source.agent_todo_summary as JsonObject, schema_version: "future_summary"}},
    {...source, agent_todo_summary: {...source.agent_todo_summary as JsonObject,
      payload_compaction: {schema_version: "future_compaction", compacted_lanes: {}}}},
  ]) {
    const captured = evaluateTurnEnvelope({operation: "compose_complete", payload: variant, scheduler_execution_args: ""});
    const checked = evaluateTurnEnvelope({operation: "host_context", payload: captured, include_model_context: true,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"b".repeat(64)}`}});
    const edits = (checked.model_context_changes as JsonObject).changes as JsonObject[];
    assert.equal(edits.some(edit => (edit.path as string[])[0] === "agent_todo_summary"), false);
  }
  const standardSource = {...source, heartbeat_recommendation: {recommended_mode: "steering_audit_then_one_step",
    spend_policy: "append exactly one heartbeat spend only after scope-bounded work " +
      "is validated and written back; one_step: mode, not an operation limit"}};
  for (const allowed of [true, false]) {
    const captured = evaluateTurnEnvelope({operation: "compose_complete",
      payload: {...standardSource, normal_delivery_allowed: allowed}, scheduler_execution_args: ""});
    const checked = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: captured, include_model_context: true,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"c".repeat(64)}`}});
    assert.equal(checked.ordinary_work_segment_guidance, allowed);
    const edits = (checked.model_context_changes as JsonObject).changes as JsonObject[];
    assert.equal(edits.some(edit =>
      (edit.path as string[]).join(".") === "heartbeat_recommendation.spend_policy" && edit.remove === true), allowed);
  }
  const standardHint = {
    rule: "Verified owner-only blocker: add or reuse a user_gate this turn, even if noted " +
      "in Next Action. Split mixed work; link the smallest blocked Todo. Give the owner " +
      "the action and verification check. Before yielding, reuse a runnable independent " +
      "Todo or check Goal acceptance for a useful independent successor to record. " +
      "Settle any bound Turn, then rerun admission. Non-blocking requests use user_action.",
    section: "User Todo / Owner Review Reading Queue",
    agent_todo_command_template: "loopx todo add --role agent --priority P1 --text '<x>'",
    user_action_command_template: "loopx todo add --role user --task-class user_action --text '<x>'",
    user_gate_command_template: "loopx todo add --role user --task-class user_gate --text '<x>'",
    task_evidence: {instruction: "Preserve extra task hint metadata."},
  };
  for (const [modeName, delivered, action, ruleText, expectsStandard] of [
    ["normal", true, "normal_run", standardHint.rule, true],
    ["custom", true, "normal_run", "Custom owner-blocker policy: keep this verbatim.", false],
    ["non_ordinary_delivery", false, "normal_run", standardHint.rule, false],
    ["non_ordinary_action", true, "control_plane_repair", standardHint.rule, false],
  ] as const) {
    const captured = evaluateTurnEnvelope({operation: "compose_complete", payload: {
      ...source, normal_delivery_allowed: delivered, effective_action: action,
      todo_write_hint: {...standardHint, rule: ruleText},
    }, scheduler_execution_args: ""});
    const checked = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: captured, include_model_context: true,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"d".repeat(64)}`}});
    assert.equal(checked.owner_blocker_guidance, expectsStandard, modeName);
    const view = structuredClone(captured);
    const at = (root: unknown, path: (string | number)[]) => path.reduce<unknown>((row, key) =>
      (row as Record<string | number, unknown>)[key], root);
    for (const edit of (checked.model_context_changes as JsonObject).changes as JsonObject[]) {
      const path = edit.path as (string | number)[], key = path.at(-1)!;
      const parent = at(view, path.slice(0, -1)) as Record<string | number, unknown>;
      if (edit.remove) delete parent[key];
      else parent[key] = edit.from ? at(captured, edit.from as (string | number)[]) : edit.value;
    }
    assert.deepEqual(view.todo_write_hint, expectsStandard
      ? {task_evidence: standardHint.task_evidence}
      : {rule: ruleText, task_evidence: standardHint.task_evidence}, modeName);
    assert.equal((captured.todo_write_hint as JsonObject).user_gate_command_template,
      standardHint.user_gate_command_template, modeName);
  }
  assert.deepEqual(complete, before);
});

test("Native work shares only exact Todo rows inside the model view", () => {
  const row = {schema_version: "todo_item_v0", todo_id: "repeated", status: "open",
    text: "Keep the complete task and stop condition. ".repeat(31), successor_todo_ids: ["next"]};
  const different = {...row, note: "Wait for the upstream confirmation."};
  const future = {...row, todo_id: "future", new_execution_detail: "Retain unfamiliar task fields."};
  const negativeZero = {...row, todo_id: "number", index: -0};
  const positiveZero = {...negativeZero, index: 0};
  const summary = {schema_version: "todo_summary_v0",
    first_executable_items: [row, future, negativeZero],
    backlog_items: [row, different, future, positiveZero]};
  for (const [label, diagnosticRows, allowed, guidance, shares] of [
    ["exact", summary, true, undefined, true],
    ["blocked", summary, false, undefined, false],
    ["existing guidance", summary, true, "An existing reference contract.", false],
    ["small", {...summary,
      first_executable_items: [{...row, text: "Small row."}],
      backlog_items: [{...row, text: "Small row."}, different]}, true, undefined, false],
  ] as const) {
    const source = {...payload(), normal_delivery_allowed: allowed, agent_todo_summary: diagnosticRows,
      ...(guidance === undefined ? {} : {context_reference_instruction: guidance})};
    const captured = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const before = structuredClone(captured);
    const checked = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: captured,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"c".repeat(64)}`},
      include_model_context: true});
    const view = applyTestChanges(captured, (checked.model_context_changes as JsonObject).changes);
    const original = captured.agent_todo_summary as JsonObject;
    const projected = view.agent_todo_summary as JsonObject;
    const pointer = "/agent_todo_summary/first_executable_items/0";
    if (shares) {
      assert.deepEqual((projected.backlog_items as JsonObject[])[0],
        {todo_id: row.todo_id, context_ref: pointer}, label);
      assert.match(view.context_reference_instruction as string, /complete row at that JSON pointer/);
      const rows = projected.backlog_items as JsonObject[];
      rows[0] = (projected.first_executable_items as JsonObject[])[0]!;
      assert.deepEqual(projected, original, "same scope, successors, evidence, and lane order");
    } else {
      assert.deepEqual(projected, original, label);
      assert.equal(view.context_reference_instruction, guidance, label);
    }
    assert.deepEqual(captured, before, "keep source facts and authority unchanged");
  }
});

test("Worker omits a matching ready launch record and keeps unresolved or unfamiliar preparation", () => {
  const ready = projectExecutionPreparation({
    schema_version: EXECUTION_PREPARATION_FACTS_SCHEMA_VERSION,
    goal_id: "goal-turn-envelope", agent_id: "agent-ts", handoff_mode: "hard_lease",
    authority_available: true, selected_todo: {todo_id: "todo-1", status: "open", claimed_by: "agent-ts"},
    leases: [{status: "active", active: true, owner: "agent-ts",
      lease_proof: {idempotency_key: "bound-to-turn", expected_version: 2}}],
  });
  for (const [name, preparation, cliPreparation, completeWork] of [
    ["current", ready, ready, true],
    ["future field", {...ready, repair_instruction: "Wait for the verifier."},
      {...ready, repair_instruction: "Wait for the verifier."}, true],
    ["other task", {...ready, todo_id: "todo-other"}, {...ready, todo_id: "todo-other"}, true],
    ["different receipts", ready, {...ready, lease_proof: {idempotency_key: "new", expected_version: 3}}, true],
    ["unresolved", {...ready, state: "claim_required"}, {...ready, state: "claim_required"}, true],
    ["incomplete work", ready, ready, false],
  ] as const) {
    const source = payload();
    source.normal_delivery_allowed = true;
    source.execution_preparation = preparation;
    const interaction = source.interaction_contract as JsonObject;
    const agent = interaction.agent_channel as JsonObject;
    agent.execution_preparation = structuredClone(preparation);
    agent.work_context = {complete: completeWork, sources: [], instruction: "Use the original task scope."};
    (interaction.cli_channel as JsonObject).execution_preparation = cliPreparation;
    (source.goal_boundary as JsonObject).handoff_mode = "hard_lease";
    const captured = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const before = structuredClone(captured);
    const model = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: captured,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"a".repeat(64)}`},
      include_model_context: true});
    const changes = (model.model_context_changes as JsonObject).changes as JsonObject[];
    for (const path of [["execution_preparation"], ["interaction_contract", "agent_channel", "execution_preparation"]]) {
      const removal = changes.some(change => change.remove === true &&
        JSON.stringify(change.path) === JSON.stringify(path));
      assert.equal(removal, name === "current", name);
    }
    assert.deepEqual(captured, before);
  }
});

test("complete Host recovery preserves the existing driver route and hash preimage", () => {
  const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: payload(), scheduler_execution_args: ""});
  const envelope = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
  const before = structuredClone(complete);
  const historicalCarrier = evaluateTurnEnvelope({operation: "driver_lineage", payload: complete, envelope});
  const header = {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"a".repeat(64)}`};
  const current = evaluateTurnEnvelope({operation: "driver_lineage", payload: complete,
    envelope: {}, complete_host_request: header});
  assert.equal(current.scoped_settlement_identity, null);
  delete current.scoped_settlement_identity;
  assert.deepEqual(current, historicalCarrier);
  for (const changed of [{...header, turn_key: "invalid"}, {...header, source_decision_hash: "wrong"}]) {
    assert.throws(() => evaluateTurnEnvelope({operation: "driver_lineage", payload: complete,
      envelope: {}, complete_host_request: changed}));
  }
  assert.throws(() => evaluateTurnEnvelope({operation: "driver_lineage", payload: complete,
    envelope, complete_host_request: header}));
  assert.deepEqual(complete, before);
});

test("complete recovery and historical readers share all admitted route facts", () => {
  for (const [effectiveAction, shouldRun, mustAttempt, delivery, quiet, userAction, route] of [
    ["normal_run", true, true, true, false, false, "ready_for_host"],
    ["control_plane_repair", true, true, true, false, false, "repair_required"],
    ["autonomous_replan_required", true, true, false, false, false, "replan_required"],
    ["normal_run", true, false, false, false, false, "blocked"],
    ["normal_run", true, true, false, false, false, "blocked"],
    ["normal_run", false, false, false, true, false, "wait"],
    ["normal_run", false, false, false, false, true, "user_action_required"],
  ] as const) {
    const source = payload();
    source.effective_action = effectiveAction;
    source.should_run = shouldRun;
    const interaction = source.interaction_contract as JsonObject;
    Object.assign(interaction.agent_channel as JsonObject,
      {must_attempt: mustAttempt, delivery_allowed: delivery, quiet_noop_allowed: quiet});
    (interaction.user_channel as JsonObject).action_required = userAction;
    const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const envelope = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
    const before = structuredClone({complete, envelope});
    const historical = evaluateTurnEnvelope({operation: "driver_lineage", payload: complete, envelope});
    assert.equal(historical.route, route);
    const current = evaluateTurnEnvelope({operation: "driver_lineage", payload: complete, complete_host_request: {
      schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"a".repeat(64)}`,
    }});
    assert.equal(current.scoped_settlement_identity, null);
    delete current.scoped_settlement_identity;
    assert.deepEqual(current, historical);
    assert.deepEqual({complete, envelope}, before);
  }
});

test("complete recovery keeps request and replan identity qualification with the historical owner", () => {
  for (const requestScope of [false, true]) {
    const scope = {goal_id: "goal-turn-envelope", agent_id: "agent-ts", turn_instance_id: "original-scope"};
    const binding = requestScope ? {request_subject: {request_id: "a".repeat(64), request_revision: 1,
      request_digest: "b".repeat(64), execution_scope_sha256: "c".repeat(64)}}
      : {replan_obligation_id: "replan-original"};
    const identity = settlementIdentityPayload({...scope, ...binding});
    const source = payload();
    source.selected_todo = null;
    source.effective_action = requestScope ? "normal_run" : "autonomous_replan_required";
    if (!requestScope) source.replan_action_packet = {
      schema_version: "replan_action_packet_v0", decision: "replan_required", obligation_id: "replan-original"};
    const interaction = source.interaction_contract as JsonObject;
    (interaction.agent_channel as JsonObject).delivery_allowed = requestScope;
    (interaction.cli_channel as JsonObject).settlement_plan = {
      schema_version: "quota_settlement_plan_v1", identity, ordered_steps: []};
    const header = {schema_version: "loopx_turn_host_request_v1", turn_key: `sha256:${"a".repeat(64)}`};
    const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const envelope = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
    const current = evaluateTurnEnvelope({operation: "driver_lineage", payload: complete, complete_host_request: header});
    assert.equal(current.route, requestScope ? "ready_for_host" : "replan_required");
    assert.deepEqual(current.scoped_settlement_identity, identity);
    assert.deepEqual(turnEnvelopeScopedSettlementIdentity(envelope), identity);
    delete current.scoped_settlement_identity;
    assert.deepEqual(current, evaluateTurnEnvelope({operation: "driver_lineage", payload: complete, envelope}));
    for (const changedScope of [{...scope, goal_id: "other-goal"}, {...scope, agent_id: "other-agent"}]) {
      const changed = structuredClone(source);
      const plan = ((changed.interaction_contract as JsonObject).cli_channel as JsonObject).settlement_plan as JsonObject;
      plan.identity = settlementIdentityPayload({...changedScope, ...binding});
      const contract = evaluateTurnEnvelope({operation: "compose_complete", payload: changed, scheduler_execution_args: ""});
      assert.throws(() => turnEnvelopeScopedSettlementIdentity(buildTurnEnvelope({payload: contract, scheduler_execution_args: ""})));
      assert.throws(() => evaluateTurnEnvelope({operation: "driver_lineage", payload: contract, complete_host_request: header}));
    }
  }
});

test("a blocked prior replan keeps its settlement readback without binding the new Turn", () => {
  const source = payload();
  source.selected_todo = null;
  source.effective_action = "unsettled_host_turn_recovery";
  const interaction = source.interaction_contract as JsonObject;
  const agent = interaction.agent_channel as JsonObject;
  agent.delivery_allowed = false;
  const identity = settlementIdentityPayload({
    goal_id: "goal-turn-envelope", agent_id: "agent-ts",
    replan_obligation_id: "replan-original", turn_instance_id: "original-turn",
  });
  const settlement = {schema_version: "quota_settlement_plan_v1", identity, ordered_steps: []};
  (interaction.cli_channel as JsonObject).settlement_plan = settlement;
  const compose = () => evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const plan = (payload: JsonObject) => evaluateTurnEnvelope({
    operation: "planning_facts", payload, turn_instance_id: "fresh-turn",
  });
  const contract = compose();
  const facts = plan(contract);
  assert.equal(facts.route, "blocked");
  assert.equal(facts.scoped_settlement_identity, null);
  assert.equal(facts.scoped_identity_error, null);
  assert.deepEqual(((facts.work as JsonObject).writeback as JsonObject).settlement_plan, settlement);

  assert.throws(() => evaluateTurnEnvelope({
    operation: "planning_facts", payload: contract, turn_instance_id: "fresh-turn",
    envelope: buildTurnEnvelope({payload: contract, scheduler_execution_args: ""}),
  }), /requires one source without an executor adapter/);
  agent.delivery_allowed = true;
  assert.throws(() => plan(compose()), /settlement identity does not match/);
});

test("complete validation and replan reads preserve the original shared source", () => {
  const source = payload(), interaction = source.interaction_contract as JsonObject;
  const authoring = {instruction: "Preserve every original requirement and stop. ".repeat(40),
    future: {approved: false, observations: [null, 0]}};
  const guidance = "Return the original complete evidence without granting publication. ".repeat(30);
  (interaction.cli_channel as JsonObject).settlement_plan = {ordered_steps: [
    {kind: "durable_writeback", vision_authoring: authoring,
      optional_attachments: [{capability_id: "explore", guidance}]},
  ]};
  (interaction.agent_channel as JsonObject).work_context = {complete: true, sources: [
    {kind: "explore_turn_context", content: {graph: {result_writeback_guidance: guidance}}},
  ]};
  source.replan_read_path = "/capture/original.json";
  source.replan_action_packet = {obligation_id: "original-obligation",
    writeback_contract: {vision_authoring: structuredClone(authoring)}};
  source.autonomous_replan_obligation = {replan_context: {
    obligation_id: "original-obligation", context_id: "original-context"}};
  const lane = [{todo_id: "original-work", text: "Complete original work. ".repeat(30), future: {stop: true}}];
  source.agent_todo_summary = {first_executable_items: lane, first_open_items: structuredClone(lane)};
  const original = structuredClone(source);
  const contract = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  assert.deepEqual(source, original, "composition must not erase the caller's original authoring or evidence");
  assert.ok(contract.replan_action_packet.writeback_contract.vision_authoring_ref);
  assert.equal(contract.agent_todo_summary.first_open_items_ref, "$.agent_todo_summary.first_executable_items");
  const before = structuredClone(contract);
  for (let i = 0; i < 2; i++) {
    evaluateTurnEnvelope({operation: "complete_consumer", payload: contract});
    const envelope = buildTurnEnvelope({payload: contract, scheduler_execution_args: ""});
    const command = String((envelope.replan_action_packet as JsonObject).review);
    const hash = /--source-hash (sha256:[a-f0-9]{64})/.exec(command);
    assert.ok(hash);
    const read = evaluateTurnEnvelope({operation: "replan_view", payload: contract,
      source_hash: hash[1], stage: "review"});
    assert.equal(read.obligation_id, "original-obligation");
    assert.deepEqual(contract, before, "validation and repeated reads must retain the same immutable source");
  }
});

function completeAcceptanceRead(source: JsonObject, outcomeRef = ""): JsonObject {
  const base = payload(), interaction = base.interaction_contract as JsonObject;
  const incoming = (source.interaction_contract ?? {}) as JsonObject;
  const captured = evaluateTurnEnvelope({operation: "compose_complete", scheduler_execution_args: "", payload: {
    ...base, ...source, interaction_contract: {...interaction, ...incoming,
      agent_channel: {...(interaction.agent_channel as JsonObject), ...(incoming.agent_channel as JsonObject ?? {})}},
    replan_read_path: "/capture/original.json",
    replan_action_packet: {obligation_id: "original-obligation"},
    autonomous_replan_obligation: {replan_context: {
      obligation_id: "original-obligation", context_id: "original-context"}}}});
  const sourceHash = (captured.contract_binding as JsonObject).content_hash;
  const read = evaluateTurnEnvelope({operation: "replan_view", payload: captured,
    source_hash: sourceHash, stage: outcomeRef ? "acceptance" : "review", outcome_ref: outcomeRef});
  return outcomeRef ? read : {outcomes: (read.acceptance_index as JsonObject | undefined)?.outcomes};
}

test("both replan readers surface an opted-in reversal for the bound task only", () => {
  const conflict = {todo_id: "todo-1", source_finding_id: "finding-1",
    comparison_candidate_ref: "candidate:outcome-best", proxy_order_reversed: true,
    proxy_comparison_scope: "validation:screen-slice", comparison_finding_ids: ["finding-2", "finding-3"],
    fidelity_status: "order_reversed", paired_candidates: 4, counterevidence_refs: ["result:counter"]};
  const other = {...conflict, todo_id: "todo-foreign", comparison_candidate_ref: "candidate:foreign"};
  const cases = [
    {cues: [other, conflict], scoped: true},
    {cues: [other], scoped: false},
    {cues: [{...conflict, proxy_order_reversed: false}], scoped: false},
    {cues: [], scoped: false},
    {cues: [conflict], selectionRequired: true, scoped: false},
    {cues: [conflict], unbound: true, scoped: false},
    {cues: [conflict], unavailable: true, scoped: false},
  ];
  for (const {cues, scoped, selectionRequired, unbound, unavailable} of cases) {
    const source = payload(), interaction = source.interaction_contract as JsonObject;
    const cli = interaction.cli_channel as JsonObject;
    if (!unbound) cli.settlement_plan = settlementPlanPayload(turnScopedCliSettlementPlan({
      identity: {goal_id: source.goal_id, agent_id: source.agent_id, todo_id: "todo-1", turn_instance_id: "turn"},
      delivery_batch_scale_choices: ["implementation"], command_templates: {
        todo_claim: "claim", todo_completion: "completion", durable_writeback: "writeback",
        quota_spend: "spend", terminal_closeout: "terminal",
      },
    }));
    cli.selection_required = selectionRequired ?? false;
    Object.assign(source, {
      effective_action: "autonomous_replan_required", normal_delivery_allowed: false,
      replan_read_path: "/capture/original.json",
      replan_action_packet: {schema_version: "replan_action_packet_v0", decision: "replan_required",
        obligation_id: "original-obligation"},
      autonomous_replan_obligation: {schema_version: "autonomous_replan_obligation_v0",
        obligation_id: "original-obligation", replan_context: {schema_version: "replan_context_v0",
        obligation_id: "original-obligation", context_id: "original-context",
        explore_basis: {availability: unavailable ? "unavailable" : "available",
          revision: "captured", work_yardsticks: cues},
      }},
    });
    const captured = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const before = structuredClone(captured);
    const source_hash = (captured.contract_binding as JsonObject).content_hash;
    const read = evaluateTurnEnvelope({operation: "replan_view", payload: captured, source_hash, stage: "review"});
    const explore = (read.capabilities as JsonObject).explore as JsonObject;
    const opening = evaluateTurnEnvelope({operation: "context_select", context: captured, initial_read: true});
    const cuesInOpening = (opening.selections as {pointer: string}[])
      .filter(row => row.pointer.includes("/explore_basis/work_yardsticks/"));
    if (scoped) {
      assert.deepEqual(explore.work_yardstick_reversal, {
        todo_id: "todo-1", source_finding_id: "finding-1", comparison_candidate_ref: "candidate:outcome-best",
        proxy_order_reversed: true, proxy_comparison_scope: "validation:screen-slice",
        fidelity_status: "order_reversed", paired_candidates: 4, comparison_finding_ids: ["finding-2", "finding-3"],
      });
      assert.match(String(explore.read_action), /--replan-stage explore$/);
      const prefix = "/autonomous_replan_obligation/replan_context/explore_basis/work_yardsticks/1/";
      assert.deepEqual(cuesInOpening.map(row => row.pointer),
        Object.keys(explore.work_yardstick_reversal as JsonObject).map(field => prefix + field));
      const detail = evaluateTurnEnvelope({operation: "replan_view", payload: captured, source_hash, stage: "explore"});
      assert.deepEqual((detail.explore_basis as JsonObject).work_yardsticks, cues);
      const nativeInput: JsonObject = {
        operation: "context_delivery",
        surface: "complete_turn",
        scope: {goal_id: String(source.goal_id), agent_id: String(source.agent_id),
          session_id: "session", context_epoch: "epoch"},
        capture_id: "c".repeat(64),
        context: {...captured, replan_read_path: "/capture/original.json"},
        native_projection: {
          path: "/capture/recovery.json",
          sha256: "a".repeat(64),
          source_path: "/capture/recovery.json",
          command_template: "loopx --format json quota context-read --select '<pointer>'",
          captured_decision: {path: "/capture/original.json", sha256: "c".repeat(64)},
        },
        consumed_pointers: {},
        include_initial_read_plan: true,
        observe_first_read: true,
      };
      const nativeResult = structuredClone(nativeInput);
      const resolvePath = (root: unknown, path: (string | number)[]) => path.reduce<unknown>(
        (row, key) => (row as Record<string | number, unknown>)[key], root);
      for (const change of evaluateTurnEnvelope(nativeInput).changes as JsonObject[]) {
        const path = change.path as (string | number)[], key = path.at(-1)!;
        const parent = resolvePath(nativeResult, path.slice(0, -1)) as Record<string | number, unknown>;
        if (change.remove) delete parent[key];
        else parent[key] = structuredClone(
          change.from ? resolvePath(nativeInput, change.from as (string | number)[]) : change.value);
      }
      const planSelections = (((nativeResult.initial_read_plan as JsonObject)
        .plan as JsonObject).selections as {pointer: string}[]);
      assert.ok(planSelections.some(row => row.pointer === `${prefix}proxy_order_reversed`));
      assert.equal(
        ((nativeResult.context as JsonObject).replan_action_packet as JsonObject).review,
        undefined,
      );
      assert.equal(nativeResult.projected, false);
    } else {
      assert.ok(!Object.hasOwn(explore, "work_yardstick_reversal"));
      assert.equal(cuesInOpening.length, 0);
    }
    assert.deepEqual(captured, before);
  }
});

test("complete acceptance lookup shares exact content across registered carriers and retains revisions", () => {
  const one = {id: "shared", owner_agent_id: "peer", objective: "Original", revision: 1,
    requirements: [{id: "a", planning_satisfied: false, status: "unverified", description: "Full a"},
      {id: "b", planning_satisfied: false, status: "unverified", description: "Full b"},
      {id: "c", planning_satisfied: true, status: "unverified", description: "Full c",
        agent_review: {conclusion: "met", basis_current: true, independently_verified: false}}],
    work: [{todo_id: "dependency", status: "blocked"}], future: {negative: false, unknown: null}};
  const two = {...one, revision: 2, objective: "Changed"};
  const typedDifference = {...one, future: {negative: 0, unknown: null}};
  const contract = (outcome: unknown) => ({outcome_requirements: {outcomes: [outcome]}});
  const source = {ok: true, goal_id: "goal", agent_identity: {agent_id: "controller"},
    interaction_contract: {agent_channel: {work_context: {sources: [
      {source: "goal_acceptance", content: {status: "loaded", goal_acceptance_contract: contract(one)}},
      {source: "goal_acceptance", content: {status: "loaded", goal_acceptance_contract: contract(two)}},
      {source: "unregistered", content: {goal_acceptance_contract: contract({...one, id: "not-a-source"})}},
    ]}}}, planning_horizon: {core_goal: {acceptance_contract_ref:
      "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract"}},
    agent_todo_summary: {goal_acceptance_contract: contract(typedDifference)}};
  const original = structuredClone(source);
  const index = completeAcceptanceRead(source);
  const rows = index.outcomes as JsonObject[];
  assert.equal(rows.length, 3);
  assert.notEqual(rows[0].outcome_ref, rows[1].outcome_ref);
  assert.deepEqual(rows[0].requirement_states, [
    {requirement_ids: ["a", "b"], planning_satisfied: false, status: "unverified"},
    {requirement_ids: ["c"], planning_satisfied: true, status: "unverified",
      agent_review: {conclusion: "met", basis_current: true, independently_verified: false}},
  ]);
  // The preferred work carrier appears first, followed by the registered
  // summary carrier and the second loaded work source.
  for (const [i, outcome] of [one, typedDifference, two].entries()) {
    const detail = completeAcceptanceRead(source, String(rows[i].outcome_ref));
    assert.deepEqual(detail.outcome, outcome);
  }
  assert.deepEqual(source, original);
});

test("complete acceptance index refuses unknown sources and keeps missing facts unknown", () => {
  const read = (payload: JsonObject) => completeAcceptanceRead(payload);
  for (const payload of [{ok: false}, {ok: true, schema_version: "unknown"},
    {ok: true, agent_todo_summary: {goal_acceptance_contract: {outcome_requirements: {outcomes: null}}}}]) {
    assert.throws(() => read(payload));
  }
  assert.equal(read({ok: true}).outcomes, undefined);
  const source = {ok: true, agent_todo_summary: {goal_acceptance_contract: {outcome_requirements: {
    outcomes: [{id: "unknown", requirements: [{id: "r"}, {id: "null", agent_review: null}]}]}}}};
  const row = (read(source).outcomes as JsonObject[])[0];
  assert.deepEqual(row.requirement_states, [{requirement_ids: ["r"]},
    {requirement_ids: ["null"], agent_review: null}]);
  assert.equal(row.work, undefined);
  assert.throws(() => completeAcceptanceRead(source, "sha256:" + "0".repeat(64)), /exact captured outcome reference/);
});

test("task text commitment has one selected-Todo carrier without changing legacy context elision", () => {
  for (const retainDetail of [false, true]) {
    const source = payload();
    const channel = (source.interaction_contract as JsonObject).agent_channel as JsonObject;
    channel.work_context = {complete: true, selected_todo_ref: "selected_todo",
      instruction: "Read full task requirements.", selected_todo_text_verified: true,
      ...(retainDetail ? {sources: [{source: "selected_todo", content: {todo: {note: "Retain evidence."}}}]} : {})};
    const envelope = buildTurnEnvelope({payload: source,
       scheduler_execution_args: ""});
    const selected = (envelope.action as JsonObject).selected_todo as JsonObject;
    assert.equal(selected.text_source_verified, true);
    assert.equal(envelope.work_context === undefined, !retainDetail);
    assert.equal((envelope.work_context as JsonObject | undefined)?.selected_todo_text_verified, undefined);
    assert.equal(JSON.stringify(envelope).split('"text_source_verified"').length - 1, 1);
    assert.equal((envelope.action_signature as JsonObject).matches, true);
    const legacy = structuredClone(source);
    delete (((legacy.interaction_contract as JsonObject).agent_channel as JsonObject).work_context as JsonObject).selected_todo_text_verified;
    const oldEnvelope = buildTurnEnvelope({payload: legacy,
       scheduler_execution_args: ""});
    assert.equal(((oldEnvelope.action as JsonObject).selected_todo as JsonObject).text_source_verified, undefined);
    assert.equal((oldEnvelope.action_signature as JsonObject).matches, true);
    assert.notEqual((oldEnvelope.action_signature as JsonObject).source_hash,
      (envelope.action_signature as JsonObject).source_hash);
  }
});

test("complete settlement transport is explicit, typed and never rewrites a saved complete source", () => {
  const request = {operation: "compose_complete", payload: payload(), scheduler_execution_args: ""};
  const complete = evaluateTurnEnvelope(request);
  assert.deepEqual(evaluateTurnEnvelope({...request, composed_settlement: false}), complete);
  for (const composed_settlement of [null, 0, 1, "true", {}, []])
    assert.throws(() => evaluateTurnEnvelope({...request, composed_settlement}), /must be a boolean/);
  assert.deepEqual(evaluateTurnEnvelope({...request, payload: complete, composed_settlement: true}), complete);
});

test("the Turn omits backlog diagnostics only when there is no blocked or deferred work", () => {
  const source = {...payload(), normal_delivery_allowed: true};
  const openTodo = {todo_id: "todo-open", status: "open", claimed_by: "agent-ts"};
  const options = {observed_at: "2026-12-09T23:00:00Z", agent_id: "agent-ts"};
  const clean = projectTodoBacklogHygieneTriage({todos: [openTodo], options});
  const compose = (input: JsonObject) => evaluateTurnEnvelope({
    operation: "compose_complete", payload: input, scheduler_execution_args: "",
  });

  const complete = compose({...source, todo_backlog_hygiene: clean});
  assert.deepEqual(complete, compose(source));
  assert.deepEqual(compose(complete), complete);

  const wait = projectTodoBacklogHygieneTriage({todos: [openTodo, {
    todo_id: "todo-wait", status: "deferred", claimed_by: "agent-ts",
    resume_when: "resume_at:2030-01-01T00:00:00Z", resume_ready: false,
  }], options});
  const finding = projectTodoBacklogHygieneTriage({todos: [openTodo, {
    todo_id: "todo-stale", status: "blocked", updated_at: "2026-11-30T00:00:00Z",
  }], options});
  assert.equal(wait.totals.deferred_count, 1);
  assert.ok(finding.findings.length > 0);
  const incomplete = {...clean, totals: {blocked_count: 0, deferred_count: 0}};
  const unknownSchema = {...clean, schema_version: "todo_backlog_hygiene_future"};
  for (const report of [wait, finding, incomplete, unknownSchema]) {
    const decision = compose({...source, todo_backlog_hygiene: report});
    assert.deepEqual(decision.todo_backlog_hygiene, report);
    assert.deepEqual(compose(decision), decision);
  }
  const replan = {...source, effective_action: "autonomous_replan_required", normal_delivery_allowed: false,
    autonomous_replan_obligation: {obligation_id: "replan-1", replan_context: {context_id: "context-1"}}};
  assert.deepEqual(compose({
    ...replan, todo_backlog_hygiene: clean, autonomous_replan_obligation: {
      ...replan.autonomous_replan_obligation,
      replan_context: {...replan.autonomous_replan_obligation.replan_context, todo_backlog_hygiene: clean},
    },
  }), compose(replan));
  const replanWithFinding = {
    ...replan.autonomous_replan_obligation,
    replan_context: {...replan.autonomous_replan_obligation.replan_context, todo_backlog_hygiene: finding},
  };
  assert.deepEqual(compose({...replan,
    autonomous_replan_obligation: replanWithFinding}).autonomous_replan_obligation, replanWithFinding);
});

function payload(): Record<string, unknown> {
  return {
    ok: true,
    goal_id: "goal-turn-envelope",
    agent_id: "agent-ts",
    agent_identity: { agent_id: "agent-ts" },
    decision: "run",
    should_run: true,
    effective_action: "normal_run",
    state: "eligible",
    reason: "one bounded segment is eligible",
    action_required: false,
    open_count: 0,
    recommended_action: "advance one bounded segment",
    selected_todo: {
      todo_id: "todo-1",
      status: "open",
      text: "advance one bounded segment",
      task_repository: "repo",
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "bounded_delivery",
      user_channel: { action_required: false, notify: "DONT_NOTIFY" },
      agent_channel: {
        must_attempt: true,
        delivery_allowed: true,
        quiet_noop_allowed: false,
        primary_action: "advance one bounded segment",
      },
      cli_channel: {
        next_cli_actions: ["loopx refresh-state --goal-id goal-turn-envelope"],
        spend_allowed_now: false,
        spend_after_validation: true,
        spend_policy: "spend once after validated writeback",
      },
    },
    work_lane_contract: {
      schema_version: "work_lane_contract_v0",
      must_attempt_work: true,
    },
    goal_boundary: { rule: "stay_in_scope_or_stop", write_scope: ["loopx/**"] },
  };
}

test("planning selection shares the work owner and complete sources ignore historical identity hints", () => {
  for (const adaptive of [false, true]) {
    const source = payload();
    if (adaptive) source.task_orchestration_contract = {
      schema_version: "task_orchestration_contract_v2", mode: "adaptive", primary_todo_id: "todo-primary",
    };
    const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const envelope = buildTurnEnvelope({payload: complete, scheduler_execution_args: ""});
    const expected = adaptive ? {todo_id: "todo-primary", source: "task_orchestration_contract.primary_todo_id"}
      : (envelope.action as JsonObject).selected_todo;
    const snapshot = structuredClone({complete, envelope});
    const projection = evaluateTurnEnvelope({operation: "driver_lineage", envelope, payload: complete,
      historical_route_text: {primary_todo_id: "foreign", effective_action: "foreign"}});
    assert.deepEqual((projection.action_signature as JsonObject).action,
      {...(turnEnvelopeActionSignatureDocument(envelope).action as JsonObject), selected_todo: expected});
    assert.equal(projection.todo_id, adaptive ? "todo-primary" : "todo-1");
    assert.deepEqual({complete, envelope}, snapshot);
    // An omitted source keeps the old decoder; supplied null remains invalid.
    const historical = evaluateTurnEnvelope({operation: "driver_lineage", envelope});
    assert.deepEqual(((historical.action_signature as JsonObject).action as JsonObject).selected_todo, expected);
    assert.throws(() => evaluateTurnEnvelope({operation: "driver_lineage", envelope, payload: null}));
  }
});

test("managed controller consumes the complete producer source with the shared route semantics", () => {
  for (const [action, delivery, shouldRun, quiet, expected] of [
    ["normal_run", true, true, false, "run_now"],
    ["control_plane_repair", true, true, false, "repair"],
    ["autonomous_replan_required", false, true, false, "replan"],
    ["normal_run", false, true, false, "wait"],
    ["normal_run", false, false, true, "wait"],
  ] as const) {
    const source = payload();
    source.effective_action = action;
    source.should_run = shouldRun;
    const channel = (source.interaction_contract as JsonObject).agent_channel as JsonObject;
    channel.delivery_allowed = delivery;
    channel.must_attempt = shouldRun;
    channel.quiet_noop_allowed = quiet;
    const request = {payload: source, scheduler_execution_args: ""};
    const before = structuredClone(source);
    const complete = evaluateTurnEnvelope({operation: "compose_complete", ...request});
    const result = controllerRequest({operation: "disposition", decision: complete, receipt: null});
    assert.equal(result.ok, true);
    assert.equal((result.value as JsonObject).disposition, expected);
    const damaged = structuredClone(complete);
    damaged.reason = "Substituted after composition";
    assert.match(String(controllerRequest({operation: "disposition", decision: damaged, receipt: null}).message),
      /integrity mismatch/);
    assert.deepEqual(source, before);
  }
  const future = {...payload(), effective_action: "future_repair"};
  assert.equal(turnEnvelopeRoute(buildTurnEnvelope({payload: future, scheduler_execution_args: ""})), "ready_for_host");
  assert.throws(() => evaluateTurnEnvelope({operation: "compose_complete", payload: future,
    scheduler_execution_args: ""}), /Turn effective_action/);
});

test("execution contracts retain complete clauses, nested data and empty values", () => {
  const source = payload();
  const clause = "Preserve original identity / 保留原身份. ".repeat(40) + "Stop on source mismatch.";
  const contracts = {
    work_lane_contract: {schema_version: "work_lane_contract_v1", action: clause,
      outcome_followthrough: {required: true, spend_policy: clause,
        accepted_resolution_kinds: Array.from({length: 12}, (_, i) => `resolution-${i}`),
        evidence: {ordered: ["artifact", "validation"], missing: null}}},
    execution_obligation: {must_attempt_work: true, reason: clause, notify_is_execution_gate: false},
    automation_liveness: {keep_active: true, pause_allowed: false, pause_policy: clause,
      spend_policy: "Only after validated writeback", reason: "", observation: null},
    agent_scope_frontier: {recommended_action: clause, spend_policy: clause, blocks_delivery: false},
    autonomous_replan_scope: {required: false, applies: false, owner_agent_ids: [], context: null},
  };
  Object.assign(source, structuredClone(contracts));
  const envelope = buildTurnEnvelope({payload: source, scheduler_execution_args: ""});
  const capsule = envelope.contract_capsule as JsonObject;
  for (const [field, expected] of Object.entries(contracts)) {
    assert.deepEqual(capsule[field], expected);
    const changed = structuredClone(envelope);
    delete (changed.contract_capsule as JsonObject)[field];
    assert.notDeepEqual(turnEnvelopeActionSignatureDocument(changed),
      turnEnvelopeActionSignatureDocument(envelope));
  }
  // Retained future metadata is data, not a newly interpreted execution rule.
  assert.equal(envelope.should_run, true);
  assert.equal((envelope.compaction as JsonObject).within_budget, false);
  // Existing historical envelopes are checked from their captured content;
  // signature verification never rebuilds an old capsule through the producer.
  const historical = structuredClone(envelope);
  historical.contract_capsule = {schema_version: "loopx_contract_capsule_v0",
    source: "full_quota_decision", work_lane_contract: {must_attempt_work: true}};
  const signatureBefore = turnEnvelopeActionSignatureDocument(historical);
  (source.work_lane_contract as JsonObject).action = "changed later";
  assert.deepEqual(turnEnvelopeActionSignatureDocument(historical), signatureBefore);
  assert.deepEqual(capsule.work_lane_contract, contracts.work_lane_contract);
});

test("a Todo-less planning identity must match the original signed quota binding", () => {
  const identity = {
    schema_version: "quota_settlement_identity_v1", goal_id: "goal-turn-envelope", agent_id: "agent-ts",
    turn_instance_id: "planning-turn", binding_kind: "autonomous_replan", binding_id: "replan-original",
    replan_obligation_id: "replan-original",
    effect_id: "goal-turn-envelope:agent-ts:autonomous_replan:replan-original:planning-turn",
  };
  const source = payload();
  source.selected_todo = null;
  source.effective_action = "autonomous_replan_required";
  source.replan_action_packet = {schema_version: "replan_action_packet_v0", obligation_id: "replan-original"};
  const cli = (source.interaction_contract as JsonObject).cli_channel as JsonObject;
  cli.settlement_plan = {schema_version: "quota_settlement_plan_v1", identity, ordered_steps: []};
  const envelope = buildTurnEnvelope({payload: source,  scheduler_execution_args: ""});
  assert.deepEqual(turnEnvelopeReplanSettlementIdentity(envelope, "planning-turn"), identity);
  assert.throws(() => turnEnvelopeReplanSettlementIdentity(envelope, "different-turn"), /quota admission/);
  for (const field of ["goal_id", "agent_id", "replan_obligation_id", "effect_id"]) {
    const changed = structuredClone(source);
    const changedCli = (changed.interaction_contract as JsonObject).cli_channel as JsonObject;
    ((changedCli.settlement_plan as JsonObject).identity as JsonObject)[field] = "different";
    // Native rebuilding signs the changed bytes too; semantic binding must
    // still fail rather than treating integrity as execution authority.
    const changedEnvelope = buildTurnEnvelope({payload: changed,  scheduler_execution_args: ""});
    assert.throws(() => turnEnvelopeReplanSettlementIdentity(changedEnvelope, "planning-turn"));
  }
  assert.equal(turnEnvelopeReplanSettlementIdentity(buildTurnEnvelope({
    payload: payload(),  scheduler_execution_args: "",
  })), null);
});



test("work profile retains outcome rules, ordered requirements and signature coverage", () => {
  const source = payload();
  const profile = {
    cadence: "bounded_progress_segment", minimum_scale: "multi_surface_or_implementation",
    must_include: ["coherent_artifact", "targeted_validation", "state_writeback"],
    spend_rule: "spend_only_after_artifact_validation_writeback",
    outcome_floor: {configured: true, surface_streak_threshold: 3,
      must_advance: ["primary_goal_outcome"],
      avoid: ["Retain the complete accepted outcome. " + "完整条件 ".repeat(120)]},
    degradation_policy: {small_scale_streak_threshold: 2, on_degradation: "require_blocker_or_expand_next_batch"},
  };
  source.execution_profile = profile;
  const original = structuredClone(source);
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const projected = (envelope.contract_capsule as JsonObject).execution_profile;
  assert.deepEqual(projected, profile);
  const signature = turnEnvelopeActionSignatureDocument(envelope);
  for (const mutate of [
    (value: JsonObject) => {value.minimum_scale = "any_operation";},
    (value: JsonObject) => {value.must_include = [];},
    (value: JsonObject) => {(value.outcome_floor as JsonObject).must_advance = [];},
    (value: JsonObject) => {delete value.degradation_policy;},
  ]) {
    const changed = structuredClone(envelope);
    mutate((changed.contract_capsule as JsonObject).execution_profile as JsonObject);
    assert.notDeepEqual(turnEnvelopeActionSignatureDocument(changed), signature);
  }
  assert.deepEqual(source, original);
  assert.equal((buildTurnEnvelope({payload: payload(),
    scheduler_execution_args: ""}).contract_capsule as JsonObject).execution_profile, undefined);
});

test("budget pressure retains complete independent planning context", () => {
  const source = payload();
  const context = {
    schema_version: "loopx_agent_context_v0", phase: "before_plan",
    scope: {goal_id: source.goal_id, agent_id: "agent-ts", todo_id: "todo-1"},
    target: "coordinator", authority: "guidance_only", delivery: "projected",
    contributions: [{hook_id: "fixture.planning", capability_id: "fixture-planning",
      revision: "1", guidance: ["Inspect original evidence.\nKeep the complete acceptance tail."],
      facts: {live_availability: "not_observed"}, source_refs: ["fixture:evidence"]}],
    failures: [],
  };
  (source.interaction_contract as JsonObject).agent_context = context;
  source.goal_boundary = {execution_profile: {padding: "x".repeat(8_000)}};
  const original = structuredClone(source);
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  assert.deepEqual(envelope.agent_context, context);
  assert.equal((envelope.agent_context as JsonObject).detail_ref, undefined);
  assert.equal((envelope.compaction as JsonObject).within_budget, false);
  assert.deepEqual(quotaActionSignatureDocument(source),
    turnEnvelopeActionSignatureDocument(envelope));
  const signature = structuredClone(turnEnvelopeActionSignatureDocument(envelope));
  ((envelope.agent_context as JsonObject).contributions as JsonObject[])[0].guidance = ["Skip evidence."];
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), signature);
  assert.deepEqual(source, original);
});

test("vision closeout obligations survive projection and signature mutation", () => {
  const source = payload();
  const audit = {
    schema_version: "vision_continuation_audit_v0", required: true,
    decision: "acceptance_gap_open", selected_todo_is_goal_completion: false,
    closeout_allowed_without_evidence: false,
    required_before_closeout: [
      "inspect registered material before public research",
      "preserve the original source and acceptance evidence " + "完整要求🧭 ".repeat(40),
      "derive requirements", "record evidence", "check current authority",
      "retain unsuccessful results", "continue when acceptance is unproven",
    ],
    recommended_action: "Inspect the original evidence first.\nIf acceptance remains unproven, " +
      "keep the vision active and write a successor or replan trigger.",
    authoritative_evidence_kinds: ["evaluation_outputs", "successor_state"],
    not_satisfied_by: ["todo_completion_alone", "vision_checkpoint_alone"],
    vision_gap_judge: {
      schema_version: "vision_gap_judge_v0", done: false, decision: "continue",
      reason: "Evidence remains incomplete.", done_only_when: [],
      continue_when: ["evidence_is_missing_weak_or_stale"], otherwise: "continue",
    },
    acceptance_gaps: [{private_detail: "read from the original capture"}],
  };
  source.vision_continuation_audit = audit;
  const before = structuredClone(source);
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: "", captured_decision_path: "private capture/decision.json"});
  const projected = (envelope.contract_capsule as JsonObject).vision_continuation_audit as JsonObject;
  for (const field of ["required_before_closeout", "recommended_action", "vision_gap_judge",
    "authoritative_evidence_kinds", "not_satisfied_by"] as const) {
    assert.deepEqual(projected[field], audit[field]);
  }
  assert.equal(projected.acceptance_gaps, undefined);
  assert.equal((envelope.detail_ref as JsonObject).full_decision, "cat -- 'private capture/decision.json'");
  assert.deepEqual(source, before);
  assert.deepEqual(quotaActionSignatureDocument(source),
    turnEnvelopeActionSignatureDocument(envelope));
  for (const mutate of [
    (value: JsonObject) => { (value.required_before_closeout as string[]).pop(); },
    (value: JsonObject) => { (value.required_before_closeout as string[]).reverse(); },
    (value: JsonObject) => { value.recommended_action = "close the vision"; },
    (value: JsonObject) => { (value.vision_gap_judge as JsonObject).done = true; },
    (value: JsonObject) => { value.not_satisfied_by = []; },
  ]) {
    const changed = structuredClone(envelope);
    mutate((changed.contract_capsule as JsonObject).vision_continuation_audit as JsonObject);
    assert.notDeepEqual(turnEnvelopeActionSignatureDocument(changed),
      turnEnvelopeActionSignatureDocument(envelope));
  }
  (projected.required_before_closeout as string[]).push("consumer edit");
  assert.deepEqual(source, before);
});

test("only an exact complete CLI Vision view shares its required audit", () => {
  const clauses = ["Read and verify the registered original Vision source.".repeat(12)];
  const view = {required: true, required_before_closeout: clauses, recommended_action: "Continue."};
  const root = {schema_version: "vision_continuation_audit_v0", ...view, acceptance_gaps: ["open"]};
  const source = (audit: JsonObject) => ({vision_continuation_audit: root, interaction_contract: {
    agent_channel: {vision_continuation_audit: root}, cli_channel: {vision_continuation_audit: audit},
  }});
  const getCli = (result: JsonObject) =>
    ((result.interaction_contract as JsonObject).cli_channel as JsonObject).vision_continuation_audit;
  const exact = source(view);
  const shared = referenceVisionContinuation(exact, undefined, true);
  const reference = {projection_ref: "$.vision_continuation_audit", projection_view: "cli_channel", required: true};
  assert.deepEqual(getCli(shared), reference);
  assert.deepEqual(shared.vision_continuation_audit, root);
  assert.deepEqual(referenceVisionContinuation(shared, undefined, true), shared);
  assert.deepEqual(getCli(referenceVisionContinuation(exact)), view);
  for (const changed of [{...view, required_before_closeout: ["Shorter."]},
    {...view, new_channel_obligation: "Read the omitted evidence."}]) {
    assert.deepEqual(getCli(referenceVisionContinuation(source(changed), undefined, true)), changed);
  }
  assert.throws(() => requireVisionAuditReferences(source({...reference, required: false})), /complete inline root owner/);
  assert.throws(() => requireVisionAuditReferences({...shared, vision_continuation_audit: reference}),
    /complete inline root owner/);
});

test("absent vision audit retains the existing envelope shape", () => {
  const source = payload();
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  assert.equal((envelope.contract_capsule as JsonObject).vision_continuation_audit, undefined);
});

test("capability facts retain exact current and historical source fields", () => {
  for (const fields of [
    {required: ["network", "filesystem_write"], missing: ["network"]},
    {required: ["network"], missing: []},
    {required_capabilities: ["network"], missing_capabilities: ["network"]},
  ]) {
    const source = payload();
    source.capability_gate = {action: "repair_bridge", reason: "Unavailable capability",
      ...fields, runnable_candidates: [{private_detail: "not in compact context"}], available: ["shell"]};
    const before = structuredClone(source);
    const envelope = buildTurnEnvelope({payload: source,
      scheduler_execution_args: ""});
    assert.deepEqual((envelope.boundary as JsonObject).capability_gate,
      {action: "repair_bridge", reason: "Unavailable capability", ...fields});
    assert.deepEqual(source, before);
    assert.deepEqual(quotaActionSignatureDocument(source),
      turnEnvelopeActionSignatureDocument(envelope));
    const changed = structuredClone(envelope);
    ((changed.boundary as JsonObject).capability_gate as JsonObject)[Object.keys(fields)[1]] = ["different"];
    assert.notDeepEqual(turnEnvelopeActionSignatureDocument(changed), turnEnvelopeActionSignatureDocument(envelope));
  }
});

test("optional memory participation is compact, verified and signed", () => {
  const plain = payload();
  const build = (source: JsonObject) => buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  const ordinary = build(plain);
  const memory = {enabled: true, configured_for_agent: true, experiment_available: true,
    automatic_recall: true, automatic_ingest: false, config_path: "private-config",
    enablement_receipt: {diagnostic: "not-host-context"}};
  for (const flag of ["enabled", "configured_for_agent", "experiment_available"]) {
    const source = payload();
    (source.goal_boundary as JsonObject).capabilities = {reward_memory: {...memory, [flag]: false}};
    assert.deepEqual(build(source).boundary, ordinary.boundary);
  }
  for (const [recall, ingest] of [[true, false], [false, true], [true, true], [false, false]]) {
    const source = payload();
    (source.goal_boundary as JsonObject).capabilities = {reward_memory: {...memory,
      automatic_recall: recall, automatic_ingest: ingest}};
    const envelope = build(source);
    const projected = (envelope.boundary as JsonObject).capabilities;
    assert.deepEqual(projected, recall || ingest ? {reward_memory: {
      automatic_recall: recall, automatic_ingest: ingest,
    }} : undefined);
    assert.deepEqual(quotaActionSignatureDocument(source),
      turnEnvelopeActionSignatureDocument(envelope));
    if (recall || ingest) {
      const signed = JSON.parse(JSON.stringify(turnEnvelopeActionSignatureDocument(envelope)));
      ((projected as JsonObject).reward_memory as JsonObject).automatic_ingest = !ingest;
      assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), signed);
    }
  }
});

test("settlement-only replans preserve owed commands and do not demand another outcome", () => {
  const prefix = "loopx --runtime-root /" + "long-path/".repeat(50);
  for (const commands of [
    [prefix + " refresh-state --goal-id goal-turn-envelope --turn-instance-id turn-original",
      prefix + " quota spend-slot --goal-id goal-turn-envelope --turn-instance-id turn-original --execute"],
    [prefix + " quota spend-slot --goal-id goal-turn-envelope --turn-instance-id turn-original --execute"],
  ]) {
    const source = payload();
    const interaction = source.interaction_contract as JsonObject;
    (interaction.cli_channel as JsonObject).next_cli_actions = commands;
    (interaction.agent_channel as JsonObject).primary_action = "Finish only the original Turn settlement; do not execute its successor.";
    source.replan_action_packet = {schema_version: "replan_action_packet_v0",
      obligation_id: "replan-1111111111111111", settlement_only: true,
      successor_todo_id: "todo_independent_successor", decision: "settlement_pending",
      writeback_contract: {rule: "Finish only the original Turn settlement; do not execute its successor."}};
    const envelope = buildTurnEnvelope({payload: source,  scheduler_execution_args: ""});
    assert.deepEqual((envelope.writeback as JsonObject).next_cli_actions, commands);
    assert.equal((envelope.replan_action_packet as JsonObject).settlement_only, true);
    assert.match(String((envelope.action as JsonObject).recommended_action), /original Turn settlement/);
    assert.equal((envelope.action as JsonObject).primary_action, (interaction.agent_channel as JsonObject).primary_action);
    assert.deepEqual(quotaActionSignatureDocument(source), turnEnvelopeActionSignatureDocument(envelope));
    const complete = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const host = evaluateTurnEnvelope({operation: "host_dispatch_context", payload: complete,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "a".repeat(64)}});
    assert.equal(host.primary_action, (interaction.agent_channel as JsonObject).primary_action);
    assert.equal(host.replan_admitted, true);
  }
});

test("a projected successor preserves its original closeout guard in the compact envelope", () => {
  const source = payload();
  const successor = "loopx todo add --goal-id goal-turn-envelope --replan-obligation-id replan-1111111111111111";
  const guard = "loopx --runtime-root /" + "long-path/".repeat(50) +
    " quota should-run --codex-app --goal-id goal-turn-envelope --turn-instance-id turn-original";
  const interaction = source.interaction_contract as JsonObject;
  (interaction.cli_channel as JsonObject).next_cli_actions = ["execute replan_action_packet.writeback_contract.successor_command", guard,
    "finish only the original Turn before ending; do not execute its successor"];
  source.replan_action_packet = {schema_version: "replan_action_packet_v0",
    obligation_id: "replan-1111111111111111", writeback_contract: {successor_command: successor}};
  const envelope = buildTurnEnvelope({payload: source,  scheduler_execution_args: ""});
  assert.deepEqual((envelope.writeback as JsonObject).next_cli_actions, [successor, guard]);
  assert.deepEqual(quotaActionSignatureDocument(source), turnEnvelopeActionSignatureDocument(envelope));
});

for (const [repair, subcommand] of [["quota_spend", "quota spend-slot"], ["durable_writeback", "checkpoint-context"]]) {
  test(`receipt-bound ${repair} transports the original executable command intact`, () => {
    const source = payload();
    const spend = repair === "quota_spend";
    const command = "loopx --runtime-root /" + "long-path/".repeat(50) +
      ` ${subcommand} --goal-id goal-turn-envelope --agent-id agent-ts --todo-id todo-1` +
      " --turn-instance-id turn-original" + (spend ? " --execute" : "");
    const interaction = source.interaction_contract as JsonObject;
    Object.assign(interaction.agent_channel as JsonObject, {delivery_allowed: false});
    Object.assign(interaction.cli_channel as JsonObject, {next_cli_actions: [command], spend_allowed_now: spend});
    source.unsettled_host_turn_recovery = {schema_version: "unsettled_host_turn_recovery_v0",
      scope: "current_turn", repair, binding_kind: "todo", binding_id: "todo-1", turn_instance_id: "turn-original"};
    const envelope = buildTurnEnvelope({payload: source, scheduler_execution_args: ""});
    assert.equal((envelope.action as JsonObject).delivery_allowed, false);
    assert.deepEqual((envelope.writeback as JsonObject).next_cli_actions, [command]);
    assert.deepEqual(quotaActionSignatureDocument(source), turnEnvelopeActionSignatureDocument(envelope));
  });
}

test("large peer inventories retain scoped gates and signed detail without hiding tasks", () => {
  const source = payload();
  const items = Array.from({ length: 50 }, (_, i) => ({ todo_id: `todo_${i}`,
    claimed_by: "worker", status: "open", task_class: "advancement_task",
    title: "Inspect independent source and return verified evidence" }));
  for (const available of [[], ["peer_agent_activation"]]) {
    const peer = projectPeerOrchestration({ agent_id: "parent", registered_agents: ["worker"],
      items, available_capabilities: available, agents: [{ agent_id: "worker", state: "running" }] })!;
    for (const nested of [false, true]) {
      source.task_orchestration_contract = nested
        ? { mode: "adaptive", execution_state: "ready", eligible_child_lanes: [{ todo_id: "local-child" }], peer_activation_diagnostic: peer }
        : peer;
      const render = () => buildTurnEnvelope({ payload: source,
         scheduler_execution_args: " --available-capability shell" });
      const envelope = render();
      const contract = envelope.task_orchestration_contract as JsonObject;
      const compact = (nested ? contract.peer_activation_diagnostic : contract) as JsonObject;
      assert.equal(compact.execution_scope, "peer_agent_activation");
      assert.equal(compact.execution_state, available.length ? "ready" : "blocked");
      assert.equal(compact.activation_allowed, available.length > 0);
      assert.equal(Number(compact.eligible_peer_count) + Number(compact.blocked_peer_count), 50);
      assert.equal(compact.read_required, true);
      assert.equal(compact.eligible_peer_lanes, undefined);
      assert.equal((peer.eligible_peer_lanes as unknown[]).length + (peer.blocked_peer_lanes as unknown[]).length, 50);
      assert.equal((envelope.compaction as JsonObject).within_budget, true);
      assert.deepEqual(quotaActionSignatureDocument(source), turnEnvelopeActionSignatureDocument(envelope));
      const rows = (available.length ? peer.eligible_peer_lanes : peer.blocked_peer_lanes) as JsonObject[];
      rows[0].todo_id = `changed-identity-${nested}`;
      assert.notEqual((render().action_signature as JsonObject).source_hash, (envelope.action_signature as JsonObject).source_hash);
      if (nested) assert.deepEqual(contract.eligible_child_lanes, [{ todo_id: "local-child" }]);
    }
  }
});

test("Turn preserves checkpointed scope approval without lifting other gates", () => {
  const source = payload();
  const scope = source.goal_boundary as Record<string, unknown>;
  scope.requires_parent_approval = ["write", "publish", "production-action"];
  const render = () => buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  const baseline = render();
  scope.checkpointed_boundary_authority = {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1,
    active_write_scope: ["src/**"], entries: [{source: "operator-decision"}],
  };
  const approved = render();
  const boundary = approved.boundary as Record<string, unknown>;
  assert.deepEqual(boundary.checkpointed_boundary_authority, {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1,
    active_write_scope: ["src/**"],
  });
  assert.deepEqual(boundary.requires_parent_approval, ["write", "publish", "production-action"]);
  for (const inactive of [
    {schema_version: "checkpointed_boundary_authority_v0", active_count: 0, active_write_scope: []},
    {schema_version: "unknown", active_count: 1, active_write_scope: ["**"]},
    {schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: [null, ""]},
  ]) {
    scope.checkpointed_boundary_authority = inactive;
    assert.deepEqual(render().boundary, baseline.boundary);
  }
  delete scope.checkpointed_boundary_authority;
  assert.deepEqual(render(), baseline);
});

test("boundary obligations remain complete literals beyond display budgets", () => {
  const source = payload();
  const scopes = [...Array.from({length: 19}, (_, i) => `public/surface/${i}/**`),
    `public/${"nested/".repeat(30)}two  spaces/**`, "tests/**"];
  const boundary = source.goal_boundary as JsonObject;
  Object.assign(boundary, {
    write_scope: scopes,
    available_capabilities: Array.from({length: 20}, (_, i) => `capability_${i}`),
    requires_parent_approval: Array.from({length: 20}, (_, i) => `action_${i}`),
    guards: [...Array.from({length: 9}, (_, i) => `Preserve evidence ${i}`),
      "Keep the complete original evidence.\n".repeat(12) + "Stop before publishing private material."],
    stop_condition: "Read the full original source.\n".repeat(14) + "Stop when owner approval is missing.",
    checkpointed_boundary_authority: {
      schema_version: "checkpointed_boundary_authority_v0", active_count: 2,
      active_write_scope: scopes, entries: [{source: "private-decision-evidence"}],
    },
  });
  const original = structuredClone(source);
  const envelope = buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  const projected = envelope.boundary as JsonObject;
  for (const field of ["write_scope", "available_capabilities", "requires_parent_approval", "guards", "stop_condition"]) {
    assert.deepEqual(projected[field], boundary[field], field);
    const changedSource = structuredClone(source);
    const changed = changedSource.goal_boundary as JsonObject;
    if (Array.isArray(changed[field])) (changed[field] as unknown[]).pop();
    else changed[field] = String(changed[field]).replace("Stop when owner approval is missing.", "Continue.");
    assert.notDeepEqual(quotaActionSignatureDocument(changedSource),
      turnEnvelopeActionSignatureDocument(envelope), field);
  }
  const approval = projected.checkpointed_boundary_authority as JsonObject;
  assert.deepEqual(approval.active_write_scope, scopes);
  assert.equal(approval.entries, undefined);
  assert.deepEqual(source, original);
  (projected.write_scope as string[]).pop();
  assert.deepEqual(source, original);
});

test("explicit empty boundary lists remain distinguishable from absent facts", () => {
  const source = payload();
  source.goal_boundary = {write_scope: [], available_capabilities: [], requires_parent_approval: [], guards: [], stop_condition: ""};
  const envelope = buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  assert.deepEqual(envelope.boundary, {rule: "stay_in_scope_or_stop", ...source.goal_boundary as JsonObject});
});

test("required commands remain intact independently of additive hook prompt budgets", () => {
  const source = payload();
  const baseline = buildTurnEnvelope({ payload: source,  scheduler_execution_args: "" });
  const command = "loopx inspect --registry /" + "route/".repeat(80) + "registry.json";
  const read = { kind: "fixture_read", command, reason: "Read the pending observation",
    source: "turn_start_capability_hook" };
  source.required_reads = [read];
  const ordinary = buildTurnEnvelope({ payload: source,  scheduler_execution_args: "" });
  assert.equal((ordinary.compaction as JsonObject).budget_bytes, 8_192);
  assert.equal((ordinary.required_reads as JsonObject[])[0].command, command);
  assert.equal((ordinary.compaction as JsonObject).hook_prompt_budget_bytes, undefined);
  source.required_reads = [{ ...read, prompt_budget_bytes: 1_536 }];
  const active = buildTurnEnvelope({ payload: source,  scheduler_execution_args: "" });
  assert.equal((active.required_reads as JsonObject[])[0].command, command);
  assert.equal((active.compaction as JsonObject).budget_bytes, 8_192 + 1_536);
  assert.equal((active.compaction as JsonObject).hook_prompt_budget_bytes, 1_536);
  assert.equal((active.compaction as JsonObject).envelope_utf8_bytes, Buffer.byteLength(JSON.stringify(active)));
  for (const field of ["action", "user", "scheduler", "execution_policy", "writeback"]) {
    assert.deepEqual(active[field], baseline[field]);
  }
  source.required_reads = [{ ...read, source: "other", prompt_budget_bytes: 1_536 }];
  const unrelated = buildTurnEnvelope({ payload: source,  scheduler_execution_args: "" });
  assert.equal((unrelated.compaction as JsonObject).budget_bytes, 8_192);
  delete source.required_reads;
  assert.deepEqual(buildTurnEnvelope({ payload: source,  scheduler_execution_args: "" }), baseline);
});

test("pending capability action outranks stale replan commands and remains signed", () => {
  const source = payload();
  const command = "loopx periodic-report consume-pending --goal-id goal-turn-envelope --agent-id agent-ts --execute";
  source.effective_action = "governed_capability_intent";
  source.pending_capability_intent = {
    schema_version: "pending_capability_intent_projection_v0",
    capability_id: "periodic-report", intent_kind: "periodic_report.trigger_evaluation",
    idempotency_key: "periodic-report:fixture", intent_digest: "sha256:" + "a".repeat(64),
    goal_id: "goal-turn-envelope", agent_id: "agent-ts", state: "pending",
    action_kind: "consume_periodic_report_intent", action_summary: "Prepare one report",
    command, generation_authorized: true, external_delivery_authorized: true,
    agent_read_required: true,
  };
  source.replan_action_packet = {
    schema_version: "fixture-replan", decision: "replan",
    writeback_contract: { successor_command: "loopx todo add --goal-id goal-turn-envelope" },
  };
  const envelope = buildTurnEnvelope({payload: source,  scheduler_execution_args: ""});
  assert.equal(envelope.replan_action_packet, null);
  assert.deepEqual((envelope.writeback as JsonObject).next_cli_actions, [command]);
  assert.equal((envelope.required_reads as JsonObject[]).some(read => read.source === "selected_todo"), false);
  const signed = JSON.parse(JSON.stringify(turnEnvelopeActionSignatureDocument(envelope)));
  assert.deepEqual((signed.action as JsonObject).capability_intent, source.pending_capability_intent);
  const contract = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const completeEnvelope = buildTurnEnvelope({payload: contract, scheduler_execution_args: ""});
  const host = evaluateTurnEnvelope({operation: "host_context", payload: contract, envelope: completeEnvelope});
  assert.equal(Object.hasOwn(host, "decision"), false); // Do not echo the checked source over the bridge.
  assert.equal(host.execution_profile_present, false);
  assert.equal(host.primary_action, "advance one bounded segment");
  assert.equal(host.replan_admitted, false);
  const replanContract = evaluateTurnEnvelope({operation: "compose_complete",
    payload: {...source, effective_action: "autonomous_replan_required"}, scheduler_execution_args: ""});
  const replanHost = evaluateTurnEnvelope({operation: "host_context", payload: replanContract,
    envelope: buildTurnEnvelope({payload: replanContract, scheduler_execution_args: ""})});
  assert.equal(replanHost.primary_action, "produce one required semantic outcome");
  assert.equal(replanHost.replan_admitted, true);
  for (const [decision, expected] of [[contract, host], [replanContract, replanHost]]) {
    assert.deepEqual(evaluateTurnEnvelope({operation: "host_context", payload: decision,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "a".repeat(64)}}),
    expected);
  }
  (source.pending_capability_intent as JsonObject).command = "untrusted replacement";
  assert.throws(() => buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""}), /action is unsupported/);
});

test("Turn envelope transaction owns compaction and signature construction", () => {
  const source = payload();
  const envelope = buildTurnEnvelope({
    payload: source,

    scheduler_execution_args: " --scheduler-runtime-profile codex_app",
  });

  assert.equal(envelope.schema_version, "loopx_turn_envelope_v0");
  assert.equal(envelope.agent_id, "agent-ts");
  assert.equal(
    (envelope.detail_ref as Record<string, unknown>).full_decision,
    "loopx --format json quota should-run --goal-id goal-turn-envelope " +
      "--agent-id agent-ts --scheduler-runtime-profile codex_app",
  );
  const capsule = envelope.contract_capsule as Record<string, unknown>;
  assert.equal(capsule.protocol_action_packet, undefined);
  const signature = envelope.action_signature as Record<string, unknown>;
  assert.equal(signature.coverage, ACTION_SIGNATURE_COVERAGE_V0);
  assert.equal(signature.matches, true);
  assert.equal(
    signature.envelope_hash,
    (signature.source_hash as string),
  );
  assert.equal(
    (envelope.compaction as Record<string, unknown>).within_budget,
    true,
  );
});

test("Trae App Turn envelope preserves app automation without a Codex alias", () => {
  const source = payload();
  source.scheduler_hint = {
    action: "run_now",
    cadence_class: "active_work",
    app_automation: {
      host_surface: "trae_app",
      apply: "update_automation_cadence_if_possible",
      recommended_rrule: "FREQ=MINUTELY;INTERVAL=3",
      stateful_backoff: {
        state_key: "scheduler_hint.app_automation.stateful_backoff",
        current_rrule: "FREQ=MINUTELY;INTERVAL=15",
        apply_needed: true,
        ack_needed: false,
        state_status: "reset_required",
      },
      ack_hint: {
        cli_args: [
          "quota", "scheduler-ack-current", "--surface", "trae_app",
          "--execute",
        ],
      },
      failure_hint: {
        cli_args: [
          "quota", "scheduler-fail-current", "--surface", "trae_app",
          "--execute",
        ],
      },
    },
  };

  const envelope = buildTurnEnvelope({
    payload: source,

    scheduler_execution_args: " --scheduler-runtime-profile trae_app",
  });
  const scheduler = envelope.scheduler as Record<string, unknown>;
  const app = scheduler.app_automation as Record<string, unknown>;

  assert.equal(scheduler.codex_app, undefined);
  assert.equal(app.host_surface, "trae_app");
  assert.deepEqual(app.ack_cli_args, [
    "quota", "scheduler-ack-current", "--surface", "trae_app",
    "--execute",
  ]);
  assert.equal(
    (app.stateful_backoff as Record<string, unknown>).state_key,
    "scheduler_hint.app_automation.stateful_backoff",
  );
  assert.deepEqual(app.failure_cli_args_detail_ref, {
    reason: "cold_path_until_host_update_failure",
    detail_ref: "full_decision.scheduler_hint.app_automation.failure_hint.cli_args",
  });
});

test("scheduler omitted argv resolves the captured source carrier, never a new quota command", () => {
  for (const carrier of ["app_automation", "codex_app"]) {
    const source = payload();
    const ack = ["quota", "scheduler-ack-current", "--registry", "r".repeat(513)];
    const failure = ["quota", "scheduler-fail-current", "--execute"];
    source.scheduler_hint = {action: "run_now", [carrier]: {
      host_surface: "codex_app", ack_hint: {cli_args: ack}, failure_hint: {cli_args: failure},
    }};
    if (carrier === "app_automation") {
      (source.scheduler_hint as JsonObject).codex_app = {ack_hint: {cli_args: ["different-alias"]}};
    }
    const before = structuredClone(source);
    const envelope = buildTurnEnvelope({payload: source,
      scheduler_execution_args: " --codex-app", captured_decision_path: "/tmp/capture/decision.json"});
    const app = (envelope.scheduler as JsonObject)[carrier] as JsonObject;
    if (carrier === "app_automation") assert.deepEqual((envelope.scheduler as JsonObject).codex_app, app);
    assert.equal(app.ack_cli_args, undefined);
    for (const [field, expected] of [["ack", ack], ["failure", failure]] as const) {
      const ref = app[`${field}_cli_args_detail_ref`] as JsonObject;
      assert.equal(ref.request, undefined);
      assert.equal(ref.detail_ref, `full_decision.scheduler_hint.${carrier}.${field}_hint.cli_args`);
      const resolved = String(ref.detail_ref).split(".").slice(1)
        .reduce<unknown>((value, key) => (value as JsonObject)[key], source);
      assert.deepEqual(resolved, expected);
    }
    assert.equal((envelope.detail_ref as JsonObject).full_decision, "cat -- /tmp/capture/decision.json");
    assert.deepEqual(source, before);
    assert.deepEqual(quotaActionSignatureDocument(source),
      turnEnvelopeActionSignatureDocument(envelope));
    const changed = structuredClone(envelope);
    ((((changed.scheduler as JsonObject)[carrier] as JsonObject).ack_cli_args_detail_ref) as JsonObject)
      .detail_ref = "full_decision.scheduler_hint.wrong.ack_hint.cli_args";
    assert.notDeepEqual(turnEnvelopeActionSignatureDocument(changed), turnEnvelopeActionSignatureDocument(envelope));
  }
});

test("monitor-only capsule preserves the non-runnable non-monitor count", () => {
  const source = payload();
  source.should_run = false;
  source.effective_action = "monitor_quiet_skip";
  source.interaction_contract = {
    schema_version: "loopx_interaction_contract_v0",
    mode: "monitor_quiet_until_material_transition",
    user_channel: { action_required: false, notify: "DONT_NOTIFY" },
    agent_channel: {
      must_attempt: false,
      delivery_allowed: false,
      quiet_noop_allowed: true,
    },
    cli_channel: {
      next_cli_actions: [],
      spend_allowed_now: false,
      spend_after_validation: false,
    },
  };
  source.work_lane_contract = {
    schema_version: "work_lane_contract_v0",
    lane: "continuous_monitor",
    obligation: "quiet_until_material_monitor_transition",
    must_attempt_work: false,
    reason_codes: ["non_runnable_non_monitor_todos_present"],
    non_runnable_non_monitor_count: 2,
  };

  const envelope = buildTurnEnvelope({
    payload: source,
    scheduler_execution_args: "",
  });
  const capsule = envelope.contract_capsule as Record<string, unknown>;

  assert.deepEqual(capsule.work_lane_contract, source.work_lane_contract);
});

test("planning detail stays cold while its action dimension remains signed", () => {
  const source = payload();
  source.planning_horizon = {
    schema_version: "quota_planning_horizon_v0",
    horizon: "near",
    detail_refs: { candidate: "$.candidate" },
  };
  const interaction = source.interaction_contract as Record<string, unknown>;
  const action = interaction.agent_channel as Record<string, unknown>;
  action.primary_action = "advance the near horizon";

  const signature = quotaActionSignatureDocument(source);
  assert.equal(signature.coverage, ACTION_SIGNATURE_COVERAGE_V3);
  const horizon = (signature.action as Record<string, unknown>)
    .planning_horizon as Record<string, unknown>;
  assert.equal(horizon.detail_refs, undefined);
  assert.equal(horizon.detail_refs_ref, "$.detail_ref");
});

test("Goal horizon reuses only identical inline acceptance and keeps its source signed", () => {
  const source = payload();
  const acceptance = {revision: 3, scope: {kind: "all_advancement"}, status: "failed",
    verification: {results: [{criterion_id: "complete", passed: false}]}};
  source.planning_horizon = {schema_version: "quota_planning_horizon_v0", core_goal: {
    objective: "Deliver the whole outcome", acceptance_contract: acceptance}};
  const channel = (source.interaction_contract as JsonObject).agent_channel as JsonObject;
  channel.work_context = {complete: true, sources: [{source: "goal_acceptance", content: {
    goal_acceptance_contract: acceptance}}]};
  const build = () => buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const envelope = build();
  const core = ((envelope.action as JsonObject).planning_horizon as JsonObject).core_goal as JsonObject;
  assert.equal(core.acceptance_contract, undefined);
  assert.equal(core.acceptance_contract_ref, "$.work_context.sources[0].content.goal_acceptance_contract");
  assert.deepEqual((source.planning_horizon as JsonObject).core_goal,
    {objective: "Deliver the whole outcome", acceptance_contract: acceptance}, "compaction must not mutate full quota");
  const signature = turnEnvelopeActionSignatureDocument(envelope);
  const compact = structuredClone(source);
  (compact.planning_horizon as JsonObject).core_goal = {
    objective: "Deliver the whole outcome",
    acceptance_contract_ref: "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract",
  };
  const fromCli = buildTurnEnvelope({payload: compact,
    scheduler_execution_args: ""});
  assert.deepEqual(turnEnvelopeActionSignatureDocument(fromCli), signature);
  const compactChannel = (compact.interaction_contract as JsonObject).agent_channel as JsonObject;
  for (const context of [{}, {sources: []}, {sources: [{source: "goal_acceptance", content: {}}]},
    {sources: [{source: "unrelated", content: {goal_acceptance_contract: acceptance}}]},
    {sources: [{source: "goal_acceptance", content: {status: "unavailable", goal_acceptance_contract: acceptance}}]}]) {
    compactChannel.work_context = context;
    assert.throws(() => buildTurnEnvelope({payload: compact,
      scheduler_execution_args: ""}), /Goal acceptance reference must resolve/);
  }
  const changed = structuredClone(envelope);
  const row = ((changed.work_context as JsonObject).sources as JsonObject[])[0];
  (row.content as JsonObject).goal_acceptance_contract = {...acceptance, status: "accepted"};
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(changed), signature);
  for (const content of [{goal_acceptance_contract: {...acceptance, revision: 4}}, {},
    {goal_acceptance_contract: {...acceptance, scope: {kind: "selected_work"}}}]) {
    channel.work_context = {sources: [{source: "goal_acceptance", content}]};
    const retained = ((build().action as JsonObject).planning_horizon as JsonObject).core_goal as JsonObject;
    assert.deepEqual(retained.acceptance_contract, acceptance);
    assert.equal(retained.acceptance_contract_ref, undefined);
  }
});

test("Goal horizon reuses identical selected work text without dropping other work or its bounds", () => {
  const source = payload();
  const text = "Deliver the complete candidate and check the independent acceptance before settling.";
  source.selected_todo = {...source.selected_todo as JsonObject, text};
  const horizon = {core_goal: {objective: "Finish the whole Goal"},
    work_items: [{todo_id: "todo-1", text}, {todo_id: "todo-2", text: "Run diagnostic validation"}],
    completeness: {complete: false, omitted_candidate_todo_count: 3}};
  source.planning_horizon = horizon;
  const build = () => buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const projected = () => (build().action as JsonObject).planning_horizon as JsonObject;
  assert.deepEqual(projected().work_items, [{todo_id: "todo-1", text_ref: "$.action.selected_todo.text"}, horizon.work_items[1]]);
  assert.deepEqual(projected().completeness, horizon.completeness);
  assert.equal(horizon.work_items[0].text, text, "full quota source must remain intact");
  source.recommended_action = text;
  assert.equal((projected().work_items as JsonObject[])[0].text_ref, "$.action.recommended_action");
  source.selected_todo = {...source.selected_todo as JsonObject, text: "Different work"};
  assert.equal((projected().work_items as JsonObject[])[0].text, text);
  source.planning_horizon = {work_items: horizon.work_items};
  assert.deepEqual(projected().work_items, horizon.work_items, "Goal opt-out keeps the existing transport");
});

test("v0 compaction metric preserves Unicode code-point compatibility", () => {
  const source = payload();
  source.reason = "推进一段 🚀";
  const envelope = buildTurnEnvelope({
    payload: source,

    scheduler_execution_args: "",
  });
  assert.equal(
    (envelope.compaction as Record<string, unknown>).source_json_bytes,
    [...JSON.stringify(source)].length,
  );
});

test("warning accounting converges across decimal-width and ratio boundaries", () => {
  assert.equal(Object.values(TURN_ENVELOPE_SECTION_TARGETS).reduce((a, b) => a + b, 0), 8192);
  for (let size = 6_000; size < 6_300; size += 1) {
    const source = payload();
    source.goal_boundary = { execution_profile: { padding: "界".repeat(size) } };
    const envelope = buildTurnEnvelope({ payload: source, scheduler_execution_args: "" });
    const metric = envelope.compaction as Record<string, any>;
    const bytes = Buffer.byteLength(JSON.stringify(envelope), "utf8");
    assert.equal(metric.envelope_utf8_bytes, bytes);
    assert.equal(metric.envelope_json_bytes, [...JSON.stringify(envelope)].length);
    assert.equal(Object.values(metric.warning.section_bytes as Record<string, number>).reduce((a, b) => a + b, 0), bytes);
    assert.equal(metric.warning.excess_bytes, bytes - 8192);
  }
});

test("signature key ordering preserves Python Unicode code-point compatibility", () => {
  const source = {
    goal_id: "g",
    agent_identity: { agent_id: "a" },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "quiet",
      user_channel: { action_required: false, notify: "DONT_NOTIFY" },
      agent_channel: {
        must_attempt: false,
        delivery_allowed: false,
        quiet_noop_allowed: true,
      },
      cli_channel: {},
    },
    goal_boundary: {
      execution_profile: { "𐀀": "astral", "": "bmp" },
    },
  };
  const envelope = buildTurnEnvelope({
    payload: source,
    scheduler_execution_args: "",
  });
  assert.equal(
    (envelope.action_signature as Record<string, unknown>).source_decision_hash,
    "sha256:c68a197d600a6b89b6d2816a77e2de4c03e0cc6a7ac5821d039d9320ab341795",
  );
});

test("selected Todo text preserves case-sensitive requirements", () => {
  const source = payload();
  source.recommended_action = "STRASSE";
  (source.selected_todo as Record<string, unknown>).text = "Straße";
  const interaction = source.interaction_contract as Record<string, unknown>;
  (interaction.agent_channel as Record<string, unknown>).primary_action = "STRASSE";
  const envelope = buildTurnEnvelope({
    payload: source,

    scheduler_execution_args: "",
  });
  const selectedTodo = (envelope.action as Record<string, unknown>)
    .selected_todo as Record<string, unknown>;
  assert.equal(selectedTodo.text_ref, undefined);
  assert.equal(selectedTodo.text, "Straße");
});

test("selected work retains trailing requirements beyond every display limit", () => {
  const source = payload();
  const work = "Repair the cursor boundary. " + "Keep the existing query semantics. ".repeat(70) +
    "Acceptance: no omitted or duplicate records; add a regression and preserve cancellation.";
  source.recommended_action = work.slice(0, 477) + "...";
  (source.selected_todo as Record<string, unknown>).text = work;
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const selected = (envelope.action as Record<string, unknown>).selected_todo as Record<string, unknown>;
  assert.equal(selected.text, work);
  assert.equal(selected.text_ref, undefined);
  assert.equal((envelope.action_signature as Record<string, unknown>).matches, true);
  const signed = structuredClone(turnEnvelopeActionSignatureDocument(envelope));
  selected.text = work.replace("preserve cancellation", "ignore cancellation");
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), signed);
});

test("selected work aliases only an exact complete recommendation", () => {
  const source = payload();
  const work = "Preserve case-sensitive API names: CursorA and cursora.";
  source.recommended_action = work;
  (source.selected_todo as Record<string, unknown>).text = work;
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const selected = (envelope.action as Record<string, unknown>).selected_todo as Record<string, unknown>;
  assert.equal(selected.text_ref, "action.recommended_action");
  assert.equal(selected.text, undefined);
});

test("selected dependency keeps its original readiness and event proof signed", () => {
  const source = payload();
  const original = source.selected_todo as Record<string, unknown>;
  Object.assign(original, {
    resume_when: "pr_merged:owner/repo#42", resume_ready: true,
    resume_condition: {schema_version: "todo_resume_condition_v0", kind: "pr_merged",
      satisfied: true, matched_pr_ref: "owner/repo#42", matched_event_id: "original-merge",
      matched_event_at: "2026-10-01T00:00:00Z", source: "rollout_event_log"},
  });
  const envelope = buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const selected = (envelope.action as Record<string, unknown>).selected_todo as Record<string, unknown>;
  for (const field of ["resume_when", "resume_ready", "resume_condition"]) {
    assert.deepEqual(selected[field], original[field]);
  }
  const signed = structuredClone(turnEnvelopeActionSignatureDocument(envelope));
  selected.resume_ready = false;
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), signed);
  selected.resume_ready = true;
  (selected.resume_condition as Record<string, unknown>).matched_event_id = "another-event";
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), signed);
  const historical = buildTurnEnvelope({payload: payload(),
    scheduler_execution_args: ""});
  const historicalSelected = (historical.action as Record<string, unknown>).selected_todo as Record<string, unknown>;
  for (const field of ["resume_when", "resume_ready", "resume_condition"]) assert.equal(field in historicalSelected, false);
});

test("signature document fails closed to the canonical signed dimensions", () => {
  const envelope = buildTurnEnvelope({
    payload: payload(),

    scheduler_execution_args: "",
  });
  const first = structuredClone(turnEnvelopeActionSignatureDocument(envelope));
  envelope.detail_ref = { attacker_controlled: true };
  envelope.compaction = { attacker_controlled: true };
  const second = turnEnvelopeActionSignatureDocument(envelope);
  assert.deepEqual(second, first);

  (envelope.action as Record<string, unknown>).primary_action = "different action";
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), first);
});

test("unsupported facade operation is rejected", () => {
  for (const operation of ["leaf_helper", "compaction_memory"]) {
    assert.throws(
      () => evaluateTurnEnvelope({ operation }),
      (error: unknown) =>
        error instanceof EffectRuntimeRequestError &&
        error.message === "turn envelope operation is unsupported",
    );
  }
});

test("transaction boundary rejects malformed prepared facts", () => {
  assert.throws(
    () => buildTurnEnvelope({
      payload: payload(),
      scheduler_execution_args: [],
    }),
    EffectRuntimeRequestError,
  );
  const invalid = payload();
  invalid.open_count = "not-an-integer";
  assert.throws(
    () => buildTurnEnvelope({
      payload: invalid,
      scheduler_execution_args: "",
    }),
    EffectRuntimeRequestError,
  );

  for (const [field, invalidValue] of [
    ["goal_id", { injected: true }],
    ["runtime_root", ["unexpected"]],
  ] as const) {
    const malformed = payload();
    malformed[field] = invalidValue;
    assert.throws(
      () => buildTurnEnvelope({
        payload: malformed,
        scheduler_execution_args: "",
      }),
      EffectRuntimeRequestError,
    );
  }

  const malformedMode = payload();
  (malformedMode.interaction_contract as Record<string, unknown>).mode = {
    injected: true,
  };
  assert.throws(
    () => buildTurnEnvelope({
      payload: malformedMode,
      scheduler_execution_args: "",
    }),
    EffectRuntimeRequestError,
  );
});


test("required reads prefer the agent channel and retain obligation identity", () => {
  const source = payload();
  const read = {
    kind: "agent_preferences", command: "loopx inspect --fresh",
    source: "turn_start_capability_hook", ordering: "before_work",
    hook_id: "semantic_preference.agent_context", capability_id: "semantic-preference",
  };
  const agent = (source.interaction_contract as JsonObject).agent_channel as JsonObject;
  agent.required_reads = [read];
  (source.interaction_contract as JsonObject).required_reads = [{command: "old root read"}];
  source.required_reads = [{command: "old payload read"}];
  const render = () => buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  const result = render();
  assert.deepEqual(result.required_reads, [read]);
  const tampered = structuredClone(result);
  ((tampered.required_reads as JsonObject[])[0]).ordering = "after_work";
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(tampered),
    quotaActionSignatureDocument(source));
  agent.required_reads = [];
  assert.deepEqual(render().required_reads, []);
  delete agent.required_reads;
  assert.deepEqual(render().required_reads, [{command: "old root read"}]);
  delete (source.interaction_contract as JsonObject).required_reads;
  assert.deepEqual(render().required_reads, [{command: "old payload read"}]);
});

test("all required reads survive compaction and later reads affect the signature", () => {
  const source = payload();
  // The sixth read used to disappear; long quoted routes were also rewritten.
  const reads = Array.from({length: 12}, (_, index) => ({
    kind: index === 5 ? "agent_preferences" : `fixture_${index}`,
    command: `loopx --registry '/${"workspace  dir/".repeat(45)}registry.json' inspect --item ${index}`,
    source: "turn_start_capability_hook", reason: "Read before work",
    ...(index === 11 ? {prompt_budget_bytes: 1_536} : {}),
  }));
  (source.interaction_contract as JsonObject).required_reads = reads;
  const render = () => buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  const result = render();
  assert.deepEqual((result.required_reads as JsonObject[]).map(x => x.command), reads.map(x => x.command));
  assert.equal((result.compaction as JsonObject).budget_bytes, 8_192 + 1_536);
  assert.equal((result.compaction as JsonObject).within_budget, false);
  assert.equal((result.action_signature as JsonObject).matches, true);
  const tampered = structuredClone(result);
  (tampered.required_reads as JsonObject[]).pop();
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(tampered), quotaActionSignatureDocument(source));
  reads[5].command += " --fresh";
  assert.notEqual((render().action_signature as JsonObject).source_hash, (result.action_signature as JsonObject).source_hash);
});

test("required read ordering and hook identity survive legacy carriers without private diagnostics", () => {
  const source = payload();
  const read = {command: "loopx context read", ordering: "before_work",
    hook_id: "fixture.context", capability_id: "fixture",
    private_detail: "provider payload is not an execution fact"};
  source.required_reads = [read];
  const result = buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  assert.deepEqual(result.required_reads, [{command: read.command, ordering: read.ordering,
    hook_id: read.hook_id, capability_id: read.capability_id}]);
  assert.deepEqual(quotaActionSignatureDocument(source),
    turnEnvelopeActionSignatureDocument(result));
});


test("unavailable hook context is signed without suppressing independent work", () => {
  const source = payload();
  const render = () => buildTurnEnvelope({payload: source,
     scheduler_execution_args: ""});
  const baseline = render();
  source.turn_start_capability_hook_dispatch = {results: [], failures: []};
  assert.deepEqual(turnEnvelopeActionSignatureDocument(render()), turnEnvelopeActionSignatureDocument(baseline));
  for (const [status, field] of [["unavailable", "results"], ["partial", "results"], ["failed", "failures"]]) {
    const row = {hook_id: "fixture.context", capability_id: "fixture", status, error_code: "provider_failed", private_detail: "must not leak"};
    source.turn_start_capability_hook_dispatch = {[field]: [row]};
    const result = render();
    const missing = (result.contract_capsule as JsonObject).unavailable_context as JsonObject;
    assert.deepEqual(missing, {affected_hooks: [{hook_id: "fixture.context", capability_id: "fixture", status, error_code: "provider_failed"}],
      cache_policy: "invalidate_affected_hook_context", dependent_action_policy: "hold_until_fresh_context",
      independent_work_policy: "preserve_existing_authority"});
    for (const key of ["action", "boundary", "execution_policy", "writeback"]) assert.deepEqual(result[key], baseline[key]);
    assert.equal(JSON.stringify(result).includes("must not leak"), false);
    assert.equal((result.action_signature as JsonObject).matches, true);
    assert.notEqual((result.action_signature as JsonObject).source_hash, (baseline.action_signature as JsonObject).source_hash);
    missing.cache_policy = "reuse_cached_context";
    assert.notDeepEqual(turnEnvelopeActionSignatureDocument(result), quotaActionSignatureDocument(source));
  }
});


test("captured details reuse one observation without changing action or default projection", () => {
  const source = payload();
  source.heartbeat_receipt = { turn_instance_id: "turn-observed" };
  const request = { payload: source,  scheduler_execution_args: "" };
  const before = JSON.stringify(source);
  const original = buildTurnEnvelope(request);
  const captured = buildTurnEnvelope({ ...request, captured_decision_path: "/tmp/capture/decision.json" });
  assert.deepEqual(captured.action_signature, original.action_signature);
  assert.deepEqual(captured.writeback, original.writeback);
  assert.deepEqual(captured.action, original.action);
  const detail = captured.detail_ref as JsonObject;
  assert.equal(detail.full_decision, "cat -- /tmp/capture/decision.json");
  assert.equal((detail.captured_decision as JsonObject).turn_instance_id, "turn-observed");
  assert.match(String((detail.captured_decision as JsonObject).instruction), /no fresh authority/);
  assert.equal(detail.todo_detail, (original.detail_ref as JsonObject).todo_detail);
  assert.equal(JSON.stringify(source), before);
  assert.deepEqual(buildTurnEnvelope({ ...request, captured_decision_path: undefined }), original);
  assert.equal((original.detail_ref as JsonObject).captured_decision, undefined);
  for (const invalid of [null, false, 4, {}, [], "", " ", "\0bad"]) {
    assert.throws(() => buildTurnEnvelope({ ...request, captured_decision_path: invalid }), EffectRuntimeRequestError);
  }
});


test("envelope consumes the canonical channel read list and signs every source route", () => {
  const source = payload();
  source.registry = "/tmp/selected work/registry.json";
  source.runtime_root = "/tmp/selected work/runtime";
  (source.selected_todo as JsonObject).todo_id = "todo_exact_work";
  const interaction = source.interaction_contract as JsonObject;
  const sharedReads = [
    {command: "cat -- '/tmp/selected work/state.md'", source: "goal_state"},
    {command: "loopx --registry '/tmp/selected work/registry.json' --runtime-root '/tmp/selected work/runtime' --format json todo list --goal-id goal-turn-envelope --todo-id todo_exact_work", source: "selected_todo"},
  ];
  (interaction.agent_channel as JsonObject).required_reads = sharedReads;
  interaction.required_reads = [{command: "obsolete-fallback", source: "existing"}];
  source.required_reads = [{command: "payload-fallback", source: "existing"}];
  const build = () => buildTurnEnvelope({payload: source,
    scheduler_execution_args: ""});
  const envelope = build();
  const reads = envelope.required_reads as JsonObject[];
  assert.deepEqual(reads, sharedReads);
  const read = reads.find(item => item.source === "selected_todo")!;
  assert.equal(read.command, "loopx --registry '/tmp/selected work/registry.json' --runtime-root '/tmp/selected work/runtime' --format json todo list --goal-id goal-turn-envelope --todo-id todo_exact_work");
  assert.deepEqual(quotaActionSignatureDocument(source), turnEnvelopeActionSignatureDocument(envelope));
  const signed = structuredClone(turnEnvelopeActionSignatureDocument(envelope));
  read.command = String(read.command).replace("todo_exact_work", "todo_wrong_work");
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(envelope), signed);

  const goalTampered = structuredClone(envelope);
  (goalTampered.required_reads as JsonObject[])[0].command = "cat -- /tmp/wrong-goal.md";
  assert.notDeepEqual(turnEnvelopeActionSignatureDocument(goalTampered), signed);
  // Even an explicit empty canonical list takes precedence over historical fallbacks.
  (interaction.agent_channel as JsonObject).required_reads = [];
  assert.deepEqual(build().required_reads, []);
  delete (interaction.agent_channel as JsonObject).required_reads;
  assert.deepEqual(build().required_reads, interaction.required_reads);
  delete interaction.required_reads;
  assert.deepEqual(build().required_reads, source.required_reads);
});

test("envelope never independently invents requirement reads from work or admission", () => {
  for (const change of [
    (source: JsonObject) => {source.should_run = false;},
    (source: JsonObject) => {source.selected_todo = null;},
    (source: JsonObject) => {((source.interaction_contract as JsonObject).agent_channel as JsonObject).delivery_allowed = false;},
    (source: JsonObject) => {((source.interaction_contract as JsonObject).cli_channel as JsonObject).selection_required = true;},
    (source: JsonObject) => {source.replan_action_packet = {settlement_only: true};},
  ]) {
    const source = payload();
    change(source);
    const envelope = buildTurnEnvelope({payload: source,
      scheduler_execution_args: ""});
    assert.deepEqual(envelope.required_reads, []);
  }
});


test("native Turn capture binds the original observation without inventing admission", () => {
  const decision = payload();
  const envelope = buildTurnEnvelope({payload: decision,
    scheduler_execution_args: ""});
  const request = {operation: "bind_capture", payload: decision, envelope,
    turn_instance_id: "native-turn", turn_key: "sha256:" + "a".repeat(64),
    captured_decision_path: "/tmp/native-turn/decision.json"};
  const bound = evaluateTurnEnvelope(request);
  assert.deepEqual(bound.action_signature, envelope.action_signature);
  const capture = (bound.detail_ref as JsonObject).captured_decision as JsonObject;
  assert.equal(capture.turn_instance_id, "native-turn");
  assert.equal(capture.turn_key, request.turn_key);
  assert.equal(decision.heartbeat_receipt, undefined);
  assert.equal((bound.detail_ref as JsonObject).full_decision, "cat -- /tmp/native-turn/decision.json");
  assert.deepEqual(evaluateTurnEnvelope({...request, envelope: bound}), bound);
  for (const turn_key of ["a".repeat(64), "sha256:" + "A".repeat(64),
      "sha256:" + "a".repeat(63), "sha256:" + "a".repeat(65), "sha256:" + "g".repeat(64)]) {
    assert.throws(() => evaluateTurnEnvelope({...request, turn_key}),
      /Turn decision capture does not match the original observation/);
  }
  for (const change of [{reason: "new source"}, {goal_id: "other"},
    {agent_identity: {agent_id: "other"}}, {ok: false}]) {
    assert.throws(() => evaluateTurnEnvelope({...request, payload: {...decision, ...change}}),
      EffectRuntimeRequestError);
  }
  for (const change of [{turn_instance_id: "other-turn"}, {turn_key: "sha256:" + "b".repeat(64)},
    {captured_decision_path: "/tmp/other.json"}]) {
    assert.throws(() => evaluateTurnEnvelope({...request, envelope: bound, ...change}),
      EffectRuntimeRequestError);
  }
});


test("consumer version gate rejects explicit future/null declarations without rewriting v0", () => {
  const envelope = buildTurnEnvelope({payload: payload(), scheduler_execution_args: ""});
  const before = structuredClone(envelope);
  assertTurnEnvelopeConsumerVersion(envelope);
  for (const field of ["envelope", "signature", "coverage"]) {
    for (const unsupported of [null, "future-required-semantics", "", 1]) {
      const changed = structuredClone(envelope);
      const carrier = field === "envelope" ? changed : changed.action_signature as JsonObject;
      carrier[field === "coverage" ? "coverage" : "schema_version"] = unsupported;
      assert.throws(() => assertTurnEnvelopeConsumerVersion(changed), /unsupported TurnEnvelope/);
    }
  }
  // Preserve the existing v0 planning transport; this gate neither upgrades
  // historical objects nor substitutes for the caller's digest verification.
  const legacy = structuredClone(envelope);
  delete (legacy.action_signature as JsonObject).schema_version;
  delete (legacy.action_signature as JsonObject).coverage;
  assertTurnEnvelopeConsumerVersion(legacy);
  assert.deepEqual(envelope, before);
});


test("registered route coverage and historical actions share the runtime classifier", () => {
  const historical = ["autonomous_replan", "successor_replan_required"];
  assert.deepEqual(new Set(Object.keys(TURN_ACTION_ROUTES)),
    new Set([...EFFECTIVE_ACTIONS, ...AGENT_SCOPE_FRONTIER_ACTIONS, ...historical]));
  for (const [name, route] of Object.entries(TURN_ACTION_ROUTES)) {
    const envelope = {schema_version: "loopx_turn_envelope_v0", should_run: true,
      effective_action: name, goal_id: "g", agent_id: "a",
      action_signature: {matches: true, source_hash: "same", envelope_hash: "same"},
      action: {must_attempt: true, delivery_allowed: true, selected_todo: {todo_id: "t"},
        capability_intent: {schema_version: "pending_capability_intent_projection_v0",
          goal_id: "g", agent_id: "a", command: "work"}}};
    assert.equal(turnEnvelopeRoute(envelope), route, name);
  }
  for (const name of ["future_repair", "constructor", "toString", "__proto__"]) {
    assert.equal(turnEnvelopeRoute({should_run: true, effective_action: name,
      action_signature: {matches: true, source_hash: "same", envelope_hash: "same"},
      action: {must_attempt: true, delivery_allowed: true}}), "ready_for_host");
  }
});

test("complete driver projection ignores historical scalar decoding hints", () => {
  const contract = evaluateTurnEnvelope({operation: "compose_complete", payload: payload(), scheduler_execution_args: ""});
  const envelope = buildTurnEnvelope({payload: contract, scheduler_execution_args: ""});
  const normal = evaluateTurnEnvelope({operation: "driver_lineage", payload: contract, envelope});
  const forged = evaluateTurnEnvelope({operation: "driver_lineage", payload: contract, envelope,
    historical_route_text: {source_hash: "", envelope_hash: "different", effective_action: "autonomous_replan"}});
  assert.equal(normal.route, "ready_for_host");
  assert.deepEqual(forged, normal);
});

test("complete execution reads one original selection, task commitment and effect conditions", () => {
  const source = payload();
  const selected = source.selected_todo as JsonObject;
  selected.text = "Full task declaration. ".repeat(40) + "Retain the final requirement.\n";
  selected.future_constraint = {unknown: null, allowed: false};
  const interaction = source.interaction_contract as JsonObject;
  (interaction.agent_channel as JsonObject).work_context = {
    complete: true, selected_todo_ref: "selected_todo", selected_todo_text_verified: true};
  (interaction.cli_channel as JsonObject).delivery_workspace_causality = {
    requirement: "required", future: {empty: [], approved: false}};
  const proof = {idempotency_key: "managed-fixture-lease", expected_version: 7};
  source.execution_preparation = {schema_version: "execution_preparation_v0", state: "ready",
    delivery_allowed: true, handoff_mode: "hard_lease", goal_id: source.goal_id, agent_id: source.agent_id,
    todo_id: selected.todo_id, lease_proof: proof, lease_epoch: 3};
  const contract = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const envelope = buildTurnEnvelope({payload: contract, scheduler_execution_args: ""});
  const before = structuredClone({contract, envelope});
  const result = evaluateTurnEnvelope({operation: "execution_context", payload: contract, envelope});
  assert.equal((result.selected_todo as JsonObject).todo_id, selected.todo_id);
  assert.equal((result.selected_todo as JsonObject).task_repository, selected.task_repository);
  assert.equal((result.selected_todo as JsonObject).text, selected.text);
  assert.equal(result.sha256, createHash("sha256").update(String(selected.text), "utf8").digest("hex"));
  assert.equal(result.effective_action, "normal_run");
  assert.deepEqual(result.task_lease_proof, proof);
  assert.equal(result.task_lease_epoch, 3);
  assert.deepEqual((result.writeback as JsonObject).delivery_workspace_causality,
    (interaction.cli_channel as JsonObject).delivery_workspace_causality);
  assert.equal(result.replan_guard_scoped, true);
  assert.equal(result.replan_action_packet, null);
  assert.deepEqual({contract, envelope}, before);
  for (const payload of [null, {...contract, reason: "different source"}, {...contract, schema_version: "future"}]) {
    assert.throws(() => evaluateTurnEnvelope({operation: "execution_context", payload, envelope}));
  }
  assert.throws(() => evaluateTurnEnvelope({operation: "execution_context", payload: contract,
    envelope: {...envelope, writeback: {spend_allowed_now: true}}}), /captured executor source/);
  for (const todoId of [42, true]) {
    const malformed = structuredClone(source);
    (malformed.selected_todo as JsonObject).todo_id = todoId;
    const invalid = evaluateTurnEnvelope({operation: "compose_complete", payload: malformed, scheduler_execution_args: ""});
    const adapter = buildTurnEnvelope({payload: invalid, scheduler_execution_args: ""});
    assert.throws(() => evaluateTurnEnvelope({operation: "execution_context", payload: invalid,
      envelope: adapter}), /selected Todo/);
  }
});

test("complete execution keeps the adaptive primary and unbound selection distinct", () => {
  for (const adaptive of [true, false]) {
    const source = payload();
    source.selected_todo = adaptive ? {todo_id: "child", text: "Child work"}
      : {future_evidence: {unknown: null}};
    if (adaptive) source.task_orchestration_contract = {
      schema_version: "task_orchestration_contract_v2", mode: "adaptive", primary_todo_id: "  primary  "};
    const contract = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
    const envelope = buildTurnEnvelope({payload: contract, scheduler_execution_args: ""});
    const result = evaluateTurnEnvelope({operation: "execution_context", payload: contract, envelope});
    assert.deepEqual(result.selected_todo, adaptive
      ? {todo_id: "primary", source: "task_orchestration_contract.primary_todo_id"} : {});
    assert.equal(result.sha256, null);
  }
});

test("attachCompleteTurnContext preserves tokenless identity and avoids rounding additions on source_edits", () => {
  const source = payload();
  const complete = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: source,
    scheduler_execution_args: "",
  });
  const tokenlessAttached = evaluateTurnEnvelope({
    operation: "attach_complete_turn_context",
    payload: complete,
    context_additions: {reward_memory_recall: {status: "empty", guidance: []}},
  });
  assert.deepEqual(
    evaluateTurnEnvelope({operation: "complete_consumer", payload: tokenlessAttached}),
    {ok: true},
  );
  const editResult = evaluateTurnEnvelope({
    operation: "attach_complete_turn_context",
    payload: complete,
    context_additions: {post_attach_recall: {val: 1, big: 2 ** 80}},
    context_addition_tokens: [
      [["post_attach_recall", "val"], "1.0"],
      [["post_attach_recall", "big"], "1208925819614629174706176"],
    ],
    source_edits: true,
  });
  const changes = editResult.changes as {path: (string | number)[]}[];
  assert.ok(changes.length > 0);
  assert.ok(changes.every(change => change.path[0] === "contract_binding"));
  assert.throws(
    () => evaluateTurnEnvelope({
      operation: "attach_complete_turn_context",
      payload: complete,
      context_additions: {contract_binding: {}},
    }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () => evaluateTurnEnvelope({
      operation: "attach_complete_turn_context",
      payload: complete,
      context_additions: {goal_id: "overwrite"},
    }),
    EffectRuntimeRequestError,
  );
});

test("selectedWorkLaunchBasis detects required_write_scopes changes from work_context.sources without selected_todo exposure", () => {
  const withScopes = (scopes: string[]) => {
    const source = payload();
    const interaction = source.interaction_contract as JsonObject;
    const agent = interaction.agent_channel as JsonObject;
    agent.work_context = {
      complete: true,
      selected_todo_ref: "selected_todo",
      instruction: "Read full task requirements.",
      selected_todo_text_verified: true,
      sources: [
        {
          source: "selected_todo",
          content: {
            todo: {
              required_write_scopes: scopes,
            },
          },
        },
      ],
    };
    const contract = evaluateTurnEnvelope({
      operation: "compose_complete",
      payload: source,
      scheduler_execution_args: "",
    });
    return evaluateTurnEnvelope({
      operation: "planning_facts",
      payload: contract,
      include_selected_work_basis: true,
    }).selected_work_basis;
  };
  const emptyBasis = withScopes([]);
  const docsBasis = withScopes(["docs/evidence/**"]);
  const srcBasis = withScopes(["src/**"]);
  assert.equal(typeof emptyBasis, "string");
  assert.notEqual(emptyBasis, docsBasis);
  assert.notEqual(docsBasis, srcBasis);
  assert.equal(withScopes(["docs/evidence/**"]), docsBasis);
});

function applyTestChanges(source: JsonObject, changes: unknown): JsonObject {
  const out = structuredClone(source);
  for (const raw of Array.isArray(changes) ? changes : []) {
    const entry = raw as {path: (string | number)[]; op: string; value?: unknown; from?: (string | number)[]};
    let cursor: Record<string | number, unknown> = out;
    for (let i = 0; i < entry.path.length - 1; i++) {
      const key = entry.path[i]!;
      if (cursor[key] === undefined) {
        cursor[key] = typeof entry.path[i + 1] === "number" ? [] : {};
      }
      cursor = cursor[key] as Record<string | number, unknown>;
    }
    const leaf = entry.path[entry.path.length - 1]!;
    if ((entry as {remove?: boolean}).remove === true || entry.op === "delete") delete cursor[leaf];
    else cursor[leaf] = structuredClone(entry.from ? entry.from.reduce<unknown>((value, key) =>
      (value as Record<string | number, unknown>)[key], source) : entry.value);
  }
  return out;
}

function richOutcomeRequirements() {
  return {
    schema_version: "loopx_goal_outcomes_v0",
    revision: 7,
    current_lifetime: true,
    outcomes: Array.from({length: 10}, (_, idx) => ({
      id: `out-${idx}`,
      owner_agent_id: "a1",
      objective: `Verify outcome ${idx} end-to-end across control-plane and worker hosts without duplicating context.`,
      revision: 3,
      todo_ids: [`t-${idx}`],
      sources: [{ref: `docs/evidence-${idx}.md`, summary: `Authoritative evidence summary for outcome ${idx} ` + "x".repeat(900)}],
      requirements: [{
        id: `req-${idx}`,
        description: `Independent postcondition check ${idx} with full verification detail ` + "y".repeat(260),
        status: "unverified",
        planning_satisfied: false,
      }],
      basis_digest: "sha256:" + String(idx).repeat(64),
      work: "complete",
    })),
  };
}

test("C1 compose_complete deduplicates outcome_requirements across differing goal_objective carriers and preserves progressive/model/envelope parity", () => {
  const source = payload();
  const requirements = richOutcomeRequirements();
  const interaction = source.interaction_contract as JsonObject;
  const agent = interaction.agent_channel as JsonObject;
  agent.work_context = {
    complete: true,
    selected_todo_ref: "selected_todo",
    instruction: "Read full task requirements.",
    selected_todo_text_verified: true,
    sources: [{
      source: "goal_acceptance",
      content: {
        ok: true,
        status: "loaded",
        goal_acceptance_contract: {
          checks: ["pytest"],
          goal_objective: {schema_version: "goal_objective_revision_v0", objective: "Deliver X", agent_adoption: {adopted: true}},
          outcome_requirements: structuredClone(requirements),
        },
      },
    }],
  };
  source.planning_horizon = {
    ...(source.planning_horizon as JsonObject ?? {}),
    core_goal: {
      goal_id: "g1",
      objective: "Deliver X",
      acceptance_contract: {
        checks: ["pytest"],
        goal_objective: {schema_version: "goal_objective_revision_v0", objective: "Deliver X", adoptions: []},
        outcome_requirements: structuredClone(requirements),
      },
    },
  };
  source.agent_todo_summary = {
    schema_version: "todo_summary_v0",
    open_count: 1,
    all_open_count: 1,
    open: [],
    goal_acceptance_contract: {
      checks: ["pytest"],
      goal_objective: {schema_version: "goal_objective_revision_v0", objective: "Deliver X", agent_adoption: {adopted: false}},
      outcome_requirements: structuredClone(requirements),
    },
  };

  const composed = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const composedWc = ((composed.interaction_contract as JsonObject).agent_channel as JsonObject).work_context as JsonObject;
  const composedWcContract = ((composedWc.sources as JsonObject[])[0]!.content as JsonObject).goal_acceptance_contract as JsonObject;
  const composedHorizonContract = ((composed.planning_horizon as JsonObject).core_goal as JsonObject).acceptance_contract as JsonObject;
  const composedSummaryContract = (composed.agent_todo_summary as JsonObject).goal_acceptance_contract as JsonObject;

  const expectedRef = "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract.outcome_requirements";
  assert.deepEqual(composedWcContract.outcome_requirements, requirements);
  assert.equal(composedHorizonContract.outcome_requirements_ref, expectedRef);
  assert.equal("outcome_requirements" in composedHorizonContract, false);
  assert.deepEqual((composedHorizonContract.goal_objective as JsonObject).adoptions, []);
  assert.equal(composedSummaryContract.outcome_requirements_ref, expectedRef);
  assert.equal("outcome_requirements" in composedSummaryContract, false);
  assert.deepEqual((composedSummaryContract.goal_objective as JsonObject).agent_adoption, {adopted: false});

  assert.deepEqual(evaluateTurnEnvelope({operation: "complete_consumer", payload: composed}), {ok: true});

  // Envelope relocates outcome_requirements_ref onto $.work_context.sources[0]... when work_context keeps inline sources.
  const envelope = evaluateTurnEnvelope({operation: "build", payload: composed, scheduler_execution_args: ""});
  assert.equal((envelope.action_signature as JsonObject).matches, true);
  const envAcceptance = (((envelope.action as JsonObject).planning_horizon as JsonObject).core_goal as JsonObject).acceptance_contract as JsonObject;
  assert.equal(envAcceptance.outcome_requirements_ref, "$.work_context.sources[0].content.goal_acceptance_contract.outcome_requirements");
  assert.equal("outcome_requirements" in envAcceptance, false);

  const modelView = evaluateTurnEnvelope({
    operation: "host_context",
    payload: composed,
    complete_host_request: {
      schema_version: "loopx_turn_host_request_v1",
      turn_key: "sha256:" + "a".repeat(64),
      source_decision_hash: (envelope.action_signature as JsonObject).source_decision_hash,
    },
    include_model_context: true,
  });
  assert.equal(modelView.model_context_schema_version, "loopx_turn_model_context_v0");
  const taskContext = applyTestChanges(composed, (modelView.model_context_changes as JsonObject).changes);
  assert.equal((((taskContext.agent_todo_summary as JsonObject).goal_acceptance_contract as JsonObject).outcome_requirements_ref), expectedRef);

  // When donor is a carrier omitted from envelope work_context (e.g. deferred replan / CLI owner), build inlines safely instead of leaving a dangling ref.
  const nonWcSource = structuredClone(source);
  (((((nonWcSource.interaction_contract as JsonObject).agent_channel as JsonObject).work_context as JsonObject).sources as JsonObject[])[0]!.content as JsonObject).status = "deferred";
  delete (((((nonWcSource.interaction_contract as JsonObject).agent_channel as JsonObject).work_context as JsonObject).sources as JsonObject[])[0]!.content as JsonObject).goal_acceptance_contract;
  const nonWcComposed = evaluateTurnEnvelope({operation: "compose_complete", payload: nonWcSource, scheduler_execution_args: ""});
  const nonWcSummary = (nonWcComposed.agent_todo_summary as JsonObject).goal_acceptance_contract as JsonObject;
  assert.equal(nonWcSummary.outcome_requirements_ref, "$.planning_horizon.core_goal.acceptance_contract.outcome_requirements");
  const nonWcEnvelope = evaluateTurnEnvelope({operation: "build", payload: nonWcComposed, scheduler_execution_args: ""});
  assert.equal((nonWcEnvelope.action_signature as JsonObject).matches, true);

  // Progressive context delivery: halved unread outcome pointers & lossless Turn-2 delta recovery.
  const progReq1: JsonObject = {
    operation: "context_delivery",
    surface: "complete_turn",
    context: composed,
    capture_id: "c1".repeat(32),
    scope: {goal_id: "g1", agent_id: "a1", session_id: "s1", context_epoch: "ep-1"},
    recovery: {path: "/tmp/c1/decision.json", sha256: "b".repeat(64)},
    native_projection: {
      path: "/tmp/c1/decision.json",
      sha256: "b".repeat(64),
      command_template: "loopx quota context-read --select <pointer>",
      progressive_enabled: true,
      initial_read_output_bytes: 24000,
    },
    include_initial_read_plan: true,
  };
  const turn1 = applyTestChanges(progReq1, evaluateTurnEnvelope(progReq1).changes);
  const unreadPointers = (((turn1.context as JsonObject).context_details as JsonObject).unread_context_index as JsonObject).pointers as string[];
  assert.ok(unreadPointers.some((p) => p.includes("/work_context/sources/0/")));
  assert.equal(unreadPointers.some((p) => p.startsWith("/planning_horizon/") || p.startsWith("/agent_todo_summary/")), false);

  const turn1Delivery = turn1.delivery as JsonObject;
  const editedRaw = structuredClone(source);
  editedRaw.reason = "Next C1 iteration after reading first result";
  const editedComposed = evaluateTurnEnvelope({operation: "compose_complete", payload: editedRaw, scheduler_execution_args: ""});
  const progReq2Base: JsonObject = {
    operation: "context_delivery",
    surface: "complete_turn",
    context: editedComposed,
    capture_id: "c2".repeat(32),
    scope: {goal_id: "g1", agent_id: "a1", session_id: "s1", context_epoch: "ep-1"},
    recovery: {path: "/tmp/c2/decision.json", sha256: "d".repeat(64)},
    native_projection: {
      path: "/tmp/c2/decision.json",
      sha256: "d".repeat(64),
      command_template: "loopx quota context-read --select <pointer>",
      progressive_enabled: true,
      initial_read_output_bytes: 24000,
    },
    include_initial_read_plan: true,
  };
  const turn2Full = applyTestChanges(progReq2Base, evaluateTurnEnvelope(progReq2Base).changes);
  const turn2FullDelivery = turn2Full.delivery as JsonObject;
  const progReq2Delta: JsonObject = {
    ...progReq2Base,
    baseline: turn1Delivery,
    continuity: {basis: "captured_file", capture_bytes_verified: true, target: turn1Delivery.target},
  };
  const turn2Delta = applyTestChanges(progReq2Delta, evaluateTurnEnvelope(progReq2Delta).changes);
  const turn2DeltaDelivery = turn2Delta.delivery as JsonObject;
  assert.equal(turn2DeltaDelivery.mode, "delta");
  const restored = evaluateTurnEnvelope({
    operation: "context_recovery",
    delivery: turn2DeltaDelivery,
    baseline: turn1Delivery,
    current: turn2FullDelivery,
  });
  assert.deepEqual(restored.context, turn2Full.context);
});

test("C1 replanGoalContext and replanCliView resolve outcome_requirements_ref with intact distinct goal_objective", () => {
  const source = payload();
  const requirements = richOutcomeRequirements();
  const interaction = source.interaction_contract as JsonObject;
  const agent = interaction.agent_channel as JsonObject;
  source.effective_action = "autonomous_replan_required";
  const inapplicableSources = [
    {source: "turn_start_capability_hook", hook_id: "other.turn_context", content: {
      goal_acceptance_contract: {outcome_requirements_ref: "capability-local-ref"},
    }},
    {source: "goal_acceptance", content: {status: "unavailable",
      goal_acceptance_contract: {outcome_requirements_ref: "unavailable-source-ref"},
    }},
  ];
  agent.work_context = {
    complete: true,
    selected_todo_ref: "selected_todo",
    instruction: "Read replan acceptance context.",
    sources: [{
      source: "goal_acceptance",
      reason: "Full goal acceptance.",
      content: {
        ok: true,
        status: "loaded",
        goal_acceptance_contract: {
          checks: ["pytest"],
          goal_objective: {schema_version: "goal_objective_revision_v0", objective: "Deliver Y", agent_adoption: {adopted: true}},
          outcome_requirements: structuredClone(requirements),
        },
      },
    }, ...inapplicableSources],
  };
  source.replan_read_path = "/tmp/replan/decision.json";
  source.replan_read_argv = ["loopx"];
  source.replan_action_packet = {
    schema_version: "replan_action_packet_v0",
    decision: "replan_required",
    obligation_id: "ob-1",
    writeback_contract: {
      schema_version: "replan_writeback_contract_v0",
      rule: "Write one successor outcome",
      successor_command: "loopx todos add --goal-id g1 --text next",
    },
  };
  source.autonomous_replan_obligation = {
    schema_version: "autonomous_replan_obligation_v0",
    obligation_id: "ob-1",
    required: true,
    stop_condition: "Resolve gap",
    replan_context: {
      schema_version: "replan_context_v0",
      obligation_id: "ob-1",
      context_id: "ctx-1",
      core_goal: {
        goal_id: "g1",
        objective: "Deliver Y",
        acceptance_contract: {
          checks: ["pytest"],
          goal_objective: {schema_version: "goal_objective_revision_v0", objective: "Deliver Y", adoptions: []},
          outcome_requirements: structuredClone(requirements),
        },
      },
    },
  };

  const composed = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const replanAcceptance = (((composed.autonomous_replan_obligation as JsonObject).replan_context as JsonObject).core_goal as JsonObject).acceptance_contract as JsonObject;
  assert.equal(
    replanAcceptance.outcome_requirements_ref,
    "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract.outcome_requirements",
  );
  assert.equal("outcome_requirements" in replanAcceptance, false);

  const envelope = evaluateTurnEnvelope({operation: "build", payload: composed, scheduler_execution_args: ""});
  assert.equal((envelope.action_signature as JsonObject).matches, true);
  const envContext = envelope.work_context as JsonObject;
  assert.deepEqual((envContext.sources as unknown[]).slice(1), inapplicableSources);
  const envCoreGoal = (envelope.action as JsonObject).core_goal as JsonObject;
  const envCoreAcceptance = envCoreGoal.acceptance_contract as JsonObject;
  assert.equal("outcome_requirements_ref" in envCoreAcceptance, false);
  assert.deepEqual((envCoreAcceptance.goal_objective as JsonObject).adoptions, []);
  const envOutcomeIndex = envCoreGoal.outcome_requirements_index as JsonObject;
  assert.equal(envOutcomeIndex.schema_version, "loopx_goal_outcomes_v0");
  assert.equal(envOutcomeIndex.revision, 7);
  assert.equal((envOutcomeIndex.outcome_refs as string[]).length, 10);

  const cliView = applyTestChanges(
    composed,
    evaluateTurnEnvelope({operation: "replan_cli_view", payload: composed, source_edits: true}).changes,
  );
  const cliContext = ((cliView.interaction_contract as JsonObject).agent_channel as JsonObject).work_context as JsonObject;
  assert.deepEqual((cliContext.sources as unknown[]).slice(1), inapplicableSources);
  const cliObligation = cliView.autonomous_replan_obligation as JsonObject;
  assert.equal("replan_context" in cliObligation, false);
  assert.equal(typeof cliObligation.context_read, "string");
  assert.equal(typeof (cliView.replan_action_packet as JsonObject).review, "string");
});

test("C1 compose_complete keeps the original fallback mirror in the saved source", () => {
  const base = payload();
  const fallback = {
    schema_version: "blocked_priority_fallback_v0",
    kind: "blocked_priority_fallback",
    notify_user: false,
    reason: "Queue contains blocked priority dependency details " + "z".repeat(120),
    blocked_items: [{todo_id: "t-blocked", reason: "waiting on prerequisite"}],
  };
  base.blocked_priority_fallback = structuredClone(fallback);
  base.heartbeat_recommendation = {
    recommended_mode: "run_first_read_only_map",
    notify: "DONT_NOTIFY",
    spend_policy: "spend_after_validation",
    blocked_priority_fallback: structuredClone(fallback),
  };

  const composed = evaluateTurnEnvelope({operation: "compose_complete", payload: base, scheduler_execution_args: ""});
  const hr = composed.heartbeat_recommendation as JsonObject;
  assert.deepEqual(hr.blocked_priority_fallback, fallback);
  assert.deepEqual(composed.blocked_priority_fallback, fallback);
  assert.equal("blocked_priority_fallback_ref" in hr, false);
  assert.deepEqual(evaluateTurnEnvelope({operation: "complete_consumer", payload: composed}), {ok: true});
});

test("C1 rejects dangling, chained, unsupported and conflicting outcome requirements references", () => {
  const reqs = richOutcomeRequirements();
  const danglingReqs = payload();
  danglingReqs.planning_horizon = {
    core_goal: {
      goal_id: "g1",
      acceptance_contract: {
        checks: ["pytest"],
        outcome_requirements_ref: "$.agent_todo_summary.goal_acceptance_contract.outcome_requirements",
      },
    },
  };
  danglingReqs.agent_todo_summary = {
    schema_version: "todo_summary_v0",
    open_count: 1,
    all_open_count: 1,
    open: [],
    goal_acceptance_contract: {checks: ["pytest"]},
  };
  assert.throws(() => evaluateTurnEnvelope({operation: "compose_complete", payload: danglingReqs, scheduler_execution_args: ""}), EffectRuntimeRequestError);

  const chainedReqs = structuredClone(danglingReqs);
  (chainedReqs.agent_todo_summary as JsonObject).goal_acceptance_contract = {
    checks: ["pytest"],
    outcome_requirements_ref: "$.planning_horizon.core_goal.acceptance_contract.outcome_requirements",
  };
  assert.throws(() => evaluateTurnEnvelope({operation: "compose_complete", payload: chainedReqs, scheduler_execution_args: ""}), EffectRuntimeRequestError);

  const unsupportedReqs = structuredClone(danglingReqs);
  ((unsupportedReqs.planning_horizon as JsonObject).core_goal as JsonObject).acceptance_contract = {
    checks: ["pytest"],
    outcome_requirements_ref: "$.arbitrary.path.outcome_requirements",
  };
  assert.throws(() => evaluateTurnEnvelope({operation: "compose_complete", payload: unsupportedReqs, scheduler_execution_args: ""}), EffectRuntimeRequestError);

  const dualReqs = structuredClone(danglingReqs);
  ((dualReqs.planning_horizon as JsonObject).core_goal as JsonObject).acceptance_contract = {
    checks: ["pytest"],
    outcome_requirements: structuredClone(reqs),
    outcome_requirements_ref: "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract.outcome_requirements",
  };
  assert.throws(() => evaluateTurnEnvelope({operation: "build", payload: dualReqs, scheduler_execution_args: ""}), EffectRuntimeRequestError);
});

test("decodeTurnSource and compose_complete round-trip >1 MiB compressible sources and reject oversized transport", () => {
  const source = payload();
  source.large_context_notes = Array.from({length: 16000}, (_, index) =>
    `Item ${index}: preserve complete compressed source parity across >1 MiB turn envelopes. `,
  );
  const rawJson = Buffer.from(JSON.stringify(source), "utf8");
  assert.ok(rawJson.length > 1024 * 1024, `expected >1 MiB test source, got ${rawJson.length}`);
  const encoded = deflateSync(rawJson, {level: 1}).toString("base64");
  assert.ok(encoded.length < 2 * 1024 * 1024);
  const transport = {encoding: "deflate-base64-json-v0", data: encoded};

  assert.deepEqual(decodeTurnSource({source_transport: transport}, "payload"), source);
  const inline = evaluateTurnEnvelope({operation: "compose_complete", payload: source, scheduler_execution_args: ""});
  const transported = evaluateTurnEnvelope({
    operation: "compose_complete",
    source_transport: transport,
    scheduler_execution_args: "",
  });
  assert.deepEqual(transported, inline);

  assert.throws(
    () => decodeTurnSource({source_transport: {encoding: "deflate-base64-json-v0", data: "A".repeat(2 * 1024 * 1024 + 4)}}, "payload"),
    /invalid Turn composition source transport/,
  );
  assert.throws(
    () => decodeTurnSource({source_transport: {encoding: "deflate-base64-json-v0", data: deflateSync(Buffer.from("{not-json", "utf8")).toString("base64")}}, "payload"),
    /Turn composition source must be valid compressed JSON within 64 MiB/,
  );
});

test("projectThinCapturedModelContext offloads todo_backlog_hygiene on normal captured turns and retains inline on replan turns", () => {
  const hygiene = {
    schema_version: "todo_backlog_hygiene_v0",
    observed_at: "2026-12-11T00:00:00Z",
    agent_id: "codex-alpha",
    thresholds: {stale_days: 7, max_findings: 8, done_anchor_limit: 50},
    totals: {open_count: 14, done_count: 42, finding_count: 8},
    counts_by_finding: {stale_open: 5, duplicate_candidate: 3},
    owner_breakdown: [{agent_id: "codex-alpha", count: 8}],
    findings: Array.from({length: 8}, (_, index) => ({
      finding_id: `hyg_${index}`,
      kind: "stale_open",
      todo_id: `todo_stale_${index}`,
      summary: `Stale open Todo item ${index} awaiting triage or closure during next replan.`,
    })),
    truncated_finding_count: 2,
    summary_digest: "a".repeat(64),
    replan_triage_hint: {
      triage_recommended: true,
      suppressed_by_digest: false,
      reason: "new backlog hygiene findings exceed threshold",
    },
  };

  const normalSource = {
    ...payload(),
    todo_backlog_hygiene: hygiene,
  };
  const normalComplete = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: normalSource,
    scheduler_execution_args: "",
  }) as JsonObject;
  const normalEnvelope = buildTurnEnvelope({
    payload: normalComplete,
    scheduler_execution_args: "",
    captured_decision_path: "/tmp/loopx-capture/decision.json",
  });
  const normalHost = evaluateTurnEnvelope({
    operation: "host_dispatch_context",
    payload: normalComplete,
    complete_host_request: normalEnvelope,
    include_model_context: true,
    original_context_readable: true,
  }) as JsonObject;
  assert.ok((normalHost.model_context_offloaded_pointers as string[]).includes("/todo_backlog_hygiene"));
  assert.equal(typeof (normalHost.model_context_section_digests as JsonObject)["/todo_backlog_hygiene"], "string");
  const changes = ((normalHost.model_context_changes as JsonObject).changes as JsonObject[]);
  const hygieneChange = changes.find((entry) => JSON.stringify(entry.path) === JSON.stringify(["todo_backlog_hygiene"]));
  assert.ok(hygieneChange, "expected compact stub projection for /todo_backlog_hygiene");
  assert.deepEqual(hygieneChange.value, {
    schema_version: "todo_backlog_hygiene_v0",
    summary_digest: "a".repeat(64),
    finding_count: 10,
    triage_recommended: true,
    suppressed_by_digest: false,
    offloaded: true,
    pointer: "/todo_backlog_hygiene",
  });
  assert.ok(
    JSON.stringify(hygieneChange.value).length < JSON.stringify(hygiene).length / 4,
    "compact todo_backlog_hygiene stub must be >75% smaller than full report",
  );
  assert.deepEqual(normalComplete.todo_backlog_hygiene, hygiene);

  // Without a verified capture reader, full todo_backlog_hygiene stays inline.
  const nonCaptureHost = evaluateTurnEnvelope({
    operation: "host_dispatch_context",
    payload: normalComplete,
    complete_host_request: normalEnvelope,
    include_model_context: true,
    original_context_readable: false,
  }) as JsonObject;
  assert.equal(nonCaptureHost.model_context_offloaded_pointers, undefined);

  // Replan turns retain full todo_backlog_hygiene inline for immediate triage without extra reads.
  const replanSource = {
    ...payload(),
    effective_action: "autonomous_replan_required",
    todo_backlog_hygiene: hygiene,
    replan_action_packet: {
      schema_version: "replan_action_packet_v0",
      decision: "replan_required",
      obligation_id: "ob-hygiene-1",
    },
  };
  const replanComplete = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: replanSource,
    scheduler_execution_args: "",
  }) as JsonObject;
  const replanEnvelope = buildTurnEnvelope({
    payload: replanComplete,
    scheduler_execution_args: "",
    captured_decision_path: "/tmp/loopx-capture/decision.json",
  });
  const replanHost = evaluateTurnEnvelope({
    operation: "host_dispatch_context",
    payload: replanComplete,
    complete_host_request: replanEnvelope,
    include_model_context: true,
    original_context_readable: true,
  }) as JsonObject;
  const replanOffloaded = (replanHost.model_context_offloaded_pointers as string[] | undefined) ?? [];
  assert.equal(replanOffloaded.includes("/todo_backlog_hygiene"), false);
});
