import {SQLITE_HARDENED_BUSY_TIMEOUT_MS} from "./sqlite_file_hardening.ts";
import {setTimeout as wait} from "node:timers/promises";
import {AuthorityJournalScan} from "./authority_journal_scan.ts";
import { execFileSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { type BigIntStats, closeSync, constants as fsConstants, existsSync, lstatSync, mkdirSync, openSync, statSync } from "node:fs";
import { pathToFileURL } from "node:url";
import {sqliteAuthorityRuntime} from "./sqlite_runtime.ts";
import {
  acquireSqliteAuthorityHandle,
  closeSqliteAuthorityHandles,
  type SqliteAuthorityPooledHandle,
} from "./sqlite_authority_pool.ts";
import {
  matchVerifiedSqliteHead,
  recordVerifiedSqliteHead,
} from "./sqlite_authority_head_cache.ts";
import { dirname, join, resolve } from "node:path";
import type { DatabaseSync, StatementSync } from "node:sqlite";

import type { JsonObject } from "../effect_program.ts";
import type { AuthorityStore, AuthorityStoreCommit, AuthorityStoreCommitResult, AuthorityStoreCommittedTransaction,
  AuthorityStoreIdentityResult, AuthorityStoreLoadResult, AuthorityStoreSnapshotResult, AuthorityStoreReadFailure, AuthorityStoreHead,
  AuthorityStoreReceiptResult, AuthorityStoreReceiptBatchResult, AuthorityStoreScanResult } from "./authority_store.ts";
import { AuthorityStoreProtocolError, canonicalAuthorityBytes, canonicalAuthorityObject,
  canonicalAuthorityObjectList, canonicalAuthoritySha256, hashCanonicalCommitEnvelope,
  isAuthorityJsonObject, isCanonicalParsedAuthorityJson, normalizeAuthorityStoreCommit,
  requireAuthorityStoreId } from "./authority_store_codec.ts";
import {
  AUTHORITY_STATE_CHECKPOINT_INTERVAL,
  AuthorityStateReplay,
  authorityStateCheckpointCursor,
  authorityStateDelta,
  authorityStateDeltaReconstructs,
  authorityStateReplayBudget,
  decodeAuthorityStateDelta,
  isAuthorityStateCheckpoint,
  type AuthorityStateDelta,
} from "./authority_state_log.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";

export const SQLITE_AUTHORITY_STORE_SCHEMA = "loopx_sqlite_authority_store_v2";
/**
 * Retained WAL file-size cap applied when SQLite resets the WAL after a
 * completed checkpoint. This bounds retained disk space after reset rather
 * than acting as a hard cap while a live reader pins WAL frames.
 */
export const SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024;
const IDENTITY = /^sqlite:[0-9a-f]{32}$/;
const REVISION = /^sqlite:([0-9a-f]{32}):([1-9]\d*)$/;
const DIGEST = BARE_SHA256_PATTERN;
const MAX_SEQUENCE = 9223372036854775807n;
const AUDIT_PAGE = 512;
const COMMIT_COLUMNS = `CAST(cursor AS TEXT) AS sequence, operation_id, commit_digest, state_digest,
  parent_state_digest, delta, events, receipts`;

/**
 * One bounded checkpoint window plus one exact delta per commit. The retained
 * transactions remain the durable projection outbox consumed by
 * `scanCommitted`; checkpoints only remove the redundant copy of the live
 * projection from every retained historical row.
 *
 * Retention is therefore shaped as three layers with one owner each:
 * `head` proves the live authority, one `checkpoints` row per bounded window
 * plus one exact `delta` per commit reconstructs retained history, and
 * `events`/`receipts` keep the original transaction proof. A live read proves
 * the head from its own evidence, a historical read rebuilds its bounded
 * window from the covering checkpoint, and `verifyAuthorityHistory` proves the
 * complete chain when a caller needs the whole archive.
 *
 * The cursor covering index narrows the exact continuity count's physical
 * scan. It is optional for existing V2 stores: ordinary opens never backfill it.
 * Exported so the reviewed V1 to V2 migration builds identical tables/indexes.
 */
export function sqliteAuthorityStoreSchemaDdl(tables: {
  commits: string;
  checkpoints: string;
  head: string;
}): string {
  return `
CREATE TABLE ${tables.commits} (
  cursor INTEGER PRIMARY KEY CHECK(cursor > 0),
  operation_id TEXT NOT NULL UNIQUE,
  commit_digest TEXT NOT NULL CHECK(length(commit_digest) = 64),
  state_digest TEXT NOT NULL CHECK(length(state_digest) = 64),
  parent_state_digest TEXT CHECK(parent_state_digest IS NULL OR length(parent_state_digest) = 64),
  delta TEXT NOT NULL, events TEXT NOT NULL, receipts TEXT NOT NULL
);
CREATE INDEX ${tables.commits}_cursor ON ${tables.commits}(cursor);
CREATE TABLE ${tables.checkpoints} (
  cursor INTEGER PRIMARY KEY CHECK(cursor > 0),
  projection TEXT NOT NULL,
  projection_digest TEXT NOT NULL CHECK(length(projection_digest) = 64)
);
CREATE TABLE ${tables.head} (
  singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
  cursor INTEGER NOT NULL REFERENCES ${tables.commits}(cursor),
  projection TEXT NOT NULL,
  state_digest TEXT NOT NULL CHECK(length(state_digest) = 64)
);
`;
}

const INSTALL = `
CREATE TABLE metadata (
  singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
  schema_version TEXT NOT NULL, goal_id TEXT NOT NULL, store_identity TEXT NOT NULL
);
${sqliteAuthorityStoreSchemaDdl({commits: "commits", checkpoints: "checkpoints", head: "head"})}
PRAGMA user_version = 2;
`;

interface SqliteStateCursor {
  cursor: bigint;
  projection: JsonObject;
  digest: string;
}

interface SqliteCommitRow {
  cursor: bigint;
  operation_id: string;
  commit_digest: string;
  state_digest: string;
  parent_state_digest: string | null;
  delta: AuthorityStateDelta;
  events: JsonObject[];
  receipts: JsonObject[];
}

interface SqliteReplayCursor {
  cursor: bigint;
  digest: string;
  replay: AuthorityStateReplay;
}

export interface SqliteAuthorityBoundedProfile {
  schema_version: "loopx_sqlite_authority_bounded_profile_v0";
  status: "available";
  cursor: string;
  commits: number;
  checkpoints: number;
  checkpoint_interval: number;
  replay_budget_commits: number;
  recovery_tail_commits: number;
  retained_projection_bytes: number;
  retained_delta_bytes: number;
  retained_payload_bytes: number;
  database_bytes: number;
  wal_bytes: number;
  shm_bytes: number;
}

export interface SqliteAuthorityHistoryAudit {
  schema_version: "loopx_sqlite_authority_history_audit_v0";
  status: "verified";
  commits: number;
  checkpoints: number;
}

export function sqliteAuthorityPath(directory: string, goalId: string): string {
  requireAuthorityStoreId(goalId, "goal id");
  return join(resolve(directory), `authority-${createHash("sha256").update(goalId).digest("hex")}.sqlite`);
}

function protocol(message: string): never { throw new AuthorityStoreProtocolError(message); }

function writeFailure(error: unknown): AuthorityStoreCommitResult {
  return {status: "failed", reason_code: error instanceof AuthorityStoreProtocolError || error instanceof SyntaxError
    ? "provider_protocol_violation" : "provider_transaction_failed",
  reason: error instanceof AuthorityStoreProtocolError || error instanceof SyntaxError || error instanceof SqliteAuthorityPermissionError
    ? error.message : "SQLite transaction failed before COMMIT"};
}

function readFailure(error: unknown): AuthorityStoreReadFailure {
  if (error instanceof AuthorityStoreProtocolError || error instanceof SyntaxError) {
    return {status: "failed", reason_code: "provider_protocol_violation", reason: error.message};
  }
  // For other errors, include the original error message if available
  const reason = error instanceof Error ? error.message : "SQLite authority store could not be read; check database availability and lock contention";
  return {status: "unavailable", reason_code: "provider_read_unavailable", reason};
}

function fileBytes(path: string): number {
  try {
    return statSync(path).size;
  } catch (error) {
    if ((error as NodeJS.ErrnoException | undefined)?.code === "ENOENT") return 0;
    throw error;
  }
}

function checkSymlinkTarget(dbPath: string): void {
  try {
    statSync(dbPath);
  } catch (statError) {
    const code = safeErrnoCode(statError);
    if (code === "ENOENT" || code === "ENOTDIR") {
      protocol("SQLite authority database path is a dangling symlink");
    }
    throw new SqliteAuthorityPermissionError(
      `SQLite authority database symlink target could not be accessed (${code}); verify directory and file permissions`,
    );
  }
}

/**
 * Pre-create a new authority DB file with 0o600 permissions before SQLite
 * opens it so a default process umask (e.g. 022) never exposes a world-readable
 * database file. Rejects dangling symlinks before SQLite can create their
 * targets with default umask permissions while preserving access errors for
 * unreachable symlink targets. Must only run BEFORE opening a `DatabaseSync` on
 * `dbPath` so no POSIX `fcntl` lock is ever released by closing a duplicate fd.
 */
function ensurePrivateAuthorityDbFile(dbPath: string): void {
  let existing;
  try {
    existing = lstatSync(dbPath, { throwIfNoEntry: false });
  } catch (error) {
    throw new SqliteAuthorityPermissionError(
      `SQLite authority database file could not be created with 0600 permissions (${safeErrnoCode(error)}); verify directory ownership and permissions`,
    );
  }
  if (existing) {
    if (existing.isSymbolicLink()) checkSymlinkTarget(dbPath);
    return;
  }
  try {
    const fd = openSync(dbPath, fsConstants.O_CREAT | fsConstants.O_RDWR | fsConstants.O_EXCL, 0o600);
    closeSync(fd);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") {
      throw new SqliteAuthorityPermissionError(
        `SQLite authority database file could not be created with 0600 permissions (${safeErrnoCode(error)}); verify directory ownership and permissions`,
      );
    }
    let raced;
    try {
      raced = lstatSync(dbPath, { throwIfNoEntry: false });
    } catch (statError) {
      throw new SqliteAuthorityPermissionError(
        `SQLite authority database file could not be verified after creation (${safeErrnoCode(statError)}); verify directory ownership and permissions`,
      );
    }
    if (raced?.isSymbolicLink()) checkSymlinkTarget(dbPath);
  }
}

