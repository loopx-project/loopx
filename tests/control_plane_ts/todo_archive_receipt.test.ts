import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {acknowledgeLocalArchiveAttempt, executeLocalArchiveAttempt} from
  "../../loopx/control_plane/coordination/local_archive_attempt.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

const request = {
  goal_id: "goal-archive", role: "agent" as const, todo_id: "done-a",
  operation_id: "archive-a", max_active_done: 0, dry_run: false,
  now: new Date("2026-09-08T01:00:00Z"),
};
const exact = {changed: true, todo_id: "done-a", moved_count: 1, moved_todo_ids: ["done-a"]};
const cases = [
  exact,
  {...exact, moved_todo_ids: ["done-b"]},
  {...exact, moved_todo_ids: ["done-a", "done-b"]},
  {...exact, moved_count: 2},
  {...exact, todo_id: "done-b"},
  {...exact, changed: false},
];

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Store.name}: only the requested singleton can replay and clear an archive attempt`, async t => {
    const {goal_id, role, operation_id} = request;
    const examples: string[] = [];
    for (const outcome of cases) {
      const root = await mkdtemp(join(tmpdir(), "archive-proof-"));
      const reopen = () => {
        if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
        return new Store(root, goal_id);
      };
      t.after(async () => {
        if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
        await rm(root, {recursive: true, force: true});
      });
      const todos = ["done-a", "done-b"].map(todo_id => ({
        todo_id, role, text: "Completed", status: "done", done: true, archive_state: "active",
      }));
      const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goal_id, todos), events: [], receipts: []});
      assert.ok(seed.status === "applied");
      const input = {...request, expected_provider_revision: seed.provider_revision};
      const store = reopen();
      // Inject a contradictory historical payload at the write boundary. Keep
      // the request digest, business mutation and provider journal intact.
      if (outcome !== exact) {
        const commit = store.commitAuthority.bind(store);
        store.commitAuthority = row => {
          const [receipt] = row.receipts;
          const result = {...(receipt.result as object), ...outcome};
          return commit({...row, receipts: [{...receipt, result}]});
        };
      }
      const first = await executeLocalArchiveAttempt(store, root, input);
      const observe = async () => {
        const head = await reopen().loadAuthority();
        const scan = await reopen().scanCommitted(null, 4);
        const receipt = await reopen().readReceipt(operation_id);
        assert.ok(head.status === "loaded" && scan.status === "page" && receipt.status === "found");
        assert.equal(receipt.cursor, head.cursor);
        assert.equal(receipt.provider_revision, head.provider_revision);
        assert.deepEqual(scan.transactions.map(tx => tx.operation_id), ["seed", operation_id]);
        assert.deepEqual(scan.transactions[1].projection, head.head);
        assert.partialDeepStrictEqual(head.head.todos, [
          {todo_id: "done-a", archive_state: "archive"}, {todo_id: "done-b", archive_state: "active"},
        ]);
        assert.equal(receipt.receipts.length, 1);
        assert.deepEqual(receipt.receipts, scan.transactions[1].receipts);
        assert.partialDeepStrictEqual(receipt.receipts[0], {goal_id, operation_id, result: outcome});
        const result = receipt.receipts[0].result as typeof exact;
        assert.deepEqual(result.moved_todo_ids, outcome.moved_todo_ids);
        return {head, scan, receipt, result};
      };
      const before = await observe();
      const retry = await executeLocalArchiveAttempt(reopen(), root, input);
      const ack = await acknowledgeLocalArchiveAttempt(reopen(), root, goal_id, role, operation_id);
      const again = await acknowledgeLocalArchiveAttempt(reopen(), root, goal_id, role, operation_id);
      assert.deepEqual(await observe(), before);
      assert.deepEqual([first.status, retry.status, ack.status, again.status],
        outcome === exact ? ["applied", "replayed", "acknowledged", "no_change"]
          : ["failed", "failed", "failed", "failed"], JSON.stringify(outcome));
      assert.equal(retry.changed, false);
      const r = before.result;
      const args = `"${input.todo_id}" ⟨${r.changed}, "${r.todo_id}", ${r.moved_count}, ${JSON.stringify(r.moved_todo_ids)}⟩`;
      examples.push(`example : confirms ${args} = ${retry.status === "replayed"} := by decide`,
        `example : pendingAfterAck ${args} = ${again.status !== "no_change"} := by decide`);
      if (outcome !== exact) {
        assert.equal(retry.reason_code, "invalid_coordination_command_receipt");
        assert.equal(ack.reason_code, "archive_ack_receipt_unavailable");
      }
    }
    await t.test("Lean agrees with reopened receipts and attempt retention", async context => {
      const model = await readFile(new URL("../models/todo_archive/ArchiveReceipt.lean", import.meta.url), "utf8");
      const check = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
        encoding: "utf8", input: [model, "open ArchiveReceipt", ...examples, ""].join("\n"),
      });
      if (check.error && "code" in check.error && check.error.code === "ENOENT") {
        return context.skip("Lean is unavailable");
      }
      assert.ifError(check.error);
      assert.equal(check.status, 0, check.stdout + check.stderr);
    });
  });
}
