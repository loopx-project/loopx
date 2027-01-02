import { createHash, randomUUID } from "node:crypto";
import { createRequire } from "node:module";
import {
  closeSync,
  constants,
  fstatSync,
  fsyncSync,
  lstatSync,
  mkdirSync,
  openSync,
  readSync,
  writeFileSync,
} from "node:fs";
import { type FileHandle, lstat, mkdir, open, readFile, rename, rm, rmdir, stat } from "node:fs/promises";
import { dirname } from "node:path";

import type { JsonObject } from "./effect_program.ts";
import { EffectRuntimeLockTimeoutError, EffectRuntimeRequestError } from "./effect_runtime_errors.ts";

const MUTATION_LOCK_TIMEOUT_MS = 5_000;
const MUTATION_LOCK_POLL_MS = 25;
const INVALID_LOCK_STALE_MS = 10_000;
export const MUTATION_LOCK_TOKEN_MAX_LENGTH = 256;
const INVALID_LOCK_CLAIM_TOKEN = "__invalid_lock_reclaim__";
const MUTATION_LOCK_RECOVERY_SUFFIX = ".ts-recovery.sqlite";
const MUTATION_OWNER_UTF8 = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true});
const sqliteRequire = createRequire(import.meta.url);
let cachedSqliteDriver: typeof import("node:sqlite") | undefined;

interface CoordinationSlot {
  readGeneration(scope: string): number;
  bumpGeneration(scope: string): number;
}

function isSqliteBusyError(error: unknown): boolean {
  const code = typeof error === "object" && error !== null && "errcode" in error
    ? Number((error as { errcode?: unknown }).errcode) : NaN;
  return Number.isInteger(code) && ((code & 0xff) === 5 || (code & 0xff) === 6);
}

const claimGenerationScope = (token: string): string =>
  `claim:${createHash("sha256").update(token, "utf8").digest("hex")}`;

async function sleepUntil(deadline: number): Promise<void> {
  await new Promise((resolve) =>
    setTimeout(resolve, Math.min(MUTATION_LOCK_POLL_MS, Math.max(0, deadline - performance.now())))
  );
}

async function withCoordinationSlot<T>(
  targetPath: string,
  body: (coord: CoordinationSlot | null) => Promise<T>,
  createIfMissing = true,
  busyTimeoutMs = 0,
): Promise<{ busy: true } | { busy: false; value: T }> {
  const coordPath = `${targetPath}${MUTATION_LOCK_RECOVERY_SUFFIX}`;
  if (!createIfMissing) {
    try { await lstat(coordPath); } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return { busy: false, value: await body(null) };
      throw error;
    }
  } else {
    try { await (await open(coordPath, "ax", 0o600)).close(); } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    }
  }
  const db = new (cachedSqliteDriver ??= sqliteRequire("node:sqlite") as typeof import("node:sqlite")).DatabaseSync(coordPath);
  let inTxn = false;
  try {
    db.exec(`PRAGMA busy_timeout = ${Math.max(0, Math.trunc(busyTimeoutMs))};`);
    try {
      db.exec("PRAGMA synchronous = NORMAL; BEGIN EXCLUSIVE;");
      inTxn = true;
      db.exec("CREATE TABLE IF NOT EXISTS lock_generations (scope TEXT PRIMARY KEY, generation INTEGER NOT NULL CHECK (generation >= 0))");
    } catch (error) {
      if (isSqliteBusyError(error)) return { busy: true };
      throw error;
    }
    const readStmt = db.prepare("SELECT generation FROM lock_generations WHERE scope = ?");
    const bumpStmt = db.prepare(
      "INSERT INTO lock_generations(scope, generation) VALUES (?, 1) ON CONFLICT(scope) DO UPDATE SET generation = generation + 1 RETURNING generation",
    );
    const coord: CoordinationSlot = {
      readGeneration: (scope) => Number((readStmt.get(scope) as { generation?: number } | undefined)?.generation ?? 0),
      bumpGeneration: (scope) => Number((bumpStmt.get(scope) as { generation?: number } | undefined)?.generation ?? 1),
    };
    const value = await body(coord);
    db.exec("COMMIT;");
    inTxn = false;
    return { busy: false, value };
  } catch (error) {
    if (inTxn) try { db.exec("ROLLBACK;"); } catch { /* ignore */ }
    throw error;
  } finally { db.close(); }
}

