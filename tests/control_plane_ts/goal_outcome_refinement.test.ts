import assert from "node:assert/strict";
import test from "node:test";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {openLocalAuthorityStore, selectLocalSqliteAuthority} from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import {inspectLocalGoalAcceptance, commitLocalGoalAcceptanceVerification} from "../../loopx/control_plane/goals/acceptance_authority.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {readCanonicalSnapshotFromStore, CANONICAL_SNAPSHOT_PAGE_REQUEST} from "../../loopx/control_plane/coordination/canonical_snapshot_page.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import {linkReplacementWork, refineGoalOutcome, projectGoalOutcomes, observeOutcomePrWaits} from "../../loopx/control_plane/goals/outcome_requirements.ts";
import {refineGoalAcceptanceOutcome, inspectGoalAcceptance, configureGoalAcceptance, transitionGoalAcceptanceLifecycle} from "../../loopx/control_plane/goals/acceptance_authority.ts";
import {observeAcceptanceOracles} from "../../loopx/control_plane/goals/acceptance_oracle.ts";
import {projectGoalAcceptance} from "../../loopx/control_plane/goals/acceptance_contract.ts";
import {projectReplanSemantics} from "../../loopx/control_plane/work_items/replan_semantics.ts";

const goal = "tour-goal";
const goalRef = {goal_id: goal, goal_instance_id: "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"};
function fixture() {return authorityProjectionFixture(goal, [{todo_id: "todo_tour", role: "agent", status: "done", done: true,
  archive_state: "active", text: "Produce the presentation", task_class: "advancement_task", claimed_by: "author"}], [], "native",
  {root_commitments: {objective: "Explain the product", acceptance: ["Clear and accurate"]}});}
function patch(extra: JsonObject = {}): JsonObject {return {outcome_id: "tour", owner_agent_id: "author", objective: "Deliver the tour",
  requirements: [{id: "opening", description: "Keep the opening"}], todo_ids: ["todo_tour"],
  source: {ref: "message:initial", summary: "The owner requested a tour with an opening"}, ...extra};}

function outcomeGaps(head: JsonObject, acceptance: JsonObject = {}): JsonObject[] {
  return projectGoalOutcomes(head, goal, acceptance)!.acceptance_gaps as JsonObject[];
}

test("an outcome records missing registration only against the observed roster of its own lifetime", () => {
  const base = fixture();
  const head = {...base, goal_outcomes: refineGoalOutcome(base, goal, null, "author", patch())};
  const registered = projectGoalOutcomes(head, goal, {}, ["author", "peer"])!;
  const unknown = projectGoalOutcomes(head, goal, {})!;
  assert.deepEqual(unknown, registered);
  for (const roster of [[], ["peer"]]) {
    const projected = projectGoalOutcomes(head, goal, {}, roster)!;
    const [observed] = projected.outcomes as JsonObject[];
    const {owner_registration_missing, ...retained} = observed;
    assert.equal(owner_registration_missing, true);
    assert.deepEqual(retained, (registered.outcomes as JsonObject[])[0]);
    assert.deepEqual(projected.acceptance_gaps, registered.acceptance_gaps);
  }
  assert.deepEqual(projectGoalOutcomes(head, goal, {}, ["author"]), unknown);
});

function outcomeAck(gaps: JsonObject[]): JsonObject {
  return {recorded: true, agent_id: "author", generated_at: "2026-08-01T00:00:00Z",
    semantic_delta: {accepted: true, obligation_id: "replan-1111111111111111",
      outcomes: ["new_concrete_blocker"], satisfying_outcomes: ["new_concrete_blocker"],
      trigger_kinds: [...new Set(gaps.map(gap => gap.kind))],
      trigger_checkpoints: gaps.slice(0, 3).map(({kind, frontier_revision}) => ({kind, frontier_revision}))}};
}

test("a PR-gated successor covers the outcome only when its own resume condition is ready", () => {
  const task = {todo_id: "todo_tour", role: "agent", status: "open", task_class: "advancement_task",
    done: false, archive_state: "active", text: "Prepare the tour", claimed_by: "author"};
  const base = authorityProjectionFixture(goal, [task]);
  const contract = projectGoalAcceptance({...base, goal_outcomes: refineGoalOutcome(base, goal, null, "author", patch())}, goal);
  const parent = {...task, successor_todo_ids: ["todo_next"], resume_when: "pr_merged:example/project#1",
    resume_condition: {kind: "pr_merged"}, resume_ready: false};
  const successor = {...parent, todo_id: "todo_next", successor_todo_ids: [], resume_when: "pr_merged:example/project#2"};
  const gaps = (items: JsonObject[]) => (observeOutcomePrWaits(contract, items).outcome_requirements as JsonObject).acceptance_gaps as JsonObject[];
  assert.equal(gaps([parent, successor]).length, 1);
  const reviewed = {...parent, evidence: "dependency:initial"};
  const revision = gaps([reviewed, successor])[0].frontier_revision;
  assert.equal(gaps([{...reviewed, updated_at: "later"}, successor])[0].frontier_revision, revision);
  assert.notEqual(gaps([{...reviewed, evidence: "dependency:revised"}, successor])[0].frontier_revision, revision);
  assert.equal(gaps([parent, {...successor, resume_ready: true}]).length, 0);
  assert.equal(gaps([parent, {...successor, task_class: "continuous_monitor", resume_ready: true}]).length, 1);
  assert.equal(gaps([{...parent, resume_when: "todo_done:todo_dependency", resume_condition: {kind: "todo_done"}}, successor]).length, 1);
  assert.equal(gaps([{...parent, resume_ready: true}, successor]).length, 0);
  assert.deepEqual((contract.outcome_requirements as JsonObject).acceptance_gaps, []);
});

test("held linked work calls for a scoped review without reopening the Todo", () => {
  const todo = {todo_id: "todo_tour", role: "agent", text: "Produce the presentation",
    task_class: "advancement_task", claimed_by: "author", archive_state: "active"};
  const linked = [todo, {...todo, todo_id: "todo_recovery"}];
  const base = authorityProjectionFixture(goal, linked.map(row => ({...row, status: "open", done: false})));
  const outcomes = refineGoalOutcome(base, goal, null, "author", patch({todo_ids: linked.map(row => row.todo_id)}));
  const gaps = (first: string, second: string) => outcomeGaps(authorityProjectionFixture(goal,
    linked.map((row, index) => {
      const status = [first, second][index];
      return {...row, status, done: status === "done" || status === "deferred"};
    }),
    [], "native", {goal_outcomes: outcomes}));
  assert.deepEqual(gaps("blocked", "open"), []);
  const held = gaps("deferred", "blocked");
  assert.equal(held.length, 1);
  assert.deepEqual(held[0].requirement_ids, ["opening"]);
  assert.equal(held[0].kind, "goal_outcome_uncovered");
  const ack = outcomeAck(held);
  const recognized = (current: JsonObject[]) => projectReplanSemantics({
    operation: "vision_ack", ack, acceptance_gaps: current}).acknowledged;
  assert.equal(recognized(gaps("deferred", "blocked")), true);
  assert.equal(recognized(gaps("deferred", "done")), false);
  assert.ok(gaps("done", "blocked").length);
});

