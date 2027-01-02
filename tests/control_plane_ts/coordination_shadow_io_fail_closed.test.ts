import assert from "node:assert/strict";
import { link, mkdir, mkdtemp, readdir, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import {
  hashExclusiveRegularFile,
  readExclusiveRegularFile,
  readExclusiveRegularText,
  ShadowRegularFileError,
} from "../../loopx/control_plane/coordination/shadow_regular_file_io.ts";
import {
  bootstrapManagedShadow,
  readRetainedShadowArtifacts,
  readShadowBootstrapSourcePath,
  readShadowManagementState,
  requireShadowPrimaryWriteAllowed,
  rollbackManagedShadow,
  shadowManagementStatePath,
  shadowMaintenanceLockPath,
} from "../../loopx/control_plane/coordination/shadow_management.ts";
import {
  LOCAL_AUTHORITY_SHADOW_DRAIN_CURSOR_SCHEMA,
  outboxEntryFileName,
  readOutboxCursor,
} from "../../loopx/control_plane/coordination/local_authority_shadow_outbox.ts";
import { drainInventory, verifyDrainFiles } from "../../loopx/control_plane/coordination/shadow_drain_files.ts";
import { deliverShadowEntry } from "../../loopx/control_plane/coordination/shadow_entry_delivery.ts";
import { verifyPendingEntryFiles } from "../../loopx/control_plane/coordination/shadow_entry_evidence.ts";
import { inspectCoordinationRuntimeShadow } from "../../loopx/control_plane/coordination/runtime_shadow.ts";
import * as schemas from "../../loopx/control_plane/coordination/coordination_state_contract.generated.ts";
import {
  entrySelection,
  fixture,
  pendingEntry,
  sha,
  sourceRequest,
  todo,
} from "./shadow_file_fixture.ts";

const primary = {
  withPrimaryLocks: async <T>(fn: () => Promise<T>) => await fn(),
  verifySourceSnapshot: async () => {},
};

function bootstrapRequest(root: string, operationId = "bootstrap:io-check") {
  return {
    runtime_root: root,
    goal_id: "goal-a",
    operation_id: operationId,
    source_version: "state:1",
    source_snapshot: { state_path: join(root, "state.md") },
    projection: {
      schema_version: "loopx_coordination_shadow_projection_v0",
      goal_id: "goal-a",
      todos: [],
      leases: [],
    },
  };
}

function validCursor(): JsonObject {
  return {
    schema_version: LOCAL_AUTHORITY_SHADOW_DRAIN_CURSOR_SCHEMA,
    partition: "todos",
    last_seq: 1,
    last_entry_id: `local-shadow-tx-${"a".repeat(64)}`,
    last_partition_digest: `sha256:${"b".repeat(64)}`,
    last_cursor: "opaque-cursor",
    last_provider_revision: "opaque-revision",
    updated_at: "2026-09-05T01:02:03.123456+00:00",
  };
}

test("shadow_regular_file_io accepts exclusive regular files and rejects symlinks, hard links, dirs, and oversized files", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "loopx-shadow-regio-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  assert.equal(await readExclusiveRegularFile(join(dir, "absent.json"), { optional: true }), null);
  assert.equal(await hashExclusiveRegularFile(join(dir, "absent.json"), { optional: true }), null);

  const regular = join(dir, "regular.json");
  await writeFile(regular, '{"ok":true}', "utf8");
  assert.equal(await readExclusiveRegularText(regular), '{"ok":true}');
  const hashed = await hashExclusiveRegularFile(regular);
  assert.deepEqual(hashed, { size: 11, sha256: sha('{"ok":true}') });

  await assert.rejects(
    readExclusiveRegularFile(regular, { maxBytes: 4 }),
    (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "too_large",
  );
  await assert.rejects(
    hashExclusiveRegularFile(regular, { maxBytes: 4 }),
    (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "too_large",
  );

  const subdir = join(dir, "subdir");
  await mkdir(subdir);
  await assert.rejects(
    readExclusiveRegularFile(subdir, { optional: true }),
    (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "not_regular",
  );

  if (process.platform !== "win32") {
    const liveLink = join(dir, "live-link.json");
    await symlink(regular, liveLink);
    await assert.rejects(
      readExclusiveRegularFile(liveLink, { optional: true }),
      (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "symlink",
    );

    const danglingLink = join(dir, "dangling-link.json");
    await symlink(join(dir, "does-not-exist.json"), danglingLink);
    await assert.rejects(
      readExclusiveRegularFile(danglingLink, { optional: true }),
      (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "symlink",
    );
    await assert.rejects(
      hashExclusiveRegularFile(danglingLink, { optional: true }),
      (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "symlink",
    );

    const linkedCopy = join(dir, "linked-copy.json");
    await link(regular, linkedCopy);
    await assert.rejects(
      readExclusiveRegularFile(regular, { optional: true }),
      (error: unknown) => error instanceof ShadowRegularFileError && error.kind === "hard_link",
    );
    assert.equal(await readExclusiveRegularText(regular, { allowHardLinks: true }), '{"ok":true}');
    await rm(linkedCopy);
  }
});

test("shadow_management fails closed on dangling symlinks, live symlinks, and hard links across state, manifest, and artifacts", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const root = await mkdtemp(join(tmpdir(), "loopx-shadow-mgmt-io-"));
  t.after(() => rm(root, { recursive: true, force: true }));

  const applied = await bootstrapManagedShadow(bootstrapRequest(root), primary);
  assert.equal(applied.status, "applied");
  const binding = await requireShadowPrimaryWriteAllowed(root, "goal-a");
  assert.ok(binding);

  const statePath = shadowManagementStatePath(root, "goal-a");
  const stateBytes = await readFile(statePath);

  // Dangling symlink at state.json must NOT look like absent state (null).
  await rm(statePath);
  await symlink(join(root, "nonexistent-state.json"), statePath);
  await assert.rejects(readShadowManagementState(root, "goal-a"), { code: "shadow_management_state_invalid" });
  await assert.rejects(requireShadowPrimaryWriteAllowed(root, "goal-a"), { code: "shadow_management_state_invalid" });

  // Live symlink at state.json must fail closed.
  const externalState = join(root, "external-state.json");
  await writeFile(externalState, stateBytes);
  await rm(statePath);
  await symlink(externalState, statePath);
  await assert.rejects(readShadowManagementState(root, "goal-a"), { code: "shadow_management_state_invalid" });

  // Hard-linked state.json must fail closed.
  await rm(statePath);
  await writeFile(statePath, stateBytes);
  const stateAlias = join(root, "state-hardlink.json");
  await link(statePath, stateAlias);
  await assert.rejects(readShadowManagementState(root, "goal-a"), { code: "shadow_management_state_invalid" });
  await rm(stateAlias);

  // Manifest symlink and hard link must fail closed in readShadowBootstrapSourcePath.
  const operationsDir = join(shadowMaintenanceLockPath(root, "goal-a"), "..", "operations");
  const [opHash] = await readdir(operationsDir);
  const manifestPath = join(operationsDir, opHash!, "manifest.json");
  const manifestBytes = await readFile(manifestPath);

  const manifestHardLink = join(root, "manifest-hardlink.json");
  await link(manifestPath, manifestHardLink);
  await assert.rejects(
    readShadowBootstrapSourcePath(root, "goal-a", binding),
    { code: "shadow_management_manifest_invalid" },
  );
  await rm(manifestHardLink);

  const externalManifest = join(root, "external-manifest.json");
  await writeFile(externalManifest, manifestBytes);
  await rm(manifestPath);
  await symlink(externalManifest, manifestPath);
  await assert.rejects(
    readShadowBootstrapSourcePath(root, "goal-a", binding),
    { code: "shadow_management_manifest_invalid" },
  );
  await rm(manifestPath);
  await writeFile(manifestPath, manifestBytes);

  // Hard-linked outbox file must fail closed in readRetainedShadowArtifacts.
  const outboxTodos = join(root, "authority-shadow", "outbox", "goal-a", "todos");
  await mkdir(outboxTodos, { recursive: true });
  const pendingFile = join(outboxTodos, "retained.json");
  await writeFile(pendingFile, "payload");
  const outboxAlias = join(root, "outbox-hardlink.json");
  await link(pendingFile, outboxAlias);
  await assert.rejects(readRetainedShadowArtifacts(root, "goal-a"), { code: "shadow_outbox_layout_invalid" });
  await rm(outboxAlias);
  await rm(pendingFile);

  // Dangling symlink at candidate store path must fail closed during rollback (never appear missing).
  const storeDir = join(root, "authority-shadow", "file-v0");
  const storeName = (await readdir(storeDir)).find((name) => name.startsWith("authority-store-"));
  assert.ok(storeName);
  const storePath = join(storeDir, storeName);
  const storeBytes = await readFile(storePath);
  await rm(storePath);
  await symlink(join(root, "missing-store.json"), storePath);
  const rejectedRollback = await rollbackManagedShadow(
    {
      runtime_root: root,
      goal_id: "goal-a",
      operation_id: "rollback:dangling-store",
      expected_provider_revision: applied.provider_revision,
    },
    primary,
  );
  assert.equal(rejectedRollback.status, "failed");
  await rm(storePath);
  await writeFile(storePath, storeBytes);
});

test("readOutboxCursor fails closed on live symlink, dangling symlink, and hard link", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const dir = await mkdtemp(join(tmpdir(), "loopx-cursor-io-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  const cursorPath = join(dir, "drain-cursor.json");
  const external = join(dir, "external-cursor.json");
  const raw = JSON.stringify(validCursor());
  await writeFile(external, raw, "utf8");

  // Live symlink must fail closed with outbox_file_invalid.
  await symlink(external, cursorPath);
  await assert.rejects(readOutboxCursor(dir, "todos"), { code: "outbox_file_invalid" });

  // Dangling symlink must fail closed with outbox_file_invalid (NOT null!).
  await rm(cursorPath);
  await symlink(join(dir, "missing-cursor.json"), cursorPath);
  await assert.rejects(readOutboxCursor(dir, "todos"), { code: "outbox_file_invalid" });

  // Hard link must fail closed with outbox_file_invalid.
  await rm(cursorPath);
  await link(external, cursorPath);
  await assert.rejects(readOutboxCursor(dir, "todos"), { code: "outbox_file_invalid" });
});

test("outbox drain, evidence, delivery, and runtime shadow fail closed on hard links and dangling symlinks", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const f = await fixture(t);
  const request = await pendingEntry(f, 1, { handoff_mode: "hard_lease", todos: [todo()] });
  const r = entrySelection(request);
  const partitionDir = join(f.root, "authority-shadow", "outbox", "goal-a", "todos");
  const preparedPath = join(partitionDir, outboxEntryFileName(1, String(r.entry_id), "prepared"));
  const committedPath = join(partitionDir, outboxEntryFileName(1, String(r.entry_id), "committed"));

  // Hard-linked prepared file must fail closed across drainInventory, verifyDrainFiles, verifyPendingEntryFiles, and deliverShadowEntry.
  const preparedAlias = join(f.root, "prepared-hardlink.json");
  const preparedDigest = sha(await readFile(preparedPath));
  await link(preparedPath, preparedAlias);
  await assert.rejects(drainInventory(f.root, "goal-a", "todos"), { reason_code: "outbox_file_invalid" });
  await assert.rejects(verifyDrainFiles([[preparedPath, preparedDigest]]), { reason_code: "outbox_file_changed" });
  await assert.rejects(verifyPendingEntryFiles(request as never), { reason_code: "outbox_file_invalid" });
  const hardLinkedDelivery = await deliverShadowEntry(r);
  assert.equal(hardLinkedDelivery.outcome, "failed");
  assert.equal(hardLinkedDelivery.reason_code, "outbox_file_invalid");
  await rm(preparedAlias);

  // Dangling symlink at committed marker must NOT look like markerless entry (null).
  const markerBytes = await readFile(committedPath);
  await rm(committedPath);
  await symlink(join(f.root, "missing-marker.json"), committedPath);
  await assert.rejects(verifyPendingEntryFiles(request as never), { reason_code: "outbox_file_invalid" });
  const danglingMarkerDelivery = await deliverShadowEntry({ ...r, committed_sha256: null });
  assert.equal(danglingMarkerDelivery.outcome, "failed");
  assert.equal(danglingMarkerDelivery.reason_code, "outbox_file_invalid");
  await rm(committedPath);
  await writeFile(committedPath, markerBytes);

  // Hard-linked task lease file must fail closed in runtime_shadow source admission.
  const leaseDir = join(f.root, "goals", "goal-a", "task-leases");
  await mkdir(leaseDir, { recursive: true });
  const leasePath = join(leaseDir, "todo_linked.json");
  const leaseRecord = JSON.stringify({
    goal_id: "goal-a",
    todo_id: "todo_linked",
    status: "released",
    version: 1,
    lease_epoch: 1,
  });
  await writeFile(leasePath, leaseRecord, "utf8");
  const source = await sourceRequest(f, f.baseline);
  const leaseAlias = join(f.root, "lease-hardlink.json");
  await link(leasePath, leaseAlias);
  const inspected = await inspectCoordinationRuntimeShadow({
    ...source,
    schema_version: schemas.COORDINATION_RUNTIME_SHADOW_INSPECT_REQUEST_SCHEMA,
  });
  assert.equal(inspected.status, "failed");
  assert.equal(inspected.reason_code, "source_lease_inventory_invalid");
  await rm(leaseAlias);
});

test("markerless shadow delivery rejects symlinked primary state file instead of treating dangling symlink as abandoned", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink enforcement");
    return;
  }
  const f = await fixture(t);
  const request = await pendingEntry(
    f,
    1,
    { handoff_mode: "hard_lease", todos: [todo()] },
    { marker: false },
  );
  const r = entrySelection(request);
  const before = await f.store.loadAuthority();
  await rm(f.statePath);
  await symlink(join(f.root, "missing-state.md"), f.statePath);
  const result = await deliverShadowEntry(r);
  assert.equal(result.outcome, "failed");
  assert.equal(result.reason_code, "source_transaction_unproved");
  assert.deepEqual(await f.store.loadAuthority(), before);
});
