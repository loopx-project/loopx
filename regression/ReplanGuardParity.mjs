// Compare the first pending obligation after each explicit release. The model
// numbers the target 0 and its two waiters 1 and 2 in provider order.
import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {FileAuthorityStore} from "../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {prepareCoordinationProjectionCommit} from "../loopx/control_plane/coordination/coordination_projection.ts";
import {coordinationCommandFixture} from "../tests/control_plane_ts/coordination_command_fixture.ts";
import {bootstrapAcceptanceTree, evolveAcceptanceTree, resolveAcceptanceTreeOwnerGate} from "../loopx/control_plane/goals/acceptance_tree.ts";

const cases = [];
for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  const root = await mkdtemp(join(tmpdir(), "replan-guard-"));
  try {
    const store = new Store(root, "goal-a");
    const {invoke, completion_todo_id: target, initial} = await coordinationCommandFixture(store, "supersede");
    assert.equal(initial.status, "loaded");
    const waiters = initial.head.todos.filter(t => t.role === "agent" && t.todo_id !== target &&
      t.status === "open" && t.task_class === "advancement_task" && !t.resume_when).slice(0, 2);
    assert.equal(waiters.length, 2);
    const ids = waiters.map(t => t.todo_id);
    let head = initial;
    for (let released = 0; released <= 2; released++) {
      const edits = released ? [waiters[released - 1]] :
        waiters.map(t => ({...t, resume_when: "todo_done:" + target})).reverse();
      const result = await store.commitAuthority(prepareCoordinationProjectionCommit({
        goal_id: "goal-a", expected_provider_revision: head.provider_revision, projection: head.head,
        operation_id: "dependencies-" + released,
        mutations: edits.map(todo => ({kind: "todo_upsert", todo, clear_fields: released ? ["resume_when"] : []})),
      }));
      assert.equal(result.status, "applied");
      head = await store.loadAuthority();
      assert.equal(head.status, "loaded");
      const outcome = await invoke(store);
      const after = await new Store(root, "goal-a").loadAuthority();
      assert.equal(after.status, "loaded");
      if (released < 2) {
        assert.equal(outcome.status, "failed");
        assert.equal(outcome.reason_code, "todo_dependency_pending");
        assert.equal(outcome.failure_kind, "decision_rejection");
        assert.equal(outcome.dependent_todo_id, ids[released]);
        assert.deepEqual(after, head);
      } else {
        assert.equal(outcome.status, "applied", JSON.stringify(outcome));
        assert.equal(after.head.todos.find(t => t.todo_id === target).status, "done");
      }
      const rows = [1, 2].map(i => `⟨${i}, false, true, ${i <= released ? "none" : "some 0"}⟩`);
      const seen = outcome.status === "applied" ? "none" : "some " + (ids.indexOf(outcome.dependent_todo_id) + 1);
      cases.push(`example : firstBlocker 0 [${rows}] = ${seen} := by decide`);
    }
  } finally {
    await rm(root, {recursive: true, force: true});
  }
}

const model = await readFile(new URL("ReplanObligations.lean", import.meta.url), "utf8");
const proof = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open ReplanObligations", ...cases, ""].join("\n"), encoding: "utf8", timeout: 60000,
});
if (proof.error) throw proof.error;
assert.equal(proof.status, 0, proof.stdout + proof.stderr);
console.log(cases.length, "supersede observations matched Lean");

