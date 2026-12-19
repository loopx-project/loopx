import { createHash, randomUUID } from "node:crypto";
import { chmodSync, closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir, hostname } from "node:os";
import { join } from "node:path";
import { isValidLarkProfile } from "./cli-runner.ts";
import { LARK_APP_ID_RE, assertValidLarkAppId, isValidLarkAppId } from "./identities.ts";

export { LARK_APP_ID_RE, assertValidLarkAppId, isValidLarkAppId };

export const BOT_EVENT_BUS_LEASE_SCHEMA_VERSION = "lark_bot_event_bus_lease_v0";
export const DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS = 60_000;

export type BotEventBusOwnerStack = "loopx-core" | "workbench-daemon" | "custom";

export interface BotEventBusLeaseRecord {
  readonly schema_version: typeof BOT_EVENT_BUS_LEASE_SCHEMA_VERSION;
  readonly bot_app_id: string; readonly profile: string; readonly owner_stack: BotEventBusOwnerStack;
  readonly holder_id: string; readonly lease_token: string; readonly pid: number; readonly host: string;
  readonly acquired_at: string; readonly renewed_at: string; readonly expires_at: string;
}

export interface BotEventBusBlockingOwner {
  readonly owner_stack: string; readonly holder_id: string; readonly pid: number;
  readonly acquired_at: string; readonly expires_at: string;
}

export interface AcquireBotEventBusLeaseOptions {
  readonly leaseDir: string; readonly botAppId: string; readonly profile?: string | null;
  readonly ownerStack: BotEventBusOwnerStack; readonly holderId: string;
  readonly pid?: number; readonly host?: string; readonly ttlMs?: number;
  readonly nowMs?: number; readonly isProcessAlive?: (pid: number) => boolean;
}

export interface BotEventBusLeaseOutcome {
  readonly ok: boolean;
  readonly status: "acquired" | "renewed" | "released" | "busy_elsewhere" | "not_held";
  readonly conflict_reason: "bot_app_busy_elsewhere" | "lease_token_mismatch" | null;
  readonly lease: BotEventBusLeaseRecord | null;
  readonly blocking_owner: BotEventBusBlockingOwner | null;
}

export function botAppConsumerLockKey(botAppId: string): string {
  return createHash("sha256").update(assertValidLarkAppId(botAppId), "utf-8").digest("hex").slice(0, 32);
}

/**
 * Resolves the machine-level cross-stack Lark consumer lease directory shared with Python Core's
 * `LarkGoalTopicRuntimeService` (`<home>/.loopx/lark-consumers`), honoring `LOOPX_LARK_EVENT_BUS_LEASE_DIR`
 * and isolated test `HOME` overrides.
 */
export function defaultBotEventBusLeaseDir(env: NodeJS.ProcessEnv = process.env): string {
  const explicit = env.LOOPX_LARK_EVENT_BUS_LEASE_DIR?.trim();
  if (explicit) return explicit;
  const baseHome = env.HOME?.trim() || homedir();
  return join(baseHome, ".loopx", "lark-consumers");
}

function defaultIsProcessAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

function ensurePrivateLeaseDir(leaseDir: string): void {
  mkdirSync(leaseDir, { recursive: true, mode: 0o700 });
  try {
    chmodSync(leaseDir, 0o700);
  } catch {
    // Non-POSIX filesystems.
  }
}

const leaseFilePath = (leaseDir: string, botAppId: string): string => join(leaseDir, `${botAppId}.lease.json`);
const lockFilePath = (leaseDir: string, botAppId: string): string => join(leaseDir, `.${botAppId}.lease.lock`);

function readPythonCoreConsumerHolder(
  leaseDir: string,
  botAppId: string,
  currentPid: number,
  checkAlive: (pid: number) => boolean,
): BotEventBusBlockingOwner | null {
  const key = botAppConsumerLockKey(botAppId);
  for (const candidate of [join(leaseDir, `${key}.lock`), join(leaseDir, `${key}.lock.holder`)]) {
    if (!existsSync(candidate)) continue;
    try {
      const raw = JSON.parse(readFileSync(candidate, "utf-8")) as Record<string, unknown>;
      const pid = typeof raw.pid === "number" ? raw.pid : -1;
      if (pid > 0 && pid !== currentPid && checkAlive(pid)) {
        const acquired = typeof raw.acquired_at === "string" ? raw.acquired_at : new Date().toISOString();
        return {
          owner_stack: "loopx-core",
          holder_id: typeof raw.agent_id === "string" && raw.agent_id ? raw.agent_id : "core-lark-bridge",
          pid,
          acquired_at: acquired,
          expires_at: acquired,
        };
      }
    } catch {
      // Empty or mid-release lock file.
    }
  }
  return null;
}

