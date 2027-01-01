import assert from "node:assert/strict";
import {mkdtemp, rm, unlink} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import type {AuthorityStore, AuthorityStoreCommit} from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {verifyAuthorityArchive} from "../../loopx/control_plane/coordination/authority_archive.ts";
import {executeHandoffModeMigration, planHandoffModeMigration} from "../../loopx/control_plane/coordination/handoff_mode_migration.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const phase of ["applied", "recovered", "no_change"]) {
    for (const corrupt of [false, true]) test(`${Store.name}: ${phase} migration with ${corrupt ? "substituted" : "exact"} backup digest`, async t => {
      const root = await mkdtemp(join(tmpdir(), "migration-"));
      t.after(() => rm(root, {recursive: true, force: true}));
      const goal = "migration";
      const store = new Store(root, goal);
      const before = authorityProjectionFixture(goal, [], [], "native", {handoff_mode: "soft_claim"});
      const mode = phase === "no_change" ? "soft_claim" : "hard_lease";
      const target = {...before, handoff_mode: mode};
      assert.equal((await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: before, events: [], receipts: []})).status, "applied");
      const input = {goal_id: goal, runtime_root: root, plan: join(root, "plan.json"),
        observed_at: "2026-10-01T00:00:00Z", registered_agents: ["agent-a"]};
      const plan = await planHandoffModeMigration(store, {...input, requested_mode: mode});
      assert.equal(plan.status, "planned");
      const request = {...input, execute: true, plan_sha256: String(plan.plan_sha256)};
      const operation = `handoff-mode-migrate:${request.plan_sha256}`;
      const commits: AuthorityStoreCommit[] = [];
      const transport: AuthorityStore = {
        providerKind: store.providerKind,
        storeIdentity: () => store.storeIdentity(), loadAuthority: () => store.loadAuthority(),
        scanCommitted: (cursor, limit) => store.scanCommitted(cursor, limit),
        async commitAuthority(commit) {
          commits.push(structuredClone(commit));
          const result = await store.commitAuthority(commit);
          if (phase === "recovered") throw new Error("lost acknowledgment");
          return result;
        },
        async readReceipt(id) {
          const copy = structuredClone(await store.readReceipt(id));
          if (corrupt && copy.status === "found") {
            // Keep the reviewed plan and operation intact. Substitute only the backup.
            (copy.receipts[0]!.decision as JsonObject).backup_archive_sha256 = "0".repeat(64);
          }
          return copy;
        },
      };
      const response = await executeHandoffModeMigration(transport, request);
      const reader = new Store(root, goal);
      const head = await reader.loadAuthority();
      const receipt = await reader.readReceipt(operation);
      if (head.status !== "loaded" || receipt.status !== "found") assert.fail("missing committed migration");
      const path = `${input.plan}.backup.jsonl`;
      const backup = await verifyAuthorityArchive(path);
      const source = (plan.plan as JsonObject).source as JsonObject;
      assert.equal(backup.source_provider_revision, source.provider_revision);
      assert.equal(backup.projection_sha256, source.projection_sha256);
      assert.equal(commits.length, 1);
      assert.equal(commits[0]!.expected_provider_revision, backup.source_provider_revision);
      assert.deepEqual(commits[0]!.next_projection, target);
      assert.deepEqual(head.head, target);
      assert.equal(receipt.cursor, head.cursor);
      assert.equal(receipt.provider_revision, head.provider_revision);
      const decision = receipt.receipts[0]!.decision as JsonObject;
      assert.deepEqual(decision, commits[0]!.receipts[0]!.decision);
      assert.equal(decision.plan_sha256, request.plan_sha256);
      assert.equal(decision.handoff_mode, mode);
      assert.equal(decision.backup_archive_sha256, backup.archive_sha256);
      assert.equal(response.execution_authority_granted, false);
      if (corrupt) {
        for (const result of [response, await executeHandoffModeMigration(transport, request)]) {
          assert.equal(result.status, "failed");
          assert.equal(result.reason_code, "invalid_coordination_command_receipt");
          assert.equal(result.backup_archive_sha256, undefined);
        }
      } else {
        assert.equal(response.status, phase);
        assert.equal(response.backup_archive_sha256, backup.archive_sha256);
      }
      // An unavailable receipt proves neither absence nor a damaged backup.
      const unavailable = await executeHandoffModeMigration({...transport, readReceipt: async () =>
        ({status: "unavailable", reason_code: "offline", reason: "unavailable"})}, request);
      assert.equal(unavailable.status, "unavailable");
      assert.equal(unavailable.reason_code, "offline");
      assert.equal(unavailable.execution_authority_granted, false);
      const retry = await executeHandoffModeMigration(reader, request);
      assert.equal(retry.status, "replayed");
      assert.equal(retry.backup_archive_sha256, backup.archive_sha256);
      await unlink(path);
      const missing = await executeHandoffModeMigration(reader, request);
      assert.equal(missing.status, "failed");
      assert.equal(missing.reason_code, "invalid_coordination_command_receipt");
      assert.equal(commits.length, 1);
      assert.deepEqual(await reader.loadAuthority(), head);
      assert.deepEqual(await reader.readReceipt(operation), receipt);
    });
  }
}
