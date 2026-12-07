import assert from "node:assert/strict";
import test from "node:test";

import {
  resolveRefreshRecommendation,
  resolveLaneRecommendation,
} from "../../loopx/control_plane/work_items/refresh_recommendation.ts";

const baseRequest = {
  schema_version: "refresh_recommendation_request_v0",
  explicit_action: null,
  agent_id: "agent-a",
  settlement_identity: {
    effect_id: "goal-shared:agent-a:todo_selected:turn-1",
    goal_id: "goal-shared",
    agent_id: "agent-a",
    todo_id: "todo_selected",
    turn_instance_id: "turn-1",
  },
  settlement_candidate: {
    todo_id: "todo_selected",
    text: "Continue the receipt-bound slice.",
    status: "open",
    task_class: "advancement_task",
    claimed_by: "agent-a",
    selection_binding: "heartbeat_receipt",
  },
  agent_lane_candidate: {
    todo_id: "todo_higher_priority",
    text: "Start a newer higher-priority slice.",
    status: "open",
    task_class: "advancement_task",
    claimed_by: "agent-a",
  },
  active_state_next_action: "Follow another agent's shared action.",
  unscoped_agent_todo_fallback: null,
  default_action: "Inspect refreshed state.",
};

test("exact settlement binding outranks lane re-selection and shared prose", () => {
  const result = resolveRefreshRecommendation(baseRequest);

  assert.equal(result.recommended_action, "Continue the receipt-bound slice.");
  assert.equal(result.recommended_action_source, "settlement_bound_todo");
  assert.equal(result.authority, "settlement");
  assert.equal(result.settlement_alignment, "exact");
  assert.equal(result.todo_id, "todo_selected");
});

test("ineligible settlement Todo falls through to a runnable lane candidate", () => {
  const result = resolveRefreshRecommendation({
    ...baseRequest,
    settlement_candidate: {
      ...baseRequest.settlement_candidate,
      status: "blocked",
    },
  });

  assert.equal(result.recommended_action, "Start a newer higher-priority slice.");
  assert.equal(result.recommended_action_source, "agent_lane_selected_todo");
  assert.equal(result.settlement_alignment, "unavailable");
  assert.equal(result.settlement_gap_reason, "candidate_ineligible");
});

test("a peer-claimed lane candidate cannot shadow the shared fallback", () => {
  const result = resolveRefreshRecommendation({
    ...baseRequest,
    settlement_identity: null,
    settlement_candidate: null,
    agent_lane_candidate: {
      ...baseRequest.agent_lane_candidate,
      claimed_by: "agent-b",
    },
  });

  assert.equal(result.recommended_action, "Follow another agent's shared action.");
  assert.equal(result.recommended_action_source, "active_state_next_action");
});

test("agent-scoped resolution never consumes the unscoped compatibility lane", () => {
  const result = resolveRefreshRecommendation({
    ...baseRequest,
    settlement_identity: null,
    settlement_candidate: null,
    agent_lane_candidate: null,
    active_state_next_action: null,
    unscoped_agent_todo_fallback: {
      todo_id: "todo_peer_only",
      text: "Run the peer-only Todo.",
      status: "open",
      task_class: "advancement_task",
      claimed_by: "agent-b",
    },
  });

  assert.equal(result.recommended_action, "Inspect refreshed state.");
  assert.equal(result.recommended_action_source, "default_refresh_action");
});

test("an unclaimed agent-lane candidate preserves its claim prerequisite", () => {
  const result = resolveRefreshRecommendation({
    ...baseRequest,
    settlement_identity: null,
    settlement_candidate: null,
    agent_lane_candidate: {
      ...baseRequest.agent_lane_candidate,
      claimed_by: undefined,
      claim_required_before_work: true,
    },
  });

  assert.equal(result.recommended_action_source, "agent_lane_selected_todo");
  assert.equal(result.claim_required_before_work, true);
});

test("missing settlement Todo is a typed gap before legal lane fallback", () => {
  const result = resolveRefreshRecommendation({
    ...baseRequest,
    settlement_candidate: null,
  });

  assert.equal(result.recommended_action_source, "agent_lane_selected_todo");
  assert.equal(result.settlement_alignment, "unavailable");
  assert.equal(result.settlement_gap_reason, "candidate_missing");
});

