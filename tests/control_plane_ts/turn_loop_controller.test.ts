import assert from "node:assert/strict";
import test from "node:test";
import { settlementIdentityPayload } from "../../loopx/control_plane/effect_program.ts";
import {
  COMPLETE_TURN_DECISION_VERSION,
  COMPLETE_TURN_HASH_CODEC,
  completeSourceHash,
} from "../../loopx/control_plane/quota/turn_envelope_codec.ts";
import { continuationInventory } from "../../loopx/control_plane/work_items/planning_inventory.ts";
import { controllerRequest } from "../../loopx/control_plane/turn_driver/loop_controller.ts";
import { historyTurnResult } from "../../loopx/control_plane/turn_driver/turn_result.ts";
import { TURN_CONTROLLER_CONTRACT } from "../../loopx/control_plane/turn_driver/turn_contract_generated.ts";
import type { JsonObject } from "../../loopx/control_plane/runtime_decode.ts";

const identity = {goal_id: "fixture-goal", agent_id: "fixture-agent", todo_id: "fixture-todo"};
function input(kind = "validated_progress", action = "normal_run"): JsonObject {
  return {operation: "disposition", predecessor_turn_key: "fixture-turn",
    receipt: {result_kind: kind, lineage: identity, turn_key: "fixture-turn",
      host_failure: kind === "host_failure" ? {schema_version: "loopx_turn_host_failure_v0",
        kind: "provider_capacity", attempt: 1, retryable: true,
        retry: {strategy: "same_configuration", max_attempts: 3, backoff_seconds: 30}} : undefined,
      task_failure: kind === "validation_failed" ? {recovery_kind: "replan_required"} : undefined},
    decision: {...identity, schema_version: "loopx_turn_envelope_v0", should_run: true, effective_action: action,
      action_signature: {matches: true, source_hash: "same", envelope_hash: "same"},
      action: {must_attempt: true, delivery_allowed: true, selected_todo: {todo_id: identity.todo_id}}},
    budget: {lineage: identity, max_turns: "1", completed_turns: "1"}};
}

// Mutate the real imported contract only within a synchronous test, then restore
// it. The production request does not accept a caller-provided program.
type MutableRule = {id: string; when: Record<string, unknown>; [key: string]: unknown};
const contract = TURN_CONTROLLER_CONTRACT as unknown as {rules: MutableRule[]};
test("conjunction key order cannot change the actual owner's decisions", () => {
  const original = contract.rules;
  const cases = [input(), input("host_failure"), input("host_failure", "agent_workspace_repair"),
    input("validation_failed"), input("iteration_failed"), {...input(), receipt: null}];
  const expected = cases.map(controllerRequest);
  try {
    contract.rules = original.map(rule => ({...rule, when: Object.fromEntries(Object.entries(rule.when).reverse())}));
    assert.deepEqual(cases.map(controllerRequest), expected);
  } finally { contract.rules = original; }
});

for (const [specific, general, request] of [
  ["progress_exhausted", "progress_route", input()],
  ["host_replan", "failed_receipt", input("host_failure", "autonomous_replan")],
  ["host_repair", "failed_receipt", input("host_failure", "agent_workspace_repair")],
  ["host_retry", "failed_receipt", input("host_failure")],
  ["host_exhausted", "failed_receipt", {...input("host_failure"), receipt: {
    result_kind: "host_failure", lineage: identity, turn_key: "fixture-turn",
    host_failure: {schema_version: "loopx_turn_host_failure_v0", kind: "provider_capacity", attempt: 3,
      retryable: true, retry: {strategy: "same_configuration", max_attempts: 3, backoff_seconds: 120}}}}],
  ["task_validation_replan", "failed_receipt", input("validation_failed")],
] as const) {
  test(`${specific} must precede ${general} in the production owner`, () => {
    const original = contract.rules;
    const expected = controllerRequest(request);
    assert.equal(expected.ok, true);
    const moved = original.find(rule => rule.id === specific)!;
    assert.ok(original.indexOf(moved) < original.findIndex(rule => rule.id === general));
    try {
      const reordered = original.filter(rule => rule !== moved);
      reordered.splice(reordered.findIndex(rule => rule.id === general) + 1, 0, moved);
      contract.rules = reordered;
      assert.notDeepEqual(controllerRequest(request), expected);
    } finally { contract.rules = original; }
  });
}

test("earlier user/capability returns do not demand later budget or retry facts", () => {
  const request = input();
  request.budget = {not_a_budget: true};
  const decision = request.decision as JsonObject;
  decision.user = {action_required: true};
  assert.equal((controllerRequest(request).value as JsonObject).disposition, "user_action_required");
  delete decision.user;
  decision.effective_action = "governed_capability_intent";
  (decision.action as JsonObject).capability_intent = {schema_version: "pending_capability_intent_projection_v0",
    goal_id: identity.goal_id, agent_id: identity.agent_id, command: "fixture"};
  assert.equal((controllerRequest(request).value as JsonObject).disposition, "capability_action_required");
  const failure = input("host_failure", "agent_workspace_repair");
  ((failure.receipt as JsonObject).host_failure as JsonObject).retry = {unreadable_later_policy: true};
  assert.equal((controllerRequest(failure).value as JsonObject).disposition, "repair");
});

test("budget comparison preserves integers beyond JSON's exact numeric range", () => {
  const request = input();
  request.budget = {lineage: identity, max_turns: "9007199254740993", completed_turns: "9007199254740992"};
  assert.equal((controllerRequest(request).value as JsonObject).disposition, "run_now");
});

test("one input with multiple errors keeps the earlier causal refusal", () => {
  const request = input();
  request.predecessor_turn_key = "foreign-turn";
  request.budget = null;
  const response = controllerRequest(request);
  assert.equal(response.ok, false);
  assert.match(String(response.message), /predecessor_turn_key/);
  assert.equal(response.error_type, "ValueError");
});

for (const defect of ["remove_stop", "terminal_becomes_repair", "unregistered_output", "disconnected_table"]) {
  test(`independent expectations detect the live TS contract defect: ${defect}`, () => {
    const original = contract.rules;
    const request = defect === "remove_stop" ? input("iteration_failed") : {...input(), receipt: null};
    if (defect === "terminal_becomes_repair") {
      (request.decision as JsonObject).effective_action = "terminal_no_followup";
      (request.decision as JsonObject).state = "terminal_no_followup";
    }
    const expected = controllerRequest(request);
    assert.equal(expected.ok, true);
    try {
      contract.rules = structuredClone(original);
      if (defect === "remove_stop") contract.rules = contract.rules.filter(rule => rule.id !== "receipt_iteration_failed");
      else if (defect === "disconnected_table") contract.rules = [];
      else contract.rules.find(rule => rule.id === (defect === "terminal_becomes_repair" ? "initial_terminal" : "initial_route"))!.disposition = defect === "unregistered_output" ? "unknown" : "repair";
      assert.notDeepEqual(controllerRequest(request), expected);
    } finally { contract.rules = original; }
  });
}

test("empty legacy JSON values do not grant capability or signature admission", () => {
  for (const empty of [[], {}]) {
    const request = input();
    request.receipt = null;
    const decision = request.decision as JsonObject;
    decision.effective_action = "governed_capability_intent";
    (decision.action as JsonObject).capability_intent = {schema_version: "pending_capability_intent_projection_v0",
      goal_id: identity.goal_id, agent_id: identity.agent_id, command: empty};
    assert.equal(controllerRequest(request).ok, false);
    decision.action_signature = {matches: true, source_hash: empty, envelope_hash: empty};
    assert.equal(controllerRequest(request).ok, false);
  }
});

function paidProgress(id: string) {
  const result_kind = "validated_progress";
  const status = "committed";
  return {
    schema_version: "loopx_turn_execution_v0", result_kind, status,
    receipt: {schema_version: "loopx_turn_receipt_validation_v0", result_kind, status, ok: true,
      turn_key: id, settlement_effect_id: id, lineage: identity},
    effects: {state_written: true, quota_spent: true}, scheduler: {completed: true},
    settlement_result: {ok: true, receipts: ["validation", "durable_writeback", "quota_spend"].map(
      step_kind => ({step_kind, status, effect_id: id}))},
  };
}

