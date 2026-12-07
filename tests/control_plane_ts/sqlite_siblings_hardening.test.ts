import assert from "node:assert/strict";
import {
  chmodSync,
  closeSync,
  constants as fsConstants,
  existsSync,
  linkSync,
  lstatSync,
  mkdirSync,
  openSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createRequire, syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import type { DatabaseSync, DatabaseSyncOptions } from "node:sqlite";
import test from "node:test";

import {
  peerMessage,
  peerRequestCandidates,
  updatePeerReceiver,
  withPeerMailbox,
} from "../../loopx/control_plane/collaboration/inbox_sqlite_reader.ts";
import { inspectAuthorityFormat } from "../../loopx/control_plane/coordination/authority_format_inspection.ts";
import { migrateSqliteAuthorityStoreV1ToV2 } from "../../loopx/control_plane/coordination/sqlite_authority_migration.ts";
import { closeSqliteAuthorityHandles } from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {
  SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES,
  SqliteAuthorityStore,
} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { snapshotSqliteDatabase } from "../../loopx/control_plane/coordination/sqlite_backup.ts";
import {
  SQLITE_HARDENED_BUSY_TIMEOUT_MS,
  SQLITE_HARDENED_JOURNAL_SIZE_LIMIT_BYTES,
  applyWritableSqlitePragmas,
} from "../../loopx/control_plane/coordination/sqlite_file_hardening.ts";
import { sqliteAuthorityRuntime } from "../../loopx/control_plane/coordination/sqlite_runtime.ts";
import { authorityStoreCommitFixture } from "./authority_store_conformance.ts";
import { createSqliteAuthorityStoreV1 } from "./sqlite_authority_v1_fixture.ts";

const cjsRequire = createRequire(import.meta.url);

interface ObservedHandle {
  readonly location: string;
  readonly options: DatabaseSyncOptions | undefined;
  readonly readOnly: boolean;
  readonly enableLoadExtensionBlocked: boolean;
  closed: boolean;
  pragmas: {
    busyTimeout: number | null;
    tempStore: number | null;
    queryOnly: number | null;
    journalSizeLimit: number | null;
    synchronous: number | null;
    foreignKeys: number | null;
  } | null;
}

async function tempDir(t: test.TestContext, prefix = "sqlite-siblings-harden-"): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), prefix));
  t.after(async () => {
    await rm(dir, { recursive: true, force: true });
  });
  return dir;
}

/**
 * Returns true when the current OS process is actually denied write access to a
 * read-only (`0o400`/`0o444`) file. Under root or `CAP_DAC_OVERRIDE` containers,
 * POSIX DAC write denial is bypassed even though file modes are still preserved.
 */
function processEnforcesReadOnlyMode(filePath: string): boolean {
  if (typeof process.getuid === "function" && process.getuid() === 0) return false;
  try {
    const fd = openSync(filePath, fsConstants.O_RDWR);
    closeSync(fd);
    return false;
  } catch (error) {
    const code = (error as NodeJS.ErrnoException | undefined)?.code;
    return code === "EACCES" || code === "EPERM" || code === "EROFS";
  }
}

/**
 * Intercept every `DatabaseSync` opened through either `sqliteAuthorityRuntime().driver`
 * or `node:sqlite`, capturing constructor options, verifying `enableLoadExtension(true)`
 * throws, reading live PRAGMA values immediately before `close()`, and proving every
 * handle is closed cleanly (no leaks).
 */
function installDatabaseSyncObserver(t: test.TestContext): ObservedHandle[] {
  const observed: ObservedHandle[] = [];
  const runtimeDriver = sqliteAuthorityRuntime().driver as unknown as {
    DatabaseSync: typeof DatabaseSync;
  };
  const builtinSqlite = cjsRequire("node:sqlite") as {
    DatabaseSync: typeof DatabaseSync;
  };
  const OriginalCtor = runtimeDriver.DatabaseSync;

  class ObservedDatabaseSync extends OriginalCtor {
    constructor(location: string | Buffer | URL, options?: DatabaseSyncOptions) {
      super(location, options);
      let enableLoadExtensionBlocked = false;
      try {
        this.enableLoadExtension(true);
      } catch {
        enableLoadExtensionBlocked = true;
      }
      const record: ObservedHandle = {
        location: String(location),
        options: options ? { ...options } : undefined,
        readOnly: options?.readOnly === true,
        enableLoadExtensionBlocked,
        closed: false,
        pragmas: null,
      };
      observed.push(record);

      const originalClose = this.close.bind(this);
      this.close = (() => {
        if (!record.closed) {
          try {
            record.pragmas = {
              busyTimeout: Number(this.prepare("PRAGMA busy_timeout").get()?.timeout ?? NaN),
              tempStore: Number(this.prepare("PRAGMA temp_store").get()?.temp_store ?? NaN),
              queryOnly: Number(this.prepare("PRAGMA query_only").get()?.query_only ?? NaN),
              journalSizeLimit: Number(
                this.prepare("PRAGMA journal_size_limit").get()?.journal_size_limit ?? NaN,
              ),
              synchronous: Number(this.prepare("PRAGMA synchronous").get()?.synchronous ?? NaN),
              foreignKeys: Number(this.prepare("PRAGMA foreign_keys").get()?.foreign_keys ?? NaN),
            };
          } catch {
            // Corrupt databases may fail PRAGMA queries before close.
          }
          record.closed = true;
        }
        return originalClose();
      }) as typeof this.close;
    }
  }

  runtimeDriver.DatabaseSync = ObservedDatabaseSync as unknown as typeof DatabaseSync;
  builtinSqlite.DatabaseSync = ObservedDatabaseSync as unknown as typeof DatabaseSync;
  syncBuiltinESMExports();
  t.after(() => {
    runtimeDriver.DatabaseSync = OriginalCtor;
    builtinSqlite.DatabaseSync = OriginalCtor;
    syncBuiltinESMExports();
  });
  return observed;
}