function ensureAuthorityDirectory(directory: string): void {
  try {
    mkdirSync(directory, { recursive: true, mode: 0o700 });
  } catch (error) {
    throw new SqliteAuthorityPermissionError(
      `SQLite authority directory could not be prepared (${safeErrnoCode(error)}); verify directory ownership and permissions`,
    );
  }
}

class SqliteAuthorityPermissionError extends Error {
  readonly detached: boolean;

  constructor(message: string, detached = false) {
    super(message);
    this.name = "SqliteAuthorityPermissionError";
    this.detached = detached;
  }
}

interface VerifiedFileId {
  readonly dev: bigint;
  readonly ino: bigint;
}

interface VerifiedHandleTarget {
  readonly configuredPath: string;
  readonly file: string;
  readonly dev: bigint;
  readonly ino: bigint;
  wal: VerifiedFileId | null;
  shm: VerifiedFileId | null;
}

type PreOpenTargetCheck =
  | { readonly ok: true; readonly dev: bigint; readonly ino: bigint }
  | { readonly ok: false; readonly code: string };

interface PendingModeTightenTarget {
  readonly path: string;
  readonly dev: string;
  readonly ino: string;
}

const openedTargetByHandle = new WeakMap<DatabaseSync, VerifiedHandleTarget>();
const targetCaptureErrorCodeByHandle = new WeakMap<DatabaseSync, string>();
const journalSizeLimitByHandle = new WeakMap<DatabaseSync, number>();
const preparedStatementsByHandle = new WeakMap<DatabaseSync, Map<string, StatementSync>>();

function cachedPrepare(db: DatabaseSync, sql: string): StatementSync {
  let cache = preparedStatementsByHandle.get(db);
  if (!cache) {
    cache = new Map();
    preparedStatementsByHandle.set(db, cache);
  }
  let stmt = cache.get(sql);
  if (!stmt) {
    stmt = db.prepare(sql);
    cache.set(sql, stmt);
  }
  return stmt;
}

const MODE_BITS_MASK = 0o7777n;

function isPrivateMode(mode: bigint): boolean {
  const masked = Number(mode & MODE_BITS_MASK);
  return (masked & 0o600) === masked;
}

const SAFE_ERRNO_CODE = /^[A-Z0-9_]+$/;

function safeErrnoCode(error: unknown, fallback = "EUNKNOWN"): string {
  const code = (error as NodeJS.ErrnoException | undefined)?.code;
  return typeof code === "string" && SAFE_ERRNO_CODE.test(code) ? code : fallback;
}

function capturePreOpenTargetStat(dbPath: string): PreOpenTargetCheck | null {
  if (process.platform === "win32") return null;
  try {
    const info = statSync(dbPath, { bigint: true });
    if (!info.isFile()) return { ok: false, code: "ENOTREGULAR" };
    return { ok: true, dev: info.dev, ino: info.ino };
  } catch (error) {
    return { ok: false, code: safeErrnoCode(error) };
  }
}

function nonCreatingWriteOpenLocation(dbPath: string): string {
  // Windows extended-length, device, and volume-GUID paths (\\?\Volume{...}\..., \\.\...)
  // cannot be losslessly round-tripped through file:// URLs; preserve them natively.
  if (process.platform === "win32" && (dbPath.startsWith("\\\\?\\") || dbPath.startsWith("\\\\.\\"))) {
    return dbPath;
  }
  return `${pathToFileURL(dbPath).href}?mode=rw`;
}

function captureOpenedDatabaseTarget(
  db: DatabaseSync,
  configuredPath: string,
  preOpen: PreOpenTargetCheck | null,
): void {
  if (process.platform === "win32") return;
  if (!preOpen) {
    targetCaptureErrorCodeByHandle.set(db, "EUNVERIFIED");
    return;
  }
  if (!preOpen.ok) {
    targetCaptureErrorCodeByHandle.set(db, preOpen.code);
    return;
  }
  try {
    const rows = db.prepare("PRAGMA database_list").all() as Array<{ name?: unknown; file?: unknown }>;
    const main = rows.find((row) => row.name === "main");
    const file = typeof main?.file === "string" ? main.file : "";
    if (!file) {
      targetCaptureErrorCodeByHandle.set(db, "ENOFILE");
      return;
    }
    const info = lstatSync(file, { bigint: true });
    if (!info.isFile()) {
      targetCaptureErrorCodeByHandle.set(db, "ENOTREGULAR");
      return;
    }
    if (info.dev !== preOpen.dev || info.ino !== preOpen.ino) {
      targetCaptureErrorCodeByHandle.set(db, "ETARGETCHANGED");
      return;
    }
    if (configuredPath !== file) {
      const configuredInfo = statSync(configuredPath, { bigint: true });
      if (!configuredInfo.isFile() || configuredInfo.dev !== info.dev || configuredInfo.ino !== info.ino) {
        targetCaptureErrorCodeByHandle.set(db, "ETARGETCHANGED");
        return;
      }
    }
    let wal: VerifiedFileId | null = null;
    let shm: VerifiedFileId | null = null;
    for (const [kind, sidecarPath] of [["wal", `${file}-wal`], ["shm", `${file}-shm`]] as const) {
      const sidecarStat = lstatSync(sidecarPath, { bigint: true, throwIfNoEntry: false });
      if (!sidecarStat) continue;
      if (!sidecarStat.isFile()) {
        targetCaptureErrorCodeByHandle.set(db, "ENOTREGULAR");
        return;
      }
      const id: VerifiedFileId = { dev: sidecarStat.dev, ino: sidecarStat.ino };
      if (kind === "wal") wal = id;
      else shm = id;
    }
    openedTargetByHandle.set(db, { configuredPath, file, dev: info.dev, ino: info.ino, wal, shm });
    targetCaptureErrorCodeByHandle.delete(db);
  } catch (error) {
    targetCaptureErrorCodeByHandle.set(db, safeErrnoCode(error));
  }
}

function handleHasUnverifiedMetadata(db: DatabaseSync): boolean {
  return targetCaptureErrorCodeByHandle.has(db);
}

/**
 * Executed in a short-lived child process ONLY on the cold path where an
 * existing `.sqlite`, `-wal`, or `-shm` file exposes disallowed mode bits
 * (e.g. `0644`). Running `open(O_NOFOLLOW)` + `fstat` + `fchmod` + `close` in
 * a separate OS process binds the permission change directly to the verified
 * inode without following symlinks and without releasing any POSIX `fcntl`
 * locks held by the parent process's open SQLite handles.
 */
const TIGHTEN_VERIFIED_INODES_SCRIPT = `
import { closeSync, constants, fchmodSync, fstatSync, lstatSync, openSync, readFileSync, statSync } from "node:fs";
const { main, targets } = JSON.parse(readFileSync(0, "utf8"));
const checkMain = () => {
  const st = lstatSync(main.file, { bigint: true });
  if (!st.isFile() || st.dev !== BigInt(main.dev) || st.ino !== BigInt(main.ino)) {
    const err = new Error("target changed");
    err.code = "ETARGETCHANGED";
    throw err;
  }
  if (main.configuredPath !== main.file) {
    const configured = statSync(main.configuredPath, { bigint: true });
    if (!configured.isFile() || configured.dev !== BigInt(main.dev) || configured.ino !== BigInt(main.ino)) {
      const err = new Error("configured path retargeted");
      err.code = "ETARGETCHANGED";
      throw err;
    }
  }
};
const openFlags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);
const opened = [];
try {
  // Phase 1: open and pre-validate ALL targets before mutating any file mode so
  // a failing sidecar never leaves the main DB partially mutated.
  for (const item of targets) {
    checkMain();
    const fd = openSync(item.path, openFlags);
    opened.push({ fd, item });
    const st = fstatSync(fd, { bigint: true });
    if (!st.isFile()) {
      const err = new Error("not regular file");
      err.code = "ENOTREGULAR";
      throw err;
    }
    if (st.dev !== BigInt(item.dev) || st.ino !== BigInt(item.ino)) {
      const err = new Error("inode changed");
      err.code = "ETARGETCHANGED";
      throw err;
    }
    const cur = Number(st.mode & 0o7777n);
    const next = cur & 0o600;
    if (next !== cur && st.nlink > 1n) {
      const err = new Error("multiple hard links");
      err.code = "EMULTILINK";
      throw err;
    }
    opened[opened.length - 1].cur = cur;
    opened[opened.length - 1].next = next;
  }
  // Phase 2: apply fchmod only after every target passed inode and nlink checks.
  for (const entry of opened) {
    checkMain();
    if (entry.next !== entry.cur) {
      fchmodSync(entry.fd, entry.next);
      const after = fstatSync(entry.fd, { bigint: true });
      const afterMode = Number(after.mode & 0o7777n);
      if ((afterMode & 0o600) !== afterMode) {
        const err = new Error("mode unchanged after chmod");
        err.code = "EMODEUNCHANGED";
        throw err;
      }
    }
  }
} catch (err) {
  const code = typeof err?.code === "string" ? err.code : "EUNKNOWN";
  process.stderr.write(JSON.stringify({ code }));
  process.exit(1);
} finally {
  for (const entry of opened) {
    try { closeSync(entry.fd); } catch {}
  }
}
`;

