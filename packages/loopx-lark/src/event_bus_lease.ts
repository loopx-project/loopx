import { randomUUID } from "node:crypto";
import {
  chmodSync,
  closeSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { hostname } from "node:os";
import { join } from "node:path";
import { assertValidLarkAppId, assertValidLarkProfile } from "./identities.ts";

export const BOT_EVENT_BUS_LEASE_SCHEMA_VERSION = "lark_bot_event_bus_lease_v0";
export const DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS = 60_000;

export type BotEventBusOwnerStack = "loopx-core" | "workbench-daemon" | "custom";

export interface BotEventBusLeaseRecord {
  readonly schema_version: typeof BOT_EVENT_BUS_LEASE_SCHEMA_VERSION;
  readonly bot_app_id: string;
  readonly profile: string;
  readonly owner_stack: BotEventBusOwnerStack;
  readonly holder_id: string;
  readonly lease_token: string;
  readonly pid: number;
  readonly host: string;
  readonly acquired_at: string;
  readonly renewed_at: string;
  readonly expires_at: string;
}

export interface AcquireBotEventBusLeaseOptions {
  readonly leaseDir: string;
  readonly botAppId: string;
  readonly profile: string;
  readonly ownerStack: BotEventBusOwnerStack;
  readonly holderId: string;
  readonly pid?: number;
  readonly host?: string;
  readonly ttlMs?: number;
  readonly nowMs?: number;
  readonly isProcessAlive?: (pid: number) => boolean;
}

export interface BotEventBusLeaseOutcome {
  readonly ok: boolean;
  readonly status: "acquired" | "renewed" | "released" | "busy_elsewhere" | "not_held";
  readonly conflict_reason: "bot_app_busy_elsewhere" | "lease_token_mismatch" | null;
  readonly lease: BotEventBusLeaseRecord | null;
  readonly blocking_owner: {
    readonly owner_stack: string;
    readonly holder_id: string;
    readonly pid: number;
    readonly acquired_at: string;
    readonly expires_at: string;
  } | null;
}

function defaultIsProcessAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    const err = error as NodeJS.ErrnoException;
    return err.code === "EPERM";
  }
}

function ensurePrivateLeaseDir(leaseDir: string): void {
  mkdirSync(leaseDir, { recursive: true, mode: 0o700 });
  try {
    chmodSync(leaseDir, 0o700);
  } catch {
    // Best-effort permission tightening on non-POSIX filesystems.
  }
}

function leaseFilePath(leaseDir: string, botAppId: string): string {
  return join(leaseDir, `${botAppId}.lease.json`);
}

function lockFilePath(leaseDir: string, botAppId: string): string {
  return join(leaseDir, `.${botAppId}.lease.lock`);
}

function withExclusiveLockFile<T>(
  lockPath: string,
  nowMs: number,
  fn: () => T,
): T {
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
          // Ignore already removed lock file.
        }
      }
    } catch (error) {
      const err = error as NodeJS.ErrnoException;
      if (err.code !== "EEXIST") {
        throw error;
      }
      try {
        const raw = JSON.parse(readFileSync(lockPath, "utf-8")) as {
          pid?: number;
          ts?: number;
        };
        const staleByAge = typeof raw.ts === "number" && nowMs - raw.ts > 15_000;
        const deadLockPid =
          typeof raw.pid === "number" && !defaultIsProcessAlive(raw.pid);
        if (staleByAge || deadLockPid) {
          unlinkSync(lockPath);
          continue;
        }
      } catch {
        // Concurrent holder is mid-write; fall through.
      }
    }
  }
  throw new Error("bot event-bus lease lock contention");
}

function readExistingLease(path: string): BotEventBusLeaseRecord | null {
  try {
    const raw = JSON.parse(readFileSync(path, "utf-8")) as Record<string, unknown>;
    if (
      raw.schema_version !== BOT_EVENT_BUS_LEASE_SCHEMA_VERSION ||
      typeof raw.bot_app_id !== "string" ||
      typeof raw.lease_token !== "string" ||
      typeof raw.expires_at !== "string" ||
      typeof raw.pid !== "number"
    ) {
      return null;
    }
    return raw as unknown as BotEventBusLeaseRecord;
  } catch {
    return null;
  }
}

function writeLeaseAtomic(leaseDir: string, path: string, record: BotEventBusLeaseRecord): void {
  const tempPath = join(
    leaseDir,
    `.${record.bot_app_id}.lease.tmp.${process.pid}.${randomUUID()}`,
  );
  writeFileSync(tempPath, `${JSON.stringify(record, null, 2)}\n`, {
    encoding: "utf-8",
    mode: 0o600,
  });
  try {
    chmodSync(tempPath, 0o600);
  } catch {
    // Ignore on non-POSIX platforms.
  }
  renameSync(tempPath, path);
}

function isLeaseStillActive(
  existing: BotEventBusLeaseRecord,
  nowMs: number,
  currentHost: string,
  isProcessAlive: (pid: number) => boolean,
): boolean {
  const expiresMs = Date.parse(existing.expires_at);
  if (!Number.isFinite(expiresMs) || expiresMs <= nowMs) {
    return false;
  }
  if (existing.host === currentHost && !isProcessAlive(existing.pid)) {
    return false;
  }
  return true;
}

