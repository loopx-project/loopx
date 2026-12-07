import assert from "node:assert/strict";
import childProcess from "node:child_process";
import fs, { chmodSync, existsSync, linkSync, mkdirSync, readFileSync, realpathSync, renameSync, statSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import test from "node:test";

import {
  acquireSqliteAuthorityHandle,
  closeSqliteAuthorityHandles,
  configureSqliteAuthorityPool,
  resetSqliteAuthorityPool,
  sqliteAuthorityPoolStats,
} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {
  SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES,
  SqliteAuthorityStore,
} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { sqliteAuthorityRuntime } from "../../loopx/control_plane/coordination/sqlite_runtime.ts";
import { authorityStoreCommitFixture } from "./authority_store_conformance.ts";

async function tempDir(t: test.TestContext, prefix = "sqlite-harden-"): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), prefix));
  t.after(async () => {
    resetSqliteAuthorityPool();
    await rm(dir, { recursive: true, force: true });
  });
  return dir;
}

test("authority write handles enforce retained WAL limit, memory temp_store, baseline checkpoint sync, disable extensions, and honor changed limits on pooled reuse", async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  const store = new SqliteAuthorityStore(dir, "pragma-hardening-goal");
  const committed = await store.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(committed.status, "applied");
  if (committed.status !== "applied") return;

  const rw = acquireSqliteAuthorityHandle(store.path, "rw", () => {
    throw new Error("expected pooled rw handle");
  });
  assert.ok(rw && rw.reused);
  try {
    assert.equal(
      Number(rw.db.prepare("PRAGMA journal_size_limit").get()?.journal_size_limit),
      SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES,
    );
    assert.equal(Number(rw.db.prepare("PRAGMA temp_store").get()?.temp_store), 2);
    assert.equal(Number(rw.db.prepare("PRAGMA checkpoint_fullfsync").get()?.checkpoint_fullfsync), 0);
    assert.equal(Number(rw.db.prepare("PRAGMA synchronous").get()?.synchronous), 2);
    assert.throws(() => rw.db.enableLoadExtension(true));
  } finally {
    rw.release(true);
  }

  // Opening the same database through a second store configured with a smaller journalSizeLimitBytes
  // must reapply the PRAGMA on the reused pooled handle.
  const customLimit = 64 * 1024;
  const customStore = new SqliteAuthorityStore(dir, "pragma-hardening-goal", {
    existingOnly: true,
    journalSizeLimitBytes: customLimit,
  });
  const second = await customStore.commitAuthority(
    authorityStoreCommitFixture(committed.provider_revision, "custom-limit-op", 2, 2),
  );
  assert.equal(second.status, "applied");
  if (second.status !== "applied") return;

  const rwAfterCustom = acquireSqliteAuthorityHandle(store.path, "rw", () => {
    throw new Error("expected pooled rw handle");
  });
  assert.ok(rwAfterCustom && rwAfterCustom.reused);
  try {
    assert.equal(
      Number(rwAfterCustom.db.prepare("PRAGMA journal_size_limit").get()?.journal_size_limit),
      customLimit,
    );
  } finally {
    rwAfterCustom.release(true);
  }

  // Alternating back to the default store must restore the default limit without reopening the handle.
  const third = await store.commitAuthority(
    authorityStoreCommitFixture(second.provider_revision, "default-limit-restored-op", 3, 3),
  );
  assert.equal(third.status, "applied");
  const rwAfterDefault = acquireSqliteAuthorityHandle(store.path, "rw", () => {
    throw new Error("expected pooled rw handle");
  });
  assert.ok(rwAfterDefault && rwAfterDefault.reused);
  try {
    assert.equal(
      Number(rwAfterDefault.db.prepare("PRAGMA journal_size_limit").get()?.journal_size_limit),
      SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES,
    );
  } finally {
    rwAfterDefault.release(true);
  }
  assert.equal(sqliteAuthorityPoolStats().misses, 1, "alternating limits must reuse the single pooled rw handle");

  // Limits outside the safely representable integer range (e.g. 1e21 -> scientific notation) must fail fast.
  for (const invalidLimit of [-1, Number.NaN, Number.POSITIVE_INFINITY, 1e21, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(
      () => new SqliteAuthorityStore(dir, "pragma-hardening-goal", { journalSizeLimitBytes: invalidLimit }),
      RangeError,
      `expected RangeError for journalSizeLimitBytes=${String(invalidLimit)}`,
    );
  }

  assert.equal((await store.loadAuthority()).status, "loaded");
  const ro = acquireSqliteAuthorityHandle(store.path, "ro", () => {
    throw new Error("expected pooled ro handle");
  });
  assert.ok(ro && ro.reused);
  try {
    assert.equal(Number(ro.db.prepare("PRAGMA query_only").get()?.query_only), 1);
    assert.equal(Number(ro.db.prepare("PRAGMA temp_store").get()?.temp_store), 2);
    assert.throws(() => ro.db.enableLoadExtension(true));
  } finally {
    ro.release(true);
  }
});

test("journal_size_limit truncates retained WAL on disk once WAL resets after checkpoint", async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  const limitBytes = 64 * 1024;
  const store = new SqliteAuthorityStore(dir, "retained-wal-reset-goal", {
    journalSizeLimitBytes: limitBytes,
  });
  const seed = await store.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(seed.status, "applied");
  if (seed.status !== "applied") return;

  // Pin a reader so live WAL grows well beyond limitBytes (demonstrating journal_size_limit is a retention limit).
  const { driver } = sqliteAuthorityRuntime();
  const pinnedReader = new driver.DatabaseSync(store.path, { readOnly: true, allowExtension: false });
  try {
    pinnedReader.exec("BEGIN");
    pinnedReader.prepare("SELECT cursor FROM head WHERE singleton = 1").get();

    const big = authorityStoreCommitFixture(seed.provider_revision, "big-write", 2, 2);
    big.next_projection = { ...big.next_projection, bulk: "z".repeat(280_000) };
    const appliedBig = await store.commitAuthority(big);
    assert.equal(appliedBig.status, "applied");
    if (appliedBig.status !== "applied") return;

    const liveWalBytes = statSync(`${store.path}-wal`).size;
    assert.ok(liveWalBytes > limitBytes * 4, `expected live pinned -wal > ${limitBytes * 4}, saw ${liveWalBytes}`);

    pinnedReader.exec("ROLLBACK");
    pinnedReader.close();

    // Checkpoint all frames on the pooled handle, then commit a small write that resets the WAL back to frame 0.
    const rw = acquireSqliteAuthorityHandle(store.path, "rw", () => {
      throw new Error("expected pooled rw handle");
    })!;
    try {
      const ckpt = rw.db.prepare("PRAGMA wal_checkpoint(PASSIVE)").get() as { log: number; checkpointed: number };
      assert.equal(ckpt.checkpointed, ckpt.log);
    } finally {
      rw.release(true);
    }

    const afterReset = await store.commitAuthority(
      authorityStoreCommitFixture(appliedBig.provider_revision, "post-reset", 3, 3),
    );
    assert.equal(afterReset.status, "applied");

    const retainedWalBytes = statSync(`${store.path}-wal`).size;
    assert.ok(
      retainedWalBytes <= limitBytes,
      `expected retained -wal to truncate to <= ${limitBytes} after WAL reset, saw ${retainedWalBytes}`,
    );
  } finally {
    try {
      if (pinnedReader.isOpen !== false) pinnedReader.close();
    } catch {
      // already closed
    }
  }
});

