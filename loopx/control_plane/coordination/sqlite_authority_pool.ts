import { statSync } from "node:fs";
import { resolve, sep } from "node:path";
import type { DatabaseSync } from "node:sqlite";
import { evictVerifiedSqliteHead } from "./sqlite_authority_head_cache.ts";

export type SqliteAuthorityHandleMode = "ro" | "rw";

export interface SqliteAuthorityPoolConfig {
  enabled: boolean;
  maxEntries: number;
  idleTtlMs: number;
}

export interface SqliteAuthorityPooledHandle {
  readonly db: DatabaseSync;
  readonly reused: boolean;
  release(healthy: boolean): void;
}

export interface SqliteAuthorityPoolStats {
  readonly enabled: boolean;
  readonly idleCount: number;
  readonly maxEntries: number;
  readonly idleTtlMs: number;
  readonly hits: number;
  readonly misses: number;
  readonly evictions: number;
}

interface IdleEntry {
  readonly db: DatabaseSync;
  readonly path: string;
  readonly dev: bigint;
  readonly ino: bigint;
  readonly timer: ReturnType<typeof setTimeout>;
}

const DEFAULT_CONFIG: SqliteAuthorityPoolConfig = {
  enabled: false,
  maxEntries: 32,
  idleTtlMs: 30_000,
};

let config: SqliteAuthorityPoolConfig = { ...DEFAULT_CONFIG };
const idleEntries = new Map<string, IdleEntry>();
let exitHookRegistered = false;
let hits = 0;
let misses = 0;
let evictions = 0;

function closeQuietly(db: DatabaseSync): void {
  try {
    if (db.isOpen !== false) db.close();
  } catch {
    // Handle already closed or backing storage disappeared.
  }
}

function statInode(path: string): { dev: bigint; ino: bigint } | null {
  try {
    const info = statSync(path, { bigint: true });
    return { dev: info.dev, ino: info.ino };
  } catch {
    return null;
  }
}

function removeIdleEntry(key: string, countEviction: boolean): void {
  const entry = idleEntries.get(key);
  if (!entry) return;
  clearTimeout(entry.timer);
  idleEntries.delete(key);
  if (countEviction) evictions += 1;
  closeQuietly(entry.db);
}

function trimToCapacity(limit: number): void {
  while (idleEntries.size > limit) {
    const oldestKey = idleEntries.keys().next().value;
    if (oldestKey === undefined) break;
    removeIdleEntry(oldestKey, true);
  }
}

function ensureExitHook(): void {
  if (exitHookRegistered) return;
  exitHookRegistered = true;
  process.once("exit", () => {
    closeAllSqliteAuthorityHandles();
  });
}

const MAX_SAFE_TIMER_MS = 2_147_483_647;

// Only long-lived Effect runtimes opt in. One-shot store callers stay unpooled.
export function configureRuntimeSqliteAuthorityPool(idleMs = DEFAULT_CONFIG.idleTtlMs): void {
  const override = process.env.LOOPX_SQLITE_POOL;
  configureSqliteAuthorityPool({
    ...DEFAULT_CONFIG,
    enabled: override === "1" || (override !== "0" && process.platform !== "win32"),
    idleTtlMs: Math.min(DEFAULT_CONFIG.idleTtlMs, idleMs),
  });
}

export function configureSqliteAuthorityPool(
  update: Partial<SqliteAuthorityPoolConfig>,
): SqliteAuthorityPoolConfig {
  const nextMaxEntries =
    update.maxEntries !== undefined && Number.isFinite(update.maxEntries)
      ? Math.max(0, Math.floor(update.maxEntries))
      : config.maxEntries;
  const nextIdleTtlMs =
    update.idleTtlMs !== undefined && Number.isFinite(update.idleTtlMs)
      ? Math.min(MAX_SAFE_TIMER_MS, Math.max(0, Math.floor(update.idleTtlMs)))
      : config.idleTtlMs;
  config = {
    enabled: update.enabled ?? config.enabled,
    maxEntries: nextMaxEntries,
    idleTtlMs: nextIdleTtlMs,
  };
  if (config.enabled) {
    ensureExitHook();
    trimToCapacity(config.idleTtlMs <= 0 ? 0 : config.maxEntries);
  } else {
    closeAllSqliteAuthorityHandles();
  }
  return { ...config };
}

export function resetSqliteAuthorityPool(): void {
  closeAllSqliteAuthorityHandles();
  config = { ...DEFAULT_CONFIG };
  hits = 0;
  misses = 0;
  evictions = 0;
}

