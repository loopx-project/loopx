import assert from "node:assert/strict";
import test from "node:test";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {executeCoordinationTodoTerminalLifecycle as complete, type CoordinationTodoTerminalLifecycleInput}
  from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import {classifyUserBlockerAvailable, classifyUserCompletionSource, classifyUserCompletionFollowthrough,
  isInactiveUserCompletionTarget, isUnavailableUserBlocker, evaluateUserCompletion, planUserCompletion,
  requireCompletionDecisionOutcome} from "../../loopx/control_plane/todos/user_completion.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

const scope = {schema_version: "decision_scope_v0", kind: "direction", granularity: "action", scope_key: "publish"};
const other = {...scope, scope_key: "announce"};
const target: JsonObject = {todo_id: "todo_target", role: "agent", task_class: "advancement_task",
  status: "blocked", done: false, claimed_by: "agent-a", required_decision_scopes: [scope]};
const gate: JsonObject = {todo_id: "todo_gate", role: "user", task_class: "user_gate", status: "open",
  decision_scope: scope, unblocks_todo_id: "todo_target"};

test("approval consumes only covered requirements and preserves independent rejection", () => {
  const rejection = {schema_version: "todo_decision_scope_outcome_v0", decision_scope: other,
    outcome: "reject", source_todo_id: "todo_other_gate"};
  const current = {...target, required_decision_scopes: [scope, other], decision_scope_outcomes: [rejection]};
  const plan = planUserCompletion(gate, [current, gate], "approve");
  assert.deepEqual(plan.updates.required_decision_scopes, [other]);
  assert.deepEqual(plan.updates.decision_scope_outcomes, [rejection]);
  assert.equal(plan.updates.status, undefined);
  assert.equal(plan.unblock_resume?.state, "decision_requirements_remaining");
  assert.deepEqual(current.required_decision_scopes, [scope, other], "planning must not mutate its snapshot");
});

test("another exact User blocker prevents resume, unrelated work does not", () => {
  const remaining = {...gate, todo_id: "todo_other"};
  assert.equal(planUserCompletion(gate, [target, gate, remaining], "approve").unblock_resume?.state, "other_user_blockers_active");
  assert.equal(planUserCompletion(gate, [target, gate, {...remaining, unblocks_todo_id: "todo_elsewhere"}], "approve").unblock_resume?.state, "resumed");
  assert.equal(planUserCompletion(gate, [target, gate, {...remaining, status: "done", done: true}], "approve").unblock_resume?.state, "resumed");
});

test("an admitted deferred User gate still carries its explicit decision effects", () => {
  const deferred = {...gate, status: "deferred", done: true, resume_when: "owner_decision_ready"};
  const plan = planUserCompletion(deferred, [target, deferred], "approve");
  assert.equal(plan.updates.status, "open");
  assert.deepEqual(plan.updates.required_decision_scopes, []);
  assert.equal(plan.unblock_resume?.state, "resumed");
  assert.equal(plan.decision_scope_resolution?.state, "resolved");
});

for (const outcome of ["approve", "reject", "cancel"] as const) {
  test(`${outcome} cannot revive terminal, deferred, superseded or archived work`, () => {
    for (const change of [{status: "done", done: true}, {status: "deferred", done: true},
      {archive_state: "archive"}, {superseded_by: "todo_replacement"}, {done: true},
      {status: "cancelled"}, {status: "canceled"}, {status: "superseded"}, {status: "pending"}]) {
      const plan = planUserCompletion(gate, [{...target, ...change}, gate], outcome);
      assert.deepEqual(plan.updates, {});
    }
    assert.deepEqual(planUserCompletion({...gate, status: "done", done: true}, [target], outcome).updates, {},
      "a second completion is not fresh approval authority");
  });
}

test("User action completion and explicit blocker repair remain distinct", () => {
  const action = {...gate, task_class: "user_action"};
  assert.equal(planUserCompletion(action, [target], null).unblock_resume?.state, "decision_requirements_remaining");
  const ready = {...target, required_decision_scopes: []};
  assert.equal(planUserCompletion(action, [ready], null).unblock_resume?.state, "resumed");
  assert.equal(planUserCompletion(action, [{...ready, task_class: "blocker"}], null).unblock_resume?.state, "explicit_blocker_repair_required");
  assert.deepEqual(planUserCompletion({...gate, role: "agent"}, [ready], "approve").updates, {});
});