function withExclusiveLockFile<T>(lockPath: string, nowMs: number, fn: () => T): T {
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const fd = openSync(lockPath, "wx", 0o600);
      try {
        writeFileSync(fd, JSON.stringify({ pid: process.pid, ts: nowMs }), "utf-8");
      } finally {
        closeSync(fd);
      }
      try {
        return fn();
      } finally {
        try {
          unlinkSync(lockPath);
        } catch {
          // Already unlinked.
        }
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      try {
        const raw = JSON.parse(readFileSync(lockPath, "utf-8")) as { pid?: number; ts?: number };
        if ((typeof raw.ts === "number" && nowMs - raw.ts > 15_000) || (typeof raw.pid === "number" && !defaultIsProcessAlive(raw.pid))) {
          unlinkSync(lockPath);
          continue;
        }
      } catch {
        // Concurrent holder mid-write.
      }
    }
  }
  throw new Error("bot event-bus lease lock contention");
}

function readExistingLease(path: string): BotEventBusLeaseRecord | null {
  try {
    const raw = JSON.parse(readFileSync(path, "utf-8")) as Record<string, unknown>;
    if (
      raw.schema_version !== BOT_EVENT_BUS_LEASE_SCHEMA_VERSION
      || typeof raw.bot_app_id !== "string"
      || typeof raw.lease_token !== "string"
      || typeof raw.expires_at !== "string"
      || typeof raw.pid !== "number"
    ) {
      return null;
    }
    return raw as unknown as BotEventBusLeaseRecord;
  } catch {
    return null;
  }
}

function writeLeaseAtomic(leaseDir: string, targetPath: string, record: BotEventBusLeaseRecord): void {
  const tempPath = join(leaseDir, `.${record.bot_app_id}.lease.tmp.${process.pid}.${randomUUID()}`);
  writeFileSync(tempPath, `${JSON.stringify(record, null, 2)}\n`, { encoding: "utf-8", mode: 0o600 });
  renameSync(tempPath, targetPath);
}

const toBlockingOwner = (e: BotEventBusLeaseRecord): BotEventBusBlockingOwner => ({
  owner_stack: e.owner_stack, holder_id: e.holder_id, pid: e.pid, acquired_at: e.acquired_at, expires_at: e.expires_at,
});

export function inspectBotEventBusLease(options: {
  readonly leaseDir: string;
  readonly botAppId: string;
  readonly nowMs?: number;
  readonly isProcessAlive?: (pid: number) => boolean;
}): BotEventBusLeaseRecord | null {
  const botAppId = assertValidLarkAppId(options.botAppId);
  const nowMs = options.nowMs ?? Date.now();
  const checkAlive = options.isProcessAlive ?? defaultIsProcessAlive;
  const existing = readExistingLease(leaseFilePath(options.leaseDir, botAppId));
  if (!existing) return null;
  const expiresMs = Date.parse(existing.expires_at);
  if (!Number.isFinite(expiresMs) || expiresMs <= nowMs) return null;
  if (existing.host === hostname() && !checkAlive(existing.pid)) return null;
  return existing;
}

