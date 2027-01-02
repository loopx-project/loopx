import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {quotaCooldownSeconds, replanFollowup, resolveQuotaRunDecision} from "../../loopx/control_plane/quota/run_decision.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/quota_run_decision.json", import.meta.url), "utf8"));
for (const scenario of fixture.cases) {
  test(scenario.name, () => {
    assert.deepEqual(resolveQuotaRunDecision({...fixture.base_facts, ...scenario.facts}),
      {...fixture.base_result, ...scenario.expected});
  });
}

const owned = {todo_id: "chosen", task_class: "advancement_task", status: "open", agent_id: "a", claimed_by: "a"};

test("periodic work requires a scoped native validator on the chosen agent's task and complete triggers", () => {
  for (const [facts, expected] of [
    [{}, true],
    [{native_validation_scope: "selected_todo", candidate: owned}, true],
    [{native_validation_scope: "selected_todo", candidate: owned, completion_validation_required: true}, true],
    [{native_validation_scope: "selected_todo", candidate: {...owned, claimed_by: "b"}}, false],
    [{native_validation_scope: "selected_todo", candidate: {...owned, claimed_by: null}}, false],
    [{native_validation_scope: "selected_todo", candidate: {...owned, agent_id: "", claimed_by: ""}}, false],
    [{native_validation_scope: "selected_todo", completion_validation_required: true}, false],
    [{native_validation_scope: "selected_todo"}, false],
    [{native_validation_scope: "selected_todo", completion_validation_required: "true"}, false],
    [{native_validation_scope: "all", completion_validation_required: true}, false],
    [{native_validation_scope: "unknown"}, false],
    [{trigger_count: 2}, false],
    [{trigger_count: 2, omitted_trigger_kind_counts: {typed_progress_repeat: 1}}, false],
  ] as [JsonObject, boolean][]) {
    const result = resolveQuotaRunDecision({...fixture.base_facts, replan_required: true, replan_applies: true,
      periodic_replan_work: {
        requested: "chosen", bound: null, phase: null, binding: null, receipt_action: null,
        candidate: {todo_id: "chosen", task_class: "advancement_task", status: "open"},
        lane: "advancement_task", monitor_only: false, triggers: [{kind: "periodic_review_due"}],
        replan_obligation_id: "current", ...facts,
      }});
    assert.equal(result.normal_delivery_allowed, expected, JSON.stringify(facts));
    assert.equal(result.replan_decision_allowed, !expected);
  }
});

test("periodic replan work resumes only for the same receipt obligation", () => {
  const work = {
    bound: "chosen", phase: "open", binding: "heartbeat_receipt",
    candidate: {todo_id: "chosen", task_class: "advancement_task", status: "open"},
    lane: "advancement_task", monitor_only: false, triggers: [{kind: "periodic_review_due"}],
    receipt_action: "normal_run", receipt_delivery: true, replan_obligation_id: "current",
  };
  for (const id of ["current", "previous", null]) {
    const result = resolveQuotaRunDecision({...fixture.base_facts, replan_required: true, replan_applies: true,
      periodic_replan_work: {...work, receipt_replan_obligation_id: id}});
    assert.equal(result.normal_delivery_allowed, id === "current");
    assert.equal(result.replan_decision_allowed, id !== "current");
  }
});

test("direct Turn launch needs the current open task and its explicit delivery grant", () => {
  const work = {
    bound: "chosen", phase: "open", binding: null,
    candidate: {todo_id: "chosen", task_class: "advancement_task", status: "open"},
    lane: "advancement_task", monitor_only: false, triggers: [{kind: "periodic_review_due"}],
    receipt_action: "turn_run_once", receipt_delivery: true, replan_obligation_id: "current",
    receipt_replan_obligation_id: "current", lease_required: true, claim_epoch: 1,
  };
  const launch = (patch: JsonObject, pending = false) => resolveQuotaRunDecision({...fixture.base_facts,
    replan_required: true, replan_applies: true, replan_execution_pending: pending,
    periodic_replan_work: {...work, ...patch}});
  assert.equal(launch({}).normal_delivery_allowed, true);
  const managed = {native_validation_scope: "selected_todo", candidate: owned};
  assert.equal(launch(managed).normal_delivery_allowed, true);
  assert.equal(launch({...managed, candidate: {...owned, claimed_by: "b"}}).normal_delivery_allowed, false);
  assert.equal(launch({...managed, receipt_delivery: false}).normal_delivery_allowed, false);
  assert.equal(launch(managed, true).normal_delivery_allowed, false);
  for (const patch of [{receipt_delivery: null}, {receipt_delivery: false}, {receipt_delivery: "true"},
    {receipt_replan_obligation_id: "earlier"}, {bound: "other"}, {phase: "settlement_pending"},
    {native_validation_scope: "all"}, {native_validation_scope: "selected_todo"}, {trigger_count: 2}, {binding: "heartbeat_receipt"}, {receipt_action: "normal_run"},
    {triggers: [{kind: "periodic_review_due"}, {kind: "stagnation"}]}]) {
    assert.equal(launch(patch).normal_delivery_allowed, false, JSON.stringify(patch));
  }
  assert.equal(launch({}, true).normal_delivery_allowed, false);
});