test("progress history checks every slot and binds the latest receipt to the same Todo", () => {
  const first = paidProgress("start"), last = paidProgress("end");
  // A hook can write local state while the task's own writeback is still unknown.
  const replay = {...first, ok: true, replayed: true, dry_run: false, execution_mode: "isolated-headless",
    quota_slot_spend_count: 1, effects: {host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false}};
  const hook = {external_writes_performed: false, local_private_state_mutated: true};
  const recover = (row: JsonObject, key = first.receipt.turn_key) => controllerRequest({
    operation: "receipt", execution: replay,
    interrupted: {schema_version: first.schema_version, mode: "run_once", ok: false,
      effects_scope: "current_invocation", resume_turn_key: key,
      effects: {host_invoked: null, state_written: true, quota_spent: null, scheduler_acknowledged: null},
      turn_start_capability_hook_dispatch: {schema_version: "loopx_turn_start_capability_hook_dispatch_v1",
        phase: "turn_start", results: [row]},
      journal_observation: {scope: "original_turn", status: "observed", journal_status: "in_progress",
        journal_consistent: true, completed_phases: ["host_execute", "typed_result", "validation"],
        recorded_effects: {host_invoked: true, state_written: null, quota_spent: false, scheduler_acknowledged: false},
        recovery_decision: {action: "continue", can_continue: true, reinvoke_host: false,
          resume_from: "durable_writeback", reason: "resolve_prepared_effect"}}},
  }).ok;
  assert.equal(recover(hook), true);
  assert.equal(recover(hook, "another"), false);
  assert.equal(recover({...hook, external_writes_performed: true}), false);
  assert.equal(recover({...hook, local_private_state_mutated: false}), false);
  assert.equal(recover({local_private_state_mutated: true}), false);
  const history = (older: JsonObject, maximum = "2", count = "2") => controllerRequest({
    operation: "progress_history", executions: [older, last],
    budget: {lineage: identity, max_turns: maximum, completed_turns: count},
  });
  const latest = [controllerRequest({operation: "receipt", execution: last}).value];
  assert.deepEqual(history(first), {ok: true, value: {latest, exhausted: true}});
  assert.deepEqual(history(first, "3"), {ok: true, value: {latest, exhausted: false}});
  assert.equal(history(first, "3", "1").ok, false);
  assert.equal(history(first, "1").ok, false);
  const other = {...first, receipt: {...first.receipt, lineage: {...identity, todo_id: "other"}}};
  const chain = (executions: JsonObject[], todo_ids = ["other", identity.todo_id]) => controllerRequest({
    operation: "progress_history", executions, todo_ids,
    budget: {lineage: identity, max_turns: "3", completed_turns: "2"},
  });
  assert.equal(chain([other, last]).ok, true);
  assert.equal(chain([last, other]).ok, false);
  assert.equal(chain([first, last]).ok, false);
  assert.equal(chain([other, last], ["other", "other"]).ok, false);
  assert.equal(history(last).ok, false);
  assert.equal(history({...first, receipt: {...first.receipt, turn_key: last.receipt.turn_key}}).ok, false);
  assert.equal(history({...last, receipt: {...last.receipt, turn_key: first.receipt.turn_key}}).ok, false);
  for (const patch of [
    {host_failure: null}, {scheduler: {completed: false}}, {settlement_result: null},
    {ok: false}, {dry_run: true}, {quota_slot_spend_count: 0}, {quota_slot_spend_count: 2},
    {receipt: {...first.receipt, lineage: {...identity, todo_id: "different"}}},
    {result_kind: "replan_required", status: "stopped",
      receipt: {...first.receipt, result_kind: "replan_required", status: "stopped"}},
  ]) assert.equal(history({...first, ...patch}).ok, false);
});

test("selection bookkeeping is distinct from a task effect only with the original stopped journal", () => {
  const request_instance = "managed-session.advancement.choice.fixture";
  const binding = settlementIdentityPayload({...identity, turn_instance_id: request_instance});
  const receipt = {schema_version: "loopx_turn_receipt_validation_v0", ok: true,
    status: "stopped", result_kind: "wait", turn_key: "fixture-wait", lineage: identity,
    settlement_effect_id: binding.effect_id, commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false}};
  const recorded_effects = {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const effects = {...recorded_effects, state_written: true};
  const run = {schema_version: "loopx_turn_execution_v0", ok: true, execution_mode: "isolated-headless",
    agent_selection: {host_invoked: true, todo_id: identity.todo_id},
    status: "stopped", result_kind: "wait", dry_run: false, replayed: false, quota_slot_spend_count: 0, receipt, effects};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", journal_consistent: true, replay_legal: true,
    journal_status: "stopped", owner_matches: true, goal_matches: true, turn_key_matches: true, recorded_effects};
  const proof = {turn_key: receipt.turn_key, request_instance, receipt, identity: binding, inspection};
  const observe = (stop_observation?: JsonObject, execution: JsonObject = run) => controllerRequest({
    operation: "progress_history", executions: [execution], stop_observation,
    budget: {lineage: identity, max_turns: "1", completed_turns: "1"},
  });
  assert.equal(observe(proof).ok, true);
  assert.equal((observe(proof).value as JsonObject).exhausted, false);
  assert.equal(observe().ok, false);
  assert.equal(observe(undefined, {...run, stop_observation: proof}).ok, false);
  assert.equal(observe(undefined, {...run, effects: recorded_effects}).ok, true);
  for (const patch of [
    {turn_key: "other"}, {request_instance: "unrelated"}, {receipt: {...receipt, ok: false}},
    {identity: settlementIdentityPayload({...identity, todo_id: "foreign", turn_instance_id: request_instance})},
    ...["journal_consistent", "replay_legal", "owner_matches", "goal_matches", "turn_key_matches"]
      .map(field => ({inspection: {...inspection, [field]: false}})),
    {inspection: {...inspection, journal_status: "in_progress"}},
    ...Object.keys(recorded_effects).flatMap(key => [null, key !== "host_invoked"].map(value => (
      {inspection: {...inspection, recorded_effects: {...recorded_effects, [key]: value}}}))),
  ]) assert.equal(observe({...proof, ...patch}).ok, false);
  for (const agent_selection of [null, {}, {...run.agent_selection, host_invoked: false},
    {...run.agent_selection, todo_id: "foreign"}]) {
    assert.equal(observe(proof, {...run, agent_selection}).ok, false);
  }
  for (const patch of [{state_written: null}, {quota_spent: true}, {scheduler_acknowledged: true}]) {
    assert.equal(observe(proof, {...run, effects: {...effects, ...patch}}).ok, false);
  }
});