export function acquireBotEventBusLease(options: AcquireBotEventBusLeaseOptions): BotEventBusLeaseOutcome {
  const botAppId = assertValidLarkAppId(options.botAppId);
  const trimmedProfile = typeof options.profile === "string" ? options.profile.trim() : "";
  if (trimmedProfile && !isValidLarkProfile(trimmedProfile)) {
    throw new Error("profile must be an explicit safe lark-cli profile name");
  }
  const profile = trimmedProfile || "default";
  const holderId = options.holderId.trim();
  if (!holderId) throw new Error("holderId must be non-empty");
  const ttlMs = options.ttlMs ?? DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS;
  if (!Number.isInteger(ttlMs) || ttlMs < 1_000) throw new Error("ttlMs must be an integer >= 1000");

  const nowMs = options.nowMs ?? Date.now();
  const currentPid = options.pid ?? process.pid;
  const currentHost = options.host ?? hostname();
  const checkAlive = options.isProcessAlive ?? defaultIsProcessAlive;

  ensurePrivateLeaseDir(options.leaseDir);
  const pyHolder = readPythonCoreConsumerHolder(options.leaseDir, botAppId, currentPid, checkAlive);
  if (pyHolder && options.ownerStack !== "loopx-core") {
    return { ok: false, status: "busy_elsewhere", conflict_reason: "bot_app_busy_elsewhere", lease: null, blocking_owner: pyHolder };
  }

  const targetPath = leaseFilePath(options.leaseDir, botAppId);
  return withExclusiveLockFile(lockFilePath(options.leaseDir, botAppId), nowMs, () => {
    const existing = readExistingLease(targetPath);
    if (existing) {
      const expiresMs = Date.parse(existing.expires_at);
      const sameHostDead = existing.host === currentHost && !checkAlive(existing.pid);
      if (Number.isFinite(expiresMs) && expiresMs > nowMs && !sameHostDead) {
        const sameHolder =
          existing.owner_stack === options.ownerStack && existing.holder_id === holderId && existing.pid === currentPid;
        if (!sameHolder) {
          return {
            ok: false,
            status: "busy_elsewhere",
            conflict_reason: "bot_app_busy_elsewhere",
            lease: null,
            blocking_owner: toBlockingOwner(existing),
          };
        }
        const renewed: BotEventBusLeaseRecord = {
          ...existing,
          profile,
          renewed_at: new Date(nowMs).toISOString(),
          expires_at: new Date(nowMs + ttlMs).toISOString(),
        };
        writeLeaseAtomic(options.leaseDir, targetPath, renewed);
        return { ok: true, status: "renewed", conflict_reason: null, lease: renewed, blocking_owner: null };
      }
    }
    const nowIso = new Date(nowMs).toISOString();
    const fresh: BotEventBusLeaseRecord = {
      schema_version: BOT_EVENT_BUS_LEASE_SCHEMA_VERSION,
      bot_app_id: botAppId,
      profile,
      owner_stack: options.ownerStack,
      holder_id: holderId,
      lease_token: randomUUID(),
      pid: currentPid,
      host: currentHost,
      acquired_at: nowIso,
      renewed_at: nowIso,
      expires_at: new Date(nowMs + ttlMs).toISOString(),
    };
    writeLeaseAtomic(options.leaseDir, targetPath, fresh);
    return { ok: true, status: "acquired", conflict_reason: null, lease: fresh, blocking_owner: null };
  });
}

export function renewBotEventBusLease(options: {
  readonly leaseDir: string;
  readonly botAppId: string;
  readonly leaseToken: string;
  readonly ttlMs?: number;
  readonly nowMs?: number;
}): BotEventBusLeaseOutcome {
  const botAppId = assertValidLarkAppId(options.botAppId);
  const ttlMs = options.ttlMs ?? DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS;
  const nowMs = options.nowMs ?? Date.now();
  ensurePrivateLeaseDir(options.leaseDir);
  const targetPath = leaseFilePath(options.leaseDir, botAppId);
  return withExclusiveLockFile(lockFilePath(options.leaseDir, botAppId), nowMs, () => {
    const existing = readExistingLease(targetPath);
    if (!existing) return { ok: false, status: "not_held", conflict_reason: "lease_token_mismatch", lease: null, blocking_owner: null };
    if (existing.lease_token !== options.leaseToken) {
      return { ok: false, status: "busy_elsewhere", conflict_reason: "lease_token_mismatch", lease: null, blocking_owner: toBlockingOwner(existing) };
    }
    const updated: BotEventBusLeaseRecord = {
      ...existing,
      renewed_at: new Date(nowMs).toISOString(),
      expires_at: new Date(nowMs + ttlMs).toISOString(),
    };
    writeLeaseAtomic(options.leaseDir, targetPath, updated);
    return { ok: true, status: "renewed", conflict_reason: null, lease: updated, blocking_owner: null };
  });
}

export function releaseBotEventBusLease(options: {
  readonly leaseDir: string;
  readonly botAppId: string;
  readonly leaseToken: string;
  readonly nowMs?: number;
}): BotEventBusLeaseOutcome {
  const botAppId = assertValidLarkAppId(options.botAppId);
  const nowMs = options.nowMs ?? Date.now();
  ensurePrivateLeaseDir(options.leaseDir);
  const targetPath = leaseFilePath(options.leaseDir, botAppId);
  return withExclusiveLockFile(lockFilePath(options.leaseDir, botAppId), nowMs, () => {
    const existing = readExistingLease(targetPath);
    if (!existing) return { ok: true, status: "not_held", conflict_reason: null, lease: null, blocking_owner: null };
    if (existing.lease_token !== options.leaseToken) {
      return { ok: false, status: "busy_elsewhere", conflict_reason: "lease_token_mismatch", lease: null, blocking_owner: toBlockingOwner(existing) };
    }
    try {
      unlinkSync(targetPath);
    } catch {
      // Already unlinked.
    }
    return { ok: true, status: "released", conflict_reason: null, lease: existing, blocking_owner: null };
  });
}
