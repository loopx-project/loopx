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
