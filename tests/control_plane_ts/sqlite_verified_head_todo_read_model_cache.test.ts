import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { readAuthoritySnapshot } from "../../loopx/control_plane/coordination/authority_store.ts";
import { AuthorityStoreProtocolError } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {
  CoordinationProjectionRead,
  coordinationTodoReadModel,
} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {
  evictVerifiedSqliteHead,
  getVerifiedSqliteTodoReadModel,
} from "../../loopx/control_plane/coordination/sqlite_authority_head_cache.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { TODO_DOMAIN_READ_RECORD_SCHEMA } from "../../loopx/control_plane/coordination/coordination_state_contract.ts";

function makeTodoRecord(todoId: string, title: string) {
  return {
    schema_version: "todo_item_v0",
    todo_id: todoId,
    role: "agent",
    status: "open",
    done: false,
    archive_state: "active",
    source_section: "Agent Todo",
    priority: "P1",
    title,
    text: `[P1] ${title}`,
    task_class: "advancement_task",
    claimed_by: "worker-1",
  };
}

test("verified SQLite head caches todo_read_model for trusted fresh snapshots and fails closed on tampering or eviction", async () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-sqlite-rm-cache-"));
  const goalId = "goal-cache-test";
  const store = new SqliteAuthorityStore(dir, goalId);
  const dbPath = store.path;
  try {
    const todoA = makeTodoRecord("todo_a", "Initial task");
    const projection1 = {
      goal_id: goalId,
      todos: [todoA],
      leases: [],
      todo_read_model: coordinationTodoReadModel([todoA], TODO_DOMAIN_READ_RECORD_SCHEMA),
    };
    const commit1 = await store.commitAuthority({
      operation_id: "op-seed-1",
      expected_provider_revision: null,
      next_projection: projection1,
      events: [],
      receipts: [],
    });
    assert.equal(commit1.status, "applied");

    const snap1 = await readAuthoritySnapshot(store);
    assert.equal(snap1.authority.status, "loaded");
    assert.equal(getVerifiedSqliteTodoReadModel(snap1.authority.head, goalId), undefined);

    const read1 = new CoordinationProjectionRead(snap1.authority.head, goalId, true);
    const rm1 = read1.validateTodoReadModel();
    assert.equal(rm1.todo_count, 1);
    assert.ok(getVerifiedSqliteTodoReadModel(snap1.authority.head, goalId) !== undefined);

    const snap2 = await readAuthoritySnapshot(store);
    assert.equal(snap2.authority.status, "loaded");
    assert.ok(getVerifiedSqliteTodoReadModel(snap2.authority.head, goalId) !== undefined);

    const read2 = new CoordinationProjectionRead(snap2.authority.head, goalId, true);
    const rm2 = read2.validateTodoReadModel();
    assert.deepEqual(rm2, rm1);
    assert.notEqual(rm2, getVerifiedSqliteTodoReadModel(snap2.authority.head, goalId));
    assert.deepEqual(read2.todoIndex.todo_ids, ["todo_a"]);
    assert.equal(read2.todoIndex.todos.get("todo_a")?.title, "Initial task");

    const snapTamper = await readAuthoritySnapshot(store);
    assert.equal(snapTamper.authority.status, "loaded");
    (snapTamper.authority.head.todos as Record<string, unknown>[])[0]!.title = "Tampered title";
    assert.throws(
      () => new CoordinationProjectionRead(snapTamper.authority.head, goalId).validateTodoReadModel(),
      AuthorityStoreProtocolError,
    );

    evictVerifiedSqliteHead(dbPath);
    assert.equal(getVerifiedSqliteTodoReadModel(snap2.authority.head, goalId), undefined);

    const snap3 = await readAuthoritySnapshot(store);
    assert.equal(snap3.authority.status, "loaded");
    const read3 = new CoordinationProjectionRead(snap3.authority.head, goalId, true);
    assert.equal(read3.validateTodoReadModel().todo_count, 1);
    assert.ok(getVerifiedSqliteTodoReadModel(snap3.authority.head, goalId) !== undefined);

    const todoB = makeTodoRecord("todo_b", "Second task");
    const projection2 = {
      goal_id: goalId,
      todos: [todoA, todoB],
      leases: [],
      todo_read_model: coordinationTodoReadModel([todoA, todoB], TODO_DOMAIN_READ_RECORD_SCHEMA),
    };
    const commit2 = await store.commitAuthority({
      operation_id: "op-seed-2",
      expected_provider_revision: commit1.provider_revision,
      next_projection: projection2,
      events: [],
      receipts: [],
    });
    assert.equal(commit2.status, "applied");

    const snap4 = await readAuthoritySnapshot(store);
    assert.equal(snap4.authority.status, "loaded");
    assert.equal(getVerifiedSqliteTodoReadModel(snap4.authority.head, goalId), undefined);
    const read4 = new CoordinationProjectionRead(snap4.authority.head, goalId, true);
    assert.equal(read4.validateTodoReadModel().todo_count, 2);
    assert.deepEqual(read4.todoIndex.todo_ids, ["todo_a", "todo_b"]);
  } finally {
    evictVerifiedSqliteHead(dbPath);
    rmSync(dir, { recursive: true, force: true });
  }
});