async function mayCompletePublication(
  targetPath: string,
  handle: FileHandle,
  claimScope?: string,
): Promise<{ ok: true; lockGeneration: number; claimGeneration: number } | { ok: false }> {
  const result = await withCoordinationSlot(targetPath, async (coord) => ({
    lockGeneration: coord ? coord.readGeneration("lock") : 0,
    claimGeneration: coord && claimScope ? coord.readGeneration(claimScope) : 0,
  }), false);
  if (result.busy) { await handle.truncate(0); return { ok: false }; }
  return { ok: true, ...result.value };
}

async function cleanupWithdrawnEmptyFile(targetPath: string, path: string, identity: CreatedFileIdentity | null): Promise<void> {
  if (!identity) return;
  await withCoordinationSlot(targetPath, async () => {
    try {
      const current = await stat(path);
      if (current.size === 0 && sameFileIdentity(identity, createdFileIdentity(current))) await rm(path, { force: true });
    } catch { /* already retired */ }
  }, false, MUTATION_LOCK_POLL_MS).catch(() => {});
}

export interface MutationLockOwner {
  pid: number;
  token: string;
}

interface CreatedFileIdentity {
  dev: number;
  ino: number;
  birthtimeMs: number;
  ctimeMs: number;
}

function sameFileIdentity(
  left: CreatedFileIdentity | null,
  right: CreatedFileIdentity | null,
): boolean {
  if (left === null || right === null) return false;
  const leftHasDeviceIdentity = left.dev !== 0 || left.ino !== 0;
  const rightHasDeviceIdentity = right.dev !== 0 || right.ino !== 0;
  if (leftHasDeviceIdentity !== rightHasDeviceIdentity) return false;
  if (!leftHasDeviceIdentity) {
    // Some Windows providers expose zero device/inode values. Prefer a birth
    // marker, then creation time; never mix them or accept all-zero pairs.
    if (left.birthtimeMs !== 0 || right.birthtimeMs !== 0) {
      return left.birthtimeMs !== 0 && right.birthtimeMs !== 0 &&
        left.birthtimeMs === right.birthtimeMs;
    }
    return left.ctimeMs !== 0 && right.ctimeMs !== 0 && left.ctimeMs === right.ctimeMs;
  }
  if (left.dev !== right.dev || left.ino !== right.ino) return false;
  // When both sides expose a creation marker, use it to guard against rapid
  // inode reuse.  If only one side exposes it, fail closed.
  if (left.birthtimeMs !== 0 || right.birthtimeMs !== 0) {
    return left.birthtimeMs !== 0 && right.birthtimeMs !== 0 &&
      left.birthtimeMs === right.birthtimeMs;
  }
  return true;
}

async function readFileIdentity(path: string): Promise<CreatedFileIdentity | null> {
  try {
    return createdFileIdentity(await stat(path));
  } catch {
    return null;
  }
}

async function publishedMutationLockMatches(
  lockPath: string,
  identity: CreatedFileIdentity,
  ownerPid: number,
  token: string,
): Promise<boolean> {
  if (!sameFileIdentity(identity, await readFileIdentity(lockPath))) return false;
  const owner = await readMutationLockOwner(lockPath);
  if (owner?.pid !== ownerPid || owner.token !== token) return false;
  return sameFileIdentity(identity, await readFileIdentity(lockPath));
}