test("POSIX permission tightening strips group/world bits without making 0400 read-only DB writable or touching rejected incarnations", async t => {
  if (process.platform === "win32") {
    t.skip("POSIX file mode checks do not apply on Windows");
    return;
  }
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 0: initialization-only storeIdentity() (no commitAuthority yet) must already leave .sqlite/-wal/-shm at 0600.
  const initOnlyStore = new SqliteAuthorityStore(dir, "perms-init-only-goal");
  const initIdentity = await initOnlyStore.storeIdentity();
  assert.equal(initIdentity.status, "available");
  assert.equal(existsSync(`${initOnlyStore.path}-wal`), true, "expected -wal created on initialization COMMIT");
  for (const target of [initOnlyStore.path, `${initOnlyStore.path}-wal`, `${initOnlyStore.path}-shm`]) {
    if (!existsSync(target)) continue;
    assert.equal(statSync(target).mode & 0o777, 0o600, `expected initial 0600 after storeIdentity on ${target}`);
  }
  closeSqliteAuthorityHandles(initOnlyStore.path);

  // Case A (P1 regression): a 0400 read-only DB must preserve 0400 and reject repeated writes when unprivileged.
  const roStore = new SqliteAuthorityStore(dir, "perms-readonly-goal");
  const roSeed = await roStore.commitAuthority(authorityStoreCommitFixture(null, "ro-seed", 1, 1));
  assert.equal(roSeed.status, "applied");
  if (roSeed.status !== "applied") return;
  for (const target of [roStore.path, `${roStore.path}-wal`, `${roStore.path}-shm`]) {
    if (!existsSync(target)) continue;
    assert.equal(statSync(target).mode & 0o777, 0o600, `expected initial 0600 on ${target}`);
  }
  closeSqliteAuthorityHandles(roStore.path);
  chmodSync(roStore.path, 0o400);
  t.after(() => {
    for (const target of [roStore.path, `${roStore.path}-wal`, `${roStore.path}-shm`]) {
      try {
        if (existsSync(target)) chmodSync(target, 0o600);
      } catch {
        // cleanup best-effort
      }
    }
  });
  const selectedReadOnly = new SqliteAuthorityStore(dir, "perms-readonly-goal", { existingOnly: true });
  const fail1 = await selectedReadOnly.commitAuthority(
    authorityStoreCommitFixture(roSeed.provider_revision, "ro-attempt-1", 2, 2),
  );
  assert.equal(statSync(roStore.path).mode & 0o777, 0o400, "write attempt must not add owner-write permission");
  if (typeof process.getuid !== "function" || process.getuid() !== 0) {
    assert.notEqual(fail1.status, "applied", "first write to 0400 DB must fail for non-root user");
    const fail2 = await selectedReadOnly.commitAuthority(
      authorityStoreCommitFixture(roSeed.provider_revision, "ro-attempt-2", 2, 2),
    );
    assert.notEqual(fail2.status, "applied", "retry write to 0400 DB must still fail");
    assert.equal(statSync(roStore.path).mode & 0o777, 0o400);
  }

  // Case B (P2 regression): rejected wrong-incarnation write on a clean 0644 DB must fail on identity()
  // without altering the existing file's permissions.
  const idStore = new SqliteAuthorityStore(dir, "perms-identity-goal");
  const idSeed = await idStore.commitAuthority(authorityStoreCommitFixture(null, "id-seed", 1, 1));
  assert.equal(idSeed.status, "applied");
  if (idSeed.status !== "applied") return;
  closeSqliteAuthorityHandles(idStore.path);
  chmodSync(idStore.path, 0o644);
  const wrongIncarnation = new SqliteAuthorityStore(dir, "perms-identity-goal", {
    existingOnly: true,
    expectedIdentity: `sqlite:${"f".repeat(32)}`,
  });
  const rejected = await wrongIncarnation.commitAuthority(
    authorityStoreCommitFixture(idSeed.provider_revision, "wrong-incarnation", 2, 2),
  );
  assert.equal(rejected.status, "failed");
  if (rejected.status === "failed") {
    assert.equal(rejected.reason_code, "provider_protocol_violation");
  }
  assert.equal(
    statSync(idStore.path).mode & 0o777,
    0o644,
    "rejected identity mismatch must fail closed without changing file permissions",
  );

  // Case C: valid reopen tightens 0644 -> 0600 cleanly once identity succeeds.
  const valid = await idStore.commitAuthority(
    authorityStoreCommitFixture(idSeed.provider_revision, "op-2", 2, 2),
  );
  assert.equal(valid.status, "applied");
  assert.equal(statSync(idStore.path).mode & 0o777, 0o600);
  if (existsSync(`${idStore.path}-wal`)) {
    assert.equal(statSync(`${idStore.path}-wal`).mode & 0o777, 0o600);
  }
});

test("symlinked authority database tightens resolved target file and its WAL/SHM sidecars", async t => {
  if (process.platform === "win32") {
    t.skip("POSIX symlink and file mode checks do not apply on Windows");
    return;
  }
  const dir = await tempDir(t);
  const realDir = join(dir, "real");
  const aliasDir = join(dir, "alias");
  mkdirSync(realDir, { recursive: true, mode: 0o700 });
  mkdirSync(aliasDir, { recursive: true, mode: 0o700 });
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  const realStore = new SqliteAuthorityStore(realDir, "symlink-goal");
  const seed = await realStore.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(seed.status, "applied");
  if (seed.status !== "applied") return;

  // Close handles so real DB is clean, loosen its mode to 0644, and expose it through a symlink in aliasDir.
  closeSqliteAuthorityHandles(realStore.path);
  chmodSync(realStore.path, 0o644);
  const aliasDbPath = join(aliasDir, basename(realStore.path));
  symlinkSync(realStore.path, aliasDbPath);

  const aliasStore = new SqliteAuthorityStore(aliasDir, "symlink-goal", { existingOnly: true });
  const next = await aliasStore.commitAuthority(
    authorityStoreCommitFixture(seed.provider_revision, "via-symlink", 2, 2),
  );
  assert.equal(next.status, "applied");

  // SQLite creates -wal/-shm beside realStore.path (not aliasDbPath); all three must be tightened to 0600.
  assert.equal(statSync(realStore.path).mode & 0o777, 0o600);
  assert.equal(existsSync(`${realStore.path}-wal`), true);
  assert.equal(statSync(`${realStore.path}-wal`).mode & 0o777, 0o600);
  if (existsSync(`${realStore.path}-shm`)) {
    assert.equal(statSync(`${realStore.path}-shm`).mode & 0o777, 0o600);
  }
});

test("permission tightening errors roll back new writes with diagnostics without blocking replay or checkpoint reads", { skip: process.platform === "win32" }, async t => {
  for (const suffix of ["", "-wal", "-shm"]) {
    await t.test(suffix || "database", async t => {
      const dir = await tempDir(t);
      resetSqliteAuthorityPool();
      configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

      const store = new SqliteAuthorityStore(dir, "tightening-retry");
      const firstCommit = authorityStoreCommitFixture(null, "seed", 1, 1);
      const first = await store.commitAuthority(firstCommit);
      assert.equal(first.status, "applied");
      if (first.status !== "applied") return;

      // A long-lived handle can outlive an external mode change on the database or sidecar.
      const { driver } = sqliteAuthorityRuntime();
      const reader = new driver.DatabaseSync(store.path, { readOnly: true });
      t.after(() => reader.close());
      reader.prepare("SELECT cursor FROM head").get();

      const file = store.path + suffix;
      const canonicalFile = realpathSync(store.path) + suffix;
      chmodSync(file, 0o644);
      const write = authorityStoreCommitFixture(first.provider_revision, "next", 2, 2);
      const originalExecFileSync = childProcess.execFileSync;
      const hook = t.mock.method(
        childProcess,
        "execFileSync",
        (...args: Parameters<typeof originalExecFileSync>) => {
          const argv = Array.isArray(args[1]) ? args[1] : [];
          assert.equal(
            argv.some((item) => typeof item === "string" && (item.includes(canonicalFile) || item.includes(file))),
            false,
            "helper argv must not expose private authority paths",
          );
          const inputArg = (args[2] as { input?: unknown } | undefined)?.input;
          if (typeof inputArg === "string" && (inputArg.includes(canonicalFile) || inputArg.includes(file))) {
            throw Object.assign(new Error("permission denied"), {
              status: 1,
              stderr: JSON.stringify({ code: "EPERM" }),
            });
          }
          return originalExecFileSync(...args);
        },
      );
      syncBuiltinESMExports();
      try {
        // Read-only checkpoint inspection must neither fail nor alter file modes.
        const checkpoint = await store.withCheckpointHead((head) => ({ cursor: head.cursor }));
        assert.equal(checkpoint.cursor, "1");
        assert.equal(statSync(file).mode & 0o777, 0o644);

        // Exact retry of an already-committed operation must replay cleanly even when tightening would fail.
        const replayed = await store.commitAuthority(firstCommit);
        assert.equal(replayed.status, "applied");
        if (replayed.status === "applied") {
          assert.equal(replayed.provider_revision, first.provider_revision);
          assert.equal(replayed.cursor, "1");
        }
        assert.equal(statSync(file).mode & 0o777, 0o644);

        // A CAS conflict must roll back cleanly without mutating permissions.
        const conflicted = await store.commitAuthority(
          authorityStoreCommitFixture(null, "stale-op", 2, 2),
        );
        assert.equal(conflicted.status, "conflict");
        assert.equal(statSync(file).mode & 0o777, 0o644);

        // Only an admitted new write enforces mode tightening and fails closed with an actionable diagnostic.
        const rejected = await store.commitAuthority(write);
        assert.equal(rejected.status, "failed");
        if (rejected.status === "failed") {
          assert.equal(rejected.reason_code, "provider_transaction_failed");
          assert.match(rejected.reason, /0600/);
          assert.match(rejected.reason, /EPERM/);
        }
        assert.equal(reader.prepare("SELECT cursor FROM head").get()?.cursor, 1);
      } finally {
        hook.mock.restore();
        syncBuiltinESMExports();
      }

      // Real no-follow inode-bound helper succeeds on retry without breaking SQLite's POSIX locks.
      assert.equal((await store.commitAuthority(write)).status, "applied");
      assert.equal(reader.prepare("SELECT cursor FROM head").get()?.cursor, 2);
      assert.equal(statSync(file).mode & 0o777, 0o600);
    });
  }
});

