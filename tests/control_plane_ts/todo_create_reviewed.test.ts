import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {canonicalAuthorityObject, canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import type {AuthorityStore} from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {coordinationTodoReadModel} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {TODO_DOMAIN_READ_RECORD_SCHEMA} from "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import {executeCoordinationTodoCreate, decodeCoordinationTodoCreateReceipt,
  COORDINATION_TODO_CREATE_RECEIPT_SCHEMA} from "../../loopx/control_plane/coordination/todo_create.ts";
import {createLocalCoordinationTodo} from "../../loopx/control_plane/coordination/local_authority_runtime.ts";

test("historical creation decoding preserves the receipt and rejects mismatched identity", () => {
  const original = {schema_version: COORDINATION_TODO_CREATE_RECEIPT_SCHEMA,
    operation_id: "created-once", goal_id: "goal-a", todo_id: "todo-created",
    todo: {todo_id: "todo-created", status: "open", role: "agent"}};
  const before = structuredClone(original);
  const decoded = decodeCoordinationTodoCreateReceipt(original, "todo-created");
  assert.equal(decoded.changed, true);
  assert.deepEqual(decoded.fields.todo, original.todo);
  assert.deepEqual(original, before, "projection does not rewrite historical receipts");
  for (const malformed of [
    {...original, schema_version: "unrelated-receipt"},
    {...original, todo_id: "other"},
    {...original, todo: {...original.todo, todo_id: "other"}},
  ]) assert.throws(() => decodeCoordinationTodoCreateReceipt(malformed, "todo-created"), /identity mismatch/);
});

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: reviewed create fences concurrent commits and recovers its bound identity`, async t => {
    const root = await mkdtemp(join(tmpdir(), "loopx-reviewed-create-"));
    t.after(() => rm(root, {recursive: true, force: true}));
    const store: AuthorityStore = provider === "file" ? new FileAuthorityStore(root, "goal-a") : new SqliteAuthorityStore(root, "goal-a");
    const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
      events: [], receipts: [], next_projection: {goal_id: "goal-a", handoff_mode: "soft_claim", todos: [], leases: [],
        todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
    assert.equal(seed.status, "applied");
    if (seed.status !== "applied") throw new Error("fixture refused");
    const request = {goal_id: "goal-a", operation_id: "reviewed", actor_agent_id: "agent-a",
      registered_agents: ["agent-a"], dry_run: false, now: new Date("2026-01-01T00:00:00Z"),
      expected_provider_revision: seed.provider_revision,
      todo: {schema_version: "todo_domain_record_v0", todo_id: "todo-reviewed", role: "agent", status: "open",
        done: false, archive_state: "active", text: "Reviewed request"}};
    // Interleave a lawful mutation after the typed planner loaded its head but
    // before the actual provider transaction. The independent provider CAS wins.
    const commit = store.commitAuthority.bind(store);
    store.commitAuthority = async input => {
      const head = await store.loadAuthority();
      assert.equal(head.status, "loaded");
      if (head.status !== "loaded") throw new Error("missing head");
      assert.equal((await commit({operation_id: "independent", expected_provider_revision: head.provider_revision,
        next_projection: {...head.head, observation: "accepted independent change"}, events: [], receipts: []})).status, "applied");
      return commit(input);
    };
    const conflicted = await executeCoordinationTodoCreate(store, request);
    assert.equal(conflicted.status, "conflict");
    assert.equal(conflicted.conflict_kind, "provider_revision_mismatch");
    assert.equal((await store.readReceipt("reviewed")).status, "missing");
    store.commitAuthority = commit;
    const later = await store.loadAuthority();
    assert.equal(later.status, "loaded");
    if (later.status !== "loaded") throw new Error("missing later head");
    assert.deepEqual(later.head.todos, []);
    assert.equal((await executeCoordinationTodoCreate(store, request)).reason_code, "provider_revision_mismatch");
    const current = {...request, expected_provider_revision: later.provider_revision};
    const applied = await executeCoordinationTodoCreate(store, current);
    assert.equal(applied.status, "applied");
    assert.equal((applied.todo as Record<string, unknown>).priority, "P1");
    const accepted = await store.loadAuthority();
    assert.equal(accepted.status, "loaded");
    if (accepted.status !== "loaded") throw new Error("missing accepted head");
    assert.equal((await commit({operation_id: "later-write", expected_provider_revision: accepted.provider_revision,
      next_projection: {...accepted.head, observation: "new data after acceptance"}, events: [], receipts: []})).status, "applied");
    const beforeReplay = await store.loadAuthority();
    assert.equal((await executeCoordinationTodoCreate(store, current)).status, "replayed");
    assert.deepEqual(await store.loadAuthority(), beforeReplay);
    assert.equal((await executeCoordinationTodoCreate(store, request)).reason_code, "coordination_operation_identity_mismatch");
    const {expected_provider_revision: omitted, ...unreviewed} = current;
    void omitted;
    assert.equal((await executeCoordinationTodoCreate(store, unreviewed)).reason_code, "coordination_operation_identity_mismatch");
  });
}

test("reviewed revision cannot be silently downgraded to an older create wire", async () => {
  for (const schema_version of ["loopx_local_coordination_todo_create_request_v0", "loopx_local_coordination_todo_create_request_v1"]) {
    const result = await createLocalCoordinationTodo({schema_version,
      expected_provider_revision: "reviewed", registry_source: {path: "unused", sha256: "a".repeat(64)}},
      {createStore: () => {throw new Error("must not access a provider");}});
    assert.equal(result.status, "failed");
    assert.match(String(result.reason), /requires Todo create request v2/);
  }
});

test("reviewed create wire requires a revision before accessing a provider", async () => {
  for (const expected_provider_revision of [undefined, null, "", 1]) {
    const result = await createLocalCoordinationTodo({
      schema_version: "loopx_local_coordination_todo_create_request_v2",
      expected_provider_revision, registry_source: {path: join(tmpdir(), "loopx-unused-registry.json"), sha256: "a".repeat(64)}},
      {createStore: () => {throw new Error("must not access a provider");}});
    assert.equal(result.status, "failed");
    assert.match(String(result.reason), /expected provider revision/);
  }
});

test("source-bound create requires v3 and a valid registry digest before accessing a provider", async () => {
  let opened = false;
  const dependency = {createStore: () => {
    opened = true;
    throw new Error("must not access a provider");
  }};
  const v2 = await createLocalCoordinationTodo({
    schema_version: "loopx_local_coordination_todo_create_request_v2",
    expected_provider_revision: "reviewed", expected_registry_sha256: "a".repeat(64),
  }, dependency);
  assert.equal(v2.status, "failed");
  assert.match(String(v2.reason), /expected_registry_sha256 requires Todo create request v3/);
  for (const expected_registry_sha256 of [undefined, null, "short", 1]) {
    const v3 = await createLocalCoordinationTodo({
      schema_version: "loopx_local_coordination_todo_create_request_v3",
      expected_provider_revision: "reviewed", expected_registry_sha256,
    }, dependency);
    assert.equal(v3.status, "failed");
    assert.match(String(v3.reason), /expected_registry_sha256 must be a SHA-256 digest/);
  }
  assert.equal(opened, false);
});

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Store.name}: create acknowledgement and replay preserve the admitted validator`, async t => {
    const root = await mkdtemp(join(tmpdir(), "create-validator-"));
    const reopen = (goal: string) => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
      return new Store(root, goal);
    };
    t.after(async () => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
      await rm(root, {recursive: true, force: true});
    });
    const binding = {completion_validation_required: true,
      completion_validation_sha256: "a".repeat(64), completion_validation_revision: 0};
    const examples: string[] = [];
    for (let mask = 0; mask < 8; mask++) {
      const goal = `goal-${mask}`;
      const store: AuthorityStore = reopen(goal);
      const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goal, []), events: [], receipts: []});
      assert.equal(seed.status, "applied");
      const todo = {schema_version: "todo_domain_record_v0", todo_id: "todo-create", role: "agent",
        status: "open", done: false, archive_state: "active", text: "Verify output", ...binding};
      const input = {goal_id: goal, operation_id: "create", actor_agent_id: "agent-a",
        registered_agents: ["agent-a"], expected_provider_revision: seed.provider_revision,
        now: new Date("2026-01-01T00:00:00Z"), dry_run: false, todo};
      const observed = {
        completion_validation_required: !(mask & 1),
        completion_validation_sha256: mask & 2 ? "b".repeat(64) : binding.completion_validation_sha256,
        completion_validation_revision: mask & 4 ? 1 : 0,
      };
      // Persist a contradictory acknowledgement with the original request hash.
      // Leave the provider's business projection and both read paths untouched.
      const commit = store.commitAuthority.bind(store);
      store.commitAuthority = async tx => {
        if (mask === 0) return commit(tx);
        assert.equal(tx.receipts.length, 1);
        const [receipt] = tx.receipts;
        const created = canonicalAuthorityObject(receipt.todo, "created Todo");
        return commit({...tx, receipts: [{...receipt, todo: {...created, ...observed}}]});
      };
      const first = await executeCoordinationTodoCreate(store, input);
      const read = async () => ({
        head: await reopen(goal).loadAuthority(),
        journal: await reopen(goal).scanCommitted(null, 3),
        receipt: await reopen(goal).readReceipt(input.operation_id),
      });
      const before = await read();
      const {head, journal, receipt} = before;
      assert.equal(head.status, "loaded");
      assert.equal(journal.status, "page");
      assert.equal(receipt.status, "found");
      assert.equal(journal.has_more, false);
      assert.deepEqual(journal.transactions.map(row => row.operation_id), ["seed", "create"]);
      assert.deepEqual(journal.transactions[1].projection, head.head);
      assert.ok(Array.isArray(head.head.todos));
      assert.equal(head.head.todos.length, 1);
      assert.partialDeepStrictEqual(head.head.todos[0], {todo_id: todo.todo_id, role: "agent",
        text: "[P1] Verify output", status: "open", done: false, ...binding});
      assert.deepEqual(receipt, {status: "found", cursor: head.cursor, provider_revision: head.provider_revision,
        receipts: journal.transactions[1].receipts});
      assert.equal(receipt.receipts.length, 1);
      assert.partialDeepStrictEqual(receipt.receipts[0], {goal_id: goal, operation_id: "create",
        request_sha256: canonicalAuthoritySha256({goal_id: goal, todo, actor_agent_id: input.actor_agent_id,
          dry_run: false, expected_provider_revision: seed.provider_revision}),
        todo_id: todo.todo_id, todo: {...canonicalAuthorityObject(head.head.todos[0], "stored Todo"), ...observed}});
      const retry = await executeCoordinationTodoCreate(reopen(goal), input);
      assert.deepEqual(await read(), before);
      const stored = canonicalAuthorityObject(receipt.receipts[0].todo, "receipt Todo");
      const matches = [stored.completion_validation_required === binding.completion_validation_required,
        stored.completion_validation_sha256 === binding.completion_validation_sha256,
        stored.completion_validation_revision === binding.completion_validation_revision];
      examples.push(`example : acknowledge false ${matches.join(" ")} = .${first.status} := rfl`,
        `example : acknowledge true ${matches.join(" ")} = .${retry.status} := rfl`);
      if (mask === 0) {
        assert.equal(first.status, "applied");
        assert.equal(retry.status, "replayed");
        assert.equal(retry.changed, false);
        assert.deepEqual(retry.original_receipt, receipt.receipts[0]);
      } else {
        for (const result of [first, retry]) {
          assert.equal(result.status, "failed", `validator mismatch mask ${mask}`);
          assert.equal(result.reason_code, "invalid_coordination_command_receipt");
        }
      }
    }

    await t.test("Lean agrees with all 16 observed decisions", t => {
      assert.equal(examples.length, 16);
      const model = readFileSync(new URL("../models/todo_create/CreateValidation.lean", import.meta.url), "utf8");
      const check = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
        input: [model, "open CreateValidation", ...examples, ""].join("\n"), encoding: "utf8",
      });
      if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean unavailable");
      assert.ifError(check.error);
      assert.equal(check.status, 0, check.stdout + check.stderr);
      assert.doesNotMatch(check.stdout, /depends on axioms/);
    });
  });
}