test("scheduled_followup backs off zero-write quota_exhausted replans and excludes quota_exhausted choices", () => {
  const replanObligation = "replan-quota-fixture";
  const replanInstance = "managed-session.replan.fixture";
  const replanBinding = settlementIdentityPayload({
    goal_id: identity.goal_id,
    agent_id: identity.agent_id,
    todo_id: "",
    turn_instance_id: replanInstance,
    replan_obligation_id: replanObligation,
  });
  const replanReceipt = {
    schema_version: "loopx_turn_receipt_validation_v0",
    ok: true,
    status: "failed",
    result_kind: "host_failure",
    turn_key: "fixture-replan-quota",
    lineage: {goal_id: identity.goal_id, agent_id: identity.agent_id, todo_id: "", replan_obligation_id: replanObligation},
    settlement_effect_id: replanBinding.effect_id,
    completed_phases: [],
    failed_phase: "host_execute",
    commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false},
  };
  const hostFailure = {schema_version: "loopx_turn_host_failure_v0", kind: "quota_exhausted", attempt: 1, retryable: false};
  const legacyHostFailure = {schema_version: "loopx_turn_host_failure_v0", kind: "unknown", attempt: 1, retryable: false};
  const signDecision = (source: JsonObject): JsonObject => {
    const unsignedBinding: JsonObject = {
      hash_codec: COMPLETE_TURN_HASH_CODEC,
      source_decision_hash: completeSourceHash(source),
      scheduler_execution_args: "",
    };
    const content: JsonObject = {
      ...source,
      schema_version: COMPLETE_TURN_DECISION_VERSION,
      contract_binding: unsignedBinding,
    };
    return {
      ...content,
      contract_binding: {...unsignedBinding, content_hash: completeSourceHash(content)},
    };
  };
  const replanDecision = signDecision({
    ok: true,
    goal_id: identity.goal_id,
    agent_id: identity.agent_id,
    agent_identity: {agent_id: identity.agent_id},
    should_run: true,
    effective_action: "autonomous_replan_required",
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "autonomous_replan",
      agent_channel: {
        must_attempt: true,
        delivery_allowed: false,
        quiet_noop_allowed: false,
        primary_action: "complete autonomous replan",
      },
      cli_channel: {
        spend_allowed_now: false,
        spend_after_validation: true,
        spend_policy: "validate_before_spend",
        next_cli_actions: [],
      },
      user_channel: {action_required: false, notify: "DONT_NOTIFY"},
    },
    scheduler_hint: {action: "run_now", execution_context: {valid: true, scheduler_owner: "outer_controller"}},
    automation_cadence_readback: {eligibility: {eligible_now: true}},
    autonomous_replan_obligation: {obligation_id: replanObligation, replan_context: {context_id: "ctx-1"}},
    replan_action_packet: {
      obligation_id: replanObligation,
      stride_control: {reference_obligation_id: replanObligation, reference_context_id: "ctx-1"},
    },
  });
  const makeReplanCheck = (failure: JsonObject, errorCode: string | null = "quota_exhausted", extraExec: JsonObject = {}) => ({
    execution: {
      schema_version: "loopx_turn_execution_v0",
      ok: false,
      mode: "run_once",
      execution_mode: "isolated-headless",
      status: "failed",
      result_kind: "host_failure",
      error_code: errorCode,
      dry_run: false,
      replayed: false,
      quota_slot_spend_count: 0,
      resume_turn_key: replanReceipt.turn_key,
      host: {executable: "built-in", kind: "oar"},
      host_failure: failure,
      scheduler: {completed: false},
      receipt: replanReceipt,
      effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
      ...extraExec,
    },
    exhausted: false,
    review_observation: {
      turn_key: replanReceipt.turn_key,
      request_instance: replanInstance,
      receipt: replanReceipt,
      identity: replanBinding,
      host: {executable: "built-in", kind: "oar"},
      attempt: 1,
      completed_phases: [],
      has_result: false,
      has_attempted_effect: false,
      host_failure: failure,
      automatic: true,
      route: {kind: "replan_required", selected_todo: null},
      recovery: {
        schema_version: "loopx_turn_recovery_decision_v0",
        action: "continue",
        can_continue: true,
        retry_failed: true,
        reinvoke_host: true,
        resume_from: "host_execute",
      },
      settlement_matches: false,
      obligation: replanObligation,
      delivered_obligation: replanObligation,
      context: "ctx-1",
      delivered: "ctx-1",
      inspection: {
        schema_version: "loopx_turn_journal_inspection_v1",
        journal_consistent: true,
        replay_legal: true,
        journal_status: "failed",
        turn_key_matches: true,
        goal_matches: true,
        owner_matches: true,
        recorded_effects: {host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false},
      },
    },
  });
  // Loss of Goal authority after a governance launch has no failed receipt.
  // An advisory OAR launch also needs the original observation scope.
  const prior = makeReplanCheck(hostFailure).review_observation;
  const unresolved = {journal_status: "in_progress", journal_consistent: true, completed_phases: [],
    recorded_effects: prior.inspection.recorded_effects,
    recovery_decision: {action: "blocked", reason: "host_outcome_unknown", resume_from: "host_execute",
      can_continue: false, reinvoke_host: false}};
  const {host_failure: _failure, ...facts} = prior;
  const reviewProof = {...facts, receipt: null, source: "oar", journal_host: "oar", admitted_scope: "read_only_advisory",
    recovery: unresolved.recovery_decision, inspection: {...prior.inspection, ...unresolved, replay_legal: false}};
  const hook = {external_writes_performed: false, local_private_state_mutated: true};
  const interruptedReview = {schema_version: "loopx_turn_execution_v0", ok: false, mode: "run_once",
    effects_scope: "current_invocation", resume_turn_key: reviewProof.turn_key, error_code: "goal_authority_unavailable",
    journal_observation: {...unresolved, scope: "original_turn", status: "observed"},
    effects: {host_invoked: null, state_written: true, quota_spent: null, scheduler_acknowledged: null},
    turn_start_capability_hook_dispatch: {schema_version: "loopx_turn_start_capability_hook_dispatch_v1",
      phase: "turn_start", results: [hook]}};
  const review = (patch: JsonObject, changed: JsonObject = {}, count = 1) =>
    (controllerRequest({operation: "scheduled_followup", decision: replanDecision,
      actor: {goal_id: identity.goal_id, agent_id: identity.agent_id}, obligation: replanObligation, wait_count: count,
      checks: [{execution: {...interruptedReview, ...changed}, review_observation: {...reviewProof, ...patch}}],
    }).value as JsonObject).followups;
  assert.deepEqual(review({}), [{recheck_after_seconds: 60}]);
  assert.deepEqual(review({admitted_scope: "workspace_write"}), [{recheck_after_seconds: 60}]);
  assert.deepEqual(review({}, {}, 2), [{recheck_after_seconds: 120}]);
  for (const invalid of [{automatic: false}, {admitted_scope: null}, {source: "another"}, {request_instance: "other"},
    {obligation: "other"}, {delivered: "other"}, {attempt: 2}, {has_result: true}, {has_attempted_effect: true},
    {settlement_matches: true}, {route: {...reviewProof.route, selected_todo: {todo_id: "task"}}},
    {inspection: {...reviewProof.inspection, completed_phases: ["host_execute"]}}])
    assert.deepEqual(review(invalid), [{}]);
  for (const invalid of [{error_code: "other"}, {resume_turn_key: "wrong"}, {receipt: replanReceipt},
    {effects: {...interruptedReview.effects, quota_spent: true}}, {turn_start_capability_hook_dispatch: null},
    {turn_start_capability_hook_dispatch: {...interruptedReview.turn_start_capability_hook_dispatch,
      results: [{...hook, external_writes_performed: true}]}}]) assert.deepEqual(review({}, invalid), [{}]);

  // A fresh review on changed evidence is distinct from retrying a host
  // with an unknown outcome. The old request remains terminal.
  const lost = makeReplanCheck(legacyHostFailure, null);
  const codex = {kind: "codex-app-server", executable: "built-in"};
  const previousReview = {
    ...lost.review_observation, host: codex, source: codex.kind,
    context: "ctx-before", delivered: "ctx-before",
  };
  const reviewBatch = (checks: JsonObject[], wait_count = 1, host_failure_count = 0) =>
    controllerRequest({
      operation: "scheduled_followup", decision: replanDecision,
      actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
      obligation: replanObligation, wait_count, host_failure_count, checks,
    }).value as JsonObject;
  const reconsider = (changes: JsonObject = {}, execution: JsonObject = {}) =>
    reviewBatch([{...lost, execution: {...lost.execution, host: codex, ...execution},
      review_observation: {...previousReview, ...changes}}]).followups;
  assert.deepEqual(reconsider(), [{recheck_after_seconds: 0}]);
  for (const patch of [{context: "ctx-1", delivered: "ctx-1"}, {delivered: "wrong"}, {automatic: false},
    {request_instance: "wrong"}, {has_result: true}, {has_attempted_effect: true}, {settlement_matches: true},
    {source: "another"}, {attempt: 2}, {recovery: {...previousReview.recovery, can_continue: false}}])
    assert.deepEqual(reconsider(patch), [{}]);
  for (const patch of [{error_code: "interrupted"}, {quota_slot_spend_count: 1}, {agent_selection: {}},
    {effects: {...lost.execution.effects, state_written: true}}])
    assert.deepEqual(reconsider({}, patch), [{}]);

  // Each automatic review has a new key. Its first host attempt can still
  // exhaust the same obligation's budget, even across a transport page.
  const timeout = {schema_version: "loopx_turn_host_failure_v0", kind: "executor_timeout", attempt: 1,
    retryable: true, retry: {strategy: "same_configuration", max_attempts: 2, backoff_seconds: 5}};
  const timedOut = (suffix: string, patch: JsonObject = {}, overrides: JsonObject = {}) => {
    const instance = replanInstance + suffix;
    const binding = settlementIdentityPayload({...replanReceipt.lineage, turn_instance_id: instance});
    const receipt = {...replanReceipt, turn_key: replanReceipt.turn_key + suffix, settlement_effect_id: binding.effect_id};
    return {
      execution: {...lost.execution, host: codex, host_failure: timeout, receipt, resume_turn_key: receipt.turn_key,
        ...overrides},
      review_observation: {...previousReview, journal_host: codex.kind, host_failure: timeout, receipt,
        request_instance: instance, identity: binding, turn_key: receipt.turn_key, ...patch},
    };
  };
  const first = timedOut(".review.1"), second = timedOut(".review.2");
  const cooldown = makeReplanCheck(hostFailure);
  assert.deepEqual(reviewBatch([first, second]).followups, [{recheck_after_seconds: 0}, {}]);
  assert.deepEqual(reviewBatch([cooldown, first, second]).followups,
    [{recheck_after_seconds: 600}, {recheck_after_seconds: 120}, {}]);
  const page = reviewBatch([first], 16);
  assert.equal(page.host_failure_count, 1);
  assert.deepEqual(reviewBatch([second], 17, Number(page.host_failure_count)).followups, [{}]);
  const same = {context: "ctx-1", delivered: "ctx-1"};
  assert.deepEqual(reviewBatch([timedOut("", same)]).followups, [{recheck_after_seconds: 60}]);
  const transport = {...timeout, kind: "transport_lost", retry: {...timeout.retry, max_attempts: 3, backoff_seconds: 10}};
  const disconnect = (slot: string) => timedOut(slot, {...same, host_failure: transport},
    {host_failure: transport, error_code: "transport_disconnected"});
  assert.deepEqual(reviewBatch([disconnect(""), disconnect(".review.1"), disconnect(".review.2")]).followups,
    [{recheck_after_seconds: 60}, {recheck_after_seconds: 120}, {}]);
  for (const patch of [{delivered: "another"},
    {source: "another"}, {journal_host: "another"}, {delivered_obligation: "another"},
    {has_attempted_effect: true}, {recovery: {...previousReview.recovery, can_continue: false}}])
    assert.deepEqual(reviewBatch([timedOut("", patch)]).followups, [{}]);
  for (const patch of [{error_code: "runtime_error"}, {error_code: "host_gate"}, {error_code: "transport_disconnected"},
    {effects: {...first.execution.effects, state_written: true}},
    {quota_slot_spend_count: 1}, {replayed: true}])
    assert.deepEqual(reviewBatch([timedOut("", {}, patch)]).followups, [{}]);
  for (const failure of [{...timeout, retryable: false}, {...timeout, attempt: 2},
    {...timeout, retry: {...timeout.retry, max_attempts: 3}}])
    assert.deepEqual(reviewBatch([timedOut("", {host_failure: failure}, {host_failure: failure})]).followups, [{}]);

  for (const check of [makeReplanCheck(hostFailure, "quota_exhausted"), makeReplanCheck(legacyHostFailure, "quota_exhausted")]) {
    const res = controllerRequest({
      operation: "scheduled_followup",
      decision: replanDecision,
      actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
      obligation: replanObligation,
      wait_count: 1,
      checks: [check],
    });
    assert.equal(res.ok, true);
    assert.deepEqual((res.value as JsonObject).followups, [{recheck_after_seconds: 600}]);
  }
  const explicitResetRes = controllerRequest({
    operation: "scheduled_followup",
    decision: replanDecision,
    actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
    obligation: replanObligation,
    wait_count: 1,
    checks: [makeReplanCheck(hostFailure, "quota_exhausted", {quota_reset_seconds: 14400})],
  });
  assert.equal(explicitResetRes.ok, true);
  assert.deepEqual((explicitResetRes.value as JsonObject).followups, [{recheck_after_seconds: 14400}]);
  for (const [waitCount, expectedDelay] of [[2, 1200], [3, 2400], [5, 3600]] as const) {
    const backoffRes = controllerRequest({
      operation: "scheduled_followup",
      decision: replanDecision,
      actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
      obligation: replanObligation,
      wait_count: waitCount,
      checks: [makeReplanCheck(hostFailure, "quota_exhausted")],
    });
    assert.equal(backoffRes.ok, true);
    assert.deepEqual((backoffRes.value as JsonObject).followups, [{recheck_after_seconds: expectedDelay}]);
  }
  for (const badCheck of [
    makeReplanCheck(legacyHostFailure, "runtime_error"),
    makeReplanCheck(hostFailure, "quota_exhausted", {quota_slot_spend_count: 1}),
    makeReplanCheck(hostFailure, "quota_exhausted", {
      effects: {host_invoked: true, state_written: true, quota_spent: false, scheduler_acknowledged: false},
    }),
  ]) {
    const res = controllerRequest({
      operation: "scheduled_followup",
      decision: replanDecision,
      actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
      obligation: replanObligation,
      wait_count: 1,
      checks: [badCheck],
    });
    assert.equal(res.ok, true);
    assert.deepEqual((res.value as JsonObject).followups, [{}]);
  }

  const choiceSource = {
    ok: true,
    goal_id: identity.goal_id,
    agent_id: identity.agent_id,
    agent_identity: {agent_id: identity.agent_id},
    should_run: true,
    effective_action: "normal_run",
    selected_todo: {todo_id: identity.todo_id, claimed_by: identity.agent_id, status: "open", task_class: "advancement_task"},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "normal_run",
      agent_channel: {
        must_attempt: true,
        delivery_allowed: true,
        quiet_noop_allowed: false,
        primary_action: "execute selected todo",
      },
      cli_channel: {
        spend_allowed_now: false,
        spend_after_validation: true,
        spend_policy: "validate_before_spend",
        next_cli_actions: [],
      },
      user_channel: {action_required: false, notify: "DONT_NOTIFY"},
    },
    scheduler_hint: {action: "run_now", execution_context: {valid: true, scheduler_owner: "outer_controller"}},
    automation_cadence_readback: {goal_id: identity.goal_id, agent_id: identity.agent_id,
      min_interval_minutes: 3, configuration_revision: 1, automation_id: null,
      eligibility: {state: "eligible", reason: "owner_minimum_interval", eligible_now: true, next_eligible_at_ms: null}},
  };
  const choiceDecision = signDecision(choiceSource);
  const choiceReceipt = {
    schema_version: "loopx_turn_receipt_validation_v0",
    ok: true,
    status: "failed",
    result_kind: "host_failure",
    turn_key: "fixture-choice-quota",
    lineage: identity,
    settlement_effect_id: "effect-choice-quota",
    commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false},
  };
  const makeChoiceCheck = (errorCode: string | null, failure: JsonObject) => ({
    execution: {
      schema_version: "loopx_turn_execution_v0",
      ok: false,
      execution_mode: "isolated-headless",
      status: "failed",
      result_kind: "host_failure",
      error_code: errorCode,
      dry_run: false,
      replayed: false,
      quota_slot_spend_count: 0,
      host_failure: failure,
      agent_selection: {host_invoked: true, todo_id: identity.todo_id},
      receipt: choiceReceipt,
      effects: {host_invoked: true, state_written: true, quota_spent: false, scheduler_acknowledged: false},
    },
    exhausted: false,
  });
  const gap = {ok: false, agent_selection: {host_invoked: true, todo_id: identity.todo_id},
    journal_observation: {scope: "original_turn", status: "unavailable"},
    effects: {quota_spent: null, scheduler_acknowledged: null}};
  const switched = {selection_only: true, journal: "absent", source: "old", target: "new", stop: "01", start: "03",
    transitions: [{source: "old", target: "new", at: "02"}]};
  const request_instance = "observed-wait";
  const binding = settlementIdentityPayload({...identity, turn_instance_id: request_instance});
  const receipt = {...choiceReceipt, status: "stopped", result_kind: "wait", settlement_effect_id: binding.effect_id};
  const zero = {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", journal_consistent: true, replay_legal: true,
    journal_status: "stopped", owner_matches: true, goal_matches: true, turn_key_matches: true, recorded_effects: zero};
  const proof = {turn_key: receipt.turn_key, request_instance, receipt, identity: binding, inspection,
    journal_host: "old", source: "old", target: "new", stop: "01", start: "03", transitions: switched.transitions};
  const waiting = {ok: true, status: "stopped", result_kind: "wait", receipt,
    schema_version: "loopx_turn_execution_v0", execution_mode: "isolated-headless", dry_run: false, replayed: false,
    effects: {...zero, state_written: true}, quota_slot_spend_count: 0, agent_selection: gap.agent_selection};
  const held = {exclude_todo_id: identity.todo_id};
  const checkWait = (facts: JsonObject, execution: JsonObject = waiting) =>
    (controllerRequest({operation: "scheduled_followup", decision: choiceDecision, actor: identity,
      checks: [{execution, stop_observation: facts}]}).value as JsonObject).followups;
  assert.deepEqual(checkWait(proof), [{}]);
  // Changing executors cannot clear an unresolved effect from the original selection.
  const dispatch = {schema_version: "loopx_turn_start_capability_hook_dispatch_v1", phase: "turn_start",
    results: [{local_private_state_mutated: true}]};
  assert.deepEqual(checkWait(proof, {...waiting, turn_start_capability_hook_dispatch: dispatch}), [{}]);
  assert.deepEqual(checkWait(proof, {...waiting, turn_start_capability_hook_dispatch: {
    ...dispatch, uncertain_local_effects: true,
  }}), [held]);
  const direct: JsonObject = {...waiting, effects: zero};
  delete direct.agent_selection;
  const stop = "2026-01-02T03:04:05Z", due = Date.parse(stop) + 180000;
  const observed = {...proof, target: "old", stop, observed_at_ms: due, automatic: true, bound_todo: identity.todo_id};
  const laterProgress = paidProgress("later-progress");
  const laterRun = {...laterProgress, ok: true, dry_run: false, replayed: false, execution_mode: "isolated-headless",
    effects: {...laterProgress.effects, host_invoked: true}};
  const afterChoice = (patch: JsonObject) => controllerRequest({
    operation: "direct_progress", actor: identity, todo_id: identity.todo_id, execution: waiting, progress: laterRun,
    stop_observation: observed, indexed: true, source: "old", target: "old", stop, start: "2026-01-02T03:08:00Z",
    end: "2026-01-02T03:09:00Z", upper: "2026-01-02T03:10:00Z", ...patch,
  }).value;
  assert.deepEqual(afterChoice({}), {eligible: true});
  for (const invalid of [
    {progress: {...laterRun, replayed: true}}, {start: stop}, {execution: direct},
    {progress: {...laterRun, receipt: {...laterRun.receipt, turn_key: receipt.turn_key}}},
    {progress: {...laterRun, receipt: {...laterRun.receipt, lineage: {...identity, todo_id: "other"}}}},
    {stop_observation: {...observed, request_instance: "other"}},
    {stop_observation: {...observed, inspection: {...inspection, owner_matches: false}}},
    {execution: {...waiting, turn_start_capability_hook_dispatch: {...dispatch, uncertain_local_effects: true}}},
  ]) assert.deepEqual(afterChoice(invalid), {eligible: false});
  const interruptedFacts = {journal_consistent: true, journal_status: "in_progress", completed_phases: [],
    recorded_effects: {...zero, host_invoked: null}, recovery_decision: {reason: "host_outcome_unknown",
      action: "blocked", reinvoke_host: false, resume_from: "host_execute", can_continue: false}};
  const interrupted = {...gap, effects: {...gap.effects, host_invoked: true},
    journal_observation: {scope: "original_turn", status: "observed", ...interruptedFacts}};
  const live = {...observed, receipt: null, inspection: {...inspection, ...interruptedFacts}};
  const launch = {schema_version: "loopx_turn_execution_v0", mode: "run_once", ok: false,
    error_code: "goal_authority_unavailable", effects_scope: "current_invocation", resume_turn_key: proof.turn_key,
    journal_observation: interrupted.journal_observation,
    effects: {host_invoked: null, state_written: null, quota_spent: null, scheduler_acknowledged: null}};
  for (const host of ["oar", "codex-app-server"]) {
    const evidence = {...live, inspection: {...live.inspection, replay_legal: false}, planned_todo: identity.todo_id,
      target: host, journal_host: host, source: host, host: {kind: host, executable: "built-in"}, attempt: 1,
      has_result: false, has_usage: false, has_attempted_effect: false, settlement_matches: false, completed_phases: []};
    assert.deepEqual(checkWait(evidence, launch), [{resume_todo_id: identity.todo_id}]);
    // The original transport lost the checkpoint reply. A subsequent
    // same-Turn recovery closed it as a wait without calling the host.
    const phases = ["host_execute", "typed_result", "validation"];
    const late = {...evidence, receipt: {...receipt, completed_phases: phases}, has_result: true,
      completed_phases: phases, inspection: {...inspection, completed_phases: phases},
      task_validation: {ok: true, status: "not_required", validator_kind: "stop_result"}};
    const lost = {...launch, error_code: undefined,
      journal_observation: {...launch.journal_observation, completed_phases: phases.slice(0, 2),
        recorded_effects: zero, recovery_decision: {action: "continue", can_continue: true,
          resume_from: "validation", reinvoke_host: false}}};
    assert.deepEqual(checkWait(late, lost), [{resume_todo_id: identity.todo_id}]);
    assert.deepEqual(checkWait({...late, observed_at_ms: due - 1}, lost), [{...held, next_eligible_at_ms: due}]);
    for (const patch of [{bound_todo: "other"}, {planned_todo: "other"}, {attempt: 2}, {automatic: false},
      {request_instance: "other"}, {task_validation: null}, {has_attempted_effect: true},
      {receipt: {...late.receipt, result_kind: "user_action_required"}},
      {receipt: {...late.receipt, settlement_effect_id: "other"}},
      {receipt: {...late.receipt, commit_eligibility: {...receipt.commit_eligibility, quota_spend: true}}},
      {inspection: {...inspection, recorded_effects: {...zero, state_written: true}}},
      {inspection: {...inspection, journal_status: "in_progress"}}, {target: "different"}]) {
      assert.deepEqual(checkWait({...late, ...patch}, lost), [{}]);
    }
    assert.deepEqual(checkWait(late, {...lost, resume_turn_key: "other"}), [{}]);
    assert.deepEqual(checkWait(late, {...lost, effects: zero}), [{}]);

    assert.deepEqual(checkWait({...evidence, observed_at_ms: due - 1}, launch), [{...held, next_eligible_at_ms: due}]);
    for (const patch of [{receipt}, {automatic: false}, {planned_todo: "other"}, {bound_todo: "other"},
      {request_instance: "other"}, {turn_key: "other"}, {source: "other"}, {target: "other"}, {attempt: 2},
      {inspection: {...evidence.inspection, replay_legal: true}}, {has_usage: true}, {has_result: true},
      {has_attempted_effect: true}, {settlement_matches: true}, {completed_phases: ["host_execute"]}]) {
      assert.deepEqual(checkWait({...evidence, ...patch}, launch), [{}]);
    }
    for (const patch of [{receipt}, {error_code: "stale_goal_authority"}, {journal_observation: {}},
      {host_failure: {}}, {agent_selection: gap.agent_selection}, {effects: {...launch.effects, quota_spent: true}},
      {turn_start_capability_hook_dispatch: {...dispatch, results: [
        {local_private_state_mutated: false, external_writes_performed: true},
      ]}}]) assert.deepEqual(checkWait(evidence, {...launch, ...patch}), [{}]);
  }
  const repair = {...waiting, status: "committed", result_kind: "repair_required", receipt: {
    ...receipt, status: "committed", result_kind: "repair_required", commit_eligibility: {writeback: true},
  }};
  const closed = {...observed, receipt: repair.receipt, inspection: {...inspection, journal_status: "committed"}};
  const noDebit = {...repair.receipt, commit_eligibility: {writeback: true, quota_spend: false, scheduler_ack: true}};
  const bound = {...direct, status: "committed", result_kind: "repair_required", receipt: noDebit,
    effects: {...zero, state_written: true}, scheduler: {completed: true}, settlement_result: {ok: true}};
  const window = {...closed, receipt: noDebit, inspection: {...closed.inspection, recorded_effects: bound.effects}};
  assert.deepEqual(checkWait(window, bound), [{resume_todo_id: identity.todo_id}]);
  assert.deepEqual(checkWait({...window, observed_at_ms: due - 1}, bound), [{...held, next_eligible_at_ms: due}]);
  for (const invalid of [{automatic: false}, {bound_todo: "another"}, {request_instance: "another"}, {receipt},
    {inspection: {...window.inspection, recorded_effects: {...bound.effects, quota_spent: true}}}]) {
    assert.deepEqual(checkWait({...window, ...invalid}, bound), [{}]);
  }
  for (const invalid of [{quota_slot_spend_count: 1}, {replayed: true}, {scheduler: {completed: false}},
    {turn_start_capability_hook_dispatch: {...dispatch, uncertain_local_effects: true}},
    {turn_start_capability_hook_dispatch: {...dispatch, results: [
      {local_private_state_mutated: true, external_writes_performed: true},
    ]}}]) assert.deepEqual(checkWait(window, {...bound, ...invalid}), [{}]);
  const blockedReceipt = {...noDebit, result_kind: "replan_required", closeout_kind: "typed_blocked_writeback_no_spend"};
  const receipts = ["validation", "durable_writeback"].map(step_kind =>
    ({step_kind, effect_id: binding.effect_id, status: "committed"}));
  const blocked = {...bound, result_kind: blockedReceipt.result_kind, receipt: blockedReceipt,
    settlement_result: {ok: true, receipts}};
  const blockedWindow = {...window, receipt: blockedReceipt};
  const history = (execution: JsonObject, stop_observation?: JsonObject) => controllerRequest({
    operation: "progress_history", executions: [execution], stop_observation,
    budget: {lineage: identity, max_turns: "2", completed_turns: "1"},
  });
  // A blocked writeback has a durable identity. Its receipt alone cannot
  // count as progress or authorize a retry outside the original task window.
  const checkNoSpendReceipt = (execution: JsonObject) => {
    const projected = controllerRequest({operation: "receipt", execution});
    assert.equal(projected.ok, true);
    assert.equal((projected.value as JsonObject).settlement_effect_id, binding.effect_id);
    assert.equal((projected.value as JsonObject).turn_key, receipt.turn_key);
    for (const change of [{quota_slot_spend_count: 1}, {effects: {...bound.effects, quota_spent: true}},
        {effects: zero}, {scheduler: {completed: false}},
        {settlement_result: {ok: true, receipts: receipts.slice(0, 1)}}]) {
      assert.equal(controllerRequest({operation: "receipt", execution: {...execution, ...change}}).ok, false, JSON.stringify(change));
    }
  };
  checkNoSpendReceipt(blocked);
  assert.equal(history(bound).ok, false);
  assert.deepEqual(history(bound, window).value, {requires_window: true});
  const firstWait = {latest: [controllerRequest({operation: "receipt", execution: direct}).value], exhausted: false};
  assert.deepEqual(history(direct, observed).value, {...firstWait, stop_window: {recheck: true}});
  assert.deepEqual(history(direct, {...observed, automatic: false}).value, firstWait);
  assert.deepEqual(history(direct, {...observed, bound_todo: "another"}).value, firstWait);
  assert.equal(history(blocked).ok, false);
  assert.deepEqual(history(blocked, blockedWindow).value, {requires_window: true});
  const after = (next: JsonObject, evidence?: JsonObject) => controllerRequest({
    operation: "progress_history", executions: [blocked, next], closed_windows: {[receipt.turn_key]: evidence},
    budget: {lineage: identity, max_turns: "3", completed_turns: "2"},
  });
  const progress = paidProgress("next");
  assert.equal(after(progress).ok, false);
  assert.ok(typeof binding.effect_id === "string");
  assert.equal(after(paidProgress(binding.effect_id), blockedWindow).ok, false);
  assert.deepEqual(after(progress, blockedWindow).value, {
    latest: [controllerRequest({operation: "receipt", execution: progress}).value], exhausted: false,
  });
  assert.deepEqual(checkWait(blockedWindow, blocked), [{resume_todo_id: identity.todo_id}]);
  assert.deepEqual(checkWait({...blockedWindow, observed_at_ms: due - 1}, blocked), [{...held, next_eligible_at_ms: due}]);
  // Bound validated_progress turns can also close as typed_blocked_writeback_no_spend
  // without quota spend; they close only their own slot and reopen on the next window
  // without qualifying as paid progress credit.
  const blockedProgressReceipt = {...noDebit, result_kind: "validated_progress", closeout_kind: "typed_blocked_writeback_no_spend"};
  const blockedProgress = {...blocked, result_kind: blockedProgressReceipt.result_kind, receipt: blockedProgressReceipt};
  const blockedProgressWindow = {...window, receipt: blockedProgressReceipt};
  checkNoSpendReceipt(blockedProgress);
  const transcript = (run: JsonObject, key = receipt.turn_key) => historyTurnResult(
    {...run, ok: true, validation: {ok: true}, resume_turn_key: key}, identity.goal_id, identity.agent_id);
  const replay = {replayed: true, dry_run: false, effects: {...zero, host_invoked: false}};
  assert.equal(transcript(blocked), "replan_required");
  assert.equal(transcript(progress, "next"), "validated_progress");
  assert.equal(transcript({...progress, ...replay, quota_slot_spend_count: 1}, "next"), "validated_progress");
  assert.equal(transcript(blockedProgress), null);
  assert.equal(transcript({...blockedProgress, ...replay}), null);
  assert.equal(transcript({...progress, quota_slot_spend_count: 0}, "next"), null);
  assert.equal(history(blockedProgress).ok, false);
  assert.deepEqual(history(blockedProgress, blockedProgressWindow).value, {requires_window: true});
  assert.deepEqual(controllerRequest({
    operation: "progress_history", executions: [blockedProgress, progress],
    closed_windows: {[receipt.turn_key]: blockedProgressWindow},
    budget: {lineage: identity, max_turns: "3", completed_turns: "2"},
  }).value, {
    latest: [controllerRequest({operation: "receipt", execution: progress}).value], exhausted: false,
  });
  assert.deepEqual(checkWait(blockedProgressWindow, blockedProgress), [{resume_todo_id: identity.todo_id}]);
  assert.deepEqual(checkWait({...blockedProgressWindow, observed_at_ms: due - 1}, blockedProgress), [{...held, next_eligible_at_ms: due}]);
  for (const patch of [{closeout_kind: "other"}, {commit_eligibility: {...noDebit.commit_eligibility, quota_spend: true}},
    {lineage: {...identity, todo_id: "other"}}, {result_kind: "validated_completion"}]) {
    const altered = {...blockedReceipt, ...patch};
    const run = {...blocked, result_kind: altered.result_kind, receipt: altered};
    const evidence = {...blockedWindow, receipt: altered};
    assert.equal(history(run, evidence).ok, false);
    assert.deepEqual(checkWait(evidence, run), [{}]);
  }
  for (const rows of [[], receipts.slice().reverse(), [...receipts, {...receipts[0], step_kind: "quota_spend"}],
    [receipts[0], {...receipts[1], status: "pending"}], [receipts[0], {...receipts[1], effect_id: "other"}]]) {
    const run = {...blocked, settlement_result: {ok: true, receipts: rows}};
    assert.equal(history(run, blockedWindow).ok, false);
    assert.deepEqual(checkWait(blockedWindow, run), [{}]);
  }
  for (const patch of [{quota_slot_spend_count: 1}, {replayed: true}, {host_failure: {}},
    {effects: {...blocked.effects, quota_spent: true}}, {scheduler: {completed: false}}, {agent_selection: {}}]) {
    assert.equal(history({...blocked, ...patch}, blockedWindow).ok, false);
    assert.deepEqual(checkWait(blockedWindow, {...blocked, ...patch}), [{}]);
  }
  for (const [evidence, run] of [[live, interrupted], [closed, repair]] as const) {
    assert.deepEqual(checkWait({...evidence, observed_at_ms: due - 1}, run), [held]);
    assert.deepEqual(checkWait(evidence, run), [{resume_todo_id: identity.todo_id}]);
    for (const mismatch of [{request_instance: "another"}, {identity: {}}, {automatic: false},
      {inspection: {...evidence.inspection, owner_matches: false}}]) {
      assert.deepEqual(checkWait({...evidence, ...mismatch}, run), [{}]);
    }
    assert.deepEqual(checkWait(evidence, {...run, turn_start_capability_hook_dispatch: {
      ...dispatch, uncertain_local_effects: true,
    }}), [held]);
  }
  assert.deepEqual(checkWait({...live, receipt}, interrupted), [{}]);
  assert.deepEqual(checkWait({...closed, receipt}, repair), [held]);
  assert.deepEqual(checkWait(closed, {...repair, replayed: true}), [{}]);
  assert.deepEqual(checkWait(closed, {...repair, agent_selection: {...gap.agent_selection, todo_id: "other"}}), [{}]);
  // Steering may replace one default poll, never the configured minimum or the journal.
  const early = {...observed, poll_interval_ms: 60000, observed_at_ms: Date.parse(stop) + 1};
  const steered = {...early, delivered_live_steer: true};
  assert.deepEqual(checkWait(steered, direct), [{...held, next_eligible_at_ms: due}]);
  const noFloor = signDecision({...choiceSource, automation_cadence_readback: {
    ...choiceSource.automation_cadence_readback, min_interval_minutes: 0, configuration_revision: 0,
    eligibility: {state: "unconfigured", reason: "unconfigured", eligible_now: null, next_eligible_at_ms: null},
  }});
  const outcomes = (controllerRequest({operation: "scheduled_followup", decision: noFloor, actor: identity,
    checks: [
      {execution: direct, stop_observation: early},
      {execution: direct, stop_observation: steered},
      {execution: waiting, stop_observation: steered},
      {execution: direct, stop_observation: {...steered, automatic: false}},
      {execution: direct, stop_observation: {...steered, inspection: null}},
      {execution: {...direct, replayed: true}, stop_observation: steered},
      {execution: {...direct, quota_slot_spend_count: 1}, stop_observation: steered},
      {execution: bound, stop_observation: {...steered, receipt: noDebit, inspection: window.inspection}},
    ]}).value as JsonObject).followups;
  assert.deepEqual(outcomes, [{...held, next_eligible_at_ms: Date.parse(stop) + 60000},
    {resume_todo_id: identity.todo_id}, {resume_todo_id: identity.todo_id}, {}, {}, {}, {},
    {...held, next_eligible_at_ms: Date.parse(stop) + 60000}]);
  assert.deepEqual(checkWait(observed, direct), [{resume_todo_id: identity.todo_id}]);
  assert.deepEqual(checkWait(observed), [{resume_todo_id: identity.todo_id}]);
  assert.deepEqual(checkWait({...observed, observed_at_ms: due - 1}, direct), [{...held, next_eligible_at_ms: due}]);
  for (const invalid of [{inspection: null}, {automatic: false}, {bound_todo: "other"}, {journal_host: "other"},
    {inspection: {...inspection, recorded_effects: {...zero, quota_spent: true}}}, {stop: "invalid"}]) {
    assert.deepEqual(checkWait({...observed, ...invalid}, direct), [{}]);
  }
  for (const patch of [{target: "old"}, {journal_host: "other"}, {transitions: []}, {stop: "02"}, {start: "01"}]) {
    assert.deepEqual(checkWait({...proof, ...patch}), [held]);
  }
  assert.deepEqual(checkWait({...proof, inspection: null}), [held]);
  assert.deepEqual(checkWait({...proof, inspection: {...inspection, recorded_effects: {...zero, quota_spent: true}}}), [held]);
  const gated = {...receipt, result_kind: "user_action_required"};
  assert.deepEqual(checkWait({...proof, receipt: gated}, {...waiting, receipt: gated, result_kind: gated.result_kind}), [held]);
  // The selector succeeded, then its worker failed. Only the separately
  // admitted task may proceed once both windows have elapsed.
  const refused = {...choiceReceipt, settlement_effect_id: binding.effect_id, failed_phase: "host_execute", completed_phases: []};
  const stopTime = "2026-01-01T00:00:00Z";
  const unclassified = {...makeChoiceCheck(null, legacyHostFailure).execution,
    host: {kind: "old", executable: "built-in"}, effects: zero, mode: "run_once",
    resume_turn_key: refused.turn_key, receipt: refused};
  const reviewed = {...observed, receipt: refused, host: unclassified.host, host_failure: legacyHostFailure,
    reviewed_todo: identity.todo_id, attempt: 1, has_result: false, has_attempted_effect: false,
    completed_phases: [], inspection: {...inspection, journal_status: "failed"}};
  assert.deepEqual(checkWait(reviewed, unclassified), [{resume_todo_id: identity.todo_id}]);
  for (const patch of [{reviewed_todo: null}, {reviewed_todo: "other"}, {automatic: false}, {target: "new"},
    {has_result: true}, {has_attempted_effect: true}, {observed_at_ms: due - 1}, {inspection: null}]) {
    assert.deepEqual(checkWait({...reviewed, ...patch}, unclassified), [held]);
  }
  assert.deepEqual(checkWait(reviewed, {...unclassified, error_code: "quota_exhausted"}), [held]);
  for (const failure of [hostFailure, legacyHostFailure, timeout]) {
    const reset = Date.parse(stopTime) + (failure === timeout ? 180_000 : 7200_000);
    const run = {...makeChoiceCheck(failure === timeout ? null : "quota_exhausted", failure).execution,
      host: {kind: "old", executable: "built-in"},
      effects: zero, mode: "run_once", resume_turn_key: refused.turn_key, receipt: refused, quota_reset_seconds: 7200};
    const observed = {...proof, stop: stopTime, target: "old", receipt: refused, host: run.host, automatic: true,
      host_failure: failure, observed_at_ms: reset, has_result: false, has_attempted_effect: false, attempt: 1,
      completed_phases: [], inspection: {...inspection, journal_status: "failed"}};
    assert.deepEqual(checkWait(observed, run), [{resume_todo_id: identity.todo_id}]);
    if (failure === hostFailure) {
      // A task selected before this invocation has no selector to replay.
      const worker: JsonObject = {...run};
      delete worker.agent_selection;
      const window = {...observed, bound_todo: identity.todo_id};
      assert.deepEqual(history(worker, window).value, {requires_window: true});
      assert.deepEqual(checkWait({...window, observed_at_ms: reset - 1}, worker), [{...held, next_eligible_at_ms: reset}]);
      assert.deepEqual(checkWait(window, worker), [{resume_todo_id: identity.todo_id}]);
      for (const bad of [{automatic: false}, {target: "other"}, {request_instance: "other"},
        {has_result: true}, {has_attempted_effect: true}, {inspection: {...window.inspection, owner_matches: false}},
        {inspection: {...window.inspection, recorded_effects: {...zero, state_written: true}}}]) {
        assert.equal(history(worker, {...window, ...bad}).ok, false);
        assert.deepEqual(checkWait({...window, ...bad}, worker), [{}]);
      }
    }
    const admission = {admitted: true, reserved: true, resumed: true, pre_model_admission: "managed_turn_only",
      reason: "resumed_unstarted_reservation", min_interval_minutes: 3, next_eligible_at_ms: Date.parse(stopTime) + 180_000};
    const cadence = {...choiceSource.automation_cadence_readback, eligibility: {state: "waiting",
      reason: "minimum_interval_wait", eligible_now: false, next_eligible_at_ms: admission.next_eligible_at_ms}};
    const reserved = {...run, admission, effects: {...zero, state_written: true}};
    const witness = {...observed, admission, cadence};
    assert.deepEqual(checkWait(witness, reserved), [{resume_todo_id: identity.todo_id}]);
    for (const bad of [{observed_at_ms: reset - 1}, {automatic: false}, {has_attempted_effect: true},
      {admission: null}, {cadence: null}, {cadence: {...cadence, agent_id: "other"}},
      {cadence: {...cadence, min_interval_minutes: 4}}, {cadence: {...cadence, eligibility: {
        ...cadence.eligibility, next_eligible_at_ms: reset + 1}}},
      {inspection: {...observed.inspection, recorded_effects: {...zero, state_written: true}}}])
      assert.deepEqual(checkWait({...witness, ...bad}, reserved), [held]);
    for (const bad of [{resumed: false}, {reserved: false}, {admitted: false}, {reason: "minimum_interval_wait"}]) {
      const inconsistent = {...admission, ...bad};
      assert.deepEqual(checkWait({...witness, admission: inconsistent}, {...reserved, admission: inconsistent}), [held]);
    }
    for (const bad of [{admission: null}, {effects: zero}, {turn_start_capability_hook_dispatch: dispatch}])
      assert.deepEqual(checkWait(witness, {...reserved, ...bad}), [held]);
    if (failure === timeout) {
      const after = (elapsed: number) => (controllerRequest({operation: "scheduled_followup", decision: noFloor,
        actor: identity, checks: [{execution: {...run, error_code: "idle_timeout"}, stop_observation: {
          ...observed, poll_interval_ms: 1000, observed_at_ms: Date.parse(stopTime) + elapsed,
        }}]}).value as JsonObject).followups;
      assert.deepEqual(after(4999), [held]);
      assert.deepEqual(after(5000), [{resume_todo_id: identity.todo_id}]);
      for (const bad of [{...timeout, retry: {...timeout.retry, backoff_seconds: 0}},
        {...timeout, attempt: 2}, {...timeout, retryable: false}, {...timeout, kind: "unknown"}]) {
        assert.deepEqual(checkWait({...observed, host_failure: bad, attempt: bad.attempt}, {...run, host_failure: bad}), [held]);
      }
      assert.deepEqual(checkWait(observed, {...run, error_code: "quota_exhausted"}), [held]);
      assert.deepEqual(checkWait({...observed, target: "new", transitions: [
        {source: "old", target: "new", at: "2026-01-01T00:01:00Z"}], start: "2026-01-01T00:02:00Z"}, run), [held]);
    }
    const readback = {ok: true, state_written: true, todo_write_performed: false};
    const hook = {schema_version: "loopx_turn_start_capability_hook_result_v0", phase: "turn_start",
      status: "observed", local_private_state_mutated: true, external_writes_performed: false, readback};
    const local = {...run, effects: {...zero, state_written: true}, turn_start_capability_hook_dispatch:
      {...dispatch, failures: [], invoked_count: 1, registered_count: 1, results: [hook]}};
    assert.deepEqual(checkWait(observed, local), [{resume_todo_id: identity.todo_id}]);
    assert.deepEqual(checkWait({...observed, observed_at_ms: reset - 1}, local), [held]);
    assert.deepEqual(checkWait(observed, {...local, effects: zero}), [held]);
    readback.todo_write_performed = true;
    assert.deepEqual(checkWait(observed, local), [held]);
    for (const bad of [{observed_at_ms: reset - 1}, {automatic: false}, {has_result: true}, {has_attempted_effect: true},
      {attempt: 2}, {journal_host: "another"}, {target: "another", transitions: []}, {request_instance: "wrong"},
      {inspection: {...observed.inspection, recorded_effects: {...zero, state_written: true}}}])
      assert.deepEqual(checkWait({...observed, ...bad}, run), [held]);
    for (const bad of [{turn_start_capability_hook_dispatch: dispatch}, {resume_turn_key: "wrong"},
      {settlement_result: {ok: true}}, {effects: {...zero, scheduler_acknowledged: true}}])
      assert.deepEqual(checkWait(observed, {...run, ...bad}), [held]);
  }
  // The work host ran, but its response never passed the result contract.
  // A fresh bound window may reassess the work, never reuse the invalid reply.
  const invalid = {...refused, result_kind: "validation_failed", failed_phase: "validation",
    completed_phases: ["host_execute", "typed_result"]};
  const {host_failure: _unusedFailure, ...priorChoice} = makeChoiceCheck(null, hostFailure).execution;
  const rejected = {...priorChoice, host: {kind: "old", executable: "built-in"}, result_kind: invalid.result_kind,
    effects: zero, mode: "run_once", resume_turn_key: invalid.turn_key, receipt: invalid,
    validation_stage: "host_result_contract"};
  const rejectedProof = {...observed, receipt: invalid, host: rejected.host, attempt: 1,
    completed_phases: invalid.completed_phases, validation_stage: rejected.validation_stage,
    has_result: false, has_attempted_effect: false, inspection: {...inspection, journal_status: "failed"}};
  assert.deepEqual(checkWait(rejectedProof, rejected), [{resume_todo_id: identity.todo_id}]);
  // A directly assigned worker has no selector. Its own binding and journal
  // must qualify both the original slot and a fresh nomination.
  const {agent_selection: _selector, ...directFailure} = rejected;
  const directProof = {...rejectedProof, bound_todo: identity.todo_id};
  assert.deepEqual(history(directFailure, directProof).value, {requires_window: true});
  assert.deepEqual(checkWait(directProof, directFailure), [{resume_todo_id: identity.todo_id}]);
  assert.deepEqual(checkWait({...directProof, observed_at_ms: due - 1}, directFailure),
    [{exclude_todo_id: identity.todo_id, next_eligible_at_ms: due}]);
  for (const patch of [{automatic: false}, {has_attempted_effect: true}, {has_result: true},
    {bound_todo: "other"}, {request_instance: "wrong"}, {attempt: 2}, {journal_host: "other"},
    {inspection: {...directProof.inspection, recorded_effects: {...zero, quota_spent: true}}}]) {
    const mismatched = {...directProof, ...patch};
    assert.equal(history(directFailure, mismatched).ok, false);
    assert.deepEqual(checkWait(mismatched, directFailure), [{}]);
  }
  for (const patch of [{replayed: true}, {quota_slot_spend_count: 1}, {validation_stage: "task_postcondition"},
    {effects: {...zero, scheduler_acknowledged: true}}, {settlement_result: {}}, {turn_start_capability_hook_dispatch: dispatch}]) {
    assert.equal(history({...directFailure, ...patch}, directProof).ok, false);
    assert.deepEqual(checkWait(directProof, {...directFailure, ...patch}), [{}]);
  }
  for (const bad of [{observed_at_ms: due - 1}, {attempt: 2}, {automatic: false}, {has_result: true},
    {has_attempted_effect: true}, {validation_stage: "task_postcondition"}, {task_validation: {}},
    {host_failure: hostFailure}, {request_instance: "wrong"}, {journal_host: "another"},
    {inspection: {...rejectedProof.inspection, recorded_effects: {...zero, state_written: true}}}])
    assert.deepEqual(checkWait({...rejectedProof, ...bad}, rejected), [held]);
  for (const bad of [{error_code: "quota_exhausted"}, {settlement_result: {}}, {validation: {ok: false}},
    {turn_start_capability_hook_dispatch: dispatch}, {resume_turn_key: "wrong"}])
    assert.deepEqual(checkWait(rejectedProof, {...rejected, ...bad}), [held]);
  const choiceRes = controllerRequest({
    operation: "scheduled_followup",
    decision: choiceDecision,
    actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
    checks: [
      {execution: gap}, {execution: gap, stop_observation: {...switched, transitions: []}},
      {execution: gap, stop_observation: {...switched, journal: "unknown"}},
      {execution: gap, stop_observation: {source: "old", target: "old"}},
      {execution: gap, stop_observation: {...switched, target: "old"}},
      {execution: gap, stop_observation: switched},
      makeChoiceCheck("quota_exhausted", hostFailure),
      makeChoiceCheck("quota_exhausted", legacyHostFailure),
      makeChoiceCheck("runtime_error", legacyHostFailure),
      makeChoiceCheck("quota_exhausted", {schema_version: "loopx_turn_host_failure_v0", kind: "contract_rejected", attempt: 1, retryable: false}),
    ],
  });
  assert.equal(choiceRes.ok, true);
  assert.deepEqual((choiceRes.value as JsonObject).followups, [
    {}, {}, {}, {}, {},
    {exclude_todo_id: identity.todo_id},
    {exclude_todo_id: identity.todo_id},
    {exclude_todo_id: identity.todo_id},
    {},
    {},
  ]);
});