test("unverifiable file metadata (EIO), dangling symlinks, and symlinked sidecars fail closed", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 1 (P1 regression): lstatSync EIO on an open pooled handle must fail closed instead of committing onto 0644.
  const eioStore = new SqliteAuthorityStore(dir, "eio-verify-goal");
  const seed = await eioStore.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(seed.status, "applied");
  if (seed.status !== "applied") return;
  chmodSync(eioStore.path, 0o644);
  const canonicalEioDb = realpathSync(eioStore.path);

  const originalLstat = fs.lstatSync;
  const lstatHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    if (args[0] === canonicalEioDb || args[0] === eioStore.path) {
      throw Object.assign(new Error("i/o error"), { code: "EIO" });
    }
    return originalLstat(...args);
  });
  syncBuiltinESMExports();
  const nextWrite = authorityStoreCommitFixture(seed.provider_revision, "after-eio", 2, 2);
  try {
    const failed = await eioStore.commitAuthority(nextWrite);
    assert.equal(failed.status, "failed");
    if (failed.status === "failed") {
      assert.equal(failed.reason_code, "provider_transaction_failed");
      assert.match(failed.reason, /EIO/);
    }
  } finally {
    lstatHook.mock.restore();
    syncBuiltinESMExports();
  }
  assert.equal(statSync(eioStore.path).mode & 0o777, 0o644);
  const loadedAfterEio = await eioStore.loadAuthority();
  assert.equal(loadedAfterEio.status, "loaded");
  if (loadedAfterEio.status === "loaded") assert.equal(loadedAfterEio.cursor, "1");
  // Once EIO clears, retry succeeds and tightens 0644 -> 0600.
  assert.equal((await eioStore.commitAuthority(nextWrite)).status, "applied");
  assert.equal(statSync(eioStore.path).mode & 0o777, 0o600);

  // Case 2 (P2 regression): dangling symlink must be rejected before SQLite creates its target at 0644.
  const aliasDir = join(dir, "dangling-alias");
  const targetDir = join(dir, "dangling-target");
  mkdirSync(aliasDir, { recursive: true, mode: 0o700 });
  mkdirSync(targetDir, { recursive: true, mode: 0o700 });
  const danglingStore = new SqliteAuthorityStore(aliasDir, "dangling-goal");
  const missingTarget = join(targetDir, "never-created.sqlite");
  symlinkSync(missingTarget, danglingStore.path);

  const idRejected = await danglingStore.storeIdentity();
  assert.equal(idRejected.status, "failed");
  if (idRejected.status === "failed") {
    assert.equal(idRejected.reason_code, "provider_protocol_violation");
    assert.match(idRejected.reason, /dangling symlink/i);
  }
  assert.equal(existsSync(missingTarget), false, "dangling symlink target must not be created");

  const writeRejected = await danglingStore.commitAuthority(authorityStoreCommitFixture(null, "dangling-op", 1, 1));
  assert.equal(writeRejected.status, "failed");
  if (writeRejected.status === "failed") {
    assert.equal(writeRejected.reason_code, "provider_protocol_violation");
  }
  assert.equal(existsSync(missingTarget), false, "dangling symlink target must remain absent after commit attempt");

  // Case 3 (P2 regression): a symlink placed at a sidecar path must fail closed without touching the decoy file.
  const sidecarStore = new SqliteAuthorityStore(dir, "symlink-sidecar-goal");
  const sidecarSeed = await sidecarStore.commitAuthority(authorityStoreCommitFixture(null, "sc-seed", 1, 1));
  assert.equal(sidecarSeed.status, "applied");
  if (sidecarSeed.status !== "applied") return;
  closeSqliteAuthorityHandles(sidecarStore.path);

  const decoy = join(dir, "decoy.txt");
  writeFileSync(decoy, "decoy", { mode: 0o644 });
  chmodSync(decoy, 0o644);
  if (existsSync(`${sidecarStore.path}-wal`)) {
    await rm(`${sidecarStore.path}-wal`, { force: true });
  }
  symlinkSync(decoy, `${sidecarStore.path}-wal`);
  t.after(async () => {
    await rm(`${sidecarStore.path}-wal`, { force: true });
  });

  const sidecarFailed = await sidecarStore.commitAuthority(
    authorityStoreCommitFixture(sidecarSeed.provider_revision, "sc-write", 2, 2),
  );
  assert.equal(sidecarFailed.status, "failed");
  assert.equal(statSync(decoy).mode & 0o777, 0o644, "symlinked sidecar must never alter decoy target permissions");
});