function parseHelperFailureCode(error: unknown): string {
  const stderr = (error as { stderr?: unknown } | undefined)?.stderr;
  if (typeof stderr === "string" && stderr.trim().length > 0) {
    try {
      const parsed = JSON.parse(stderr.trim()) as { code?: unknown };
      if (typeof parsed.code === "string" && SAFE_ERRNO_CODE.test(parsed.code)) {
        return parsed.code;
      }
    } catch {
      // Fall through to error.code.
    }
  }
  return safeErrnoCode(error);
}

function tightenVerifiedFilesNoFollow(
  main: VerifiedHandleTarget,
  targets: readonly PendingModeTightenTarget[],
): void {
  const payload = JSON.stringify({
    main: {
      configuredPath: main.configuredPath,
      file: main.file,
      dev: main.dev.toString(),
      ino: main.ino.toString(),
    },
    targets,
  });
  try {
    execFileSync(
      process.execPath,
      ["--no-warnings", "--input-type=module", "-e", TIGHTEN_VERIFIED_INODES_SCRIPT],
      {
        input: payload,
        encoding: "utf8",
        stdio: ["pipe", "pipe", "pipe"],
        timeout: 10_000,
        env: { ...process.env, NODE_OPTIONS: "" },
      },
    );
  } catch (error) {
    const code = parseHelperFailureCode(error);
    if (code === "ETARGETCHANGED" || code === "ENOENT" || code === "ENOTDIR") {
      throw new SqliteAuthorityPermissionError(
        `SQLite authority database file changed during permission tightening (${code})`,
        true,
      );
    }
    if (code === "ELOOP" || code === "EMLINK" || code === "ENOTREGULAR") {
      throw new SqliteAuthorityPermissionError(
        `SQLite authority file path is not a regular file (${code})`,
        true,
      );
    }
    if (code === "EMULTILINK") {
      throw new SqliteAuthorityPermissionError(
        "SQLite authority file has multiple hard links and cannot safely have its permissions changed (EMULTILINK)",
      );
    }
    if (code === "EMODEUNCHANGED") {
      throw new SqliteAuthorityPermissionError(
        "SQLite authority database file permissions remained non-private after chmod (EMODEUNCHANGED); filesystem may not enforce POSIX modes",
      );
    }
    throw new SqliteAuthorityPermissionError(
      `SQLite authority database file permissions could not be tightened to 0600 (${code}); verify file ownership and mode`,
    );
  }
}

function isConfirmedDetachmentCode(code: string | undefined): boolean {
  return code === "ETARGETCHANGED" || code === "ENOENT" || code === "ENOTDIR" || code === "ENOTREGULAR";
}

function isDetachedPermissionError(error: unknown): boolean {
  return error instanceof SqliteAuthorityPermissionError && error.detached;
}

function canGuardDetachedClose(mainFile: string, verified: VerifiedHandleTarget | undefined): boolean {
  try {
    const mainStat = lstatSync(mainFile, { bigint: true, throwIfNoEntry: false });
    if (!mainStat || !mainStat.isFile()) return false;
    // Guarding only works when the pathname still refers to the same main DB inode;
    // opening a replacement DB takes WAL locks on the replacement's -shm, not ours.
    if (verified && (mainStat.dev !== verified.dev || mainStat.ino !== verified.ino)) return false;
    const walStat = lstatSync(`${mainFile}-wal`, { throwIfNoEntry: false });
    if (!walStat || !walStat.isFile() || walStat.size <= 0) return false;
    const shmStat = lstatSync(`${mainFile}-shm`, { throwIfNoEntry: false });
    if (shmStat && !shmStat.isFile()) return false;
    return true;
  } catch {
    return false;
  }
}

/**
 * Evict a detached write handle without letting SQLite's last-connection WAL
 * teardown unlink replacement `-wal` / `-shm` sidecars at the pathname.
 * Holding a transient read-only snapshot lock on the main database while closing
 * the detached writer blocks exclusive WAL teardown; closing the read-only guard
 * afterward never unlinks WAL or SHM files. Only opens the guard when a non-empty
 * regular `-wal` exists and `mainFile` itself is a matching regular file (never
 * following symlinks or blocking on FIFOs).
 */
function releaseDetachedWriteHandle(
  handle: SqliteAuthorityPooledHandle,
  db: DatabaseSync,
  fallbackPath: string,
): void {
  const verified = openedTargetByHandle.get(db);
  const targetFile = verified?.file ?? fallbackPath;
  if (process.platform === "win32" || !canGuardDetachedClose(targetFile, verified)) {
    handle.release(false);
    return;
  }
  let guard: DatabaseSync | null = null;
  try {
    const { driver: sqlite } = sqliteAuthorityRuntime();
    if (existsSync(targetFile)) {
      guard = new sqlite.DatabaseSync(targetFile, { readOnly: true, allowExtension: false });
      guard.exec("BEGIN");
      try {
        guard.prepare("PRAGMA schema_version").get();
      } catch {
        // Shared lock acquired or replacement unreadable; either way proceed to close writer safely.
      }
    }
  } catch {
    if (guard) {
      try { guard.close(); } catch { /* ignore */ }
      guard = null;
    }
  }
  try {
    handle.release(false);
  } finally {
    if (guard) {
      try { guard.exec("ROLLBACK"); } catch { /* ignore */ }
      try { guard.close(); } catch { /* ignore */ }
    }
  }
}

function statVerifiedMainTarget(
  verified: VerifiedHandleTarget,
  mismatchMessage: string,
  ignoreTransientMetadataErrors: boolean,
): BigIntStats | null {
  let mainStat;
  let configuredStat;
  try {
    mainStat = lstatSync(verified.file, { bigint: true });
    configuredStat =
      verified.configuredPath === verified.file
        ? mainStat
        : statSync(verified.configuredPath, { bigint: true });
  } catch (error) {
    const code = safeErrnoCode(error);
    if (code === "ENOENT" || code === "ENOTDIR") {
      throw new SqliteAuthorityPermissionError(mismatchMessage, true);
    }
    if (ignoreTransientMetadataErrors) return null;
    throw new SqliteAuthorityPermissionError(
      `SQLite authority database file permissions could not be verified (${code})`,
      false,
    );
  }
  if (
    !mainStat.isFile() ||
    mainStat.dev !== verified.dev ||
    mainStat.ino !== verified.ino ||
    !configuredStat.isFile() ||
    configuredStat.dev !== verified.dev ||
    configuredStat.ino !== verified.ino
  ) {
    throw new SqliteAuthorityPermissionError(mismatchMessage, true);
  }
  return mainStat;
}

function assertConfirmedTargetUnchanged(db: DatabaseSync): void {
  if (process.platform === "win32") return;
  const captureCode = targetCaptureErrorCodeByHandle.get(db);
  if (isConfirmedDetachmentCode(captureCode)) {
    throw new SqliteAuthorityPermissionError(
      `SQLite authority database target is detached (${captureCode})`,
      true,
    );
  }
  const verified = openedTargetByHandle.get(db);
  if (!verified) return;
  if (
    statVerifiedMainTarget(
      verified,
      "SQLite authority database file changed before checkpoint fence (ETARGETCHANGED)",
      true,
    ) === null
  ) {
    return;
  }
  for (const [kind, sidecarPath] of [["wal", `${verified.file}-wal`], ["shm", `${verified.file}-shm`]] as const) {
    const expected = kind === "wal" ? verified.wal : verified.shm;
    if (expected === null) continue;
    let st;
    try {
      st = lstatSync(sidecarPath, { bigint: true, throwIfNoEntry: false });
    } catch (error) {
      const code = safeErrnoCode(error);
      if (code === "ENOENT" || code === "ENOTDIR") {
        throw new SqliteAuthorityPermissionError(
          "SQLite authority sidecar disappeared before checkpoint fence (ETARGETCHANGED)",
          true,
        );
      }
      return;
    }
    if (!st || !st.isFile() || st.dev !== expected.dev || st.ino !== expected.ino) {
      throw new SqliteAuthorityPermissionError(
        "SQLite authority sidecar changed before checkpoint fence (ETARGETCHANGED)",
        true,
      );
    }
  }
}

/**
 * Verify and strip disallowed group/other/exec permission bits on the resolved
 * `.sqlite`, `-wal`, and `-shm` files owned by the validated `db` handle.
 *
 * Fast path (`0600` / `0400`): performs only path-based `lstat`/`stat` checks
 * with no file descriptors opened and no subprocess spawned.
 * Cold path (disallowed bits detected): performs a no-follow `O_NOFOLLOW` +
 * `fstat` inode check + `fchmod` + post-`fstat` check in a short-lived helper
 * process (passing target paths over stdin so they never appear in process
 * arguments) so permission updates are bound to the verified inode without
 * releasing SQLite's POSIX `fcntl` locks and without ever adding permission
 * bits (e.g. `0400` stays `0400`).
 *
 * When `failClosed` is true (pre-COMMIT for schema bootstrap and admitted new
 * writes), any unverifiable target, non-regular sidecar, inode swap, or chmod
 * failure throws `SqliteAuthorityPermissionError` so the write rolls back.
 * When `failClosed` is false (post-COMMIT verification & safety net), returns
 * `true` if detachment of the database, configured path, or a tracked sidecar
 * was confirmed so the caller can evict the handle and trigger receipt
 * reconciliation (`ambiguous`); non-detachment tightening errors are swallowed
 * so an intact commit never turns ambiguous.
 */
