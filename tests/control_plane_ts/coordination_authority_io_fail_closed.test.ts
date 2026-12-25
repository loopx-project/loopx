import assert from "node:assert/strict";
import { linkSync } from "node:fs";
import { lstat, mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test, { type TestContext } from "node:test";

import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {
  legacyCoordinationWriterFencePath,
  loadLegacyCoordinationWriterFence,
} from "../../loopx/control_plane/coordination/legacy_writer_fence.ts";
import {
  LocalAuthorityProviderOpenError,
  localAuthorityProviderPaths,
  openLocalAuthorityStoreHandle,
  selectLocalAuthorityTarget,
} from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import { sqliteAuthorityPath } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";

async function workspace(t: TestContext): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), "loopx-coord-io-fail-closed-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}

function linkOrSkip(t: TestContext, existing: string, path: string): void {
  try {
    linkSync(existing, path);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "EPERM" || code === "ENOTSUP" || code === "EOPNOTSUPP" || code === "EXDEV" || code === "ENOSYS") {
      t.skip(`hard links are unavailable on this platform (${code})`);
    }
    throw error;
  }
}

async function symlinkOrSkip(t: TestContext, target: string, path: string): Promise<void> {
  try {
    await symlink(target, path);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "EPERM" || code === "ENOTSUP" || code === "EOPNOTSUPP" || code === "ENOSYS") {
      t.skip(`symbolic links are unavailable on this platform (${code})`);
    }
    throw error;
  }
}

test("legacy writer fence fails closed on dangling symlink, live symlink, hard link, and oversized file", async (t) => {
  const root = await workspace(t);
  const goalId = "fence-fail-closed-goal";
  const fencePath = legacyCoordinationWriterFencePath(root, goalId);
  await mkdir(dirname(fencePath), { recursive: true });

  // Dangling symlink must fail closed rather than returning status="missing".
  await symlinkOrSkip(t, join(root, "absent-fence.json"), fencePath);
  const dangling = await loadLegacyCoordinationWriterFence(root, goalId);
  assert.equal(dangling.status, "failed");
  if (dangling.status !== "failed") return;
  assert.equal(dangling.reason_code, "legacy_writer_fence_read_failed");
  assert.match(dangling.reason, /symbolic link/);
  await rm(fencePath);

  // Live symlink pointing to an external file must fail closed.
  const outside = join(root, "outside-fence.json");
  await writeFile(outside, JSON.stringify({ goal_id: goalId }), "utf8");
  await symlinkOrSkip(t, outside, fencePath);
  const live = await loadLegacyCoordinationWriterFence(root, goalId);
  assert.equal(live.status, "failed");
  if (live.status !== "failed") return;
  assert.equal(live.reason_code, "legacy_writer_fence_read_failed");
  assert.match(live.reason, /symbolic link/);
  await rm(fencePath);

  // Hard link must fail closed.
  linkOrSkip(t, outside, fencePath);
  const hard = await loadLegacyCoordinationWriterFence(root, goalId);
  assert.equal(hard.status, "failed");
  if (hard.status !== "failed") return;
  assert.equal(hard.reason_code, "legacy_writer_fence_read_failed");
  assert.match(hard.reason, /hard link/);
  await rm(fencePath);

  // Oversized fence file (>64 KiB) must fail closed without parsing unbounded bytes.
  await writeFile(fencePath, JSON.stringify({ goal_id: goalId, pad: "x".repeat(70 * 1024) }), "utf8");
  const big = await loadLegacyCoordinationWriterFence(root, goalId);
  assert.equal(big.status, "failed");
  if (big.status !== "failed") return;
  assert.equal(big.reason_code, "legacy_writer_fence_read_failed");
  assert.match(big.reason, /maximum size/);
});