test("open-time inode swaps, vanished files, transient capture EIO, and unwritable directories fail cleanly without poisoning the pool or leaking paths", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 1 (P2 regression): transient EIO during fresh handle metadata capture preserves reads/replay
  // but must discard the unverified handle on release instead of poisoning the pool for the next write.
  const transientStore = new SqliteAuthorityStore(dir, "transient-capture-eio");
  const seedCommit = authorityStoreCommitFixture(null, "seed", 1, 1);
  const seed = await transientStore.commitAuthority(seedCommit);
  assert.equal(seed.status, "applied");
  if (seed.status !== "applied") return;
  const canonicalTransient = realpathSync(transientStore.path);
  closeSqliteAuthorityHandles(transientStore.path);

  const originalLstat = fs.lstatSync;
  let injectedCaptureEio = false;
  const captureEioHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (opts?.bigint && (args[0] === canonicalTransient || args[0] === transientStore.path)) {
      injectedCaptureEio = true;
      throw Object.assign(new Error("transient i/o error"), { code: "EIO" });
    }
    return originalLstat(...args);
  });
  syncBuiltinESMExports();
  try {
    const ckpt = await transientStore.withCheckpointHead((head) => ({ cursor: head.cursor }));
    assert.equal(ckpt.cursor, "1");
    assert.equal(injectedCaptureEio, true);
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "unverified handle must not be returned to pool after checkpoint read");

    const replayed = await transientStore.commitAuthority(seedCommit);
    assert.equal(replayed.status, "applied");
    if (replayed.status === "applied") {
      assert.equal(replayed.provider_revision, seed.provider_revision);
    }
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "unverified handle must not be returned to pool after exact replay");
  } finally {
    captureEioHook.mock.restore();
    syncBuiltinESMExports();
  }
  // Once transient EIO clears, the very next write opens a fresh verified handle and succeeds.
  const afterRecovery = await transientStore.commitAuthority(
    authorityStoreCommitFixture(seed.provider_revision, "after-transient-eio", 2, 2),
  );
  assert.equal(afterRecovery.status, "applied");
  closeSqliteAuthorityHandles(transientStore.path);

  // Case 2 (P2 regression): file vanishing between pre-create (or existingOnly check) and DatabaseSync open
  // must fail without SQLite recreating the file via SQLITE_OPEN_CREATE.
  const vanishedStore = new SqliteAuthorityStore(dir, "vanished-before-open");
  const originalStat = fs.statSync;
  let unlinkedOnce = false;
  const vanishHook = t.mock.method(fs, "statSync", (...args: Parameters<typeof originalStat>) => {
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (!unlinkedOnce && opts?.bigint && args[0] === vanishedStore.path) {
      const st = originalStat(...args);
      unlinkedOnce = true;
      unlinkSync(vanishedStore.path);
      return st;
    }
    return originalStat(...args);
  });
  syncBuiltinESMExports();
  try {
    const failed = await vanishedStore.commitAuthority(authorityStoreCommitFixture(null, "vanish-op", 1, 1));
    assert.equal(failed.status, "failed");
    assert.equal(unlinkedOnce, true);
    assert.equal(existsSync(vanishedStore.path), false, "SQLite must not recreate vanished file outside 0600 pre-create");
  } finally {
    vanishHook.mock.restore();
    syncBuiltinESMExports();
  }

  // Case 3 (P2 regression): if the backing file is replaced during open between pre-open stat and post-open
  // lstat capture, the write must fail closed without tightening the replacement's permissions.
  const swapOriginal = new SqliteAuthorityStore(dir, "swap-during-open");
  const swapSeed = await swapOriginal.commitAuthority(authorityStoreCommitFixture(null, "swap-seed", 1, 1));
  assert.equal(swapSeed.status, "applied");
  if (swapSeed.status !== "applied") return;
  closeSqliteAuthorityHandles(swapOriginal.path);

  const replacementPath = join(dir, "replacement-0644.sqlite");
  writeFileSync(replacementPath, "replacement", { mode: 0o644 });
  chmodSync(replacementPath, 0o644);
  const canonicalSwap = realpathSync(swapOriginal.path);
  let swappedOnce = false;
  const swapHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (!swappedOnce && opts?.bigint && (args[0] === canonicalSwap || args[0] === swapOriginal.path)) {
      swappedOnce = true;
      renameSync(replacementPath, swapOriginal.path);
    }
    return originalLstat(...args);
  });
  syncBuiltinESMExports();
  try {
    const swapFailed = await swapOriginal.commitAuthority(
      authorityStoreCommitFixture(swapSeed.provider_revision, "swap-write", 2, 2),
    );
    assert.equal(swappedOnce, true);
    assert.equal(swapFailed.status, "failed");
    if (swapFailed.status === "failed") {
      assert.equal(swapFailed.reason_code, "provider_transaction_failed");
      assert.match(swapFailed.reason, /ETARGETCHANGED/);
    }
    assert.equal(statSync(swapOriginal.path).mode & 0o777, 0o644, "replacement inode permissions must remain untouched");
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "handle with mismatched inode must not remain pooled");
  } finally {
    swapHook.mock.restore();
    syncBuiltinESMExports();
  }

  // Case 4 (P3 regression): pre-creation EACCES in an unwritable directory returns path-free permission diagnostics.
  if (typeof process.getuid !== "function" || process.getuid() !== 0) {
    const lockedDir = join(dir, "locked-authority-dir");
    mkdirSync(lockedDir, { mode: 0o700 });
    chmodSync(lockedDir, 0o500);
    try {
      const lockedStore = new SqliteAuthorityStore(lockedDir, "locked-goal");
      const idResult = await lockedStore.storeIdentity();
      assert.equal(idResult.status, "unavailable");
      if (idResult.status === "unavailable") {
        assert.equal(idResult.reason_code, "provider_read_unavailable");
        assert.match(idResult.reason, /EACCES/);
        assert.equal(idResult.reason.includes(lockedDir), false, "storeIdentity reason must not leak host paths");
      }
      const commitResult = await lockedStore.commitAuthority(authorityStoreCommitFixture(null, "locked-op", 1, 1));
      assert.equal(commitResult.status, "failed");
      if (commitResult.status === "failed") {
        assert.equal(commitResult.reason_code, "provider_transaction_failed");
        assert.match(commitResult.reason, /EACCES/);
        assert.equal(commitResult.reason.includes(lockedDir), false, "commitAuthority reason must not leak host paths");
      }
    } finally {
      chmodSync(lockedDir, 0o700);
    }
  }
});

test("cold-reopen replay survives pre-open EIO, inaccessible symlink targets stay unavailable, and replaced sidecars or hard-linked targets fail closed", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 1 (P2 regression): cold reopen without existingOnly still recovers exact replay when lstat/stat throw EIO.
  const replayStore = new SqliteAuthorityStore(dir, "cold-replay-eio");
  const seedCommit = authorityStoreCommitFixture(null, "cold-seed", 1, 1);
  const seed = await replayStore.commitAuthority(seedCommit);
  assert.equal(seed.status, "applied");
  if (seed.status !== "applied") return;
  const canonicalReplay = realpathSync(replayStore.path);
  closeSqliteAuthorityHandles(replayStore.path);

  const originalLstat = fs.lstatSync;
  const originalStat = fs.statSync;
  const lstatHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    if (args[0] === replayStore.path || args[0] === canonicalReplay) {
      throw Object.assign(new Error("i/o error"), { code: "EIO" });
    }
    return originalLstat(...args);
  });
  const statHook = t.mock.method(fs, "statSync", (...args: Parameters<typeof originalStat>) => {
    if (args[0] === replayStore.path || args[0] === canonicalReplay) {
      throw Object.assign(new Error("i/o error"), { code: "EIO" });
    }
    return originalStat(...args);
  });
  syncBuiltinESMExports();
  try {
    const replayed = await replayStore.commitAuthority(seedCommit);
    assert.equal(replayed.status, "applied");
    if (replayed.status === "applied") {
      assert.equal(replayed.provider_revision, seed.provider_revision);
      assert.equal(replayed.cursor, "1");
    }
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "unverified cold-reopen handle must not be pooled");
  } finally {
    lstatHook.mock.restore();
    statHook.mock.restore();
    syncBuiltinESMExports();
  }

  // Case 2 (P2 regression): multiply hard-linked loose database must fail closed without changing permissions.
  const hardlinkStore = new SqliteAuthorityStore(dir, "hardlink-goal");
  const hlSeed = await hardlinkStore.commitAuthority(authorityStoreCommitFixture(null, "hl-seed", 1, 1));
  assert.equal(hlSeed.status, "applied");
  if (hlSeed.status !== "applied") return;
  chmodSync(hardlinkStore.path, 0o644);
  const extraLink = join(dir, "extra-hardlink.sqlite");
  linkSync(hardlinkStore.path, extraLink);
  t.after(async () => {
    await rm(extraLink, { force: true });
  });

  const hlWrite = authorityStoreCommitFixture(hlSeed.provider_revision, "hl-write", 2, 2);
  const hlRejected = await hardlinkStore.commitAuthority(hlWrite);
  assert.equal(hlRejected.status, "failed");
  if (hlRejected.status === "failed") {
    assert.equal(hlRejected.reason_code, "provider_transaction_failed");
    assert.match(hlRejected.reason, /EMULTILINK/);
  }
  assert.equal(statSync(hardlinkStore.path).mode & 0o777, 0o644);
  assert.equal(statSync(extraLink).mode & 0o777, 0o644);
  unlinkSync(extraLink);
  assert.equal((await hardlinkStore.commitAuthority(hlWrite)).status, "applied");
  assert.equal(statSync(hardlinkStore.path).mode & 0o777, 0o600);
  closeSqliteAuthorityHandles(hardlinkStore.path);

  // Case 3 (P2 regression): replacing a pooled connection's -wal file with a different inode fails closed.
  const sidecarSwapStore = new SqliteAuthorityStore(dir, "sidecar-swap-goal");
  const scSeed = await sidecarSwapStore.commitAuthority(authorityStoreCommitFixture(null, "sc-seed", 1, 1));
  assert.equal(scSeed.status, "applied");
  if (scSeed.status !== "applied") return;
  const { driver } = sqliteAuthorityRuntime();
  const scReader = new driver.DatabaseSync(sidecarSwapStore.path, { readOnly: true });
  try {
    scReader.prepare("SELECT cursor FROM head").get();
    const replacementWal = join(dir, "replacement-0644.wal");
    writeFileSync(replacementWal, "not-the-real-wal", { mode: 0o644 });
    chmodSync(replacementWal, 0o644);
    renameSync(replacementWal, `${sidecarSwapStore.path}-wal`);

    const scRejected = await sidecarSwapStore.commitAuthority(
      authorityStoreCommitFixture(scSeed.provider_revision, "sc-write", 2, 2),
    );
    assert.equal(scRejected.status, "failed");
    if (scRejected.status === "failed") {
      assert.equal(scRejected.reason_code, "provider_transaction_failed");
      assert.match(scRejected.reason, /ETARGETCHANGED/);
    }
    assert.equal(statSync(`${sidecarSwapStore.path}-wal`).mode & 0o777, 0o644, "replaced -wal must not be chmodded");
  } finally {
    scReader.close();
  }
  closeSqliteAuthorityHandles(sidecarSwapStore.path);

  // Case 4 (P3 regression): symlink to an existing DB inside a non-traversable directory reports unavailable (EACCES),
  // not a dangling-symlink protocol violation.
  if (typeof process.getuid !== "function" || process.getuid() !== 0) {
    const realDir = join(dir, "inaccessible-real");
    const aliasDir = join(dir, "inaccessible-alias");
    mkdirSync(realDir, { mode: 0o700 });
    mkdirSync(aliasDir, { mode: 0o700 });
    const realStore = new SqliteAuthorityStore(realDir, "probe-goal");
    const created = await realStore.storeIdentity();
    assert.equal(created.status, "available");
    closeSqliteAuthorityHandles(realStore.path);

    const aliasStore = new SqliteAuthorityStore(aliasDir, "probe-goal");
    symlinkSync(realStore.path, aliasStore.path);
    chmodSync(realDir, 0o600);
    try {
      const idRes = await aliasStore.storeIdentity();
      assert.equal(idRes.status, "unavailable");
      if (idRes.status === "unavailable") {
        assert.equal(idRes.reason_code, "provider_read_unavailable");
        assert.match(idRes.reason, /EACCES/);
        assert.equal(idRes.reason.includes(realDir), false, "symlink access diagnostic must not leak host paths");
      }
    } finally {
      chmodSync(realDir, 0o700);
    }
  }
});

