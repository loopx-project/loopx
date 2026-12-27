import { createHash, randomUUID } from "node:crypto";
import {
  type Stats,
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
import { type FileHandle, lstat, mkdir, open, rename, rm, rmdir } from "node:fs/promises";
import { dirname } from "node:path";

import type { JsonObject } from "./effect_program.ts";
import { EffectRuntimeLockTimeoutError, EffectRuntimeRequestError } from "./effect_runtime_errors.ts";

const MUTATION_LOCK_TIMEOUT_MS = 5_000;
const MUTATION_LOCK_POLL_MS = 25;
const INVALID_LOCK_STALE_MS = 10_000;
export const MUTATION_LOCK_TOKEN_MAX_LENGTH = 256;
export const MAX_MUTATION_LOCK_OWNER_BYTES = 4096;
const INVALID_LOCK_CLAIM_TOKEN = "__invalid_lock_reclaim__";
const MUTATION_LOCK_PATH_UNSAFE = "mutation_lock_path_unsafe";
const MUTATION_OWNER_UTF8 = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true});

function mutationLockPathUnsafe(message: string): EffectRuntimeRequestError {
  return new EffectRuntimeRequestError(message, MUTATION_LOCK_PATH_UNSAFE);
}

async function inspectExclusiveMutationFile(
  path: string,
  failOnUnsafe: boolean,
): Promise<Stats | null> {
  let entry: Stats;
  try {
    entry = await lstat(path);
  } catch (error) {
    if (nodeErrorCode(error) === "ENOENT") return null;
    if (failOnUnsafe) throw error;
    return null;
  }
  if (entry.isSymbolicLink()) {
    if (failOnUnsafe) {
      throw mutationLockPathUnsafe("Mutation lock path must not be a symbolic link");
    }
    return null;
  }
  if (!exclusiveRegularFile(entry)) {
    if (failOnUnsafe) {
      throw mutationLockPathUnsafe(
        entry.isFile()
          ? "Mutation lock path must not be a hard link"
          : "Mutation lock path must be an exclusive regular file",
      );
    }
    return null;
  }
  return entry;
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
    // Some Windows providers expose zero device/inode values.  A non-zero
    // creation marker is still useful; two all-zero identities are not.
    const leftMarker = left.birthtimeMs || left.ctimeMs;
    const rightMarker = right.birthtimeMs || right.ctimeMs;
    return leftMarker !== 0 && rightMarker !== 0 && leftMarker === rightMarker;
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
  const entry = await inspectExclusiveMutationFile(path, false);
  return entry === null ? null : createdFileIdentity(entry);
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
  const expected = await inspectExclusiveMutationFile(path, false);
  if (expected === null || expected.size > MAX_MUTATION_LOCK_OWNER_BYTES) return null;
  let handle: FileHandle;
  try {
    handle = await open(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
  } catch {
    return null;
  }
  try {
    const opened = await handle.stat();
    if (!exclusiveRegularFile(opened) || opened.size > MAX_MUTATION_LOCK_OWNER_BYTES) {
      return null;
    }
    if (!sameFileIdentity(createdFileIdentity(expected), createdFileIdentity(opened))) {
      return null;
    }
    const buffer = Buffer.allocUnsafe(MAX_MUTATION_LOCK_OWNER_BYTES + 1);
    let total = 0;
    while (total < buffer.length) {
      const { bytesRead } = await handle.read(buffer, total, buffer.length - total, total);
      if (bytesRead === 0) break;
      total += bytesRead;
    }
    if (total > MAX_MUTATION_LOCK_OWNER_BYTES) return null;
    const payload: unknown = JSON.parse(MUTATION_OWNER_UTF8.decode(buffer.subarray(0, total)));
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
  } finally {
    await handle.close().catch(() => {});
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
    const current = await inspectExclusiveMutationFile(path, false);
    if (current !== null && sameFileIdentity(identity, createdFileIdentity(current))) {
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
  claimPath: string;
  token: string;
  /** Identity of the claim inode created by this caller. */
  identity: CreatedFileIdentity;
}

async function removeDeadMutationLockClaim(path: string): Promise<boolean> {
  const entry = await inspectExclusiveMutationFile(path, true);
  if (!entry) return true;
  const identity = createdFileIdentity(entry);
  const owner = await readMutationLockOwner(path);
  if (owner && processIsAlive(owner.pid)) return false;
  if (!owner) {
    if (Date.now() - entry.mtimeMs < INVALID_LOCK_STALE_MS) {
      return false;
    }
  }
  // Re-read the identity after the owner/staleness check.  A later claim may
  // have reused the same pathname while we were inspecting the old one.
  if (!sameFileIdentity(identity, await readFileIdentity(path))) return false;
  try {
    await rm(path, { force: true });
    return true;
  } catch {
    return false;
  }
}

export async function claimFileMutationLock(
  targetPath: string,
  token: string,
): Promise<FileMutationLockClaim | null> {
  if (!validMutationLockToken(token)) return null;
  const claimPath = mutationLockClaimPath(targetPath, token);
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const handle = await open(claimPath, "wx", 0o600);
      let identity: CreatedFileIdentity | null = null;
      try {
        try {
          identity = createdFileIdentity(await handle.stat());
          await handle.writeFile(
            JSON.stringify({ pid: process.pid, token }),
            "utf8",
          );
          await handle.sync();
        } finally {
          await handle.close();
        }
      } catch (error) {
        await removeCreatedFile(claimPath, identity);
        throw error;
      }
      if (!identity) {
        // The claim was opened and published, so a missing identity indicates
        // an impossible internal state.  Fail closed rather than returning a
        // claim that cannot be cleaned up safely.
        throw new Error("mutation lock claim identity was not captured");
      }
      return { claimPath, token, identity };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      if (!(await removeDeadMutationLockClaim(claimPath))) return null;
    }
  }
  return null;
}

export async function releaseFileMutationLockClaim(
  claim: FileMutationLockClaim,
): Promise<void> {
  const owner = await readMutationLockOwner(claim.claimPath);
  if (owner?.pid === process.pid && owner.token === claim.token) {
    // Even the apparently normal owner match is followed by an inode check;
    // the pathname can be replaced between the JSON read and unlink.
    await removeCreatedFile(claim.claimPath, claim.identity);
    return;
  }
  // The claim may have been partially published, replaced, or corrupted while
  // the lock owner changed.  Remove only the inode this caller created; never
  // unlink a later claim that reused the same path.
  await removeCreatedFile(claim.claimPath, claim.identity);
}

async function reclaimStaleMutationLock(path: string): Promise<boolean> {
  const entry = await inspectExclusiveMutationFile(path, true);
  if (!entry) return false;
  const identity = createdFileIdentity(entry);
  const owner = await readMutationLockOwner(path);
  const abandonment = owner ? mutationLockAbandonmentPath(path, owner.token) : null;
  const abandonmentEntry = abandonment !== null
    ? await inspectExclusiveMutationFile(abandonment, false)
    : null;
  const abandonmentIdentity = abandonmentEntry !== null
    ? createdFileIdentity(abandonmentEntry)
    : null;
  const abandoned = abandonmentIdentity !== null;
  if (owner && !abandoned && processIsAlive(owner.pid)) return false;
  if (!owner) {
    if (Date.now() - entry.mtimeMs < INVALID_LOCK_STALE_MS) return false;
  }
  const targetPath = path.slice(0, -".ts-effect.lock".length);
  const claim = await claimFileMutationLock(
    targetPath,
    owner?.token ?? INVALID_LOCK_CLAIM_TOKEN,
  );
  if (!claim) return false;
  const stalePath = `${path}.stale.${randomUUID()}`;
  try {
    const currentEntry = await inspectExclusiveMutationFile(path, true);
    if (!currentEntry) return false;
    const current = await readMutationLockOwner(path);
    if (owner && (!current || current.token !== owner.token)) return false;
    if (current && !abandoned && processIsAlive(current.pid)) return false;
    if (!current) {
      if (Date.now() - currentEntry.mtimeMs < INVALID_LOCK_STALE_MS) {
        return false;
      }
    }
    // The lock pathname is not a compare-and-swap primitive.  Holding the
    // token claim serializes compliant writers; the identity check additionally
    // prevents a replacement inode from being retired after a stale read.
    if (!sameFileIdentity(identity, createdFileIdentity(currentEntry))) return false;
    await rename(path, stalePath);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    return false;
  } finally {
    if (claim) {
      try {
        await releaseFileMutationLockClaim(claim);
      } catch {
        // Claim cleanup is best effort; token and PID keep it reclaimable.
      }
    }
  }
  await rm(stalePath, { force: true });
  if (abandoned && abandonment && abandonmentIdentity) {
    await removeCreatedFile(abandonment, abandonmentIdentity);
  }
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
  const deadline = Date.now() + timeoutMs;
  let retriedAfterReclaim = false;
  let contended = false;
  while (true) {
    let opened = false;
    try {
      const handle = await open(lockPath, "wx", 0o600);
      opened = true;
      let identity: CreatedFileIdentity | null = null;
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
      if (!identity) {
        throw new Error("mutation lock identity was not captured");
      }
      if (
        !(await publishedMutationLockMatches(
          lockPath,
          identity,
          ownerPid,
          token,
        ))
      ) {
        await removeCreatedFile(lockPath, identity);
        if (Date.now() >= deadline) {
          throw new EffectRuntimeLockTimeoutError();
        }
        continue;
      }
      return { targetPath, lockPath, token };
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      // Windows may deny exclusive creation while a contended lock is pending
      // deletion. Retry only the unopened pathname within the original budget;
      // initial permission errors and failures after creation remain fatal.
      if (!opened && contended && process.platform === "win32" && code === "EPERM") {
        if (Date.now() >= deadline) throw error;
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
        if (Date.now() >= deadline) {
          throw new EffectRuntimeLockTimeoutError();
        }
      }
      await new Promise((resolve) =>
        setTimeout(
          resolve,
          Math.min(MUTATION_LOCK_POLL_MS, Math.max(0, deadline - Date.now())),
        )
      );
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
    const lockIdentity = await readFileIdentity(lockPath);
    if (!lockIdentity) return false;
    const owner = await readMutationLockOwner(lockPath);
    if (owner?.token !== token) return false;
    claim = existingClaim ?? await claimFileMutationLock(targetPath, token);
    if (!claim || claim.token !== token) return false;
    const retiredPath = `${lockPath}.released.${randomUUID()}`;
    try {
      const current = await readMutationLockOwner(lockPath);
      if (current?.token !== token) return false;
      if (!sameFileIdentity(lockIdentity, await readFileIdentity(lockPath))) return false;
      try {
        await rename(lockPath, retiredPath);
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
        throw error;
      }
      await rm(retiredPath, { force: true });
      return true;
    } finally {
      await rm(retiredPath, { force: true });
    }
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
): Promise<void> {
  await atomicWriteTextFile(path, `${JSON.stringify(payload, null, 2)}\n`, prepareTemporary);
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

async function syncDirectoryForDurableWrite(directory: string): Promise<void> {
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
