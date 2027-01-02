import assert from "node:assert/strict";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {execFileSync} from "node:child_process";
import {executeTodoContinuation as handoff} from "../../loopx/control_plane/coordination/todo_continuation.ts";
import {executeCanonicalTaskLeaseLifecycle as lease} from "../../loopx/control_plane/coordination/task_lease_lifecycle.ts";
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

  test(`${Store.name}: a new dependency invalidates adoption without losing its receipt`, async t => {
    const root = await mkdtemp(join(tmpdir(), "replan-adopt-"));
    t.after(() => rm(root, {recursive: true, force: true}));
    const store = new Store(root, goal);
    const reopen = () => new Store(root, goal);
    const now = new Date();
    const agents = ["agent-a", "agent-b"];
    const todos = [target, child].map(todo_id => ({
      todo_id, role: "agent", status: "open", done: false, text: todo_id, archive_state: "active",
      task_class: "advancement_task", claimed_by: agents[0],
    }));
    const leases = todos.map(({todo_id}) => ({
      schema_version: "task_lease_v0", goal_id: goal, todo_id, owner: agents[0],
      idempotency_key: todo_id, version: 1, lease_epoch: 1, status: "active", write_scopes: [],
      acquired_at: now.toISOString(), updated_at: now.toISOString(),
      expires_at: new Date(now.getTime() + 3600_000).toISOString(),
    }));
    const projection = authorityProjectionFixture(goal, todos, leases, "native", {handoff_mode: "hard_lease"});
    const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
      next_projection: projection, events: [], receipts: []});
    assert.equal(seed.status, "applied");
    const base = {goal_id: goal, todo_id: target, registered_agents: agents, workspace: root};
    const prepared = await handoff(store, {...base, action: "prepare", operation_id: "prepare",
      agent_id: agents[0], session_id: "source", expected_provider_revision: seed.provider_revision,
      lease_proof: {idempotency_key: target, expected_version: 1},
      context: {work_summary: "Review the prerequisite", next_steps: ["Check evidence"]}});
    assert.equal(prepared.ok, true, JSON.stringify(prepared));
    const moved = await lease(store, {operation: "transfer", goal_id: goal, todo_id: target, owner: agents[0],
      idempotency_key: target, expected_version: 1, new_owner: agents[1], new_idempotency_key: "receiver",
      ttl_seconds: 2700, transfer_claim: true, registered_agents: agents, now: new Date()});
    assert.equal(moved.status, "applied", JSON.stringify(moved));

    async function read() {
      const state = await reopen().loadAuthority();
      assert.equal(state.status, "loaded");
      return state;
    }
    const first = await read();
    const revisions = [first.provider_revision];
    const checks: string[] = [];
    const saved = new Map<string, {intent: string; receipt: unknown}>();
    // Only commit ordinals and synthetic actor/session labels enter Lean.
    async function adopt(expected: "commit" | "retry" | "deny", {
      key = "adopt", receiver = 1, session = 1, review = 0,
    } = {}) {
      const before = await read();
      const rev = revisions.indexOf(before.provider_revision);
      assert.equal(rev, revisions.length - 1);
      const intent = `⟨${review}, ${receiver}, ${session}⟩`;
      const prior = saved.get(key);
      const reply = await handoff(store, {...base, action: "adopt", operation_id: key,
        agent_id: agents[receiver], session_id: ["source", "new", "other"][session],
        lease_proof: {idempotency_key: "receiver", expected_version: 2},
        expected_provider_revision: revisions[review]});
      assert.equal(reply.ok, expected !== "deny", JSON.stringify(reply));
      assert.equal(reply.current_authority_verified === true, expected !== "deny");

      // Adoption seals a receipt. It may not change a Todo, lease or pending dependency.
      const after = await read();
      assert.deepEqual(after.head, before.head);
      if (expected === "commit") revisions.push(after.provider_revision);
      const next = revisions.indexOf(after.provider_revision);
      assert.equal(next, revisions.length - 1);
      const history = await reopen().scanCommitted(null, 16);
      assert.equal(history.status, "page");
      assert.equal(history.has_more, false);
      const rows = history.transactions.filter(row => row.operation_id === key);
      const receipt = await reopen().readReceipt(key);
      if (expected === "commit") {
        assert.equal(receipt.status, "found");
        assert.equal(receipt.provider_revision, after.provider_revision);
        assert.equal(receipt.receipts.length, 1);
        const [entry] = receipt.receipts;
        assert.equal(entry.operation_id, key);
        assert.equal(entry.goal_id, goal);
        const result = entry.result as JsonObject;
        assert.equal(result.agent_id, agents[receiver]);
        assert.equal(result.todo_id, target);
        assert.equal(result.adopted, true);
        saved.set(key, {intent, receipt});
      }
      assert.deepEqual(receipt, saved.get(key)?.receipt ?? {status: "missing"});
      assert.equal(rows.length, Number(saved.has(key)));
      if (receipt.status === "found") {
        assert.equal(rows[0].provider_revision, receipt.provider_revision);
        assert.deepEqual(rows[0].receipts, receipt.receipts);
      }
      const sealed = prior ? `(some ${prior.intent})` : "none";
      checks.push(`example : audit ${rev} ${sealed} ${intent} = ` +
        `(${reply.ok}, ${next}, ${rows.length}) := by decide`);
    }
    await adopt("deny", {receiver: 0});
    await adopt("deny", {session: 0});
    await adopt("commit");
    await adopt("retry");
    await adopt("deny", {session: 2});
    const wait = await edit(reopen(), {...actor, registered_agents: agents, now: new Date(), todo_id: child,
      operation_id: "wait", patch: {}, clear_fields: [], expected_provider_revision: revisions[1],
      lease_idempotency_key: child, lease_expected_version: 1,
      planning_intent: {status: "deferred", resume_when: "todo_done:" + target, reason: "Wait for review."}});
    assert.equal(wait.status, "applied", JSON.stringify(wait));
    const revised = await read();
    revisions.push(revised.provider_revision);
    const pending = (revised.head.todos as JsonObject[]).find(todo => todo.todo_id === child);
    assert.equal(pending?.resume_when, "todo_done:" + target);
    await adopt("deny"); // A historical receipt no longer grants current authority.
    await adopt("deny", {key: "fresh"}); // Changing the key cannot refresh stale review.
    await adopt("commit", {key: "fresh", review: 2});
    await adopt("deny");
    await adopt("retry", {key: "fresh", review: 2});

    if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
      const model = await readFile(new URL("../../regression/HandoffParity.lean", import.meta.url), "utf8");
      execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
        input: [model, "open HandoffParity", ...checks].join("\n"), timeout: 60000,
      });
    }
  });
}
