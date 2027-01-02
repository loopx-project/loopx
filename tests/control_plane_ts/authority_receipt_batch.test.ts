import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {readAuthorityReceipts, type AuthorityStore, type AuthorityStoreCommitResult}
  from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";

for (const Provider of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Provider.name} receipt batches keep the IDs admitted before the first await`, async t => {
    const root = await mkdtemp(join(tmpdir(), "receipt-batch-"));
    t.after(() => rm(root, {recursive: true, force: true}));
    const writer = new Provider(root, "goal");
    let revision: string | null = null;
    for (const id of ["a", "b"]) {
      const result: AuthorityStoreCommitResult = await writer.commitAuthority({
        operation_id: id, expected_provider_revision: revision, events: [{id}],
        next_projection: {latest: id}, receipts: [{accepted: id}],
      });
      assert.equal(result.status, "applied");
      revision = result.provider_revision;
    }

    const reader = new Provider(root, "goal");
    const page = await reader.scanCommitted(null, 2);
    assert.equal(page.status, "page");
    assert.equal(page.has_more, false);
    assert.deepEqual(page.transactions.map(row => [row.operation_id, row.cursor, row.projection]),
      [["a", "1", {latest: "a"}], ["b", "2", {latest: "b"}]]);
    for (const row of page.transactions) {
      assert.deepEqual(await reader.readReceipt(row.operation_id), {
        status: "found", cursor: row.cursor, provider_revision: row.provider_revision,
        receipts: [{accepted: row.operation_id}],
      });
    }
    assert.deepEqual(await reader.readReceipt("missing"), {status: "missing"});
    const journal = page.transactions.map(row => `("${row.operation_id}", ${row.cursor})`);
    const checks: string[] = [];
    const fallback: AuthorityStore = {
      storeIdentity: () => reader.storeIdentity(),
      loadAuthority: () => reader.loadAuthority(),
      commitAuthority: request => reader.commitAuthority(request),
      scanCommitted: (after, limit) => reader.scanCommitted(after, limit),
      readReceipt: id => reader.readReceipt(id),
    };
    // A provider may defer consuming the batch until its first I/O completes.
    const deferred: AuthorityStore = {...fallback, async readReceipts(ids) {
      await Promise.resolve();
      return reader.readReceipts(ids);
    }};
    for (const [admitted, replacement] of [
      [["a", "b"], ["a", "a"]],
      [["b", "missing", "b"], []],
      [["missing", "a"], ["missing", "a", "b"]],
    ]) {
      const expected = await Promise.all(admitted.map(id => reader.readReceipt(id)));
      for (const store of [fallback, deferred, reader]) {
        const ids = [...admitted];
        const pending = readAuthorityReceipts(store, ids);
        ids.splice(0, ids.length, ...replacement);
        const batch = await pending;
        assert.equal(batch.status, "receipts");
        assert.deepEqual(batch.results, expected);
        const observed = batch.results.map(result => {
          if (result.status === "missing") return "none";
          assert.equal(result.status, "found");
          return `some ${result.cursor}`;
        });
        checks.push(`example : ReceiptBatch.observe [${journal}] ${JSON.stringify(admitted)} = [${observed}] := by decide`);
      }
    }
    assert.deepEqual(await reader.scanCommitted(null, 2), page);
    if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
      const model = await readFile(new URL("../models/authority_receipt_batch/ReceiptBatch.lean", import.meta.url), "utf8");
      execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
        input: [model, ...checks].join("\n"), timeout: 60000, stdio: ["pipe", "inherit", "inherit"],
      });
    }
  });
}

test("receipt admission bounds the indexed request even if its iterator or length changes", async () => {
  const calls: string[] = [];
  const store: AuthorityStore = {
    async storeIdentity() { throw new Error("unexpected identity read"); },
    async loadAuthority() { throw new Error("unexpected load"); },
    async commitAuthority() { throw new Error("unexpected commit"); },
    async scanCommitted() { throw new Error("unexpected scan"); },
    async readReceipt(id) {
      calls.push(id);
      return {status: "unavailable", reason_code: "offline", reason: "offline"};
    },
  };
  await assert.rejects(readAuthorityReceipts(store, []), TypeError);
  await assert.rejects(readAuthorityReceipts(store, Array(65).fill("a")), TypeError);
  assert.deepEqual(calls, []);
  const arrayLike = {0: "a", length: 1};
  await assert.rejects(Reflect.apply(readAuthorityReceipts, undefined, [store, arrayLike]), TypeError);
  const ids = Array<string>(64).fill("a");
  const pending = readAuthorityReceipts(store, ids);
  ids.push("extra");
  const result = await pending;
  assert.equal(result.status, "receipts");
  assert.deepEqual(result.results.map(item => item.status), Array(64).fill("unavailable"));
  assert.deepEqual(calls, Array(64).fill("a"));

  const masked = ["b"];
  masked[Symbol.iterator] = () => ["a"].values();
  await readAuthorityReceipts(store, masked);
  assert.equal(calls.at(-1), "b");
});