function ensurePrivateAuthorityModes(db: DatabaseSync, failClosed: boolean): boolean {
  if (process.platform === "win32") return false;
  let detached = false;
  try {
    const verified = openedTargetByHandle.get(db);
    if (!verified) {
      const code = targetCaptureErrorCodeByHandle.get(db) ?? "EUNVERIFIED";
      if (isConfirmedDetachmentCode(code)) detached = true;
      throw new SqliteAuthorityPermissionError(
        `SQLite authority database file permissions could not be verified (${code})`,
        detached,
      );
    }

    const mainStat = statVerifiedMainTarget(
      verified,
      "SQLite authority database file changed before permission verification could complete (ETARGETCHANGED)",
      false,
    )!;

    const toTighten: PendingModeTightenTarget[] = [];
    const mainNeedsTightening = !isPrivateMode(mainStat.mode);
    if (mainNeedsTightening) {
      if (mainStat.nlink > 1n) {
        throw new SqliteAuthorityPermissionError(
          "SQLite authority file has multiple hard links and cannot safely have its permissions changed (EMULTILINK)",
        );
      }
      toTighten.push({
        path: verified.file,
        dev: mainStat.dev.toString(),
        ino: mainStat.ino.toString(),
      });
    }

    const newlyBoundSidecars: Array<readonly ["wal" | "shm", VerifiedFileId]> = [];
    for (const [kind, sidecar] of [["wal", `${verified.file}-wal`], ["shm", `${verified.file}-shm`]] as const) {
      let st;
      try {
        st = lstatSync(sidecar, { bigint: true, throwIfNoEntry: false });
      } catch (error) {
        throw new SqliteAuthorityPermissionError(
          `SQLite authority sidecar permissions could not be verified (${safeErrnoCode(error)})`,
        );
      }
      const expected = kind === "wal" ? verified.wal : verified.shm;
      if (!st) {
        if (expected !== null) {
          detached = true;
          throw new SqliteAuthorityPermissionError(
            "SQLite authority sidecar file disappeared while database connection was open (ETARGETCHANGED)",
            true,
          );
        }
        continue;
      }
      if (!st.isFile()) {
        detached = true;
        throw new SqliteAuthorityPermissionError(
          "SQLite authority sidecar path is not a regular file",
          true,
        );
      }
      if (expected !== null && (st.dev !== expected.dev || st.ino !== expected.ino)) {
        detached = true;
        throw new SqliteAuthorityPermissionError(
          "SQLite authority sidecar file changed while database connection was open (ETARGETCHANGED)",
          true,
        );
      }
      if (!isPrivateMode(st.mode)) {
        // When the main database is already private (0600/0400), SQLite creates
        // new sidecars with private modes; an unbound loose sidecar indicates
        // external tampering rather than a file created by this handle.
        if (expected === null && !mainNeedsTightening) {
          detached = true;
          throw new SqliteAuthorityPermissionError(
            "SQLite authority sidecar appeared unbound with non-private permissions (ETARGETCHANGED)",
            true,
          );
        }
        if (st.nlink > 1n) {
          throw new SqliteAuthorityPermissionError(
            "SQLite authority file has multiple hard links and cannot safely have its permissions changed (EMULTILINK)",
          );
        }
        toTighten.push({
          path: sidecar,
          dev: st.dev.toString(),
          ino: st.ino.toString(),
        });
      }
      if (expected === null) {
        newlyBoundSidecars.push([kind, { dev: st.dev, ino: st.ino }]);
      }
    }

    if (toTighten.length > 0) {
      tightenVerifiedFilesNoFollow(verified, toTighten);
    }
    for (const [kind, id] of newlyBoundSidecars) {
      if (kind === "wal") verified.wal = id;
      else verified.shm = id;
    }
    return false;
  } catch (error) {
    if (!failClosed) return detached || isDetachedPermissionError(error);
    if (error instanceof SqliteAuthorityPermissionError) throw error;
    throw new SqliteAuthorityPermissionError(
      `SQLite authority database file permissions could not be verified (${safeErrnoCode(error)})`,
      detached,
    );
  }
}

function normalizeJournalSizeLimitBytes(limitBytes: number | undefined): number {
  if (limitBytes === undefined) return SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES;
  if (typeof limitBytes !== "number" || !Number.isInteger(limitBytes) || limitBytes < 0) {
    throw new RangeError(`journalSizeLimitBytes must be a non-negative finite integer, received ${limitBytes}`);
  }
  if (!Number.isSafeInteger(limitBytes)) {
    throw new RangeError(
      `journalSizeLimitBytes must be within 0..${Number.MAX_SAFE_INTEGER}, received ${limitBytes}`,
    );
  }
  return limitBytes;
}

const DEFAULT_WAL_AUTOCHECKPOINT_PAGES = 1000;
const SQLITE_DEFAULT_PAGE_BYTES = 4096;

function ensureJournalSizeLimit(db: DatabaseSync, limitBytes: number): void {
  if (journalSizeLimitByHandle.get(db) === limitBytes) return;
  const pageSizeRaw = Number(db.prepare("PRAGMA page_size").get()?.page_size ?? SQLITE_DEFAULT_PAGE_BYTES);
  const pageBytes = Number.isInteger(pageSizeRaw) && pageSizeRaw >= 512 ? pageSizeRaw : SQLITE_DEFAULT_PAGE_BYTES;
  const targetPages =
    limitBytes < DEFAULT_WAL_AUTOCHECKPOINT_PAGES * pageBytes
      ? Math.max(1, Math.floor(limitBytes / pageBytes))
      : DEFAULT_WAL_AUTOCHECKPOINT_PAGES;
  db.exec(`PRAGMA journal_size_limit = ${limitBytes}; PRAGMA wal_autocheckpoint = ${targetPages};`);
  journalSizeLimitByHandle.set(db, limitBytes);
}

/** One local database per goal. No network filesystem or cross-host authority. */
export class SqliteAuthorityStore implements AuthorityStore {
  readonly providerKind = "sqlite" as const;
  readonly path: string;
  readonly goalId: string;
  readonly existingOnly: boolean;
  readonly expectedIdentity: string | undefined;
  readonly journalSizeLimitBytes: number;
  readonly readAuthoritySnapshot?: () => Promise<AuthorityStoreSnapshotResult>;

  constructor(
    directory: string,
    goalId: string,
    options: {existingOnly?: boolean; expectedIdentity?: string; journalSizeLimitBytes?: number} = {},
  ) {
    this.goalId = requireAuthorityStoreId(goalId, "goal id");
    this.path = sqliteAuthorityPath(directory, this.goalId);
    this.existingOnly = options.existingOnly ?? false;
    this.expectedIdentity = options.expectedIdentity;
    this.journalSizeLimitBytes = normalizeJournalSizeLimitBytes(options.journalSizeLimitBytes);
    // Only an already selected read-only store offers the paired read. General
    // stores retain their existing identity/initialization and load behavior.
    if (this.existingOnly) this.readAuthoritySnapshot = this.readSnapshot.bind(this);
  }

  private ensureWalMode(db: DatabaseSync): void {
    const mode = String(db.prepare("PRAGMA journal_mode").get()?.journal_mode ?? "").toLowerCase();
    if (mode !== "wal") db.exec("PRAGMA journal_mode = WAL;");
  }

  private openReadOnly(): SqliteAuthorityPooledHandle | null {
    return acquireSqliteAuthorityHandle(this.path, "ro", () => {
      const {driver: sqlite} = sqliteAuthorityRuntime();
      if (!existsSync(this.path)) return null;
      const db = new sqlite.DatabaseSync(this.path, {readOnly: true, allowExtension: false});
      try {
        db.exec("PRAGMA busy_timeout = 5000; PRAGMA foreign_keys = ON; PRAGMA temp_store = MEMORY; PRAGMA query_only = ON;");
        return db;
      } catch (error) { db.close(); throw error; }
    });
  }

  private releaseReadHandle(
    handle: SqliteAuthorityPooledHandle | null,
    inTransaction: boolean,
    healthy: boolean,
  ): void {
    if (!handle) return;
    let ok = healthy;
    if (inTransaction) {
      try { handle.db.exec("ROLLBACK"); } catch { ok = false; }
    }
    handle.release(ok && !handleHasUnverifiedMetadata(handle.db));
  }

