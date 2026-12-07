/** One qualified physical SQLite snapshot owner for archive and format-upgrade IO. */
import {lstatSync} from "node:fs";
import {open, unlink} from "node:fs/promises";
import {dirname, isAbsolute, resolve} from "node:path";
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {
  SqliteHardeningError,
  applyReadOnlySqlitePragmas,
  applyWritableSqlitePragmas,
  assertNoPreexistingSqliteSidecars,
  assertRegularSqliteFile,
  ensurePrivateSqliteModes,
  ensurePrivateSqliteParentDir,
  isPrivatePosixMode,
  posixExclusiveCreateFlags,
  posixNoFollowReadWriteFlags,
  sqliteNonCreatingWriteLocation,
  verifyOpenedSqliteTarget,
  type VerifiedFileId,
} from "./sqlite_file_hardening.ts";
import {sqliteAuthorityRuntime, type SqliteRuntimeInfo} from "./sqlite_runtime.ts";

async function cleanupReservedBackup(destination: string, reservedId: VerifiedFileId | null): Promise<void> {
  try {
    if (process.platform !== "win32" && reservedId) {
      const current = lstatSync(destination, {bigint: true, throwIfNoEntry: false});
      if (current && !current.isSymbolicLink() && current.isFile() &&
          current.dev === reservedId.dev && current.ino === reservedId.ino) {
        await unlink(destination);
      }
    } else {
      await unlink(destination);
    }
  } catch {
    // Preserve the primary failure.
  }
  for (const suffix of ["-wal", "-shm", "-journal"] as const) {
    try {
      const sidecar = `${destination}${suffix}`;
      const st = lstatSync(sidecar, {bigint: true, throwIfNoEntry: false});
      if (st && !st.isSymbolicLink() && st.isFile()) {
        await unlink(sidecar);
      }
    } catch {
      // Preserve the primary failure.
    }
  }
}

export async function snapshotSqliteDatabase(source: string, destination: string): Promise<SqliteRuntimeInfo> {
  if (typeof source !== "string" || typeof destination !== "string" ||
      source.length === 0 || destination.length === 0 ||
      source.includes("\0") || destination.includes("\0") ||
      !isAbsolute(source) || !isAbsolute(destination) || resolve(source) === resolve(destination)) {
    throw new Error("SQLite backup requires distinct absolute source and destination paths");
  }
  const resolvedSource = resolve(source);
  const resolvedDestination = resolve(destination);
  const {driver, info} = sqliteAuthorityRuntime();
  const sourceStat = assertRegularSqliteFile(resolvedSource, "SQLite backup source");
  const db = new driver.DatabaseSync(resolvedSource, {readOnly: true, allowExtension: false});
  let created = false;
  let reservedId: VerifiedFileId | null = null;
  try {
    verifyOpenedSqliteTarget(db, resolvedSource, sourceStat, "SQLite backup source");
    applyReadOnlySqlitePragmas(db);
    assertNoPreexistingSqliteSidecars(resolvedDestination, "SQLite backup destination");
    ensurePrivateSqliteParentDir(dirname(resolvedDestination));
    // Never replace a caller's existing file, including a symlink or source alias.
    const openFlags = process.platform !== "win32" ? posixExclusiveCreateFlags() : "wx";
    const reserved = await open(resolvedDestination, openFlags, 0o600);
    created = true;
    try {
      const reservedStat = await reserved.stat({bigint: true});
      reservedId = {dev: reservedStat.dev, ino: reservedStat.ino};
      if (process.platform !== "win32" && !isPrivatePosixMode(reservedStat.mode)) {
        const nextMode = Number(reservedStat.mode & 0o7777n) & 0o600;
        await reserved.chmod(nextMode);
        const after = await reserved.stat({bigint: true});
        if (!isPrivatePosixMode(after.mode)) {
          throw new SqliteHardeningError(
            "SQLite backup destination permissions remained non-private after chmod (EMODEUNCHANGED)",
            "permission",
            "EMODEUNCHANGED",
          );
        }
      }
    } finally { await reserved.close(); }
    await driver.backup(db, resolvedDestination);
    const postBackup = assertRegularSqliteFile(resolvedDestination, "SQLite backup destination");
    if (process.platform !== "win32" && reservedId &&
        (postBackup.dev !== reservedId.dev || postBackup.ino !== reservedId.ino)) {
      throw new SqliteHardeningError(
        "SQLite backup destination changed during backup (ETARGETCHANGED)",
        "detached",
        "ETARGETCHANGED",
      );
    }
    const copyLocation = process.platform !== "win32"
      ? sqliteNonCreatingWriteLocation(resolvedDestination)
      : resolvedDestination;
    const copy = new driver.DatabaseSync(copyLocation, {readOnly: false, allowExtension: false});
    try {
      const target = verifyOpenedSqliteTarget(copy, resolvedDestination, reservedId ?? postBackup,
        "SQLite backup destination");
      applyWritableSqlitePragmas(copy);
      ensurePrivateSqliteModes(target, "SQLite backup destination", {allowUnboundLooseSidecar: true});
      // The archive contains one standalone database, never a live WAL pair.
      copy.exec("PRAGMA journal_mode = DELETE;");
      const rows = copy.prepare("PRAGMA integrity_check").all();
      if (rows.length !== 1 || rows[0]?.integrity_check !== "ok") {
        throw new Error("SQLite backup integrity check failed");
      }
      ensurePrivateSqliteModes(target, "SQLite backup destination", {allowSidecarCleanup: true});
    } finally { copy.close(); }
    // Windows flush (FlushFileBuffers) requires write access; the snapshot bytes
    // are already complete, so update mode only permits the durability sync.
    if (process.platform === "win32") {
      assertRegularSqliteFile(resolvedDestination, "SQLite backup destination");
    }
    const syncFlags = process.platform !== "win32" ? posixNoFollowReadWriteFlags() : "r+";
    const handle = await open(resolvedDestination, syncFlags);
    try {
      if (process.platform !== "win32") {
        const st = await handle.stat({bigint: true});
        if (!st.isFile() || (reservedId && (st.dev !== reservedId.dev || st.ino !== reservedId.ino))) {
          throw new SqliteHardeningError(
            "SQLite backup destination changed before sync (ETARGETCHANGED)",
            "detached",
            "ETARGETCHANGED",
          );
        }
        if (!isPrivatePosixMode(st.mode)) {
          if (st.nlink > 1n) {
            throw new SqliteHardeningError(
              "SQLite backup destination has multiple hard links (EMULTILINK)",
              "permission",
              "EMULTILINK",
            );
          }
          await handle.chmod(Number(st.mode & 0o7777n) & 0o600);
          const after = await handle.stat({bigint: true});
          if (!isPrivatePosixMode(after.mode)) {
            throw new SqliteHardeningError(
              "SQLite backup destination permissions remained non-private after chmod (EMODEUNCHANGED)",
              "permission",
              "EMODEUNCHANGED",
            );
          }
        }
      }
      await handle.sync();
    } finally { await handle.close(); }
    return info;
  } catch (error) {
    if (created) await cleanupReservedBackup(resolvedDestination, reservedId);
    throw error;
  } finally { db.close(); }
}

export async function snapshotSqliteBackup(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "SQLite backup request");
  return {...await snapshotSqliteDatabase(
    requireNonEmptyString(request.source_path, "SQLite backup source"),
    requireNonEmptyString(request.destination_path, "SQLite backup destination"),
  )};
}