test("settlement identity drift is rejected instead of trusted as read-model input", () => {
  assert.throws(
    () =>
      resolveRefreshRecommendation({
        ...baseRequest,
        settlement_identity: {
          ...baseRequest.settlement_identity,
          effect_id: "goal-shared:agent-a:todo_other:turn-1",
        },
      }),
    /effect id does not match its identity/,
  );
});

test("explicit recommendation remains authoritative", () => {
  const result = resolveRefreshRecommendation({
    ...baseRequest,
    explicit_action: "Record the validated successor.",
  });

  assert.equal(result.recommended_action, "Record the validated successor.");
  assert.equal(result.recommended_action_source, "explicit_arg");
  assert.equal(result.authority, "explicit");
  assert.equal(result.settlement_alignment, "not_applicable");
});

const laneContext = {
  goal_id: "goal-shared", source_revision: "sha256:" + "a".repeat(64),
  registered_agents: ["agent-a", "agent-b"], agent_id: "agent-a",
  selected_todo: baseRequest.agent_lane_candidate,
  task_facts: baseRequest.agent_lane_candidate, prior_resolution: null,
};

const replanIdentity = {
  schema_version: "quota_settlement_identity_v1",
  goal_id: "goal-shared", agent_id: "agent-a", turn_instance_id: "turn-replan",
  binding_kind: "autonomous_replan", binding_id: "replan-fixture",
  replan_obligation_id: "replan-fixture",
  effect_id: "goal-shared:agent-a:autonomous_replan:replan-fixture:turn-replan",
};

test("replan step writes have an actionable refusal without borrowing a Todo", () => {
  const result = resolveLaneRecommendation({...laneContext,
    settlement_identity: replanIdentity, write: {text: "Continue the replan."}});
  assert.equal(result.admitted, false);
  assert.equal(result.error_code, "next_action_task_unavailable");
  assert.match(String(result.error), /--recommended-action/);
  assert.equal(result.resolution, undefined);
});

test("derived replan advice has no Todo settlement alignment or grant", () => {
  const result = resolveRefreshRecommendation({...baseRequest,
    settlement_identity: replanIdentity, settlement_candidate: null,
    agent_lane_candidate: null, active_state_next_action: null});
  assert.equal(result.recommended_action_source, "default_refresh_action");
  assert.equal(result.settlement_alignment, "not_applicable");
  assert.equal(result.todo_id, undefined);
});

test("replan identity contradictions cannot become a lane step", () => {
  for (const patch of [
    {effect_id: "another-effect"},
    {todo_id: "todo_higher_priority"},
    {binding_id: "another-replan"},
  ]) {
    assert.throws(() => resolveLaneRecommendation({...laneContext,
      settlement_identity: {...replanIdentity, ...patch},
      write: {text: "Continue the replan."}}));
  }
  for (const patch of [{agent_id: "agent-b"}, {goal_id: "another-goal"}]) {
    const changed = {...replanIdentity, ...patch};
    changed.effect_id = `${changed.goal_id}:${changed.agent_id}:autonomous_replan:replan-fixture:turn-replan`;
    const result = resolveLaneRecommendation({...laneContext,
      settlement_identity: changed, write: {text: "Continue the replan."}});
    assert.equal(result.admitted, false);
    assert.equal(result.resolution, undefined);
  }
});

test("legacy and v1 Todo identities preserve the same lane step", () => {
  const legacy = {effect_id: "goal-shared:agent-a:todo_higher_priority:turn-1",
    goal_id: "goal-shared", agent_id: "agent-a", todo_id: "todo_higher_priority",
    turn_instance_id: "turn-1"};
  const write = {text: "Continue the selected Todo.", expected_basis: resolveLaneRecommendation(laneContext).basis};
  const first = resolveLaneRecommendation({...laneContext, settlement_identity: legacy, write});
  const second = resolveLaneRecommendation({...laneContext,
    settlement_identity: {...legacy, schema_version: "quota_settlement_identity_v1",
      binding_kind: "todo", binding_id: legacy.todo_id}, write});
  assert.equal(first.admitted, true);
  assert.deepEqual(second, first);
});

