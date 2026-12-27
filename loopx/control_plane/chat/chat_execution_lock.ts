import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { constants, readFileSync, realpathSync } from "node:fs";
import { lstat, open, readFile } from "node:fs/promises";
import { hostname } from "node:os";
import { dirname, join, resolve } from "node:path";
import type { JsonObject } from "../effect_program.ts";
import {
  acquireFileMutationLock,
  releaseFileMutationLock,
  type FileMutationLock,
} from "../effect_runtime_io.ts";
import {
  assertContainedNonSymlink,
  dirOpaqueId,
  isRecord,
  nodeErrCode,
  sessionDir,
  utcNowIso,
  type ChatStorePaths,
} from "./chat_store_io.ts";

export const LOCK_HOLDER_SCHEMA_VERSION = "file_lock_holder_v0";

const SAFE_LABEL_RE = /[^A-Za-z0-9._:@-]+/g;
const HOLDER_RECORD_FIELDS = new Set([
  "schema_version",
  "lock_id",
  "policy",
  "host",
  "machine_id",
  "pid",
  "agent_id",
  "operation",
  "acquired_at",
  "released_at",
]);

export type ExecutionLockLivenessState =
  | "live"
  | "released"
  | "dead"
  | "foreign_host"
  | "unreadable"
  | "absent";

export interface ExecutionLockLiveness {
  readonly state: ExecutionLockLivenessState;
  readonly record: JsonObject;
}

export interface ExecutionLockHandle {
  readonly lockPath: string;
  readonly holderPath: string;
  release(): Promise<void>;
}

export class TsChatOarRuntimeError extends Error {
  readonly errorCode: string;
  readonly gate: JsonObject | null;

  constructor(message: string, errorCode: string, gate: JsonObject | null = null) {
    super(message);
    this.name = "TsChatOarRuntimeError";
    this.errorCode = errorCode;
    this.gate = gate;
  }
}

function safeLabel(value: unknown, fallback: string): string {
  const compact = String(value ?? "")
    .trim()
    .replace(SAFE_LABEL_RE, "_")
    .replace(/^[._-]+|[._-]+$/g, "");
  return compact.slice(0, 128) || fallback;
}

let cachedMachineId: string | null | undefined;

export function lockHolderHostLabel(): string {
  return safeLabel(hostname(), "unknown");
}

export function lockHolderMachineId(): string | null {
  if (cachedMachineId !== undefined) return cachedMachineId;
  let raw = "";
  if (process.platform === "darwin") {
    try {
      const stdout = execFileSync("ioreg", ["-rd1", "-c", "IOPlatformExpertDevice"], {
        encoding: "utf8",
        timeout: 2000,
        stdio: ["ignore", "pipe", "ignore"],
      });
      const match = /"IOPlatformUUID"\s*=\s*"([^"]+)"/.exec(stdout);
      if (match && match[1]) raw = match[1].trim();
    } catch {
      raw = "";
    }
  } else if (process.platform === "win32") {
    try {
      const stdout = execFileSync(
        "reg",
        ["query", "HKLM\\SOFTWARE\\Microsoft\\Cryptography", "/v", "MachineGuid"],
        { encoding: "utf8", timeout: 2000, stdio: ["ignore", "pipe", "ignore"] },
      );
      const match = /MachineGuid\s+REG_SZ\s+(\S+)/i.exec(stdout);
      if (match && match[1]) raw = match[1].trim();
    } catch {
      raw = "";
    }
  } else {
    for (const candidate of ["/etc/machine-id", "/var/lib/dbus/machine-id"]) {
      try {
        const text = readFileSync(candidate, "utf8").trim();
        if (text) {
          raw = text;
          break;
        }
      } catch {
        continue;
      }
    }
  }
  cachedMachineId = raw
    ? createHash("sha256")
        .update(`loopx-lock-machine-v1:${raw}`, "utf8")
        .digest("hex")
        .slice(0, 24)
    : null;
  return cachedMachineId;
}

export function lockHolderMatchesLocalMachine(record: JsonObject): boolean {
  const recordMid = record.machine_id;
  if (typeof recordMid === "string" && recordMid) {
    const localMid = lockHolderMachineId();
    return Boolean(localMid && recordMid === localMid);
  }
  return record.host === lockHolderHostLabel();
}