test("wake inventory only narrows claims, including blocked summaries, duplicate and dependent rows", () => {
  const row = (todo_id: string, extra: JsonObject = {}) => ({
    todo_id, claimed_by: "worker", task_class: "advancement_task", status: "open",
    priority: "P2", created_at: "2026-01-01", ...extra,
  });
  const rows = [
    row("primary"), row("later"), row("next", {priority: "P0"}), row("first", {created_at: "2025-12-01"}),
    row("blocked"), row("held", {depends_on: ["blocked"]}), row("foreign", {claimed_by: "elsewhere"}),
    row("completed", {status: "done"}), row("free", {depends_on: ["completed"]}),
    row("ambiguous"), row("ambiguous", {status: "done"}), row("pending", {depends_on: [{todo_id: "ambiguous"}]}),
    row("reserved", {target_key: "cadence_report"}), row("not-ready", {resume_ready: false}), row("unclaimed", {claimed_by: ""}),
    row("guarded", {goal_acceptance_guard: {allowed: false}}), row("done", {done: true}),
    row("conditional", {resume_when: "todo_done:todo_other"}), row("followup", {target_key: "followup_watch"}),
    row("report", {action_kind: "generate_periodic_report"}), row("watch", {task_class: "continuous_monitor"}),
  ];
  const scope = {selected: "primary", reserved_prefixes: ["cadence_", "followup_"],
    summary: {deferred_resume_candidates: ["blocked"]}};
  const initial = continuationInventory(rows, "worker", scope);
  assert.deepEqual(initial.candidate_ids, ["primary", "next", "first", "free", "later"]);
  assert.deepEqual(continuationInventory(rows, "worker", {...scope, selected: "watch"}).candidate_ids,
    ["watch", "next", "first", "free", "later", "primary"]);
  const history = Array.from({length: 1000}, (_, i) => row("past" + i, {status: "done"}));
  const longer = continuationInventory([...history, ...rows], "worker", scope);
  assert.deepEqual(longer.candidate_ids, initial.candidate_ids);
  assert.deepEqual(longer.todos, initial.todos);
  assert.notEqual(longer.snapshot, initial.snapshot);
  assert.deepEqual(continuationInventory([...history, ...rows, row("completed")], "worker", scope).candidate_ids,
    ["primary", "next", "first", "later"]);
});