  /**
   * Wait only before BEGIN. Run the callback synchronously through transaction close.
   *
   * On an existing v2 store this avoids opening a redundant initialization
   * transaction before the caller's write. Uninitialized stores (`user_version === 0`)
   * still commit their one-time schema bootstrap before starting the caller's
   * transaction so a rolled-back or conflicting first write never leaves an
   * unversioned file on disk.
   */
  private async withWriteTransaction<T>(
    keepTransactionOpen: boolean,
    use: (handle: SqliteAuthorityPooledHandle, identity: string) => T,
  ): Promise<T> {
    const configureWriteHandle = (db: DatabaseSync, preOpen: PreOpenTargetCheck | null): DatabaseSync => {
      try {
        db.exec(
          `PRAGMA busy_timeout = ${SQLITE_HARDENED_BUSY_TIMEOUT_MS}; PRAGMA foreign_keys = ON; PRAGMA synchronous = FULL; ` +
          "PRAGMA temp_store = MEMORY;",
        );
        ensureJournalSizeLimit(db, this.journalSizeLimitBytes);
        this.ensureWalMode(db);
        captureOpenedDatabaseTarget(db, this.path, preOpen);
        return db;
      } catch (error) { db.close(); throw error; }
    };

    const handle = acquireSqliteAuthorityHandle(this.path, "rw", (captureAfterCreate) => {
      const {driver: sqlite} = sqliteAuthorityRuntime();
      if (this.existingOnly) {
        if (!existsSync(this.path)) protocol("Selected SQLite authority database is missing");
        const preOpen = capturePreOpenTargetStat(this.path);
        const db = new sqlite.DatabaseSync(nonCreatingWriteOpenLocation(this.path), {
          readOnly: false,
          allowExtension: false,
        });
        return configureWriteHandle(db, preOpen);
      }

      // On POSIX, when the database already appears to exist (or stat fails with
      // a non-ENOENT error such as transient EIO), try opening directly via
      // non-creating ?mode=rw so pre-open metadata errors never block cold-reopen
      // exact replay. When stat reports ENOENT, skip this shortcut so concurrent
      // creation routes through private pre-creation and a fresh pre-open stat.
      if (process.platform !== "win32") {
        const preExisting = capturePreOpenTargetStat(this.path);
        if (preExisting && (preExisting.ok || preExisting.code !== "ENOENT")) {
          let existingDb: DatabaseSync | null = null;
          try {
            existingDb = new sqlite.DatabaseSync(nonCreatingWriteOpenLocation(this.path), {
              readOnly: false,
              allowExtension: false,
            });
          } catch {
            existingDb = null;
          }
          if (existingDb) return configureWriteHandle(existingDb, preExisting);
        }
      }

      ensureAuthorityDirectory(dirname(this.path));
      ensurePrivateAuthorityDbFile(this.path);
      const preOpen = capturePreOpenTargetStat(this.path);
      captureAfterCreate(preOpen?.ok ? preOpen : undefined);
      // On POSIX (after 0600 pre-create), open with URI mode=rw (no SQLITE_OPEN_CREATE)
      // so SQLite can never create a file outside the explicit private creation step.
      const openLocation =
        process.platform !== "win32"
          ? nonCreatingWriteOpenLocation(this.path)
          : this.path;
      const db = new sqlite.DatabaseSync(openLocation, {readOnly: false, allowExtension: false});
      return configureWriteHandle(db, preOpen);
    })!;
    const db = handle.db;
    let inTransaction = false;
    let identity: string;
    try {
      ensureJournalSizeLimit(db, this.journalSizeLimitBytes);
      // Only acquisition may wait. Never retry SQL in a transaction.
      db.exec("PRAGMA busy_timeout = 0");
      const deadline = performance.now() + SQLITE_HARDENED_BUSY_TIMEOUT_MS;
      for (let pause = 2; ; pause = Math.min(pause * 2, 50)) {
        try {
          db.exec("BEGIN IMMEDIATE");
          inTransaction = true;
          break;
        } catch (error) {
          const remaining = deadline - performance.now();
          if ((error as {errcode?: number})?.errcode !== 5 || remaining <= 0 || db.isTransaction) throw error;
          await wait(Math.min(remaining, pause));
          if (performance.now() >= deadline) throw error;
          assertConfirmedTargetUnchanged(db);
        }
      }
      db.exec(`PRAGMA busy_timeout = ${SQLITE_HARDENED_BUSY_TIMEOUT_MS}`);
      const version = Number(cachedPrepare(db, "PRAGMA user_version").get()?.user_version ?? 0);
      let initialized = false;
      if (version === 0) {
        // Never adopt an unrelated/unversioned database.
        if (cachedPrepare(db, "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").get()) {
          protocol("SQLite database is not an empty LoopX authority database");
        }
        // Tighten pre-existing empty loose files BEFORE INSTALL so metadata
        // bootstrap pages cannot spill into a group/world-readable WAL file.
        ensurePrivateAuthorityModes(db, true);
        db.exec(INSTALL);
        cachedPrepare(db, "INSERT INTO metadata VALUES (1, ?, ?, ?)").run(
          SQLITE_AUTHORITY_STORE_SCHEMA, this.goalId, `sqlite:${randomUUID().replaceAll("-", "")}`);
        initialized = true;
      }
      identity = this.identity(db, initialized ? 2 : version);
      if (initialized) {
        // Re-verify target and sidecar modes immediately before COMMIT.
        ensurePrivateAuthorityModes(db, true);
      }
      if (!keepTransactionOpen) {
        db.exec(initialized ? "COMMIT" : "ROLLBACK");
        inTransaction = false;
      } else if (initialized) {
        db.exec("COMMIT");
        inTransaction = false;
        db.exec("BEGIN IMMEDIATE");
        inTransaction = true;
      }
      if (initialized) {
        // Post-COMMIT verification & sidecar binding for the initialization commit.
        if (ensurePrivateAuthorityModes(db, false)) {
          throw new SqliteAuthorityPermissionError(
            "SQLite authority database detached during initialization commit (ETARGETCHANGED)",
            true,
          );
        }
      }
    } catch (error) {
      if (inTransaction) {
        try { db.exec("ROLLBACK"); } catch { /* close abandons active transaction */ }
      }
      if (isDetachedPermissionError(error)) {
        releaseDetachedWriteHandle(handle, db, this.path);
        closeSqliteAuthorityHandles(this.path);
      } else {
        handle.release(false);
      }
      throw error;
    }
    return use(handle, identity);
  }

  private identity(db: DatabaseSync, knownVersion?: number): string {
    const version = knownVersion ?? Number(cachedPrepare(db, "PRAGMA user_version").get()?.user_version ?? 0);
    if (version === 1) {
      protocol("SQLite authority schema version 1 needs the explicit V1 to V2 authority migration");
    }
    if (version !== 2) {
      protocol("Unsupported SQLite authority schema version; explicit migration is required");
    }
    const row = cachedPrepare(db, "SELECT * FROM metadata WHERE singleton = 1").get();
    if (!row || row.schema_version !== SQLITE_AUTHORITY_STORE_SCHEMA || row.goal_id !== this.goalId ||
        typeof row.store_identity !== "string" || !IDENTITY.test(row.store_identity) ||
        (this.expectedIdentity !== undefined && row.store_identity !== this.expectedIdentity)) {
      protocol("SQLite authority metadata or goal identity is invalid");
    }
    return row.store_identity;
  }

  private parseJson(value: unknown, label: string): unknown {
    if (typeof value !== "string") protocol(`${label} is not retained JSON`);
    return JSON.parse(value) as unknown;
  }

  private requireDigest(value: unknown, label: string): string {
    if (typeof value !== "string" || !DIGEST.test(value)) protocol(`${label} is invalid`);
    return value;
  }

  private decodeCommitRow(row: Record<string, unknown>): SqliteCommitRow {
    const sequence = row.sequence;
    if (typeof sequence !== "string" || !/^[1-9]\d*$/.test(sequence)) protocol("Invalid SQLite transaction cursor");
    return {
      cursor: BigInt(sequence),
      operation_id: requireAuthorityStoreId(row.operation_id, "operation id"),
      commit_digest: this.requireDigest(row.commit_digest, "SQLite commit digest"),
      state_digest: this.requireDigest(row.state_digest, "SQLite state digest"),
      parent_state_digest: row.parent_state_digest === null
        ? null : this.requireDigest(row.parent_state_digest, "SQLite parent state digest"),
      delta: decodeAuthorityStateDelta(this.parseJson(row.delta, "SQLite authority state delta")),
      events: canonicalAuthorityObjectList(this.parseJson(row.events, "SQLite events"), "SQLite events"),
      receipts: canonicalAuthorityObjectList(this.parseJson(row.receipts, "SQLite receipts"), "SQLite receipts"),
    };
  }

  /**
   * Rebuild the exact projection this row published and revalidate its proof.
   *
   * `base` is either the state immediately before the row, or the checkpoint
   * that row must equal byte for byte. Both forms recompute the commit digest,
   * so a torn delta, a forged projection or edited events/receipts fail closed.
   */
  private verifyCommitRow(
    row: SqliteCommitRow,
    identity: string,
    base: {kind: "predecessor" | "sealed"; state: SqliteReplayCursor},
  ): SqliteReplayCursor {
    const replay = base.state.replay;
    if (base.kind === "sealed") {
      if (row.cursor !== base.state.cursor) protocol("SQLite authority state log window is invalid");
      if (row.state_digest !== base.state.digest) protocol("SQLite authority checkpoint state digest mismatch");
    } else {
      if (row.cursor !== base.state.cursor + 1n) protocol("SQLite authority state log cursor lineage is invalid");
      const parentMatches = row.cursor === 1n
        ? row.parent_state_digest === null : row.parent_state_digest === base.state.digest;
      if (!parentMatches) protocol("SQLite authority state log parent lineage is invalid");
      replay.apply(row.delta);
      // Empty deltas retain a proven predecessor, but the root must derive its
      // own proof. Every row still checks its declared state and full commit.
      const digest = row.cursor > 1n && row.delta.operations.length === 0
        ? base.state.digest : replay.stateDigest();
      if (digest !== row.state_digest) protocol("SQLite authority state log digest mismatch");
    }
    const expected = replay.commitDigest(commitFields(identity, row.cursor, row.operation_id, row.events, row.receipts));
    if (row.commit_digest !== expected) protocol("SQLite committed row digest mismatch");
    return {cursor: row.cursor, digest: row.state_digest, replay};
  }

