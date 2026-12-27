/** Read the same immutable peer messages that the publication adapter committed. */
import queries from "./peer_message_queries.json" with {type: "json"};
import {AsyncLocalStorage} from "node:async_hooks";
import {lstatSync} from "node:fs";
import {basename, dirname, join} from "node:path";
import sqlite, {type DatabaseSync, type StatementSync} from "node:sqlite";
import {
  SqliteHardeningError,
  type VerifiedSqliteTarget,
  applyReadOnlySqlitePragmas,
  applyWritableSqlitePragmas,
  assertRegularSqliteFile,
  ensurePrivateSqliteModes,
  sqliteNonCreatingWriteLocation,
  validateSqliteFilePath,
  verifyOpenedSqliteTarget,
} from "../coordination/sqlite_file_hardening.ts";
import {
  EffectRuntimePermanentIOError,
  EffectRuntimeRequestError,
  EffectRuntimeTransientIOError,
} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import type {JsonObject} from "../effect_program.ts";

const readers = new AsyncLocalStorage<DatabaseSync | null>();
const statementCache = new WeakMap<DatabaseSync, Map<string, StatementSync>>();

function cachedPrepare(db: DatabaseSync, sql: string): StatementSync {
  let cache = statementCache.get(db);
  if (!cache) {
    cache = new Map();
    statementCache.set(db, cache);
  }
  let stmt = cache.get(sql);
  if (!stmt) {
    stmt = db.prepare(sql);
    cache.set(sql, stmt);
  }
  return stmt;
}

export function assertFiniteJsonNumbers(value: unknown): void {
  const pending: unknown[] = [value];
  while (pending.length > 0) {
    const current = pending.pop();
    if (typeof current === "number") {
      if (!Number.isFinite(current)) throw new SyntaxError("non-finite number");
      continue;
    }
    if (current === null || typeof current !== "object") continue;
    if (Array.isArray(current)) {
      for (let i = 0; i < current.length; i += 1) pending.push(current[i]);
    } else {
      for (const field of Object.values(current as Record<string, unknown>)) {
        pending.push(field);
      }
    }
  }
}
const SQLITE_BUSY = 5;
const SQLITE_IOERR = 10;
const SQLITE_CORRUPT = 11;
const SQLITE_FULL = 13;
const SQLITE_CANTOPEN = 14;
const SQLITE_NOTADB = 26;
const SQLITE_READONLY_ROLLBACK = 776;

function sqliteErrorCode(error: unknown): number | null {
  if (typeof error !== "object" || error === null) return null;
  const {code, errcode} = error as {code?: unknown; errcode?: unknown};
  return code === "ERR_SQLITE_ERROR" && typeof errcode === "number" ? errcode : null;
}

export function isPeerMailboxBusy(error: unknown): boolean {
  return ((sqliteErrorCode(error) ?? 0) & 0xff) === SQLITE_BUSY;
}

function rethrowMailboxError(error: unknown, opening = false): never {
  const code = (sqliteErrorCode(error) ?? 0) & 0xff;
  if (code === SQLITE_CORRUPT || code === SQLITE_NOTADB) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox database is damaged. Restore the existing mailbox and retry the same operation.",
      "io_failure",
    );
  }
  if (opening && (code === SQLITE_CANTOPEN || (error instanceof SqliteHardeningError && error.code === "ENOENT"))) {
    throw unavailableMailbox(error instanceof SqliteHardeningError ? " (ENOENT)" : "");
  }
  if (code === SQLITE_BUSY) {
    throw new EffectRuntimeTransientIOError("Peer mailbox database is busy (SQLITE_BUSY). Retry the same Inbox operation.", "io_busy");
  }
  if (code === SQLITE_FULL) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox storage is full. Free disk space and retry the same Inbox operation.", "io_space_exhausted",
    );
  }
  if (error instanceof SqliteHardeningError && error.code === "ENOTREGULAR") {
    throw new EffectRuntimePermanentIOError(
      `${error.message}. Check disk space and storage access, then retry.`, "io_failure",
    );
  }
  if (code === SQLITE_CANTOPEN || code === SQLITE_IOERR) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox storage could not complete this Inbox operation. Check disk space and storage access, then retry.",
      "io_failure",
    );
  }
  throw error;
}