test("a lane step refines the selected task without rewriting its identity or text", () => {
  const read = resolveLaneRecommendation(laneContext);
  const result = resolveLaneRecommendation({...laneContext, write: {
    text: "Try a smaller experiment.", expected_basis: read.basis,
  }});
  assert.equal(result.admitted, true);
  const resolution = result.resolution as Record<string, unknown>;
  assert.equal(resolution.todo_id, "todo_higher_priority");
  assert.equal(resolution.recommended_action_source, "agent_lane_step");
  const projected = resolveLaneRecommendation({...laneContext, prior_resolution: resolution});
  const selected = projected.selected_todo as Record<string, unknown>;
  assert.equal(selected.text, baseRequest.agent_lane_candidate.text);
  assert.equal(selected.next_step, "Try a smaller experiment.");
  assert.notEqual(projected.basis, read.basis);
});

test("a peer's step is not adopted; a stale task or source cannot resurrect a step", () => {
  const first = resolveLaneRecommendation({...laneContext, write: {text: "Try an experiment."}});
  for (const change of [
    {agent_id: "agent-b"},
    {task_facts: {...laneContext.task_facts, updated_at: "later"}},
    {source_revision: "sha256:" + "b".repeat(64)},
    {selected_todo: {...laneContext.selected_todo, status: "done"}},
  ]) {
    const result = resolveLaneRecommendation({...laneContext, ...change, prior_resolution: first.resolution});
    assert.equal((result.selected_todo as Record<string, unknown>).next_step, undefined);
  }
});

test("ordinary personal writeback needs no goal report scope; the same actor's old basis conflicts", () => {
  const read = resolveLaneRecommendation(laneContext);
  const first = resolveLaneRecommendation({...laneContext, write: {text: "Inspect evidence.", expected_basis: read.basis}});
  const conflict = resolveLaneRecommendation({...laneContext, prior_resolution: first.resolution,
    write: {text: "Replace the old step.", expected_basis: read.basis}});
  assert.equal(conflict.admitted, false);
  assert.equal(conflict.error_code, "next_action_basis_conflict");
});

test("unknown actors, absent tasks and peer-owned tasks fail closed", () => {
  for (const change of [
    {registered_agents: []}, {agent_id: "unknown"}, {selected_todo: null},
    {selected_todo: {...laneContext.selected_todo, claimed_by: "agent-b"}},
  ]) {
    assert.equal(resolveLaneRecommendation({...laneContext, ...change, write: {text: "Try."}}).admitted, false);
  }
});

test("a receipt-bound write cannot decorate a different current lane Todo", () => {
  const before = resolveLaneRecommendation({...laneContext, write: {text: "Keep B's experiment."}});
  const request = {...laneContext, prior_resolution: before.resolution,
    settlement_identity: baseRequest.settlement_identity,
    write: {text: "Wait for A's dependency."}};
  const result = resolveLaneRecommendation(request);
  assert.equal(result.admitted, false);
  assert.equal(result.error_code, "next_action_task_unavailable");
  assert.match(String(result.error), /original Turn.*without --next-action/);
  const projected = result.selected_todo as Record<string, unknown>;
  assert.equal(projected.todo_id, "todo_higher_priority");
  assert.equal(projected.next_step, "Keep B's experiment.");
  assert.equal(result.resolution, undefined);
});

test("matching settlement steps retain exact alignment; ordinary steps need no Turn", () => {
  const context = {...laneContext, selected_todo: baseRequest.settlement_candidate,
    task_facts: baseRequest.settlement_candidate};
  const read = resolveLaneRecommendation(context);
  const bound = resolveLaneRecommendation({...context,
    settlement_identity: baseRequest.settlement_identity,
    write: {text: "Continue A's accepted segment.", expected_basis: read.basis}});
  assert.equal(bound.admitted, true);
  const resolution = bound.resolution as Record<string, unknown>;
  assert.equal(resolution.todo_id, "todo_selected");
  assert.equal(resolution.settlement_alignment, "exact");
  const ordinary = resolveLaneRecommendation({...context, write: {text: "Inspect A's artifact."}});
  assert.equal(ordinary.admitted, true);
  assert.equal((ordinary.resolution as Record<string, unknown>).settlement_alignment, "not_applicable");
});