  private loadCheckpoint(
    db: DatabaseSync,
    cursor: bigint,
    checkpointStmt?: StatementSync,
  ): SqliteReplayCursor {
    const expected = authorityStateCheckpointCursor(cursor);
    const stmt = checkpointStmt ?? db.prepare(
      "SELECT cursor, projection, projection_digest FROM checkpoints WHERE cursor = ?",
    );
    const row = stmt.get(expected.toString());
    if (!row) protocol("SQLite authority checkpoint is missing for its window");
    const replay = new AuthorityStateReplay(this.parseJson(row.projection, "SQLite checkpoint projection"));
    const digest = this.requireDigest(row.projection_digest, "SQLite checkpoint digest");
    if (replay.stateDigest() !== digest) protocol("SQLite authority checkpoint digest mismatch");
    return {cursor: expected, replay, digest};
  }

  private windowRows(db: DatabaseSync, from: bigint, to: bigint): Record<string, unknown>[] {
    const rows = db.prepare(`SELECT ${COMMIT_COLUMNS} FROM commits WHERE cursor >= ? AND cursor <= ? ORDER BY cursor`)
      .all(from.toString(), to.toString()) as unknown as Record<string, unknown>[];
    if (BigInt(rows.length) !== to - from + 1n) {
      protocol("SQLite authority state log does not cover its checkpoint window");
    }
    return rows;
  }

  /**
   * Verify one contiguous span of retained transactions.
   *
   * Recovery starts at the checkpoint covering `from`, so it is bounded by the
   * checkpoint interval plus the caller's own request span. Every row from the
   * checkpoint through `to` must be present and must reconstruct the next
   * state; history outside the requested span is verified when it is read or
   * when `verifyAuthorityHistory` audits the complete archive.
   */
  private verifiedRange(db: DatabaseSync, from: bigint, to: bigint,
    consume: (row: SqliteCommitRow, replay: AuthorityStateReplay, identity: string) => void,
    knownIdentity?: string): void {
    const identity = knownIdentity ?? this.identity(db);
    const checkpoint = this.loadCheckpoint(db, from);
    const rows = this.windowRows(db, checkpoint.cursor, to);
    let state = checkpoint;
    for (const raw of rows) {
      const row = this.decodeCommitRow(raw);
      state = this.verifyCommitRow(row, identity,
        row.cursor === checkpoint.cursor ? {kind: "sealed", state} : {kind: "predecessor", state});
      if (row.cursor >= from) consume(row, state.replay, identity);
    }
  }

  /** The live head, proven without materializing retained history. */
  private current(db: DatabaseSync, knownIdentity?: string):
  {state: SqliteStateCursor; provider_revision: string; identity: string} | null {
    const identity = knownIdentity ?? this.identity(db);
    // The live head is proven from its own evidence instead of by replaying how
    // it was reached: the head row's digest covers the live projection, the
    // retained transaction at that cursor must carry the same state digest and
    // must reproduce its exact commit proof, and the cursor bounds must stay
    // contiguous with the head. Projection decoding never replays history;
    // the indexed continuity count still depends on retained cursor count.
    const bounds = cachedPrepare(db, `SELECT
      (SELECT CAST(MIN(cursor) AS TEXT) FROM commits) AS first,
      (SELECT CAST(MAX(cursor) AS TEXT) FROM commits) AS last,
      CAST((SELECT COUNT(*) FROM commits) AS TEXT) AS count`).get();
    const row = cachedPrepare(
      db,
      "SELECT CAST(cursor AS TEXT) AS sequence, projection, state_digest FROM head WHERE singleton = 1",
    ).get();
    if (!row) {
      if (cachedPrepare(db, "SELECT 1 FROM commits LIMIT 1").get() ||
          cachedPrepare(db, "SELECT 1 FROM checkpoints LIMIT 1").get()) {
        protocol("SQLite authority head is missing for retained transactions");
      }
      return null;
    }
    if (typeof row.sequence !== "string" || !/^[1-9]\d*$/.test(row.sequence)) {
      protocol("Invalid SQLite authority head cursor");
    }
    const cursor = BigInt(row.sequence);
    if (!(bounds?.count === "0" && bounds.last === null) &&
        (bounds?.first !== "1" || bounds.last !== bounds.count || bounds.last !== row.sequence)) {
      protocol("SQLite authority store is not a contiguous committed lineage");
    }
    const retained = cachedPrepare(db, `SELECT ${COMMIT_COLUMNS} FROM commits WHERE cursor = ?`).get(row.sequence) as
      | Record<string, unknown>
      | undefined;
    if (matchVerifiedSqliteHead(this.path, identity, row.sequence, row.state_digest, row.projection, retained)) {
      const parent = cursor === 1n ? null : cachedPrepare(db, "SELECT state_digest FROM commits WHERE cursor = ?")
        .get((cursor - 1n).toString());
      const parentMatches = cursor === 1n
        ? retained!.parent_state_digest === null
        : retained!.parent_state_digest === parent?.state_digest;
      if (parentMatches && cachedPrepare(db, "SELECT 1 FROM checkpoints WHERE cursor = ?")
        .get(authorityStateCheckpointCursor(cursor).toString())) {
        const digest = row.state_digest as string;
        const projection = JSON.parse(row.projection as string) as JsonObject;
        return {state: {cursor, projection, digest}, provider_revision: `${identity}:${cursor}`, identity};
      }
    }
    const parsedProjection = this.parseJson(row.projection, "SQLite head projection");
    const isCanonicalParsed = isAuthorityJsonObject(parsedProjection) && isCanonicalParsedAuthorityJson(parsedProjection);
    const projection = isCanonicalParsed
      ? parsedProjection
      : canonicalAuthorityObject(parsedProjection, "SQLite head projection");
    const projectionBytes = Buffer.from(JSON.stringify(projection), "utf8");
    const digest = this.requireDigest(row.state_digest, "SQLite head state digest");
    if (createHash("sha256").update(projectionBytes).digest("hex") !== digest) {
      protocol("SQLite authority head digest mismatch");
    }
    if (!retained) protocol("SQLite authority head has no retained transaction");
    const newest = this.decodeCommitRow(retained as unknown as Record<string, unknown>);
    if (newest.state_digest !== digest) protocol("SQLite authority head state digest is not retained");
    const parent = cursor === 1n ? null : cachedPrepare(db, "SELECT state_digest FROM commits WHERE cursor = ?")
      .get((cursor - 1n).toString());
    if (cursor === 1n
      ? newest.parent_state_digest !== null
      : newest.parent_state_digest !== parent?.state_digest) {
      protocol("SQLite authority head parent lineage is invalid");
    }
    if (newest.commit_digest !== hashCanonicalCommitEnvelope(
      commitFields(identity, cursor, newest.operation_id, newest.events, newest.receipts),
      (hash) => { hash.update(projectionBytes); },
    )) {
      protocol("SQLite committed row digest mismatch");
    }
    // Recovery of this head resumes from one retained checkpoint, so its
    // existence is part of the live contract even though its content is proven
    // when history is actually materialized.
    if (!cachedPrepare(db, "SELECT 1 FROM checkpoints WHERE cursor = ?")
      .get(authorityStateCheckpointCursor(cursor).toString())) {
      protocol("SQLite authority checkpoint is missing for the live window");
    }
    if (
      isCanonicalParsed &&
      typeof row.projection === "string" &&
      typeof retained.delta === "string" &&
      typeof retained.events === "string" &&
      typeof retained.receipts === "string"
    ) {
      recordVerifiedSqliteHead(this.path, {
        identity,
        sequence: row.sequence,
        stateDigest: digest,
        rawProjection: row.projection,
        operationId: newest.operation_id,
        commitDigest: newest.commit_digest,
        parentStateDigest: newest.parent_state_digest,
        rawDelta: retained.delta,
        rawEvents: retained.events,
        rawReceipts: retained.receipts,
      });
    }
    return {state: {cursor, projection, digest}, provider_revision: `${identity}:${cursor}`, identity};
  }

  async storeIdentity(): Promise<AuthorityStoreIdentityResult> {
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    try {
      if (this.existingOnly) {
        handle = this.openReadOnly();
        if (!handle) return {status: "unavailable", reason_code: "store_identity_unavailable", reason: "SQLite authority database is missing"};
        handle.db.exec("BEGIN");
        inTransaction = true;
        return {status: "available", store_identity: this.identity(handle.db)};
      }
      return await this.withWriteTransaction<AuthorityStoreIdentityResult>(false, (opened, identity) => {
        handle = opened;
        return {status: "available", store_identity: identity};
      });
    }
    catch (error) { healthy = false; return readFailure(error); }
    finally { this.releaseReadHandle(handle, inTransaction, healthy); }
  }

  async loadAuthority(): Promise<AuthorityStoreLoadResult> {
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    try {
      handle = this.openReadOnly();
      if (!handle) return {status: "missing"};
      handle.db.exec("BEGIN");
      inTransaction = true;
      const current = this.current(handle.db);
      if (current === null) return {status: "missing"};
      return {status: "loaded", cursor: current.state.cursor.toString(),
        provider_revision: current.provider_revision, head: current.state.projection};
    } catch (error) { healthy = false; return readFailure(error); }
    finally { this.releaseReadHandle(handle, inTransaction, healthy); }
  }

  private async readSnapshot(): Promise<AuthorityStoreSnapshotResult> {
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    let identity: AuthorityStoreIdentityResult = {status: "unavailable",
      reason_code: "store_identity_unavailable", reason: "SQLite authority database is missing"};
    try {
      handle = this.openReadOnly();
      if (!handle) return {identity, authority: {status: "missing"}};
      handle.db.exec("BEGIN");
      inTransaction = true;
      const storeIdentity = this.identity(handle.db);
      identity = {status: "available", store_identity: storeIdentity};
      const current = this.current(handle.db, storeIdentity);
      return {identity, authority: current === null ? {status: "missing"} : {
        status: "loaded", cursor: current.state.cursor.toString(),
        provider_revision: current.provider_revision, head: current.state.projection}};
    } catch (error) {
      healthy = false;
      const failure = readFailure(error);
      return {identity: identity.status === "available" ? identity : failure, authority: failure};
    } finally { this.releaseReadHandle(handle, inTransaction, healthy); }
    // No await while the transaction owns the connection. No transaction or
    // head survives this method; pooled handles revalidate path inode on checkout.
  }