test("cold selected-store write succeeds across platforms", async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  const seedStore = new SqliteAuthorityStore(dir, "cold-selected-goal");
  const first = await seedStore.commitAuthority(authorityStoreCommitFixture(null, "cold-sel-1", 1, 1));
  assert.equal(first.status, "applied");
  if (first.status !== "applied") return;
  closeSqliteAuthorityHandles(seedStore.path);

  const selected = new SqliteAuthorityStore(dir, "cold-selected-goal", {
    existingOnly: true,
    expectedIdentity: first.provider_revision.slice(0, first.provider_revision.lastIndexOf(":")),
  });
  const second = await selected.commitAuthority(
    authorityStoreCommitFixture(first.provider_revision, "cold-sel-2", 2, 2),
  );
  assert.equal(second.status, "applied");
  if (second.status === "applied") assert.equal(second.cursor, "2");
});

test("unlinked tracked WAL, retargeted symlink, and concurrent initialization race behave safely", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 1 (P1 regression): if a pooled connection's tracked -wal disappears, the write must fail closed
  // before COMMIT instead of returning applied against an unlinked WAL.
  const walStore = new SqliteAuthorityStore(dir, "unlinked-wal-goal");
  const walSeed = await walStore.commitAuthority(authorityStoreCommitFixture(null, "wal-seed", 1, 1));
  assert.equal(walSeed.status, "applied");
  if (walSeed.status !== "applied") return;
  // Checkpoint walSeed into the main DB, then write a second commit so a live -wal exists for tracking.
  closeSqliteAuthorityHandles(walStore.path);
  const walSecond = await walStore.commitAuthority(authorityStoreCommitFixture(walSeed.provider_revision, "wal-second", 2, 2));
  assert.equal(walSecond.status, "applied");
  if (walSecond.status !== "applied") return;
  assert.equal(existsSync(`${walStore.path}-wal`), true);
  unlinkSync(`${walStore.path}-wal`);

  const walFailed = await walStore.commitAuthority(
    authorityStoreCommitFixture(walSecond.provider_revision, "wal-lost-op", 3, 3),
  );
  assert.equal(walFailed.status, "failed");
  if (walFailed.status === "failed") {
    assert.equal(walFailed.reason_code, "provider_transaction_failed");
    assert.match(walFailed.reason, /ETARGETCHANGED/);
  }
  closeSqliteAuthorityHandles(walStore.path);
  const freshCheck = new SqliteAuthorityStore(dir, "unlinked-wal-goal", { existingOnly: true });
  const receipt = await freshCheck.readReceipt("wal-lost-op");
  assert.equal(receipt.status, "missing");

  // Case 2 (P2 regression): retargeting a configured symlink during a write must fail closed
  // without chmodding either the old or new target.
  const realADir = join(dir, "retarget-a");
  const realBDir = join(dir, "retarget-b");
  const aliasDir = join(dir, "retarget-alias");
  mkdirSync(realADir, { mode: 0o700 });
  mkdirSync(realBDir, { mode: 0o700 });
  mkdirSync(aliasDir, { mode: 0o700 });
  const storeA = new SqliteAuthorityStore(realADir, "retarget-goal");
  const storeB = new SqliteAuthorityStore(realBDir, "retarget-goal");
  const seedA = await storeA.commitAuthority(authorityStoreCommitFixture(null, "a-1", 1, 1));
  const seedB = await storeB.commitAuthority(authorityStoreCommitFixture(null, "b-1", 1, 1));
  assert.equal(seedA.status, "applied");
  assert.equal(seedB.status, "applied");
  if (seedA.status !== "applied" || seedB.status !== "applied") return;
  closeSqliteAuthorityHandles(storeA.path);
  closeSqliteAuthorityHandles(storeB.path);

  const aliasStore = new SqliteAuthorityStore(aliasDir, "retarget-goal", { existingOnly: true });
  symlinkSync(storeA.path, aliasStore.path);
  const warmed = await aliasStore.commitAuthority(authorityStoreCommitFixture(seedA.provider_revision, "a-2", 2, 2));
  assert.equal(warmed.status, "applied");
  if (warmed.status !== "applied") return;

  chmodSync(storeA.path, 0o644);
  chmodSync(storeB.path, 0o644);
  const canonicalA = realpathSync(storeA.path);
  const originalLstat = fs.lstatSync;
  let retargeted = false;
  const retargetHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (!retargeted && opts?.bigint && args[0] === canonicalA) {
      retargeted = true;
      const swap = join(aliasDir, "tmp-swap-mid-write");
      symlinkSync(storeB.path, swap);
      renameSync(swap, aliasStore.path);
    }
    return originalLstat(...args);
  });
  syncBuiltinESMExports();
  try {
    const failedRetarget = await aliasStore.commitAuthority(
      authorityStoreCommitFixture(warmed.provider_revision, "a-3", 3, 3),
    );
    assert.equal(retargeted, true);
    assert.equal(failedRetarget.status, "failed");
    if (failedRetarget.status === "failed") {
      assert.equal(failedRetarget.reason_code, "provider_transaction_failed");
      assert.match(failedRetarget.reason, /ETARGETCHANGED/);
    }
    assert.equal(statSync(storeA.path).mode & 0o777, 0o644, "old symlink target must not be chmodded after retarget");
    assert.equal(statSync(storeB.path).mode & 0o777, 0o644, "new symlink target must not be chmodded after retarget");
  } finally {
    retargetHook.mock.restore();
    syncBuiltinESMExports();
  }

  // Case 3 (P2 regression): concurrent initialization between initial ENOENT stat and open must succeed on first commit.
  const raceDir = join(dir, "concurrent-init-race");
  mkdirSync(raceDir, { mode: 0o700 });
  const racingStore = new SqliteAuthorityStore(raceDir, "race-init-goal");
  const originalStat = fs.statSync;
  let racedInit = false;
  const raceHook = t.mock.method(fs, "statSync", (...args: Parameters<typeof originalStat>) => {
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (!racedInit && opts?.bigint && args[0] === racingStore.path) {
      racedInit = true;
      let missingError: unknown;
      try {
        originalStat(...args);
      } catch (err) {
        missingError = err;
      }
      const { driver } = sqliteAuthorityRuntime();
      const otherFd = fs.openSync(racingStore.path, fs.constants.O_CREAT | fs.constants.O_RDWR | fs.constants.O_EXCL, 0o600);
      fs.closeSync(otherFd);
      const otherDb = new driver.DatabaseSync(racingStore.path);
      otherDb.exec("PRAGMA journal_mode = WAL;");
      otherDb.close();
      throw missingError;
    }
    return originalStat(...args);
  });
  syncBuiltinESMExports();
  try {
    const applied = await racingStore.commitAuthority(authorityStoreCommitFixture(null, "race-op-1", 1, 1));
    assert.equal(racedInit, true);
    assert.equal(applied.status, "applied");
    if (applied.status === "applied") assert.equal(applied.cursor, "1");
  } finally {
    raceHook.mock.restore();
    syncBuiltinESMExports();
  }
});

