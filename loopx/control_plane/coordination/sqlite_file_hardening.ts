/**
 * Shared security and durability hardening primitives for sibling SQLite modules
 * (`sqlite_authority_migration`, `sqlite_backup`, `inbox_sqlite_reader`, and
 * `authority_format_inspection`).
 *
 * Synchronizes the #10252 + #10330 invariants across all sibling SQLite open
 * sites without touching `sqlite_authority_store.ts`:
 * - Explicit `{ allowExtension: false }` on every handle;
 * - Hardened PRAGMAs (`busy_timeout = 5000`, `temp_store = MEMORY`,
 *   `journal_size_limit = 64 MiB` on writable handles, `query_only = ON` on
 *   read-only handles);
 * - Fail-closed regular-file and sidecar validation (`!isSymbolicLink()`,
 *   `isFile()`) before open and `(dev, ino)` verification against
 *   `PRAGMA database_list` after open;
 * - Two-phase atomic POSIX mode tightening (`mode & 0o600` over `0o7777`,
 *   preserving `0400`, rejecting multi-hardlink mutation with `EMULTILINK`,
 *   and never following symlinks) executed in a short-lived child process so
 *   parent POSIX `fcntl` locks are never released.
 */
import { execFileSync } from "node:child_process";
import {
  type BigIntStats,
  constants as fsConstants,
  lstatSync,
  mkdirSync,
} from "node:fs";
import { resolve } from "node:path";
import type { DatabaseSync } from "node:sqlite";
import { pathToFileURL } from "node:url";

/** Matches `SQLITE_AUTHORITY_JOURNAL_SIZE_LIMIT_BYTES` (64 MiB). */
export const SQLITE_HARDENED_JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024;
export const SQLITE_HARDENED_BUSY_TIMEOUT_MS = 5000;

const MODE_BITS_MASK = 0o7777n;
const SAFE_ERRNO_CODE = /^[A-Z0-9_]+$/;
const SIDECAR_SUFFIXES = ["-wal", "-shm", "-journal"] as const;

export type SqliteHardeningFailureKind = "path" | "symlink" | "permission" | "detached";

export class SqliteHardeningError extends Error {
  readonly kind: SqliteHardeningFailureKind;
  readonly code: string;

  constructor(message: string, kind: SqliteHardeningFailureKind, code = "EUNKNOWN") {
    super(message);
    this.name = "SqliteHardeningError";
    this.kind = kind;
    this.code = code;
  }
}

export interface VerifiedFileId {
  readonly dev: bigint;
  readonly ino: bigint;
}

export interface RegularFileSnapshot extends VerifiedFileId {
  readonly size: bigint;
  readonly mode: bigint;
  readonly nlink: bigint;
}

export interface VerifiedSqliteTarget {
  readonly configuredPath: string;
  readonly file: string;
  readonly dev: bigint;
  readonly ino: bigint;
  wal: VerifiedFileId | null;
  shm: VerifiedFileId | null;
}

interface PendingModeTightenTarget {
  readonly path: string;
  readonly dev: string;
  readonly ino: string;
}

export function safeSqliteErrnoCode(error: unknown, fallback = "EUNKNOWN"): string {
  const code = (error as NodeJS.ErrnoException | undefined)?.code;
  return typeof code === "string" && SAFE_ERRNO_CODE.test(code) ? code : fallback;
}

export function isPrivatePosixMode(mode: bigint | number): boolean {
  const masked = Number(BigInt(mode) & MODE_BITS_MASK);
  return (masked & 0o600) === masked;
}

export function validateSqliteFilePath(filePath: string, label: string): string {
  if (typeof filePath !== "string" || filePath.length === 0 || filePath.includes("\0")) {
    throw new SqliteHardeningError(`${label} must be a non-empty path without NUL bytes`, "path", "EINVAL");
  }
  return resolve(filePath);
}

export function ensurePrivateSqliteParentDir(directory: string): void {
  try {
    mkdirSync(directory, { recursive: true, mode: 0o700 });
  } catch (error) {
    const code = safeSqliteErrnoCode(error);
    throw new SqliteHardeningError(
      `SQLite parent directory could not be prepared (${code}); verify directory ownership and permissions`,
      "permission",
      code,
    );
  }
}

/**
 * Build a non-creating SQLite URI (`?mode=rw`) so POSIX writable opens never
 * fall back to `SQLITE_OPEN_CREATE` with the process umask.
 */