test("only independent same-task progress can supersede a verified unspent host failure", () => {
  const request_instance = "fixture-instance", binding = settlementIdentityPayload({...identity, turn_instance_id: request_instance});
  const base = {schema_version: "loopx_turn_execution_v0", execution_mode: "isolated-headless", dry_run: false, replayed: false};
  const receipt = {schema_version: "loopx_turn_receipt_validation_v0", ok: true, turn_key: "failed", lineage: identity,
    status: "failed", result_kind: "host_failure", settlement_effect_id: binding.effect_id,
    commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false}};
  const zero = {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", journal_consistent: true, replay_legal: true,
    journal_status: "failed", owner_matches: true, goal_matches: true, turn_key_matches: true, recorded_effects: zero};
  const stop_observation = {turn_key: receipt.turn_key, request_instance, receipt, identity: binding, inspection};
  const execution = {...base, ok: false, status: "failed", result_kind: "host_failure", receipt,
    error_code: "quota_exhausted", host_failure: {kind: "quota_exhausted"}, quota_slot_spend_count: 0,
    effects: {...zero, state_written: true}, agent_selection: {host_invoked: true, todo_id: identity.todo_id}};
  const progress = {...base, ok: true, status: "committed", result_kind: "validated_progress",
    receipt: {schema_version: receipt.schema_version, ok: true, status: "committed", result_kind: "validated_progress",
      lineage: identity, turn_key: "later", settlement_effect_id: "new"},
    effects: {host_invoked: true, state_written: true, quota_spent: true}, scheduler: {completed: true},
    settlement_result: {ok: true, receipts: ["validation", "durable_writeback", "quota_spend"].map(
      step_kind => ({step_kind, status: "committed", effect_id: "new"}))}};
  const edge = {source: "a", target: "b", at: "02"};
  const check = (patch: JsonObject) => controllerRequest({
    operation: "direct_progress", actor: identity, todo_id: identity.todo_id, execution, progress, stop_observation,
    stop: "01", start: "02", end: "03", upper: "04", source: "a", target: "b", transitions: [edge], indexed: true, ...patch,
  }).value;
  assert.deepEqual(check({}), {eligible: true});
  const host = {kind: "a", executable: "built-in"};
  const timeout = {schema_version: "loopx_turn_host_failure_v0", kind: "executor_timeout", attempt: 1,
    retryable: true, retry: {strategy: "same_configuration", max_attempts: 2, backoff_seconds: 5}};
  const failed = {...receipt, completed_phases: [], failed_phase: "host_execute"};
  const observed = {...stop_observation, receipt: failed, host, host_failure: timeout, attempt: 1,
    completed_phases: [], has_result: false, has_attempted_effect: false};
  const prior = {...execution, receipt: failed, host, mode: "run_once", resume_turn_key: failed.turn_key,
    error_code: null, host_failure: timeout};
  const recovered = {execution: prior, stop_observation: observed, target: "a", transitions: []};
  assert.deepEqual(check(recovered), {eligible: true});
  // A host may have run. Retiring a stale selection must never grant a retry.
  const unknown = {schema_version: timeout.schema_version, kind: "unknown", attempt: 1, retryable: false};
  const unresolved = {...prior, host_failure: unknown};
  const journal = {...observed, host_failure: unknown};
  const retired = {execution: unresolved, stop_observation: journal};
  assert.deepEqual(check(retired), {eligible: true});
  for (const invalid of [{...unknown, retryable: true}, {...unknown, kind: "auth_failed"}, {kind: "unknown"}]) {
    assert.deepEqual(check({execution: {...unresolved, host_failure: invalid},
      stop_observation: {...journal, host_failure: invalid}}), {eligible: false});
  }
  assert.deepEqual(check({...retired, target: "a", transitions: []}), {eligible: true});
  for (const bad of [
    {progress: undefined}, {indexed: false}, {transitions: []}, {start: "01"},
    {execution: {...unresolved, error_code: "quota_exhausted"}},
    {execution: {...unresolved, host_failure: {...unknown, retryable: true}}},
    {stop_observation: {...journal, has_attempted_effect: true}},
    {stop_observation: {...journal, inspection: {...inspection, recorded_effects: {...zero, state_written: true}}}},
    {progress: {...progress, receipt: {...progress.receipt, turn_key: failed.turn_key}}},
    {progress: {...progress, receipt: {...progress.receipt, lineage: {...identity, todo_id: "other"}}}},
    {progress: {...progress, replayed: true}},
  ]) assert.deepEqual(check({...retired, ...bad}), {eligible: false});
  const malformed = {...timeout, retryable: false};
  for (const bad of [
    {execution: {...prior, host_failure: malformed}, stop_observation: {...observed, host_failure: malformed}},
    {stop_observation: {...observed, has_attempted_effect: true}},
    {stop_observation: {...observed, has_result: true}},
    {stop_observation: {...observed, attempt: 2}},
    {stop_observation: {...observed, host_failure: {kind: "unknown"}}},
    {execution: {...prior, host_failure: {kind: "unknown"}}},
    {execution: {...prior, agent_selection: undefined}},
    {execution: {...prior, quota_slot_spend_count: 1}},
    {progress: {...progress, replayed: true}},
    {progress: {...progress, receipt: {...progress.receipt, lineage: {...identity, todo_id: "other"}}}},
  ]) assert.deepEqual(check({...recovered, ...bad}), {eligible: false});
  for (const bad of [
    {transitions: []}, {transitions: [{...edge, at: "01"}]}, {transitions: [{...edge, source: "other"}]},
    {start: "01"}, {upper: "02"}, {stop_observation: null}, {progress: {...progress, replayed: true}},
    {execution: {...execution, result_kind: "user_action_required"}}, {execution: {...execution, quota_slot_spend_count: 1}},
    {stop_observation: {...stop_observation, inspection: {...inspection, recorded_effects: {...zero, quota_spent: true}}}},
    {progress: {...progress, receipt: {...progress.receipt, lineage: {...identity, todo_id: "other"}}}},
  ]) assert.deepEqual(check(bad), {eligible: false});
});