function processIsAlive(pid: number): boolean {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

async function readMutationLockOwner(path: string): Promise<MutationLockOwner | null> {
  try {
    const payload: unknown = JSON.parse(MUTATION_OWNER_UTF8.decode(await readFile(path)));
    if (
      typeof payload === "object" &&
      payload !== null &&
      !Array.isArray(payload) &&
      typeof (payload as Record<string, unknown>).pid === "number" &&
      Number.isSafeInteger((payload as Record<string, unknown>).pid) &&
      ((payload as Record<string, unknown>).pid as number) > 0 &&
      typeof (payload as Record<string, unknown>).token === "string" &&
      validMutationLockToken((payload as Record<string, unknown>).token)
    ) {
      return {
        pid: (payload as Record<string, unknown>).pid as number,
        token: (payload as Record<string, unknown>).token as string,
      };
    }
  } catch {
    // A partially written or concurrently released lock is retried below.
  }
  return null;
}

function validMutationLockToken(value: unknown): value is string {
  return typeof value === "string" &&
    value.length > 0 &&
    value.length <= MUTATION_LOCK_TOKEN_MAX_LENGTH &&
    value.trim().length > 0;
}

function createdFileIdentity(stats: {
  dev: number;
  ino: number;
  birthtimeMs: number;
  ctimeMs: number;
}): CreatedFileIdentity {
  return {
    dev: stats.dev,
    ino: stats.ino,
    birthtimeMs: stats.birthtimeMs,
    ctimeMs: stats.ctimeMs,
  };
}

async function removeCreatedFile(
  path: string,
  identity: CreatedFileIdentity | null,
): Promise<void> {
  if (!identity) return;
  try {
    const current = await stat(path);
    if (sameFileIdentity(identity, createdFileIdentity(current))) {
      await rm(path, { force: true });
    }
  } catch {
    // The path was already retired or replaced; never remove an unknown file.
  }
}

function mutationLockClaimPath(targetPath: string, token: string): string {
  const lockPath = `${targetPath}.ts-effect.lock`;
  const tokenDigest = createHash("sha256").update(token, "utf8").digest("hex");
  return `${lockPath}.claim.${tokenDigest}`;
}

function mutationLockAbandonmentPath(lockPath: string, token: string): string {
  return `${lockPath}.abandoned.${createHash("sha256").update(token, "utf8").digest("hex")}`;
}

export async function mutationLockOwner(
  targetPath: string,
): Promise<MutationLockOwner | null> {
  return readMutationLockOwner(`${targetPath}.ts-effect.lock`);
}

export interface FileMutationLockClaim {
  targetPath: string;
  claimPath: string;
  token: string;
  /** Identity of the claim inode created by this caller. */
  identity: CreatedFileIdentity;
  lockGeneration: number;
  claimGeneration: number;
}

export async function mutationLockClaimIsCurrent(
  targetPath: string,
  claim: FileMutationLockClaim,
  coord?: CoordinationSlot | null,
): Promise<boolean> {
  if (claim.targetPath !== targetPath || claim.claimPath !== mutationLockClaimPath(targetPath, claim.token)) return false;
  if (!(await publishedMutationLockMatches(claim.claimPath, claim.identity, process.pid, claim.token))) return false;
  const scope = claimGenerationScope(claim.token);
  const matchesGen = (slot: CoordinationSlot | null) => slot === null
    ? claim.lockGeneration === 0 && claim.claimGeneration === 0
    : slot.readGeneration("lock") === claim.lockGeneration && slot.readGeneration(scope) === claim.claimGeneration;
  if (coord !== undefined) return matchesGen(coord);
  const checked = await withCoordinationSlot(targetPath, async (slot) => matchesGen(slot), false, 100);
  return !checked.busy && checked.value;
}

async function removeDeadMutationLockClaim(targetPath: string, path: string, token: string): Promise<boolean> {
  const scope = claimGenerationScope(token);
  const result = await withCoordinationSlot(targetPath, async (coord) => {
    const identity = await readFileIdentity(path);
    if (!identity) return false;
    const owner = await readMutationLockOwner(path);
    if (owner && processIsAlive(owner.pid)) return false;
    if (!owner) {
      try { if (Date.now() - (await stat(path)).mtimeMs < INVALID_LOCK_STALE_MS) return false; }
      catch { return false; }
    }
    if (!sameFileIdentity(identity, await readFileIdentity(path))) return false;
    coord?.bumpGeneration(scope);
    try { await rm(path, { force: true }); return true; } catch { return false; }
  }, true);
  return !result.busy && result.value;
}

export async function claimFileMutationLock(
  targetPath: string,
  token: string,
): Promise<FileMutationLockClaim | null> {
  if (!validMutationLockToken(token)) return null;
  const claimPath = mutationLockClaimPath(targetPath, token);
  const scope = claimGenerationScope(token);
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const handle = await open(claimPath, "wx", 0o600);
      let identity: CreatedFileIdentity | null = null;
      let publication: { ok: true; lockGeneration: number; claimGeneration: number } | { ok: false } = { ok: false };
      try {
        try {
          identity = createdFileIdentity(await handle.stat());
          await handle.writeFile(JSON.stringify({ pid: process.pid, token }), "utf8");
          publication = await mayCompletePublication(targetPath, handle, scope);
        } finally { await handle.close(); }
      } catch (error) { await removeCreatedFile(claimPath, identity); throw error; }
      if (!publication.ok) { await cleanupWithdrawnEmptyFile(targetPath, claimPath, identity); return null; }
      if (!identity) throw new Error("mutation lock claim identity was not captured");
      if (!(await publishedMutationLockMatches(claimPath, identity, process.pid, token))) return null;
      return { targetPath, claimPath, token, identity, lockGeneration: publication.lockGeneration, claimGeneration: publication.claimGeneration };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      if (!(await removeDeadMutationLockClaim(targetPath, claimPath, token))) return null;
    }
  }
  return null;
}

