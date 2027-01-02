import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import type {AuthorityStoreCommit} from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";

function points(id: string): string {
  return JSON.stringify(Array.from(id, c => c.codePointAt(0)));
}

for (const Provider of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Provider.name} admits only operation keys that survive text storage`, async t => {
    const root = await mkdtemp(join(tmpdir(), "authority-key-"));
    t.after(async () => {
      closeSqliteAuthorityHandles(root);
      await rm(root, {recursive: true, force: true});
    });
    const open = () => new Provider(root, "goal");
    const checks: string[] = [];
    let revision: string | null = null;
    let cursor: string | null = null;
    for (const id of ["op-😀", "op-\ud800", "op-\udfff", "op-\ufffd"]) {
      const store = open();
      const before = await store.loadAuthority();
      assert.equal(before.status, cursor === null ? "missing" : "loaded");
      // JSON data stays escaped even when it would be lossy as a TEXT key.
      const request: AuthorityStoreCommit = {operation_id: id, expected_provider_revision: revision,
        events: [{step: id}], next_projection: {last: id}, receipts: [{id, note: "\ud800"}]};
      const decision = await store.commitAuthority(request);
      closeSqliteAuthorityHandles(store.path);
      const reader = open();
      const page = await reader.scanCommitted(cursor, 2);
      const receipt = await reader.readReceipt(id);
      const head = await reader.loadAuthority();
      const lossless = Buffer.from(id, "utf8").toString("utf8") === id;
      assert.equal(decision.status, lossless ? "applied" : "failed", JSON.stringify(id));
      assert.equal(page.status, "page");
      assert.equal(page.has_more, false);
      if (decision.status === "applied") {
        const stamp = {cursor: decision.cursor, provider_revision: decision.provider_revision};
        assert.deepEqual(head, {status: "loaded", ...stamp, head: request.next_projection});
        assert.deepEqual(page.transactions, [{...stamp, operation_id: id, events: request.events,
          projection: request.next_projection, receipts: request.receipts}]);
        assert.deepEqual(receipt, {status: "found", ...stamp, receipts: request.receipts});
        assert.deepEqual(await reader.commitAuthority(request), decision);
        assert.deepEqual(await reader.scanCommitted(cursor, 2), page);
        revision = decision.provider_revision;
        cursor = decision.cursor;
      } else {
        assert.equal(decision.status, "failed");
        assert.equal(decision.reason_code, "invalid_commit_request");
        assert.deepEqual(head, before);
        assert.deepEqual(page.transactions, []);
        assert.deepEqual(receipt, {status: "missing"});
      }
      const row = page.transactions[0];
      const stored = row ? `some ${points(row.operation_id)}` : "none";
      const ack = receipt.status === "found" ? `some ${points(String(receipt.receipts[0]!.id))}` : "none";
      const applied = decision.status === "applied";
      checks.push(`example : observe ${points(id)} = (${applied}, ${stored}, ${ack}) := by decide`);
    }
    if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
      const model = await readFile(new URL("../models/authority_operation_text/OperationText.lean", import.meta.url), "utf8");
      execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
        input: [model, "open OperationText", ...checks].join("\n"), timeout: 60000,
        stdio: ["pipe", "inherit", "inherit"],
      });
    }
  });
}