test("the newest exact-scope rejection replaces its prior outcome in place", () => {
  const first = {decision_scope: scope, outcome: "reject", source_todo_id: "todo_prior"};
  const independent = {decision_scope: other, outcome: "reject", source_todo_id: "todo_independent"};
  const plan = planUserCompletion(gate, [{...target, decision_scope_outcomes: [first, independent]}], "cancel");
  const outcomes = plan.updates.decision_scope_outcomes as JsonObject[];
  assert.equal(outcomes.length, 2);
  assert.equal(outcomes[0].outcome, "cancel");
  assert.equal(outcomes[0].source_todo_id, gate.todo_id);
  assert.deepEqual(outcomes[1], independent);
  const approved = {...target, required_decision_scopes: [], decision_scope_outcomes: [{...first, outcome: "approve"}]};
  assert.equal(planUserCompletion({...gate, task_class: "user_action"}, [approved], null).unblock_resume?.state, "resumed");
});

test("malformed decision history cannot be treated as an empty approval history", () => {
  assert.throws(() => planUserCompletion(gate, [{...target, decision_scope_outcomes: "invalid"}], "approve"),
    /decision_scope_outcomes must be an array/);
});

test("ordinary User cancellation leaves the dependent and its authority untouched", () => {
  const action = {...gate, task_class: "user_action", bound_agent: "agent-a"};
  for (const current of [target, {...target, required_decision_scopes: []}]) {
    const before = structuredClone(current);
    const plan = planUserCompletion(action, [current], "cancel");
    assert.deepEqual(plan.updates, {});
    assert.equal(plan.decision_scope_resolution, null);
    assert.equal(plan.unblock_resume?.state, "decision_cancelled");
    assert.equal(plan.unblock_resume?.changed, false);
    assert.deepEqual(current, before);
  }
});

test("shared completion bridge permits action cancellation but not invented approval", () => {
  const request = {schema_version: "todo_user_completion_request_v0", todos: [],
    source: {...gate, task_class: "user_action"}, decision_outcome: "cancel"};
  assert.doesNotThrow(() => evaluateUserCompletion(request));
  for (const outcome of ["approve", "reject"]) {
    assert.throws(() => evaluateUserCompletion({...request, decision_outcome: outcome}),
      /user_gate or cancelling a user_action/);
  }
  assert.throws(() => evaluateUserCompletion({...request, source: gate, decision_outcome: null}),
    /user_gate completion requires/);
  assert.throws(() => evaluateUserCompletion({...request, source: gate, materialized: false}),
    /must first materialize/);
});

test("native Gate closure without a decision preserves requirements and grants no approval", () => {
  const before = structuredClone(target);
  assert.equal(requireCompletionDecisionOutcome(gate, null), null);
  assert.deepEqual(planUserCompletion(gate, [target, gate], null), {
    updates: {}, unblock_resume: null, decision_scope_resolution: null,
  });
  assert.deepEqual(target, before);
});