  /** No await between BEGIN and ROLLBACK: another DatabaseSync request must not
   * block this event loop while the transaction holder awaits filesystem I/O.
   * The transaction excludes writers; it cannot roll back external run files. */
  async withCheckpointHead(save: (head: AuthorityStoreHead, identity: string) => JsonObject): Promise<JsonObject> {
    return this.withWriteTransaction(true, (handle, identity) => this.saveCheckpoint(handle, identity, save));
  }

  private saveCheckpoint(handle: SqliteAuthorityPooledHandle, identity: string,
      save: (head: AuthorityStoreHead, identity: string) => JsonObject): JsonObject {
    let healthy = true;
    let detached = false;
    try {
      assertConfirmedTargetUnchanged(handle.db);
      const current = this.current(handle.db, identity);
      if (!current) throw new Error("checkpoint authority head is missing");
      assertConfirmedTargetUnchanged(handle.db);
      const result = save({head: current.state.projection,
        provider_revision: current.provider_revision, cursor: current.state.cursor.toString()}, current.identity);
      if (result instanceof Promise) throw new Error("checkpoint save must be synchronous");
      return result;
    } catch (error) {
      healthy = false;
      if (isDetachedPermissionError(error)) detached = true;
      throw error;
    } finally {
      if (detached) {
        try { handle.db.exec("ROLLBACK"); } catch { /* ignore */ }
        releaseDetachedWriteHandle(handle, handle.db, this.path);
        closeSqliteAuthorityHandles(this.path);
      } else {
        this.releaseReadHandle(handle, true, healthy);
      }
    }
  }

  async commitAuthority(commit: AuthorityStoreCommit): Promise<AuthorityStoreCommitResult> {
    let normalized: AuthorityStoreCommit;
    try {
      normalized = normalizeAuthorityStoreCommit(commit);
      if (normalized.expected_provider_revision !== null && !REVISION.test(normalized.expected_provider_revision)) {
        protocol("Invalid expected SQLite provider revision");
      }
      if (canonicalAuthorityBytes(normalized).byteLength > 16 * 1024 * 1024) {
        return {status: "failed", reason_code: "store_capacity_exhausted", reason: "SQLite commit exceeds 16 MiB"};
      }
    } catch (error) { return {status: "failed", reason_code: "invalid_commit_request",
      reason: error instanceof Error ? error.message : "Invalid commit"}; }
    try {
      return await this.withWriteTransaction(true, (handle, identity) =>
        this.commitOpened(normalized, handle, identity));
    } catch (error) {
      return writeFailure(error);
    }
  }

  private commitOpened(normalized: AuthorityStoreCommit, handle: SqliteAuthorityPooledHandle,
      identity: string): AuthorityStoreCommitResult {
    let transactionOpen = true;
    let committing = false;
    let healthy = true;
    let detached = false;
    const db = handle.db;
    try {
      const current = this.current(db, identity);
      const cursor = current?.state.cursor ?? null;
      const revision = current?.provider_revision ?? null;
      let conflict: "provider_revision_mismatch" | "operation_id_exists" | null = null;
      // Replay proves the retained transaction in this same write snapshot.
      // A matching stored digest alone is not evidence that its row is intact.
      const existingRow = cachedPrepare(db, `SELECT ${COMMIT_COLUMNS} FROM commits WHERE operation_id = ?`)
        .get(normalized.operation_id);
      if (existingRow) {
        const retained = this.decodeCommitRow(existingRow);
        let verified = false;
        let replayResult: AuthorityStoreCommitResult | null = null;
        this.verifiedRange(db, retained.cursor, retained.cursor, (row, _replay, verifiedIdentity) => {
          if (row.operation_id !== normalized.operation_id) {
            protocol("SQLite replay is not part of its retained window");
          }
          verified = true;
          const digest = commitDigest(verifiedIdentity, row.cursor, normalized.operation_id,
            normalized.next_projection, normalized.events, normalized.receipts);
          if (digest === row.commit_digest) replayResult = {status: "applied",
            provider_revision: `${verifiedIdentity}:${row.cursor}`, cursor: row.cursor.toString()};
        }, identity);
        if (!verified) protocol("SQLite replay is not part of its retained window");
        if (replayResult) {
          db.exec("ROLLBACK"); transactionOpen = false;
          return replayResult;
        }
        conflict = "operation_id_exists";
      }
      if (!conflict && revision !== normalized.expected_provider_revision) conflict = "provider_revision_mismatch";
      if (conflict) {
        db.exec("ROLLBACK"); transactionOpen = false;
        return {status: "conflict", conflict_kind: conflict, current_provider_revision: revision,
          current_cursor: cursor?.toString() ?? null};
      }
      // Enforce private modes BEFORE any INSERT so large writes cannot spill
      // uncommitted pages into a group- or world-readable WAL file.
      ensurePrivateAuthorityModes(db, true);
      const next = (cursor ?? 0n) + 1n;
      if (next > MAX_SEQUENCE) protocol("SQLite authority sequence exhausted");
      const before = current?.state ?? {cursor: 0n, projection: {}, digest: ""};
      const nextState = normalized.next_projection;
      const delta = authorityStateDelta(before.projection, nextState);
      // The encoder is proved before it is persisted: replaying the stored
      // delta must reproduce the committed projection byte for byte.
      if (!authorityStateDeltaReconstructs(before.projection, delta, nextState)) {
        protocol("SQLite authority state delta does not reconstruct its commit");
      }
      const nextStateJson = JSON.stringify(nextState);
      const nextStateBytes = Buffer.from(nextStateJson, "utf8");
      const stateDigest = createHash("sha256").update(nextStateBytes).digest("hex");
      const nextCommitDigest = hashCanonicalCommitEnvelope(
        commitFields(identity, next, normalized.operation_id, normalized.events, normalized.receipts),
        (hash) => { hash.update(nextStateBytes); },
      );
      if (isAuthorityStateCheckpoint(next)) {
        cachedPrepare(db, "INSERT INTO checkpoints VALUES (?, ?, ?)")
          .run(next.toString(), nextStateJson, stateDigest);
      }
      cachedPrepare(db, "INSERT INTO commits VALUES (?, ?, ?, ?, ?, ?, ?, ?)").run(next.toString(),
        normalized.operation_id,
        nextCommitDigest,
        stateDigest, cursor === null ? null : before.digest,
        JSON.stringify(delta), JSON.stringify(normalized.events), JSON.stringify(normalized.receipts));
      cachedPrepare(db, `INSERT INTO head VALUES (1, ?, ?, ?)
        ON CONFLICT(singleton) DO UPDATE SET cursor = excluded.cursor, projection = excluded.projection,
          state_digest = excluded.state_digest`).run(next.toString(), nextStateJson, stateDigest);
      // Re-verify target and sidecar identity immediately before COMMIT.
      ensurePrivateAuthorityModes(db, true);
      committing = true;
      db.exec("COMMIT"); transactionOpen = false;
      if (ensurePrivateAuthorityModes(db, false)) {
        healthy = false;
        detached = true;
        return {
          status: "ambiguous",
          reason_code: "commit_outcome_unknown",
          reason: "SQLite COMMIT outcome is unknown; reconcile by operation receipt",
        };
      }
      return {status: "applied", provider_revision: `${identity}:${next}`, cursor: next.toString()};
    } catch (error) {
      healthy = false;
      if (isDetachedPermissionError(error)) detached = true;
      if (transactionOpen) { try { handle.db.exec("ROLLBACK"); } catch { /* close also abandons the transaction */ } }
      if (committing) return {status: "ambiguous", reason_code: "commit_outcome_unknown",
        reason: "SQLite COMMIT outcome is unknown; reconcile by operation receipt"};
      return writeFailure(error);
    } finally {
      if (detached) {
        releaseDetachedWriteHandle(handle, handle.db, this.path);
        // Evict any idle pooled ro/rw handles that may still be bound to an unlinked WAL
        // so subsequent receipt reconciliation reads durable state from the live path.
        closeSqliteAuthorityHandles(this.path);
      } else {
        handle.release(healthy && !transactionOpen && !handleHasUnverifiedMetadata(handle.db));
      }
    }
  }

  async readReceipt(operationId: string): Promise<AuthorityStoreReceiptResult> {
    const batch = await this.readReceipts([operationId]);
    return batch.status === "receipts" ? batch.results[0]! : batch;
  }

