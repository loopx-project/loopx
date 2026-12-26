import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { chmod, link, lstat, mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  ControlPlaneRegularFileError,
  readExclusiveRegularFile,
  readExclusiveRegularFileSync,
  readExclusiveRegularText,
} from "../../loopx/control_plane/control_plane_regular_file_io.ts";
import { agentCapabilityMemory } from "../../loopx/control_plane/agents/capability_memory.ts";
import { retireRuntime } from "../../loopx/control_plane/effect_runtime_compile_cache.ts";
import { captureConfigurationBackup, restoreConfigurationBackup } from "../../loopx/control_plane/configuration_backup.ts";
import { auditStateRecoveryOwners, verifyStateRecoveryManifest } from "../../loopx/control_plane/state_recovery.ts";
import {
  releaseOutOfTreeSeal,
  freezeOutOfTreeSeal,
  verifyOutOfTreeSeal,
} from "../../loopx/control_plane/verify_tree/out_of_tree_seal.ts";

test("control_plane_regular_file_io async and sync readers fail closed on symlinks, hard links, dirs, and oversized files", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "loopx-cp-regio-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  assert.equal(await readExclusiveRegularFile(join(dir, "absent.json"), { optional: true }), null);

  const regular = join(dir, "regular.json");
  await writeFile(regular, '{"ok":true}', "utf8");
  assert.equal(await readExclusiveRegularText(regular), '{"ok":true}');
  assert.equal(readExclusiveRegularFileSync(regular).toString("utf8"), '{"ok":true}');

  await assert.rejects(
    readExclusiveRegularFile(regular, { maxBytes: 4 }),
    (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "too_large",
  );
  assert.throws(
    () => readExclusiveRegularFileSync(regular, { maxBytes: 4 }),
    (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "too_large",
  );

  const subdir = join(dir, "subdir");
  await mkdir(subdir);
  await assert.rejects(
    readExclusiveRegularFile(subdir, { optional: true }),
    (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "not_regular",
  );
  assert.throws(
    () => readExclusiveRegularFileSync(subdir),
    (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "not_regular",
  );

  if (process.platform !== "win32") {
    const liveLink = join(dir, "live-link.json");
    await symlink(regular, liveLink);
    await assert.rejects(
      readExclusiveRegularFile(liveLink, { optional: true }),
      (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "symlink",
    );
    assert.throws(
      () => readExclusiveRegularFileSync(liveLink),
      (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "symlink",
    );

    const danglingLink = join(dir, "dangling-link.json");
    await symlink(join(dir, "missing.json"), danglingLink);
    await assert.rejects(
      readExclusiveRegularFile(danglingLink, { optional: true }),
      (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "symlink",
    );
    assert.throws(
      () => readExclusiveRegularFileSync(danglingLink),
      (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "symlink",
    );

    const alias = join(dir, "hardlink.json");
    await link(regular, alias);
    await assert.rejects(
      readExclusiveRegularFile(regular, { optional: true }),
      (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "hard_link",
    );
    assert.throws(
      () => readExclusiveRegularFileSync(regular),
      (error: unknown) => error instanceof ControlPlaneRegularFileError && error.kind === "hard_link",
    );
    assert.equal(await readExclusiveRegularText(regular, { allowHardLinks: true }), '{"ok":true}');
    assert.equal(readExclusiveRegularFileSync(regular, { allowHardLinks: true }).toString("utf8"), '{"ok":true}');
    await rm(alias);
  }
});

test("out_of_tree_seal detects dangling symlink root/manifest and hard-linked manifest or isolated_copy holdout file", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink, mode, and hard-link enforcement");
    return;
  }
  const base = await mkdtemp(join(tmpdir(), "loopx-seal-io-"));
  const sourceDir = join(base, "source");
  const sealRootDir = join(base, "seals");
  const workspaceDir = join(base, "workspace");
  await mkdir(sourceDir, { recursive: true });
  await mkdir(sealRootDir, { recursive: true });
  await mkdir(workspaceDir, { recursive: true });
  let sealedRootToRelease: string | null = null;
  t.after(async () => {
    if (sealedRootToRelease !== null) releaseOutOfTreeSeal(sealedRootToRelease);
    await chmod(base, 0o700).catch(() => {});
    await rm(base, { recursive: true, force: true });
  });

  // Writable source triggers isolated_copy strategy.
  await writeFile(join(sourceDir, "case.json"), '{"expected":42}\n', { mode: 0o644 });
  const manifest = freezeOutOfTreeSeal({
    sealId: "seal-io-check",
    sourceRoot: sourceDir,
    relativePaths: ["case.json"],
    sealDestinationRoot: sealRootDir,
    solverWritableRoot: workspaceDir,
    linkMode: "hardlink_or_copy",
  });
  sealedRootToRelease = manifest.sealed_root;

  assert.equal(verifyOutOfTreeSeal(manifest, { solverWritableRoot: workspaceDir }).ok, true);

  // Hard-linking an isolated_copy sealed file must be flagged as a violation.
  const isolatedCopyAlias = join(base, "isolated-alias.json");
  await link(join(manifest.sealed_root, "case.json"), isolatedCopyAlias);
  const hardLinkResult = verifyOutOfTreeSeal(manifest, { solverWritableRoot: workspaceDir });
  assert.equal(hardLinkResult.ok, false);
  assert.ok(hardLinkResult.violations.some((v) => v.includes("hard link")));
  await rm(isolatedCopyAlias);

  // Hard-linking .seal_manifest.json must be flagged as a violation.
  const manifestAlias = join(base, "manifest-alias.json");
  await link(join(manifest.sealed_root, ".seal_manifest.json"), manifestAlias);
  const manifestHardLink = verifyOutOfTreeSeal(manifest, { solverWritableRoot: workspaceDir });
  assert.equal(manifestHardLink.ok, false);
  assert.ok(manifestHardLink.violations.some((v) => v.includes("hard-linked")));
  await rm(manifestAlias);

  // Dangling symlink at sealed_root must report symlink violation rather than merely missing.
  const danglingRoot = join(base, "dangling-seal-root");
  await symlink(join(base, "does-not-exist"), danglingRoot);
  const danglingResult = verifyOutOfTreeSeal({ ...manifest, sealed_root: danglingRoot });
  assert.equal(danglingResult.ok, false);
  assert.ok(danglingResult.violations.some((v) => v.includes("symlink")));
});

test("agentCapabilityMemory fails closed on dangling symlink, live symlink, and hard-linked scope state", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const root = await mkdtemp(join(tmpdir(), "loopx-capmem-io-"));
  t.after(() => rm(root, { recursive: true, force: true }));

  const scope = { registry: "/reg/a", goal_id: "goal-a", agent_id: "antigravity" };
  const key = createHash("sha256").update(JSON.stringify(scope)).digest("hex");
  const scopeDir = join(root, "agent-runtime-capabilities");
  await mkdir(scopeDir, { recursive: true });
  const scopeFile = join(scopeDir, `${key}.json`);
  const baseRequest = {
    schema_version: "agent_runtime_capability_request_v0",
    runtime_root: root,
    ...scope,
    registered_agents: ["antigravity"],
    available: [],
    unavailable: [],
    forget: [],
    execute: false,
  };

  // Dangling symlink must fail closed rather than silently reading as empty observations.
  await symlink(join(root, "missing-cap.json"), scopeFile);
  await assert.rejects(agentCapabilityMemory(baseRequest), ControlPlaneRegularFileError);

  // Live symlink must fail closed.
  const external = join(root, "external-cap.json");
  await writeFile(
    external,
    JSON.stringify({ schema_version: "agent_runtime_capabilities_v0", ...scope, observations: {} }),
    "utf8",
  );
  await rm(scopeFile);
  await symlink(external, scopeFile);
  await assert.rejects(agentCapabilityMemory(baseRequest), ControlPlaneRegularFileError);

  // Hard link must fail closed.
  await rm(scopeFile);
  await link(external, scopeFile);
  await assert.rejects(agentCapabilityMemory(baseRequest), ControlPlaneRegularFileError);
});

test("retireRuntime refuses to follow a symlinked or hard-linked locator file", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink/hard-link enforcement");
    return;
  }
  const dir = await mkdtemp(join(tmpdir(), "loopx-retire-io-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  const locator = {
    infoPath: join(dir, "runtime.info.json"),
    token: "locator-id-123",
    pid: process.pid,
    fingerprint: "fp-123",
  };
  const external = join(dir, "external.info.json");
  await writeFile(
    external,
    JSON.stringify({ token: locator.token, pid: locator.pid, fingerprint: locator.fingerprint }),
    "utf8",
  );

  // Symlinked locator must NOT be unlinked by retireRuntime.
  await symlink(external, locator.infoPath);
  await retireRuntime(locator);
  assert.equal((await lstat(locator.infoPath)).isSymbolicLink(), true);
  assert.equal((await readFile(external, "utf8")).includes("locator-id-123"), true);

  // Hard-linked locator must NOT be unlinked by retireRuntime.
  await rm(locator.infoPath);
  await link(external, locator.infoPath);
  await retireRuntime(locator);
  assert.equal((await lstat(locator.infoPath)).nlink, 2);
});

test("state_recovery audit rejects hard-linked configuration backup while configuration restore succeeds cleanly", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX hard-link enforcement");
    return;
  }
  const root = await realpath(await mkdtemp(join(tmpdir(), "loopx-recovery-io-")));
  t.after(() => rm(root, { recursive: true, force: true }));

  const captured = captureConfigurationBackup({
    data: { machine_configuration: null, goals: [] },
  });
  const destination = join(root, "restored-config");
  const restored = await restoreConfigurationBackup({
    backup: captured,
    expected_sha256: captured.sha256,
    destination,
    execute: true,
  });
  assert.equal(restored.status, "restored");

  const member = { archive_path: "configuration-backup.json", size_bytes: 1, sha256: "c".repeat(64) };
  const external = {
    schema_version: "loopx_state_backup_v0",
    ok: true,
    dry_run: false,
    execute_requested: true,
    backup_id: "fixture",
    execution: {
      archive_sha256: "a".repeat(64),
      archive_size_bytes: 500,
      file_members: [member],
      archive_to_logical_ratio: 0.5,
    },
  };
  const embedded = structuredClone(external) as Record<string, unknown>;
  const embExec = embedded.execution as Record<string, unknown>;
  embExec.archive_sha256 = null;
  embExec.archive_size_bytes = null;
  delete embExec.archive_to_logical_ratio;
  const verified = verifyStateRecoveryManifest({
    external_manifest: external,
    embedded_manifest: embedded,
    files: [member],
    archive_sha256: "a".repeat(64),
    archive_size_bytes: 500,
    external_manifest_sha256: "b".repeat(64),
    sqlite_member_count: 0,
  });
  assert.equal(verified.ok, true);

  const auditPayload = {
    verified,
    external_manifest: external,
    data_root: destination,
    sqlite_members: [],
    standalone_sqlite_members: [],
    authority_captures: [],
    measurements: {
      archive_bytes: 500,
      regular_file_bytes: 100,
      archive_processing_ms: 1,
      owner_read_ms: 0,
    },
  };

  // Positive control: exclusive regular configuration-backup.json audits as readable.
  const positiveAudit = await auditStateRecoveryOwners(auditPayload);
  assert.equal(positiveAudit.ok, true, JSON.stringify(positiveAudit));
  const positiveComponents = positiveAudit.components as Array<{ component_id: string; state: string; reason_code: string }>;
  assert.equal(positiveComponents.find((c) => c.component_id === "configuration")?.state, "readable");

  // Hard-linking configuration-backup.json inside the audit data_root must fail closed as unknown.
  const configPath = join(destination, "configuration-backup.json");
  const configAlias = join(root, "config-hardlink.json");
  await link(configPath, configAlias);

  const audited = await auditStateRecoveryOwners(auditPayload);
  assert.equal(audited.ok, true, JSON.stringify(audited));
  const components = audited.components as Array<{ component_id: string; state: string; reason_code: string }>;
  const configComp = components.find((c) => c.component_id === "configuration");
  assert.equal(configComp?.state, "unknown");
  assert.equal(configComp?.reason_code, "configuration_unavailable");
  await rm(configAlias);
});