test("a linked Todo reclassified as a monitor keeps its identity without covering an unmet outcome", () => {
  const first = {todo_id: "todo_tour", role: "agent", task_class: "advancement_task", status: "open", done: false,
    archive_state: "active", text: "Prepare the tour"};
  const second = {...first, todo_id: "todo_recovery"};
  const base = authorityProjectionFixture(goal, [first, second]);
  const declaration = refineGoalOutcome(base, goal, null, "author", patch({todo_ids: [first.todo_id, second.todo_id]}));
  const project = (firstClass: string, secondStatus: string) => projectGoalOutcomes(
    authorityProjectionFixture(goal, [{...first, task_class: firstClass}, {...second, status: secondStatus, done: secondStatus !== "open"}],
      [], "native", {goal_outcomes: declaration}), goal, {})!;
  assert.deepEqual(project("advancement_task", "done").acceptance_gaps, []);
  assert.deepEqual(project("continuous_monitor", "open").acceptance_gaps, []);
  const reclassified = project("continuous_monitor", "done");
  const [gap] = reclassified.acceptance_gaps as JsonObject[];
  assert.equal(gap?.kind, "goal_outcome_uncovered");
  assert.deepEqual(gap.requirement_ids, ["opening"]);
  const [outcome] = reclassified.outcomes as JsonObject[];
  assert.deepEqual((outcome.work as JsonObject[]).find(row => row.todo_id === first.todo_id),
    {todo_id: first.todo_id, status: "open", task_class: "continuous_monitor"});
  assert.equal((project("continuous_monitor", "deferred").acceptance_gaps as JsonObject[]).length, 1);
});

test("an open dependency wait outlives its independent successor only on fresh review", () => {
  const task = {todo_id: "todo_tour", role: "agent", task_class: "advancement_task", status: "open",
    done: false, archive_state: "active", claimed_by: "author", text: "Prepare the tour"};
  const monitor = {...task, todo_id: "todo_monitor", task_class: "continuous_monitor", material_change_generation: 1};
  const other = {...task, todo_id: "todo_sample"};
  const parent = {...task, resume_when: "monitor_changed:todo_monitor", resume_monitor_generation: 1, successor_todo_ids: [other.todo_id]};
  const declaration = refineGoalOutcome(authorityProjectionFixture(goal, [task]), goal, null, "author", patch());
  const gaps = (linked: JsonObject, successor: JsonObject, source = monitor) =>
    outcomeGaps(authorityProjectionFixture(goal, [linked, successor, source], [], "native", {goal_outcomes: declaration}));
  const done = {...other, status: "done", done: true};
  assert.deepEqual(gaps(parent, other), []);
  assert.deepEqual(gaps(parent, done)[0]?.requirement_ids, ["opening"]);
  assert.deepEqual(gaps(parent, done, {...monitor, material_change_generation: 2}), []);
  assert.equal(gaps({...parent, resume_when: "todo_done:todo_sample", successor_todo_ids: []}, other).length, 1);
  assert.deepEqual(gaps({...parent, resume_when: "todo_done:todo_sample", successor_todo_ids: []}, done), []);
  assert.equal(gaps(parent, {...other, resume_when: "todo_done:todo_tour"}).length, 1);
});