function unavailableMailbox(detail = ""): EffectRuntimePermanentIOError {
  return new EffectRuntimePermanentIOError(
    `Peer mailbox database cannot be opened${detail}. Restore the existing database or its access and retry the same operation.`,
    "io_failure",
  );
}

function assertSingleLinkSqliteSidecars(dbPath: string): void {
  for (const suffix of ["-wal", "-shm", "-journal"]) {
    const st = lstatSync(`${dbPath}${suffix}`, {bigint: true, throwIfNoEntry: false});
    if (st && st.nlink !== 1n) {
      throw new SqliteHardeningError(
        "peer mailbox database sidecar must not be hard-linked",
        "symlink",
        "EMLINK",
      );
    }
  }
}

function assertRegularMailboxRoot(resolvedRoot: string): void {
  const dirsToCheck = basename(resolvedRoot) === "manager-context" && basename(dirname(resolvedRoot)) === ".local"
    ? [dirname(resolvedRoot), resolvedRoot]
    : [resolvedRoot];
  for (const dirPath of dirsToCheck) {
    const st = lstatSync(dirPath, {bigint: true, throwIfNoEntry: false});
    if (!st) continue;
    if (st.isSymbolicLink() || !st.isDirectory()) {
      throw new SqliteHardeningError(
        "peer mailbox root must be a regular directory (symlinks are not permitted)",
        "symlink",
        st.isSymbolicLink() ? "ELOOP" : "ENOTDIR",
      );
    }
  }
}

function openMailbox(dbPath: string, writable: boolean): {db: DatabaseSync; target: VerifiedSqliteTarget} {
  let db: DatabaseSync | undefined;
  try {
    const preOpen = assertRegularSqliteFile(dbPath, "peer mailbox database");
    if (preOpen.nlink !== 1n) {
      throw new SqliteHardeningError(
        "peer mailbox database must not be hard-linked",
        "symlink",
        "EMLINK",
      );
    }
    assertSingleLinkSqliteSidecars(dbPath);
    // Encode the native Windows path to preserve the extended-length prefix.
    const location = !writable ? dbPath : process.platform === "win32"
      ? `file:${encodeURIComponent(dbPath)}?mode=rw`
      : sqliteNonCreatingWriteLocation(dbPath);
    db = new sqlite.DatabaseSync(location, {readOnly: !writable, allowExtension: false});
    const target = verifyOpenedSqliteTarget(db, dbPath, preOpen, "peer mailbox database");
    return {db, target};
  } catch (error) {
    db?.close();
    rethrowMailboxError(error, true);
  }
}

function recoverBeforeRead(db: DatabaseSync, dbPath: string): void {
  try {
    db.prepare("PRAGMA user_version").get();
  } catch (error) {
    if (sqliteErrorCode(error) !== SQLITE_READONLY_ROLLBACK) throw error;
    // Only journal recovery uses a writable handle. The caller's read stays read-only.
    const {db: recovery, target} = openMailbox(dbPath, true);
    try {
      applyWritableSqlitePragmas(recovery);
      recovery.exec("PRAGMA busy_timeout=0");
      ensurePrivateSqliteModes(target, "peer mailbox database");
      recovery.prepare("PRAGMA user_version").get();
      ensurePrivateSqliteModes(target, "peer mailbox database", {allowSidecarCleanup: true});
    } finally { recovery.close(); }
  }
}