function createPeerMailboxFixture(root: string, options: { wal?: boolean; mode?: number } = {}): string {
  const folder = join(root, "peer-mailbox-v1");
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  const dbPath = join(folder, "messages.sqlite3");
  const { driver } = sqliteAuthorityRuntime();
  const db = new driver.DatabaseSync(dbPath, { allowExtension: false });
  try {
    if (options.wal) {
      db.exec("PRAGMA journal_mode = WAL;");
    }
    db.exec(`
      CREATE TABLE requests (
        request_id TEXT PRIMARY KEY,
        sender_scope TEXT NOT NULL,
        operation TEXT NOT NULL,
        receiver_scope TEXT NOT NULL,
        delivered_at TEXT NOT NULL,
        receiver_override TEXT,
        body TEXT NOT NULL,
        UNIQUE(sender_scope, operation)
      );
      CREATE TABLE results (
        request_id TEXT NOT NULL REFERENCES requests(request_id),
        result_key TEXT NOT NULL,
        sender_scope TEXT NOT NULL,
        recipient_scope TEXT NOT NULL,
        operation TEXT NOT NULL,
        body TEXT NOT NULL,
        consumed TEXT,
        PRIMARY KEY(request_id, result_key)
      );
    `);
    db.prepare(`INSERT INTO requests VALUES (?, ?, ?, ?, ?, NULL, ?)`).run(
      "req-001",
      "sender-a",
      "op-001",
      "receiver-a",
      "2026-01-01T00:00:00Z",
      JSON.stringify({ request_id: "req-001", body: "hello" }),
    );
  } finally {
    db.close();
  }
  if (process.platform !== "win32" && options.mode !== undefined) {
    chmodSync(dbPath, options.mode);
  }
  return dbPath;
}

function assertAllHandlesHardenedAndClosed(
  handles: readonly ObservedHandle[], label: string, busyTimeout = SQLITE_HARDENED_BUSY_TIMEOUT_MS,
): void {
  assert.ok(handles.length > 0, `${label}: expected at least one observed DatabaseSync handle`);
  for (const [index, handle] of handles.entries()) {
    assert.equal(
      handle.options?.allowExtension,
      false,
      `${label}[${index}] (${handle.location}) must pass allowExtension: false`,
    );
    assert.equal(
      handle.enableLoadExtensionBlocked,
      true,
      `${label}[${index}] (${handle.location}) must reject enableLoadExtension(true)`,
    );
    assert.equal(handle.closed, true, `${label}[${index}] (${handle.location}) leaked an unclosed handle`);
    assert.ok(handle.pragmas !== null, `${label}[${index}] (${handle.location}) must configure PRAGMAs before close`);
    assert.equal(handle.pragmas.busyTimeout, busyTimeout, `${label}[${index}] busy_timeout`);
    assert.equal(handle.pragmas.tempStore, 2, `${label}[${index}] temp_store must be MEMORY (2)`);
    assert.equal(handle.pragmas.foreignKeys, 1, `${label}[${index}] foreign_keys must be ON (1)`);
    if (handle.readOnly) {
      assert.equal(handle.pragmas.queryOnly, 1, `${label}[${index}] read-only handle must enforce query_only = ON`);
    } else {
      assert.equal(
        handle.pragmas.journalSizeLimit,
        SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES,
        `${label}[${index}] writable handle must enforce 64 MiB journal_size_limit`,
      );
      assert.equal(handle.pragmas.synchronous, 2, `${label}[${index}] writable handle must enforce synchronous = FULL`);
    }
  }
}