test("post-COMMIT WAL detachment returns ambiguous, checkpoint fence rejects target swaps, unbound loose sidecars fail closed, and cross-device sidecars succeed", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 1 (P1 regression): if tracked -wal disappears right at COMMIT, return ambiguous (never false applied),
  // evict BOTH the detached writer AND any pooled read-only handle so readReceipt() cannot see a stale unlinked WAL.
  const detachStore = new SqliteAuthorityStore(dir, "detach-at-commit-goal");
  const detachSeed = await detachStore.commitAuthority(authorityStoreCommitFixture(null, "det-1", 1, 1));
  assert.equal(detachSeed.status, "applied");
  if (detachSeed.status !== "applied") return;
  // Checkpoint det-1 into the main DB, write det-1b so -wal is active, and warm a pooled ro handle.
  closeSqliteAuthorityHandles(detachStore.path);
  const detachSecond = await detachStore.commitAuthority(
    authorityStoreCommitFixture(detachSeed.provider_revision, "det-1b", 2, 2),
  );
  assert.equal(detachSecond.status, "applied");
  if (detachSecond.status !== "applied") return;
  const warmedRo = await detachStore.loadAuthority();
  assert.equal(warmedRo.status, "loaded");
  assert.equal(sqliteAuthorityPoolStats().idleCount, 2, "expected both rw and ro handles pooled before detachment");

  const { driver } = sqliteAuthorityRuntime();
  const originalExec = driver.DatabaseSync.prototype.exec;
  let detachedOnCommit = false;
  driver.DatabaseSync.prototype.exec = function (this: import("node:sqlite").DatabaseSync, sql: string) {
    if (!detachedOnCommit && sql === "COMMIT" && existsSync(`${detachStore.path}-wal`)) {
      detachedOnCommit = true;
      unlinkSync(`${detachStore.path}-wal`);
    }
    return originalExec.call(this, sql);
  };
  try {
    const outcome = await detachStore.commitAuthority(
      authorityStoreCommitFixture(detachSecond.provider_revision, "det-2", 3, 3),
    );
    assert.equal(detachedOnCommit, true);
    assert.equal(outcome.status, "ambiguous");
    if (outcome.status === "ambiguous") assert.equal(outcome.reason_code, "commit_outcome_unknown");
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "both detached writer and pooled readers must be evicted");
  } finally {
    driver.DatabaseSync.prototype.exec = originalExec;
  }
  const reconciledReceipt = await detachStore.readReceipt("det-2");
  assert.equal(reconciledReceipt.status, "missing", "reconciliation must not read stale receipt from unlinked WAL");
  closeSqliteAuthorityHandles(detachStore.path);

  // Case 2 (P2 regression): confirmed target change during open must reject withCheckpointHead before save() runs.
  const ckptStore = new SqliteAuthorityStore(dir, "ckpt-swap-goal");
  const ckptSeed = await ckptStore.commitAuthority(authorityStoreCommitFixture(null, "ck-1", 1, 1));
  assert.equal(ckptSeed.status, "applied");
  if (ckptSeed.status !== "applied") return;
  closeSqliteAuthorityHandles(ckptStore.path);

  const canonicalCkpt = realpathSync(ckptStore.path);
  const ckptReplacement = join(dir, "ckpt-replacement.sqlite");
  writeFileSync(ckptReplacement, "replaced", { mode: 0o600 });
  const originalLstat = fs.lstatSync;
  let swappedForCkpt = false;
  const ckptSwapHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (!swappedForCkpt && opts?.bigint && args[0] === canonicalCkpt) {
      swappedForCkpt = true;
      renameSync(ckptReplacement, ckptStore.path);
    }
    return originalLstat(...args);
  });
  syncBuiltinESMExports();
  let saveCalled = false;
  try {
    await assert.rejects(
      () => ckptStore.withCheckpointHead(() => {
        saveCalled = true;
        return { ok: true };
      }),
      /ETARGETCHANGED/,
    );
    assert.equal(swappedForCkpt, true);
    assert.equal(saveCalled, false, "withCheckpointHead must not invoke callback on confirmed target mismatch");
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0);
  } finally {
    ckptSwapHook.mock.restore();
    syncBuiltinESMExports();
  }

  // Case 3 (P2 regression): an unbound 0644 sidecar appearing on an already-0600 store must fail closed
  // without chmodding the unknown file.
  const unboundStore = new SqliteAuthorityStore(dir, "unbound-sidecar-goal");
  const ubSeed = await unboundStore.commitAuthority(authorityStoreCommitFixture(null, "ub-1", 1, 1));
  assert.equal(ubSeed.status, "applied");
  if (ubSeed.status !== "applied") return;
  closeSqliteAuthorityHandles(unboundStore.path);
  // Warm handle cleanly when no -wal exists at open time (verified.wal === null), then place an external 0644 -wal.
  const ubId = await unboundStore.storeIdentity();
  assert.equal(ubId.status, "available");
  const ubReader = new driver.DatabaseSync(unboundStore.path, { readOnly: true });
  const foreignWal = `${unboundStore.path}-wal`;
  try {
    ubReader.prepare("SELECT cursor FROM head").get();
    if (existsSync(foreignWal)) unlinkSync(foreignWal);
    writeFileSync(foreignWal, "", { mode: 0o644 });
    chmodSync(foreignWal, 0o644);
    const ubFailed = await unboundStore.commitAuthority(
      authorityStoreCommitFixture(ubSeed.provider_revision, "ub-2", 2, 2),
    );
    assert.equal(ubFailed.status, "failed");
    if (ubFailed.status === "failed") {
      assert.equal(ubFailed.reason_code, "provider_transaction_failed");
      assert.match(ubFailed.reason, /ETARGETCHANGED/);
    }
    assert.equal(statSync(foreignWal).mode & 0o777, 0o644, "unbound loose sidecar must not be chmodded");
  } finally {
    ubReader.close();
    closeSqliteAuthorityHandles(unboundStore.path);
    await rm(foreignWal, { force: true });
  }

  // Case 4 (P3 regression): bind-mounted DB whose sidecar resides on a different device ID must still succeed.
  const bindStore = new SqliteAuthorityStore(dir, "bind-mount-dev-goal");
  const bindSeed = await bindStore.commitAuthority(authorityStoreCommitFixture(null, "bm-1", 1, 1));
  assert.equal(bindSeed.status, "applied");
  if (bindSeed.status !== "applied") return;
  const canonicalBindWal = `${realpathSync(bindStore.path)}-wal`;
  const bindHook = t.mock.method(fs, "lstatSync", (...args: Parameters<typeof originalLstat>) => {
    const res = originalLstat(...args);
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (res && opts?.bigint && args[0] === canonicalBindWal) {
      return Object.assign(Object.create(Object.getPrototypeOf(res)), res, {
        dev: (res.dev as bigint) + 1n,
      });
    }
    return res;
  });
  syncBuiltinESMExports();
  try {
    closeSqliteAuthorityHandles(bindStore.path);
    const bindNext = await bindStore.commitAuthority(
      authorityStoreCommitFixture(bindSeed.provider_revision, "bm-2", 2, 2),
    );
    assert.equal(bindNext.status, "applied");
  } finally {
    bindHook.mock.restore();
    syncBuiltinESMExports();
  }
});

