/** Transport faults never replace the real provider's successful writes. */
import assert from "node:assert/strict";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import type {AuthorityStore, AuthorityStoreCommitResult} from "../../loopx/control_plane/coordination/authority_store.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {executeCanonicalTaskLeaseAcquire as acquire, leaseAcquireOperationId} from "../../loopx/control_plane/coordination/task_lease_acquire.ts";
import {executeCanonicalTaskLeaseLifecycle} from "../../loopx/control_plane/coordination/task_lease_lifecycle.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import type {AuthorityStoreConformanceFactory} from "./authority_store_conformance.ts";
import {coordinationCommandFixture, type Command} from "./coordination_command_fixture.ts";

const commands: readonly Command[] = ["create", "claim", "update", "complete", "supersede", "archive", "monitor"];
type Fault = "none" | "lost_response" | "unreadable_receipt" | "ambiguous_unreadable" | "thrown_response";
const faults: readonly Fault[] = ["none", "lost_response", "unreadable_receipt", "ambiguous_unreadable", "thrown_response"];


export function registerCoordinationReceiptConformance(provider: string, factory: AuthorityStoreConformanceFactory) {
  for (const changed of [true, false]) for (const expectedVersion of [4, null]) {
    test(`${provider}: acquire receipt binds changed=${changed} with expected_version=${expectedVersion}`, async t => {
      const {store, contender} = await factory(t);
      const identity = {goal_id: "goal-a", todo_id: "todo_work", owner: "agent-a", idempotency_key: "execution"};
      const command = {...identity, expected_version: expectedVersion, ttl_seconds: 600, write_scopes: [],
        registered_agents: [identity.owner], now: new Date("2026-09-01T03:01:00Z")};
      const todo = {todo_id: identity.todo_id, role: "agent", status: "open", done: false,
        text: "Continue work", archive_state: "active", claimed_by: identity.owner, task_class: "advancement_task"};
      const prior = {...identity, schema_version: "task_lease_v0", version: 4, lease_epoch: 2,
        idempotency_key: changed ? "retired" : identity.idempotency_key, status: changed ? "released" : "active",
        write_scopes: [], acquire_ttl_seconds: 600, acquired_at: "2026-09-01T03:00:00Z",
        updated_at: "2026-09-01T03:00:00Z", expires_at: "2026-09-01T03:10:00Z"};
      assert.equal((await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: authorityProjectionFixture(identity.goal_id, [todo], [prior], "native", {handoff_mode: "hard_lease"}),
        events: [], receipts: []})).status, "applied");
      const expected = changed ? {...prior, ...identity, status: "active", version: 5, lease_epoch: 3,
        acquired_at: "2026-09-01T03:01:00Z", updated_at: "2026-09-01T03:01:00Z", expires_at: "2026-09-01T03:11:00Z"} : prior;
      const id = leaseAcquireOperationId(command);
      let decision: JsonObject | undefined;
      const result = await acquire(store, command, async lease => { decision = structuredClone(lease); });
      assert.equal(result.status, changed ? "applied" : "no_change");
      assert.deepEqual(decision, expected);
      const head = await contender.loadAuthority();
      const receipt = await contender.readReceipt(id);
      if (head.status !== "loaded" || receipt.status !== "found") assert.fail("missing grant or receipt");
      assert.deepEqual(head.head.leases, [expected]);
      assert.equal(receipt.cursor, head.cursor);
      assert.equal(receipt.provider_revision, head.provider_revision);
      assert.deepEqual(receipt.receipts, [result.original_receipt]);
      assert.deepEqual(receipt.receipts[0]!.result, {changed, lease: expected, handoff_mode: "hard_lease"});

      // The version step belongs to the historical decision, even after renewal.
      const renewal = await executeCanonicalTaskLeaseLifecycle(store, {...command, operation: "renew", expected_version: expected.version});
      assert.equal(renewal.status, "applied");
      const before = await contender.loadAuthority();
      const replay = await acquire(contender, command);
      assert.equal(replay.status, "replayed");
      assert.deepEqual(replay.lease, {...expected, version: expected.version + 1,
        updated_at: "2026-09-01T03:01:00Z", expires_at: "2026-09-01T03:11:00Z"});
      assert.equal(replay.projection_delivery, changed ? "pending" : "not_required");
      assert.deepEqual(replay.original_receipt, result.original_receipt);
      assert.deepEqual(await store.loadAuthority(), before);
      assert.deepEqual(await store.readReceipt(id), receipt);
      if (expectedVersion === null) return;

      // Corrupt only the transport copy. Keep the trusted provider and intent intact.
      for (const fault of [{changed: !changed}, {lease: {...expected, version: expected.version - 1}},
        {lease: {...expected, version: expected.version + 1}}]) {
        const faulty: AuthorityStore = {
          storeIdentity: () => contender.storeIdentity(), loadAuthority: () => contender.loadAuthority(),
          scanCommitted: (cursor, limit) => contender.scanCommitted(cursor, limit),
          commitAuthority: async () => assert.fail("replay attempted a write"),
          readReceipt: async key => {
            assert.equal(key, id);
            const copy = structuredClone(receipt);
            Object.assign(copy.receipts[0]!.result as JsonObject, fault);
            return copy;
          },
        };
        const rejected = await acquire(faulty, command);
        assert.equal(rejected.status, "failed", JSON.stringify(fault));
        assert.equal(rejected.reason_code, "invalid_coordination_command_receipt");
        assert.equal(rejected.lease, undefined);
      }
      assert.deepEqual(await store.loadAuthority(), before);
      assert.deepEqual(await store.readReceipt(id), receipt);
    });
  }

  for (const command of commands) for (const fault of faults) {
    test(`${provider}: ${command} receipt recovery / ${fault}`, async t => {
      const {store} = await factory(t);
      const {invoke, operation_id, initial} = await coordinationCommandFixture(store, command);
      let attempted = false, commits = 0;
      const wrapped: AuthorityStore = {
        storeIdentity: () => store.storeIdentity(), loadAuthority: () => store.loadAuthority(),
        scanCommitted: (cursor, limit) => store.scanCommitted(cursor, limit),
        readReceipt: id => attempted && (fault === "unreadable_receipt" || fault === "ambiguous_unreadable")
          ? Promise.resolve({status: "unavailable", reason_code: "synthetic_disconnect", reason: "receipt transport disconnected"})
          : store.readReceipt(id),
        commitAuthority: async commit => {
          commits++; attempted = true;
          const result = await store.commitAuthority(commit);
          assert.equal(result.status, "applied", JSON.stringify(result));
          if (fault === "thrown_response") throw new Error("synthetic response lost after commit");
          return (fault === "lost_response" || fault === "ambiguous_unreadable")
            ? {status: "ambiguous", reason_code: "synthetic_timeout", reason: "commit response lost"} satisfies AuthorityStoreCommitResult
            : result;
        },
      };
      const result = await invoke(wrapped);
      const uncertain = fault === "unreadable_receipt" || fault === "ambiguous_unreadable";
      assert.equal(result.status, uncertain ? "ambiguous" : fault === "none" ? "applied" : "recovered", JSON.stringify(result));
      if (uncertain) {
        assert.equal((result.recovery as JsonObject).operation_id, operation_id);
        assert.equal((result.recovery as JsonObject).retry_with_same_operation_id, true);
        assert.equal(result.changed, false);
      }
      assert.equal(commits, 1, "a response fault never triggers a second commit");
      const after = await store.loadAuthority();
      assert.notDeepEqual(after, initial);
      const receipt = await store.readReceipt(operation_id);
      assert.equal(receipt.status, "found");
      assert.equal((await invoke(store)).status, "replayed");
      assert.deepEqual(await store.loadAuthority(), after, "retry never changes head, leases or successors");
      // An unrelated later transaction must not redirect recovery to the latest head.
      assert.equal(after.status, "loaded");
      if (after.status !== "loaded" || receipt.status !== "found") return;
      await store.commitAuthority({operation_id: "later-write", expected_provider_revision: after.provider_revision,
        next_projection: after.head, events: [], receipts: []});
      const replay = await invoke(store);
      assert.equal(replay.cursor, receipt.cursor);
      assert.equal(replay.provider_revision, receipt.provider_revision);
      assert.equal(canonicalAuthoritySha256(replay.original_receipt ?? (replay.writeback as JsonObject)),
        canonicalAuthoritySha256(result.original_receipt ?? replay.original_receipt ?? replay.writeback));
    });
  }
}