test("approval clears covered terminal outcomes even when required_decision_scopes has no match", () => {
  for (const priorOutcome of ["reject", "cancel"] as const) {
    const prior = {schema_version: "todo_decision_scope_outcome_v0", decision_scope: scope,
      outcome: priorOutcome, source_todo_id: "todo_prior_gate"};
    const bare = {...target, required_decision_scopes: [], decision_scope_outcomes: [prior]};
    const direct = planUserCompletion(gate, [bare, gate], "approve");
    assert.deepEqual(direct.updates.decision_scope_outcomes, []);
    assert.equal(direct.updates.status, "open");
    assert.equal(direct.decision_scope_resolution, null);
    assert.equal(direct.unblock_resume?.state, "resumed");

    const broadGate = {...gate, todo_id: "todo_broad_gate",
      decision_scope: {...scope, granularity: "goal", scope_key: "*"}};
    const broad = planUserCompletion(broadGate, [bare, broadGate], "approve");
    assert.deepEqual(broad.updates.decision_scope_outcomes, []);
    assert.equal(broad.updates.status, "open");
    assert.equal(broad.unblock_resume?.state, "resumed");

    const action = {...gate, todo_id: "todo_other_action", task_class: "user_action", decision_scope: undefined};
    const whileBlocked = planUserCompletion(gate, [bare, gate, action], "approve");
    assert.equal(whileBlocked.unblock_resume?.state, "other_user_blockers_active");
    assert.deepEqual(whileBlocked.updates.decision_scope_outcomes, []);
    const afterGate = {...bare, ...whileBlocked.updates};
    const afterAction = planUserCompletion(action, [afterGate, action], null);
    assert.equal(afterAction.unblock_resume?.state, "resumed");
    assert.equal(afterAction.updates.status, "open");
  }

  const covered = {schema_version: "todo_decision_scope_outcome_v0", decision_scope: scope,
    outcome: "reject", source_todo_id: "todo_prior_scope"};
  const independent = {schema_version: "todo_decision_scope_outcome_v0", decision_scope: other,
    outcome: "reject", source_todo_id: "todo_prior_other"};
  const mixed = {...target, required_decision_scopes: [other], decision_scope_outcomes: [covered, independent]};
  const partial = planUserCompletion(gate, [mixed, gate], "approve");
  assert.equal(partial.decision_scope_resolution, null);
  assert.equal(partial.unblock_resume?.state, "decision_requirements_remaining");
  assert.deepEqual(partial.updates.decision_scope_outcomes, [independent]);
  const otherGate = {...gate, todo_id: "todo_other_gate", decision_scope: other};
  const final = planUserCompletion(otherGate, [{...mixed, ...partial.updates}, otherGate], "approve");
  assert.deepEqual(final.updates.required_decision_scopes, []);
  assert.deepEqual(final.updates.decision_scope_outcomes, []);
  assert.equal(final.unblock_resume?.state, "resumed");

  const openWithStale = {...target, status: "open", required_decision_scopes: [], decision_scope_outcomes: [covered]};
  const clearedOpen = planUserCompletion(gate, [openWithStale, gate], "approve");
  assert.equal(clearedOpen.unblock_resume?.state, "target_not_blocked");
  assert.deepEqual(clearedOpen.updates, {decision_scope_outcomes: []});

  const blockerWithStale = {...target, task_class: "blocker", required_decision_scopes: [], decision_scope_outcomes: [covered]};
  const clearedBlocker = planUserCompletion(gate, [blockerWithStale, gate], "approve");
  assert.equal(clearedBlocker.unblock_resume?.state, "explicit_blocker_repair_required");
  assert.deepEqual(clearedBlocker.updates, {decision_scope_outcomes: []});

  const unrelatedGate = {...gate, todo_id: "todo_unrelated_gate", decision_scope: other};
  const untouched = planUserCompletion(unrelatedGate, [openWithStale, unrelatedGate], "approve");
  assert.equal(untouched.unblock_resume?.state, "target_not_blocked");
  assert.deepEqual(untouched.updates, {});
});