export function inspectBotEventBusLease(options: {
  readonly leaseDir: string;
  readonly botAppId: string;
  readonly nowMs?: number;
  readonly host?: string;
  readonly isProcessAlive?: (pid: number) => boolean;
}): {
  readonly active: boolean;
  readonly lease: BotEventBusLeaseRecord | null;
} {
  const botAppId = assertValidLarkAppId(options.botAppId);
  const nowMs = options.nowMs ?? Date.now();
  const currentHost = options.host ?? hostname();
  const checkAlive = options.isProcessAlive ?? defaultIsProcessAlive;
  const existing = readExistingLease(leaseFilePath(options.leaseDir, botAppId));
  if (!existing) {
    return { active: false, lease: null };
  }
  const active = isLeaseStillActive(existing, nowMs, currentHost, checkAlive);
  return { active, lease: existing };
}

export function acquireBotEventBusLease(
  options: AcquireBotEventBusLeaseOptions,
): BotEventBusLeaseOutcome {
  const botAppId = assertValidLarkAppId(options.botAppId);
  const profile = assertValidLarkProfile(options.profile);
  const holderId = options.holderId.trim();
  if (!holderId) {
    throw new Error("holderId must be non-empty");
  }
  const ttlMs = options.ttlMs ?? DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS;
  if (!Number.isInteger(ttlMs) || ttlMs < 1_000 || ttlMs > 3_600_000) {
    throw new Error("ttlMs must be an integer between 1000 and 3600000");
  }
  const nowMs = options.nowMs ?? Date.now();
  const currentHost = options.host ?? hostname();
  const currentPid = options.pid ?? process.pid;
  const checkAlive = options.isProcessAlive ?? defaultIsProcessAlive;

  ensurePrivateLeaseDir(options.leaseDir);
  const targetPath = leaseFilePath(options.leaseDir, botAppId);
  const lockPath = lockFilePath(options.leaseDir, botAppId);

  return withExclusiveLockFile(lockPath, nowMs, () => {
    const existing = readExistingLease(targetPath);
    if (existing && isLeaseStillActive(existing, nowMs, currentHost, checkAlive)) {
      const sameHolder =
        existing.owner_stack === options.ownerStack &&
        existing.holder_id === holderId &&
        existing.pid === currentPid &&
        existing.host === currentHost;
      if (!sameHolder) {
        return {
          ok: false,
          status: "busy_elsewhere",
          conflict_reason: "bot_app_busy_elsewhere",
          lease: null,
          blocking_owner: {
            owner_stack: existing.owner_stack,
            holder_id: existing.holder_id,
            pid: existing.pid,
            acquired_at: existing.acquired_at,
            expires_at: existing.expires_at,
          },
        };
      }
      const renewedIso = new Date(nowMs).toISOString();
      const renewedRecord: BotEventBusLeaseRecord = {
        ...existing,
        profile,
        renewed_at: renewedIso,
        expires_at: new Date(nowMs + ttlMs).toISOString(),
      };
      writeLeaseAtomic(options.leaseDir, targetPath, renewedRecord);
      return {
        ok: true,
        status: "renewed",
        conflict_reason: null,
        lease: renewedRecord,
        blocking_owner: null,
      };
    }

    const nowIso = new Date(nowMs).toISOString();
    const freshRecord: BotEventBusLeaseRecord = {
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
    writeLeaseAtomic(options.leaseDir, targetPath, freshRecord);
    return {
      ok: true,
      status: "acquired",
      conflict_reason: null,
      lease: freshRecord,
      blocking_owner: null,
    };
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
  const lockPath = lockFilePath(options.leaseDir, botAppId);

  return withExclusiveLockFile(lockPath, nowMs, () => {
    const existing = readExistingLease(targetPath);
    if (!existing) {
      return {
        ok: false,
        status: "not_held",
        conflict_reason: "lease_token_mismatch",
        lease: null,
        blocking_owner: null,
      };
    }
    if (existing.lease_token !== options.leaseToken) {
      return {
        ok: false,
        status: "busy_elsewhere",
        conflict_reason: "lease_token_mismatch",
        lease: null,
        blocking_owner: {
          owner_stack: existing.owner_stack,
          holder_id: existing.holder_id,
          pid: existing.pid,
          acquired_at: existing.acquired_at,
          expires_at: existing.expires_at,
        },
      };
    }
    const updated: BotEventBusLeaseRecord = {
      ...existing,
      renewed_at: new Date(nowMs).toISOString(),
      expires_at: new Date(nowMs + ttlMs).toISOString(),
    };
    writeLeaseAtomic(options.leaseDir, targetPath, updated);
    return {
      ok: true,
      status: "renewed",
      conflict_reason: null,
      lease: updated,
      blocking_owner: null,
    };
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
  const lockPath = lockFilePath(options.leaseDir, botAppId);

  return withExclusiveLockFile(lockPath, nowMs, () => {
    const existing = readExistingLease(targetPath);
    if (!existing) {
      return {
        ok: true,
        status: "not_held",
        conflict_reason: null,
        lease: null,
        blocking_owner: null,
      };
    }
    if (existing.lease_token !== options.leaseToken) {
      return {
        ok: false,
        status: "busy_elsewhere",
        conflict_reason: "lease_token_mismatch",
        lease: null,
        blocking_owner: {
          owner_stack: existing.owner_stack,
          holder_id: existing.holder_id,
          pid: existing.pid,
          acquired_at: existing.acquired_at,
          expires_at: existing.expires_at,
        },
      };
    }
    try {
      unlinkSync(targetPath);
    } catch {
      // Already removed.
    }
    return {
      ok: true,
      status: "released",
      conflict_reason: null,
      lease: existing,
      blocking_owner: null,
    };
  });
}