export function sqliteNonCreatingWriteLocation(dbPath: string): string {
  if (process.platform === "win32" && (dbPath.startsWith("\\\\?\\") || dbPath.startsWith("\\\\.\\"))) {
    return dbPath;
  }
  return `${pathToFileURL(dbPath).href}?mode=rw`;
}

/**
 * Verify that `filePath` exists as a regular file (never a symlink, directory,
 * FIFO, or device) and that any existing `-wal`, `-shm`, or `-journal` sidecars
 * are also regular non-symlink files before SQLite opens the database.
 */
export function assertRegularSqliteFile(filePath: string, label: string): RegularFileSnapshot {
  let st: BigIntStats;
  try {
    st = lstatSync(filePath, { bigint: true });
  } catch (error) {
    const code = safeSqliteErrnoCode(error);
    throw new SqliteHardeningError(
      `${label} could not be inspected (${code})`,
      code === "ENOENT" || code === "ENOTDIR" ? "path" : "permission",
      code,
    );
  }
  if (st.isSymbolicLink()) {
    throw new SqliteHardeningError(`${label} must not be a symbolic link`, "symlink", "ELOOP");
  }
  if (!st.isFile()) {
    throw new SqliteHardeningError(`${label} must be a regular file`, "symlink", "ENOTREGULAR");
  }
  assertRegularSqliteSidecars(filePath, label);
  return { dev: st.dev, ino: st.ino, size: st.size, mode: st.mode, nlink: st.nlink };
}

export function assertRegularSqliteSidecars(filePath: string, label: string): void {
  for (const suffix of SIDECAR_SUFFIXES) {
    const sidecarPath = `${filePath}${suffix}`;
    let st: BigIntStats | undefined;
    try {
      st = lstatSync(sidecarPath, { bigint: true, throwIfNoEntry: false });
    } catch (error) {
      const code = safeSqliteErrnoCode(error);
      throw new SqliteHardeningError(`${label} sidecar could not be inspected (${code})`, "permission", code);
    }
    if (!st) continue;
    if (st.isSymbolicLink()) {
      throw new SqliteHardeningError(`${label} sidecar must not be a symbolic link`, "symlink", "ELOOP");
    }
    if (!st.isFile()) {
      throw new SqliteHardeningError(`${label} sidecar must be a regular file`, "symlink", "ENOTREGULAR");
    }
  }
}

export function assertNoPreexistingSqliteSidecars(filePath: string, label: string): void {
  for (const suffix of SIDECAR_SUFFIXES) {
    const sidecarPath = `${filePath}${suffix}`;
    let st: BigIntStats | undefined;
    try {
      st = lstatSync(sidecarPath, { bigint: true, throwIfNoEntry: false });
    } catch (error) {
      const code = safeSqliteErrnoCode(error);
      throw new SqliteHardeningError(`${label} sidecar path could not be verified (${code})`, "permission", code);
    }
    if (!st) continue;
    if (st.isSymbolicLink()) {
      throw new SqliteHardeningError(`${label} sidecar must not be a symbolic link`, "symlink", "ELOOP");
    }
    throw new SqliteHardeningError(`${label} sidecar already exists (EEXIST)`, "path", "EEXIST");
  }
}