test("shared hardening constants stay synchronized with SqliteAuthorityStore and reject invalid journal limits or paths", async t => {
  assert.equal(SQLITE_HARDENED_JOURNAL_SIZE_LIMIT_BYTES, SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES);
  const dir = await tempDir(t);
  const { driver } = sqliteAuthorityRuntime();
  const mem = new driver.DatabaseSync(":memory:", { allowExtension: false });
  try {
    for (const invalid of [-1, 0.5, Number.NaN, Number.POSITIVE_INFINITY, 1e21, Number.MAX_SAFE_INTEGER + 1]) {
      assert.throws(
        () => applyWritableSqlitePragmas(mem, { journalSizeLimitBytes: invalid }),
        RangeError,
        `expected RangeError for journalSizeLimitBytes=${String(invalid)}`,
      );
    }
  } finally {
    mem.close();
  }

  // Invalid / NUL-byte paths fail closed across all 4 modules.
  assert.equal(
    migrateSqliteAuthorityStoreV1ToV2(join(dir, "bad\0dir"), "goal-a").reason_code,
    "migration_protocol_violation",
  );
  await assert.rejects(snapshotSqliteDatabase(join(dir, "bad\0src"), join(dir, "dest")), /distinct absolute/);
  await assert.rejects(snapshotSqliteDatabase(join(dir, "src"), join(dir, "bad\0dest")), /distinct absolute/);
  await assert.rejects(withPeerMailbox("", false, async () => "ok"), /non-empty path/);
  await assert.rejects(withPeerMailbox(join(dir, "bad\0root"), false, async () => "ok"), /non-empty path/);
  await assert.rejects(inspectAuthorityFormat(""), /non-empty path/);
  await assert.rejects(inspectAuthorityFormat(join(dir, "bad\0file")), /non-empty path/);
});

