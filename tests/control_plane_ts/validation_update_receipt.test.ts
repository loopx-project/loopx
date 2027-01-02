import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {canonicalAuthoritySha256 as digest} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {executeCoordinationTodoUpdate as update, type CoordinationTodoUpdateInput}
  from "../../loopx/control_plane/coordination/todo_update.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

// Project the synthetic operation, actor and declaration identities verbatim.
function leanEdit(row: JsonObject) {
  const prior = row.previous_declaration_sha256;
  const previous = prior === null ? "none" : "some " + JSON.stringify(prior);
  return `⟨${JSON.stringify(row.operation_id)}, ${JSON.stringify(row.actor_agent_id)}, ${previous}, ${JSON.stringify(row.declaration_sha256)}⟩`;
}

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Store.name} binds historical validator updates to the admitted edit`, async t => {
    const root = await mkdtemp(join(tmpdir(), "validator-edit-"));
    const goal_id = "goal-validator", todo_id = "todo_target";
    const reopen = () => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
      return new Store(root, goal_id);
    };
    t.after(async () => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
      await rm(root, {recursive: true, force: true});
    });
    const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
      next_projection: authorityProjectionFixture(goal_id, [{todo_id, role: "agent", claimed_by: "agent-a",
        status: "open", done: false, archive_state: "active", text: "Check the result"}]),
      receipts: [], events: []});
    assert.equal(seed.status, "applied");
    const initial = {validation_command: null, validation_command_argv: ["check"],
      validation_label: "Verify", validation_timeout_seconds: 5};
    const replacement = {...initial, validation_timeout_seconds: 6};
    const bind: CoordinationTodoUpdateInput = {goal_id, todo_id, actor_agent_id: "agent-a",
      registered_agents: ["agent-a"], operation_id: "bind", expected_role: "agent",
      expected_provider_revision: seed.provider_revision, patch: {}, clear_fields: [],
      dry_run: false, now: new Date("2026-09-27T00:00:00Z"),
      completion_validation_revision: {schema_version: "loopx_todo_completion_validation_revision_v1",
        expected_declaration_sha256: null, declaration: initial}};
    const examples: string[] = [];
    const history: JsonObject[] = [];
    for (const [index, declaration] of [initial, replacement].entries()) {
      const before = await reopen().loadAuthority();
      assert.equal(before.status, "loaded");
      const edit: CoordinationTodoUpdateInput = index === 0 ? bind : {...bind, operation_id: "replace",
        expected_provider_revision: before.provider_revision,
        completion_validation_revision: {schema_version: "loopx_todo_completion_validation_revision_v0",
          expected_declaration_sha256: digest(initial), declaration}};
      const expected = {operation_id: edit.operation_id, actor_agent_id: "agent-a", revision: index + 1,
        previous_declaration_sha256: index === 0 ? null : digest(initial), declaration_sha256: digest(declaration),
        schema_version: "loopx_todo_completion_validation_revision_receipt_v" + (index === 0 ? 1 : 0),
        revised_at: "2026-09-27T00:00:00Z", ...(index === 0 ? {previous_validation_authority: {}} : {})};
      const preview = await update(reopen(), {...edit, dry_run: true});
      assert.equal(preview.status, "planned");
      assert.deepEqual(preview.completion_validation_revision, expected);
      assert.deepEqual(await reopen().loadAuthority(), before);
      assert.equal((await reopen().readReceipt(edit.operation_id)).status, "missing");
      assert.equal((await update(reopen(), edit)).status, "applied");
      const after = await reopen().loadAuthority();
      assert.equal(after.status, "loaded");
      history.push(expected);
      assert.partialDeepStrictEqual(after.head.todos, [{todo_id, status: "open",
        completion_validation_sha256: digest(declaration), completion_validation_revision: index + 1,
        completion_validation_revision_history: history}]);
      const stored = await reopen().readReceipt(edit.operation_id);
      assert.equal(stored.status, "found");
      assert.equal(stored.receipts.length, 1);
      assert.equal(stored.cursor, after.cursor);
      assert.equal(stored.provider_revision, after.provider_revision);
      const original = stored.receipts[0]!;
      assert.partialDeepStrictEqual(original, {goal_id, todo_id, operation_id: edit.operation_id, changed: true});
      assert.deepEqual(original.completion_validation_revision, expected);
      // The Lean edit assumes a decoded row. A first binding must also prove
      // absence, including the explicit defaults retained by older Todos.
      if (index === 0) {
        const defaults = {completion_validation_required: false, completion_validation_revision: 0,
          completion_validation_revision_history: []};
        for (const prior of [defaults, {...defaults, completion_validation_required: true}]) {
          const reader = reopen();
          reader.readReceipt = async () => ({...stored, receipts: [{...original,
            completion_validation_revision: {...expected, previous_validation_authority: prior}}]});
          const result = await update(reader, edit);
          assert.equal(result.status, prior.completion_validation_required ? "failed" : "replayed");
          if (prior.completion_validation_required) assert.equal(result.reason_code, "invalid_coordination_command_receipt");
          assert.equal(result.changed, false);
        }
      }
      // Keep the real operation and request hash, perturb just the independent read.
      const changes: JsonObject[] = [
        {declaration_sha256: digest({...declaration, validation_timeout_seconds: 7})},
        {previous_declaration_sha256: index === 0 ? digest(replacement) : null},
        {operation_id: "other"}, {actor_agent_id: "agent-b"},
        {schema_version: "loopx_todo_completion_validation_revision_receipt_v" + index},
        {revision: index === 0 ? 2 : 0},
      ];
      const faults: JsonObject[] = changes.map(patch => ({...original,
        completion_validation_revision: {...expected, ...patch}}));
      faults.push({...original, changed: false}, {...original, completion_validation_revision: null});
      for (const receipt of [original, ...faults]) {
        const reader = reopen();
        if (receipt !== original) reader.readReceipt = async () => ({...stored, receipts: [receipt]});
        const result = await update(reader, edit);
        const row = receipt.completion_validation_revision as JsonObject | null;
        const observed = row ? `(some ${leanEdit(row)})` : "none";
        const first = row?.schema_version === "loopx_todo_completion_validation_revision_receipt_v1";
        examples.push(`example : acknowledges ${leanEdit(expected)} ${observed} ${receipt.changed} ${row?.revision ?? 0} ${first} = ${result.status === "replayed"} := by decide`);
        if (receipt === original) {
          assert.equal(result.status, "replayed");
          assert.deepEqual(result.original_receipt, original);
        } else {
          assert.equal(result.status, "failed", JSON.stringify({row, status: result.status}));
          assert.equal(result.reason_code, "invalid_coordination_command_receipt");
        }
        assert.equal(result.changed, false);
      }
      assert.deepEqual(await reopen().loadAuthority(), after);
      assert.deepEqual(await reopen().readReceipt(edit.operation_id), stored);
    }
    const latest = await reopen().loadAuthority();
    assert.equal((await update(reopen(), bind)).status, "replayed");
    assert.deepEqual(await reopen().loadAuthority(), latest);
    const page = await reopen().scanCommitted(null, 4);
    assert.equal(page.status, "page");
    assert.deepEqual(page.transactions.map(row => [row.operation_id, row.receipts.length]),
      [["seed", 0], ["bind", 1], ["replace", 1]]);
    // A malformed acknowledgement after commit cannot certify absence.
    // Persist a conflicting receipt through the provider's normal atomic write.
    const writer = reopen();
    const commit = writer.commitAuthority.bind(writer);
    writer.commitAuthority = async change => {
      const receipt = change.receipts[0]!;
      const row = receipt.completion_validation_revision as JsonObject;
      return commit({...change, receipts: [{...receipt, completion_validation_revision: {
        ...row, declaration_sha256: digest(initial),
      }}]});
    };
    assert.equal(latest.status, "loaded");
    const third = {...initial, validation_timeout_seconds: 8};
    const fault: CoordinationTodoUpdateInput = {...bind, operation_id: "conflict",
      expected_provider_revision: latest.provider_revision,
      completion_validation_revision: {schema_version: "loopx_todo_completion_validation_revision_v0",
        expected_declaration_sha256: digest(replacement), declaration: third}};
    assert.equal((await update(writer, fault)).reason_code, "invalid_coordination_command_receipt");
    const committed = await reopen().loadAuthority();
    assert.equal(committed.status, "loaded");
    assert.partialDeepStrictEqual(committed.head.todos, [{todo_id, completion_validation_revision: 3,
      completion_validation_sha256: digest(third)}]);
    const bad = await reopen().readReceipt("conflict");
    assert.equal(bad.status, "found");
    assert.partialDeepStrictEqual(bad.receipts, [{completion_validation_revision: {
      operation_id: "conflict", declaration_sha256: digest(initial)}}]);
    assert.equal((await update(reopen(), fault)).reason_code, "invalid_coordination_command_receipt");
    assert.deepEqual(await reopen().loadAuthority(), committed);
    assert.deepEqual(await reopen().readReceipt("conflict"), bad);

    await t.test("Lean agrees with the observed replay decisions", sub => {
      const model = readFileSync(new URL("../models/validation_update/UpdateReceipt.lean", import.meta.url), "utf8");
      const run = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
        encoding: "utf8", input: [model, "open ValidatorUpdate", ...examples, ""].join("\n"),
      });
      if (run.error && "code" in run.error && run.error.code === "ENOENT") return sub.skip("Lean unavailable");
      assert.ifError(run.error);
      assert.equal(run.status, 0, run.stdout + run.stderr);
    });
  });
}