export async function releaseFileMutationLockClaim(claim: FileMutationLockClaim): Promise<void> {
  const scope = claimGenerationScope(claim.token);
  const result = await withCoordinationSlot(claim.targetPath, async (coord) => {
    if (sameFileIdentity(claim.identity, await readFileIdentity(claim.claimPath))) {
      coord?.bumpGeneration(scope);
      await rm(claim.claimPath, { force: true });
    }
  }, false, 100).catch(() => ({ busy: true as const }));
  if (result.busy) await removeCreatedFile(claim.claimPath, claim.identity);
}

async function reclaimStaleMutationLock(path: string): Promise<boolean> {
  const identity = await readFileIdentity(path);
  if (!identity) return false;
  const owner = await readMutationLockOwner(path);
  const abandonment = owner ? mutationLockAbandonmentPath(path, owner.token) : null;
  const abandoned = abandonment !== null && await stat(abandonment).then(
    (entry) => entry.isFile(), () => false,
  );
  if (owner && !abandoned && processIsAlive(owner.pid)) return false;
  if (!owner) {
    try {
      if (Date.now() - (await stat(path)).mtimeMs < INVALID_LOCK_STALE_MS) return false;
    } catch {
      return false;
    }
  }
  const targetPath = path.slice(0, -".ts-effect.lock".length);
  const claim = await claimFileMutationLock(
    targetPath,
    owner?.token ?? INVALID_LOCK_CLAIM_TOKEN,
  );
  if (!claim) return false;
  const stalePath = `${path}.stale.${randomUUID()}`;
  try {
    const retired = await withCoordinationSlot(targetPath, async (coord) => {
      const current = await readMutationLockOwner(path);
      if (owner && (!current || current.token !== owner.token)) return false;
      if (current && !abandoned && processIsAlive(current.pid)) return false;
      if (!current) {
        try { if (Date.now() - (await stat(path)).mtimeMs < INVALID_LOCK_STALE_MS) return false; }
        catch { return false; }
      }
      if (!sameFileIdentity(identity, await readFileIdentity(path)) ||
          !(await mutationLockClaimIsCurrent(targetPath, claim, coord))) return false;
      coord?.bumpGeneration("lock");
      await rename(path, stalePath);
      return true;
    }, true);
    if (retired.busy || !retired.value) return false;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    return false;
  } finally {
    try { await releaseFileMutationLockClaim(claim); } catch { /* best effort */ }
  }
  await rm(stalePath, { force: true });
  if (abandoned && abandonment) await rm(abandonment, { force: true }).catch(() => {});
  return true;
}