test("a managed step uses the admitted read basis and cannot override it with a fresher explicit basis", () => {
  const context = {...laneContext, selected_todo: baseRequest.settlement_candidate,
    task_facts: baseRequest.settlement_candidate, settlement_identity: baseRequest.settlement_identity};
  const original = resolveLaneRecommendation(context);
  const write = {text: "Test the first step.", admitted_basis: original.basis};
  assert.equal(resolveLaneRecommendation({...context, write}).admitted, true);
  const mutated = {...context, task_facts: {...context.task_facts, updated_at: "2026-01-02"}};
  const current = resolveLaneRecommendation(mutated);
  assert.notEqual(current.basis, original.basis);
  for (const expected_basis of [undefined, current.basis]) {
    const denied = resolveLaneRecommendation({...mutated, write: {...write, expected_basis}});
    assert.equal(denied.error_code, "next_action_basis_conflict");
  }
  assert.equal(resolveLaneRecommendation({...context, write: {text: write.text}}).error_code,
    "next_action_basis_conflict");
  assert.equal(resolveLaneRecommendation({...context,
    write: {text: write.text, expected_basis: original.basis}}).admitted, true);
});

test("lane write revalidates the original Goal, actor and effect identity", () => {
  const context = {...laneContext, selected_todo: baseRequest.settlement_candidate,
    task_facts: baseRequest.settlement_candidate, write: {text: "Try the next segment."}};
  for (const change of [{goal_id: "another-goal"}, {agent_id: "agent-b"}]) {
    const identity = {...baseRequest.settlement_identity, ...change};
    identity.effect_id = `${identity.goal_id}:${identity.agent_id}:${identity.todo_id}:${identity.turn_instance_id}`;
    const rejected = resolveLaneRecommendation({...context, settlement_identity: identity});
    assert.equal(rejected.admitted, false);
    assert.equal(rejected.error_code, "next_action_task_unavailable");
  }
  assert.throws(() => resolveLaneRecommendation({...context, settlement_identity: {
    ...baseRequest.settlement_identity, effect_id: "forged-effect",
  }}), /effect id does not match its identity/);
});

test("explicit retirement keeps a distinct read fence instead of recreating the initial basis", () => {
  const initial = resolveLaneRecommendation(laneContext);
  const first = resolveLaneRecommendation({...laneContext, write: {text: "Old experiment.", expected_basis: initial.basis}});
  const explicit = {...resolveRefreshRecommendation({...baseRequest, explicit_action: "Reconsider the method."}),
    goal_id: laneContext.goal_id, agent_id: laneContext.agent_id,
    journal_source: {generated_at: "2026-01-01T00:00:00Z", json_path: "run:explicit-1"}};
  const retired = resolveLaneRecommendation({...laneContext, prior_resolution: explicit});
  assert.notEqual(retired.basis, initial.basis);
  assert.notEqual(retired.basis, resolveLaneRecommendation({...laneContext, prior_resolution: first.resolution}).basis);
  assert.equal((retired.selected_todo as Record<string, unknown>).next_step, undefined);
  const stale = resolveLaneRecommendation({...laneContext, prior_resolution: explicit,
    write: {text: "Old experiment.", expected_basis: initial.basis}});
  assert.equal(stale.admitted, false);
  assert.equal(stale.error_code, "next_action_basis_conflict");
  assert.equal(resolveLaneRecommendation({...laneContext, prior_resolution: explicit,
    write: {text: "New supported route.", expected_basis: retired.basis}}).admitted, true);
  const repeated = resolveLaneRecommendation({...laneContext, prior_resolution: {...explicit,
    journal_source: {...explicit.journal_source, json_path: "run:explicit-2"}}});
  assert.notEqual(repeated.basis, retired.basis, "same wording and clock do not collapse distinct committed receipts");
  assert.equal(resolveLaneRecommendation({...laneContext, prior_resolution: {...explicit, agent_id: "agent-b"}}).basis, initial.basis);
  assert.equal(JSON.stringify(retired).includes("run:explicit"), false, "source identity stays behind the digest");
});
