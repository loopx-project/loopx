import assert from "node:assert/strict";
import {mkdtempSync, rmSync} from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {
  egmMigrationMarkerPath,
  localAuthorityProviderPaths,
  openLocalAuthorityStoreHandle,
  publishLocalAuthoritySelection,
} from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import {durableWriteJson} from "../../loopx/control_plane/effect_runtime_io.ts";
import {EgmSqliteBundleStore} from "../../loopx/control_plane/egm/sqlite_store.ts";
import {EGM_MIGRATION_MARKER_SCHEMA, migrateEgmGoal, planEgmGoalMigration} from "../../loopx/control_plane/egm/migration.ts";

function sourceProjection() {
  return {goal_id: "goal-a", todos: [{todo_id: "todo-a", claimed_by: "executor-a"}], leases: [{todo_id: "todo-a", owner: "executor-a", lease_epoch: 1, status: "active"}]};
}

async function sourceStore(root: string) {
  const goalId = "goal-a";
  const paths = localAuthorityProviderPaths(root, goalId);
  const store = new FileAuthorityStore(paths.file, goalId);
  const committed = await store.commitAuthority({expected_provider_revision: null, operation_id: "source-1", events: [],
    next_projection: sourceProjection(), receipts: []});
  assert.equal(committed.status, "applied");
  const identity = await store.storeIdentity();
  assert.equal(identity.status, "available");
  await publishLocalAuthoritySelection(root, goalId, "file", identity.store_identity);
  return identity.store_identity;
}

function withDirectGuard<T>(write: () => Promise<T>): Promise<T> { return write(); }

test("migration enrolls the canonical projection and blocks the legacy provider", async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "egm-migrate-"));
  const target = new EgmSqliteBundleStore(path.join(root, "egm"));
  try {
    target.open();
    const sourceIdentity = await sourceStore(root);
    const result = await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: target, writer_guard: withDirectGuard});
    assert.equal(result.status, "migrated");
    assert.deepEqual(target.loadState().goals["goal-a"], sourceProjection());
    await assert.rejects(() => openLocalAuthorityStoreHandle(root, "goal-a", {}, {existingOnly: true}),
      (error: unknown) => (error as {reasonCode?: string}).reasonCode === "local_authority_provider_migrated");
    const replay = await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: target, writer_guard: withDirectGuard});
    assert.equal(replay.status, "already_migrated");
    assert.equal(replay.target_goal_revision, result.target_goal_revision);
    const marker = JSON.parse(await (await import("node:fs/promises")).readFile(egmMigrationMarkerPath(root, "goal-a"), "utf8"));
    assert.equal(marker.schema_version, EGM_MIGRATION_MARKER_SCHEMA);
    assert.equal(marker.state, "completed");
    assert.equal(marker.source_store_identity, sourceIdentity);
    const beforeReserve = target.loadState();
    const reserved = target.apply({kind: "reserve", operation_id: "reserve-a", expected_goal_revision: beforeReserve.goal_revisions["goal-a"]!,
      expected_index_revision: beforeReserve.index_revision, reservation: {
        reservation_id: "reservation-a", goal_id: "goal-a", todo_id: "todo-a",
        checkout: {host: "a".repeat(64), storage: "a".repeat(64), canonical_root_id: "a".repeat(64), physical_root_id: "b".repeat(64), common_directory_id: "a".repeat(64), repository_id: "a".repeat(64), base_commit: "c".repeat(40)},
        package: {skeleton_version: "skeleton-a", manifest_sha256: "a".repeat(64), snapshot_digest: "b".repeat(64)},
        readiness: {host_build_id: "host-a", bridge_build_id: "bridge-a", contract_sha256: "a".repeat(64), p0_reference: "p0-a", runtime_profile: "runtime-a"},
        lease: {goal_id: "goal-a", todo_id: "todo-a", owner: "executor-a", acquisition_operation_id: "lease-acquire:canonical-operation", lease_idempotency_key: "canonical-idempotency-key", lease_epoch: 1},
        prepared_receipt_id: "receipt-a", now: "2026-12-13T08:00:00.000Z",
      }});
    assert.equal(reserved.status, "applied");
    const afterAdvance = await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: target, writer_guard: withDirectGuard});
    assert.equal(afterAdvance.status, "already_migrated");
  } finally {target.close(); rmSync(root, {recursive: true, force: true});}
});

