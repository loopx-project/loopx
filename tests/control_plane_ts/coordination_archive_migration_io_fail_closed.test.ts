import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { link, mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  ArchiveRegularFileError,
  hashExclusiveRegularFile,
  readExclusiveRegularFile,
  readExclusiveRegularText,
} from "../../loopx/control_plane/coordination/archive_regular_file_io.ts";
import { exportAuthorityArchive } from "../../loopx/control_plane/coordination/authority_archive.ts";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { manageLocalAuthorityArchive } from "../../loopx/control_plane/coordination/local_authority_archive.ts";
import { executeLocalArchiveAttempt } from "../../loopx/control_plane/coordination/local_archive_attempt.ts";
import { migrateFileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_migration.ts";
import { readRemoteAuthorityCa } from "../../loopx/control_plane/coordination/remote_authority_inspection.ts";
import { registryAuthoritySourceCheck } from "../../loopx/control_plane/coordination/authority_source.ts";
import { shadowManagementDirectory } from "../../loopx/control_plane/coordination/shadow_management.ts";
import {
  COLD_SOURCE_INSPECTION_REQUEST_SCHEMA,
  inspectColdCoordinationSource,
} from "../../loopx/control_plane/coordination/cold_source_inspection.ts";
import { localAuthorityProviderPaths } from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import { canonicalAuthoritySha256 } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import { fixture, sourceRequest } from "./shadow_file_fixture.ts";

const ARCHIVE_ADMIN_SCHEMA = "loopx_authority_archive_admin_request_v0";

test("archive_regular_file_io accepts regular files and rejects symlinks, hard links, dirs, and oversized files", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "loopx-arch-regio-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  assert.equal(await readExclusiveRegularFile(join(dir, "absent.json"), { optional: true }), null);
  assert.equal(await hashExclusiveRegularFile(join(dir, "absent.json"), { optional: true }), null);

  const regular = join(dir, "regular.json");
  await writeFile(regular, '{"ok":true}', "utf8");
  assert.equal(await readExclusiveRegularText(regular), '{"ok":true}');
  const expectedHex = createHash("sha256").update('{"ok":true}').digest("hex");
  assert.deepEqual(await hashExclusiveRegularFile(regular, { maxBytes: null }), {
    size: 11,
    sha256Hex: expectedHex,
  });

  await assert.rejects(
    readExclusiveRegularFile(regular, { maxBytes: 4 }),
    (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "too_large",
  );
  await assert.rejects(
    hashExclusiveRegularFile(regular, { maxBytes: 4 }),
    (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "too_large",
  );

  const subdir = join(dir, "subdir");
  await mkdir(subdir);
  await assert.rejects(
    readExclusiveRegularFile(subdir, { optional: true }),
    (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "not_regular",
  );

  if (process.platform !== "win32") {
    const liveLink = join(dir, "live-link.json");
    await symlink(regular, liveLink);
    await assert.rejects(
      readExclusiveRegularFile(liveLink, { optional: true }),
      (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "symlink",
    );

    const danglingLink = join(dir, "dangling-link.json");
    await symlink(join(dir, "missing.json"), danglingLink);
    await assert.rejects(
      readExclusiveRegularFile(danglingLink, { optional: true }),
      (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "symlink",
    );
    await assert.rejects(
      hashExclusiveRegularFile(danglingLink, { optional: true, maxBytes: null }),
      (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "symlink",
    );

    const alias = join(dir, "hardlink.json");
    await link(regular, alias);
    await assert.rejects(
      readExclusiveRegularFile(regular, { optional: true }),
      (error: unknown) => error instanceof ArchiveRegularFileError && error.kind === "hard_link",
    );
    assert.equal(await readExclusiveRegularText(regular, { allowHardLinks: true }), '{"ok":true}');
    await rm(alias);
  }
});

test("local_authority_archive fails closed on symlinked, dangling-symlinked, and hard-linked restore metadata", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const root = await mkdtemp(join(tmpdir(), "loopx-arch-meta-"));
  t.after(() => rm(root, { recursive: true, force: true }));

  const source = new FileAuthorityStore(join(root, "source"), "goal");
  await source.commitAuthority({
    operation_id: "op-1",
    expected_provider_revision: null,
    next_projection: { goal_id: "goal", todos: [], leases: [] },
    events: [],
    receipts: [],
  });
  const archive = join(root, "archive.jsonl");
  const exported = await exportAuthorityArchive(source, "goal", archive);
  const destination = join(root, "destination");
  const restore = await manageLocalAuthorityArchive({
    schema_version: ARCHIVE_ADMIN_SCHEMA,
    action: "restore",
    goal_id: "goal",
    archive,
    archive_sha256: exported.archive_sha256,
    provider: "file",
    destination,
    execute: true,
  });
  assert.equal(restore.status, "restored");

  const receiptRequest = {
    schema_version: ARCHIVE_ADMIN_SCHEMA,
    action: "restore-receipt",
    goal_id: "goal",
    destination,
    provider: "file",
    archive_sha256: exported.archive_sha256,
  };
  const bindingPath = join(destination, "restore-binding.json");
  const receiptPath = join(destination, "verified-restore.json");
  const bindingBytes = await readFile(bindingPath);
  const receiptBytes = await readFile(receiptPath);

  // Dangling symlink at verified-restore.json must NOT return receipt_missing.
  await rm(receiptPath);
  await symlink(join(root, "missing-receipt.json"), receiptPath);
  assert.equal((await manageLocalAuthorityArchive(receiptRequest)).status, "failed");

  // Live symlink at verified-restore.json must fail closed.
  const externalReceipt = join(root, "external-receipt.json");
  await writeFile(externalReceipt, receiptBytes);
  await rm(receiptPath);
  await symlink(externalReceipt, receiptPath);
  assert.equal((await manageLocalAuthorityArchive(receiptRequest)).status, "failed");

  // Hard-linked verified-restore.json must fail closed.
  await rm(receiptPath);
  await link(externalReceipt, receiptPath);
  assert.equal((await manageLocalAuthorityArchive(receiptRequest)).status, "failed");
  await rm(receiptPath);
  await writeFile(receiptPath, receiptBytes);

  // Live symlink and hard link at restore-binding.json must fail closed in restore-receipt and audit.
  const externalBinding = join(root, "external-binding.json");
  await writeFile(externalBinding, bindingBytes);
  await rm(bindingPath);
  await symlink(externalBinding, bindingPath);
  assert.equal((await manageLocalAuthorityArchive(receiptRequest)).status, "failed");
  assert.equal(
    (await manageLocalAuthorityArchive({
      schema_version: ARCHIVE_ADMIN_SCHEMA,
      action: "audit",
      goal_id: "goal",
      archive,
      archive_sha256: exported.archive_sha256,
      destination,
      allow_newer_head: false,
    })).status,
    "failed",
  );

  await rm(bindingPath);
  await link(externalBinding, bindingPath);
  assert.equal((await manageLocalAuthorityArchive(receiptRequest)).status, "failed");
});

test("local_archive_attempt fails closed on dangling symlink, live symlink, and hard link at attempt slot", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const root = await mkdtemp(join(tmpdir(), "loopx-arch-attempt-"));
  t.after(() => rm(root, { recursive: true, force: true }));

  const store = new FileAuthorityStore(join(root, "store"), "goal-a");
  await store.commitAuthority({
    operation_id: "seed",
    expected_provider_revision: null,
    next_projection: { goal_id: "goal-a", todos: [], leases: [] },
    events: [],
    receipts: [],
  });
  const slotDir = shadowManagementDirectory(root, "goal-a");
  await mkdir(slotDir, { recursive: true });
  const slotPath = join(slotDir, "archive-agent.json");
  const input = {
    goal_id: "goal-a",
    role: "agent" as const,
    max_active_done: 10,
    operation_id: "archive:test",
    dry_run: false,
    now: new Date(),
  };

  // Dangling symlink must fail closed rather than looking like an absent attempt slot.
  await symlink(join(root, "missing-slot.json"), slotPath);
  await assert.rejects(executeLocalArchiveAttempt(store, root, input), ArchiveRegularFileError);

  // Hard-linked attempt slot must fail closed.
  const external = join(root, "external-slot.json");
  await writeFile(
    external,
    JSON.stringify({
      schema_version: "loopx_local_todo_archive_attempt_v0",
      goal_id: "goal-a",
      role: "agent",
      attempt: null,
    }),
  );
  await rm(slotPath);
  await link(external, slotPath);
  await assert.rejects(executeLocalArchiveAttempt(store, root, input), ArchiveRegularFileError);
});

test("file_authority_migration fails closed on dangling symlink and hard link at store and identity paths", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const dir = await mkdtemp(join(tmpdir(), "loopx-file-mig-io-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  const store = new FileAuthorityStore(dir, "goal-a");
  await store.commitAuthority({
    operation_id: "seed",
    expected_provider_revision: null,
    next_projection: { goal_id: "goal-a", todos: [], leases: [] },
    events: [],
    receipts: [],
  });

  // Hard-linked store file must fail closed.
  const storeAlias = join(dir, "store-hardlink.json");
  await link(store.path, storeAlias);
  await assert.rejects(migrateFileAuthorityStore(dir, "goal-a", false), ArchiveRegularFileError);
  await rm(storeAlias);

  // Hard-linked store identity must fail closed.
  const idAlias = join(dir, "identity-hardlink");
  await link(store.identityPath, idAlias);
  await assert.rejects(migrateFileAuthorityStore(dir, "goal-a", false), ArchiveRegularFileError);
  await rm(idAlias);

  // Dangling symlink at store path must fail closed rather than returning { status: "missing" }.
  await rm(store.path);
  await symlink(join(dir, "missing-store.json"), store.path);
  await assert.rejects(migrateFileAuthorityStore(dir, "goal-a", false), ArchiveRegularFileError);
});

test("readRemoteAuthorityCa and registryAuthoritySourceCheck fail closed on symlinks and invalid files", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink enforcement");
    return;
  }
  const dir = await mkdtemp(join(tmpdir(), "loopx-ca-reg-io-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  const caFile = join(dir, "ca.pem");
  await writeFile(caFile, "-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n", "utf8");
  assert.ok((await readRemoteAuthorityCa(caFile))!.length > 0);

  const caLink = join(dir, "ca-link.pem");
  await symlink(caFile, caLink);
  await assert.rejects(readRemoteAuthorityCa(caLink), ArchiveRegularFileError);

  const caDangling = join(dir, "ca-dangling.pem");
  await symlink(join(dir, "missing.pem"), caDangling);
  await assert.rejects(readRemoteAuthorityCa(caDangling), ArchiveRegularFileError);

  const emptyCa = join(dir, "empty.pem");
  await writeFile(emptyCa, "");
  await assert.rejects(readRemoteAuthorityCa(emptyCa), TypeError);

  const hugeCa = join(dir, "huge.pem");
  await writeFile(hugeCa, "x".repeat(64 * 1024 + 1));
  await assert.rejects(readRemoteAuthorityCa(hugeCa), ArchiveRegularFileError);

  const regFile = join(dir, "registry.json");
  const regBytes = Buffer.from('{"goals":[]}', "utf8");
  await writeFile(regFile, regBytes);
  const regSha = createHash("sha256").update(regBytes).digest("hex");
  const checkRegular = registryAuthoritySourceCheck(
    { registry_source: { path: regFile, sha256: regSha } },
    true,
  );
  assert.equal(await checkRegular(), true);

  const regLink = join(dir, "registry-link.json");
  await symlink(regFile, regLink);
  const checkSymlink = registryAuthoritySourceCheck(
    { registry_source: { path: regLink, sha256: regSha } },
    true,
  );
  assert.equal(await checkSymlink(), false);
});

test("local_authority_migration readback and cold_source_inspection fail closed on dangling/hard-linked markers", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const f = await fixture(t);
  const source = await sourceRequest(f, f.baseline);

  // Dangling symlink at provider selector marker must fail closed in cold_source_inspection.
  const paths = localAuthorityProviderPaths(f.root, "goal-a");
  await mkdir(join(paths.marker, ".."), { recursive: true });
  await symlink(join(f.root, "missing-provider.json"), paths.marker);
  const inspected = await inspectColdCoordinationSource({
    ...source,
    schema_version: COLD_SOURCE_INSPECTION_REQUEST_SCHEMA,
  });
  assert.equal(inspected.status, "failed");
  assert.equal(inspected.reason_code, "cold_source_canonical_authority_present");
  await rm(paths.marker);

  // Dangling symlink at migration recovery.json fails closed in migration-readback.
  const plan = {
    schema_version: "loopx_local_authority_migration_plan_v0",
    plan_id: "11111111-1111-4111-8111-111111111111",
    runtime_root: f.root,
    goal_id: "goal-a",
    target_provider: "sqlite",
    source: {
      provider: "file",
      store_identity: `file:${"a".repeat(32)}`,
      provider_revision: `file:1:${"b".repeat(24)}`,
      cursor: "1",
      projection_sha256: "c".repeat(64),
      fence_sha256: "d".repeat(64),
    },
  };
  const planPath = join(f.root, "migration-plan.json");
  await writeFile(planPath, JSON.stringify(plan), "utf8");
  const digest = canonicalAuthoritySha256(plan);
  const recoveryDir = join(f.root, "authority-transition", "local-provider", digest);
  await mkdir(recoveryDir, { recursive: true });
  await symlink(join(f.root, "missing-recovery.json"), join(recoveryDir, "recovery.json"));
  const readback = await manageLocalAuthorityArchive({
    schema_version: ARCHIVE_ADMIN_SCHEMA,
    action: "migration-readback",
    runtime_root: f.root,
    goal_id: "goal-a",
    plan: planPath,
    plan_sha256: digest,
  });
  assert.equal(readback.status, "failed");
});
