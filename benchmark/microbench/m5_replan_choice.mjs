// Offline M5 companion. Exercise the production TS policy, without a provider or a model.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {resolveQuotaRunDecision} from "../../loopx/control_plane/quota/run_decision.ts";
import {performance} from "node:perf_hooks";
import {settlementIdentityPayload} from "../../loopx/control_plane/effect_program.ts";
import {projectRecordedPeriodicReviews} from "../../loopx/control_plane/work_items/replan_context.ts";
import {projectReplanSemantics} from "../../loopx/control_plane/work_items/replan_semantics.ts";

const due = {kind: "periodic_review_due"};
const stall = {kind: "typed_progress_repeat"};
const todo = "todo_sum";
const point = {
  obligation_id: "replan-1111111111111111", triggers: [due],
  replan_context: {context_id: "replan-context-" + "1".repeat(24)},
};
const requirements = (obligation, admitted = true) => projectReplanSemantics({
  operation: "requirements", obligation, normal_delivery_allowed: admitted,
});
// Keep the candidate fixed. A separate governance validator or an additional
// stall must preempt ordinary work, even if a cadence checkpoint is due.
const {base_facts} = JSON.parse(readFileSync(
  new URL("../../tests/control_plane_ts/fixtures/quota_run_decision.json", import.meta.url), "utf8"));
const routes = [];
const selected = {native_validation_scope: "selected_todo", completion_validation_required: true};
const launch = {bound: todo, phase: "open", receipt_action: "turn_run_once", receipt_delivery: true,
  receipt_replan_obligation_id: point.obligation_id};
for (const [name, triggers, facts, exhausted, expected] of [
  ["ordinary", [], {}, false, "normal_run"],
  ["cadence", [due], {}, false, "normal_run"],
  ["selected", [due], selected, false, "normal_run"],
  ["launch", [due], {...selected, ...launch}, false, "normal_run"],
  ["no-grant", [due], {...selected, ...launch, receipt_delivery: false}, false, "autonomous_replan_required"],
  ["undeclared", [due], {...selected, completion_validation_required: false}, false, "autonomous_replan_required"],
  ["separate", [due], {...selected, native_validation_scope: "all"}, false, "autonomous_replan_required"],
  ["truncated", [due], {...selected, trigger_count: 2}, false, "autonomous_replan_required"],
  ["mixed", [due, stall], selected, false, "autonomous_replan_required"],
  ["exhausted", [due], selected, true, "throttled_skip"],
]) {
  const route = resolveQuotaRunDecision({...base_facts,
    quota_allowed_slots: "1", quota_spent_slots: exhausted ? "1" : "0",
    replan_required: triggers.length > 0, replan_applies: triggers.length > 0,
    periodic_replan_work: triggers.length ? {
      requested: todo, bound: null, phase: null, binding: null, receipt_action: null,
      candidate: {todo_id: todo, task_class: "advancement_task", status: "open"},
      lane: "advancement_task", monitor_only: false, triggers, ...facts,
      replan_obligation_id: point.obligation_id,
    } : null});
  assert.equal(route.effective_action, expected, name);
  assert.equal(route.normal_delivery_allowed, expected === "normal_run", name);
  assert.equal(route.should_run, !exhausted, name);
  const offer = triggers.length && route.should_run
    ? requirements({...point, triggers, ...facts}, route.normal_delivery_allowed).writeback_contract.periodic_review
    : undefined;
  assert.equal(Boolean(offer), ["cadence", "selected", "launch"].includes(name), name);
  routes.push({name, action: route.effective_action, offered: Boolean(offer)});
}

const packet = requirements(point);
const {options, ...refs} = packet.writeback_contract.periodic_review;
assert.deepEqual(options, [true, false]);
assert.equal(refs.reference_context_id, point.replan_context.context_id);
assert.equal(refs.reference_obligation_id, point.obligation_id);
const work = {
  state: "active", todo_delta: ["retain:" + todo],
  vision_patch: {acceptance_summary: "Validate the sum of both inputs."},
  path_delta: {outcome: "continue", prior_assumption: "Both inputs are available.",
    observed_reality: "The sum matched the independent check.", retained: ["Use both inputs."],
    evidence_refs: ["artifact:answer.txt"]},
};
const skip = {...work, periodic_review: {...refs, review: false}};
const legacy = {...work, stride_decision: packet.stride_control.minimal_example};
const review = {...legacy, periodic_review: {...refs, review: true}};
function qualify(agent_vision, obligation = point, bound = todo) {
  return projectReplanSemantics({
    operation: "qualify", obligation, agent_vision, observation_delta: {delta_kinds: []},
    bound_work_todo_id: bound, runnable_bound_todo_id: bound, open_runnable_advancement_count: 1,
  });
}