test("malformed admission facts cannot manufacture a runnable decision", () => {
  for (const patch of [{normal_delivery_allowed: "true"}, {replan_applies: null},
    {workspace_guard: "not a guard"}, {quota_focus_wait: 1}, {reason: null},
    {task_orchestration_lane_count: -1}, {task_orchestration_lane_count: 1.5},
    {quota_allowed_slots: "-1"}, {quota_spent_slots: "1.5"}, {quota_spent_slots: 1}]) {
    assert.throws(() => resolveQuotaRunDecision({...fixture.base_facts, ...patch} as JsonObject));
  }
});

for (const state of ["throttled", "focus_wait", "waiting", "eligible"]) {
  test(`fresh replan cannot exceed its compute window under ${state}`, () => {
    const result = resolveQuotaRunDecision({...fixture.base_facts, state,
      replan_required: true, replan_applies: true,
      quota_allowed_slots: "1", quota_spent_slots: "1"});
    assert.equal(result.should_run, false);
    assert.equal(result.replan_decision_allowed, false);
    assert.equal(result.normal_delivery_allowed, false);
    assert.equal(result.effective_action, "throttled_skip");
  });
}

test("quota boundaries retain integer precision and admit only remaining allowance", () => {
  const facts = {...fixture.base_facts, replan_required: true, replan_applies: true,
    quota_allowed_slots: "9007199254740993", quota_spent_slots: "9007199254740992"};
  assert.equal(resolveQuotaRunDecision(facts).replan_decision_allowed, true);
  assert.equal(resolveQuotaRunDecision({...facts,
    quota_spent_slots: "9007199254740993"}).should_run, false);
});

for (const scenario of [
  {
    name: "adaptive counts child lanes",
    laneCount: 2,
    contract: {execution_state: "ready", mode: "adaptive"},
    expected: {omit_current_agent_next_action: true, kind: "task_orchestration",
      route_decision: "coordinate_task_bundle", reason: "task-scoped coordinator may spawn admitted child lanes",
      peer_lane_count: 2},
  },
  {
    name: "peer coordinator counts peer lanes",
    laneCount: 1,
    contract: {execution_state: "", mode: "task_scoped_peer"},
    expected: {omit_current_agent_next_action: true, kind: "task_orchestration",
      route_decision: "coordinate_task_bundle",
      reason: "task-scoped coordinator must activate/resume eligible peer lanes", peer_lane_count: 1},
  },
  {
    name: "waiting coordinator has no override",
    laneCount: 0,
    contract: {execution_state: "waiting", mode: "adaptive"},
    expected: null,
  },
]) {
  test(`task route hint: ${scenario.name}`, () => {
    const decision = resolveQuotaRunDecision({...fixture.base_facts,
      task_orchestration_lane_count: scenario.laneCount,
      task_orchestration_contract: scenario.contract});
    assert.deepEqual(decision.goal_route_hint_override, scenario.expected);
  });
}