export interface FileMutationLock {
  targetPath: string;
  lockPath: string;
  token: string;
}

export async function acquireFileMutationLock(
  targetPath: string,
  ownerPid = process.pid,
  timeoutMs = MUTATION_LOCK_TIMEOUT_MS,
): Promise<FileMutationLock> {
  if (!Number.isSafeInteger(ownerPid) || ownerPid <= 0) {
    throw new TypeError("mutation lock owner PID must be a positive safe integer");
  }
  if (!Number.isFinite(timeoutMs) || timeoutMs < 0) {
    throw new TypeError("mutation lock timeout must be a non-negative number");
  }
  await mkdir(dirname(targetPath), { recursive: true, mode: 0o700 });
  const lockPath = `${targetPath}.ts-effect.lock`;
  const token = randomUUID();
  // File ages use wall time. The caller's wait budget must survive clock adjustments.
  const deadline = performance.now() + timeoutMs;
  let retriedAfterReclaim = false;
  let contended = false;
  while (true) {
    let opened = false;
    try {
      const handle = await open(lockPath, "wx", 0o600);
      opened = true;
      let identity: CreatedFileIdentity | null = null;
      let published = false;
      try {
        try {
          identity = createdFileIdentity(await handle.stat());
          await handle.writeFile(
            JSON.stringify({
              pid: ownerPid,
              token,
            }),
            "utf8",
          );
          published = (await mayCompletePublication(targetPath, handle)).ok;
          // The lock coordinates live processes only. Persisting it across a
          // system crash adds latency and can only leave stale coordination
          // state; close still publishes the owner bytes before work begins.
        } finally {
          await handle.close();
        }
      } catch (error) {
        await removeCreatedFile(lockPath, identity);
        throw error;
      }
      if (!published) {
        await cleanupWithdrawnEmptyFile(targetPath, lockPath, identity);
        if (performance.now() >= deadline) throw new EffectRuntimeLockTimeoutError();
        await sleepUntil(deadline);
        continue;
      }
      if (!identity) throw new Error("mutation lock identity was not captured");
      if (!(await publishedMutationLockMatches(lockPath, identity, ownerPid, token))) {
        await removeCreatedFile(lockPath, identity);
        if (performance.now() >= deadline) throw new EffectRuntimeLockTimeoutError();
        continue;
      }
      return { targetPath, lockPath, token };
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      // Windows may deny exclusive creation while a contended lock is pending
      // deletion. Retry only the unopened pathname within the original budget;
      // initial permission errors and failures after creation remain fatal.
      if (!opened && contended && process.platform === "win32" && code === "EPERM") {
        if (performance.now() >= deadline) throw error;
      } else {
        if (code !== "EEXIST") throw error;
        if (!opened) contended = true;
        const reclaimed = await reclaimStaleMutationLock(lockPath);
        // Removing a dead owner is progress, not waiting for a live owner. Allow
        // one immediate acquisition even for a zero-wait caller. Bound the retry
        // so repeated replacement cannot extend that caller's lock budget.
        if (reclaimed && !retriedAfterReclaim) {
          retriedAfterReclaim = true;
          continue;
        }
        if (performance.now() >= deadline) throw new EffectRuntimeLockTimeoutError();
      }
      await sleepUntil(deadline);
    }
  }
}