test("prepared migration marker recovers without reopening the blocked source", async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "egm-migrate-prepared-"));
  const target = new EgmSqliteBundleStore(path.join(root, "egm"));
  try {
    target.open();
    const projection = planEgmGoalMigration({goal_id: "goal-a", source_projection: sourceProjection()});
    await durableWriteJson(egmMigrationMarkerPath(root, "goal-a"), {
      schema_version: EGM_MIGRATION_MARKER_SCHEMA,
      state: "prepared",
      goal_id: "goal-a",
      operation_id: "migrate-a",
      source_provider: "file",
      source_store_identity: "file:" + "0".repeat(32),
      source_revision: "source-revision-a",
      source_projection_sha256: projection.projection_sha256,
      source_projection: projection.projection,
      target_store_identity: target.identity(),
      target_goal_revision: null,
      prepared_at: "2026-12-13T08:00:00.000Z",
      completed_at: null,
    });
    const result = await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: target, writer_guard: withDirectGuard});
    assert.equal(result.status, "migrated");
    assert.deepEqual(target.loadState().goals["goal-a"], sourceProjection());
  } finally {target.close(); rmSync(root, {recursive: true, force: true});}
});

test("migration rejects source projection with existing EGM state", () => {
  assert.throws(() => planEgmGoalMigration({goal_id: "goal-a", source_projection: {...sourceProjection(),
    egm_reservations: [{reservation_id: "fabricated", state: "fill_settled"}]}}));
});

test("completed migration replay verifies the supplied target store", async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "egm-migrate-target-mismatch-"));
  const first = new EgmSqliteBundleStore(path.join(root, "egm-a"));
  const second = new EgmSqliteBundleStore(path.join(root, "egm-b"));
  try {
    first.open(); second.open();
    await sourceStore(root);
    assert.equal((await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: first, writer_guard: withDirectGuard})).status, "migrated");
    const replay = await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: second, writer_guard: withDirectGuard});
    assert.equal(replay.status, "failed");
    assert.equal(replay.reason_code, "target_store_mismatch");
    assert.equal(second.loadState().goals["goal-a"], undefined);
  } finally {first.close(); second.close(); rmSync(root, {recursive: true, force: true});}
});

test("prepared migration rejects a projection whose bytes changed after hashing", async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "egm-migrate-tampered-"));
  const target = new EgmSqliteBundleStore(path.join(root, "egm"));
  try {
    target.open();
    const original = sourceProjection();
    const plan = planEgmGoalMigration({goal_id: "goal-a", source_projection: original});
    const tampered = {...original, todos: [{...original.todos[0], claimed_by: "attacker"}]};
    await durableWriteJson(egmMigrationMarkerPath(root, "goal-a"), {
      schema_version: EGM_MIGRATION_MARKER_SCHEMA, state: "prepared", goal_id: "goal-a", operation_id: "migrate-a",
      source_provider: "file", source_store_identity: "file:" + "0".repeat(32), source_revision: "source-revision-a",
      source_projection_sha256: plan.projection_sha256, source_projection: tampered, target_store_identity: target.identity(),
      target_goal_revision: null, prepared_at: "2026-12-13T08:00:00.000Z", completed_at: null,
    });
    const result = await migrateEgmGoal({root, goal_id: "goal-a", operation_id: "migrate-a", target_store: target, writer_guard: withDirectGuard});
    assert.notEqual(result.status, "migrated");
    assert.equal(target.loadState().goals["goal-a"], undefined);
  } finally {target.close(); rmSync(root, {recursive: true, force: true});}
});