test("continuation uses the checked Quota route and retains only the reviewed task", () => {
  const request = input("replan_required");
  const decision = request.decision as JsonObject;
  const receipt = {...request.receipt as JsonObject, status: "committed"};
  const budget = {lineage: identity, max_turns: "2", completed_turns: "1"};
  const eligible = (patch: JsonObject = {}, change: JsonObject = {}) => {
    const response = controllerRequest({...request, operation: "progress_continuation", receipt, budget,
      decision: {...decision, ...patch}, ...change});
    return (response.value as JsonObject | undefined)?.eligible === true;
  };
  assert.equal(eligible(), true);
  assert.equal(eligible({}, {budget: request.budget}), false);
  assert.equal(eligible({}, {predecessor_turn_key: "other"}), false);
  assert.equal(eligible({}, {receipt: {...receipt, status: "stopped"}}), false);
  assert.equal(eligible({user: {action_required: true}}), false);
  assert.equal(eligible({action_signature: {matches: false}}), false);
  assert.equal(eligible({action: {...decision.action as JsonObject,
    selected_todo: {todo_id: identity.todo_id, claimed_by: "peer"}}}), false);
  const blocked = {writeback: {turn_binding_required: true}};
  assert.equal(eligible(blocked), false);
  assert.equal(eligible(blocked, {preparation: identity}), true);
  assert.equal(eligible(blocked, {preparation: {...identity, todo_id: "other"}}), false);
});
