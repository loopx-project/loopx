import assert from "node:assert/strict";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {executeCoordinationTodoUpdate as edit} from "../../loopx/control_plane/coordination/todo_update.ts";
import {executeCoordinationTodoTerminalLifecycle as terminal,
  type CoordinationTodoTerminalLifecycleInput} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

const goal = "reviewed-wait";
const target = "todo_prerequisite";
const child = "todo_waiting";
const other = "todo_other";
const actor = {goal_id: goal, registered_agents: ["agent-a"], actor_agent_id: "agent-a",
  expected_role: "agent", dry_run: false, now: new Date("2026-07-01T00:00:00Z")};
const retire: CoordinationTodoTerminalLifecycleInput = {
  ...actor, expected_role: "agent", todo_id: target, command: "supersede",
  lifecycle_grants: [], authority_reason: null, decision_outcome: null,
  operation_identity: {kind: "explicit", operation_id: "replace"},
  lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: false,
  requested_no_followup: false, requested_completion_turn_key: null, requested_completion_identity_source: null,
  linked_successor_todo_ids: [other], successor_intents: [], note: null, evidence: null,
  reason: "Reassign existing work.", clear_claim: false,
  validation_declaration: null, validation_receipt: null, completion_policy_request: null,
};

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const first of ["replace", "wait"]) {
    test(`${Store.name}: ${first} wins the same-revision replan`, async t => {
      const root = await mkdtemp(join(tmpdir(), "replan-cas-"));
      t.after(() => rm(root, {recursive: true, force: true}));
      const store = new Store(root, goal);
      const peer = new Store(root, goal);
      const todos = [target, child, other].map(todo_id => ({
        todo_id, role: "agent", status: "open", done: false, text: todo_id, archive_state: "active",
        task_class: "advancement_task", claimed_by: "agent-a",
      }));
      assert.equal((await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goal, todos), events: [], receipts: []})).status, "applied");
      async function head() {
        const loaded = await peer.loadAuthority();
        assert.equal(loaded.status, "loaded");
        return loaded;
      }
      const before = await head();
      function waitAt(expected_provider_revision: string, operation_id: string) {
        return {...actor, todo_id: child, operation_id, patch: {}, clear_fields: [], expected_provider_revision,
          planning_intent: {status: "deferred", resume_when: "todo_done:" + target, reason: "Require completed work."}};
      }
      const wait = waitAt(before.provider_revision, "wait");
      const racing = new Proxy(store, {get(source, key) {
        if (key === "commitAuthority") return async (...args: Parameters<typeof store.commitAuthority>) => {
          assert.equal(args[0].expected_provider_revision, before.provider_revision);
          const winner = first === "replace" ? await terminal(peer, retire) : await edit(peer, wait);
          assert.equal(winner.status, "applied", JSON.stringify(winner));
          return source.commitAuthority(args[0]);
        };
        const member = Reflect.get(source, key);
        return typeof member === "function" ? member.bind(source) : member;
      }});
      const stale = first === "replace" ? await edit(racing, wait) : await terminal(racing, retire);
      assert.equal(stale.status, "conflict", JSON.stringify(stale));
      assert.equal((await store.readReceipt(first === "replace" ? "wait" : "replace")).status, "missing");
      const current = await head();
      if (first === "replace") {
        const retry = await edit(store, waitAt(current.provider_revision, "wait-again"));
        assert.equal(retry.status, "failed", JSON.stringify(retry));
        assert.match(String(retry.reason), /todo_done dependency is already complete/);
        assert.equal((await terminal(peer, retire)).status, "replayed");
      } else {
        const retry = await terminal(store, retire);
        assert.equal(retry.reason_code, "todo_dependency_pending", JSON.stringify(retry));
      }
      assert.deepEqual(await head(), current);
      if (first === "wait") {
        // Wait → release → same wait. Neither replaying the first release nor
        // resubmitting its old revision under a fresh key may retire the new edge.
        const release = {...actor, todo_id: child, operation_id: "release", patch: {}, clear_fields: [],
          expected_provider_revision: current.provider_revision,
          planning_intent: {status: "open", clear_resume_when: true, reason: "Reviewed previous requirement."}};
        const cleared = await edit(store, release);
        assert.equal(cleared.status, "applied", JSON.stringify(cleared));
        const revised = waitAt((await head()).provider_revision, "rearm");
        const rearmed = await edit(peer, revised);
        assert.equal(rearmed.status, "applied", JSON.stringify(rearmed));
        const latest = await head();
        const row = (latest.head.todos as JsonObject[]).find(todo => todo.todo_id === child);
        assert.equal(row?.resume_when, wait.planning_intent.resume_when);
        assert.notEqual(current.provider_revision, latest.provider_revision);
        assert.equal((await edit(peer, release)).status, "replayed");
        assert.equal((await edit(store, {...release, operation_id: "late-release"})).reason_code,
          "provider_revision_mismatch");
        assert.equal((await terminal(peer, retire)).reason_code, "todo_dependency_pending");
        assert.deepEqual(await head(), latest);
      }
    });
  }
}
