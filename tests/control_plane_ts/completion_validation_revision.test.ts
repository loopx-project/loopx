import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {AuthorityStoreProtocolError, canonicalAuthoritySha256}
  from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {executeCoordinationTodoUpdate as update} from "../../loopx/control_plane/coordination/todo_update.ts";
import {COMPLETION_VALIDATION_REVISION_RECEIPT_SCHEMA, COMPLETION_VALIDATION_REVISION_SCHEMA,
  planCompletionValidationRevision} from "../../loopx/control_plane/todos/completion_validation_revision.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

const declaration = {validation_command: null, validation_command_argv: ["check"],
  validation_label: "check", validation_timeout_seconds: 5};
const a = canonicalAuthoritySha256(declaration);
const alternate = {...declaration, validation_timeout_seconds: 6};
const b = canonicalAuthoritySha256(alternate);
const goal_id = "validator-history", todo_id = "todo_work", actor_agent_id = "agent-a";
const revised_at = "2026-12-30T00:00:00Z";

function edge(revision: number, operation_id: string, previous_declaration_sha256: string, declaration_sha256: string) {
  return {schema_version: COMPLETION_VALIDATION_REVISION_RECEIPT_SCHEMA, revision,
    operation_id, previous_declaration_sha256, declaration_sha256, actor_agent_id, revised_at};
}

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const valid of [false, true]) {
    test(`${Store.name}: ${valid ? "allow A → B → A" : "reject B → B → A"} across reopen and retry`, async t => {
      const root = await mkdtemp(join(tmpdir(), "validator-history-"));
      const close = () => { if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles(); };
      t.after(async () => { close(); await rm(root, {recursive: true, force: true}); });
      const reopen = () => { close(); return new Store(root, goal_id); };
      const history = [edge(1, "prior", valid ? a : b, b)];
      const todo = {todo_id, role: "agent", claimed_by: actor_agent_id, status: "open", done: false,
        text: "Check work", archive_state: "active", completion_validation_required: true,
        completion_validation_sha256: b, completion_validation_revision: 1,
        completion_validation_revision_history: history};
      const projection = authorityProjectionFixture(goal_id, [todo]);
      const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: projection, events: [], receipts: []});
      assert.equal(seed.status, "applied");
      const operation_id = "replace";
      const input = {goal_id, todo_id, actor_agent_id, registered_agents: [actor_agent_id],
        expected_role: "agent", expected_provider_revision: seed.provider_revision, operation_id,
        now: new Date(revised_at), dry_run: false, patch: {}, clear_fields: [],
        completion_validation_revision: {schema_version: COMPLETION_VALIDATION_REVISION_SCHEMA,
          expected_declaration_sha256: b, declaration}} as const;
      const observe = async () => {
        const head = await reopen().loadAuthority();
        const page = await reopen().scanCommitted(null, 4);
        assert.equal(head.status, "loaded");
        assert.equal(page.status, "page");
        return {head, rows: page.transactions, receipt: await reopen().readReceipt(operation_id)};
      };
      const before = await observe();
      assert.deepEqual(before.head.head, projection);
      assert.deepEqual(before.rows.map(row => row.operation_id), ["seed"]);
      assert.deepEqual(before.receipt, {status: "missing"});
      const result = await update(reopen(), input);
      const after = await observe();
      const retry = await update(reopen(), input);
      assert.deepEqual(await observe(), after);
      if (!valid) {
        assert.equal(result.status, "failed");
        assert.equal(result.reason_code, "invalid_completion_validation_revision");
        assert.equal(retry.status, "failed");
        assert.equal(retry.reason_code, result.reason_code);
        assert.deepEqual(after, before);
        return;
      }
      assert.equal(result.status, "applied");
      assert.equal(result.changed, true);
      assert.equal(retry.status, "replayed");
      assert.equal(retry.changed, false);
      assert.deepEqual(after.rows.map(row => row.operation_id), ["seed", operation_id]);
      assert.deepEqual(after.rows[0], before.rows[0]);
      assert.deepEqual(after.rows[1]!.projection, after.head.head);
      const revision = edge(2, operation_id, b, a);
      const [work] = after.head.head.todos as JsonObject[];
      assert.equal(work!.todo_id, todo_id);
      assert.equal(work!.claimed_by, actor_agent_id);
      assert.equal(work!.status, "open");
      assert.equal(work!.text, todo.text);
      assert.equal(work!.completion_validation_revision, 2);
      assert.equal(work!.completion_validation_sha256, a);
      assert.deepEqual(work!.completion_validation_revision_history, [...history, revision]);
      assert.deepEqual(after.receipt, {status: "found", cursor: after.head.cursor,
        provider_revision: after.head.provider_revision, receipts: after.rows[1]!.receipts});
      assert.equal(after.receipt.status, "found");
      assert.equal(after.receipt.receipts.length, 1);
      const [receipt] = after.receipt.receipts;
      assert.equal(receipt!.operation_id, operation_id);
      assert.equal(receipt!.goal_id, goal_id);
      assert.equal(receipt!.todo_id, todo_id);
      assert.equal(receipt!.changed, true);
      assert.deepEqual(receipt!.completion_validation_revision, revision);
      assert.deepEqual(retry.original_receipt, receipt);
    });
  }
}

test("Lean agrees with the planner on every two-revision history and replacement over A and B", async t => {
  const model = new URL("../models/validation_revision/ValidationRevision.lean", import.meta.url);
  const examples: string[] = [];
  const digests = [a, b];
  for (const start of digests) for (const middle of digests)
  for (const current of digests) for (const next of digests) {
    const todo = {status: "open", done: false, archive_state: "active", completion_validation_required: true,
      completion_validation_sha256: current, completion_validation_revision: 2,
      completion_validation_revision_history: [edge(1, "one", start, middle), edge(2, "two", middle, current)]};
    let allowed = true;
    try {
      planCompletionValidationRevision({todo, operation_id: "three", actor_agent_id, revised_at,
        revision: {schema_version: COMPLETION_VALIDATION_REVISION_SCHEMA,
          expected_declaration_sha256: current, declaration: next === a ? declaration : alternate}});
    } catch (error) {
      if (!(error instanceof AuthorityStoreProtocolError)) throw error;
      allowed = false;
    }
    const ids = [middle, current, next].map(digest => digests.indexOf(digest));
    examples.push(`example : ValidationRevision.changes ${digests.indexOf(start)} [${ids}] = ${allowed} := rfl`);
  }
  assert.equal(examples.length, 16);
  const check = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"], {
    input: [await readFile(model, "utf8"), ...examples, ""].join("\n"), encoding: "utf8",
  });
  if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean unavailable");
  assert.ifError(check.error);
  assert.equal(check.status, 0, check.stdout + check.stderr);
});