export async function withPeerMailbox<T>(root: string, writable: boolean, read: () => Promise<T>): Promise<T> {
  const resolvedRoot = validateSqliteFilePath(root, "peer mailbox root");
  assertRegularMailboxRoot(resolvedRoot);
  const folder = join(resolvedRoot, "peer-mailbox-v1");
  const folderStat = lstatSync(folder, {bigint: true, throwIfNoEntry: false});
  const markerStat = lstatSync(`${folder}.initialized`, {bigint: true, throwIfNoEntry: false});
  if (markerStat && (markerStat.isSymbolicLink() || !markerStat.isFile() || markerStat.nlink !== 1n)) {
    throw new SqliteHardeningError(
      "peer mailbox marker must be a regular single-link file",
      "symlink",
      markerStat.isSymbolicLink() ? "ELOOP" : markerStat.isFile() ? "EMLINK" : "ENOTREGULAR",
    );
  }
  if (!folderStat) {
    if (!markerStat) return readers.run(null, read);
    throw unavailableMailbox();
  }
  if (folderStat.isSymbolicLink() || !folderStat.isDirectory()) {
    throw new SqliteHardeningError(
      "peer mailbox directory must be a regular directory (symlinks are not permitted)",
      "symlink",
      folderStat.isSymbolicLink() ? "ELOOP" : "ENOTDIR",
    );
  }
  const dbPath = join(folder, "messages.sqlite3");
  const {db, target} = openMailbox(dbPath, writable);
  try {
    if (writable) {
      applyWritableSqlitePragmas(db);
      ensurePrivateSqliteModes(target, "peer mailbox database");
    } else {
      applyReadOnlySqlitePragmas(db);
      recoverBeforeRead(db, dbPath);
    }
    const result = await readers.run(db, read);
    if (writable) {
      ensurePrivateSqliteModes(target, "peer mailbox database", {allowSidecarCleanup: true});
    }
    return result;
  } catch (error) {
    rethrowMailboxError(error);
  } finally { db.close(); }
}

export function peerMessageNames(folder: string, resultsAfter?: string): string[] {
  const db = readers.getStore();
  if (!db) return [];
  const lane = basename(dirname(folder));
  if (resultsAfter !== undefined && lane === "peer-operations") {
    return cachedPrepare(db, "SELECT DISTINCT operation FROM results WHERE recipient_scope=? AND operation>=? AND consumed IS NULL ORDER BY operation")
      .all(basename(folder), resultsAfter).map(row => String(row.operation) + ".json");
  }
  const sql = lane === "entries" ? "SELECT request_id AS id FROM requests WHERE receiver_scope=?"
    : lane === "peer-operations" ? "SELECT operation AS id FROM requests WHERE sender_scope=?"
    : lane === "replies" ? queries.resultKeys : null;
  return sql ? cachedPrepare(db, sql).all(basename(folder)).map(row => String(row.id) + ".json") : [];
}

export function peerMessage(path: string): JsonObject | null {
  const db = readers.getStore();
  if (!db) return null;
  const folder = dirname(path), lane = basename(dirname(folder)), key = basename(path, ".json");
  const consumed = lane === "replies" && /^conclusion(?:-[0-9]{8})?\.consumed$/.test(key);
  const sql = lane === "entries" ? queries.receiver
    : consumed ? queries.consumption
    : lane === "peer-operations" ? queries.operation
    : lane === "replies" && /^conclusion(?:-[0-9]{8})?$/.test(key)
      ? queries.result : null;
  if (!sql) return null;
  const row = cachedPrepare(db, sql).get(basename(folder), consumed ? key.slice(0, -".consumed".length) : key);
  if (!row) return null;
  const message = decodeMessage(row.body);
  return lane === "entries" && row.delivered_at != null ? {...message, delivered_at: row.delivered_at} : message;
}

export function peerReturnRoute(id: string): JsonObject | null {
  const db = readers.getStore();
  const row = db ? cachedPrepare(db, queries.requestById).get(id) : undefined;
  if (!row) return null;
  const request = decodeMessage(row.body);
  return {kind: "peer", channel_id: "peer", ...Object.fromEntries(
    queries.routeFields.filter(field => Object.hasOwn(request, field)).map(field => [field, request[field]]))};
}

function decodeMessage(body: unknown): JsonObject {
  if (typeof body !== "string" || Buffer.byteLength(body) > 128000) throw new EffectRuntimeRequestError("invalid peer message body");
  let value: unknown;
  try {
    value = JSON.parse(body);
    assertFiniteJsonNumbers(value);
  } catch { throw new EffectRuntimeRequestError("invalid peer message body"); }
  return requireJsonObject(value, "peer message");
}

export function updatePeerReceiver(path: string, entry: JsonObject): void {
  const reader = readers.getStore();
  if (!reader) return;
  const folder = dirname(path), receiver = basename(folder), id = basename(path, ".json");
  cachedPrepare(reader, queries.updateReceiver)
    .run(JSON.stringify(entry), receiver, id);
}