export function sqliteAuthorityPoolStats(): SqliteAuthorityPoolStats {
  return {
    enabled: config.enabled,
    idleCount: idleEntries.size,
    maxEntries: config.maxEntries,
    idleTtlMs: config.idleTtlMs,
    hits,
    misses,
    evictions,
  };
}

/**
 * Close and remove pooled idle handles matching a file path or directory prefix.
 * When called with no argument, closes all idle handles in the pool.
 */
export function closeSqliteAuthorityHandles(pathOrPrefix?: string): number {
  if (pathOrPrefix === undefined) return closeAllSqliteAuthorityHandles();
  evictVerifiedSqliteHead(pathOrPrefix);
  const target = resolve(pathOrPrefix);
  const prefix = target.endsWith(sep) ? target : `${target}${sep}`;
  let closed = 0;
  for (const [key, entry] of [...idleEntries.entries()]) {
    if (entry.path === target || entry.path.startsWith(prefix)) {
      removeIdleEntry(key, true);
      closed += 1;
    }
  }
  return closed;
}

export function closeAllSqliteAuthorityHandles(): number {
  evictVerifiedSqliteHead();
  const count = idleEntries.size;
  for (const key of [...idleEntries.keys()]) {
    removeIdleEntry(key, false);
  }
  return count;
}

function makeRelease(
  key: string,
  resolvedPath: string,
  db: DatabaseSync,
  borrowedInode: ReturnType<typeof statInode>,
): (healthy: boolean) => void {
  let released = false;
  return (healthy: boolean): void => {
    if (released) return;
    released = true;
    if (
      !healthy ||
      !config.enabled ||
      config.maxEntries <= 0 ||
      config.idleTtlMs <= 0 ||
      db.isOpen === false ||
      db.isTransaction === true
    ) {
      closeQuietly(db);
      return;
    }
    const inode = statInode(resolvedPath);
    // Keep the identity captured for this handle, not whichever file happens
    // to occupy the path after the caller finishes using it.
    if (!inode || !borrowedInode ||
        inode.dev !== borrowedInode.dev || inode.ino !== borrowedInode.ino) {
      closeQuietly(db);
      return;
    }
    if (idleEntries.has(key)) {
      removeIdleEntry(key, true);
    }
    trimToCapacity(Math.max(0, config.maxEntries - 1));
    const timer = setTimeout(() => {
      removeIdleEntry(key, true);
    }, config.idleTtlMs);
    timer.unref();
    idleEntries.set(key, {
      db,
      path: resolvedPath,
      dev: inode.dev,
      ino: inode.ino,
      timer,
    });
  };
}

/**
 * Borrow a pooled handle if pooling is enabled and the underlying file inode
 * still matches; otherwise open a fresh handle through `openFresh`.
 */
export function acquireSqliteAuthorityHandle(
  path: string,
  mode: SqliteAuthorityHandleMode,
  openFresh: (captureAfterCreate: (identity?: { dev: bigint; ino: bigint }) => void) => DatabaseSync | null,
): SqliteAuthorityPooledHandle | null {
  const resolvedPath = resolve(path);
  const key = `${mode}:${resolvedPath}`;
  if (config.enabled) {
    const existing = idleEntries.get(key);
    if (existing) {
      clearTimeout(existing.timer);
      idleEntries.delete(key);
      const inode = statInode(resolvedPath);
      if (
        inode !== null &&
        inode.dev === existing.dev &&
        inode.ino === existing.ino &&
        existing.db.isOpen !== false &&
        existing.db.isTransaction !== true
      ) {
        hits += 1;
        return {
          db: existing.db,
          reused: true,
          release: makeRelease(key, resolvedPath, existing.db, inode),
        };
      }
      evictions += 1;
      closeQuietly(existing.db);
    }
  }
  // Capture the existing inode BEFORE openFresh() so a path rename between open
  // and stat cannot tag a handle open on the old inode with the replacement inode.
  let borrowedInode = config.enabled ? statInode(resolvedPath) : null;
  const db = openFresh((identity) => {
    // The store can reserve a missing database inside openFresh. Capture that
    // reservation before SQLite opens it. A later pathname cannot identify a handle.
    if (config.enabled && !borrowedInode) borrowedInode = identity ?? statInode(resolvedPath);
  });
  if (!db) return null;
  if (config.enabled) misses += 1;
  return {
    db,
    reused: false,
    release: makeRelease(key, resolvedPath, db, borrowedInode),
  };
}