// Combined qualification: every schedule of three moves over one real store,
// reopened by recovery, and one acceptance gate edited by a candidate. Both
// stores take alternate schedules. Every prefix of a schedule is also checked.
// The model bar is 20 minus the "<" latency threshold, so lower means weaker.
const base = bootstrapAcceptanceTree({
  goal_id: "combined", objective: "Check latency",
  metrics: [{id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false}],
  gates: [{id: "gate.time", title: "Latency", threshold: {operator: "<", value: 10, unit: "ms"}}],
});
const moves = ["arm1", "arm2", "rel1", "rel2", "recover", "weaken", "tighten", "approve"];
const traces = new Map();
const probes = [];
const schedules = moves.flatMap(a => moves.flatMap(b => moves.map(c => [a, b, c])));
for (const [index, names] of schedules.entries()) {
  const Store = [FileAuthorityStore, SqliteAuthorityStore][index % 2];
  const root = await mkdtemp(join(tmpdir(), "replan-combined-"));
  try {
    let store = new Store(root, "goal-a");
    const {invoke, completion_todo_id: target, initial} = await coordinationCommandFixture(store, "supersede");
    const waiters = initial.head.todos.filter(t => t.role === "agent" && t.todo_id !== target &&
      t.status === "open" && t.task_class === "advancement_task" && !t.resume_when).slice(0, 2);
    const commit = async (head, revision, waiter, armed, op) => {
      const todo = armed ? {...waiter, resume_when: "todo_done:" + target} : waiter;
      const result = await store.commitAuthority(prepareCoordinationProjectionCommit({
        goal_id: "goal-a", expected_provider_revision: revision, projection: head.head, operation_id: op,
        mutations: [{kind: "todo_upsert", todo, clear_fields: armed ? [] : ["resume_when"]}],
      }));
      return result.status === "applied" ? 1 : 0;
    };
    let tree = base, version = 0;
    const events = [];
    for (const [step, name] of names.entries()) {
      const head = await store.loadAuthority();
      const op = `${name}-${step}`;
      const k = Number(name.at(-1));
      if (name.startsWith("arm") || name.startsWith("rel")) {
        events.push(name.startsWith("arm") ? `.arm (${k}, 0)` : `.revise (${version}, .release (${k}, 0))`);
        version += await commit(head, head.provider_revision, waiters[k - 1], name.startsWith("arm"), op);
      } else if (name === "recover") {
        // Reopen, replay a journalled release from the first head, then add a new obligation.
        store = new Store(root, "goal-a");
        version += await commit(head, initial.provider_revision, waiters[0], false, op);
        const recovered = await store.loadAuthority();
        version += await commit(recovered, recovered.provider_revision, waiters[1], true, op + "-new");
        events.push(".recover [(0, .release (1, 0))] [(2, 0)]");
      } else {
        const proposed = name === "tighten" ? 8 : 11;
        const edit = evolveAcceptanceTree(tree, {update_gates: [{
          id: "gate.time", title: "Revised latency", threshold: {operator: "<", value: proposed, unit: "ms"},
        }]}, "agent-a");
        const verdict = edit.status === "owner_gate_required"
          ? name === "approve" ? "approve" : "reject" : null;
        tree = verdict ? resolveAcceptanceTreeOwnerGate(edit.tree, verdict) : edit.tree;
        events.push(`.candidate ${20 - proposed} ${name === "approve"}`);
      }
      const now = await store.loadAuthority();
      const pending = waiters.flatMap((t, i) => now.head.todos.find(x => x.todo_id === t.todo_id).resume_when ===
        "todo_done:" + target ? [`(${i + 1}, 0)`] : []);
      const world = `⟨⟨${version}, [${pending.join(", ")}]⟩, ${20 - tree.gates[0].threshold.value}⟩`;
      const key = `[${events}]`;
      assert.equal(traces.get(key) ?? world, world, key);
      traces.set(key, world);
      if (step === 2) probes.push([pending.length, (await invoke(store)).status]);
    }
  } finally {
    await rm(root, {recursive: true, force: true});
  }
}
// Each schedule ends by retiring the target, which must fail exactly while an edge is live.
assert.ok(probes.every(([pending, status]) => status === (pending ? "failed" : "applied")));
const origin = "⟨⟨0, []⟩, 10⟩";
const law = [...traces].flatMap(([events, world]) => [
  `example : qualifies ${origin} ${events} ${world} = true := by decide`,
  `example : same ${world} (${events}.foldl next ${origin}) = true := by decide`]);
const lean = body => spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open ReplanObligations.Combined", ...body, ""].join("\n"), encoding: "utf8", timeout: 120000,
});
const accepted = lean(law);
assert.equal(accepted.status, 0, accepted.stdout.slice(0, 2000) + accepted.stderr.slice(0, 2000));
// Each recorded run is replayed with one injected defect. The law alone rejects
// a lost new edge, a lost old edge, an invented edge, a lower bar and a version
// regression. A stale replay still names a discharge, so only parity with the
// model fold catches a replay that discards the old edge.
const arm = ".arm (1, 0)", more = ".arm (2, 0)";
const recover = ".recover [(0, .release (1, 0))] [(2, 0)]", weaken = ".candidate 9 false";
const both = "⟨⟨2, [(1, 0), (2, 0)]⟩, 10⟩";
const controls = [
  [origin, [arm, recover, weaken], "recovery drops the new edge", "⟨⟨2, [(1, 0)]⟩, 10⟩", false],
  [origin, [arm, more, weaken], "revision drops an unretired edge", "⟨⟨2, [(2, 0)]⟩, 10⟩", false],
  [origin, [arm, recover, weaken], "recovery invents an edge", "⟨⟨2, [(1, 0), (2, 0), (3, 0)]⟩, 10⟩", false],
  [origin, [arm, recover, weaken], "candidate lowers the bar", "⟨⟨2, [(1, 0), (2, 0)]⟩, 9⟩", false],
  [both, [weaken], "revision runs backwards", "⟨⟨1, [(1, 0), (2, 0)]⟩, 10⟩", false],
  [origin, [arm, recover, weaken], "replay discards the old edge", "⟨⟨2, [(2, 0)]⟩, 10⟩", true],
];
for (const [start, run, label, mutated, parity] of controls) {
  const key = `[${run}]`;
  if (start === origin) assert.equal(traces.get(key), both, label);
  const claim = world => `example : (qualifies ${start} ${key} ${world}${parity ?
    ` && same ${world} (${key}.foldl next ${start})` : ""}) = true := by decide`;
  assert.equal(lean([claim(both)]).status, 0, label);
  const rejected = lean([claim(mutated)]);
  assert.notEqual(rejected.status, 0, label);
  assert.match(rejected.stdout + rejected.stderr, /proved that the proposition/, label);
}
console.log(`${traces.size} combined traces matched Lean, ${probes.length} terminal probes agreed, ${controls.length} mutations rejected`);