// Independently label the offered choice and attempt to bypass each mandatory checkpoint.
for (const [name, obligation, admitted] of [
  ["unbound", point, false],
  ["stall", {...point, triggers: [stall]}, true],
  ["mixed", {...point, triggers: [due, stall]}, true],
  ["truncated", {...point, trigger_count: 2}, true],
]) {
  const contract = requirements(obligation, admitted).writeback_contract;
  assert.equal(contract.periodic_review, undefined, name);
  assert.ok(contract.required_fields.includes("agent_vision.stride_decision"), name);
  assert.throws(() => qualify(skip, obligation, admitted ? todo : null), /periodic_review/, name);
}
const moved = {...point, replan_context: {context_id: "replan-context-" + "2".repeat(24)}};
for (const proposal of [skip, review]) {
  const stale = qualify(proposal, moved);
  assert.equal(stale.accepted, false);
  assert.equal(stale.reason_code, "stride_review_basis_mismatch");
}
assert.equal(qualify({...work, periodic_review: review.periodic_review}).accepted, false);
assert.throws(() => qualify({...skip, stride_decision: legacy.stride_decision}), /periodic_review/);
assert.equal(qualify(legacy).accepted, true);
assert.equal(qualify(legacy).periodic_review, undefined);

// Model the existing evidence codec's persisted rows after qualification.
// A paid-work identity binds the Todo. The ACK carries the separate review id.
function recorded(proposal, position) {
  const identity = settlementIdentityPayload({goal_id: "goal-sum", agent_id: "worker",
    todo_id: todo, turn_instance_id: "turn-" + position});
  return {goal_id: identity.goal_id, agent_id: identity.agent_id, todo_id: todo,
    generated_at: new Date(position * 1000).toISOString(),
    _source_facts: {...identity, settlement_identity: identity, history_position: position,
      agent_vision: {...proposal, periodic_review: undefined,
        schema_version: "goal_vision_replan_contract_v0", agent_id: identity.agent_id},
      autonomous_replan_ack: {schema_version: "autonomous_replan_ack_v0", recorded: true,
        semantic_delta: {...qualify(proposal), schema_version: "replan_semantic_delta_v0",
          obligation_id: point.obligation_id, trigger_kinds: [due.kind]}}}};
}
const history = [skip, review, legacy].map(recorded);
const report = projectRecordedPeriodicReviews([...history, history[0]], "goal-sum", null);
assert.equal(report.without_explicit_choice, 1);
assert.equal(report.unreadable_or_conflicting, 0);
const answers = report.decisions.map(d => [d.review, d.declared_path]).sort();
assert.deepEqual(answers, [[false, "continue"], [true, "continue"]]);

const bytes = value => Buffer.byteLength(JSON.stringify(value));
const arms = [skip, review].map(proposal => {
  const result = qualify(proposal);
  assert.equal(result.accepted, true);
  assert.deepEqual(result.periodic_review, proposal.periodic_review);
  return {proposal, samples: []};
});
// ABBA blocks, equal counts. Exclude serialization, assertions and warmup from policy timing.
const [a, b] = arms;
for (let block = -50; block < 500; block++) {
  for (const arm of [a, b, b, a]) {
    const start = performance.now();
    const result = qualify(arm.proposal);
    const micros = (performance.now() - start) * 1000;
    assert.equal(result.accepted, true);
    if (block >= 0) arm.samples.push(micros);
  }
}
console.log(JSON.stringify({routes, answers, requirements_bytes: bytes(packet), arms: arms.map(({proposal, samples}) => {
  samples.sort((x, y) => x - y);
  const percentile = p => Number(samples[Math.ceil(p * samples.length) - 1].toFixed(3));
  return {review: proposal.periodic_review.review, proposal_bytes: bytes(proposal),
    n: samples.length, qualify_us_p50: percentile(.5), qualify_us_p95: percentile(.95)};
})}));