function normalizeJournalSizeLimitBytes(limitBytes: number | undefined): number {
  if (limitBytes === undefined) return SQLITE_HARDENED_JOURNAL_SIZE_LIMIT_BYTES;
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

export function applyReadOnlySqlitePragmas(db: DatabaseSync): void {
  db.exec(
    `PRAGMA busy_timeout = ${SQLITE_HARDENED_BUSY_TIMEOUT_MS}; ` +
    "PRAGMA foreign_keys = ON; PRAGMA temp_store = MEMORY; PRAGMA query_only = ON;",
  );
}

export function applyWritableSqlitePragmas(
  db: DatabaseSync,
  options: { journalSizeLimitBytes?: number; deferFullSynchronization?: boolean } = {},
): void {
  const limitBytes = normalizeJournalSizeLimitBytes(options.journalSizeLimitBytes);
  const synchronous = options.deferFullSynchronization ? "" : "PRAGMA synchronous = FULL; ";
  db.exec(
    `PRAGMA busy_timeout = ${SQLITE_HARDENED_BUSY_TIMEOUT_MS}; ` +
    "PRAGMA foreign_keys = ON; PRAGMA temp_store = MEMORY; " +
    synchronous + `PRAGMA journal_size_limit = ${limitBytes};`,
  );
}

/**
 * Cross-check the open SQLite handle's resolved `main` backing file against the
 * pre-open regular-file `(dev, ino)` so an open-time swap or symlink replacement
 * fails closed.
 */
export function verifyOpenedSqliteTarget(
  db: DatabaseSync,
  configuredPath: string,
  expected: VerifiedFileId,
  label: string,
): VerifiedSqliteTarget {
  const resolvedConfigured = resolve(configuredPath);
  if (process.platform === "win32") {
    return {
      configuredPath: resolvedConfigured,
      file: resolvedConfigured,
      dev: expected.dev,
      ino: expected.ino,
      wal: null,
      shm: null,
    };
  }
  let rows: Array<{ name?: unknown; file?: unknown }>;
  try {
    rows = db.prepare("PRAGMA database_list").all() as Array<{ name?: unknown; file?: unknown }>;
  } catch (error) {
    const code = safeSqliteErrnoCode(error);
    throw new SqliteHardeningError(`${label} target verification failed (${code})`, "detached", code);
  }
  const main = rows.find((row) => row.name === "main");
  const file = typeof main?.file === "string" ? main.file : "";
  if (!file) {
    throw new SqliteHardeningError(`${label} opened without a backing file (ENOFILE)`, "detached", "ENOFILE");
  }
  let mainStat: BigIntStats;
  try {
    mainStat = lstatSync(file, { bigint: true });
  } catch (error) {
    const code = safeSqliteErrnoCode(error);
    throw new SqliteHardeningError(`${label} backing file could not be verified (${code})`, "detached", code);
  }
  if (mainStat.isSymbolicLink() || !mainStat.isFile()) {
    throw new SqliteHardeningError(`${label} backing file is not a regular file (ENOTREGULAR)`, "symlink", "ENOTREGULAR");
  }
  if (mainStat.dev !== expected.dev || mainStat.ino !== expected.ino) {
    throw new SqliteHardeningError(`${label} changed during open (ETARGETCHANGED)`, "detached", "ETARGETCHANGED");
  }
  if (resolvedConfigured !== file) {
    let configuredStat: BigIntStats;
    try {
      configuredStat = lstatSync(resolvedConfigured, { bigint: true });
    } catch (error) {
      const code = safeSqliteErrnoCode(error);
      throw new SqliteHardeningError(`${label} path could not be verified (${code})`, "detached", code);
    }
    if (
      configuredStat.isSymbolicLink() ||
      !configuredStat.isFile() ||
      configuredStat.dev !== mainStat.dev ||
      configuredStat.ino !== mainStat.ino
    ) {
      throw new SqliteHardeningError(`${label} path changed during open (ETARGETCHANGED)`, "detached", "ETARGETCHANGED");
    }
  }
  let wal: VerifiedFileId | null = null;
  let shm: VerifiedFileId | null = null;
  for (const [kind, sidecarPath] of [["wal", `${file}-wal`], ["shm", `${file}-shm`]] as const) {
    let sidecarStat: BigIntStats | undefined;
    try {
      sidecarStat = lstatSync(sidecarPath, { bigint: true, throwIfNoEntry: false });
    } catch (error) {
      const code = safeSqliteErrnoCode(error);
      throw new SqliteHardeningError(`${label} sidecar could not be verified (${code})`, "permission", code);
    }
    if (!sidecarStat) continue;
    if (sidecarStat.isSymbolicLink() || !sidecarStat.isFile()) {
      throw new SqliteHardeningError(`${label} sidecar is not a regular file (ENOTREGULAR)`, "symlink", "ENOTREGULAR");
    }
    const id: VerifiedFileId = { dev: sidecarStat.dev, ino: sidecarStat.ino };
    if (kind === "wal") wal = id;
    else shm = id;
  }
  return { configuredPath: resolvedConfigured, file, dev: mainStat.dev, ino: mainStat.ino, wal, shm };
}

/**
 * Isolated two-phase `O_NOFOLLOW` + `fstat` + `fchmod` helper run ONLY on the
 * cold path when a database or sidecar file has disallowed bits in `0o7777`.
 * Running in a child process avoids releasing parent POSIX `fcntl` locks.
 */
const TIGHTEN_VERIFIED_INODES_SCRIPT = `
import { closeSync, constants, fchmodSync, fstatSync, lstatSync, openSync, readFileSync } from "node:fs";
const { main, targets } = JSON.parse(readFileSync(0, "utf8"));
const checkMain = () => {
  const st = lstatSync(main.file, { bigint: true });
  if (st.isSymbolicLink() || !st.isFile() || st.dev !== BigInt(main.dev) || st.ino !== BigInt(main.ino)) {
    const err = new Error("target changed");
    err.code = "ETARGETCHANGED";
    throw err;
  }
  if (main.configuredPath !== main.file) {
    const configured = lstatSync(main.configuredPath, { bigint: true });
    if (
      configured.isSymbolicLink() ||
      !configured.isFile() ||
      configured.dev !== BigInt(main.dev) ||
      configured.ino !== BigInt(main.ino)
    ) {
      const err = new Error("configured path retargeted");
      err.code = "ETARGETCHANGED";
      throw err;
    }
  }
};
const openFlags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);
const opened = [];
try {
  // Phase 1: open and pre-validate ALL targets before mutating any mode bits.
  for (const item of targets) {
    checkMain();
    const fd = openSync(item.path, openFlags);
    const entry = { fd, item, cur: 0, next: 0 };
    opened.push(entry);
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
    entry.cur = cur;
    entry.next = next;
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
  return safeSqliteErrnoCode(error);
}

function tightenVerifiedFilesNoFollow(
  main: VerifiedSqliteTarget,
  targets: readonly PendingModeTightenTarget[],
  label: string,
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
      throw new SqliteHardeningError(`${label} file changed during permission tightening (${code})`, "detached", code);
    }
    if (code === "ELOOP" || code === "EMLINK" || code === "ENOTREGULAR") {
      throw new SqliteHardeningError(`${label} path is not a regular file (${code})`, "symlink", code);
    }
    if (code === "EMULTILINK") {
      throw new SqliteHardeningError(
        `${label} file has multiple hard links and cannot safely have its permissions changed (EMULTILINK)`,
        "permission",
        "EMULTILINK",
      );
    }
    if (code === "EMODEUNCHANGED") {
      throw new SqliteHardeningError(
        `${label} file permissions remained non-private after chmod (EMODEUNCHANGED); filesystem may not enforce POSIX modes`,
        "permission",
        "EMODEUNCHANGED",
      );
    }
    throw new SqliteHardeningError(
      `${label} file permissions could not be tightened to 0600 (${code}); verify file ownership and mode`,
      "permission",
      code,
    );
  }
}

/**
 * Verify regular-file identity and strip disallowed `0o7777` mode bits via
 * `mode & 0o600` (preserving `0400`) on `verified` and its `-wal` / `-shm`
 * sidecars. Rejects symlinks, inode swaps, and multi-hardlink targets cleanly.
 */
export function ensurePrivateSqliteModes(
  verified: VerifiedSqliteTarget,
  label: string,
  options: { allowSidecarCleanup?: boolean; allowUnboundLooseSidecar?: boolean } = {},
): void {
  if (process.platform === "win32") return;
  let mainStat: BigIntStats;
  let configuredStat: BigIntStats;
  try {
    mainStat = lstatSync(verified.file, { bigint: true });
    configuredStat =
      verified.configuredPath === verified.file
        ? mainStat
        : lstatSync(verified.configuredPath, { bigint: true });
  } catch (error) {
    const code = safeSqliteErrnoCode(error);
    const kind = code === "ENOENT" || code === "ENOTDIR" ? "detached" : "permission";
    throw new SqliteHardeningError(`${label} permissions could not be verified (${code})`, kind, code);
  }
  if (
    mainStat.isSymbolicLink() ||
    !mainStat.isFile() ||
    mainStat.dev !== verified.dev ||
    mainStat.ino !== verified.ino ||
    configuredStat.isSymbolicLink() ||
    !configuredStat.isFile() ||
    configuredStat.dev !== verified.dev ||
    configuredStat.ino !== verified.ino
  ) {
    throw new SqliteHardeningError(
      `${label} changed before permission verification could complete (ETARGETCHANGED)`,
      "detached",
      "ETARGETCHANGED",
    );
  }

  const toTighten: PendingModeTightenTarget[] = [];
  const mainNeedsTightening = !isPrivatePosixMode(mainStat.mode);
  if (mainNeedsTightening) {
    if (mainStat.nlink > 1n) {
      throw new SqliteHardeningError(
        `${label} file has multiple hard links and cannot safely have its permissions changed (EMULTILINK)`,
        "permission",
        "EMULTILINK",
      );
    }
    toTighten.push({
      path: verified.file,
      dev: mainStat.dev.toString(),
      ino: mainStat.ino.toString(),
    });
  }

  const newlyBoundSidecars: Array<readonly ["wal" | "shm", VerifiedFileId]> = [];
  const clearedSidecars: Array<"wal" | "shm"> = [];
  for (const [kind, sidecar] of [["wal", `${verified.file}-wal`], ["shm", `${verified.file}-shm`]] as const) {
    let st: BigIntStats | undefined;
    try {
      st = lstatSync(sidecar, { bigint: true, throwIfNoEntry: false });
    } catch (error) {
      const code = safeSqliteErrnoCode(error);
      throw new SqliteHardeningError(`${label} sidecar permissions could not be verified (${code})`, "permission", code);
    }
    const expected = kind === "wal" ? verified.wal : verified.shm;
    if (!st) {
      if (expected !== null) {
        if (options.allowSidecarCleanup) {
          clearedSidecars.push(kind);
          continue;
        }
        throw new SqliteHardeningError(
          `${label} sidecar file disappeared while database connection was open (ETARGETCHANGED)`,
          "detached",
          "ETARGETCHANGED",
        );
      }
      continue;
    }
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new SqliteHardeningError(`${label} sidecar path is not a regular file (ENOTREGULAR)`, "symlink", "ENOTREGULAR");
    }
    if (expected !== null && (st.dev !== expected.dev || st.ino !== expected.ino)) {
      throw new SqliteHardeningError(
        `${label} sidecar file changed while database connection was open (ETARGETCHANGED)`,
        "detached",
        "ETARGETCHANGED",
      );
    }
    if (!isPrivatePosixMode(st.mode)) {
      if (expected === null && !mainNeedsTightening && !options.allowUnboundLooseSidecar) {
        throw new SqliteHardeningError(
          `${label} sidecar appeared unbound with non-private permissions (ETARGETCHANGED)`,
          "detached",
          "ETARGETCHANGED",
        );
      }
      if (st.nlink > 1n) {
        throw new SqliteHardeningError(
          `${label} sidecar has multiple hard links and cannot safely have its permissions changed (EMULTILINK)`,
          "permission",
          "EMULTILINK",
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

  // Also reject any symlinked/non-regular rollback journal sidecar.
  const journalPath = `${verified.file}-journal`;
  let journalStat: BigIntStats | undefined;
  try {
    journalStat = lstatSync(journalPath, { bigint: true, throwIfNoEntry: false });
  } catch (error) {
    const code = safeSqliteErrnoCode(error);
    throw new SqliteHardeningError(`${label} journal permissions could not be verified (${code})`, "permission", code);
  }
  if (journalStat) {
    if (journalStat.isSymbolicLink() || !journalStat.isFile()) {
      throw new SqliteHardeningError(`${label} journal path is not a regular file (ENOTREGULAR)`, "symlink", "ENOTREGULAR");
    }
    if (!isPrivatePosixMode(journalStat.mode)) {
      if (journalStat.nlink > 1n) {
        throw new SqliteHardeningError(
          `${label} journal has multiple hard links and cannot safely have its permissions changed (EMULTILINK)`,
          "permission",
          "EMULTILINK",
        );
      }
      toTighten.push({
        path: journalPath,
        dev: journalStat.dev.toString(),
        ino: journalStat.ino.toString(),
      });
    }
  }

  if (toTighten.length > 0) {
    tightenVerifiedFilesNoFollow(verified, toTighten, label);
  }
  for (const kind of clearedSidecars) {
    if (kind === "wal") verified.wal = null;
    else verified.shm = null;
  }
  for (const [kind, id] of newlyBoundSidecars) {
    if (kind === "wal") verified.wal = id;
    else verified.shm = id;
  }
}

export function posixNoFollowReadFlags(): number {
  return fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0) | (fsConstants.O_NONBLOCK ?? 0);
}

export function posixNoFollowReadWriteFlags(): number {
  return fsConstants.O_RDWR | (fsConstants.O_NOFOLLOW ?? 0) | (fsConstants.O_NONBLOCK ?? 0);
}

export function posixExclusiveCreateFlags(): number {
  return fsConstants.O_CREAT | fsConstants.O_EXCL | fsConstants.O_RDWR | (fsConstants.O_NOFOLLOW ?? 0);
}
