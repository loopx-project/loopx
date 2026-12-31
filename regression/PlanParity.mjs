// Feed actual transition observations to the checked P2 models. No caller data.
import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {bootstrapAcceptanceTree, evaluateAcceptanceTree, evolveAcceptanceTree}
  from "../loopx/control_plane/goals/acceptance_tree.ts";
import {FileAuthorityStore} from "../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {executeCoordinationTodoTerminalLifecycle}
  from "../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {authorityProjectionFixture} from "../tests/control_plane_ts/authority_projection_fixture.ts";

async function check(name, projection, cases, negative) {
  assert(cases.length > 0);
  const model = await readFile(new URL(name + ".lean", import.meta.url), "utf8");
  const run = rows => {
    const input = [model, "open " + name, projection, ...rows, ""].join("\n");
    const result = spawnSync("lean", ["-DwarningAsError=true", "--stdin"],
      {input, encoding: "utf8", timeout: 60000});
    if (result.error) throw result.error;
    return result;
  };
  const result = run(cases);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  for (const fault of negative) {
    const mutant = run([fault]);
    assert.equal(mutant.status, 1);
    assert.match(mutant.stdout, /tactic 'decide' proved that the proposition[^]*is false/);
  }
  console.log(name, cases.length, "observations matched,", negative.length, "negative controls rejected");
}

function nat(value) {
  assert(Number.isSafeInteger(value) && value >= 0);
  return value;
}

function deadlines() {
  const measured = evaluateAcceptanceTree(bootstrapAcceptanceTree({
    goal_id: "example", objective: "Check score under fixed deadlines",
    gates: [{id: "gate", title: "Correct output", check_argv: ["check"], timeout_seconds: 10}],
    metrics: [{id: "time", metric: "latency", unit: "ms", higher_is_better: false,
      measure_argv: ["measure"], timeout_seconds: 10}],
  }), {
    gate_results: [{gate_id: "gate", candidate_ref: "A", passed: true}],
    metric_readings: [{metric_id: "time", candidate_ref: "A", value: 5}],
  });
  const values = [1, 9, 10, 11, 300];
  const cases = [];
  for (const gate of values) for (const metric of values) {
    let current = measured;
    const edits = [];
    // A no-op and a second proposal exercise outstanding owner requests.
    for (const [g, m] of [[gate, metric], [10, 10], [metric, gate]]) {
      edits.push(`⟨${g}, ${m}⟩`);
      current = evolveAcceptanceTree(current, {
        update_gates: [{id: "gate", timeout_seconds: g}],
        upsert_metrics: [{id: "time", timeout_seconds: m}],
      }, "worker").tree;
      const pending = current.pending_owner_gate;
      const patch = pending?.proposed_patch;
      const proposed = pending === null ? "none"
        : `some (${nat(patch.update_gates[0].timeout_seconds)}, ${nat(patch.upsert_metrics[0].timeout_seconds)})`;
      const baseline = current.metrics[0].ratchet.baseline_value;
      const observed = [nat(current.revision), nat(current.gates[0].timeout_seconds),
        nat(current.metrics[0].timeout_seconds), baseline === null ? "none" : "some " + nat(baseline), proposed];
      cases.push(`example : observe [${edits}] = (${observed}) := by decide`);
    }
  }
  return cases;
}

await check("AcceptanceDeadlines", `
def observe (edits : List Basis) : Nat × Nat × Nat × Option Nat × Option (Nat × Nat) :=
  let s := edits.foldl edit ⟨2, ⟨10, 10⟩, some 5, none⟩
  (s.revision, s.basis.gate, s.basis.metric, s.baseline, s.pending.map fun p => (p.gate, p.metric))
`, deadlines(), [
  "example : observe [⟨11,10⟩] = (3,11,10,none,none) := by decide",
  "example : observe [⟨10,9⟩] = (3,10,9,none,none) := by decide",
]);

async function retire(Store, schema, state, dependency, route) {
  const root = await mkdtemp(join(tmpdir(), "plan-parity-"));
  try {
    const goal = "replan";
    const target = "todo_target";
    const other = "todo_other";
    const store = new Store(root, goal);
    const todos = [target, other, "todo_waiting"].map(todo_id => ({
      todo_id, role: "agent", status: "open", done: false, text: todo_id,
      archive_state: "active", task_class: "advancement_task", claimed_by: "worker",
    }));
    Object.assign(todos[2], {status: state, done: state === "done" || state === "deferred"});
    if (dependency) todos[2].resume_when = dependency;
    const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
      next_projection: authorityProjectionFixture(goal, todos, [], schema), events: [], receipts: []});
    assert.equal(seed.status, "applied");
    const before = await store.loadAuthority();
    assert.equal(before.status, "loaded");
    const outcome = await executeCoordinationTodoTerminalLifecycle(store, {
      goal_id: goal, registered_agents: ["worker"], actor_agent_id: "worker",
      expected_role: "agent", dry_run: false, now: new Date("2026-07-01T00:00:00Z"),
      todo_id: target, command: "supersede", lifecycle_grants: [], authority_reason: null,
      decision_outcome: null, operation_identity: {kind: "explicit", operation_id: "replace"},
      lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: false,
      requested_no_followup: false, requested_completion_turn_key: null,
      requested_completion_identity_source: null, linked_successor_todo_ids: route ? [other] : [],
      successor_intents: [], note: null, evidence: null, reason: "Revise work.", clear_claim: false,
      validation_declaration: null, validation_receipt: null, completion_policy_request: null,
    });
    const after = await store.loadAuthority();
    assert.equal(after.status, "loaded");
    const applied = outcome.status === "applied";
    if (!applied) {
      assert.equal(outcome.reason_code, "todo_dependency_pending", JSON.stringify(outcome));
      assert.deepEqual(after, before);
    } else {
      assert.notEqual(after.provider_revision, before.provider_revision);
      assert.equal(after.head.todos.find(t => t.todo_id === target).status, "done");
    }
    return applied;
  } finally {
    await rm(root, {recursive: true, force: true});
  }
}

// Independent edge labels: waiting=0, target=1, unrelated=2.
const scenarios = [
  ["open", null, "[]"],
  ["open", "todo_done:todo_other", "[(0,2)]"],
  ["done", "todo_done:todo_target", "[]"],
  ["open", "todo_done:todo_target", "[(0,1)]"],
  ["deferred", "todo_done:todo_target", "[(0,1)]"],
  ["blocked", "todo_done:todo_target", "[(0,1)]"],
  ["open", "  TODO_DONE:todo_target  ", "[(0,1)]"],
];
const rows = [];
for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const schema of ["legacy", "native"]) for (const route of [true, false]) {
    for (const [state, dependency, edges] of scenarios) {
      const ok = await retire(Store, schema, state, dependency, route);
      rows.push(`-- ${Store.name} ${schema} linked=${route} ${state} ${dependency}
example : permits ${edges} = ${ok} := by decide`);
    }
  }
}
await check("ReplanObligations", `
def permits (edges : List Edge) := (revise ⟨0, edges⟩ 0 (.supersede 1)).isSome
`, rows, [
  "example : permits [(0,1)] = true := by decide",
  "example : permits [(0,2)] = false := by decide",
]);
