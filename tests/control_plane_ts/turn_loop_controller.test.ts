import assert from "node:assert/strict";
import test from "node:test";
import { settlementIdentityPayload } from "../../loopx/control_plane/effect_program.ts";
import {
  COMPLETE_TURN_DECISION_VERSION,
  COMPLETE_TURN_HASH_CODEC,
  completeSourceHash,
} from "../../loopx/control_plane/quota/turn_envelope_codec.ts";
import { controllerRequest } from "../../loopx/control_plane/turn_driver/loop_controller.ts";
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

test("progress history checks every slot and binds the latest receipt to the same Todo", () => {
  const result_kind = "validated_progress";
  const status = "committed";
  const make = (id: string) => ({
    schema_version: "loopx_turn_execution_v0", result_kind, status,
    receipt: {schema_version: "loopx_turn_receipt_validation_v0", result_kind, status, ok: true,
      turn_key: id, settlement_effect_id: id, lineage: identity},
    effects: {state_written: true, quota_spent: true}, scheduler: {completed: true},
    settlement_result: {ok: true, receipts: ["validation", "durable_writeback", "quota_spend"].map(
      step_kind => ({step_kind, status, effect_id: id}))},
  });
  const first = make("start"), last = make("end");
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
  // A verified unspent wait diverted by a delivered live steer is resumable while budget remains,
  // stays legal as an earlier slot after a subsequent committed step, and fails closed once budget is exhausted.
  const steeredRun = {...run, live_steered_diversion: true};
  const steeredRes = controllerRequest({
    operation: "progress_history",
    executions: [steeredRun],
    stop_observation: proof,
    budget: {lineage: identity, max_turns: "2", completed_turns: "1"},
  });
  assert.equal(steeredRes.ok, true);
  assert.equal((steeredRes.value as JsonObject).resumable_live_steered_wait, true);
  assert.equal((steeredRes.value as JsonObject).exhausted, false);
  const steeredExhausted = controllerRequest({
    operation: "progress_history",
    executions: [steeredRun],
    stop_observation: proof,
    budget: {lineage: identity, max_turns: "1", completed_turns: "1"},
  });
  assert.equal(steeredExhausted.ok, true);
  assert.equal((steeredExhausted.value as JsonObject).resumable_live_steered_wait, true);
  assert.equal((steeredExhausted.value as JsonObject).exhausted, true);
  const nextBinding = settlementIdentityPayload({...identity, turn_instance_id: request_instance + ".next"});
  const committedNext = {
    schema_version: "loopx_turn_execution_v0", result_kind: "validated_progress", status: "committed",
    receipt: {
      schema_version: "loopx_turn_receipt_validation_v0", result_kind: "validated_progress",
      status: "committed", ok: true, turn_key: "fixture-committed-next",
      settlement_effect_id: nextBinding.effect_id, lineage: identity,
    },
    effects: {state_written: true, quota_spent: true},
    scheduler: {completed: true},
    settlement_result: {
      ok: true,
      receipts: ["validation", "durable_writeback", "quota_spend"].map(
        step_kind => ({step_kind, status: "committed", effect_id: nextBinding.effect_id}),
      ),
    },
  };
  const chainAfterSteer = controllerRequest({
    operation: "progress_history",
    executions: [steeredRun, committedNext],
    live_steered_stop_observations: {[receipt.turn_key]: proof},
    budget: {lineage: identity, max_turns: "3", completed_turns: "2"},
  });
  assert.equal(chainAfterSteer.ok, true);
  assert.equal((chainAfterSteer.value as JsonObject).resumable_live_steered_wait, undefined);
  assert.equal((chainAfterSteer.value as JsonObject).exhausted, false);
  // Ordinary non-steered wait in an earlier slot remains strictly rejected.
  const ordinaryChain = controllerRequest({
    operation: "progress_history",
    executions: [run, committedNext],
    live_steered_stop_observations: {[receipt.turn_key]: proof},
    budget: {lineage: identity, max_turns: "3", completed_turns: "2"},
  });
  assert.equal(ordinaryChain.ok, false);
  // user_action_required is never resumable even if live_steered_diversion is set.
  const userGateSteered = {
    ...steeredRun,
    result_kind: "user_action_required",
    receipt: {...receipt, result_kind: "user_action_required"},
  };
  const gateRes = controllerRequest({
    operation: "progress_history",
    executions: [userGateSteered],
    stop_observation: {...proof, receipt: userGateSteered.receipt},
    budget: {lineage: identity, max_turns: "2", completed_turns: "1"},
  });
  assert.equal(gateRes.ok, true);
  assert.equal((gateRes.value as JsonObject).resumable_live_steered_wait, undefined);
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

  const choiceDecision = signDecision({
    ok: true,
    goal_id: identity.goal_id,
    agent_id: identity.agent_id,
    agent_identity: {agent_id: identity.agent_id},
    should_run: true,
    effective_action: "normal_run",
    selected_todo: {todo_id: identity.todo_id},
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
    automation_cadence_readback: {eligibility: {eligible_now: true}},
  });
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
  const choiceRes = controllerRequest({
    operation: "scheduled_followup",
    decision: choiceDecision,
    actor: {goal_id: identity.goal_id, agent_id: identity.agent_id},
    checks: [
      makeChoiceCheck("quota_exhausted", hostFailure),
      makeChoiceCheck("quota_exhausted", legacyHostFailure),
      makeChoiceCheck("runtime_error", legacyHostFailure),
      makeChoiceCheck("quota_exhausted", {schema_version: "loopx_turn_host_failure_v0", kind: "contract_rejected", attempt: 1, retryable: false}),
    ],
  });
  assert.equal(choiceRes.ok, true);
  assert.deepEqual((choiceRes.value as JsonObject).followups, [
    {exclude_todo_id: identity.todo_id},
    {exclude_todo_id: identity.todo_id},
    {},
    {},
  ]);
});