test("refinement retains original intent, accumulates requirements and cannot invent success", () => {
  const original = fixture();
  assert.deepEqual(projectGoalAcceptance(original, goal), {});
  const state = refineGoalOutcome(original, goal, null, "author", patch());
  const head: JsonObject = {...original, goal_outcomes: state};
  const next = refineGoalOutcome(head, goal, null, "author", patch({requirements: [{id: "order", description: "Show delegation before the task board"}],
    todo_ids: [], source: {ref: "message:correction", summary: "Reorder the functional sections"}}));
  assert.deepEqual(next.outcomes[0].requirements.map(r => r.id), ["opening", "order"]);
  assert.deepEqual(next.outcomes[0].todo_ids, ["todo_tour"]);
  assert.deepEqual(original.root_commitments, head.root_commitments);
  assert.equal(next.outcomes[0].objective, state.outcomes[0].objective);
  const projection = projectGoalAcceptance({...original, goal_outcomes: next}, goal);
  const outcomes = (projection.outcome_requirements as JsonObject).outcomes as JsonObject[];
  assert.equal(((projection.outcome_requirements as JsonObject).acceptance_gaps as JsonObject[])[0].agent_id, "author");
  assert.ok((outcomes[0].requirements as JsonObject[]).every(r => r.status === "unverified"), "a done Todo is not accepted requirements");
  for (const bad of [patch({objective: "Replace the original intent"}), patch({owner_agent_id: "other"}),
    patch({requirements: [{id: "opening", description: "Remove the opening"}]}), patch({todo_ids: ["todo_missing"]}),
    {...patch(), passed: true}]) assert.throws(() => refineGoalOutcome(head, goal, null, "author", bad));
  assert.throws(() => refineGoalOutcome(head, goal, null, "other", patch()));
  const bound = refineGoalOutcome(head, goal, goalRef, "author", patch());
  assert.deepEqual(bound.goal_ref, goalRef, "the first exact binding preserves the same legacy source");
  assert.throws(() => refineGoalOutcome({...head, goal_outcomes: bound}, goal,
    {...goalRef, goal_instance_id: "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}, "author", patch()), /lifetime/);
});

for (const outcomeId of ["tour", "middle", "last"]) test(`refining ${outcomeId} preserves unrelated outcome positions and content`, () => {
  const head = fixture();
  for (const id of ["tour", "middle", "last"])
    head.goal_outcomes = refineGoalOutcome(head, goal, null, "author", patch({outcome_id: id}));
  const before = structuredClone(head);
  const next = refineGoalOutcome(head, goal, null, "author", {outcome_id: outcomeId,
    review: [{id: "opening", conclusion: "unmet", note: "The opening still needs correction.", evidence_refs: ["artifact:check"]}]});
  assert.deepEqual(head, before, "refinement cannot mutate its source snapshot");
  assert.deepEqual(next.outcomes.map(row => row.id), ["tour", "middle", "last"]);
  for (const row of next.outcomes) {
    const prior = ((before.goal_outcomes as JsonObject).outcomes as JsonObject[]).find(item => item.id === row.id)!;
    if (row.id !== outcomeId) assert.deepEqual(row, prior);
    else {
      assert.equal(row.revision, (prior.revision as number) + 1);
      assert.deepEqual(row.requirements, prior.requirements);
      assert.deepEqual(row.sources, prior.sources);
      assert.equal(row.review!.items[0].conclusion, "unmet");
    }
  }
  const appended = refineGoalOutcome({...head, goal_outcomes: next}, goal, null, "author", patch({outcome_id: "new"}));
  assert.deepEqual(appended.outcomes.map(row => row.id), ["tour", "middle", "last", "new"]);
  assert.deepEqual(appended.outcomes.slice(0, 3), next.outcomes, "a new outcome cannot rewrite existing ones");
});

test("only matching current acceptance and work coverage can qualify requirements", () => {
  const head = fixture(); head.goal_outcomes = refineGoalOutcome(head, goal, null, "author", patch());
  const accepted = {enabled: true, status: "accepted", criteria: [{id: "opening", description: "Keep the opening"}],
    tasks: [{todo_id: "todo_tour", state: "ready", criterion_ids: ["opening"]}]};
  const states = (checks: JsonObject) => ((projectGoalOutcomes(head, goal, checks)!.outcomes as JsonObject[])[0].requirements as JsonObject[]).map(r => r.status);
  assert.deepEqual(states(accepted), ["accepted"]);
  for (const status of ["stale", "failed", "partial", "held", "unverified"]) assert.deepEqual(states({...accepted, status}), [status]);
  assert.deepEqual(states({...accepted, tasks: []}), ["unverified"]);
  assert.deepEqual(states({...accepted, criteria: [{id: "opening", description: "Unrelated check"}]}), ["unverified"]);
  assert.deepEqual(states({...accepted, criteria: [{...accepted.criteria[0], oracle: {state: "recorded"}}]}), ["unverified"]);
  const mixed = {...accepted, status: "failed", revision: 3, digest: "tour",
    criteria: [...accepted.criteria, {id: "order", description: "Check the order"}],
    verification: {contract_revision: 3, contract_digest: "tour", todo_id: null,
      results: [{criterion_id: "opening", passed: true}, {criterion_id: "order", passed: false}]}};
  for (const state of ["current", "recorded", "unavailable", "stale"]) {
    assert.deepEqual(states({...mixed, criteria: [{...mixed.criteria[0], oracle: {state}}, mixed.criteria[1]]}),
      [state === "current" ? "accepted" : "unverified"], state);
  }
  assert.deepEqual(states({...mixed, digest: "another"}), ["failed"], "unrelated receipts cannot qualify a result");
  head.goal_acceptance_lifecycle = {schema_version: "loopx_goal_acceptance_lifecycle_v0", state: "active", goal_ref: goalRef};
  assert.deepEqual(states(accepted), ["unverified"], "legacy declarations never acquire a successor lifetime");
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: one canonical planning snapshot carries only configured oracle observation refs`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-oracle-snapshot-")); t.after(() => rm(root, {recursive: true, force: true}));
  const store = provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
  const snapshot = () => readCanonicalSnapshotFromStore({schema_version: CANONICAL_SNAPSHOT_PAGE_REQUEST,
    runtime_root: root, goal_id: goal, include_leases: false, projection_readback: null, after: null}, store);
  const empty = await snapshot();
  const emptyMetadata = empty.metadata as JsonObject;
  assert.equal(emptyMetadata.goal_acceptance_contract, undefined);
  assert.equal(emptyMetadata.goal_acceptance_oracle_observation_basis, undefined);
  const basis = await inspectGoalAcceptance(store, goal);
  const planning = () => inspectGoalAcceptance(store, goal, undefined, undefined, false, "author");
  assert.deepEqual((await planning()).planning_requirements, {agent_id: "author", declaration_current: false,
    outcome_ids: [], linked_todo_ids: []});
  assert.equal((await refineGoalAcceptanceOutcome(store, {goal_id: goal, actor_agent_id: "author", operation_id: "outcome",
    expected_provider_revision: basis.provider_revision, refinement: patch()})).status, "applied");
  assert.deepEqual((await planning()).planning_requirements, {agent_id: "author", declaration_current: true,
    outcome_ids: ["tour"], linked_todo_ids: ["todo_tour"]});
  assert.deepEqual((await inspectGoalAcceptance(store, goal, undefined, undefined, false, "peer")).planning_requirements,
    {agent_id: "peer", declaration_current: false, outcome_ids: [], linked_todo_ids: []});
  assert.equal(((await snapshot()).metadata as JsonObject).goal_acceptance_oracle_observation_basis, undefined,
    "ordinary outcome declarations do not authorize host artifact reads");
  const current = await inspectGoalAcceptance(store, goal);
  const validation_files = [{path: "check.py", sha256: "a".repeat(64)}];
  const oracle = {kind: "owner_pinned_oracle", source_id: "tour-checker", input_refs: [], output_refs: ["tour.txt"]};
  assert.equal((await configureGoalAcceptance(store, {goal_id: goal, actor_agent_id: null, operation_id: "checks",
    expected_provider_revision: current.provider_revision, document: {outcome_id: "tour", criteria: [{id: "opening",
      validation_argv: ["python", "check.py"], validation_files, oracle}]}})).status, "applied");
  const committed = await store.loadAuthority();
  assert.equal(committed.status, "loaded");
  if (committed.status !== "loaded") return;
  const load = store.loadAuthority.bind(store); let sourceReads = 0;
  store.loadAuthority = async () => {sourceReads++; return load();};
  const observed = await snapshot();
  assert.equal(sourceReads, 1, "oracle refs and Todo/check projections use the same authority read");
  const observedMetadata = observed.metadata as JsonObject;
  const contract = observedMetadata.goal_acceptance_contract as JsonObject;
  assert.equal((observed.snapshot as JsonObject).provider_revision, committed.provider_revision);
  assert.deepEqual(observedMetadata.goal_acceptance_oracle_observation_basis, {
    revision: contract.revision, digest: contract.digest, criteria: [{id: "opening", validation_files, oracle}],
  });
  assert.ok(!JSON.stringify(contract).includes("validation_argv"), "commands remain private host data");
  assert.equal(contract.goal_acceptance_oracle_observation_basis, undefined);
  assert.deepEqual(await store.loadAuthority(), committed, "observation basis reads cannot rewrite authority");
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: native CAS, replay and restart retain one declaration`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-refinement-")); t.after(() => rm(root, {recursive: true, force: true}));
  const open = () => provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
  const store = open();
  const seeded = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
  assert.equal(seeded.status, "applied");
  const loaded = await store.loadAuthority(); assert.equal(loaded.status, "loaded"); if (loaded.status !== "loaded") return;
  const request = {goal_id: goal, actor_agent_id: "author", operation_id: "first", expected_provider_revision: loaded.provider_revision, refinement: patch()};
  const preview = await refineGoalAcceptanceOutcome(store, {...request, dry_run: true});
  assert.equal(preview.status, "planned"); assert.deepEqual(await store.loadAuthority(), loaded);
  assert.equal((await refineGoalAcceptanceOutcome(store, request)).status, "applied");
  const committed = await store.loadAuthority();
  assert.equal((await refineGoalAcceptanceOutcome(open(), request)).status, "replayed");
  assert.deepEqual(await store.loadAuthority(), committed);
  assert.equal((await refineGoalAcceptanceOutcome(store, {...request, operation_id: "stale"})).status, "conflict");
  assert.equal((await refineGoalAcceptanceOutcome(store, {...request, refinement: patch({objective: "Different"})})).reason_code, "coordination_operation_identity_mismatch");
  const read = await inspectGoalAcceptance(open(), goal);
  assert.equal(((read.goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).revision, 1);
  if (committed.status === "loaded") assert.deepEqual(committed.head.root_commitments, loaded.head.root_commitments);
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: first exact-lifetime outcome preserves legacy acceptance atomically`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-lifetime-")); t.after(() => rm(root, {recursive: true, force: true}));
  const store = provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
  const basis = await inspectGoalAcceptance(store, goal);
  const configured = await configureGoalAcceptance(store, {goal_id: goal, actor_agent_id: null, operation_id: "legacy-check",
    expected_provider_revision: basis.provider_revision, document: {scope: {kind: "selected_work", todo_ids: ["todo_tour"]},
      objective: "Deliver the tour", non_goals: [], criteria: [{id: "opening", description: "Keep the opening", validation_argv: ["true"]}],
      bindings: [{todo_id: "todo_tour", criterion_ids: ["opening"]}]}});
  assert.equal(configured.status, "applied");
  const before = await inspectGoalAcceptance(store, goal);
  const request = {goal_id: goal, goal_ref: goalRef, actor_agent_id: "author", operation_id: "first-exact",
    expected_provider_revision: before.provider_revision, refinement: patch()};
  assert.equal((await refineGoalAcceptanceOutcome(store, request)).status, "applied");
  const after = (await inspectGoalAcceptance(store, goal, undefined, goalRef)).goal_acceptance_contract as JsonObject;
  const {outcome_requirements, lifecycle_state, goal_ref, ...checks} = after;
  assert.deepEqual(checks, before.goal_acceptance_contract);
  assert.equal((outcome_requirements as JsonObject).current_lifetime, true);
  assert.deepEqual(goal_ref, goalRef); assert.equal(lifecycle_state, "active");
  assert.equal((await refineGoalAcceptanceOutcome(store, request)).status, "replayed");
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: recreated Goal accepts new outcomes without inheriting its predecessor`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-recreation-")); t.after(() => rm(root, {recursive: true, force: true}));
  const store = provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
  const initial = await inspectGoalAcceptance(store, goal);
  const first = {goal_id: goal, goal_ref: goalRef, actor_agent_id: "author", operation_id: "first-lifetime-outcome",
    expected_provider_revision: initial.provider_revision, refinement: patch()};
  assert.equal((await refineGoalAcceptanceOutcome(store, first)).status, "applied");
  const successor = {...goalRef, goal_instance_id: "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"};
  assert.equal((await transitionGoalAcceptanceLifecycle(store, {goal_id: goal, actor_agent_id: null,
    operation_id: "retire", transition: {kind: "retire", goal_ref: goalRef}})).status, "applied");
  const retiring = await inspectGoalAcceptance(store, goal, undefined, goalRef, true, undefined, ["peer"]);
  const historical = (retiring.goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject;
  assert.equal(historical.current_lifetime, false);
  assert.equal((historical.outcomes as JsonObject[])[0].owner_registration_missing, undefined);
  assert.equal((await refineGoalAcceptanceOutcome(store, {...first, operation_id: "during-retirement",
    expected_provider_revision: retiring.provider_revision})).reason_code, "goal_acceptance_goal_retiring");
  assert.equal((await transitionGoalAcceptanceLifecycle(store, {goal_id: goal, actor_agent_id: null,
    operation_id: "successor", transition: {kind: "activate_successor", retired_goal_ref: goalRef, goal_ref: successor}})).status, "applied");
  const current = await inspectGoalAcceptance(store, goal, undefined, successor);
  const request = {...first, operation_id: "successor-outcome", goal_ref: successor,
    expected_provider_revision: current.provider_revision,
    refinement: patch({requirements: [{id: "new-scope", description: "Meet the recreated Goal's requested scope"}]})};
  assert.equal((await refineGoalAcceptanceOutcome(store, request)).status, "applied");
  const after = await store.loadAuthority();
  assert.equal(after.status, "loaded");
  if (after.status !== "loaded") return;
  const projected = (await inspectGoalAcceptance(store, goal, undefined, successor)).goal_acceptance_contract as JsonObject;
  const declarations = projected.outcome_requirements as JsonObject;
  assert.equal(declarations.current_lifetime, true);
  assert.deepEqual(((declarations.outcomes as JsonObject[])[0].requirements as JsonObject[]).map(row => row.id), ["new-scope"]);
  assert.equal((await refineGoalAcceptanceOutcome(store, first)).status, "replayed", "old receipt remains recoverable");
  assert.deepEqual(await store.loadAuthority(), after, "old replay cannot restore predecessor declarations");
  assert.equal((await refineGoalAcceptanceOutcome(store, {...first, operation_id: "late-predecessor",
    expected_provider_revision: after.provider_revision})).reason_code, "goal_acceptance_goal_instance_mismatch");
});

for (const provider of ["file", "sqlite"] as const) for (const bindBy of ["refine", "lifecycle", "configure"] as const)
  test(`${provider}: first exact ${bindBy} keeps existing legacy outcome requirements`, async t => {
    const root = await mkdtemp(join(tmpdir(), "outcome-first-bind-")); t.after(() => rm(root, {recursive: true, force: true}));
    const store = provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
    await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
    const initial = await inspectGoalAcceptance(store, goal);
    const legacy = {goal_id: goal, actor_agent_id: "author", operation_id: "legacy-outcome",
      expected_provider_revision: initial.provider_revision, refinement: patch()};
    assert.equal((await refineGoalAcceptanceOutcome(store, legacy)).status, "applied");
    if (bindBy === "lifecycle") assert.equal((await transitionGoalAcceptanceLifecycle(store, {
      goal_id: goal, actor_agent_id: null, operation_id: "bind", transition: {kind: "bind_existing", goal_ref: goalRef},
    })).status, "applied");
    if (bindBy === "configure") {
      const basis = await inspectGoalAcceptance(store, goal);
      assert.equal((await configureGoalAcceptance(store, {goal_id: goal, actor_agent_id: null,
        operation_id: "configure", expected_provider_revision: basis.provider_revision, goal_ref: goalRef,
        document: {scope: {kind: "selected_work", todo_ids: ["todo_tour"]}, objective: "Deliver the tour", non_goals: [],
          criteria: [{id: "opening", description: "Keep the opening", validation_argv: ["true"]}],
          bindings: [{todo_id: "todo_tour", criterion_ids: ["opening"]}]}})).status, "applied");
    }
    const basis = await inspectGoalAcceptance(store, goal, undefined, bindBy === "refine" ? undefined : goalRef);
    const applied = await refineGoalAcceptanceOutcome(store, {goal_id: goal, actor_agent_id: "author", goal_ref: goalRef,
      operation_id: "current-outcome", expected_provider_revision: basis.provider_revision,
      refinement: {outcome_id: "tour", requirements: [{id: "appendix", description: "Keep the appendix"}],
        source: {ref: "message:appendix", summary: "The same Goal also requires an appendix"}}});
    assert.equal(applied.status, "applied");
    const current = (applied.goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject;
    assert.equal(current.current_lifetime, true);
    assert.deepEqual(((current.outcomes as JsonObject[])[0].requirements as JsonObject[]).map(row => row.id), ["opening", "appendix"]);
  });


for (const provider of ["file", "sqlite"] as const) test(`${provider}: full reads identify check evidence only on the scoped requirement`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-evidence-")); t.after(() => rm(root, {recursive: true, force: true}));
  if (provider === "sqlite") await selectLocalSqliteAuthority(root, goal, true);
  const store = await openLocalAuthorityStore(root, goal);
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
  const route = {runtime_root: root, goal_id: goal};
  const read = (include_work_details = true) => inspectLocalGoalAcceptance({...route, include_work_details});
  const requirements = (response: JsonObject) => {
    const contract = response.goal_acceptance_contract as JsonObject;
    const declaration = contract.outcome_requirements as JsonObject;
    return (declaration.outcomes as JsonObject[]).flatMap(o => o.requirements as JsonObject[]);
  };
  for (const id of ["tour", "appendix"]) {
    const refinement = patch({outcome_id: id, review: [{id: "opening", conclusion: "met",
      evidence_refs: ["artifact:tour"], note: "Opening retained"}]});
    assert.equal((await refineGoalAcceptanceOutcome(store, {goal_id: goal, operation_id: id, actor_agent_id: "author",
      expected_provider_revision: (await read()).provider_revision, refinement})).status, "applied");
  }
  const before = requirements(await read());
  assert.equal(before.length, 2);
  assert.ok(before.every(r => r.planning_satisfied && !r.verification_layer), "a current self-review can only settle planning");
  const document = {outcome_id: "tour", criteria: [{id: "opening", validation_argv: ["python", "check.py"],
    validation_files: [{path: "check.py", sha256: "a".repeat(64)}]}]};
  assert.equal((await configureGoalAcceptance(store, {goal_id: goal, actor_agent_id: null, operation_id: "configure",
    expected_provider_revision: (await read()).provider_revision, document})).status, "applied");
  const verify = async (passed: boolean) => {
    const basis = await read();
    return commitLocalGoalAcceptanceVerification({...route, operation_id: "check-" + passed,
      revision: basis.revision, contract_digest: basis.contract_digest, expected_provider_revision: basis.provider_revision,
      results: [{criterion_id: "opening", passed, exit_code: passed ? 0 : 1}]});
  };
  const success = await verify(true);
  assert.equal(success.status, "applied");
  const saved = await store.loadAuthority();
  for (const response of [success, await read()]) {
    const [tour, appendix] = requirements(response);
    assert.equal(tour.status, "accepted");
    assert.equal(tour.verification_layer, "formal_verified");
    assert.equal((tour.agent_review as JsonObject).independently_verified, false);
    assert.equal(appendix.status, "unverified");
    assert.equal(appendix.verification_layer, undefined, "same id and text under another outcome");
  }
  const thin = requirements(await read(false));
  assert.equal(thin[0].status, "accepted");
  assert.ok(thin.every(r => !Object.hasOwn(r, "verification_layer")));
  assert.deepEqual(await store.loadAuthority(), saved);
  assert.ok(!JSON.stringify(saved).includes("verification_layer"), "no stored field or receipt migration");
  assert.equal((await verify(false)).status, "applied");
  const failed = requirements(await read());
  assert.equal(failed[0].status, "failed");
  assert.equal(failed[0].planning_satisfied, false, "self-review cannot override the failed check");
  assert.ok(failed.every(r => !Object.hasOwn(r, "verification_layer")));
});

test("host oracle freshness recomputes outcome evidence and unmet coverage", () => {
  const head = fixture(); head.goal_outcomes = refineGoalOutcome(head, goal, null, "author", patch());
  const evidence = {input_versions: [{ref: "input.txt", sha256: "a".repeat(64)}], output_versions: [{ref: "tour.txt", sha256: "b".repeat(64)}]};
  const checks = {enabled: true, status: "accepted", criteria: [{id: "opening", description: "Keep the opening", oracle: {state: "recorded"}}],
    tasks: [{todo_id: "todo_tour", state: "ready", criterion_ids: ["opening"]}], verification: {results: [{criterion_id: "opening", oracle_evidence: evidence}]}};
  const contract = {...checks, outcome_requirements: projectGoalOutcomes(head, goal, checks)!};
  for (const current of [true, false]) {
    const result = observeAcceptanceOracles({contract, observations: [{criterion_id: "opening", available: true, source_current: current, ...evidence}]});
    const outcomes = result.outcome_requirements as JsonObject;
    const requirement = ((outcomes.outcomes as JsonObject[])[0].requirements as JsonObject[])[0];
    assert.equal(requirement.status, current ? "accepted" : "unverified");
    assert.equal(requirement.verification_layer, undefined);
    const previous = structuredClone(contract);
    const [first] = previous.outcome_requirements.outcomes as JsonObject[];
    (first.requirements as JsonObject[])[0].verification_layer = "user_accepted";
    const full = observeAcceptanceOracles({contract: previous, include_work_details: true,
      observations: [{criterion_id: "opening", available: true, source_current: current, ...evidence}]});
    const rows = (full.outcome_requirements as JsonObject).outcomes as JsonObject[];
    assert.equal((rows[0].requirements as JsonObject[])[0].verification_layer, current ? "formal_verified" : undefined);
    assert.equal((outcomes.acceptance_gaps as unknown[]).length, current ? 0 : 1);
  }
});

test("outcome checkpoint keeps bookkeeping quiet and rearms changed completed work", () => {
  const original = fixture();
  const head = {...original, goal_outcomes: refineGoalOutcome(original, goal, null, "author", patch())};
  const basis = outcomeGaps(head)[0].frontier_revision;
  const noted = {...head, goal_outcomes: refineGoalOutcome(head, goal, null, "author", {
    outcome_id: "tour", source: {ref: "note:repeated", summary: "The same owner response is still pending"}})};
  assert.equal(outcomeGaps(noted)[0].frontier_revision, basis, "source bookkeeping cannot buy another review");
  const changed = authorityProjectionFixture(goal, [{todo_id: "todo_tour", role: "agent", status: "done", done: true,
    archive_state: "active", text: "Produce a different presentation with a formal proof", task_class: "advancement_task",
    claimed_by: "author"}], [], "native", {goal_outcomes: head.goal_outcomes});
  assert.notEqual(outcomeGaps(changed)[0].frontier_revision, basis,
    "unchanged Todo id/status cannot make changed work inherit an old blocker");
});

test("outcome checkpoint notices new default review evidence without treating its notes as evidence", () => {
  const original = fixture();
  const item = {id: "opening", conclusion: "unmet", evidence_refs: ["artifact:first-review"], note: "The introduction is absent"};
  const head = {...original, goal_outcomes: refineGoalOutcome(original, goal, null, "author", patch({review: [item]}))};
  const ack = outcomeAck(outcomeGaps(head));
  const accepts = (review: JsonObject) => {
    const revised = {...head, goal_outcomes: refineGoalOutcome(head, goal, null, "author", {
      outcome_id: "tour", source: {ref: "review:next", summary: "Record the latest review"}, review: [review]})};
    const gap = outcomeGaps(revised);
    const requirement = ((projectGoalOutcomes(revised, goal, {})!.outcomes as JsonObject[])[0].requirements as JsonObject[])[0];
    assert.equal(requirement.planning_satisfied, false);
    assert.equal((requirement.agent_review as JsonObject).independently_verified, false);
    return projectReplanSemantics({operation: "vision_ack", ack, acceptance_gaps: gap}).acknowledged;
  };
  assert.equal(accepts({...item, note: "The same opening is still absent"}), true);
  assert.equal(accepts({...item, evidence_refs: ["artifact:second-review"]}), false);
  assert.equal(accepts({...item, conclusion: "uncertain"}), false);
});

test("bounded replan checkpoints cover all same-agent outcomes and notice a fourth changed requirement", () => {
  let head: JsonObject = fixture();
  for (let index = 0; index < 5; index++) head = {...head,
    goal_outcomes: refineGoalOutcome(head, goal, null, "author", patch({outcome_id: `tour-${index}`}))};
  const gaps = outcomeGaps(head), ack = outcomeAck(gaps);
  const accepts = (current: JsonObject) => projectReplanSemantics({operation: "vision_ack", ack,
    acceptance_gaps: outcomeGaps(current).filter(gap => gap.agent_id === "author")}).acknowledged;
  assert.equal(accepts(head), true, "bounded display must not strand the remaining current outcomes");
  const peer = {...head, goal_outcomes: refineGoalOutcome(head, goal, null, "peer", patch({
    outcome_id: "peer-tour", owner_agent_id: "peer", todo_ids: []}))};
  assert.equal(accepts(peer), true, "a different Agent's declaration cannot reset this lane");
  const changed = {...head, goal_outcomes: refineGoalOutcome(head, goal, null, "author", {
    outcome_id: "tour-3", requirements: [{id: "appendix", description: "Retain the supporting appendix"}],
    source: {ref: "message:appendix", summary: "The fourth outcome needs an appendix"}})};
  assert.equal(accepts(changed), false, "a requirement outside three displayed triggers must rearm");
});

test("two stale oracle artifact versions remain distinct replan evidence", () => {
  const original = fixture();
  const head = {...original, goal_outcomes: refineGoalOutcome(original, goal, null, "author", patch())};
  const evidence = {input_versions: [], output_versions: [{ref: "tour.txt", sha256: "a".repeat(64)}]};
  const checks = {status: "accepted", revision: 1, digest: "d".repeat(64),
    criteria: [{id: "opening", description: "Keep the opening", oracle: {state: "recorded"}}],
    tasks: [{todo_id: "todo_tour", state: "ready", criterion_ids: ["opening"]}],
    verification: {results: [{criterion_id: "opening", oracle_evidence: evidence}]}};
  const contract = {...checks, outcome_requirements: projectGoalOutcomes(head, goal, checks)!};
  const observed = (sha256: string) => observeAcceptanceOracles({contract,
    observations: [{criterion_id: "opening", available: true, source_current: true,
      input_versions: [], output_versions: [{ref: "tour.txt", sha256}]}]});
  const stale = (value: JsonObject) => (value.outcome_requirements as JsonObject).acceptance_gaps as JsonObject[];
  const first = observed("b".repeat(64)), second = observed("c".repeat(64));
  assert.equal(((first.criteria as JsonObject[])[0].oracle as JsonObject).state, "stale");
  assert.equal(((second.criteria as JsonObject[])[0].oracle as JsonObject).state, "stale");
  const ack = outcomeAck(stale(first));
  assert.equal(projectReplanSemantics({operation: "vision_ack", ack, acceptance_gaps: stale(observed("b".repeat(64)))}).acknowledged, true);
  assert.equal(projectReplanSemantics({operation: "vision_ack", ack, acceptance_gaps: stale(second)}).acknowledged, false,
    "a stale status label cannot grant the next artifact the previous blocker checkpoint");
});


test("default Agent review closes planning gaps without claiming independent acceptance", () => {
  const original = fixture();
  const state = refineGoalOutcome(original, goal, null, "author", patch());
  const first = {...original, goal_outcomes: state};
  const item = {id: "opening", conclusion: "met", evidence_refs: ["tour.txt#introduction"], note: "Inspected the opening against the retained requirement"};
  for (const review of [[], [{...item, evidence_refs: []}], [{...item, id: "unknown"}], [{...item, passed: true}]]) {
    assert.throws(() => refineGoalOutcome(first, goal, null, "author", patch({requirements: [], review})));
  }
  const reviewed = {...original, goal_outcomes: refineGoalOutcome(first, goal, null, "author", patch({requirements: [], review: [item], source: {ref: "artifact:review", summary: "Reviewed the produced artifact"}}))};
  const read = projectGoalOutcomes(reviewed, goal, {})!;
  assert.deepEqual(read.acceptance_gaps, []);
  const row = ((read.outcomes as JsonObject[])[0].requirements as JsonObject[])[0];
  assert.equal(row.status, "unverified");
  assert.equal((row.agent_review as JsonObject).independently_verified, false);
  assert.equal(row.planning_satisfied, true);
  const failed = projectGoalOutcomes(reviewed, goal, {enabled: true, status: "failed", criteria: [{id: "opening", description: "Keep the opening"}], tasks: []})!;
  assert.equal((failed.acceptance_gaps as unknown[]).length, 1, "self-assessment never bypasses a configured check");
  const changed = {...reviewed, goal_outcomes: refineGoalOutcome(reviewed, goal, null, "author", patch({requirements: [{id: "order", description: "Delegation before board"}], source: {ref: "message:order", summary: "Add ordering requirement"}}))};
  const stale = projectGoalOutcomes(changed, goal, {})!;
  assert.equal((stale.acceptance_gaps as unknown[]).length, 1);
  assert.equal(((((stale.outcomes as JsonObject[])[0].requirements as JsonObject[])[0].agent_review) as JsonObject).basis_current, false);
});

test("delta-only refinement resolves immutable intent without permitting foreign writes", () => {
  const original = fixture();
  const head = {...original, goal_outcomes: refineGoalOutcome(original, goal, null, "author", patch())};
  const delta = {outcome_id: "tour", source: {ref: "message:delta", summary: "Add the ordering requirement"},
    requirements: [{id: "order", description: "Keep the correct order"}]};
  const result = refineGoalOutcome(head, goal, null, "author", delta);
  assert.equal(result.outcomes[0].objective, "Deliver the tour");
  assert.equal(result.outcomes[0].owner_agent_id, "author");
  assert.deepEqual(result.outcomes[0].todo_ids, ["todo_tour"]);
  assert.deepEqual(result.outcomes[0].requirements.map(r => r.id), ["opening", "order"]);
  assert.throws(() => refineGoalOutcome(original, goal, null, "author", delta), /outcome Agent/);
  assert.throws(() => refineGoalOutcome(head, goal, null, "other", delta), /own outcomes/);
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: repeated reviews retain full declaration provenance`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-review-")); t.after(() => rm(root, {recursive: true, force: true}));
  const store = provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
  const original = fixture();
  let state = refineGoalOutcome(original, goal, null, "author", patch());
  for (let index = 1; index < 64; index++) state = refineGoalOutcome({...original, goal_outcomes: state}, goal, null, "author", {
    outcome_id: "tour", source: {ref: `message:origin-${index}`, summary: "Retained declaration provenance"},
  });
  const origins = structuredClone(state.outcomes[0].sources);
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
    next_projection: {...original, goal_outcomes: state}, events: [], receipts: []});
  for (let index = 1; index <= 3; index++) {
    const before = await inspectGoalAcceptance(store, goal);
    const request = {goal_id: goal, actor_agent_id: "author", operation_id: `review-${index}`,
      expected_provider_revision: before.provider_revision, refinement: {outcome_id: "tour", review: [
        {id: "opening", conclusion: "met", evidence_refs: [`artifact:tour-${index}`], note: "Read the retained opening"},
      ]}};
    const applied = await refineGoalAcceptanceOutcome(store, request);
    assert.equal(applied.status, "applied");
    assert.equal((await refineGoalAcceptanceOutcome(store, request)).status, "replayed");
    const readback = await inspectGoalAcceptance(store, goal);
    const outcomes = ((readback.goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).outcomes as JsonObject[];
    assert.deepEqual(outcomes[0].sources, origins);
    assert.equal(outcomes[0].revision, 64 + index);
    const requirement = (outcomes[0].requirements as JsonObject[])[0];
    assert.equal(requirement.description, "Keep the opening");
    assert.equal(requirement.status, "unverified");
    assert.deepEqual((requirement.agent_review as JsonObject).evidence_refs, [`artifact:tour-${index}`]);
    assert.equal((requirement.agent_review as JsonObject).independently_verified, false);
    assert.equal((await refineGoalAcceptanceOutcome(store, {...request, operation_id: `stale-${index}`})).status, "conflict");
    for (const refinement of [
      {outcome_id: "tour", requirements: [{id: "new", description: "A new obligation"}]},
      {outcome_id: "tour", source: {ref: "message:overflow", summary: "Another declaration origin"}},
      {outcome_id: "tour", source: {...origins[0], summary: "Rewrite old provenance"}},
    ]) await assert.rejects(() => refineGoalAcceptanceOutcome(store, {...request,
      operation_id: `rejected-${index}`, expected_provider_revision: readback.provider_revision, refinement}));
    assert.deepEqual(await inspectGoalAcceptance(store, goal), readback, "rejected declarations must not commit or prune origins");
  }
  const withoutSource = patch(); delete withoutSource.source;
  assert.throws(() => refineGoalOutcome(original, goal, null, "author", withoutSource), /require source provenance/);
  const head = {...original, goal_outcomes: state};
  assert.throws(() => refineGoalOutcome(head, goal, null, "other", {outcome_id: "tour", review: []}), /own outcomes/);
  assert.throws(() => refineGoalOutcome(head, goal, null, "author", {outcome_id: "tour", review: []}), /every retained requirement/);
  assert.throws(() => refineGoalOutcome(head, goal, null, "author", {outcome_id: "tour", source: null}), /outcome source/);
});

test("work-link maintenance preserves origins while new requirements still need provenance", () => {
  const original = authorityProjectionFixture(goal, [
    {todo_id: "todo_tour", role: "agent", status: "open", done: false, archive_state: "active", text: "Produce the tour", task_class: "advancement_task", claimed_by: "author"},
    {todo_id: "todo_next", role: "agent", status: "open", done: false, archive_state: "active", text: "Validate the tour", task_class: "advancement_task", claimed_by: "author"},
    {todo_id: "todo_peer", role: "agent", status: "open", done: false, archive_state: "active", text: "Peer work", task_class: "advancement_task", claimed_by: "peer"},
  ]);
  const first = refineGoalOutcome(original, goal, null, "author", patch({review: [
    {id: "opening", conclusion: "met", evidence_refs: ["artifact:tour-v1"], note: "Read the original tour"},
  ]}));
  const head = {...original, goal_outcomes: first};
  const linked = refineGoalOutcome(head, goal, null, "author", {outcome_id: "tour", todo_ids: ["todo_next"]});
  assert.deepEqual(linked.outcomes[0].todo_ids, ["todo_tour", "todo_next"]);
  assert.deepEqual(linked.outcomes[0].sources, first.outcomes[0].sources);
  assert.deepEqual(linked.outcomes[0].requirements, first.outcomes[0].requirements);
  const observed = (projectGoalAcceptance({...original, goal_outcomes: linked}, goal).outcome_requirements as JsonObject).outcomes as JsonObject[];
  const requirement = (observed[0].requirements as JsonObject[])[0];
  assert.equal((requirement.agent_review as JsonObject).basis_current, false, "new work cannot retain an old review's current basis");
  assert.equal(requirement.planning_satisfied, false);
  assert.throws(() => refineGoalOutcome(head, goal, null, "author", {outcome_id: "tour", todo_ids: ["todo_peer"]}), /another Agent/);
  assert.throws(() => refineGoalOutcome(head, goal, null, "author", {outcome_id: "tour",
    requirements: [{id: "order", description: "Retain ordering"}]}), /require source provenance/);
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: referenced checks bind reviewed requirements, preserve disabled checks and replay`, async t => {
  const root = await mkdtemp(join(tmpdir(), "referenced-check-")); t.after(() => rm(root, {recursive: true, force: true}));
  const store = provider === "file" ? new FileAuthorityStore(root, goal) : new SqliteAuthorityStore(root, goal);
  const head = fixture(); head.goal_outcomes = refineGoalOutcome(head, goal, null, "author", patch());
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: head, events: [], receipts: []});
  const original = await inspectGoalAcceptance(store, goal);
  const document = {outcome_id: "tour", criteria: [{id: "opening", validation_argv: ["true"]}]};
  const request = {goal_id: goal, actor_agent_id: null, operation_id: "checks", expected_provider_revision: original.provider_revision, document};
  const preview = await configureGoalAcceptance(store, {...request, dry_run: true});
  const resolved = preview.resolved_document as JsonObject;
  assert.equal(resolved.objective, "Deliver the tour");
  assert.deepEqual(resolved.scope, {kind: "selected_work", todo_ids: ["todo_tour"]});
  assert.deepEqual(resolved.bindings, [{todo_id: "todo_tour", criterion_ids: ["opening"]}]);
  assert.equal((resolved.criteria as JsonObject[])[0].description, "Keep the opening");
  assert.deepEqual(await inspectGoalAcceptance(store, goal), original, "prepare never writes or executes");
  for (const document of [{outcome_id: "missing", criteria: request.document.criteria},
    {outcome_id: "tour", criteria: [{id: "missing", validation_argv: ["true"]}]},
    {...request.document, objective: "Replace the original"},
    {outcome_id: "tour", criteria: [{id: "opening", description: "Rewrite the requirement", validation_argv: ["true"]}]}]) {
    await assert.rejects(configureGoalAcceptance(store, {...request, document, dry_run: true}));
  }
  const reviewed = await refineGoalAcceptanceOutcome(store, {goal_id: goal, actor_agent_id: "author", operation_id: "review",
    expected_provider_revision: original.provider_revision, refinement: {outcome_id: "tour", source: {ref: "review:1", summary: "Inspected output"},
      review: [{id: "opening", conclusion: "met", evidence_refs: ["tour.txt"], note: "Opening remains"}]}});
  const admitted = {...request, review_context_digest: preview.review_context_digest};
  assert.equal((await configureGoalAcceptance(store, admitted)).status, "applied", "review bookkeeping alone does not invalidate a prepared check");
  const configured = await inspectGoalAcceptance(store, goal);
  assert.equal((configured.goal_acceptance_contract as JsonObject).outcome_id, "tour");
  const next = await configureGoalAcceptance(store, {...request, operation_id: "next-preview", expected_provider_revision: configured.provider_revision, dry_run: true});
  const changed = await refineGoalAcceptanceOutcome(store, {goal_id: goal, actor_agent_id: "author", operation_id: "requirement",
    expected_provider_revision: configured.provider_revision, refinement: {outcome_id: "tour", source: {ref: "message:2", summary: "Preserve ordering too"},
      requirements: [{id: "order", description: "Preserve ordering"}]}});
  const stale = await configureGoalAcceptance(store, {...request, operation_id: "stale-plan", expected_provider_revision: configured.provider_revision,
    review_context_digest: next.review_context_digest});
  assert.equal(stale.reason_code, "goal_acceptance_review_context_mismatch");
  assert.equal((await configureGoalAcceptance(store, admitted)).status, "replayed", "historical retry never re-resolves or reconfigures intent");
  const disabled = await configureGoalAcceptance(store, {...request, operation_id: "disable", expected_provider_revision: changed.provider_revision, document: null});
  const after = await refineGoalAcceptanceOutcome(store, {goal_id: goal, actor_agent_id: "author", operation_id: "more-evidence",
    expected_provider_revision: disabled.provider_revision, refinement: {outcome_id: "tour", source: {ref: "review:2", summary: "Continue polishing"}}});
  assert.equal((after.goal_acceptance_contract as JsonObject).criteria, undefined, "removing checks leaves default outcome review available");
  assert.equal(Object.hasOwn((await store.loadAuthority() as {head: JsonObject}).head.goal_acceptance as JsonObject, "enabled"), false);
  assert.equal(Object.hasOwn(reviewed.goal_acceptance_contract as JsonObject, "enabled"), false);
});

for (const checksConfigured of [false, true]) test(`upgrade: every Goal receives the same refinement/review loop with checks=${checksConfigured}`, async t => {
  const root = await mkdtemp(join(tmpdir(), "outcome-upgrade-")); t.after(() => rm(root, {recursive: true, force: true}));
  const store = new SqliteAuthorityStore(root, goal);
  await store.commitAuthority({operation_id: "seed", expected_provider_revision: null, next_projection: fixture(), events: [], receipts: []});
  const before = await inspectGoalAcceptance(store, goal);
  const document = {scope: {kind: "selected_work", todo_ids: ["todo_tour"]}, objective: "Deliver the tour", non_goals: [],
    criteria: [{id: "opening", description: "Keep the opening", validation_argv: ["true"]}], bindings: [{todo_id: "todo_tour", criterion_ids: ["opening"]}]};
  await configureGoalAcceptance(store, {goal_id: goal, actor_agent_id: null, operation_id: "initial-checks", document,
    expected_provider_revision: before.provider_revision});
  const current = await store.loadAuthority(); assert.equal(current.status, "loaded"); if (current.status !== "loaded") return;
  const {owner_goal_ref: _ref, ...state} = current.head.goal_acceptance as JsonObject;
  // An actual old persisted Goal; not a specially activated new fixture.
  await store.commitAuthority({operation_id: "previous-version", expected_provider_revision: current.provider_revision,
    next_projection: {...current.head, goal_acceptance: {...state, schema_version: "loopx_goal_acceptance_v0", enabled: checksConfigured}}, events: [], receipts: []});
  const old = await inspectGoalAcceptance(store, goal);
  const request = {goal_id: goal, goal_ref: goalRef, actor_agent_id: "author", operation_id: "upgrade-refinement",
    expected_provider_revision: old.provider_revision, refinement: patch()};
  const upgraded = await refineGoalAcceptanceOutcome(store, request);
  assert.equal(upgraded.status, "applied");
  const result = upgraded.goal_acceptance_contract as JsonObject;
  assert.equal(Object.hasOwn(result, "enabled"), false);
  assert.equal(Array.isArray(result.criteria), checksConfigured);
  assert.equal(((result.outcome_requirements as JsonObject).outcomes as JsonObject[]).length, 1);
  const canonical = await store.loadAuthority(); assert.equal(canonical.status, "loaded"); if (canonical.status !== "loaded") return;
  assert.equal((canonical.head.goal_acceptance as JsonObject).schema_version, "loopx_goal_acceptance_v2");
  assert.equal(Object.hasOwn(canonical.head.goal_acceptance as JsonObject, "enabled"), false);
  assert.deepEqual(canonical.head.root_commitments, current.head.root_commitments);
  const review = await refineGoalAcceptanceOutcome(store, {...request, operation_id: "upgrade-review", expected_provider_revision: upgraded.provider_revision,
    refinement: {outcome_id: "tour", source: {ref: "artifact:review", summary: "Inspected the introduction"},
      review: [{id: "opening", conclusion: "unmet", evidence_refs: ["tour.txt"], note: "Introduction still missing"}]}});
  assert.equal(((review.goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).goal_completion_assessed, false);
  assert.equal((((review.goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).acceptance_gaps as JsonObject[]).length, 1);
});

test("outcome validation errors report exact limits, missing keys and opaque-id rules without echoing inputs", () => {
  const head = fixture();
  assert.throws(
    () => refineGoalOutcome(head, goal, null, "author", patch({source: {ref: "/tmp/SECRET_PATH/" + "x".repeat(130), summary: "ok"}})),
    error => {
      assert.match(String(error), /source ref must be bounded nonempty text \(got 147 UTF-16 code units, max 128\)/);
      assert.match(String(error), /must also be an opaque identifier/);
      assert.doesNotMatch(String(error), /SECRET_PATH/);
      return true;
    },
  );
  assert.throws(
    () => refineGoalOutcome(head, goal, null, "author", patch({requirements: [{id: "r1", SECRET_EXTRA: "SECRET_VAL"}] as unknown as JsonObject[]})),
    error => {
      assert.equal(
        (error as Error).message,
        "outcome fields are missing or unsupported (missing: description; unsupported field count: 1; allowed: id, description)",
      );
      assert.doesNotMatch((error as Error).message, /SECRET_EXTRA|SECRET_VAL/);
      return true;
    },
  );
  assert.throws(
    () => refineGoalOutcome(head, goal, null, "author", patch({
      requirements: Array.from({length: 33}, (_, i) => ({id: `r${i}`, description: `Keep ${i}`})),
    })),
    /requirements exceeds its supported capacity \(got 33 items, max 32\)/,
  );
  const emoji = "\u{1F600}";
  const accepted = refineGoalOutcome(head, goal, null, "author", patch({
    objective: emoji.repeat(512),
    requirements: [{id: "opening", description: emoji.repeat(1000)}],
    source: {ref: "message:emoji-boundary", summary: emoji.repeat(256)},
  }));
  assert.equal(accepted.outcomes[0].objective.length, 1024);
  assert.equal(accepted.outcomes[0].requirements[0].description.length, 2000);
  assert.equal(accepted.outcomes[0].sources[0].summary.length, 512);
  for (const [overflow, expected] of [
    [{objective: emoji.repeat(513)}, /outcome objective must be bounded nonempty text \(got 1026 UTF-16 code units, max 1024\)/],
    [{requirements: [{id: "opening", description: emoji.repeat(1001)}]}, /requirement description must be bounded nonempty text \(got 2002 UTF-16 code units, max 2000\)/],
    [{source: {ref: "message:emoji-over", summary: emoji.repeat(257)}}, /source summary must be bounded nonempty text \(got 514 UTF-16 code units, max 512\)/],
  ] as const) {
    assert.throws(() => refineGoalOutcome(head, goal, null, "author", patch(overflow)), expected);
  }
});

test("replacement work stays within one current outcome and the acting Agent's authority", () => {
  const task = {role: "agent", task_class: "advancement_task", status: "open",
    done: false, archive_state: "active", text: "Produce the tour", claimed_by: "author"};
  const base = authorityProjectionFixture(goal, [
    {...task, todo_id: "todo_tour", status: "done", done: true},
    {...task, todo_id: "todo_new"}, {...task, todo_id: "todo_other"},
    {...task, todo_id: "todo_peer", claimed_by: "peer"},
    {...task, todo_id: "todo_done", status: "done", done: true},
    {...task, todo_id: "todo_monitor", task_class: "continuous_monitor"},
    {...task, todo_id: "todo_user", role: "user", task_class: "user_action"},
  ]);
  const head = {...base, goal_outcomes: refineGoalOutcome(base, goal, null, "author", patch())};
  const other = {...head, goal_outcomes: refineGoalOutcome(head, goal, null, "author",
    patch({outcome_id: "other", todo_ids: ["todo_other"]}))};
  const link = (current: JsonObject, actor = "author") => linkReplacementWork(current, goal, actor,
    "todo_tour", ["todo_peer", "todo_user", "todo_monitor", "todo_done", "todo_other", "todo_new"]);
  const updated = link(other)!;
  assert.deepEqual(updated.refinement, {outcome_id: "tour", todo_ids: ["todo_new"]});
  assert.equal(link({...other, goal_outcomes: updated.goal_outcomes}), null);
  assert.equal(link(other, "peer"), null);
  assert.equal(link({...other, goal_acceptance_lifecycle: {schema_version: "loopx_goal_acceptance_lifecycle_v0",
    state: "active", goal_ref: goalRef}}), null);
  const ambiguous = refineGoalOutcome(other, goal, null, "author", {outcome_id: "other", todo_ids: ["todo_tour"]});
  assert.equal(link({...other, goal_outcomes: ambiguous}), null);
});
