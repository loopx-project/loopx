import assert from "node:assert/strict";
import test from "node:test";
import {createHash} from "node:crypto";
import {projectReplanContext, projectRecordedPeriodicReviews, validateReplanContext} from "../../loopx/control_plane/work_items/replan_context.ts";
import {settlementIdentityPayload, type JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {normalizeStrideDecision, strideControlContract, strideReviewMismatch} from "../../loopx/control_plane/work_items/stride_policy.ts";

const progress = {schema_version: "typed_progress_observation_v0", result_class: "unchanged",
  surface_id: "surface-a", work_item_id: "todo-a", fingerprint: "same-work"};
function row(time: number, agent = "agent-a"): JsonObject {
  return {goal_id: "goal-a", agent_id: agent, generated_at: new Date(time * 1000).toISOString(),
    observed_at: time, progress_observation: progress, health_check: "Probe did not improve the result."};
}
const request = {operation: "project", goal_id: "goal-a", agent_id: "agent-a",
  obligation: {obligation_id: "replan-a", triggers: []}, rows: [] as JsonObject[]};

test("scope, chronology, replay deduplication, and coverage are owned by code", () => {
  const context = projectReplanContext({...request,
    rows: [row(2), row(3, "agent-b"), row(1), row(2), {...row(4), goal_id: "goal-b"}]});
  const evidence = context.evidence as JsonObject[];
  assert.equal(evidence.length, 1);
  assert.deepEqual(evidence.map(item => item.generated_at), [row(2).generated_at]);
  assert.equal((context.coverage_ledger as JsonObject[]).length, 1);
  assert.equal(context.evidence_count, 2);
  assert.equal(evidence[0].occurrences, 2);
  assert.equal(evidence[0].first_observed_at, row(1).generated_at);
  assert.equal(context.coverage_count, 1);
  assert.match(String(evidence[0].read_action), /history --goal-id goal-a --agent-id agent-a --evidence-ref replan-evidence-/);
});

test("context is bounded with explicit omitted coverage, not a completeness claim", () => {
  const rows = Array.from({length: 30}, (_, i) => ({...row(i),
    progress_observation: {...progress, fingerprint: "work-" + i}}));
  const context = projectReplanContext({...request, rows});
  assert.equal((context.evidence as unknown[]).length, 24);
  assert.equal((context.coverage_ledger as unknown[]).length, 24);
  assert.equal(context.evidence_truncated, true);
  assert.equal(context.coverage_truncated, true);
  assert.equal(context.coverage_count, 30);
  assert.equal(validateReplanContext(context), context);
});

test("multiple evidence rows share a lossless scoped read route, not their content", () => {
  const rows = Array.from({length: 24}, (_, i) => ({...row(i),
    health_check: `Observation ${i}\nPreserve its complete tail.`,
    progress_observation: {...progress, fingerprint: `work-${i}`}}));
  const read_prefix = "loopx --registry '/fixture with spaces/registry.json' --runtime-root /fixture/runtime";
  const context = projectReplanContext({...request, read_prefix, rows});
  const template = String(context.evidence_read_action_template);
  const evidence = context.evidence as JsonObject[];
  const expanded = evidence.map(item => ({...item,
    read_action: template.replace("{evidence_ref}", String(item.evidence_ref))}));
  for (let i = 0; i < evidence.length; i++) {
    assert.equal(evidence[i].read_action, undefined);
    assert.equal(expanded[i].read_action,
      `${read_prefix} --format json history --goal-id goal-a --agent-id agent-a --evidence-ref ${evidence[i].evidence_ref}`);
    assert.equal(evidence[i].summary, rows[23 - i].health_check);
  }
  assert.ok(JSON.stringify(expanded).length - JSON.stringify(evidence).length > template.length);
  assert.equal(validateReplanContext(context), context);
  const historical: JsonObject = {...context, evidence: expanded};
  delete historical.evidence_read_action_template;
  assert.equal(validateReplanContext(historical), historical);
  assert.notEqual(projectReplanContext({...request, rows, read_prefix: "loopx"}).context_id, context.context_id);
  for (const bad of [null, "", "history", template + " {evidence_ref}"]) {
    assert.throws(() => validateReplanContext({...context, evidence_read_action_template: bad}));
  }
  assert.equal(projectReplanContext({...request, rows: []}).evidence_read_action_template, undefined);
  assert.equal(projectReplanContext({...request, agent_id: null, rows}).evidence_read_action_template, undefined);
  const literal = projectReplanContext({...request, rows, read_prefix: "loopx --runtime-root '/{evidence_ref}/state'"});
  assert.equal(literal.evidence_read_action_template, undefined);
  assert.match(String((literal.evidence as JsonObject[])[0].read_action), /'\/{evidence_ref}\/state'/);
});

test("older different results survive many recent attempts, while repeated records retain their span", () => {
  const old = {...row(1), progress_observation: {...progress, result_class: "advanced", fingerprint: "old-best"}};
  const repeated = Array.from({length: 100}, (_, i) => row(i + 100));
  const context = projectReplanContext({...request, rows: [old, ...repeated]});
  const evidence = context.evidence as JsonObject[];
  assert.equal(evidence.length, 2);
  assert.equal(evidence[0].occurrences, 100);
  assert.equal(evidence[0].first_observed_at, row(100).generated_at);
  assert.equal(evidence[1].coverage_ref, "old-best");
  assert.equal(context.evidence_truncated, false);
  const manyRoutes = Array.from({length: 40}, (_, i) => ({...row(i + 10),
    progress_observation: {...progress, probe_kind: "probe-" + i, fingerprint: "work-" + i}}));
  const bounded = projectReplanContext({...request, rows: [old, ...manyRoutes]});
  assert.equal((bounded.evidence as JsonObject[]).length, 24);
  assert.ok((bounded.coverage_ledger as JsonObject[]).some(item => item.fingerprint === "old-best"));
  assert.equal((bounded.omitted_evidence as JsonObject).distinct_observation_count, 17);
});

test("core Goal is independent of work-scoped acceptance and recent evidence", () => {
  const acceptance = {scope: {kind: "selected_work", todo_ids: ["todo-a"]}, objective: "Check one route"};
  const context = projectReplanContext({...request, goal_facts: {registry_objective: "Registered objective",
    active_state_objective: "Deliver the complete accepted outcome", acceptance_contract: acceptance}, rows: [row(1)]});
  assert.deepEqual(context.core_goal, {objective: "Deliver the complete accepted outcome",
    objective_source: "active_state", objective_missing: false, acceptance_contract: acceptance});
  const absent = projectReplanContext({...request, goal_facts: {acceptance_contract: acceptance}, rows: [row(1)]});
  assert.equal((absent.core_goal as JsonObject).objective, null);
  assert.equal((absent.core_goal as JsonObject).objective_missing, true);
  assert.throws(() => validateReplanContext({...context, core_goal: null}));
});

test("an empty source is legal; a missing or unsupported contract is not empty", () => {
  const empty = projectReplanContext(request);
  assert.deepEqual(empty.evidence, []);
  assert.deepEqual(empty.coverage_ledger, []);
  for (const bad of [undefined, {}, {...empty, schema_version: "future"},
    {...empty, coverage_ledger: null}, {...empty, evidence: undefined},
    {...empty, uncovered_frontier: null}]) {
    assert.throws(() => validateReplanContext(bad));
  }
  assert.throws(() => projectReplanContext({...request, rows: undefined}), /rows/);
  assert.throws(() => projectReplanContext({...request, rows: [{...row(1),
    progress_observation: {...progress, schema_version: "future"}}]}), /schema_version/);
});

test("references resolve only the exact immutable row within the same Goal and Agent", () => {
  const context = projectReplanContext({...request, rows: [row(1)]});
  const ref = (context.evidence as JsonObject[])[0].evidence_ref;
  const resolve = {...request, operation: "resolve", evidence_ref: ref, rows: [row(1)]};
  assert.equal((projectReplanContext(resolve).evidence as JsonObject).health_check, row(1).health_check);
  for (const invalid of [{agent_id: "agent-b"}, {goal_id: "goal-b"}, {rows: []},
    {rows: [{...row(1), health_check: "Replaced observation"}]}, {evidence_ref: "missing"}]) {
    assert.throws(() => projectReplanContext({...resolve, ...invalid}), /unavailable/);
  }
});

type SourcedRow = JsonObject & {_source_facts: JsonObject; recommended_action?: unknown};

type DecisionFollowthrough = {
  recorded_progress_count: number;
  execution_and_goal_gain: string;
  observations: JsonObject[];
  previous_decision: JsonObject;
  omitted_observation_count: number;
  unsequenced_progress_count: number;
  source_history_complete: boolean;
  todo_source_available: boolean;
  unresolved_planned_work_count: number;
  ordinary_work: {recorded_count: number; omitted_count: number; evidence: JsonObject[]};
  planned_work: {
    todo_id: string;
    current: JsonObject | null;
    ordinary_evidence_refs: string[];
    observation_refs: string[];
  }[];
  result_counts: Record<string, number>;
};

function followthrough(context: JsonObject): DecisionFollowthrough {
  return context.decision_followthrough as DecisionFollowthrough;
}

function evidenceRows(context: JsonObject): JsonObject[] {
  return context.evidence as JsonObject[];
}

function resolvedEvidence(context: JsonObject): JsonObject {
  return context.evidence as JsonObject;
}

function pair(time = 1, todo = "todo-a"): [SourcedRow, SourcedRow] {
  const identity = settlementIdentityPayload({goal_id: "goal-a", agent_id: "agent-a",
    todo_id: todo, turn_instance_id: "turn-" + time});
  const hash = (text: string) => createHash("sha256").update(text).digest("hex");
  const work = {...row(time), todo_id: todo, progress_observation: {...progress, work_item_id: todo},
    classification: "bounded_probe", recommended_action: "Try the next route.",
    _source_facts: {...identity, settlement_identity: identity, quota_spend_commit: null,
      recommended_action_digest: hash("Try the next route."), health_check_digest: hash(String(row(time).health_check))}};
  const accounting = {...work, ...row(time + 0.1), progress_observation: null, classification: "quota_slot_spent",
    _source_facts: {...work._source_facts, quota_spend_commit: {
      schema_version: "quota_spend_commit_receipt_v0", effect_id: identity.effect_id + "#quota_spend"}}};
  return [work, accounting];
}

function reviewed(position = 0): SourcedRow {
  const [work] = pair(position + 1);
  return {...work, _source_facts: {...work._source_facts, history_position: position,
    agent_vision: {schema_version: "goal_vision_replan_contract_v0", agent_id: "agent-a",
      path_delta: {schema_version: "goal_path_delta_v0", outcome: "replan",
        prior_assumption: "The current method could explain the remaining gap.",
        observed_reality: "Local validation improved but target quality remains uncertain.",
        changed: ["Test an alternative mechanism on a bounded comparison."],
        evidence_refs: ["evidence:review-basis"]}},
    autonomous_replan_ack: {schema_version: "autonomous_replan_ack_v0", recorded: true,
      semantic_delta: {schema_version: "replan_semantic_delta_v0", accepted: true,
        satisfying_outcomes: ["fresh_vision_path_outcome"]}}}};
}

function subsequent(position: number, todo = "todo-a"): SourcedRow {
  const [work] = pair(position + 1, todo);
  return {...work, progress_observation: {...progress, work_item_id: todo, result_class: "advanced",
    fingerprint: "probe-" + position, hypothesis_id: "hypothesis-local"},
    _source_facts: {...work._source_facts, history_position: position}};
}

const strideRequest = {...request, stride_strategy: "evidence_conditioned_v1"};

test("a scoped Todo decision has the same history reference as its v0 representation", () => {
  const record = reviewed();
  const source = record._source_facts as JsonObject;
  const original = followthrough(projectReplanContext({...request, rows: [record]})).previous_decision;
  const identity = {...source.settlement_identity as JsonObject,
    schema_version: "quota_settlement_identity_v1", binding_kind: "todo", binding_id: record.todo_id};
  const scoped = {...record, _source_facts: {...source, settlement_identity: identity}};
  assert.deepEqual(followthrough(projectReplanContext({...request, rows: [scoped]})).previous_decision, original);
  const conflict = {...scoped, _source_facts: {...source, settlement_identity: {...identity, binding_id: "other-todo"}}};
  assert.equal(projectReplanContext({...request, rows: [conflict]}).decision_followthrough, undefined);
});

test("citation replay requires the settlement of the Todo actually attributed", () => {
  const decision = reviewed();
  (decision._source_facts as JsonObject).planned_todo_ids = ["todo-a"];
  const {todo_id: _todo, _source_facts: recorded, ...work} = subsequent(2);
  const source = recorded as JsonObject;
  const settlement_identity = settlementIdentityPayload({goal_id: "goal-a", agent_id: "agent-a",
    turn_instance_id: String(source.turn_instance_id), replan_obligation_id: "replan-other"});
  for (const work_item_id of ["todo-a", "replan-other"]) {
    const observed = {...work, progress_observation: {...work.progress_observation as JsonObject, work_item_id},
      _source_facts: {...source, todo_id: null, settlement_identity}};
    const ref = evidenceRows(projectReplanContext({...request, rows: [observed]}))[0].evidence_ref;
    const rows = [decision, observed];
    const follow = followthrough(projectReplanContext({...strideRequest, rows}));
    const replay = projectReplanContext({...strideRequest, operation: "review_evidence", rows,
      previous_decision_ref: follow.previous_decision.evidence_ref, evidence_refs: [ref]});
    assert.deepEqual(replay.citations, [{evidence_ref: ref, available: true,
      subsequent: work_item_id === "replan-other", declared_work: false, linked_todo_ids: []}]);
    assert.equal(follow.recorded_progress_count, Number(work_item_id === "replan-other"));
  }
});

test("unconsumed result survives later reviews and citations alone; recorded work closes only its source relation", () => {
  const first = reviewed(1);
  (first._source_facts as JsonObject).planned_todo_ids = ["todo-a"];
  const result = {...subsequent(2), progress_observation: null, delivery_outcome: "outcome_progress"};
  const ref = (projectReplanContext({...request, rows: [result]}).evidence as JsonObject[])[0].evidence_ref;
  const next = reviewed(3);
  (next._source_facts as JsonObject).planned_todo_ids = ["todo-b"];
  const vision = (next._source_facts as JsonObject).agent_vision as JsonObject;
  (vision.path_delta as JsonObject).evidence_refs = [ref];
  const readUse = (rows: JsonObject[]) => (projectReplanContext({...strideRequest, rows})
    .decision_followthrough as JsonObject).work_result_use as JsonObject;
  const proposed = readUse([first, result, next]);
  assert.equal(proposed.unresolved_count, 1);
  assert.equal((proposed.unresolved as JsonObject[])[0].evidence_ref, ref);
  assert.deepEqual(proposed.recorded_followthrough, []);
  // A later record is not necessarily work. Keep preparation and unknown
  // legacy outcomes readable without consuming the result or creating a new
  // pending research result from each status update.
  for (const delivery_outcome of ["surface_only", null, "future_outcome"]) {
    for (const progress_observation of [null, {...progress, work_item_id: "todo-b"}]) {
      const status = {...subsequent(4, "todo-b"), delivery_outcome, progress_observation};
      assert.deepEqual(readUse([first, result, next, status]), proposed);
      assert.equal((projectReplanContext({...request, rows: [status]}).evidence as JsonObject[]).length, 1);
    }
  }
  const actual = {...subsequent(4, "todo-b"), progress_observation: null,
    delivery_outcome: "outcome_progress"};
  const legacy: JsonObject = {...actual};
  delete legacy._source_facts;
  const legacyRef = evidenceRows(projectReplanContext({...request, rows: [legacy]}))[0].evidence_ref;
  const facts = actual._source_facts;
  for (const effect_id of ["goal-a:agent-a:todo-b:another-turn", ""]) {
    const conflict = {...actual, _source_facts: {...facts, settlement_identity: {...facts.settlement_identity as JsonObject, effect_id}}};
    const rows = [first, result, next, conflict];
    assert.deepEqual(readUse(rows), proposed, "a conflicting settlement cannot close the earlier result");
    const context = projectReplanContext({...strideRequest, rows});
    const follow = followthrough(context);
    assert.equal(follow.ordinary_work, undefined);
    const replay = projectReplanContext({...strideRequest, operation: "review_evidence", rows,
      previous_decision_ref: follow.previous_decision.evidence_ref, evidence_refs: [legacyRef]});
    assert.deepEqual(replay.citations, [{evidence_ref: legacyRef, available: true, subsequent: false, declared_work: false, linked_todo_ids: []}]);
  }
  const adopted = readUse([first, result, next, actual]);
  assert.equal(adopted.unresolved_count, 1, "the next result remains available for the next decision");
  assert.notEqual((adopted.unresolved as JsonObject[])[0].evidence_ref, ref);
  const links = adopted.recorded_followthrough as JsonObject[];
  assert.equal(links.length, 1); assert.equal(links[0].result_evidence_ref, ref);
  assert.equal(links[0].work_todo_id, "todo-b");
  assert.deepEqual(readUse([first, result, next, actual, actual]), adopted, "replay cannot consume or duplicate twice");
  const replayedResult = {...result, _source_facts: {...result._source_facts as JsonObject, history_position: 5}};
  assert.deepEqual(readUse([first, result, next, actual, replayedResult]), adopted, "a lost-response replay cannot resurrect consumed evidence");
  // A negative experiment or a new concrete blocker can still inform a later
  // decision. This relation must not require a positive scientific outcome.
  for (const delivery_outcome of ["outcome_gap", "primary_goal_outcome"]) {
    const use = readUse([first, result, next, {...actual, delivery_outcome}]);
    assert.equal(use.recorded_followthrough_count, 1);
    assert.equal((use.recorded_followthrough as JsonObject[])[0].result_evidence_ref, ref);
  }
  const metadata = {...result, delivery_outcome: "surface_only"};
  assert.equal(readUse([first, metadata]), undefined, "metadata is not a new unresolved work result");
  const omitted = reviewed(3);
  (omitted._source_facts as JsonObject).planned_todo_ids = ["todo-b"];
  assert.equal(readUse([first, result, omitted]).unresolved_count, 1, "another review cannot silently drop an uncited result");
});

test("ordinary declared-work evidence reaches followthrough without becoming typed progress", () => {
  const decision = reviewed(1);
  (decision._source_facts as JsonObject).planned_todo_ids = ["todo-a"];
  const actual: JsonObject = {...subsequent(2), progress_observation: null,
    health_check: "The alternate implementation regressed; retain the reference."};
  const ref = (projectReplanContext({...request, rows: [actual]}).evidence as JsonObject[])[0].evidence_ref;
  const before = {...subsequent(0), progress_observation: null};
  const other = {...subsequent(3, "todo-other"), progress_observation: null};
  const accounting = {...actual, generated_at: row(10).generated_at,
    _source_facts: {...actual._source_facts as JsonObject, history_position: 10,
      quota_spend_commit: {schema_version: "quota_spend_commit_receipt_v0", effect_id: "spent"}}};
  const context = projectReplanContext({...strideRequest, rows: [before, decision, actual, actual, other, accounting]});
  const follow = followthrough(context);
  assert.equal(follow.recorded_progress_count, 0);
  assert.deepEqual(follow.observations, []);
  assert.equal(follow.execution_and_goal_gain, "unknown");
  assert.equal(follow.previous_decision.evidence_ref,
    followthrough(projectReplanContext({...strideRequest, rows: [decision]})).previous_decision.evidence_ref);
  assert.deepEqual(follow.ordinary_work, {recorded_count: 1, omitted_count: 0,
    evidence: [{evidence_ref: ref, generated_at: actual.generated_at, todo_id: "todo-a"}]});
  assert.deepEqual(follow.planned_work[0].ordinary_evidence_refs, [ref]);
  assert.deepEqual(follow.planned_work[0].observation_refs, []);
  assert.equal(validateReplanContext(context), context);
  const review = {previous_review: {reference_decision_ref: follow.previous_decision.evidence_ref,
    adoption: "executed", information_gain: "new_evidence", goal_gain: "regressed",
    evidence_refs: [ref], lesson: "Reject the alternate implementation, not the experiment evidence."}};
  assert.equal(strideReviewMismatch(review, context), null);
  assert.equal((projectReplanContext({...request, operation: "resolve", rows: [actual], evidence_ref: ref})
    .evidence as JsonObject).health_check, actual.health_check);
  for (const patch of [
    {ordinary_work: {...follow.ordinary_work, recorded_count: 0}},
    {ordinary_work: {...follow.ordinary_work, omitted_count: -1}},
    {ordinary_work: {...follow.ordinary_work, evidence: [...follow.ordinary_work.evidence, ...follow.ordinary_work.evidence]}},
    {ordinary_work: {...follow.ordinary_work, evidence: [{...follow.ordinary_work.evidence[0], coverage_ref: "invented-progress"}]}},
    {planned_work: [{...follow.planned_work[0], ordinary_evidence_refs: ["evidence:invented"]}]},
  ]) {
    assert.throws(() => validateReplanContext({...context,
      decision_followthrough: {...follow, ...patch}}), /ordinary work/);
  }
  assert.deepEqual(followthrough(projectReplanContext({...request, rows: [decision, actual]})).ordinary_work.evidence, follow.ordinary_work.evidence);
});

test("same-second ordinary work keeps each admitted result readable", () => {
  const decision = reviewed(1);
  (decision._source_facts as JsonObject).planned_todo_ids = ["todo-a"];
  const first: JsonObject = {...subsequent(2), progress_observation: null, delivery_outcome: "outcome_progress"};
  const second = {...first, _source_facts: subsequent(3)._source_facts};
  const rows = [decision, first, first, second];
  const context = projectReplanContext({...strideRequest, rows});
  const follow = followthrough(context);
  assert.equal(follow.ordinary_work.recorded_count, 2);
  const resultRefs = follow.ordinary_work.evidence.map(item => item.evidence_ref);
  assert.equal(new Set(resultRefs).size, 2);
  assert.equal((follow as unknown as JsonObject).work_result_use &&
    ((follow as unknown as JsonObject).work_result_use as JsonObject).unresolved_count, 2);
  assert.equal(validateReplanContext(context), context);

  const legacy = {...first};
  delete legacy._source_facts;
  const oldRef = (projectReplanContext({...request, rows: [legacy]}).evidence as JsonObject[])[0].evidence_ref;
  for (const ref of [...resultRefs, oldRef]) {
    const read = projectReplanContext({...request, operation: "resolve", rows: [first, second], evidence_ref: ref});
    assert.equal((read.evidence as JsonObject).recommended_action, first.recommended_action);
  }
  const retirement = reviewed(4);
  const vision = (retirement._source_facts as JsonObject).agent_vision as JsonObject;
  (vision.path_delta as JsonObject).evidence_refs = [oldRef];
  (retirement._source_facts as JsonObject).planned_todo_ids = ["todo-a"];
  const later = {...subsequent(5), progress_observation: null, delivery_outcome: "outcome_progress"};
  const next = projectReplanContext({...strideRequest, rows: [...rows, retirement, later]});
  const relation = (next.decision_followthrough as JsonObject).work_result_use as JsonObject;
  assert.equal(relation.recorded_followthrough_count, 1);
  assert.equal(relation.unresolved_count, 2);
  assert.deepEqual(projectReplanContext({...strideRequest, rows: [decision, first, second, first]})
    .decision_followthrough, follow);
});

test("ordinary followthrough retains corrections and bounded coverage under source scope", () => {
  const decision = reviewed(1);
  const current = {goal_id: "goal-a", goal_instance_id: "instance-current"};
  decision._source_facts = {...decision._source_facts as JsonObject, planned_todo_ids: ["todo-a"], goal_ref: current};
  const actual: JsonObject = {...subsequent(2), progress_observation: null, health_check: "The candidate initially appeared useful."};
  actual._source_facts = {...actual._source_facts as JsonObject, goal_ref: current};
  const correction: JsonObject = {...subsequent(3), progress_observation: null,
    health_check: "The delayed result belongs to the earlier candidate; retain the incumbent.",
    generated_at: row(0).generated_at};
  correction._source_facts = {...correction._source_facts as JsonObject, goal_ref: current};
  const rows = [decision, actual, correction,
    {...actual, goal_id: "foreign-goal"}, {...actual, agent_id: "foreign-agent"},
    {...actual, _source_facts: {...actual._source_facts as JsonObject, goal_ref: {...current, goal_instance_id: "retired"}}},
    {...actual, _source_facts: {...actual._source_facts as JsonObject, history_position: undefined}}];
  const input = {...strideRequest, goal_facts: {goal_ref: current}, rows};
  const follow = followthrough(projectReplanContext(input));
  assert.equal(follow.ordinary_work.recorded_count, 2);
  assert.equal(follow.ordinary_work.evidence[0].generated_at, correction.generated_at,
    "source order, not the corrected record's older clock, decides subsequent evidence");
  assert.equal(follow.execution_and_goal_gain, "unknown");
  const ref = follow.ordinary_work.evidence[0].evidence_ref;
  assert.equal((projectReplanContext({...input, operation: "resolve", evidence_ref: ref}).evidence as JsonObject).health_check,
    correction.health_check);
  const more = Array.from({length: 8}, (_, i) => {
    const value: JsonObject = {...subsequent(i + 4), progress_observation: null};
    return {...value, _source_facts: {...value._source_facts as JsonObject, goal_ref: current}};
  });
  const bounded = followthrough(projectReplanContext({...input, rows: [...rows, ...more]}));
  assert.equal(bounded.ordinary_work.evidence.length, 6);
  assert.equal(bounded.ordinary_work.recorded_count, 10);
  assert.equal(bounded.ordinary_work.omitted_count, 4);
  assert.equal(bounded.recorded_progress_count, 0);
});

test("cited outcome evidence replays full history beyond display caps and optional progress records", () => {
  const decision = reviewed(1);
  decision._source_facts.planned_todo_ids = ["todo-a"];
  for (const typed of [true, false]) {
    const actual = {...subsequent(2), health_check: "Executed the comparison with a retained negative result.",
      ...(!typed ? {progress_observation: null} : {})};
    const earlier = {...subsequent(0), health_check: "Only the old baseline."};
    const reference = evidenceRows(projectReplanContext({...strideRequest, rows: [actual]}))[0].evidence_ref;
    const rows = [earlier, decision, actual, ...Array.from({length: 32}, (_, i) => subsequent(i + 3))];
    const context = projectReplanContext({...strideRequest, rows});
    const follow = followthrough(context);
    const previous = follow.previous_decision.evidence_ref;
    assert.ok(!follow.observations.some((row: JsonObject) => row.evidence_ref === reference));
    const review = {previous_review: {reference_decision_ref: previous, adoption: "executed",
      information_gain: "new_evidence", goal_gain: "regressed", evidence_refs: [reference], lesson: "Retain the negative outcome."}};
    const replay = projectReplanContext({...strideRequest, operation: "review_evidence", rows,
      previous_decision_ref: previous, evidence_refs: [reference]});
    assert.deepEqual(replay.citations, [{evidence_ref: reference, available: true, subsequent: true,
      declared_work: true, linked_todo_ids: ["todo-a"]}]);
    assert.equal(strideReviewMismatch(review, context, replay), null);
    assert.equal(resolvedEvidence(projectReplanContext({...request, operation: "resolve", rows, evidence_ref: reference})).health_check,
      actual.health_check);

    const old = evidenceRows(projectReplanContext({...strideRequest, rows: [earlier]}))[0].evidence_ref;
    const oldReplay = projectReplanContext({...strideRequest, operation: "review_evidence", rows,
      previous_decision_ref: previous, evidence_refs: [old]});
    assert.match(String(strideReviewMismatch({previous_review: {...review.previous_review, evidence_refs: [old]}}, context, oldReplay)), /subsequent/);
    const missing = projectReplanContext({...strideRequest, operation: "review_evidence", rows,
      previous_decision_ref: previous, evidence_refs: ["evidence:missing"]});
    assert.match(String(strideReviewMismatch({previous_review: {...review.previous_review, evidence_refs: ["evidence:missing"]}}, context, missing)), /unavailable/);
    assert.throws(() => projectReplanContext({...strideRequest, operation: "review_evidence", rows: [],
      previous_decision_ref: previous, evidence_refs: [reference]}), /previous decision changed/);
  }
});

test("legacy descriptive Todo deltas stay readable and unresolved", () => {
  const decision = reviewed();
  decision._source_facts.planned_todo_ids = ["compare two methods", "todo-a"];
  const context = projectReplanContext({...strideRequest, rows: [decision, subsequent(1)]});
  const follow = followthrough(context);
  assert.equal(follow.unresolved_planned_work_count, 1);
  assert.deepEqual(follow.planned_work.map((row) => row.todo_id), ["todo-a"]);
  assert.equal(validateReplanContext(context), context);
});

test("busy planned work cannot crowd another declared experiment out of review", () => {
  const decision = reviewed(1);
  decision._source_facts.planned_todo_ids = ["todo-busy", "todo-counterexample"];
  for (const typed of [true, false]) {
    const observation = (position: number, todo: string): JsonObject => ({...subsequent(position, todo),
      health_check: todo === "todo-counterexample" ? "The comparison rejected the proposed explanation." : "Repeated validation.",
      progress_observation: typed ? {...progress, work_item_id: todo, fingerprint: `result-${position}`} : null});
    const counterexample = observation(2, "todo-counterexample");
    const rows = [decision, counterexample, ...Array.from({length: 12}, (_, i) => observation(i + 3, "todo-busy"))];
    const input = {...strideRequest, rows};
    const context = projectReplanContext(input);
    const follow = followthrough(context);
    const evidence = typed ? follow.observations : follow.ordinary_work.evidence;
    assert.equal(evidence.length, 6);
    assert.deepEqual(evidence.map((row: JsonObject) => row.todo_id),
      [...Array(5).fill("todo-busy"), "todo-counterexample"], "source order is retained within the balanced window");
    const ref = evidence[5].evidence_ref;
    const work = follow.planned_work[1];
    assert.deepEqual(typed ? work.observation_refs : work.ordinary_evidence_refs, [ref]);
    assert.equal(typed ? follow.omitted_observation_count : follow.ordinary_work.omitted_count, 7);
    assert.equal(typed ? follow.recorded_progress_count : follow.ordinary_work.recorded_count, 13);
    assert.equal(validateReplanContext(context), context);
    assert.equal(resolvedEvidence(projectReplanContext({...input, operation: "resolve", evidence_ref: ref})).health_check,
      counterexample.health_check);
    const previous = follow.previous_decision.evidence_ref;
    const review = {previous_review: {reference_decision_ref: previous, adoption: "executed",
      information_gain: "new_evidence", goal_gain: "unknown", evidence_refs: [ref], lesson: "Retain the negative comparison."}};
    const replay = projectReplanContext({...input, operation: "review_evidence", previous_decision_ref: previous, evidence_refs: [ref]});
    assert.equal(strideReviewMismatch(review, context), null);
    assert.equal(strideReviewMismatch(review, context, replay), null);
    const unscoped = {evidence_ref: ref, available: true, subsequent: true, declared_work: true};
    assert.match(String(strideReviewMismatch(review, context, {...replay, citations: [unscoped]})), /inconsistent/);
    assert.deepEqual(projectReplanContext({...input, stride_strategy: "off"}).decision_followthrough, follow);
    assert.deepEqual(projectReplanContext({...input, rows: [...rows].reverse()}).decision_followthrough, follow);
    assert.equal(follow.execution_and_goal_gain, "unknown");
  }
});

test("declared work returns canonical state and only its subsequent observations", () => {
  const decision = reviewed(2);
  decision._source_facts.planned_todo_ids = ["todo-experiment", "todo-unavailable"];
  const before = {...subsequent(1, "todo-experiment"),
    progress_observation: {...progress, work_item_id: "todo-experiment", fingerprint: "before"}};
  const experiment = {...subsequent(3, "todo-experiment"),
    progress_observation: {...progress, work_item_id: "todo-experiment", fingerprint: "negative-result"}};
  const other = {...subsequent(4, "todo-other"),
    progress_observation: {...progress, work_item_id: "todo-other", fingerprint: "other"}};
  const context = projectReplanContext({...strideRequest, rows: [before, decision, experiment, other],
    todo_items: [{todo_id: "todo-experiment", role: "agent", status: "done", claimed_by: null,
      task_class: "advancement_task", action_kind: "bounded_probe", text: "Private text stays outside this read model."},
    {todo_id: "todo-other", role: "agent", status: "open", claimed_by: "agent-a"}]});
  const follow = followthrough(context);
  assert.equal(follow.todo_source_available, true);
  assert.equal(follow.execution_and_goal_gain, "unknown");
  assert.equal(follow.planned_work.length, 2);
  const work = follow.planned_work[0];
  assert.equal(work.todo_id, "todo-experiment");
  assert.deepEqual(work.current, {status: "done", claimed_by: null,
    task_class: "advancement_task", action_kind: "bounded_probe"});
  assert.equal(work.observation_refs.length, 1);
  assert.equal(follow.observations.find((row: JsonObject) => row.evidence_ref === work.observation_refs[0])!.coverage_ref,
    "negative-result");
  assert.equal(follow.planned_work[1].current, null);
  assert.deepEqual(follow.planned_work[1].observation_refs, []);
  const withoutSource = projectReplanContext({...strideRequest, rows: [decision, experiment]});
  const withoutSourceFollow = followthrough(withoutSource);
  assert.equal(withoutSourceFollow.todo_source_available, false);
  assert.equal(withoutSourceFollow.planned_work[0].current, null);
  assert.deepEqual(validateReplanContext(context), context);
  // Live work state changes the review basis, never the historical decision identity.
  assert.equal(withoutSourceFollow.previous_decision.evidence_ref,
    follow.previous_decision.evidence_ref);
  assert.equal(followthrough(projectReplanContext({...request, rows: [decision], todo_items: [{invalid: true}]})).planned_work[0].current, null);
  for (const patch of [{todo_source_available: false},
    {planned_work: [{...work, observation_refs: ["evidence:invented"]}]},
    {planned_work: [work, work]}, {omitted_planned_work_count: -1}]) {
    assert.throws(() => validateReplanContext({...context,
      decision_followthrough: {...follow, ...patch}}), /planned work/);
  }
  const unrelated = Array.from({length: 12}, (_, i) => ({...subsequent(i + 5, "todo-other"),
    progress_observation: {...progress, work_item_id: "todo-other", fingerprint: "unrelated-" + i}}));
  const crowded = projectReplanContext({...strideRequest, rows: [decision, experiment, ...unrelated]});
  const crowdedFollow = followthrough(crowded);
  assert.equal(crowdedFollow.observations.length, 6);
  assert.equal(crowdedFollow.omitted_observation_count, 7);
  assert.equal(crowdedFollow.planned_work[0].observation_refs.length, 1);
});

function autonomousReviewed(position = 0, obligation = "replan-first"): SourcedRow {
  const legacy = reviewed(position);
  const source = legacy._source_facts as JsonObject;
  const ack = source.autonomous_replan_ack as JsonObject;
  const identity = settlementIdentityPayload({goal_id: "goal-a", agent_id: "agent-a",
    turn_instance_id: String(source.turn_instance_id), replan_obligation_id: obligation});
  return {...legacy, todo_id: undefined, _source_facts: {...source, todo_id: null,
    replan_obligation_id: obligation, settlement_identity: identity,
    autonomous_replan_ack: {...ack, semantic_delta: {...ack.semantic_delta as JsonObject, obligation_id: obligation}}}};
}

test("inbox progress stays in history but cannot stand in for work on a bound or retained Todo", () => {
  const lane = "work_lane-aaaaaaaaaaaaaaaa";
  const identity = settlementIdentityPayload({goal_id: "goal-a", agent_id: "agent-a",
    turn_instance_id: "turn-lane", work_lane_obligation_id: lane});
  const inbox = {...row(2), work_lane_obligation_id: lane,
    progress_observation: {...progress, work_item_id: lane, result_class: "advanced", fingerprint: "inbox"},
    _source_facts: {...identity, history_position: 2, settlement_identity: identity}};
  const unbound = autonomousReviewed();
  const source = unbound._source_facts;
  const ack = source.autonomous_replan_ack as JsonObject;
  const vision = source.agent_vision as JsonObject;
  const retained = {...unbound, _source_facts: {...source, planned_todo_ids: ["todo-a"],
    agent_vision: {...vision, vision_patch: {acceptance_summary: "Keep measuring."}, todo_delta: ["retain:todo-a"],
      path_delta: {...vision.path_delta as JsonObject, outcome: "continue"}},
    autonomous_replan_ack: {...ack, semantic_delta: {...ack.semantic_delta as JsonObject,
      trigger_kinds: ["periodic_review_due"]}}}};
  const obligation = {...request.obligation, obligation_id: "replan-aaaaaaaaaaaaaaaa"};
  const open = projectReplanContext({...strideRequest, obligation, rows: [unbound, inbox]});
  const ref = followthrough(open).observations[0]!.evidence_ref;
  for (const previous of [reviewed(), retained]) {
    const input = {...strideRequest, obligation, rows: [previous, inbox]};
    const context = projectReplanContext(input);
    const follow = followthrough(context);
    assert.ok(evidenceRows(context).some(row => row.evidence_ref === ref));
    assert.deepEqual(follow.observations, []);
    assert.equal(follow.recorded_progress_count, 1);
    assert.equal(follow.result_counts.advanced, 1);
    assert.equal(follow.omitted_observation_count, 1);
    assert.deepEqual(validateReplanContext(context), context);
    const example = normalizeStrideDecision(strideControlContract(context, obligation.obligation_id).minimal_example)[0]!;
    const review = example.previous_review as JsonObject;
    assert.deepEqual(review.evidence_refs, []);
    const replayInput = {...input, operation: "review_evidence", previous_decision_ref: follow.previous_decision.evidence_ref};
    assert.equal(strideReviewMismatch(example, context,
      projectReplanContext({...replayInput, evidence_refs: review.evidence_refs})), null);
    const replay = projectReplanContext({...replayInput, evidence_refs: [ref]});
    assert.deepEqual((replay.citations as JsonObject[])[0]!.linked_todo_ids, []);
    assert.match(String(strideReviewMismatch({previous_review: {...review, evidence_refs: [ref]}},
      context, replay)), /bound Todo/);
    const mixed = projectReplanContext({...input, rows: [...input.rows, subsequent(3)]});
    assert.deepEqual(followthrough(mixed).observations.map(row => row.coverage_ref), ["probe-3"]);
    const mixedExample = strideControlContract(mixed, obligation.obligation_id).minimal_example;
    assert.equal(strideReviewMismatch(normalizeStrideDecision(mixedExample)[0]!, mixed), null);
  }
});

test("autonomous decisions return through their own binding and resolve without a fabricated Todo", () => {
  const latest = autonomousReviewed(2);
  const rows = [reviewed(), latest, subsequent(3)];
  const context = projectReplanContext({...strideRequest, rows});
  const follow = followthrough(context);
  assert.equal(follow.previous_decision.turn_instance_id, "turn-3");
  assert.equal(follow.previous_decision.replan_obligation_id, "replan-first");
  assert.equal(follow.previous_decision.todo_id, null);
  assert.equal(follow.recorded_progress_count, 1);
  assert.equal(follow.execution_and_goal_gain, "unknown");
  assert.deepEqual(validateReplanContext(context), context);
  const resolve = {...request, operation: "resolve", evidence_ref: follow.previous_decision.evidence_ref, rows};
  assert.deepEqual(projectReplanContext(resolve).evidence, follow.previous_decision);
  assert.throws(() => projectReplanContext({...resolve, rows: [autonomousReviewed(2, "replan-other")]}), /unavailable/);
  const ordinary = projectReplanContext({...request, rows});
  assert.deepEqual(projectReplanContext({...request, rows, stride_strategy: "off"}), ordinary);
  assert.equal(followthrough(ordinary).previous_decision.evidence_ref, follow.previous_decision.evidence_ref);
});

test("a successor closeout carries its own decision and links the executed Todo", () => {
  const obligation = "replan-1111111111111111";
  const todo = "todo_fixture_successor";
  const decision = autonomousReviewed(2, obligation);
  const source = decision._source_facts as JsonObject;
  const ack = source.autonomous_replan_ack as JsonObject;
  const delta = {...ack.semantic_delta as JsonObject, outcomes: ["new_runnable_successor"],
    satisfying_outcomes: ["new_runnable_successor"], successor_todo_id: todo,
    successor_origin_obligation_id: "replan-2222222222222222",
    successor_binding: {action_kind: "validate", target_key: "comparison-result"}};
  source.autonomous_replan_ack = {...ack, source: "refresh_state", semantic_delta: delta};
  source.planned_todo_ids = ["todo_other"];
  const prior = reviewed();
  const rows = [prior, subsequent(1, todo), decision, subsequent(3, todo), subsequent(4, "todo_other")];
  const context = projectReplanContext({...strideRequest, rows,
    todo_items: [{todo_id: todo, role: "agent", status: "done"}]});
  const follow = followthrough(context);
  const previous = follow.previous_decision;
  assert.equal(previous.turn_instance_id, "turn-3");
  assert.equal(previous.replan_obligation_id, obligation);
  assert.equal(follow.execution_and_goal_gain, "unknown");
  assert.equal(follow.planned_work[0].current!.status, "done");
  assert.deepEqual(follow.planned_work.map(work => work.todo_id), [todo]);
  const successorResult = follow.observations.find(row => row.coverage_ref === "probe-3")!;
  const unrelatedResult = follow.observations.find(row => row.coverage_ref === "probe-4")!;
  assert.deepEqual(follow.planned_work[0].observation_refs, [successorResult.evidence_ref]);
  assert.deepEqual(validateReplanContext(context), context);
  const resolve = {...request, operation: "resolve", evidence_ref: previous.evidence_ref, rows};
  assert.deepEqual(projectReplanContext(resolve).evidence, previous);
  const replay = projectReplanContext({...strideRequest, operation: "review_evidence", rows,
    previous_decision_ref: previous.evidence_ref,
    evidence_refs: [successorResult.evidence_ref, unrelatedResult.evidence_ref]});
  assert.deepEqual((replay.citations as JsonObject[]).map(row => row.declared_work), [true, false]);

  const settledAck = source.autonomous_replan_ack as JsonObject;
  const malformed = [
    {autonomous_replan_ack: null},
    {autonomous_replan_ack: {...settledAck, source: "todo_replan_successor_transition"}},
    ...[{outcomes: []}, {obligation_id: "replan-0000000000000000"}, {successor_todo_id: "unusable"},
      {successor_origin_obligation_id: null}, {successor_binding: {action_kind: "validate"}}]
      .map(patch => ({autonomous_replan_ack: {...settledAck, semantic_delta: {...delta, ...patch}}})),
    {agent_vision: {...source.agent_vision as JsonObject, path_delta: null}},
    {agent_vision: {...source.agent_vision as JsonObject, stride_decision: {schema_version: "future"}}},
    {turn_instance_id: "foreign-turn"}, {goal_id: "foreign-goal"}, {agent_id: "foreign-agent"},
  ];
  for (const patch of malformed) {
    const invalid = {...decision, _source_facts: {...source, ...patch}};
    const history = [prior, invalid];
    assert.equal(followthrough(projectReplanContext({...strideRequest, rows: history}))
      .previous_decision.turn_instance_id, "turn-1");
    assert.throws(() => projectReplanContext({...resolve, rows: history}), /unavailable/);
  }
  const otherBinding = {...settledAck, semantic_delta: {...delta, successor_todo_id: "todo_new_binding"}};
  assert.throws(() => projectReplanContext({...resolve,
    rows: [{...decision, _source_facts: {...source, autonomous_replan_ack: otherBinding}}]}), /unavailable/);
});

test("autonomous followthrough rejects conflicting identities, bindings and acknowledgements", () => {
  const valid = autonomousReviewed();
  const source = valid._source_facts as JsonObject;
  const identity = source.settlement_identity as JsonObject;
  const ack = source.autonomous_replan_ack as JsonObject;
  const corruptions = [
    ...["schema_version", "goal_id", "agent_id", "turn_instance_id", "effect_id", "binding_kind",
      "binding_id", "replan_obligation_id"].map(key => ({settlement_identity: {...identity, [key]: "wrong"}})),
    {settlement_identity: {...identity, todo_id: "todo-conflict"}},
    {todo_id: "todo-conflict"}, {goal_id: "wrong"}, {agent_id: "wrong"}, {turn_instance_id: "wrong"},
    {replan_obligation_id: null}, {replan_obligation_id: "wrong"},
    {autonomous_replan_ack: {...ack, recorded: false}},
    {autonomous_replan_ack: {...ack, semantic_delta: {...ack.semantic_delta as JsonObject, obligation_id: "wrong"}}},
    {autonomous_replan_ack: {...ack, semantic_delta: {...ack.semantic_delta as JsonObject, accepted: false}}},
    {quota_spend_commit: {schema_version: "quota_spend_commit_receipt_v0", effect_id: identity.effect_id + "#quota_spend"}},
  ];
  for (const patch of corruptions) {
    assert.equal(projectReplanContext({...strideRequest,
      rows: [{...valid, _source_facts: {...source, ...patch}}]}).decision_followthrough, undefined, JSON.stringify(patch));
  }
  assert.equal(projectReplanContext({...strideRequest, rows: [{...valid, todo_id: "todo-conflict"}]}).decision_followthrough, undefined);
  const corruptPath = autonomousReviewed(2);
  (corruptPath._source_facts.agent_vision as JsonObject).path_delta = {outcome: "replan"};
  assert.equal(projectReplanContext({...strideRequest, rows: [reviewed(), corruptPath]}).decision_followthrough, undefined);
});

test("a prior accepted path returns with attributable later observations, never a utility verdict", () => {
  const decision = reviewed();
  const later = subsequent(1);
  const context = projectReplanContext({...strideRequest, from_full_index: true, rows: [decision, later]});
  const follow = context.decision_followthrough as JsonObject;
  assert.equal(follow.recorded_progress_count, 1);
  assert.equal(follow.execution_and_goal_gain, "unknown");
  assert.equal(follow.source_history_complete, true);
  assert.equal(follow.unsequenced_progress_count, 0);
  const previous = follow.previous_decision as JsonObject;
  assert.equal(previous.todo_id, "todo-a");
  const resolve = projectReplanContext({...strideRequest, operation: "resolve", rows: [decision, later],
    evidence_ref: previous.evidence_ref});
  assert.deepEqual((resolve.evidence as JsonObject).path_delta, previous.path_delta);
  assert.ok(!("_source_facts" in (resolve.evidence as JsonObject)));
  const changed = {...decision, _source_facts: {...decision._source_facts,
    agent_vision: {schema_version: "goal_vision_replan_contract_v0", agent_id: "agent-a",
      path_delta: {...previous.path_delta as JsonObject, changed: ["A replaced decision"]}}}};
  assert.throws(() => projectReplanContext({...strideRequest, operation: "resolve", rows: [changed, later],
    evidence_ref: previous.evidence_ref}), /unavailable/);

  assert.deepEqual((follow.observations as JsonObject[])[0].coverage_ref, "probe-1");
  assert.ok(!("progress_observation" in (follow.observations as JsonObject[])[0]));
  assert.deepEqual(context.uncovered_frontier,
    projectReplanContext({...strideRequest, rows: [decision, later]}).uncovered_frontier);
});

test("append order survives clock skew; replay and accounting do not add research observations", () => {
  const older = reviewed();
  const latest = {...reviewed(2), generated_at: row(0).generated_at, observed_at: 0};
  const before = subsequent(1);
  const after = {...subsequent(3), generated_at: row(-1).generated_at, observed_at: -1};
  const [, accounting] = pair(5);
  const context = projectReplanContext({...strideRequest, rows: [older, before, latest, after, after, accounting]});
  const follow = context.decision_followthrough as JsonObject;
  assert.equal((follow.previous_decision as JsonObject).turn_instance_id, "turn-3");
  assert.equal(follow.recorded_progress_count, 1);
  assert.equal((follow.observations as JsonObject[])[0].coverage_ref, "probe-3");
});

test("bounded detail retains the full denominator and missing order remains visible", () => {
  const context = projectReplanContext({...strideRequest,
    rows: [reviewed(), ...Array.from({length: 9}, (_, i) => subsequent(i + 1)), row(12)]});
  const follow = context.decision_followthrough as JsonObject;
  assert.equal(follow.recorded_progress_count, 9);
  assert.equal((follow.observations as JsonObject[]).length, 6);
  assert.equal(follow.omitted_observation_count, 3);
  assert.equal(follow.unsequenced_progress_count, 1);
  assert.equal(follow.source_history_complete, false);
});

test("missing, unaccepted or corrupt latest decision cannot impersonate an evidenced review", () => {
  const valid = reviewed();
  const facts = valid._source_facts as JsonObject;
  for (const patch of [{agent_vision: null}, {autonomous_replan_ack: null},
    {settlement_identity: null}, {turn_instance_id: "unrelated"}]) {
    const context = projectReplanContext({...strideRequest, rows: [{...valid, _source_facts: {...facts, ...patch}}]});
    assert.equal(context.decision_followthrough, undefined);
  }
  const newer = reviewed(2);
  const corrupt = {...newer, _source_facts: {...newer._source_facts,
    agent_vision: {schema_version: "goal_vision_replan_contract_v0", agent_id: "agent-a",
      path_delta: {outcome: "replan"}}}};
  assert.equal(projectReplanContext({...strideRequest, rows: [valid, corrupt]}).decision_followthrough, undefined);
});

test("another lane or retired Goal instance never supplies current decision evidence", () => {
  const valid = reviewed();
  const other = {...valid, agent_id: "agent-b"};
  assert.equal(projectReplanContext({...strideRequest, rows: [other]}).decision_followthrough, undefined);
  const oldRef = {goal_id: "goal-a", goal_instance_id: "instance-old"};
  const currentRef = {...oldRef, goal_instance_id: "instance-current"};
  const old = {...valid, _source_facts: {...valid._source_facts, goal_ref: oldRef}};
  const exact = {...strideRequest, goal_facts: {goal_ref: currentRef}};
  const empty = projectReplanContext({...exact, rows: []});
  for (const foreign of [old, other, valid]) {
    assert.deepEqual(projectReplanContext({...exact, rows: [foreign]}), empty);
  }
  const current = {...valid, _source_facts: {...valid._source_facts, goal_ref: currentRef}};
  assert.deepEqual(((projectReplanContext({...strideRequest, goal_facts: {goal_ref: currentRef}, rows: [current]})
    .decision_followthrough as JsonObject).previous_decision as JsonObject).goal_ref, currentRef);
});

test("stall frontier projects its current strategy through the shared outcome owner", () => {
  for (const kind of ["typed_progress_repeat", "no_progress_streak", "repeated_action_loop"]) {
    const obligation = {...request.obligation, triggers: [{kind}],
      replan_context: {stride_strategy: "off"}};
    const enabled = projectReplanContext({...request, obligation, stride_strategy: "evidence_conditioned_v1"});
    assert.ok(((enabled.uncovered_frontier as JsonObject).required_any_of as string[])
      .includes("fresh_vision_path_outcome"));
    // Legacy "off" input is accepted on read/transport but cannot opt live contexts out of stride.
    const off = projectReplanContext({...request, obligation, stride_strategy: "off"});
    assert.equal(off.stride_strategy, "evidence_conditioned_v1");
    assert.equal(((off.uncovered_frontier as JsonObject).required_any_of as string[])
      .includes("fresh_vision_path_outcome"), true);
    const restricted = projectReplanContext({...request, stride_strategy: "evidence_conditioned_v1",
      obligation: {...obligation, satisfying_semantic_outcomes: ["new_runnable_successor"]}});
    assert.deepEqual((restricted.uncovered_frontier as JsonObject).required_any_of, ["new_runnable_successor"]);
  }
});

test("historical off inputs preserve followthrough and use the live strategy for new contexts", () => {
  const rows = [reviewed(), subsequent(1)];
  const ordinary = projectReplanContext({...request, rows});
  const off = projectReplanContext({...request, rows, stride_strategy: "off"});
  assert.deepEqual(off, ordinary);
  assert.deepEqual(off.decision_followthrough, projectReplanContext({...strideRequest, rows}).decision_followthrough);
  assert.deepEqual(validateReplanContext(off), off);
  const enabled = projectReplanContext({...strideRequest, rows});
  assert.equal(enabled.stride_strategy, "evidence_conditioned_v1");
  assert.deepEqual(validateReplanContext(enabled), enabled);
  for (const patch of [{execution_and_goal_gain: "advanced"}, {recorded_progress_count: -1},
    {omitted_observation_count: 10}, {source_history_complete: null}]) {
    assert.throws(() => validateReplanContext({...enabled, decision_followthrough: {
      ...enabled.decision_followthrough as JsonObject, ...patch}}), /followthrough/);
  }
  assert.deepEqual(validateReplanContext({...enabled, stride_strategy: "off"}).decision_followthrough, enabled.decision_followthrough);

  assert.equal(enabled.context_id, off.context_id);
  for (const field of ["evidence", "coverage_ledger", "uncovered_frontier", "evidence_count"]) {
    assert.deepEqual(enabled[field], off[field]);
  }
  for (const version of ["future_v2", null, 1]) {
    assert.throws(() => projectReplanContext({...request, rows, stride_strategy: version}), /stride_strategy/);
  }
});

test("reduction preserves raw counts, negative coverage, obligation and immutable resolution", () => {
  const [work, accounting] = pair();
  const legacy = [work, accounting].map(({_source_facts: _source, ...row}) => row);
  const before = projectReplanContext({...request, rows: legacy});
  const after = projectReplanContext({...request, rows: [work, accounting]});
  assert.equal((after.evidence as JsonObject[]).length, 1);
  for (const key of ["evidence_count", "coverage_ledger", "coverage_count", "uncovered_frontier", "obligation_id", "core_goal"])
    assert.deepEqual(after[key], before[key]);
  for (const row of before.evidence as JsonObject[]) {
    const resolved = projectReplanContext({...request, rows: [work, accounting], operation: "resolve", evidence_ref: row.evidence_ref});
    assert.equal((resolved.evidence as JsonObject).recommended_action, work.recommended_action);
    assert.ok(!("_source_facts" in (resolved.evidence as JsonObject)));
  }
});

test("an unpaired grouped occurrence keeps the group's full continuation", () => {
  const [work, accounting] = pair();
  const {_source_facts: _source, ...unpaired} = {...accounting, ...row(3), progress_observation: null};
  const context = projectReplanContext({...request, rows: [work, accounting, unpaired]});
  const evidence = context.evidence as JsonObject[];
  assert.equal(evidence.length, 2);
  assert.equal(evidence[0].occurrences, 2);
  assert.ok(String(evidence[0].summary).includes(String(work.recommended_action)));
});

test("a display cap cannot remove a continuation whose work is not displayed", () => {
  const [work, accounting] = pair();
  const others = Array.from({length: 30}, (_, i) => ({...row(i + 10),
    health_check: "Independent validation " + i}));
  const latestAccounting = {...accounting, ...row(100), progress_observation: null};
  const context = projectReplanContext({...request, rows: [work, latestAccounting, ...others]});
  // Result/route diversity selects another work row; recency admits this
  // accounting row while its exact work row is outside the cap.
  assert.equal((context.evidence as JsonObject[]).length, 24);
  assert.equal(context.evidence_count, 32);
  assert.equal(context.coverage_count, 1);
  assert.ok((context.evidence as JsonObject[]).some(item => String(item.summary).includes(String(work.recommended_action))));
});

test("independent accounting, mismatched identities and actual progress are never hidden", () => {
  const [work, accounting] = pair();
  const source = accounting._source_facts as JsonObject;
  for (const altered of [accounting, {...accounting, progress_observation: progress},
    {...accounting, _source_facts: {...source, turn_instance_id: "another-turn"}},
    {...accounting, _source_facts: {...source, health_check_digest: null}, health_check: "Validation failed"}]) {
    const context = projectReplanContext({...request, rows: altered === accounting ? [altered] : [work, altered]});
    assert.equal((context.evidence as JsonObject[]).length, altered === accounting ? 1 : 2);
  }
});

test("invalid source digest shapes cannot authorize accounting reduction", () => {
  const hex = "b".repeat(64);
  for (const bad of [hex.slice(1), hex + "b", hex.toUpperCase(), "g".repeat(64), `sha256:${hex}`]) {
    for (const field of ["recommended_action_digest", "delivery_outcome_digest"]) {
      const rows = pair().map(item => ({...item,
        ...(field === "delivery_outcome_digest" ? {delivery_outcome: "verified result"} : {}),
        _source_facts: {...item._source_facts as JsonObject, [field]: bad}}));
      const context = projectReplanContext({...request, rows});
      assert.equal((context.evidence as JsonObject[]).length, 2, `${field}: ${bad}`);
      assert.ok((context.evidence as JsonObject[]).every(item =>
        String(item.summary).includes(String(rows[0].recommended_action))));
    }
  }
});

test("blocked and unchanged observations never count as advanced work; caps preserve result totals", () => {
  const observations = Array.from({length: 13}, (_, i) => ({...subsequent(i + 3),
    delivery_outcome: i === 0 ? "outcome_progress" : "outcome_gap",
    progress_observation: {...progress, fingerprint: "mixed-" + i,
      result_class: i === 0 ? "advanced" : i < 11 ? "blocked" : "unchanged"}}));
  const context = projectReplanContext({...request, rows: [reviewed(2), ...observations]});
  const follow = followthrough(context);
  assert.equal(follow.recorded_progress_count, 13);
  assert.deepEqual(follow.result_counts, {advanced: 1, blocked: 10, unchanged: 2,
    exploration_exhausted: 0, no_followup: 0});
  assert.equal(follow.observations.length, 6);
  assert.equal(follow.omitted_observation_count, 7);
  assert.equal(follow.execution_and_goal_gain, "unknown");
  assert.ok(follow.observations.every((row: JsonObject) => typeof row.result_class === "string" && row.delivery_outcome));
  assert.deepEqual(validateReplanContext(context), context);
  assert.throws(() => validateReplanContext({...context, decision_followthrough: {...follow,
    result_counts: {...follow.result_counts, advanced: 13}}}), /result counts/);
  assert.throws(() => validateReplanContext({...context, decision_followthrough: {...follow,
    observations: [{...follow.observations[0], result_class: "invented"}]}}), /followthrough/);
});


test("shared acceptance stays in the review basis when another outcome owner changes", () => {
  const acceptance = {outcome_requirements: {outcomes: [{outcome_id: "shared-result",
    owner_agent_id: "agent-b", requirements: [{id: "verified", planning_satisfied: true}]}]}};
  const original = projectReplanContext({...request, stride_strategy: "evidence_conditioned_v1",
    goal_facts: {registry_objective: "Deliver the shared result", acceptance_contract: acceptance}});
  const changed = structuredClone(acceptance);
  changed.outcome_requirements.outcomes[0].requirements[0].planning_satisfied = false;
  const current = projectReplanContext({...request, stride_strategy: "evidence_conditioned_v1",
    goal_facts: {registry_objective: "Deliver the shared result", acceptance_contract: changed}});
  assert.notEqual(original.context_id, current.context_id);
  assert.deepEqual((current.core_goal as JsonObject).acceptance_contract, changed);
  assert.equal((original.core_goal as JsonObject).objective, (current.core_goal as JsonObject).objective);
});

test("replan_context runs todo_backlog_hygiene_v0 in-process with done anchors and anti-spin digest suppression", () => {
  const healthyTodos = [
    {todo_id: "todo_open_01", role: "agent", status: "open", claimed_by: "agent-a"},
    {todo_id: "todo_wait_02", role: "agent", status: "deferred", claimed_by: "agent-a",
      resume_when: "resume_at:2026-12-10T00:00:00Z", resume_ready: false},
  ];
  const healthy = projectReplanContext({
    ...request,
    observed_at: "2026-12-07T10:00:00Z",
    todo_items: healthyTodos,
  });
  const healthyHygiene = healthy.todo_backlog_hygiene as JsonObject;
  assert.equal(healthyHygiene.schema_version, "todo_backlog_hygiene_v0");
  assert.equal((healthyHygiene.totals as JsonObject).requires_replan_triage, false);
  assert.equal((healthyHygiene.replan_triage_hint as JsonObject).triage_recommended, false);
  assert.equal(validateReplanContext(healthy), healthy);

  const highSeverityTodos = [
    {todo_id: "todo_done_anchor", role: "agent", status: "done", done: true, claimed_by: "agent-a"},
    {todo_id: "todo_stale_done", role: "agent", status: "deferred", claimed_by: "agent-a",
      resume_when: "todo_done:todo_done_anchor", resume_ready: false},
    {todo_id: "todo_dangling_dep", role: "agent", status: "deferred", claimed_by: "agent-a",
      resume_when: "todo_done:todo_missing_999", resume_ready: false},
  ];
  const flagged = projectReplanContext({
    ...request,
    observed_at: "2026-12-07T10:00:00Z",
    todo_items: highSeverityTodos,
  });
  const flaggedHygiene = flagged.todo_backlog_hygiene as JsonObject;
  assert.equal((flaggedHygiene.counts_by_finding as JsonObject).stale_unsatisfied_done_dependency, 1);
  assert.equal((flaggedHygiene.counts_by_finding as JsonObject).dangling_dependency_deferred, 1);
  assert.equal((flaggedHygiene.totals as JsonObject).requires_replan_triage, true);
  assert.equal((flaggedHygiene.replan_triage_hint as JsonObject).triage_recommended, true);
  assert.equal((flaggedHygiene.replan_triage_hint as JsonObject).suppressed_by_digest, false);
  assert.equal(validateReplanContext(flagged), flagged);
  assert.notEqual(flagged.context_id, healthy.context_id);

  // Accepted prior decision citing backlog-hygiene:<summary_digest> suppresses repeat spin on unchanged backlog.
  const digest = String(flaggedHygiene.summary_digest);
  const ackRow = reviewed(0);
  const ackFacts = ackRow._source_facts as JsonObject;
  const ackVision = ackFacts.agent_vision as JsonObject;
  const ackPath = ackVision.path_delta as JsonObject;
  ackPath.evidence_refs = ["evidence:review-basis", `backlog-hygiene:${digest}`];
  const suppressed = projectReplanContext({
    ...request,
    rows: [ackRow],
    observed_at: "2026-12-07T14:00:00Z",
    todo_items: highSeverityTodos,
  });
  const suppressedHygiene = suppressed.todo_backlog_hygiene as JsonObject;
  assert.equal(suppressedHygiene.summary_digest, digest);
  assert.equal((suppressedHygiene.totals as JsonObject).requires_replan_triage, true);
  assert.equal((suppressedHygiene.replan_triage_hint as JsonObject).suppressed_by_digest, true);
  assert.equal((suppressedHygiene.replan_triage_hint as JsonObject).triage_recommended, false);
  assert.equal(validateReplanContext(suppressed), suppressed);

  // Malformed todo_backlog_hygiene fails closed in validateReplanContext.
  assert.throws(() => validateReplanContext({
    ...flagged,
    todo_backlog_hygiene: {...flaggedHygiene, summary_digest: "not-a-sha256"},
  }), /summary_digest/);

  // Clean open-only scans omit dead todo_backlog_hygiene diagnostics, matching quota_selection and turn_envelope.
  const cleanOpenOnly = projectReplanContext({
    ...request,
    observed_at: "2026-12-07T10:00:00Z",
    todo_items: [
      {todo_id: "todo_open_only_01", role: "agent", status: "open", claimed_by: "agent-a"},
    ],
  });
  assert.equal("todo_backlog_hygiene" in cleanOpenOnly, false);
  assert.equal(validateReplanContext(cleanOpenOnly), cleanOpenOnly);
});

test("a peer refreshing its own review notes does not invalidate another member's unchanged decision", () => {
  function project(owner: string, revision: number, facts: JsonObject = {}, whole = false) {
    const review = {id: "ready", conclusion: "met", basis_current: true, independently_verified: false,
      ...(!whole && {basis_digest: "a".repeat(64)}), evidence_refs: ["observation-" + revision], note: "Checked " + revision, ...facts};
    const outcome = {id: "other-result", owner_agent_id: owner, revision, basis_digest: "c".repeat(64), requirements: [
      {id: "ready", status: "unverified", planning_satisfied: true, agent_review: review},
    ]};
    const acceptance = {outcome_requirements: {schema_version: "loopx_goal_outcomes_v0",
      current_lifetime: true, revision, outcomes: [outcome]}};
    const context = projectReplanContext({...request, goal_facts: {acceptance_contract: acceptance}});
    assert.deepEqual((context.core_goal as JsonObject).acceptance_contract, acceptance);
    return context.context_id;
  }
  const first = project("agent-b", 1);
  assert.equal(project("agent-b", 2), first);
  // Whole-outcome review and review records carry the basis on the outcome.
  assert.equal(project("agent-b", 1, {}, true), project("agent-b", 2, {}, true));
  assert.notEqual(project("agent-a", 1, {}, true), project("agent-a", 2, {}, true));
  assert.notEqual(project("agent-b", 1, {basis_current: false}, true), project("agent-b", 2, {basis_current: false}, true));
  assert.notEqual(project("agent-a", 1), project("agent-a", 2));
  for (const change of [{conclusion: "unmet"}, {basis_current: false}, {independently_verified: true},
    {basis_digest: "b".repeat(64)}]) assert.notEqual(project("agent-b", 2, change), first);
});

test("a larger scan with the same findings preserves review identity, including off-page findings", () => {
  const todos = Array.from({length: 24}, (_, i) => ({todo_id: "todo_wait_" + i, role: "agent", status: "deferred",
    claimed_by: "agent-b", resume_when: "todo_done:todo_missing_" + i, resume_ready: false}));
  const project = (items: JsonObject[]) => projectReplanContext({...request, todo_items: items,
    observed_at: "2026-12-07T10:00:00Z"});
  const initial = project(todos);
  const extra = project([...todos, {todo_id: "todo_other", role: "agent", claimed_by: "agent-b", status: "open"}]);
  const report = initial.todo_backlog_hygiene as JsonObject;
  assert.notEqual(report.summary_digest, (extra.todo_backlog_hygiene as JsonObject).summary_digest);
  assert.equal(initial.context_id, extra.context_id);
  const waiting = {todo_id: "todo_other", role: "agent", claimed_by: "agent-b",
    resume_when: "resume_at:2026-12-10T00:00:00Z", resume_ready: false};
  for (const status of ["deferred", "blocked"]) {
    const current = project([...todos, {...waiting, status}]);
    const updated = current.todo_backlog_hygiene as JsonObject;
    assert.equal((updated.totals as JsonObject).healthy_waiting_count, 1);
    assert.notEqual(updated.summary_digest, (extra.todo_backlog_hygiene as JsonObject).summary_digest);
    assert.equal(current.context_id, extra.context_id, status);
    const broken = project([...todos, {...waiting, status, resume_when: null}]);
    assert.notEqual(broken.context_id, current.context_id);
  }
  const displayed = new Set((report.findings as JsonObject[]).map(row => row.todo_id));
  const hidden = todos.find(row => !displayed.has(row.todo_id))!;
  assert.ok(hidden);
  const changed = project(todos.map(row => row === hidden ? {...row, resume_when: "todo_done:todo_other_missing"} : row));
  assert.notEqual(initial.context_id, changed.context_id);
});

test("cadence continuation requires attributable subsequent delivery beyond the display window", () => {
  const decision = reviewed(1);
  const previous = followthrough(projectReplanContext({...strideRequest, rows: [decision]})).previous_decision;
  const ref = (row: JsonObject) => evidenceRows(projectReplanContext({...strideRequest, rows: [row]}))[0].evidence_ref;
  const replay = (row: JsonObject, citation = ref(row)) => projectReplanContext({...strideRequest,
    operation: "review_evidence", continuation_todo_id: "todo-a", previous_decision_ref: previous.evidence_ref,
    evidence_refs: ["artifact:inputs", citation], rows: [decision, row, ...Array.from({length: 30}, (_, i) => subsequent(i + 3))]});
  const outcome = {delivery_outcome: "outcome_progress"};
  const work = {...subsequent(2), ...outcome};
  const ordinary = {...work, progress_observation: null, delivery_outcome: "primary_goal_outcome"};
  for (const item of [work, ordinary]) {
    assert.deepEqual(replay(item), {previous_decision_ref: previous.evidence_ref, continuation_todo_id: "todo-a",
      evidence_ref: ref(item)});
  }
  for (const item of [
    {...work, delivery_outcome: "outcome_gap"}, {...work, delivery_outcome: "surface_only"},
    {...work, progress_observation: progress}, {...work, progress_observation: {...progress, result_class: "blocked"}},
    {...subsequent(0), ...outcome}, {...subsequent(2, "todo-b"), ...outcome},
    {...ordinary, classification: "quota_slot_spent"},
    {...ordinary, _source_facts: {...work._source_facts, settlement_identity: null}},
  ]) assert.equal(replay(item).evidence_ref, null);
  const conflict = {...work, _source_facts: {...work._source_facts, turn_instance_id: "other"}};
  assert.equal(replay(conflict, ref(work)).evidence_ref, null);
  const alias = String(ref(ordinary));
  assert.equal(replay({...work, progress_observation: {...progress, result_class: "advanced", evidence_ids: [alias]}},
    alias).evidence_ref, null);
});

test("periodic review can compare successful work before a metric or a repair fails", () => {
  const work = (time: number, todo: string): SourcedRow => ({...pair(time, todo)[0], delivery_outcome: "outcome_progress",
    progress_observation: null, health_check: "Imported sample " + time});
  const first = work(1, "todo_alpha"), second = work(2, "todo_beta"), third = work(3, "todo_beta");
  const trigger = {kind: "periodic_review_due", agent_id: request.agent_id,
    oldest_counted_generated_at: second.generated_at, latest_generated_at: third.generated_at};
  const review = (rows: JsonObject[], triggers: JsonObject[] = [trigger]) =>
    projectReplanContext({...request, rows, obligation: {...request.obligation, triggers}});
  const sample = (context: JsonObject) => ((context.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
  const input = [first, second, third, pair(3, "todo_beta")[1], third];
  const result = review(input);
  const examples = sample(result);
  assert.deepEqual(examples.map(item => item.todo_id), ["todo_beta", "todo_alpha", "todo_beta"]);
  assert.deepEqual(examples.map(item => evidenceRows(result).find(entry => entry.evidence_ref === item.evidence_ref)?.generated_at), [third.generated_at, first.generated_at, second.generated_at]);
  assert.deepEqual(evidenceRows(result).map(item => item.evidence_ref),
    evidenceRows(review(input, [])).map(item => item.evidence_ref));
  for (const item of examples) {
    const original = resolvedEvidence(projectReplanContext({...request, operation: "resolve", rows: input,
      evidence_ref: item.evidence_ref}));
    assert.equal(original.todo_id, item.todo_id);
    assert.equal(original._source_facts, undefined);
  }
  assert.deepEqual(sample(review([second, third])).map(item => item.todo_id), ["todo_beta", "todo_beta"]);
  assert.deepEqual(sample(review([first, third])).map(item => item.todo_id), ["todo_beta", "todo_alpha"]);
  assert.deepEqual(sample(review(input, [])), []);
  assert.deepEqual(sample(review(input, [{...trigger, agent_id: "peer"}])), []);
  assert.deepEqual(sample(review([third, {...second, health_check: third.health_check}])), []);
  assert.deepEqual(sample(review([third, {...second, progress_observation: {...progress,
    work_item_id: "todo_beta", result_class: "advanced"}}])).length, 2);
  const question = String((result.work_comparison as JsonObject).question);
  assert.match(question, /unseen variant and a negative control/);
  assert.match(question, /only the fact that should change/);
  assert.match(question, /shared decision and supporting reports/);
  assert.match(question, /wrong fix.*pass/);
  assert.match(question, /retain.*executable/i);
  assert.match(question, /Unrelated work needs no joint action/);
  assert.doesNotMatch(question, /next_probe/); // Authoring belongs to writeback.
  const obligation = "replan-" + "a".repeat(16);
  const plain = strideControlContract(review(input, []), obligation);
  const control = strideControlContract(result, obligation);
  const compact = control.compact_authoring as JsonObject;
  assert.deepEqual(compact.required_probe_fields, ["scope", "minimum_evidence"]);
  assert.deepEqual(control.required_fields, plain.required_fields);
  for (const form of [control, compact]) {
    const example = form.minimal_example as JsonObject;
    const probe = example.next_probe as JsonObject;
    assert.match(String(probe.scope), /same pair/);
    assert.match(String(probe.minimum_evidence), /path reached.*both outcomes/i);
    assert.deepEqual(normalizeStrideDecision(example)[0]!.next_probe, probe);
  }
  // The hint neither changes the ordinary example nor requires a joint experiment.
  const ordinary = plain.minimal_example as JsonObject;
  assert.notDeepEqual(ordinary.next_probe, (control.minimal_example as JsonObject).next_probe);
  assert.deepEqual(normalizeStrideDecision({...control.minimal_example as JsonObject,
    next_probe: ordinary.next_probe})[0]!.next_probe, ordinary.next_probe);
  assert.deepEqual(sample(review(input, [{...trigger, oldest_counted_generated_at: row(5).generated_at,
    latest_generated_at: row(6).generated_at}])), []);
  for (const other of [third, {...third, generated_at: second.generated_at, observed_at: 2, health_check: "Retry"},
    pair(2, "todo_beta")[1], {...second, classification: "quota_monitor_poll"},
    {...second, delivery_outcome: "outcome_gap"}, {...second, agent_id: "peer"},
    {...second, goal_id: "elsewhere"}, {...second, _source_facts: null},
    {...second, _source_facts: {...second._source_facts, goal_ref: {goal_id: "goal-a", goal_instance_id: "retired"}}},
    {...second, progress_observation: {...progress, work_item_id: "todo_beta", result_class: "blocked"}},
    {...second, progress_observation: {...progress, work_item_id: "todo_alpha", result_class: "advanced"}}]) {
    assert.deepEqual(sample(review([third, other])), []);
  }
});

test("historical surface diversity cannot starve recent periodic-review leads out of shown or work_comparison", () => {
  const historical = Array.from({length: 30}, (_, idx) => {
    const base = pair(idx + 1, `todo_hist_${idx}`)[0];
    return {
      ...base,
      delivery_outcome: "outcome_progress",
      health_check: `Historical check ${idx}`,
      progress_observation: {
        ...progress,
        work_item_id: `todo_hist_${idx}`,
        surface_id: `surface_${idx}`,
        fingerprint: `fp_${String(idx).padStart(4, "0")}`,
        result_class: "advanced",
      },
    };
  });
  const makeJournaledWork = (minute: number, todo: string, keyHex: string): SourcedRow => {
    const base = pair(minute, todo)[0];
    return {
      ...base,
      delivery_outcome: "outcome_progress",
      progress_observation: null,
      health_check: `Recent repair ${minute}`,
      _source_facts: {...base._source_facts, turn_journal_key: "sha256:" + keyHex.repeat(64)},
    };
  };
  const repairA = makeJournaledWork(40, "todo_repair_a", "a");
  const unrelated = makeJournaledWork(45, "todo_unrelated", "b");
  const repairB = makeJournaledWork(50, "todo_repair_b", "c");
  const sparseTrigger = {
    kind: "periodic_review_due",
    agent_id: request.agent_id,
    oldest_counted_generated_at: repairB.generated_at,
    latest_generated_at: repairB.generated_at,
  };
  const result = projectReplanContext({
    ...request,
    rows: [...historical, repairA, unrelated, repairB],
    obligation: {...request.obligation, triggers: [sparseTrigger]},
  });
  const shown = evidenceRows(result);
  assert.equal(shown.length, 24);
  const examples = ((result.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
  assert.deepEqual(examples.map(item => item.todo_id), ["todo_repair_b", "todo_unrelated", "todo_repair_a"]);
  for (const item of examples) {
    assert.ok(shown.some(entry => entry.evidence_ref === item.evidence_ref), "every work_comparison example must appear in shown");
  }
});

test("pre-window cross-Todo and same-Todo leads never displace five in-window journaled repairs", () => {
  const historical = Array.from({length: 30}, (_, idx) => {
    const base = pair(idx + 1, `todo_hist_${idx}`)[0];
    return {
      ...base,
      delivery_outcome: "outcome_progress",
      health_check: `Historical check ${idx}`,
      progress_observation: {
        ...progress,
        work_item_id: `todo_hist_${idx}`,
        surface_id: `surface_${idx}`,
        fingerprint: `fp_${String(idx).padStart(4, "0")}`,
        result_class: "advanced",
      },
    };
  });
  const makeJournaledWork = (minute: number, todo: string, keyHex: string): SourcedRow => {
    const base = pair(minute, todo)[0];
    return {
      ...base,
      delivery_outcome: "outcome_progress",
      progress_observation: null,
      health_check: `Repair ${minute}`,
      _source_facts: {...base._source_facts, turn_journal_key: "sha256:" + keyHex.repeat(64)},
    };
  };
  const preSame = makeJournaledWork(43, "todo_same", "1");
  const preOther = makeJournaledWork(44, "todo_other", "2");
  const inWindow = [46, 47, 48, 49, 50].map((minute, idx) =>
    makeJournaledWork(minute, "todo_same", String(idx + 3)),
  );
  const trigger = {
    kind: "periodic_review_due",
    agent_id: request.agent_id,
    oldest_counted_generated_at: inWindow[0]!.generated_at,
    latest_generated_at: inWindow[4]!.generated_at,
  };
  const withoutPreSame = projectReplanContext({
    ...request,
    rows: [...historical, preOther, ...inWindow],
    obligation: {...request.obligation, triggers: [trigger]},
  });
  const withPreSame = projectReplanContext({
    ...request,
    rows: [...historical, preSame, preOther, ...inWindow],
    obligation: {...request.obligation, triggers: [trigger]},
  });
  const inWindowTimes = new Set(inWindow.map(row => row.generated_at));
  for (const ctx of [withoutPreSame, withPreSame]) {
    const shown = evidenceRows(ctx);
    assert.equal(shown.length, 24);
    const examples = ((ctx.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
    assert.equal(examples.length, 6);
    const shownByRef = new Map(shown.map(entry => [String(entry.evidence_ref), String(entry.generated_at)]));
    const covered = new Set<string>();
    for (const item of examples) {
      const ts = shownByRef.get(String(item.evidence_ref));
      assert.ok(ts, "every work_comparison example must appear in shown");
      if (inWindowTimes.has(ts)) covered.add(ts);
    }
    assert.equal(covered.size, 5, "all five in-window journaled repairs must remain covered");
  }
});

test("journaled work-lane progress turns join periodic comparison without displacing in-window Todo repairs", () => {
  const makeJournaledTodo = (minute: number, todo: string, keyHex: string): SourcedRow => {
    const base = pair(minute, todo)[0];
    return {
      ...base,
      delivery_outcome: "outcome_progress",
      progress_observation: null,
      health_check: `Todo repair ${minute}`,
      _source_facts: {...base._source_facts, turn_journal_key: "sha256:" + keyHex.repeat(64)},
    };
  };
  const makeWorkLane = (minute: number, laneHex: string, keyHex: string | null): SourcedRow => {
    const laneId = `work_lane-${laneHex.repeat(16)}`;
    const turnId = `turn-lane-${minute}`;
    const effectId = `goal-a:agent-a:work_lane:${laneId}:${turnId}`;
    const generatedAt = `2026-08-18T00:${String(minute).padStart(2, "0")}:00Z`;
    return {
      goal_id: "goal-a",
      agent_id: "agent-a",
      generated_at: generatedAt,
      observed_at: minute,
      classification: "triage_settled",
      delivery_outcome: "outcome_progress",
      health_check: `Lane review ${minute}`,
      recommended_action: "Continue queue.",
      work_lane_obligation_id: laneId,
      progress_observation: null,
      _source_facts: {
        goal_id: "goal-a",
        agent_id: "agent-a",
        todo_id: null,
        work_lane_obligation_id: laneId,
        turn_instance_id: turnId,
        ...(keyHex ? {turn_journal_key: "sha256:" + keyHex.repeat(64)} : {}),
        settlement_identity: {
          schema_version: "quota_settlement_identity_v1",
          goal_id: "goal-a",
          agent_id: "agent-a",
          turn_instance_id: turnId,
          binding_kind: "work_lane",
          binding_id: laneId,
          work_lane_obligation_id: laneId,
          effect_id: effectId,
        },
      },
    };
  };

  const preOtherTodo = makeJournaledTodo(10, "todo_other", "1");
  const inWindowTodo = makeJournaledTodo(20, "todo_primary", "2");
  const laneA = makeWorkLane(21, "a", "3");
  const laneB = makeWorkLane(22, "b", "4");
  const trigger = {
    kind: "periodic_review_due",
    agent_id: request.agent_id,
    oldest_counted_generated_at: inWindowTodo.generated_at,
    latest_generated_at: laneB.generated_at,
  };
  const mixedRows = [preOtherTodo, inWindowTodo, laneA, laneB];
  const mixed = projectReplanContext({
    ...request,
    rows: mixedRows,
    obligation: {...request.obligation, triggers: [trigger]},
  });
  const mixedExamples = ((mixed.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
  assert.equal(mixedExamples.length, 4);
  assert.equal(mixedExamples[0]?.todo_id, "todo_primary");
  assert.equal(mixedExamples[1]?.todo_id, "todo_other");
  assert.equal(mixedExamples[2]?.work_lane_obligation_id, "work_lane-bbbbbbbbbbbbbbbb");
  assert.equal(mixedExamples[3]?.work_lane_obligation_id, "work_lane-aaaaaaaaaaaaaaaa");
  const mixedShown = new Set(evidenceRows(mixed).map(entry => String(entry.evidence_ref)));
  for (const item of mixedExamples) {
    assert.ok(mixedShown.has(String(item.evidence_ref)));
    const resolved = resolvedEvidence(projectReplanContext({
      ...request,
      operation: "resolve",
      rows: mixedRows,
      evidence_ref: item.evidence_ref,
    }));
    assert.equal(resolved._source_facts, undefined);
    if (item.work_lane_obligation_id) {
      assert.equal(resolved.work_lane_obligation_id, item.work_lane_obligation_id);
    }
  }

  // Six in-window journaled Todo repairs must never be displaced by work-lane turns.
  const sixTodos = [30, 31, 32, 33, 34, 35].map((minute, idx) =>
    makeJournaledTodo(minute, `todo_in_${idx}`, String(idx + 1)),
  );
  const crowded = projectReplanContext({
    ...request,
    rows: [...sixTodos, makeWorkLane(36, "c", "9"), makeWorkLane(37, "d", "a")],
    obligation: {...request.obligation, triggers: [{
      kind: "periodic_review_due",
      agent_id: request.agent_id,
      oldest_counted_generated_at: sixTodos[0]!.generated_at,
      latest_generated_at: "2026-08-18T00:37:00Z",
    }]},
  });
  const crowdedExamples = ((crowded.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
  assert.equal(crowdedExamples.length, 6);
  assert.ok(crowdedExamples.every(item => typeof item.todo_id === "string"));
});

test("work-lane-only periodic review triggers comparison for journaled lanes and rejects conflicting or unjournaled rows", () => {
  const makeWorkLane = (minute: number, laneHex: string, keyHex: string | null): SourcedRow => {
    const laneId = `work_lane-${laneHex.repeat(16)}`;
    const turnId = `turn-lane-only-${minute}`;
    const effectId = `goal-a:agent-a:work_lane:${laneId}:${turnId}`;
    return {
      goal_id: "goal-a",
      agent_id: "agent-a",
      generated_at: `2026-08-18T00:${String(minute).padStart(2, "0")}:00Z`,
      observed_at: minute,
      classification: "triage_settled",
      delivery_outcome: "outcome_progress",
      health_check: "Triage settled.",
      recommended_action: "Continue queue.",
      work_lane_obligation_id: laneId,
      progress_observation: null,
      _source_facts: {
        goal_id: "goal-a",
        agent_id: "agent-a",
        todo_id: null,
        work_lane_obligation_id: laneId,
        turn_instance_id: turnId,
        ...(keyHex ? {turn_journal_key: "sha256:" + keyHex.repeat(64)} : {}),
        settlement_identity: {
          schema_version: "quota_settlement_identity_v1",
          goal_id: "goal-a",
          agent_id: "agent-a",
          turn_instance_id: turnId,
          binding_kind: "work_lane",
          binding_id: laneId,
          work_lane_obligation_id: laneId,
          effect_id: effectId,
        },
      },
    };
  };
  const first = makeWorkLane(10, "a", "1");
  const second = makeWorkLane(11, "b", "2");
  const trigger = {
    kind: "periodic_review_due",
    agent_id: request.agent_id,
    oldest_counted_generated_at: first.generated_at,
    latest_generated_at: second.generated_at,
  };
  const valid = projectReplanContext({
    ...request,
    rows: [first, second],
    obligation: {...request.obligation, triggers: [trigger]},
  });
  const validExamples = ((valid.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
  assert.deepEqual(
    validExamples.map(item => item.work_lane_obligation_id),
    ["work_lane-bbbbbbbbbbbbbbbb", "work_lane-aaaaaaaaaaaaaaaa"],
  );
  // Two identical triage summaries must keep distinct evidence_refs via settledWorkLaneEvidenceRef.
  assert.notEqual(validExamples[0]?.evidence_ref, validExamples[1]?.evidence_ref);

  // Pre-window only, unjournaled, non-progress, wrong-scope, and forged identities fail closed.
  const badPeers: SourcedRow[] = [
    makeWorkLane(11, "c", null),
    {...second, delivery_outcome: "outcome_gap"},
    {...second, agent_id: "peer"},
    {...second, todo_id: "todo_mixed"},
    {
      ...second,
      _source_facts: {
        ...second._source_facts,
        settlement_identity: {
          ...(second._source_facts.settlement_identity as JsonObject),
          binding_id: "work_lane-cccccccccccccccc",
        },
      },
    },
    {
      ...second,
      _source_facts: {
        ...second._source_facts,
        goal_ref: {goal_id: "goal-a", goal_instance_id: "retired"},
      },
    },
  ];
  for (const bad of badPeers) {
    const ctx = projectReplanContext({
      ...request,
      rows: [first, bad],
      obligation: {...request.obligation, triggers: [trigger]},
    });
    assert.equal(ctx.work_comparison, undefined);
  }
  const preWindowOnly = projectReplanContext({
    ...request,
    rows: [first, second],
    obligation: {...request.obligation, triggers: [{
      ...trigger,
      oldest_counted_generated_at: "2026-08-18T00:15:00Z",
      latest_generated_at: "2026-08-18T00:20:00Z",
    }]},
  });
  assert.equal(preWindowOnly.work_comparison, undefined);
});

test("repeated in-window Todo runs do not crowd out distinct pre-window fixes via priorEarlier", () => {
  const makeJournaledWork = (minute: number, todo: string, keyHex: string): SourcedRow => {
    const base = pair(minute, todo)[0];
    return {
      ...base,
      delivery_outcome: "outcome_progress",
      progress_observation: null,
      health_check: `Work ${todo} @${minute}`,
      _source_facts: {...base._source_facts, turn_journal_key: "sha256:" + keyHex.repeat(64)},
    };
  };
  const preFixB = makeJournaledWork(30, "todo_fix_b", "a");
  const preFixA = makeJournaledWork(31, "todo_fix_a", "b");
  // Repeated pre-window runs of the same recurring monitor Todo before the window.
  const preMonitorRepeats = [32, 33, 34, 35, 36, 37].map((minute, idx) =>
    makeJournaledWork(minute, "todo_monitor", String(idx + 1)),
  );
  // Three in-window runs of todo_monitor leave 3 backfill slots.
  const inWindowMonitor = [46, 47, 48].map((minute, idx) =>
    makeJournaledWork(minute, "todo_monitor", ["c", "d", "e"][idx]!),
  );
  const trigger = {
    kind: "periodic_review_due",
    agent_id: request.agent_id,
    oldest_counted_generated_at: inWindowMonitor[0]!.generated_at,
    latest_generated_at: inWindowMonitor[2]!.generated_at,
  };
  const ctx = projectReplanContext({
    ...request,
    rows: [preFixB, preFixA, ...preMonitorRepeats, ...inWindowMonitor],
    obligation: {...request.obligation, triggers: [trigger]},
  });
  const examples = ((ctx.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[];
  assert.equal(examples.length, 6);
  const todoIds = examples.map(item => String(item.todo_id));
  assert.ok(todoIds.includes("todo_fix_a"), `expected todo_fix_a in ${JSON.stringify(todoIds)}`);
  assert.ok(todoIds.includes("todo_fix_b"), `expected todo_fix_b in ${JSON.stringify(todoIds)}`);
  // When the in-window Todo has only one run (no inWindowEarlier), priorEarlier still pairs across the boundary.
  const singleInWindow = makeJournaledWork(50, "todo_series", "f");
  const preSeriesEarlier = makeJournaledWork(40, "todo_series", "0");
  const boundaryTrigger = {
    kind: "periodic_review_due",
    agent_id: request.agent_id,
    oldest_counted_generated_at: singleInWindow.generated_at,
    latest_generated_at: singleInWindow.generated_at,
  };
  const boundaryCtx = projectReplanContext({
    ...request,
    rows: [preFixB, preFixA, preSeriesEarlier, singleInWindow],
    obligation: {...request.obligation, triggers: [boundaryTrigger]},
  });
  const boundaryIds = (((boundaryCtx.work_comparison as JsonObject | undefined)?.examples ?? []) as JsonObject[])
    .map(item => String(item.todo_id));
  assert.equal(boundaryIds.filter(id => id === "todo_series").length, 2);
  assert.ok(boundaryIds.includes("todo_fix_a"));
  assert.ok(boundaryIds.includes("todo_fix_b"));
});

test("periodic answers use accepted Todo receipts, isolate lifetimes and suppress contradictory replays", () => {
  const owner = {goal_id: "goal-a", goal_instance_id: "ginst_" + "a".repeat(32)};
  const record = reviewed();
  const facts = record._source_facts;
  facts.goal_ref = owner;
  const choice = {review: false, reference_obligation_id: "replan-" + "1".repeat(16),
    reference_context_id: "replan-context-" + "1".repeat(24)};
  const vision = facts.agent_vision as JsonObject;
  vision.path_delta = {...vision.path_delta as JsonObject, outcome: "continue", changed: [], retained: ["Stay."]};
  const ack = facts.autonomous_replan_ack as JsonObject;
  const delta = ack.semantic_delta as JsonObject;
  Object.assign(delta, {periodic_review: choice, trigger_kinds: ["periodic_review_due"],
    obligation_id: choice.reference_obligation_id});
  const read = (...rows: JsonObject[]) => projectRecordedPeriodicReviews(rows, "goal-a", owner);
  const patch = (fields: JsonObject) => ({...record, _source_facts: {...facts, ...fields}});
  const amend = (fields: JsonObject) => patch({autonomous_replan_ack: {...ack, semantic_delta: {...delta, ...fields}}});
  const expected = read(record);
  assert.equal(expected.decisions.length, 1);
  const [answer] = expected.decisions;
  assert.equal(answer.review, false);
  assert.equal(answer.decision_ref, followthrough(projectReplanContext({...request, rows: [record],
    goal_facts: {goal_ref: owner}})).previous_decision.evidence_ref);
  assert.ok(!JSON.stringify(expected).includes("Stay."));
  assert.deepEqual(read(record, patch({history_position: 10})), expected);
  assert.equal(projectRecordedPeriodicReviews([record], "goal-a", null).decisions.length, 0);
  assert.throws(() => projectRecordedPeriodicReviews([record], "goal-b", owner), /GoalRef/);
  for (const bad of [patch({goal_ref: null}), patch({goal_ref: {...owner, goal_instance_id: "ginst_" + "b".repeat(32)}}),
    patch({settlement_identity: {...facts.settlement_identity as JsonObject, effect_id: "sibling"}}),
    patch({turn_instance_id: "other"}), patch({history_position: undefined}), patch({quota_spend_commit: {}}),
    amend({accepted: false}), amend({periodic_review: {...choice, review: "false"}}),
    amend({periodic_review: {...choice, review: true}}), amend({obligation_id: "replan-" + "2".repeat(16)}),
    amend({trigger_kinds: ["periodic_review_due", "typed_progress_repeat"]})]) {
    assert.equal(read(bad).decisions.length, 0);
  }
  const other = amend({periodic_review: {...choice, reference_context_id: "replan-context-" + "2".repeat(24)}});
  assert.equal(read(record, other, record).unreadable_or_conflicting, 1);
  assert.equal(read(other, record).decisions.length, 0);

  const later = reviewed(2);
  later._source_facts.goal_ref = owner;
  const stride = strideControlContract({context_id: choice.reference_context_id},
    choice.reference_obligation_id).minimal_example as JsonObject;
  const previous = {reference_decision_ref: answer.decision_ref, adoption: "executed",
    information_gain: "new_evidence", goal_gain: "regressed", evidence_refs: ["evidence:result"], lesson: "Private lesson."};
  (later._source_facts.agent_vision as JsonObject).stride_decision = {...stride, previous_review: previous};
  const observed = read(later, record, patch({history_position: 9}));
  assert.equal(observed.without_explicit_choice, 1);
  assert.equal(observed.decisions[0].later_self_report?.goal_gain, "regressed");
  assert.ok(!JSON.stringify(observed).includes("Private lesson."));
  assert.equal(read(later, patch({history_position: 3})).decisions[0].later_self_report, null);
  previous.reference_decision_ref = "replan-decision-" + "c".repeat(24);
  assert.equal(read(record, later).decisions[0].later_self_report, null);
});