export async function releaseFileMutationLock(
  targetPath: string,
  token: string,
  existingClaim: FileMutationLockClaim | null = null,
  suppressErrors = false,
): Promise<boolean> {
  let claim: FileMutationLockClaim | null = existingClaim;
  try {
    const lockPath = `${targetPath}.ts-effect.lock`;
    if (!validMutationLockToken(token)) return false;
    if (existingClaim && existingClaim.targetPath !== targetPath) return false;
    const lockIdentity = await readFileIdentity(lockPath);
    if (!lockIdentity) return false;
    const owner = await readMutationLockOwner(lockPath);
    if (owner?.token !== token) return false;
    claim = existingClaim ?? await claimFileMutationLock(targetPath, token);
    if (!claim || claim.token !== token) return false;
    const activeClaim = claim;
    const retiredPath = `${lockPath}.released.${randomUUID()}`;
    const released = await withCoordinationSlot(targetPath, async (coord) => {
      const current = await readMutationLockOwner(lockPath);
      if (current?.token !== token || !sameFileIdentity(lockIdentity, await readFileIdentity(lockPath)) ||
          !(await mutationLockClaimIsCurrent(targetPath, activeClaim, coord))) return false;
      coord?.bumpGeneration("lock");
      try { await rename(lockPath, retiredPath); }
      catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") return false; throw error; }
      return true;
    }, false, 100);
    if (released.busy || !released.value) return false;
    await rm(retiredPath, { force: true });
    return true;
  } catch (error) {
    if (suppressErrors) return false;
    throw error;
  } finally {
    if (claim) {
      try {
        await releaseFileMutationLockClaim(claim);
      } catch {
        // Claim cleanup is best effort.  In particular, never replace the
        // original lock/operation error with a cleanup failure.
      }
    }
  }
}

export async function withFileMutationLock<T>(
  targetPath: string,
  operation: () => Promise<T>,
  timeoutMs = MUTATION_LOCK_TIMEOUT_MS,
): Promise<T> {
  const lock = await acquireFileMutationLock(targetPath, process.pid, timeoutMs);
  try {
    return await operation();
  } finally {
    // The operation's durable result (or its original error) is authoritative;
    // best-effort lock cleanup must never replace it with a secondary failure.
    await releaseFileMutationLock(lock.targetPath, lock.token, null, true);
  }
}

async function atomicWriteTextFile(
  path: string,
  content: string,
  prepareTemporary?: (temporary: string) => void,
  beforePublish?: () => Promise<void>,
): Promise<void> {
  const directory = dirname(path);
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const temporary = `${path}.${process.pid}.${randomUUID()}.tmp`;
  const handle = await open(temporary, "wx", 0o600);
  try {
    try {
      prepareTemporary?.(temporary);
      await handle.writeFile(content, "utf8");
      await handle.sync();
    } finally {
      await handle.close();
    }
    await beforePublish?.();
    await rename(temporary, path);
    await syncDirectoryForDurableWrite(directory);
  } finally {
    await rm(temporary, { force: true });
  }
}

export async function atomicWriteText(
  path: string,
  content: string,
): Promise<void> {
  await atomicWriteTextFile(path, content);
}

/** Publish a complete staged directory without replacing an existing target.
 * Callers own source validation, staging cleanup and content durability.
 */
export async function publishNewDirectory(staging: string, destination: string): Promise<void> {
  if (process.platform === "win32") await rename(staging, destination);
  else {
    // POSIX rename can replace an empty directory; reserve the name first.
    await mkdir(destination, {mode: 0o700});
    try {await rename(staging, destination);}
    catch (error) {await rmdir(destination); throw error;}
  }
}