test("pre-INSERT tightening prevents WAL spill, detached eviction preserves replacement WAL, checkpoint rejects moved WAL, and post-COMMIT helper ETARGETCHANGED returns ambiguous", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });

  // Case 1 (P1 regression): rejected tightening on a 0644 WAL must happen before INSERT so large payload never spills to WAL.
  const spillStore = new SqliteAuthorityStore(dir, "wal-spill-goal");
  const spillSeed = await spillStore.commitAuthority(authorityStoreCommitFixture(null, "sp-1", 1, 1));
  assert.equal(spillSeed.status, "applied");
  if (spillSeed.status !== "applied") return;
  const { driver } = sqliteAuthorityRuntime();
  const spillReader = new driver.DatabaseSync(spillStore.path, { readOnly: true });
  spillReader.prepare("SELECT cursor FROM head").get();
  const spillWal = `${spillStore.path}-wal`;
  const canonicalSpillWal = `${realpathSync(spillStore.path)}-wal`;
  chmodSync(spillWal, 0o644);
  const walSizeBefore = statSync(spillWal).size;
  const marker = "NEVER_SPILL_UNCOMMITTED_SECRET_9999";
  const largeWrite = authorityStoreCommitFixture(spillSeed.provider_revision, "sp-2", 2, 2);
  largeWrite.next_projection = { ...largeWrite.next_projection, payload: marker.repeat(12_000) };

  const originalExecFileSync = childProcess.execFileSync;
  const spillHook = t.mock.method(
    childProcess,
    "execFileSync",
    (...args: Parameters<typeof originalExecFileSync>) => {
      const inputArg = (args[2] as { input?: unknown } | undefined)?.input;
      if (typeof inputArg === "string" && (inputArg.includes(canonicalSpillWal) || inputArg.includes(spillWal))) {
        throw Object.assign(new Error("permission denied"), {
          status: 1,
          stderr: JSON.stringify({ code: "EPERM" }),
        });
      }
      return originalExecFileSync(...args);
    },
  );
  syncBuiltinESMExports();
  try {
    const failed = await spillStore.commitAuthority(largeWrite);
    assert.equal(failed.status, "failed");
    if (failed.status === "failed") {
      assert.equal(failed.reason_code, "provider_transaction_failed");
      assert.match(failed.reason, /EPERM/);
    }
    assert.equal(statSync(spillWal).size, walSizeBefore, "rejected write must not spill uncommitted pages into 0644 WAL");
    assert.equal(readFileSync(spillWal).includes(Buffer.from(marker)), false, "secret marker must not appear in 0644 WAL");
  } finally {
    spillHook.mock.restore();
    syncBuiltinESMExports();
    spillReader.close();
  }
  closeSqliteAuthorityHandles(spillStore.path);

  // Case 2 (P2 regression): evicting the SOLE open writer after WAL replacement must NOT unlink the replacement WAL.
  const soleStore = new SqliteAuthorityStore(dir, "sole-writer-detach-goal");
  const soleSeed = await soleStore.commitAuthority(authorityStoreCommitFixture(null, "sw-1", 1, 1));
  assert.equal(soleSeed.status, "applied");
  if (soleSeed.status !== "applied") return;
  const replacementWal = join(dir, "sole-replacement.wal");
  writeFileSync(replacementWal, "KEEP_REPLACEMENT_WAL_INTACT", { mode: 0o644 });
  chmodSync(replacementWal, 0o644);
  renameSync(replacementWal, `${soleStore.path}-wal`);

  const soleRejected = await soleStore.commitAuthority(
    authorityStoreCommitFixture(soleSeed.provider_revision, "sw-2", 2, 2),
  );
  assert.equal(soleRejected.status, "failed");
  if (soleRejected.status === "failed") assert.match(soleRejected.reason, /ETARGETCHANGED/);
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0);
  assert.equal(existsSync(`${soleStore.path}-wal`), true, "detached writer close must not delete replacement WAL");
  assert.equal(readFileSync(`${soleStore.path}-wal`, "utf8"), "KEEP_REPLACEMENT_WAL_INTACT");
  assert.equal(statSync(`${soleStore.path}-wal`).mode & 0o777, 0o644);

  // Case 3 (P2 regression): withCheckpointHead must reject a pooled handle whose tracked WAL was moved/replaced.
  const ckptWalStore = new SqliteAuthorityStore(dir, "ckpt-wal-moved-goal");
  const ckptWalSeed = await ckptWalStore.commitAuthority(authorityStoreCommitFixture(null, "cw-1", 1, 1));
  assert.equal(ckptWalSeed.status, "applied");
  if (ckptWalSeed.status !== "applied") return;
  const movedWal = join(dir, "moved-aside.wal");
  renameSync(`${ckptWalStore.path}-wal`, movedWal);
  let ckptSaveCalled = false;
  await assert.rejects(
    () => ckptWalStore.withCheckpointHead(() => {
      ckptSaveCalled = true;
      return { ok: true };
    }),
    /ETARGETCHANGED/,
  );
  assert.equal(ckptSaveCalled, false, "withCheckpointHead must not run callback when tracked WAL disappeared");
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0);

  // Case 4 (P2 regression): post-COMMIT helper reporting ETARGETCHANGED must return ambiguous and evict the handle.
  const postHelperStore = new SqliteAuthorityStore(dir, "post-helper-detach-goal");
  const phSeed = await postHelperStore.commitAuthority(authorityStoreCommitFixture(null, "ph-1", 1, 1));
  assert.equal(phSeed.status, "applied");
  if (phSeed.status !== "applied") return;
  const phWal = `${postHelperStore.path}-wal`;
  const canonicalPhWal = `${realpathSync(postHelperStore.path)}-wal`;
  const origExec = driver.DatabaseSync.prototype.exec;
  let loosenedAtCommit = false;
  driver.DatabaseSync.prototype.exec = function (this: import("node:sqlite").DatabaseSync, sql: string) {
    const out = origExec.call(this, sql);
    if (!loosenedAtCommit && sql === "COMMIT" && existsSync(phWal)) {
      loosenedAtCommit = true;
      chmodSync(phWal, 0o644);
    }
    return out;
  };
  const helperDetachHook = t.mock.method(
    childProcess,
    "execFileSync",
    (...args: Parameters<typeof originalExecFileSync>) => {
      const inputArg = (args[2] as { input?: unknown } | undefined)?.input;
      if (typeof inputArg === "string" && (inputArg.includes(canonicalPhWal) || inputArg.includes(phWal))) {
        throw Object.assign(new Error("target changed"), {
          status: 1,
          stderr: JSON.stringify({ code: "ETARGETCHANGED" }),
        });
      }
      return originalExecFileSync(...args);
    },
  );
  syncBuiltinESMExports();
  try {
    const outcome = await postHelperStore.commitAuthority(
      authorityStoreCommitFixture(phSeed.provider_revision, "ph-2", 2, 2),
    );
    assert.equal(loosenedAtCommit, true);
    assert.equal(outcome.status, "ambiguous");
    if (outcome.status === "ambiguous") assert.equal(outcome.reason_code, "commit_outcome_unknown");
    assert.equal(sqliteAuthorityPoolStats().idleCount, 0);
  } finally {
    driver.DatabaseSync.prototype.exec = origExec;
    helperDetachHook.mock.restore();
    syncBuiltinESMExports();
  }

  // Case 5 (P2 regression): normal last-connection WAL cleanup between pre-open stat and cold open must succeed.
  const handoffStore = new SqliteAuthorityStore(dir, "normal-wal-cleanup-handoff");
  const hoSeed = await handoffStore.commitAuthority(authorityStoreCommitFixture(null, "ho-1", 1, 1));
  assert.equal(hoSeed.status, "applied");
  if (hoSeed.status !== "applied") return;
  const peer = new driver.DatabaseSync(handoffStore.path);
  peer.prepare("SELECT cursor FROM head").get();
  closeSqliteAuthorityHandles(handoffStore.path);
  assert.equal(existsSync(`${handoffStore.path}-wal`), true, "peer connection keeps -wal alive before handoff");

  const originalStat = fs.statSync;
  let peerClosedDuringOpen = false;
  const handoffHook = t.mock.method(fs, "statSync", (...args: Parameters<typeof originalStat>) => {
    const res = originalStat(...args);
    const opts = args[1] as { bigint?: boolean } | undefined;
    if (!peerClosedDuringOpen && opts?.bigint && args[0] === handoffStore.path) {
      peerClosedDuringOpen = true;
      peer.close();
      assert.equal(existsSync(`${handoffStore.path}-wal`), false, "last peer close legitimately checkpoints and removes -wal");
    }
    return res;
  });
  syncBuiltinESMExports();
  try {
    const applied = await handoffStore.commitAuthority(
      authorityStoreCommitFixture(hoSeed.provider_revision, "ho-2", 2, 2),
    );
    assert.equal(peerClosedDuringOpen, true);
    assert.equal(applied.status, "applied");
    if (applied.status === "applied") assert.equal(applied.cursor, "2");
  } finally {
    handoffHook.mock.restore();
    syncBuiltinESMExports();
    if (peer.isOpen !== false) peer.close();
  }
});