export function processIsAlive(pid: unknown): boolean {
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 0 || pid > 0xffffffff) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    const code = nodeErrCode(error);
    if (code === "EPERM") return true;
    return false;
  }
}

export function executionLockPath(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
): string {
  return join(
    sessionDir(paths, sessionId),
    "turns",
    `${dirOpaqueId(turnId, "turn_id")}.execution`,
  );
}

function executionHolderPath(targetPath: string): string {
  const baseLock = `${targetPath}.lock`;
  return process.platform === "win32" ? `${baseLock}.holder` : baseLock;
}

function resolveStrictFalse(targetPath: string): string {
  const full = resolve(targetPath);
  const missing: string[] = [];
  let cursor = full;
  while (true) {
    try {
      const real = realpathSync(cursor);
      return missing.length > 0 ? join(real, ...missing.reverse()) : real;
    } catch {
      const parent = dirname(cursor);
      if (parent === cursor) return full;
      missing.push(cursor.slice(parent.length + (parent.endsWith("/") || parent.endsWith("\\") ? 0 : 1)));
      cursor = parent;
    }
  }
}

export function computeLockId(targetPath: string): string {
  let address = resolveStrictFalse(targetPath);
  if (process.platform === "win32") {
    if (address.startsWith("\\\\?\\UNC\\")) {
      address = `\\\\${address.slice(8)}`;
    } else if (address.startsWith("\\\\?\\")) {
      address = address.slice(4);
    }
  }
  return createHash("sha256").update(address, "utf8").digest("hex").slice(0, 16);
}

async function writeHolderRecordInPlace(
  holderPath: string,
  record: JsonObject,
  paths?: ChatStorePaths,
): Promise<void> {
  if (paths) {
    await assertContainedNonSymlink(paths, holderPath);
  }
  const flags =
    constants.O_CREAT |
    constants.O_RDWR |
    (constants.O_NOFOLLOW ?? 0);
  const handle = await open(holderPath, flags, 0o600);
  try {
    const info = await handle.stat();
    if (!info.isFile()) {
      throw new TsChatOarRuntimeError(
        "Execution lock holder path must be a regular file",
        "lock_holder_invalid",
      );
    }
    const encoded = Buffer.from(`${JSON.stringify(record)}\n`, "utf8");
    await handle.truncate(0);
    let offset = 0;
    while (offset < encoded.length) {
      const { bytesWritten } = await handle.write(
        encoded,
        offset,
        encoded.length - offset,
        offset,
      );
      if (bytesWritten <= 0) {
        throw new Error("short write updating execution lock holder");
      }
      offset += bytesWritten;
    }
    await handle.sync();
  } finally {
    await handle.close();
  }
}

function filterHolderRecord(payload: unknown): JsonObject {
  if (!isRecord(payload)) return {};
  const filtered: JsonObject = {};
  for (const key of HOLDER_RECORD_FIELDS) {
    if (Object.hasOwn(payload, key)) {
      filtered[key] = payload[key];
    }
  }
  return filtered;
}

async function readHolderRecord(targetPath: string): Promise<{
  record: JsonObject;
  unreadable: boolean;
}> {
  const candidates =
    process.platform === "win32"
      ? [executionHolderPath(targetPath), `${targetPath}.lock.holder.json`]
      : [executionHolderPath(targetPath)];
  const records: JsonObject[] = [];
  let unreadable = false;
  for (const candidate of candidates) {
    let text: string;
    try {
      const info = await lstat(candidate);
      if (info.isSymbolicLink() || !info.isFile()) {
        unreadable = true;
        continue;
      }
      text = await readFile(candidate, "utf8");
    } catch (error) {
      if (nodeErrCode(error) === "ENOENT") continue;
      unreadable = true;
      continue;
    }
    try {
      const parsed = filterHolderRecord(JSON.parse(text));
      if (Object.keys(parsed).length > 0) {
        records.push(parsed);
      } else {
        unreadable = true;
      }
    } catch {
      unreadable = true;
    }
  }
  if (records.length === 0) return { record: {}, unreadable };
  records.sort((a, b) => String(a.acquired_at ?? "").localeCompare(String(b.acquired_at ?? "")));
  return { record: records[records.length - 1]!, unreadable };
}