test("superseded User sources cannot resolve, reject, cancel or resume their dependent", () => {
  const before = structuredClone(target);
  for (const status of ["open", "deferred"]) {
    const source = {...gate, status, done: status === "deferred", superseded_by: "todo_replacement"};
    for (const outcome of ["approve", "reject", "cancel", null] as const) {
      const row = outcome === null ? {...source, task_class: "user_action"} : source;
      assert.deepEqual(planUserCompletion(row, [target, row], outcome),
        {updates: {}, unblock_resume: null, decision_scope_resolution: null});
    }
  }
  assert.deepEqual(target, before);
});

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) for (const superseded of [false, true]) {
  test(`${Store.name}: ${superseded ? "superseded" : "deferred"} sibling gate across restart`, async t => {
    const root = await mkdtemp(join(tmpdir(), "user-completion-"));
    t.after(async () => { closeSqliteAuthorityHandles(root); await rm(root, {recursive: true, force: true}); });
    const goal_id = "user-completion";
    let store = new Store(root, goal_id);
    const a = {...gate, todo_id: "todo_gate_a", text: "Approve publication", done: false,
      archive_state: "active", bound_agent: "agent-a"};
    const b = {...a, todo_id: "todo_gate_b", text: "Confirm timing", status: "deferred", done: true,
      decision_scope: other, resume_when: "owner_decision_ready", ...(superseded ? {superseded_by: a.todo_id} : {})};
    const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
      events: [], receipts: [], next_projection: authorityProjectionFixture(goal_id, [
        {...target, text: "Publish", archive_state: "active"}, a, b,
        {...a, todo_id: "todo_gate_superseded", superseded_by: a.todo_id},
      ])});
    assert.equal(seed.status, "applied");
    let previous = seed.cursor;
    for (const {todo_id} of superseded ? [a] : [a, b]) {
      const waiting = !superseded && todo_id === a.todo_id;
      const operation_id = "approve-" + todo_id;
      const request: CoordinationTodoTerminalLifecycleInput = {goal_id, todo_id, expected_role: "user",
        command: "complete", decision_outcome: "approve", operation_identity: {kind: "explicit", operation_id},
        actor_agent_id: "agent-a", registered_agents: ["agent-a"], lifecycle_grants: [], authority_reason: null,
        lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: true,
        requested_no_followup: false, requested_completion_turn_key: null, requested_completion_identity_source: null,
        linked_successor_todo_ids: [], successor_intents: [], note: null, evidence: "Owner approved", reason: null,
        clear_claim: false, validation_declaration: null, validation_receipt: null, completion_policy_request: null,
        dry_run: false, now: new Date("2026-09-18T06:00:00Z")};
      const applied = await complete(store, request);
      assert.equal(applied.status, "applied", JSON.stringify(applied));
      const resume = applied.unblock_resume as JsonObject;
      assert.equal(resume.state, waiting ? "other_user_blockers_active" : "resumed");
      assert.equal(resume.previous_status, "blocked");
      if (waiting) assert.deepEqual(resume.remaining_user_blocker_todo_ids, [b.todo_id]);
      else assert.equal(resume.claimed_by, "agent-a");
      if (todo_id === a.todo_id) assert.deepEqual(
        (applied.decision_scope_resolution as JsonObject).resolved_required_decision_scopes, [scope]);

      closeSqliteAuthorityHandles(root);
      store = new Store(root, goal_id, {existingOnly: true});
      const head = await store.loadAuthority();
      assert.equal(head.status, "loaded");
      const row = (id: string) => (head.head.todos as JsonObject[]).find(todo => todo.todo_id === id)!;
      assert.equal(row(todo_id).status, "done");
      if (todo_id === a.todo_id) assert.equal(row(b.todo_id).status, "deferred");
      assert.equal(row("todo_target").status, waiting ? "blocked" : "open");
      assert.deepEqual(row("todo_target").required_decision_scopes, []);
      const {cursor, provider_revision} = head;
      assert.equal(cursor, String(Number(previous) + 1));
      assert.equal(cursor, applied.cursor);
      assert.equal(provider_revision, applied.provider_revision);
      const receipt = await store.readReceipt(operation_id);
      assert.equal(receipt.status, "found");
      assert.equal(receipt.cursor, cursor);
      assert.equal(receipt.provider_revision, provider_revision);
      const replay = await complete(store, request);
      assert.equal(replay.status, "replayed");
      assert.equal(replay.changed, false);
      assert.deepEqual(replay, {...applied, status: "replayed", changed: false});
      assert.deepEqual(await store.loadAuthority(), head);
      assert.deepEqual(await store.readReceipt(operation_id), receipt);
      const scan = await store.scanCommitted(previous, 2);
      assert.equal(scan.status, "page");
      assert.equal(scan.has_more, false);
      assert.deepEqual(scan.transactions.map(tx => tx.operation_id), [operation_id]);
      const [tx] = scan.transactions;
      assert.deepEqual(tx.projection, head.head);
      assert.deepEqual({status: "found", cursor: tx.cursor, provider_revision: tx.provider_revision, receipts: tx.receipts}, receipt);
      previous = cursor;
    }
  });
}