test("property: pool open-time swap eviction, atomic two-phase tightening, special mode bits, config validation, and WAL auto-convergence", async t => {
  if (process.platform === "win32") {
    t.skip("POSIX file modes and inode checks do not apply on Windows");
    return;
  }
  const dir = await tempDir(t);
  const { driver } = sqliteAuthorityRuntime();

  // 1. Pool preOpenInode race: if the path is atomically replaced DURING openFresh(),
  //    release(true) must evict the stale handle instead of caching it under the replacement inode.
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });
  const raceStoreA = new SqliteAuthorityStore(dir, "pool-swap-a");
  const raceStoreB = new SqliteAuthorityStore(dir, "pool-swap-b");
  assert.equal((await raceStoreA.commitAuthority(authorityStoreCommitFixture(null, "ra-1", 1, 1))).status, "applied");
  assert.equal((await raceStoreB.commitAuthority(authorityStoreCommitFixture(null, "rb-1", 1, 1))).status, "applied");
  closeSqliteAuthorityHandles(raceStoreA.path);
  closeSqliteAuthorityHandles(raceStoreB.path);
  const staleHandle = acquireSqliteAuthorityHandle(raceStoreA.path, "ro", () => {
    const db = new driver.DatabaseSync(raceStoreA.path, { readOnly: true, allowExtension: false });
    // Atomically swap raceStoreB over raceStoreA BEFORE openFresh() returns.
    renameSync(raceStoreB.path, raceStoreA.path);
    return db;
  });
  assert.ok(staleHandle);
  staleHandle.release(true);
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "handle opened before atomic swap must never be pooled under replacement inode");

  // 2. Two-phase atomic tightening: if main (0644) and -wal (0644, hard-linked) are both queued,
  //    EMULTILINK on -wal must abort BEFORE mutating main's mode bits.
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });
  const atomicStore = new SqliteAuthorityStore(dir, "atomic-tighten-goal");
  const atSeed = await atomicStore.commitAuthority(authorityStoreCommitFixture(null, "at-1", 1, 1));
  assert.equal(atSeed.status, "applied");
  if (atSeed.status !== "applied") return;
  const atReader = new driver.DatabaseSync(atomicStore.path, { readOnly: true });
  const walHardlink = join(dir, "atomic-wal-hardlink");
  try {
    atReader.prepare("SELECT cursor FROM head").get();
    chmodSync(atomicStore.path, 0o644);
    chmodSync(`${atomicStore.path}-wal`, 0o644);
    linkSync(`${atomicStore.path}-wal`, walHardlink);
    const atFailed = await atomicStore.commitAuthority(
      authorityStoreCommitFixture(atSeed.provider_revision, "at-2", 2, 2),
    );
    assert.equal(atFailed.status, "failed");
    if (atFailed.status === "failed") assert.match(atFailed.reason, /EMULTILINK/);
    assert.equal(
      statSync(atomicStore.path).mode & 0o7777,
      0o644,
      "main DB must not be partially chmodded when sidecar fails phase-1 validation",
    );
  } finally {
    atReader.close();
    closeSqliteAuthorityHandles(atomicStore.path);
    await rm(walHardlink, { force: true });
  }

  // 3. Special mode bits (0o2600 setgid) must be detected and stripped to 0o600.
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });
  const specialStore = new SqliteAuthorityStore(dir, "special-mode-bits-goal");
  const spSeed = await specialStore.commitAuthority(authorityStoreCommitFixture(null, "sp-1", 1, 1));
  assert.equal(spSeed.status, "applied");
  if (spSeed.status !== "applied") return;
  closeSqliteAuthorityHandles(specialStore.path);
  let setgidApplied = false;
  try {
    chmodSync(specialStore.path, 0o2600);
    setgidApplied = (statSync(specialStore.path).mode & 0o7777) === 0o2600;
  } catch {
    // Some container filesystems disallow setgid bit; skip only if chmod(0o2600) itself fails.
  }
  if (setgidApplied) {
    const spNext = await specialStore.commitAuthority(
      authorityStoreCommitFixture(spSeed.provider_revision, "sp-2", 2, 2),
    );
    assert.equal(spNext.status, "applied");
    assert.equal(statSync(specialStore.path).mode & 0o7777, 0o600);
  }

  // 4. Float journalSizeLimitBytes rejected; pool NaN / overflow config clamped safely; idleTtlMs: 0 evicts idle handles.
  assert.throws(() => new SqliteAuthorityStore(dir, "float-limit", { journalSizeLimitBytes: 0.5 }), RangeError);
  assert.throws(() => new SqliteAuthorityStore(dir, "float-limit-2", { journalSizeLimitBytes: 1024.75 }), RangeError);
  const safePool = configureSqliteAuthorityPool({ maxEntries: Number.NaN, idleTtlMs: 9_999_999_999 });
  assert.equal(Number.isInteger(safePool.maxEntries), true);
  assert.ok(safePool.idleTtlMs <= 2_147_483_647);
  await specialStore.loadAuthority();
  assert.ok(sqliteAuthorityPoolStats().idleCount >= 1);
  configureSqliteAuthorityPool({ idleTtlMs: 0 });
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0, "idleTtlMs: 0 must immediately evict idle handles");

  // 5. Small journalSizeLimitBytes (64 KiB) converges WAL size purely via SqliteAuthorityStore commits (NO manual PRAGMA wal_checkpoint!)
  //    for BOTH default 4 KiB pages AND 16 KiB pages (proving wal_autocheckpoint derives from PRAGMA page_size).
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 8, idleTtlMs: 30_000 });
  const walLimit = 64 * 1024;
  for (const [goalName, preconfigurePageSize] of [
    ["auto-converge-wal-4k-goal", null],
    ["auto-converge-wal-16k-goal", 16_384],
  ] as const) {
    const pageBytes = preconfigurePageSize ?? 4096;
    const boundedStore = new SqliteAuthorityStore(dir, goalName, {
      journalSizeLimitBytes: walLimit,
    });
    if (preconfigurePageSize !== null) {
      // Pre-create an empty 16 KiB page database (user_version = 0, no user tables) with private mode.
      const prep = new driver.DatabaseSync(boundedStore.path, { allowExtension: false });
      try {
        prep.exec(`PRAGMA page_size = ${preconfigurePageSize}; PRAGMA journal_mode = WAL;`);
      } finally {
        prep.close();
      }
      chmodSync(boundedStore.path, 0o600);
    }
    let prevRev: string | null = null;
    const steadyWalSizes: number[] = [];
    for (let step = 1; step <= 20; step += 1) {
      const commit = authorityStoreCommitFixture(prevRev, `ac-${goalName}-${step}`, step, 1);
      commit.next_projection = { ...commit.next_projection, payload: "x".repeat(16 * 1024), step };
      const applied = await boundedStore.commitAuthority(commit);
      assert.equal(applied.status, "applied");
      if (applied.status !== "applied") return;
      prevRev = applied.provider_revision;
      if (step >= 11 && existsSync(`${boundedStore.path}-wal`)) {
        steadyWalSizes.push(statSync(`${boundedStore.path}-wal`).size);
      }
    }
    // Two small tail commits clear the 16 KiB payload and then trigger a WAL reset with minimal frames,
    // truncating -wal down to <= walLimit + one-commit slack (far below the ~262 KiB bug when assuming 4 KiB pages).
    for (const tailIdx of [21, 22]) {
      const tailCommit = authorityStoreCommitFixture(prevRev, `ac-${goalName}-tail-${tailIdx}`, tailIdx, 1);
      const tailApplied = await boundedStore.commitAuthority(tailCommit);
      assert.equal(tailApplied.status, "applied");
      if (tailApplied.status !== "applied") return;
      prevRev = tailApplied.provider_revision;
    }
    const walPath = `${boundedStore.path}-wal`;
    if (existsSync(walPath)) {
      const walBytes = statSync(walPath).size;
      assert.ok(
        walBytes <= walLimit + pageBytes + 4096,
        `expected autocheckpointed WAL near ${walLimit} for ${goalName}, got ${walBytes}`,
      );
    }
    for (const sample of steadyWalSizes) {
      assert.ok(
        sample <= walLimit + Math.max(32 * 1024, 4 * pageBytes),
        `expected steady-state WAL for ${goalName} to stay bounded near ${walLimit}, got ${sample}`,
      );
    }
    const audit = await boundedStore.verifyAuthorityHistory();
    assert.equal(audit.status, "verified");
    closeSqliteAuthorityHandles(boundedStore.path);
  }
});