  /** One snapshot and one proof per touched checkpoint window. The operation
   * index still resolves each requested ID; scanned data never substitutes for
   * lookup, and no verified state escapes this transaction as a cache. */
  async readReceipts(operationIds: readonly string[]): Promise<AuthorityStoreReceiptBatchResult> {
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    try {
      if (!Array.isArray(operationIds) || operationIds.length < 1 || operationIds.length > 64) {
        protocol("receipt batch requires 1..64 operations");
      }
      for (const id of operationIds) requireAuthorityStoreId(id, "operation id");
      const missing = (): AuthorityStoreReceiptBatchResult => ({status: "receipts",
        results: operationIds.map(() => ({status: "missing"}))});
      handle = this.openReadOnly();
      if (!handle) return missing();
      const db = handle.db;
      db.exec("BEGIN");
      inTransaction = true;
      const head = this.current(db);
      if (head === null) return missing();
      const ranges = new Map<bigint, {from: bigint; to: bigint}>();
      const selectByOperation = db.prepare(`SELECT ${COMMIT_COLUMNS} FROM commits WHERE operation_id = ?`);
      const selected = operationIds.map(id => {
        const row = selectByOperation.get(id) as unknown as Record<string, unknown> | undefined;
        if (!row) return null;
        const cursor = this.decodeCommitRow(row).cursor;
        const checkpoint = authorityStateCheckpointCursor(cursor);
        const range = ranges.get(checkpoint);
        ranges.set(checkpoint, {from: range && range.from < cursor ? range.from : cursor,
          to: range && range.to > cursor ? range.to : cursor});
        return cursor;
      });
      // Retain only requested receipts, not all reconstructed projections from
      // every window. Even sparse requests never scan the gap between windows.
      const verified = new Map<string, AuthorityStoreReceiptResult>();
      const wanted = new Set(operationIds);
      for (const {from, to} of ranges.values()) {
        this.verifiedRange(db, from, to, (row, _replay, identity) => {
          if (wanted.has(row.operation_id)) verified.set(row.operation_id, {status: "found", cursor: row.cursor.toString(),
            provider_revision: `${identity}:${row.cursor}`, receipts: row.receipts});
        }, head.identity);
      }
      const results = operationIds.map((id, index): AuthorityStoreReceiptResult => {
        const cursor = selected[index];
        if (cursor === null) return {status: "missing"};
        const result = verified.get(id);
        if (result?.status !== "found" || result.cursor !== cursor!.toString()) {
          protocol("SQLite authority receipt is not part of its retained window");
        }
        return result;
      });
      return {status: "receipts", results};
    } catch (error) { healthy = false; return readFailure(error); }
    finally { this.releaseReadHandle(handle, inTransaction, healthy); }
  }

  async scanCommitted(afterCursor: string | null, limit: number): Promise<AuthorityStoreScanResult> {
    const scan = AuthorityJournalScan.prepare(afterCursor, limit);
    if (!(scan instanceof AuthorityJournalScan)) return scan;
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    try {
      handle = this.openReadOnly();
      if (!handle) return scan.page([], null);
      const db = handle.db;
      db.exec("BEGIN");
      inTransaction = true;
      const head = this.current(db);
      const range = scan.rangeFailure(head?.state.cursor.toString() ?? null);
      if (range) return range;
      const rows = db.prepare(`SELECT ${COMMIT_COLUMNS} FROM commits WHERE cursor > ? ORDER BY cursor LIMIT ?`)
        .all(scan.offset.toString(), BigInt(limit) + 1n) as unknown as Record<string, unknown>[];
      // One bounded pass verifies the whole returned page: recovery starts at
      // the checkpoint covering the first row, and the lookahead row both
      // proves has_more and closes the verified span.
      const verified: AuthorityStoreCommittedTransaction[] = [];
      if (rows.length) this.verifiedRange(db, BigInt(String(rows[0]!.sequence)),
        BigInt(String(rows[rows.length - 1]!.sequence)), (row, replay, identity) => {
          verified.push({cursor: row.cursor.toString(), provider_revision: `${identity}:${row.cursor}`,
            operation_id: row.operation_id, projection: replay.snapshot(), events: row.events, receipts: row.receipts});
        }, head?.identity);
      return scan.page(verified, head === null ? null : {cursor: head.state.cursor.toString(),
        provider_revision: head.provider_revision, head: head.state.projection});
    } catch (error) { healthy = false; return readFailure(error); }
    finally { this.releaseReadHandle(handle, inTransaction, healthy); }
  }

  /**
   * Linear full-history audit.
   *
   * Normal reads verify the live checkpoint window and every row they return.
   * A gap, rewritten delta or rewritten checkpoint outside that window is
   * proven here instead, so recovery and qualification can demand the complete
   * archive without making every read pay for all history.
   */
  async verifyAuthorityHistory(): Promise<SqliteAuthorityHistoryAudit | AuthorityStoreReadFailure> {
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    try {
      handle = this.openReadOnly();
      if (!handle) {
        return {status: "failed", reason_code: "provider_read_unavailable", reason: "SQLite authority database is missing"};
      }
      const db = handle.db;
      db.exec("BEGIN");
      inTransaction = true;
      const identity = this.identity(db);
      const head = this.current(db, identity);
      if (head === null) {
        return {schema_version: "loopx_sqlite_authority_history_audit_v0", status: "verified", commits: 0, checkpoints: 0};
      }
      const counted = db.prepare("SELECT COUNT(*) AS count FROM checkpoints").get();
      const pageStmt = db.prepare(`SELECT ${COMMIT_COLUMNS} FROM commits WHERE cursor > ? ORDER BY cursor LIMIT ?`);
      const checkpointStmt = db.prepare(
        "SELECT cursor, projection, projection_digest FROM checkpoints WHERE cursor = ?",
      );
      let state: SqliteReplayCursor = {cursor: 0n, digest: "", replay: new AuthorityStateReplay({})};
      let cursor = 0n;
      let commits = 0;
      for (;;) {
        const rows = pageStmt.all(cursor.toString(), BigInt(AUDIT_PAGE)) as unknown as Record<string, unknown>[];
        if (rows.length === 0) break;
        for (const raw of rows) {
          const row = this.decodeCommitRow(raw);
          // The exact delta chain is proved from the empty root, so a retained
          // delta can never diverge from the history it claims to extend.
          const replayed = this.verifyCommitRow(row, identity, {kind: "predecessor", state});
          if (isAuthorityStateCheckpoint(row.cursor)) {
            const checkpoint = this.loadCheckpoint(db, row.cursor, checkpointStmt);
            const sealed = this.verifyCommitRow(row, identity, {kind: "sealed", state: checkpoint});
            if (sealed.digest !== replayed.digest ||
                sealed.replay.canonicalJson() !== replayed.replay.canonicalJson()) {
              protocol("SQLite authority checkpoint does not match retained history");
            }
          }
          state = replayed;
          cursor = row.cursor;
          commits += 1;
        }
      }
      if (state.cursor !== head.state.cursor || state.digest !== head.state.digest) {
        protocol("SQLite authority history does not reach the head");
      }
      return {schema_version: "loopx_sqlite_authority_history_audit_v0", status: "verified", commits,
        checkpoints: Number(counted?.count ?? 0)};
    } catch (error) { healthy = false; return readFailure(error); }
    finally { this.releaseReadHandle(handle, inTransaction, healthy); }
  }

  /** Retained-byte and recovery-bound evidence for the local profile. */
  async boundedProfile(): Promise<SqliteAuthorityBoundedProfile | AuthorityStoreReadFailure> {
    let handle: SqliteAuthorityPooledHandle | null = null;
    let inTransaction = false;
    let healthy = true;
    try {
      handle = this.openReadOnly();
      if (!handle) {
        return {status: "failed", reason_code: "provider_read_unavailable", reason: "SQLite authority database is missing"};
      }
      const db = handle.db;
      db.exec("BEGIN");
      inTransaction = true;
      const head = this.current(db);
      if (head === null) {
        return {status: "failed", reason_code: "provider_read_unavailable", reason: "SQLite authority database is empty"};
      }
      const counted = db.prepare("SELECT COUNT(*) AS count FROM commits").get();
      // SQLite length(TEXT) counts characters, not the encoded JSON bytes.
      const retained = db.prepare(`SELECT
        (SELECT COUNT(*) FROM checkpoints) AS checkpoints,
        (SELECT COALESCE(SUM(length(CAST(projection AS BLOB))), 0) FROM checkpoints) AS projection_bytes,
        (SELECT COALESCE(SUM(length(CAST(delta AS BLOB))), 0) FROM commits) AS delta_bytes,
        (SELECT COALESCE(SUM(length(CAST(events AS BLOB)) + length(CAST(receipts AS BLOB))), 0) FROM commits) AS payload_bytes`).get();
      const cursor = head.state.cursor;
      return {
        schema_version: "loopx_sqlite_authority_bounded_profile_v0",
        status: "available",
        cursor: cursor.toString(),
        commits: Number(counted?.count ?? 0),
        checkpoints: Number(retained?.checkpoints ?? 0),
        checkpoint_interval: AUTHORITY_STATE_CHECKPOINT_INTERVAL,
        replay_budget_commits: authorityStateReplayBudget(),
        recovery_tail_commits: Number(cursor - authorityStateCheckpointCursor(cursor)),
        retained_projection_bytes: Number(retained?.projection_bytes ?? 0),
        retained_delta_bytes: Number(retained?.delta_bytes ?? 0),
        retained_payload_bytes: Number(retained?.payload_bytes ?? 0),
        database_bytes: fileBytes(this.path),
        wal_bytes: fileBytes(`${this.path}-wal`),
        shm_bytes: fileBytes(`${this.path}-shm`),
      };
    } catch (error) { healthy = false; return readFailure(error); }
    finally { this.releaseReadHandle(handle, inTransaction, healthy); }
  }
}

/** The exact v0 commit proof, retained so stored digests stay comparable. */
export function commitDigest(
  identity: string,
  cursor: bigint,
  operationId: string,
  projection: JsonObject,
  events: readonly JsonObject[],
  receipts: readonly JsonObject[],
): string {
  return canonicalAuthoritySha256({...commitFields(identity, cursor, operationId, events, receipts), next_projection: projection});
}

function commitFields(identity: string, cursor: bigint, operationId: string,
  events: readonly JsonObject[], receipts: readonly JsonObject[]): Omit<AuthorityStoreCommit, "next_projection"> {
  return {expected_provider_revision: cursor === 1n ? null : `${identity}:${cursor - 1n}`,
    operation_id: operationId, events, receipts};
}