function completionWitnesses() {
  const bits = [false, true];
  const examples: string[] = [];
  for (const status of ["open", "blocked", "deferred", "done", "other"] as const)
    for (const archived of bits) for (const doneFlag of bits) for (const superseded of bits) {
      const row = {status, archive_state: archived ? "archive" : "active", done: doneFlag,
        superseded_by: superseded ? "todo_new" : null};
      const active = !archived && !superseded && !doneFlag && ["open", "blocked"].includes(status);
      const available = classifyUserBlockerAvailable({archived, status, doneFlag, superseded});
      assert.equal(available, active || (!archived && !superseded && status === "deferred"));
      assert.equal(isUnavailableUserBlocker(row), !available);
      const inactive = isInactiveUserCompletionTarget(row);
      assert.equal(inactive, !active);
      const b = `⟨${archived}, .${status === "open" ? "open_" : status}, ${doneFlag}, ${superseded}⟩`;
      examples.push(`example : blockerAvailable ${b} = ${available} ∧ targetInactive ${b} = ${inactive} := by decide`);
    }
  assert.equal(examples.length, 40);
  const admissions = {
    user_gate: ["ineligible", "gate_approve", "gate_reject", "gate_cancel"],
    user_action: ["action_complete", "ineligible", "ineligible", "action_cancel"],
    other: ["ineligible", "ineligible", "ineligible", "ineligible"],
  };
  for (const kind of ["user_gate", "user_action", "other"] as const)
    for (const available of bits) for (const linked of bits)
      for (const [i, outcome] of ([null, "approve", "reject", "cancel"] as const).entries()) {
        const state = classifyUserCompletionSource(kind, available, linked, outcome);
        assert.equal(state, available && linked ? admissions[kind][i] : "ineligible");
        examples.push(`example : classifySource .${kind} ${available} ${linked} .${outcome ?? "none"} = .${state} := rfl`);
      }
  assert.equal(examples.length, 40 + 48);
  const targets = ["missing", "inactive", "open", "blocked_ordinary", "blocked_blocker"] as const;
  for (const hasGateScope of bits) for (const sibling of bits) for (const pending of bits) {
    const blocked = sibling ? "other_user_blockers_active" : pending ? "decision_requirements_remaining" : "resumed";
    const positive = ["target_not_found", "target_not_active", "target_not_blocked", blocked, "explicit_blocker_repair_required"];
    const missing = "target_or_decision_scope_not_found";
    const negative = (record: string) => [missing, "target_not_active", ...Array(3).fill(hasGateScope ? record : missing)];
    const table = {gate_approve: positive, action_complete: positive, gate_reject: negative("record_gate_rejection"),
      gate_cancel: negative("record_gate_cancellation"), ineligible: Array(5).fill("noop"), action_cancel: Array(5).fill("decision_cancelled_noop")};
    for (const sourceState of Object.keys(table) as (keyof typeof table)[]) for (const [i, targetState] of targets.entries()) {
      const action = classifyUserCompletionFollowthrough({sourceState, targetState, hasGateScope,
        hasOtherActiveUserBlocker: sibling, hasRemainingRequirementsOrRejection: pending});
      assert.equal(action, table[sourceState][i]);
      const target = targetState === "open" ? "open_" : targetState;
      examples.push(`example : classifyFollowthrough ⟨.${sourceState}, .${target}, ${hasGateScope}, ${sibling}, ${pending}⟩ = .${action} := rfl`);
    }
  }
  assert.equal(examples.length, 40 + 48 + 240);
  return examples;
}

test("all 328 blocker, source and followthrough cells agree with the decision tables", () => { completionWitnesses(); });

test("Core Lean agrees with every User completion witness", async t => {
  const model = await readFile(new URL("../models/user_completion/UserCompletion.lean", import.meta.url), "utf8");
  const result = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
    {input: [model, ...completionWitnesses()].join("\n"), encoding: "utf8"});
  if (result.error && "code" in result.error && result.error.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.doesNotMatch(result.stdout + result.stderr, /depends on axioms/);
});