export async function atomicWriteJson(
  path: string,
  payload: JsonObject,
  prepareTemporary?: (temporary: string) => void,
  beforePublish?: () => Promise<void>,
): Promise<void> {
  await atomicWriteTextFile(
    path,
    `${JSON.stringify(payload, null, 2)}\n`,
    prepareTemporary,
    beforePublish,
  );
}

const JSONL_APPEND_NOT_EXCLUSIVE = "jsonl_append_not_exclusive";

function jsonlAppendNotExclusive(message: string): EffectRuntimeRequestError {
  return new EffectRuntimeRequestError(message, JSONL_APPEND_NOT_EXCLUSIVE);
}

function nodeErrorCode(error: unknown): string | undefined {
  return error instanceof Error && "code" in error && typeof error.code === "string"
    ? error.code
    : undefined;
}

function exclusiveRegularFile(stats: { isFile(): boolean; nlink: number }): boolean {
  // lstat().isFile() is true for a hard link. nlink === 1 is the exclusive entry.
  return stats.isFile() && stats.nlink === 1;
}

interface AppendFileIdentity {
  dev: number;
  ino: number;
  isFile(): boolean;
  isSymbolicLink(): boolean;
  nlink: number;
  size: number;
}

function exclusiveAppendFlags(create: boolean): number {
  const nofollow = constants.O_NOFOLLOW ?? 0;
  const flags = constants.O_RDWR | constants.O_APPEND | nofollow;
  return create ? flags | constants.O_CREAT | constants.O_EXCL : flags;
}

function planExistingAppend(stats: AppendFileIdentity | null): { dev: number; ino: number } | null {
  if (stats === null) return null;
  if (stats.isSymbolicLink()) {
    throw jsonlAppendNotExclusive("JSONL append target must not be a symbolic link");
  }
  if (!exclusiveRegularFile(stats)) {
    throw jsonlAppendNotExclusive(
      stats.isFile()
        ? "JSONL append target must not be a hard link"
        : "JSONL append target must be an exclusive regular file",
    );
  }
  return { dev: stats.dev, ino: stats.ino };
}

function assertOpenedExclusive(
  opened: AppendFileIdentity,
  expected: { dev: number; ino: number } | null,
): void {
  if (!exclusiveRegularFile(opened)) {
    throw jsonlAppendNotExclusive(
      opened.isFile()
        ? "JSONL append target must not be a hard link"
        : "JSONL append target must be an exclusive regular file",
    );
  }
  if (
    expected !== null &&
    (expected.dev !== 0 || expected.ino !== 0) &&
    (opened.dev !== 0 || opened.ino !== 0) &&
    (opened.dev !== expected.dev || opened.ino !== expected.ino)
  ) {
    throw jsonlAppendNotExclusive("JSONL append target changed before it was opened");
  }
}

function mapAppendOpenError(error: unknown): never {
  if (nodeErrorCode(error) === "ELOOP") {
    throw jsonlAppendNotExclusive("JSONL append target must not be a symbolic link");
  }
  throw error;
}

async function lstatOrAbsent(path: string): Promise<AppendFileIdentity | null> {
  try {
    return await lstat(path);
  } catch (error) {
    if (nodeErrorCode(error) === "ENOENT") return null;
    throw error;
  }
}

function lstatOrAbsentSync(path: string): AppendFileIdentity | null {
  try {
    return lstatSync(path);
  } catch (error) {
    if (nodeErrorCode(error) === "ENOENT") return null;
    throw error;
  }
}