test("all 4 sibling SQLite modules enforce allowExtension: false, hardened PRAGMAs, and zero handle leaks", async t => {
  const dir = await tempDir(t);
  const migDir = join(dir, "mig");
  mkdirSync(migDir, { recursive: true, mode: 0o700 });
  const v1 = createSqliteAuthorityStoreV1(migDir, "obs-goal", [
    { operation_id: "op-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  const mailboxRoot = join(dir, "mailbox");
  createPeerMailboxFixture(mailboxRoot);

  const observed = installDatabaseSyncObserver(t);

  // 1. sqlite_authority_migration.ts (plan RO + execute RO/RW/RO)
  const beforeMig = observed.length;
  const planned = migrateSqliteAuthorityStoreV1ToV2(migDir, "obs-goal");
  assert.equal(planned.status, "planned");
  const migrated = migrateSqliteAuthorityStoreV1ToV2(migDir, "obs-goal", { execute: true });
  assert.equal(migrated.status, "migrated", JSON.stringify(migrated));
  const migHandles = observed.slice(beforeMig);
  assert.ok(migHandles.some((h) => h.readOnly), "migration must open read-only inspection/verification handles");
  assert.ok(migHandles.some((h) => !h.readOnly), "migration must open writable migration handle");
  assertAllHandlesHardenedAndClosed(migHandles, "sqlite_authority_migration");

  // 2. sqlite_backup.ts (source RO + destination RW)
  const beforeBackup = observed.length;
  const backupPath = join(dir, "nested", "backups", "snapshot.sqlite");
  await snapshotSqliteDatabase(v1.path, backupPath);
  const backupHandles = observed.slice(beforeBackup);
  assert.equal(backupHandles.filter((h) => h.readOnly).length, 1, "backup opens 1 read-only source handle");
  assert.equal(backupHandles.filter((h) => !h.readOnly).length, 1, "backup opens 1 writable destination handle");
  assertAllHandlesHardenedAndClosed(backupHandles, "sqlite_backup");

  // 3. authority_format_inspection.ts (RO)
  const beforeInspect = observed.length;
  const inspected = await inspectAuthorityFormat(v1.path);
  assert.equal(inspected.artifact_kind, "authority_store");
  assert.equal(inspected.provider, "sqlite");
  const inspectHandles = observed.slice(beforeInspect);
  assert.equal(inspectHandles.length, 1);
  assert.equal(inspectHandles[0]!.readOnly, true);
  assertAllHandlesHardenedAndClosed(inspectHandles, "authority_format_inspection");

  // 4. inbox_sqlite_reader.ts (RO + RW)
  const beforeInbox = observed.length;
  await withPeerMailbox(mailboxRoot, false, async () => {
    assert.deepEqual([...peerRequestCandidates(join(mailboxRoot, "entries", "receiver-a"), "", [], "inbox")], ["req-001"]);
    assert.throws(
      () => updatePeerReceiver(join(mailboxRoot, "entries", "receiver-a", "req-001.json"), { seen: true }),
      /readonly|read-only/i,
    );
  });
  await withPeerMailbox(mailboxRoot, true, async () => {
    updatePeerReceiver(join(mailboxRoot, "entries", "receiver-a", "req-001.json"), { request_id: "req-001", seen: true });
    const msg = peerMessage(join(mailboxRoot, "entries", "receiver-a", "req-001.json"));
    assert.equal(msg?.seen, true);
  });
  const inboxHandles = observed.slice(beforeInbox);
  assert.equal(inboxHandles.filter((h) => h.readOnly).length, 1, "inbox reader opens 1 RO handle");
  assert.equal(inboxHandles.filter((h) => !h.readOnly).length, 1, "inbox reader opens 1 RW handle");
  // Retrying outside the shared Effect loop preserves other mailbox work.
  assertAllHandlesHardenedAndClosed(inboxHandles, "inbox_sqlite_reader", 0);

  // 5. Error paths must also close every handle (no leaks).
  const beforeErr = observed.length;
  const corruptPath = join(dir, "corrupt.sqlite");
  writeFileSync(corruptPath, Buffer.concat([Buffer.from("SQLite format 3\0"), Buffer.alloc(512, 0xff)]));
  await assert.rejects(snapshotSqliteDatabase(corruptPath, join(dir, "corrupt-dest.sqlite")));
  await assert.rejects(inspectAuthorityFormat(corruptPath));
  await assert.rejects(
    withPeerMailbox(mailboxRoot, false, async () => {
      throw new Error("boom inside mailbox callback");
    }),
    /boom inside mailbox callback/,
  );
  const errHandles = observed.slice(beforeErr);
  assert.ok(errHandles.length >= 2);
  for (const h of errHandles) {
    assert.equal(h.options?.allowExtension, false);
    assert.equal(h.closed, true, `error-path handle ${h.location} was not closed`);
  }
});

test("POSIX migration hardening tightens loose DB + WAL/SHM + special bits, preserves 0400, rejects symlinks and multi-hardlinks", {
  skip: process.platform === "win32",
}, async t => {
  const dir = await tempDir(t);
  const { driver } = sqliteAuthorityRuntime();

  // 1. Loose 0644 V1 DB with loose 0644 -wal/-shm sidecars pinned by concurrent reader.
  const looseDir = join(dir, "loose");
  mkdirSync(looseDir, { recursive: true, mode: 0o700 });
  const looseV1 = createSqliteAuthorityStoreV1(looseDir, "loose-goal", [
    { operation_id: "l-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  // Ensure WAL mode + active -wal/-shm sidecars exist with loose 0644 perms.
  const pinWriter = new driver.DatabaseSync(looseV1.path, { allowExtension: false });
  pinWriter.exec("PRAGMA journal_mode = WAL;");
  const pinReader = new driver.DatabaseSync(looseV1.path, { readOnly: true, allowExtension: false });
  try {
    pinReader.exec("BEGIN");
    pinReader.prepare("SELECT COUNT(*) FROM commits").get();
    pinWriter.close();

    // Plan (read-only) must NOT mutate permissions!
    chmodSync(looseV1.path, 0o644);
    if (existsSync(`${looseV1.path}-wal`)) chmodSync(`${looseV1.path}-wal`, 0o644);
    if (existsSync(`${looseV1.path}-shm`)) chmodSync(`${looseV1.path}-shm`, 0o644);

    const planned = migrateSqliteAuthorityStoreV1ToV2(looseDir, "loose-goal");
    assert.equal(planned.status, "planned");
    assert.equal(statSync(looseV1.path).mode & 0o7777, 0o644, "dry-run plan must not mutate file mode");

    // Execute migration tightens main DB and WAL/SHM sidecars to 0600.
    const migrated = migrateSqliteAuthorityStoreV1ToV2(looseDir, "loose-goal", { execute: true });
    assert.equal(migrated.status, "migrated", JSON.stringify(migrated));
    assert.equal(statSync(looseV1.path).mode & 0o7777, 0o600);
    if (existsSync(`${looseV1.path}-wal`)) {
      assert.equal(statSync(`${looseV1.path}-wal`).mode & 0o7777, 0o600, "-wal sidecar must be tightened to 0600");
    }
    if (existsSync(`${looseV1.path}-shm`)) {
      assert.equal(statSync(`${looseV1.path}-shm`).mode & 0o7777, 0o600, "-shm sidecar must be tightened to 0600");
    }
  } finally {
    try { pinReader.exec("ROLLBACK"); } catch { /* ignore */ }
    pinReader.close();
  }

  // 2. Special mode bits (0o7777 mask: sticky 0o1644 and setgid 0o2600 when supported) stripped to 0o600.
  for (const mode of [0o1644, 0o2600] as const) {
    const specialDir = join(dir, `special-${mode.toString(8)}`);
    mkdirSync(specialDir, { recursive: true, mode: 0o700 });
    const spV1 = createSqliteAuthorityStoreV1(specialDir, "special-goal", [
      { operation_id: "sp-1", projection: { authority_revision: 1, todos: [] } },
    ]);
    try {
      chmodSync(spV1.path, mode);
    } catch {
      continue;
    }
    if ((statSync(spV1.path).mode & 0o7777) !== mode) continue;
    const res = migrateSqliteAuthorityStoreV1ToV2(specialDir, "special-goal", { execute: true });
    assert.equal(res.status, "migrated", JSON.stringify(res));
    assert.equal(
      statSync(spV1.path).mode & 0o7777,
      0o600,
      `mode 0o${mode.toString(8)} must be stripped to 0o600`,
    );
  }

  // 3. 0400 and 0444 read-only V1 DBs preserve read-only status (never promoted to 0600).
  //    Each mode uses its own fixture so root / CAP_DAC_OVERRIDE containers still exercise both paths.
  const ro400Dir = join(dir, "ro400");
  mkdirSync(ro400Dir, { recursive: true, mode: 0o700 });
  const ro400V1 = createSqliteAuthorityStoreV1(ro400Dir, "ro-400-goal", [
    { operation_id: "ro-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  chmodSync(ro400V1.path, 0o400);
  try {
    assert.equal(migrateSqliteAuthorityStoreV1ToV2(ro400Dir, "ro-400-goal").status, "planned");
    assert.equal(statSync(ro400V1.path).mode & 0o7777, 0o400);
    const deniesWrite400 = processEnforcesReadOnlyMode(ro400V1.path);
    const attempt400 = migrateSqliteAuthorityStoreV1ToV2(ro400Dir, "ro-400-goal", { execute: true });
    assert.equal(statSync(ro400V1.path).mode & 0o7777, 0o400, "0400 read-only DB must never be made writable");
    if (deniesWrite400) {
      assert.equal(attempt400.status, "failed");
    }
  } finally {
    chmodSync(ro400V1.path, 0o600);
  }

  const ro444Dir = join(dir, "ro444");
  mkdirSync(ro444Dir, { recursive: true, mode: 0o700 });
  const ro444V1 = createSqliteAuthorityStoreV1(ro444Dir, "ro-444-goal", [
    { operation_id: "ro-444-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  chmodSync(ro444V1.path, 0o444);
  try {
    const deniesWrite444 = processEnforcesReadOnlyMode(ro444V1.path);
    const attempt444 = migrateSqliteAuthorityStoreV1ToV2(ro444Dir, "ro-444-goal", { execute: true });
    assert.equal(statSync(ro444V1.path).mode & 0o200, 0, "0444 read-only DB must never gain write bit");
    if (deniesWrite444) {
      assert.equal(attempt444.status, "failed");
    } else if (attempt444.status === "migrated") {
      assert.equal(statSync(ro444V1.path).mode & 0o7777, 0o400, "privileged migration strips 0444 to 0400");
    }
  } finally {
    chmodSync(ro444V1.path, 0o600);
  }

  // 4. Two-phase atomic tightening rejects multi-hardlink -wal WITHOUT mutating loose main DB.
  const hlDir = join(dir, "hardlink");
  mkdirSync(hlDir, { recursive: true, mode: 0o700 });
  const hlV1 = createSqliteAuthorityStoreV1(hlDir, "hl-goal", [
    { operation_id: "hl-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  const hlSetup = new driver.DatabaseSync(hlV1.path, { allowExtension: false });
  hlSetup.exec("PRAGMA journal_mode = WAL;");
  const hlReader = new driver.DatabaseSync(hlV1.path, { readOnly: true, allowExtension: false });
  const walHardlink = join(hlDir, "wal-extra-link");
  try {
    hlReader.exec("BEGIN");
    hlReader.prepare("SELECT COUNT(*) FROM commits").get();
    hlSetup.close();
    chmodSync(hlV1.path, 0o644);
    chmodSync(`${hlV1.path}-wal`, 0o644);
    linkSync(`${hlV1.path}-wal`, walHardlink);
    const blocked = migrateSqliteAuthorityStoreV1ToV2(hlDir, "hl-goal", { execute: true });
    assert.equal(blocked.status, "failed");
    assert.match(String(blocked.reason), /EMULTILINK/);
    assert.equal(
      statSync(hlV1.path).mode & 0o7777,
      0o644,
      "two-phase tightening must abort before mutating main DB when sidecar has nlink > 1",
    );
  } finally {
    try { hlReader.exec("ROLLBACK"); } catch { /* ignore */ }
    hlReader.close();
  }

  // 5. Symlinked DB path, dangling symlink, and symlinked -wal sidecar fail closed.
  const symDir = join(dir, "symlink-mig");
  mkdirSync(symDir, { recursive: true, mode: 0o700 });
  const realDir = join(dir, "real-mig");
  mkdirSync(realDir, { recursive: true, mode: 0o700 });
  const realV1 = createSqliteAuthorityStoreV1(realDir, "sym-goal", [
    { operation_id: "s-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  chmodSync(realV1.path, 0o644);
  const symPath = join(symDir, realV1.path.slice(realDir.length + 1));
  symlinkSync(realV1.path, symPath);
  const symRes = migrateSqliteAuthorityStoreV1ToV2(symDir, "sym-goal", { execute: true });
  assert.equal(symRes.status, "failed");
  assert.equal(symRes.reason_code, "migration_protocol_violation");
  assert.equal(statSync(realV1.path).mode & 0o7777, 0o644, "rejected symlink must not mutate target");

  const dangDir = join(dir, "dangling-mig");
  mkdirSync(dangDir, { recursive: true, mode: 0o700 });
  const dangPath = join(dangDir, realV1.path.slice(realDir.length + 1));
  symlinkSync(join(dir, "nonexistent.sqlite"), dangPath);
  const dangRes = migrateSqliteAuthorityStoreV1ToV2(dangDir, "sym-goal");
  assert.equal(dangRes.status, "failed");
  assert.equal(dangRes.reason_code, "migration_protocol_violation", "dangling symlink must not report missing");

  const sidecarSymDir = join(dir, "sidecar-sym-mig");
  mkdirSync(sidecarSymDir, { recursive: true, mode: 0o700 });
  const scV1 = createSqliteAuthorityStoreV1(sidecarSymDir, "sc-goal", [
    { operation_id: "sc-1", projection: { authority_revision: 1, todos: [] } },
  ]);
  const decoy = join(dir, "decoy.txt");
  writeFileSync(decoy, "do-not-touch", { mode: 0o644 });
  symlinkSync(decoy, `${scV1.path}-wal`);
  const scRes = migrateSqliteAuthorityStoreV1ToV2(sidecarSymDir, "sc-goal", { execute: true });
  assert.equal(scRes.status, "failed");
  assert.equal(scRes.reason_code, "migration_protocol_violation");
  assert.equal(statSync(decoy).mode & 0o7777, 0o644);
});

test("POSIX backup hardening creates 0700 parent dir + 0600 snapshot, preserves 0400/0644 source, and rejects symlinks", {
  skip: process.platform === "win32",
}, async t => {
  const dir = await tempDir(t);
  const srcDir = join(dir, "src");
  mkdirSync(srcDir, { recursive: true, mode: 0o700 });
  const store = new SqliteAuthorityStore(srcDir, "backup-harden-goal");
  const applied = await store.commitAuthority(authorityStoreCommitFixture(null, "b-1", 1, 1));
  assert.equal(applied.status, "applied");

  // 1. Source with 0400 read-only succeeds even under permissive umask 0000; source stays 0400;
  //    nested parent dir is 0700 and snapshot is 0600.
  closeSqliteAuthorityHandles(store.path);
  chmodSync(store.path, 0o400);
  const prevUmask = process.umask(0o000);
  try {
    const nestedDest = join(dir, "private-parent", "sub", "snap.sqlite");
    await snapshotSqliteDatabase(store.path, nestedDest);
    assert.equal(statSync(store.path).mode & 0o7777, 0o400, "backup must not mutate 0400 source mode");
    assert.equal(statSync(dirname(nestedDest)).mode & 0o7777, 0o700, "created parent dir must be 0700");
    assert.equal(statSync(dirname(dirname(nestedDest))).mode & 0o7777, 0o700, "outer created parent dir must be 0700");
    assert.equal(statSync(nestedDest).mode & 0o7777, 0o600, "snapshot must have 0600 mode");
  } finally {
    process.umask(prevUmask);
    chmodSync(store.path, 0o600);
  }

  // 2. Loose 0644 source is NOT mutated by read-only backup, while destination is 0600.
  chmodSync(store.path, 0o644);
  const dest2 = join(dir, "snap2.sqlite");
  await snapshotSqliteDatabase(store.path, dest2);
  assert.equal(statSync(store.path).mode & 0o7777, 0o644, "backup must not mutate loose source mode");
  assert.equal(statSync(dest2).mode & 0o7777, 0o600);

  // 3. Symlinked source and symlinked source -wal sidecar rejected without creating destination.
  const srcLink = join(dir, "source-symlink.sqlite");
  symlinkSync(store.path, srcLink);
  const destFromLink = join(dir, "from-link.sqlite");
  await assert.rejects(snapshotSqliteDatabase(srcLink, destFromLink), /symbolic link/);
  assert.equal(existsSync(destFromLink), false);

  const srcWalDecoy = join(dir, "source-wal-decoy");
  writeFileSync(srcWalDecoy, "decoy", { mode: 0o644 });
  await rm(`${store.path}-wal`, { force: true });
  symlinkSync(srcWalDecoy, `${store.path}-wal`);
  const destFromSymWal = join(dir, "from-sym-wal.sqlite");
  try {
    await assert.rejects(snapshotSqliteDatabase(store.path, destFromSymWal), /symbolic link/);
    assert.equal(existsSync(destFromSymWal), false);
  } finally {
    await rm(`${store.path}-wal`, { force: true });
  }

  // 4. Pre-planted symlinked destination sidecar rejected without creating destination or touching target.
  const decoy = join(dir, "backup-sidecar-decoy");
  writeFileSync(decoy, "decoy", { mode: 0o644 });
  const destWithBadSidecar = join(dir, "dest-bad-sidecar.sqlite");
  symlinkSync(decoy, `${destWithBadSidecar}-journal`);
  await assert.rejects(snapshotSqliteDatabase(store.path, destWithBadSidecar), /symbolic link/);
  assert.equal(existsSync(destWithBadSidecar), false);
  assert.equal(statSync(decoy).mode & 0o7777, 0o644);
});

test("POSIX inbox reader hardening preserves mode on RO, tightens loose/special bits on RW, preserves 0400, and rejects symlinks/hardlinks", {
  skip: process.platform === "win32",
}, async t => {
  const dir = await tempDir(t);
  const { driver } = sqliteAuthorityRuntime();

  // 1. Read-only mode NEVER mutates 0644 or 0400, and rejects writes via query_only=ON.
  const roRoot = join(dir, "ro-mailbox");
  const roDb = createPeerMailboxFixture(roRoot, { mode: 0o644 });
  await withPeerMailbox(roRoot, false, async () => {
    assert.deepEqual([...peerRequestCandidates(join(roRoot, "entries", "receiver-a"), "", [], "inbox")], ["req-001"]);
  });
  assert.equal(statSync(roDb).mode & 0o7777, 0o644, "read-only inbox reader must not mutate 0644 mode");

  chmodSync(roDb, 0o400);
  try {
    await withPeerMailbox(roRoot, false, async () => {
      assert.deepEqual([...peerRequestCandidates(join(roRoot, "entries", "receiver-a"), "", [], "inbox")], ["req-001"]);
    });
    assert.equal(statSync(roDb).mode & 0o7777, 0o400);

    // Writable open on 0400 preserves 0400 (never adds write bit) and rejects write for non-privileged processes.
    const deniesInboxWrite = processEnforcesReadOnlyMode(roDb);
    if (deniesInboxWrite) {
      await assert.rejects(
        withPeerMailbox(roRoot, true, async () => {
          updatePeerReceiver(join(roRoot, "entries", "receiver-a", "req-001.json"), { request_id: "req-001" });
        }),
        /readonly|read-only/i,
      );
    } else {
      await withPeerMailbox(roRoot, true, async () => {
        updatePeerReceiver(join(roRoot, "entries", "receiver-a", "req-001.json"), { request_id: "req-001" });
      });
    }
    assert.equal(statSync(roDb).mode & 0o7777, 0o400, "writable inbox open must preserve 0400 read-only mode");
  } finally {
    chmodSync(roDb, 0o600);
  }

  // 2. Writable mode tightens 0644 + 0o1644 + WAL/SHM sidecars to 0600.
  const rwRoot = join(dir, "rw-mailbox");
  const rwDb = createPeerMailboxFixture(rwRoot, { wal: true, mode: 0o1644 });
  const rwPin = new driver.DatabaseSync(rwDb, { readOnly: true, allowExtension: false });
  try {
    rwPin.exec("BEGIN");
    rwPin.prepare("SELECT COUNT(*) FROM requests").get();
    if (existsSync(`${rwDb}-wal`)) chmodSync(`${rwDb}-wal`, 0o644);
    if (existsSync(`${rwDb}-shm`)) chmodSync(`${rwDb}-shm`, 0o644);

    await withPeerMailbox(rwRoot, true, async () => {
      updatePeerReceiver(join(rwRoot, "entries", "receiver-a", "req-001.json"), { request_id: "req-001", ok: true });
    });
    assert.equal(statSync(rwDb).mode & 0o7777, 0o600);
    if (existsSync(`${rwDb}-wal`)) assert.equal(statSync(`${rwDb}-wal`).mode & 0o7777, 0o600);
    if (existsSync(`${rwDb}-shm`)) assert.equal(statSync(`${rwDb}-shm`).mode & 0o7777, 0o600);
  } finally {
    try { rwPin.exec("ROLLBACK"); } catch { /* ignore */ }
    rwPin.close();
  }

  // 3. Multi-hardlink loose mailbox fails closed with EMULTILINK without mutating mode.
  const hlRoot = join(dir, "hl-mailbox");
  const hlDb = createPeerMailboxFixture(hlRoot, { mode: 0o644 });
  linkSync(hlDb, join(dir, "hl-mailbox-alias"));
  await assert.rejects(
    withPeerMailbox(hlRoot, true, async () => "unreachable"),
    /EMULTILINK/,
  );
  assert.equal(statSync(hlDb).mode & 0o7777, 0o644);

  // 4. Missing messages.sqlite3 inside existing peer-mailbox-v1 never silently creates an empty DB.
  const emptyDirRoot = join(dir, "empty-folder-mailbox");
  mkdirSync(join(emptyDirRoot, "peer-mailbox-v1"), { recursive: true, mode: 0o700 });
  await assert.rejects(withPeerMailbox(emptyDirRoot, true, async () => "unreachable"), /ENOENT/);
  assert.equal(existsSync(join(emptyDirRoot, "peer-mailbox-v1", "messages.sqlite3")), false);

  // 5. Symlinked peer-mailbox-v1 directory, symlinked DB, and symlinked -wal sidecar rejected.
  const symDirRoot = join(dir, "sym-dir-mailbox");
  mkdirSync(symDirRoot, { recursive: true, mode: 0o700 });
  symlinkSync(join(roRoot, "peer-mailbox-v1"), join(symDirRoot, "peer-mailbox-v1"));
  await assert.rejects(withPeerMailbox(symDirRoot, false, async () => "unreachable"), /regular directory/);

  const symFileRoot = join(dir, "sym-file-mailbox");
  mkdirSync(join(symFileRoot, "peer-mailbox-v1"), { recursive: true, mode: 0o700 });
  symlinkSync(roDb, join(symFileRoot, "peer-mailbox-v1", "messages.sqlite3"));
  await assert.rejects(withPeerMailbox(symFileRoot, false, async () => "unreachable"), /symbolic link/);

  const symWalRoot = join(dir, "sym-wal-mailbox");
  const symWalDb = createPeerMailboxFixture(symWalRoot);
  const decoy = join(dir, "inbox-decoy");
  writeFileSync(decoy, "decoy", { mode: 0o644 });
  symlinkSync(decoy, `${symWalDb}-wal`);
  await assert.rejects(withPeerMailbox(symWalRoot, true, async () => "unreachable"), /symbolic link/);
  assert.equal(lstatSync(decoy).mode & 0o7777, 0o644);
});

test("POSIX authority format inspection preserves file modes and rejects symlinked files, backup entries, and sidecars", {
  skip: process.platform === "win32",
}, async t => {
  const dir = await tempDir(t);
  const storeDir = join(dir, "store");
  mkdirSync(storeDir, { recursive: true, mode: 0o700 });
  const store = new SqliteAuthorityStore(storeDir, "inspect-harden-goal");
  assert.equal((await store.commitAuthority(authorityStoreCommitFixture(null, "i-1", 1, 1))).status, "applied");

  // 1. Read-only inspection leaves both 0644 and 0400 completely untouched.
  closeSqliteAuthorityHandles(store.path);
  chmodSync(store.path, 0o644);
  const res644 = await inspectAuthorityFormat(store.path);
  assert.equal(res644.artifact_kind, "authority_store");
  assert.equal(statSync(store.path).mode & 0o7777, 0o644, "inspection must not mutate 0644 mode");

  chmodSync(store.path, 0o400);
  try {
    const res400 = await inspectAuthorityFormat(store.path);
    assert.equal(res400.artifact_kind, "authority_store");
    assert.equal(statSync(store.path).mode & 0o7777, 0o400, "inspection must not mutate 0400 mode");
  } finally {
    chmodSync(store.path, 0o600);
  }

  // 2. Symlinked SQLite DB, symlinked JSON file, and dangling symlink are rejected.
  const linkPath = join(dir, "linked.sqlite");
  symlinkSync(store.path, linkPath);
  await assert.rejects(inspectAuthorityFormat(linkPath), /symbolic link/);

  const realJson = join(dir, "real.json");
  writeFileSync(realJson, JSON.stringify({ schema_version: "unknown" }));
  const jsonLink = join(dir, "linked.json");
  symlinkSync(realJson, jsonLink);
  await assert.rejects(inspectAuthorityFormat(jsonLink), /symbolic link/);

  const danglingPath = join(dir, "dangling.sqlite");
  symlinkSync(join(dir, "missing.sqlite"), danglingPath);
  await assert.rejects(inspectAuthorityFormat(danglingPath), /symbolic link/);

  // 3. Symlinked -wal sidecar rejected before SQLite opens it.
  const decoy = join(dir, "inspect-decoy");
  writeFileSync(decoy, "decoy", { mode: 0o644 });
  await rm(`${store.path}-wal`, { force: true });
  symlinkSync(decoy, `${store.path}-wal`);
  try {
    await assert.rejects(inspectAuthorityFormat(store.path), /symbolic link/);
  } finally {
    await rm(`${store.path}-wal`, { force: true });
  }

  // 4. Symlinked manifest.json inside a backup directory is rejected.
  const backupDir = join(dir, "backup-pkg");
  mkdirSync(backupDir, { recursive: true, mode: 0o700 });
  const outsideManifest = join(dir, "outside-manifest.json");
  writeFileSync(outsideManifest, JSON.stringify({ schema_version: "loopx_authority_format_upgrade_v0" }));
  symlinkSync(outsideManifest, join(backupDir, "manifest.json"));
  await assert.rejects(inspectAuthorityFormat(backupDir), /ELOOP|symbolic link/);

  // 5. Unsupported SQLite version never returns NaN for database_version.
  const oddDbPath = join(dir, "odd-version.sqlite");
  const { driver } = sqliteAuthorityRuntime();
  const oddDb = new driver.DatabaseSync(oddDbPath, { allowExtension: false });
  try {
    oddDb.exec("CREATE TABLE metadata (singleton INTEGER PRIMARY KEY, schema_version TEXT, goal_id TEXT, store_identity TEXT);");
    oddDb.exec("PRAGMA user_version = 99;");
  } finally {
    oddDb.close();
  }
  const oddRes = await inspectAuthorityFormat(oddDbPath);
  assert.equal(oddRes.status, "unsupported");
  assert.equal(Number.isFinite(oddRes.database_version), true);
  assert.equal(oddRes.database_version, 99);
});