test("Quota distinguishes new replan evidence from quiet waits and repeated rejections", () => {
  const decision = {
    effective_action: "autonomous_replan_required", should_run: true, scheduler_hint: {action: "run_now"},
    autonomous_replan_obligation: {obligation_id: "o", replan_context: {context_id: "new"}},
    replan_action_packet: {obligation_id: "o", stride_control: {
      reference_context_id: "new", reference_obligation_id: "o",
    }},
  };
  const rejected = {obligation: "o", deliveredObligation: "o", context: "old", deliveredContext: "old"};
  assert.deepEqual(replanFollowup(decision, 1, rejected), {recheck_after_seconds: 0});
  assert.deepEqual(replanFollowup(decision, 1, null), {recheck_after_seconds: 60});
  for (const prior of [null, rejected]) {
    assert.deepEqual(replanFollowup(decision, 2, prior), {recheck_after_seconds: 120});
    assert.deepEqual(replanFollowup(decision, 12, prior), {recheck_after_seconds: 3600});
    for (const n of [0, null, 1.2, Number.MAX_SAFE_INTEGER + 1]) {
      assert.deepEqual(replanFollowup(decision, n, prior), {});
    }
    for (const patch of [{should_run: false}, {effective_action: "normal_run"}, {scheduler_hint: {action: "wait"}}]) {
      assert.deepEqual(replanFollowup({...decision, ...patch}, 1, prior), {});
    }
  }
  for (const patch of [{context: "new", deliveredContext: "new"}, {context: "", deliveredContext: ""},
    {deliveredContext: "other"}, {obligation: "other"}, {deliveredObligation: "other"}]) {
    assert.deepEqual(replanFollowup(decision, 1, {...rejected, ...patch}), {});
  }
  const id = "a".repeat(64), pendingDelegation = id + ":2";
  const same = {...rejected, context: "new", deliveredContext: "new", pendingDelegation};
  for (const priorDelegation of [null, id + ":1", "b".repeat(64) + ":2"]) {
    const prior = {...same, priorDelegation};
    assert.deepEqual(replanFollowup(decision, 1, prior), {recheck_after_seconds: 0});
    assert.deepEqual(replanFollowup(decision, 2, prior), {recheck_after_seconds: 120});
    assert.deepEqual(replanFollowup({...decision, should_run: false}, 1, prior), {});
    assert.deepEqual(replanFollowup(decision, 1, {...prior, deliveredObligation: "other"}), {});
  }
  for (const priorDelegation of [undefined, pendingDelegation, id + ":3", "invalid"]) {
    assert.deepEqual(replanFollowup(decision, 1, {...same, priorDelegation}), {});
  }
  for (const missing of [undefined, null, id + ":0", "unverified"]) {
    assert.deepEqual(replanFollowup(decision, 1, {...same, priorDelegation: null, pendingDelegation: missing}), {});
  }
  const second = "b".repeat(64) + ":1";
  const both = [pendingDelegation, second];
  const compare = (prior: unknown, current: unknown) =>
    replanFollowup(decision, 2, {...same, priorDelegation: prior, pendingDelegation: current});
  assert.deepEqual(compare(pendingDelegation, both), {recheck_after_seconds: 120});
  assert.deepEqual(compare([id + ":1", second], [second, pendingDelegation]), {recheck_after_seconds: 120});
  assert.deepEqual(compare(both, [second, pendingDelegation]), {});
  assert.deepEqual(compare(both, second), {});
  assert.deepEqual(compare(both, [second, id + ":1"]), {});
  for (const bad of [[], [second, "bad"], [second, second], [second, "b".repeat(64) + ":2"]]) {
    assert.deepEqual(compare(bad, both), {});
    assert.deepEqual(compare(pendingDelegation, bad), {});
  }
  assert.deepEqual(replanFollowup(decision, 1, null, 600), {recheck_after_seconds: 600});
  assert.deepEqual(replanFollowup(decision, 4, null, 600), {recheck_after_seconds: 600});
  assert.deepEqual(replanFollowup(decision, 5, null, 600), {recheck_after_seconds: 960});
  assert.deepEqual(replanFollowup(decision, 8, null, 600), {recheck_after_seconds: 3600});
});

test("quotaCooldownSeconds honors clamped explicit reset seconds and exponential fallback backoff", () => {
  assert.equal(quotaCooldownSeconds({quota_reset_seconds: 14400}, 1), 14400);
  assert.equal(quotaCooldownSeconds({quota_reset_seconds: 120}, 1), 600);
  assert.equal(quotaCooldownSeconds({quota_reset_seconds: 99999}, 1), 18000);
  assert.equal(quotaCooldownSeconds({}, 1), 600);
  assert.equal(quotaCooldownSeconds({}, 2), 1200);
  assert.equal(quotaCooldownSeconds({}, 3), 2400);
  assert.equal(quotaCooldownSeconds({}, 4), 3600);
  assert.equal(quotaCooldownSeconds({}, 9), 3600);
});