test("provider selector fails closed on dangling/live symlink, hard link, oversized selector, and unsafe store paths", async (t) => {
  const root = await workspace(t);
  const goalId = "provider-fail-closed-goal";
  const paths = localAuthorityProviderPaths(root, goalId);
  await mkdir(dirname(paths.marker), { recursive: true });

  // Dangling symlink at provider marker must not fall back to FileAuthorityStore.
  await symlinkOrSkip(t, join(root, "missing-marker.json"), paths.marker);
  await assert.rejects(
    () => openLocalAuthorityStoreHandle(root, goalId),
    (error: unknown) =>
      error instanceof LocalAuthorityProviderOpenError &&
      error.reasonCode === "local_authority_selector_unavailable",
  );
  // selectLocalAuthorityTarget must also fail closed instead of overwriting the dangling symlink.
  await assert.rejects(
    () => selectLocalAuthorityTarget(root, goalId, "sqlite", true),
    /symbolic link/,
  );
  assert.equal((await lstat(paths.marker)).isSymbolicLink(), true);
  await rm(paths.marker);

  // Live symlink and hard link at provider marker must fail closed.
  const externalMarker = join(root, "external-marker.json");
  await writeFile(
    externalMarker,
    JSON.stringify({
      schema_version: "loopx_local_authority_provider_v0",
      provider: "file",
      goal_id: goalId,
      store_identity: "file:0123456789abcdef0123456789abcdef",
    }),
    "utf8",
  );
  await symlinkOrSkip(t, externalMarker, paths.marker);
  await assert.rejects(
    () => openLocalAuthorityStoreHandle(root, goalId),
    (error: unknown) =>
      error instanceof LocalAuthorityProviderOpenError &&
      error.reasonCode === "local_authority_selector_unavailable",
  );
  await rm(paths.marker);

  linkOrSkip(t, externalMarker, paths.marker);
  await assert.rejects(
    () => openLocalAuthorityStoreHandle(root, goalId),
    (error: unknown) =>
      error instanceof LocalAuthorityProviderOpenError &&
      error.reasonCode === "local_authority_selector_unavailable",
  );
  await rm(paths.marker);

  // Oversized selector (>64 KiB) must fail closed.
  await writeFile(paths.marker, JSON.stringify({ pad: "y".repeat(70 * 1024) }), "utf8");
  await assert.rejects(
    () => openLocalAuthorityStoreHandle(root, goalId),
    (error: unknown) =>
      error instanceof LocalAuthorityProviderOpenError &&
      error.reasonCode === "local_authority_selector_unavailable",
  );
  await rm(paths.marker);

  // Missing selector with a dangling symlink at SQLite DB path must fail closed (no File fallback).
  const sqliteDbPath = sqliteAuthorityPath(paths.sqlite, goalId);
  await mkdir(dirname(sqliteDbPath), { recursive: true });
  await symlinkOrSkip(t, join(root, "missing-sqlite.db"), sqliteDbPath);
  await assert.rejects(
    () => openLocalAuthorityStoreHandle(root, goalId),
    (error: unknown) =>
      error instanceof LocalAuthorityProviderOpenError &&
      error.reasonCode === "local_authority_selector_unavailable",
  );
  await rm(sqliteDbPath);

  // Selected File authority whose store.path is a symlink must fail openSelectedLocal.
  await mkdir(paths.file, { recursive: true });
  const fileStore = new FileAuthorityStore(paths.file, goalId);
  const storeIdResult = await fileStore.storeIdentity();
  assert.equal(storeIdResult.status, "available");
  if (storeIdResult.status !== "available") return;
  await writeFile(
    paths.marker,
    JSON.stringify({
      schema_version: "loopx_local_authority_provider_v0",
      provider: "file",
      goal_id: goalId,
      store_identity: storeIdResult.store_identity,
    }),
    "utf8",
  );
  const externalDoc = join(root, "external-doc.json");
  await writeFile(externalDoc, "{}", "utf8");
  await symlinkOrSkip(t, externalDoc, fileStore.path);
  await assert.rejects(
    () => openLocalAuthorityStoreHandle(root, goalId),
    (error: unknown) =>
      error instanceof LocalAuthorityProviderOpenError &&
      error.reasonCode === "local_authority_provider_open_failed",
  );
});

test("FileAuthorityStore fails closed on symlinked, hard-linked, or oversized identity and authority document paths", async (t) => {
  const root = await workspace(t);
  const storeDir = join(root, "file-v0");
  await mkdir(storeDir, { recursive: true });
  const goalId = "file-store-fail-closed-goal";
  const store = new FileAuthorityStore(storeDir, goalId);

  // Dangling symlink at identityPath must NOT be treated as missing or overwritten.
  const missingTarget = join(root, "missing-id");
  await symlinkOrSkip(t, missingTarget, store.identityPath);
  const idDangling = await store.storeIdentity();
  assert.equal(idDangling.status, "unavailable");
  assert.equal((await lstat(store.identityPath)).isSymbolicLink(), true);
  await assert.rejects(lstat(missingTarget), { code: "ENOENT" });
  await rm(store.identityPath);

  // Hard link at identityPath must fail closed without reading the shared inode.
  const externalId = join(root, "external-id");
  await writeFile(externalId, "file:0123456789abcdef0123456789abcdef", "utf8");
  linkOrSkip(t, externalId, store.identityPath);
  const idHard = await store.storeIdentity();
  assert.equal(idHard.status, "unavailable");
  await rm(store.identityPath);

  // Oversized identity file (>256 bytes) must fail closed.
  await writeFile(store.identityPath, "a".repeat(512), "utf8");
  const idBig = await store.storeIdentity();
  assert.equal(idBig.status, "unavailable");
  await rm(store.identityPath);

  // Create a genuine identity, then test dangling/live symlink and hard link at store.path.
  const createdId = await store.storeIdentity();
  assert.equal(createdId.status, "available");

  await symlinkOrSkip(t, join(root, "missing-doc.json"), store.path);
  const docDangling = await store.loadAuthority();
  assert.equal(docDangling.status, "unavailable");
  assert.equal((await lstat(store.path)).isSymbolicLink(), true);
  await rm(store.path);

  const externalDoc = join(root, "outside-doc.json");
  await writeFile(externalDoc, '{"forged":true}', "utf8");
  await symlinkOrSkip(t, externalDoc, store.path);
  const docLive = await store.loadAuthority();
  assert.equal(docLive.status, "unavailable");
  assert.equal(await readFile(externalDoc, "utf8"), '{"forged":true}');
  await rm(store.path);

  linkOrSkip(t, externalDoc, store.path);
  const docHard = await store.loadAuthority();
  assert.equal(docHard.status, "unavailable");
  assert.equal((await lstat(store.path)).nlink, 2);
});