async function openExclusiveAppend(path: string, allowCreateRace: boolean): Promise<FileHandle> {
  const plan = planExistingAppend(await lstatOrAbsent(path));
  if (plan === null) {
    let handle: FileHandle;
    try {
      handle = await open(path, exclusiveAppendFlags(true), 0o600);
    } catch (error) {
      if (allowCreateRace && nodeErrorCode(error) === "EEXIST") return openExclusiveAppend(path, false);
      mapAppendOpenError(error);
    }
    try {
      assertOpenedExclusive(await handle.stat(), null);
      return handle;
    } catch (error) {
      await handle.close();
      throw error;
    }
  }
  let handle: FileHandle;
  try {
    handle = await open(path, exclusiveAppendFlags(false), 0o600);
  } catch (error) {
    if (allowCreateRace && nodeErrorCode(error) === "ENOENT") return openExclusiveAppend(path, false);
    mapAppendOpenError(error);
  }
  try {
    assertOpenedExclusive(await handle.stat(), plan);
    return handle;
  } catch (error) {
    await handle.close();
    throw error;
  }
}

function openExclusiveAppendSync(path: string, allowCreateRace: boolean): number {
  const plan = planExistingAppend(lstatOrAbsentSync(path));
  if (plan === null) {
    let fd: number;
    try {
      fd = openSync(path, exclusiveAppendFlags(true), 0o600);
    } catch (error) {
      if (allowCreateRace && nodeErrorCode(error) === "EEXIST") return openExclusiveAppendSync(path, false);
      mapAppendOpenError(error);
    }
    try {
      assertOpenedExclusive(fstatSync(fd), null);
      return fd;
    } catch (error) {
      closeSync(fd);
      throw error;
    }
  }
  let fd: number;
  try {
    fd = openSync(path, exclusiveAppendFlags(false), 0o600);
  } catch (error) {
    if (allowCreateRace && nodeErrorCode(error) === "ENOENT") return openExclusiveAppendSync(path, false);
    mapAppendOpenError(error);
  }
  try {
    assertOpenedExclusive(fstatSync(fd), plan);
    return fd;
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}

export async function appendJsonLine(
  path: string,
  payload: JsonObject,
): Promise<void> {
  await mkdir(dirname(path), { recursive: true, mode: 0o700 });
  const handle = await openExclusiveAppend(path, true);
  try {
    const opened = await handle.stat();
    assertOpenedExclusive(opened, null);
    if (opened.size > 0) {
      const finalByte = new Uint8Array(1);
      await handle.read(finalByte, 0, 1, opened.size - 1);
      if (finalByte[0] !== 0x0a) await handle.writeFile("\n", "utf8");
    }
    await handle.writeFile(`${JSON.stringify(payload)}\n`, "utf8");
    await handle.sync();
  } finally {
    await handle.close();
  }
}

export function appendJsonLineSync(
  path: string,
  payload: JsonObject,
): void {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  const fd = openExclusiveAppendSync(path, true);
  try {
    const opened = fstatSync(fd);
    assertOpenedExclusive(opened, null);
    if (opened.size > 0) {
      const finalByte = Buffer.alloc(1);
      readSync(fd, finalByte, 0, 1, opened.size - 1);
      if (finalByte[0] !== 0x0a) writeFileSync(fd, "\n", "utf8");
    }
    writeFileSync(fd, `${JSON.stringify(payload)}\n`, "utf8");
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
}

export async function syncDirectoryForDurableWrite(directory: string): Promise<void> {
  if (process.platform === "win32") return;
  const handle = await open(directory, "r");
  try {
    await handle.sync();
  } finally {
    await handle.close();
  }
}

/**
 * Write JSON so that a crash cannot leave a torn or unlinked file behind:
 * temp file in the same directory, fsync, atomic rename, directory fsync.
 */
export async function durableWriteJson(
  path: string,
  payload: JsonObject,
): Promise<void> {
  const directory = dirname(path);
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const temporary = `${path}.${process.pid}.${randomUUID()}.tmp`;
  const handle = await open(temporary, "wx", 0o600);
  try {
    try {
      await handle.writeFile(`${JSON.stringify(payload, null, 1)}\n`, "utf8");
      await handle.sync();
    } finally {
      await handle.close();
    }
    await rename(temporary, path);
    await syncDirectoryForDurableWrite(directory);
  } finally {
    await rm(temporary, { force: true });
  }
}