/**
 * Classify the last holder of one ``.execution`` lock without mutating it.
 */
export async function inspectExecutionLockLiveness(
  targetPath: string,
): Promise<ExecutionLockLiveness> {
  const { record, unreadable } = await readHolderRecord(targetPath);
  if (Object.keys(record).length === 0) {
    return { state: unreadable ? "unreadable" : "absent", record: {} };
  }
  if (
    typeof record.pid !== "number" ||
    !Number.isInteger(record.pid) ||
    record.pid <= 0
  ) {
    return { state: "unreadable", record };
  }
  if (typeof record.released_at === "string" && record.released_at) {
    return { state: "released", record };
  }
  if (!lockHolderMatchesLocalMachine(record)) {
    return { state: "foreign_host", record };
  }
  return {
    state: processIsAlive(record.pid) ? "live" : "dead",
    record,
  };
}

/** Only the exact local Chat holder may be used as recovery evidence. */
export async function readChatExecutionOwner(path: string): Promise<ExecutionLockLiveness | null> {
  const observed = await inspectExecutionLockLiveness(path);
  const {state, record} = observed;
  if (state !== "dead" && state !== "live" &&
      !(state === "released" && lockHolderMatchesLocalMachine(record))) return null;
  return record.lock_id === computeLockId(path) && record.agent_id === "loopx-chat" &&
    record.operation === "execute_chat_turn" && record.policy === "single_flight" ? observed : null;
}

/**
 * Acquire a single-flight cross-runtime execution lock.
 *
 * Returns ``null`` when another live TS/Python holder owns the lock, or when
 * the holder record is unreadable or belongs to a foreign host. Writes the
 * holder JSON in-place (never ``rename()``) to preserve POSIX ``flock`` inodes.
 */
export async function tryAcquireExecutionLock(
  targetPath: string,
  options: {
    agentId?: string;
    operation?: string;
    preserveHolder?: boolean;
    paths?: ChatStorePaths;
  } = {},
): Promise<ExecutionLockHandle | null> {
  const holderPath = executionHolderPath(targetPath);
  if (options.paths) {
    try {
      await assertContainedNonSymlink(options.paths, holderPath);
    } catch {
      return null;
    }
  }
  let mutationLock: FileMutationLock;
  try {
    mutationLock = await acquireFileMutationLock(targetPath, process.pid, 0);
  } catch {
    return null;
  }
  const preserveHolder = options.preserveHolder === true;
  let released = false;
  let record: JsonObject | null = null;
  try {
    const existing = await inspectExecutionLockLiveness(targetPath);
    if (
      !preserveHolder &&
      (existing.state === "live" ||
        existing.state === "foreign_host" ||
        existing.state === "unreadable")
    ) {
      await releaseFileMutationLock(targetPath, mutationLock.token, null, true).catch(() => {});
      return null;
    }
    if (!preserveHolder) {
      const machineId = lockHolderMachineId();
      record = {
        schema_version: LOCK_HOLDER_SCHEMA_VERSION,
        lock_id: computeLockId(targetPath),
        policy: "single_flight",
        host: lockHolderHostLabel(),
        ...(machineId ? { machine_id: machineId } : {}),
        pid: process.pid,
        agent_id: safeLabel(options.agentId ?? "loopx-chat", "unknown"),
        operation: safeLabel(options.operation ?? "execute_chat_turn", "single_flight"),
        acquired_at: utcNowIso(),
      };
      await writeHolderRecordInPlace(holderPath, record, options.paths);
    }
  } catch {
    await releaseFileMutationLock(targetPath, mutationLock.token, null, true).catch(() => {});
    return null;
  }

  return {
    lockPath: mutationLock.lockPath,
    holderPath,
    async release(): Promise<void> {
      if (released) return;
      released = true;
      try {
        if (!preserveHolder && record !== null) {
          await writeHolderRecordInPlace(
            holderPath,
            { ...record, released_at: utcNowIso() },
            options.paths,
          ).catch(() => {});
        }
      } finally {
        await releaseFileMutationLock(targetPath, mutationLock.token, null, true).catch(() => {});
      }
    },
  };
}
