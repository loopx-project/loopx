/**
 * Independent WAL SQLite store (`sessions.sqlite`) for OAR session metadata,
 * redacted `RecordEnvelope` streams, and dual-read compatibility with legacy
 * `~/.loopx/chat/sessions/` JSONL transcripts.
 *
 * Strictly isolated from `authority-*.sqlite` so SQLite Authority v2 commit
 * proof chains and migrations remain 100% untouched.
 */
import { chmodSync, closeSync, fstatSync, lstatSync, mkdirSync, openSync, readFileSync, readSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { DatabaseSync, StatementSync } from "node:sqlite";
import type { RawEvent } from "@botiverse/oar";

import { OAR_RESPONSE_BUDGET, oarRecordPageWithBytes, remainingOarRecordBytes } from "./session_wire.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { sqliteAuthorityRuntime } from "../coordination/sqlite_runtime.ts";

export const OAR_SESSIONS_SQLITE_SCHEMA = "loopx_oar_sessions_sqlite_v1";
const CHAT_SESSION_STATE_SCHEMA = "loopx_chat_session_state_v1";
const LEGACY_CHAT_SESSION_SCHEMA = "loopx_chat_session_v1";
const DEFAULT_FLUSH_INTERVAL_MS = 25;
const DEFAULT_MAX_BATCH_SIZE = 64;
const DEFAULT_BUSY_TIMEOUT_MS = 5_000;

export interface OarFlushError {
  readonly sessionKey: string;
  readonly nativeSessionId: string;
  readonly seq: number;
  readonly streamEpoch: number;
  readonly error: unknown;
  readonly failedCount: number;
  readonly failedSeqs: readonly number[];
}

export interface OarSessionSqliteStoreOptions {
  readonly flushIntervalMs?: number;
  readonly maxBatchSize?: number;
  readonly busyTimeoutMs?: number;
  readonly onFlushError?: (error: OarFlushError) => void;
}

export interface AppendRecordOptions {
  readonly buffered?: boolean;
  readonly streamEpoch?: number;
}

interface PendingRecord {
  readonly sessionKey: string;
  readonly nativeSessionId: string;
  readonly streamEpoch: number;
  readonly seq: number;
  readonly kind: RawEvent["kind"];
  readonly encoded: string;
  readonly recordedAtMs: number;
}

interface EpochRange {
  readonly streamEpoch: number;
  readonly base: number;
  readonly maxSeq: number;
  readonly endCursor: number;
}

export interface PersistedOarSession {
  readonly session_key: string;
  readonly runtime_id: string;
  readonly native_session_id: string;
  readonly cwd: string;
  readonly permission_mode: string;
  readonly model: string | null;
  readonly effort: string | null;
  readonly service_tier: string | null;
  readonly status: "open" | "closed" | "unknown";
  readonly opened_at_ms: number;
  readonly updated_at_ms: number;
  readonly closed_at_ms: number | null;
  readonly legacy_session_id: string | null;
}

export interface DualReadSessionResult {
  readonly schema_version: typeof OAR_SESSIONS_SQLITE_SCHEMA;
  readonly source: "sqlite" | "legacy_jsonl";
  readonly session_key: string;
  readonly resumable_thread_id: string | null;
  readonly session: Record<string, unknown>;
  readonly persistence?: Readonly<Record<string, unknown>>;
  readonly records: readonly RawEvent[];
  readonly next_after_seq: number | null;
  readonly legacy_messages: readonly Record<string, unknown>[];
  readonly next_legacy_offset: number | null;
}

export interface PersistenceHealth {
  degraded: boolean | null;
  failedRecordCount: number | null;
  failedRecordSeqs: number[];
  lastError: string | null;
}

// Older writers recorded open sessions without identifying their owning process.
const SESSION_FIELDS = `session_key, runtime_id, native_session_id, cwd, permission_mode,
  model, effort, service_tier, CASE WHEN status = 'open' AND owner_slot IS NULL
    THEN 'unknown' ELSE status END AS status,
  opened_at_ms, updated_at_ms, closed_at_ms, legacy_session_id`;

function preparePrivateDatabase(filePath: string): void {
  const dir = path.dirname(filePath);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  if (process.platform !== "win32") {
    const parent = lstatSync(dir);
    if (!parent.isDirectory() || parent.uid !== process.getuid?.() || (parent.mode & 0o022) !== 0) {
      throw new Error("OAR session database needs an owner-controlled directory");
    }
    // SQLite inherits the main file's mode when it creates WAL and SHM files.
    try {
      writeFileSync(filePath, "", { flag: "wx", mode: 0o600 });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    }
    for (const suffix of ["", "-wal", "-shm", "-journal"]) {
      const file = filePath + suffix;
      const info = lstatSync(file, { throwIfNoEntry: false });
      if (!info) continue;
      if (!info.isFile() || info.uid !== parent.uid || info.nlink !== 1) {
        throw new Error("OAR session database files must be private regular files");
      }
      const curMode = info.mode & 0o7777;
      const targetMode = curMode & 0o600;
      if (targetMode !== curMode) chmodSync(file, targetMode);
    }
  }
}

const SCHEMA_DDL = `
CREATE TABLE IF NOT EXISTS oar_sessions (
  session_key TEXT PRIMARY KEY,
  runtime_id TEXT NOT NULL,
  native_session_id TEXT NOT NULL,
  cwd TEXT NOT NULL,
  permission_mode TEXT NOT NULL,
  model TEXT,
  effort TEXT,
  service_tier TEXT,
  status TEXT NOT NULL CHECK(status IN ('open', 'closed')),
  opened_at_ms INTEGER NOT NULL,
  updated_at_ms INTEGER NOT NULL,
  closed_at_ms INTEGER,
  legacy_session_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_oar_sessions_updated ON oar_sessions(updated_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_oar_sessions_native ON oar_sessions(native_session_id);

CREATE TABLE IF NOT EXISTS oar_records (
  session_key TEXT NOT NULL,
  stream_epoch INTEGER NOT NULL DEFAULT 0,
  seq INTEGER NOT NULL,
  native_session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  record_json TEXT NOT NULL,
  recorded_at_ms INTEGER NOT NULL,
  PRIMARY KEY (session_key, stream_epoch, seq)
);
`;

const INSERT_RECORD_SQL = `INSERT INTO oar_records (session_key, stream_epoch, seq, native_session_id, kind, record_json, recorded_at_ms)
       SELECT session_key, ?, ?, native_session_id, ?, ?, ? FROM oar_sessions
       WHERE session_key = ? AND native_session_id = ?
       ON CONFLICT(session_key, stream_epoch, seq) DO NOTHING`;
const EXISTING_RECORD_SQL =
  "SELECT record_json FROM oar_records WHERE session_key = ? AND stream_epoch = ? AND seq = ? AND native_session_id = ?";
const TOUCH_SESSION_SQL =
  "UPDATE oar_sessions SET updated_at_ms = ? WHERE session_key = ?";

function safeOpaqueSessionId(sessionKey: string): boolean {
  return sessionKey !== "." && sessionKey !== ".." && /^[A-Za-z0-9._-]{1,160}$/u.test(sessionKey);
}

const LEGACY_PAGE_BYTES = 1024 * 1024;
type LegacyPage = Pick<DualReadSessionResult, "legacy_messages" | "next_legacy_offset">;

function readLegacyPage(filePath: string, offset: number, limit: number, responseBudget: number, hasRecords: boolean): LegacyPage {
  const rows: Record<string, unknown>[] = [];
  const page = (next: number | null): LegacyPage => ({ legacy_messages: rows, next_legacy_offset: next });
  const invalidOffset = () => new EffectRuntimeRequestError("legacy_offset must point to a JSONL message boundary", "invalid_request");
  let fd: number;
  try {
    fd = openSync(filePath, "r");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    if (offset !== 0) throw invalidOffset();
    return page(null);
  }
  try {
    const end = fstatSync(fd).size;
    if (offset > end) throw invalidOffset();
    const buffer = Buffer.allocUnsafe(64 * 1024);
    if (offset > 0 && (readSync(fd, buffer, 0, 1, offset - 1) !== 1 || buffer[0] !== 0x0a)) throw invalidOffset();
    let position = offset;
    let rowStart = offset;
    const fragments: Buffer[] = [];
    let usedBytes = 0;
    while (position < end) {
      const count = readSync(fd, buffer, 0, Math.min(buffer.length, end - position), position);
      if (!count) throw new Error("Legacy transcript changed while reading");
      let start = 0;
      while (start < count) {
        const newline = buffer.subarray(start, count).indexOf(0x0a);
        const stop = newline < 0 ? count : start + newline;
        const next = position + stop + (newline < 0 ? 0 : 1);
        if (next - rowStart > OAR_RESPONSE_BUDGET) {
          if (rows.length || hasRecords) return page(rowStart);
          throw new EffectRuntimeRequestError("One legacy JSONL message exceeds the history response limit", "oar_legacy_message_too_large");
        }
        const part = buffer.subarray(start, stop);
        if (newline < 0 && next < end) {
          fragments.push(Buffer.from(part));
          break;
        }
        const text = (fragments.length ? Buffer.concat([...fragments, part]) : part).toString("utf8");
        fragments.length = 0;
        let value: unknown;
        try { value = JSON.parse(text.trim()); } catch { /* Preserve the legacy reader's tolerance for incomplete rows. */ }
        if (value && typeof value === "object" && !Array.isArray(value)) {
          const size = Buffer.byteLength(JSON.stringify(value)) + 1;
          if ((rows.length && usedBytes + size > LEGACY_PAGE_BYTES) || usedBytes + size > responseBudget) {
            // A continuation returns only legacy messages, leaving the full frame for a large first row.
            if (rows.length || hasRecords) return page(rowStart);
            throw new EffectRuntimeRequestError("One legacy JSONL message exceeds the history response limit", "oar_legacy_message_too_large");
          }
          rows.push(value as Record<string, unknown>);
          usedBytes += size;
        }
        if (rows.length >= limit || next - offset >= LEGACY_PAGE_BYTES) return page(next < end ? next : null);
        rowStart = next;
        start = stop + 1;
      }
      position += count;
    }
    return page(null);
  } finally {
    closeSync(fd);
  }
}

function isRowScopedSqliteError(error: unknown): boolean {
  const errcode = (error as { errcode?: unknown } | null)?.errcode;
  if (typeof errcode === "number") {
    const primary = errcode & 0xff;
    // Lock, I/O, disk-full, readonly, corrupt, memory, and open errors affect the whole DB.
    if (
      primary === 5 ||  // SQLITE_BUSY
      primary === 6 ||  // SQLITE_LOCKED
      primary === 7 ||  // SQLITE_NOMEM
      primary === 8 ||  // SQLITE_READONLY
      primary === 9 ||  // SQLITE_INTERRUPT
      primary === 10 || // SQLITE_IOERR
      primary === 11 || // SQLITE_CORRUPT
      primary === 13 || // SQLITE_FULL
      primary === 14 || // SQLITE_CANTOPEN
      primary === 15 || // SQLITE_PROTOCOL
      primary === 21 || // SQLITE_MISUSE
      primary === 26    // SQLITE_NOTADB
    ) {
      return false;
    }
    return true;
  }
  const message = error instanceof Error ? error.message : String(error);
  if (/SQLITE_(BUSY|LOCKED|NOMEM|READONLY|INTERRUPT|IOERR|CORRUPT|FULL|CANTOPEN|PROTOCOL|MISUSE|NOTADB)/i.test(message)) {
    return false;
  }
  return true;
}

const MAX_ACTIVE_EPOCH_CACHE = 1_024;

export class OarSessionSqliteStore {
  readonly dbPath: string;
  private db: DatabaseSync | null = null;
  private readonly stmtCache = new Map<string, StatementSync>();
  private ownerLease: { slot: number; lock: DatabaseSync } | null = null;
  private readonly flushIntervalMs: number;
  private readonly maxBatchSize: number;
  private readonly busyTimeoutMs: number;
  private readonly flushErrorListeners = new Set<(error: OarFlushError) => void>();
  private pendingRecords: PendingRecord[] = [];
  private readonly pendingByKey = new Map<string, string>();
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private flushing = false;
  private closeRequested = false;
  private readonly activeEpochs = new Map<string, number>();

  constructor(dbPath: string, options: OarSessionSqliteStoreOptions = {}) {
    this.dbPath = path.resolve(dbPath);
    this.flushIntervalMs = options.flushIntervalMs ?? DEFAULT_FLUSH_INTERVAL_MS;
    this.maxBatchSize = Math.max(1, Math.trunc(options.maxBatchSize ?? DEFAULT_MAX_BATCH_SIZE));
    this.busyTimeoutMs = Math.max(0, Math.trunc(options.busyTimeoutMs ?? DEFAULT_BUSY_TIMEOUT_MS));
    if (options.onFlushError) this.flushErrorListeners.add(options.onFlushError);
  }

  addFlushErrorListener(listener: (error: OarFlushError) => void): () => void {
    this.flushErrorListeners.add(listener);
    return () => {
      this.flushErrorListeners.delete(listener);
    };
  }

  private pendingKey(sessionKey: string, streamEpoch: number, seq: number): string {
    return `${sessionKey}\0${streamEpoch}\0${seq}`;
  }

  private cancelFlushTimer(): void {
    if (this.flushTimer !== null) {
      clearTimeout(this.flushTimer);
      this.flushTimer = null;
    }
  }

  private scheduleFlush(): void {
    if (this.flushTimer !== null || this.pendingRecords.length === 0) return;
    if (this.flushIntervalMs <= 0) {
      this.flush();
      return;
    }
    this.flushTimer = setTimeout(() => {
      this.flushTimer = null;
      try {
        this.flush();
      } catch {
        // Defensive guard so background timer callbacks never crash the host daemon.
      }
    }, this.flushIntervalMs);
    this.flushTimer.unref?.();
  }

  private emitFlushError(event: OarFlushError): void {
    for (const listener of this.flushErrorListeners) {
      try {
        listener(event);
      } catch {
        // Listener failures must not abort remaining batch recovery.
      }
    }
  }

  private emitSingleFlushError(item: PendingRecord, error: unknown): void {
    this.emitFlushError({
      sessionKey: item.sessionKey,
      nativeSessionId: item.nativeSessionId,
      seq: item.seq,
      streamEpoch: item.streamEpoch,
      error,
      failedCount: 1,
      failedSeqs: [item.seq],
    });
  }

  private emitAggregatedFlushErrors(items: readonly PendingRecord[], error: unknown): void {
    const bySession = new Map<string, PendingRecord[]>();
    for (const item of items) {
      let group = bySession.get(item.sessionKey);
      if (!group) {
        group = [];
        bySession.set(item.sessionKey, group);
      }
      group.push(item);
    }
    for (const group of bySession.values()) {
      const first = group[0]!;
      this.emitFlushError({
        sessionKey: first.sessionKey,
        nativeSessionId: first.nativeSessionId,
        seq: first.seq,
        streamEpoch: first.streamEpoch,
        error,
        failedCount: group.length,
        failedSeqs: group.map((item) => item.seq),
      });
    }
  }

  private assertActiveEpochForSession(db: DatabaseSync, sessionKey: string, streamEpoch: number): void {
    const row = this.stmt(db, "SELECT stream_epoch, status FROM oar_sessions WHERE session_key = ?").get(sessionKey);
    if (!row || typeof row.stream_epoch !== "number") return;
    if (row.status === "open") {
      this.cacheActiveEpoch(sessionKey, row.stream_epoch);
    } else {
      this.activeEpochs.delete(sessionKey);
    }
    if (streamEpoch < row.stream_epoch) {
      throw new Error("OAR record stream_epoch precedes the active session epoch");
    }
    if (streamEpoch > row.stream_epoch) {
      throw new Error("OAR record stream_epoch exceeds the active session epoch");
    }
  }

  private insertRecordInTxn(db: DatabaseSync, item: PendingRecord): void {
    this.assertActiveEpochForSession(db, item.sessionKey, item.streamEpoch);
    const insertStmt = this.stmt(db, INSERT_RECORD_SQL);
    const existingStmt = this.stmt(db, EXISTING_RECORD_SQL);
    const inserted = insertStmt.run(
      item.streamEpoch,
      item.seq,
      item.kind,
      item.encoded,
      item.recordedAtMs,
      item.sessionKey,
      item.nativeSessionId,
    );
    if (!inserted.changes) {
      const existing = existingStmt.get(item.sessionKey, item.streamEpoch, item.seq, item.nativeSessionId);
      if (existing?.record_json === item.encoded) return;
      throw new Error("OAR record conflicts with the persisted stream");
    }
  }

  private writeSingleRecord(db: DatabaseSync, item: PendingRecord): void {
    const touchStmt = this.stmt(db, TOUCH_SESSION_SQL);
    db.exec("BEGIN IMMEDIATE");
    try {
      this.insertRecordInTxn(db, item);
      touchStmt.run(item.recordedAtMs, item.sessionKey);
      db.exec("COMMIT");
    } catch (error) {
      try { db.exec("ROLLBACK"); } catch { /* ignore */ }
      throw error;
    }
  }

  private tryDrainPendingOnClose(): void {
    if (this.pendingRecords.length === 0) return;
    const remaining = this.pendingRecords;
    this.pendingRecords = [];
    this.pendingByKey.clear();
    if (this.db === null) {
      this.emitAggregatedFlushErrors(
        remaining,
        new Error("OAR session store closed before pending records could be flushed"),
      );
      return;
    }
    const touchBySession = new Map<string, number>();
    for (const item of remaining) {
      const prev = touchBySession.get(item.sessionKey);
      if (prev === undefined || item.recordedAtMs > prev) {
        touchBySession.set(item.sessionKey, item.recordedAtMs);
      }
    }
    let begun = false;
    try {
      const touchStmt = this.stmt(this.db, TOUCH_SESSION_SQL);
      this.db.exec("BEGIN IMMEDIATE");
      begun = true;
      for (const item of remaining) this.insertRecordInTxn(this.db, item);
      for (const [sessionKey, atMs] of touchBySession) touchStmt.run(atMs, sessionKey);
      this.db.exec("COMMIT");
    } catch (error) {
      if (begun) {
        try { this.db.exec("ROLLBACK"); } catch { /* ignore */ }
      }
      this.emitAggregatedFlushErrors(remaining, error);
    }
    if (this.pendingRecords.length > 0) {
      const stray = this.pendingRecords;
      this.pendingRecords = [];
      this.pendingByKey.clear();
      this.emitAggregatedFlushErrors(
        stray,
        new Error("OAR session store closed before pending records could be flushed"),
      );
    }
  }

  flush(): void {
    this.cancelFlushTimer();
    if (this.flushing || this.pendingRecords.length === 0) return;
    this.flushing = true;
    let abortDrain = false;
    try {
      while (!abortDrain && this.pendingRecords.length > 0) {
        const batch = this.pendingRecords;
        this.pendingRecords = [];
        this.pendingByKey.clear();
        let db: DatabaseSync;
        try {
          db = this.ensureOpen();
        } catch (error) {
          this.emitAggregatedFlushErrors(batch, error);
          abortDrain = true;
          break;
        }
        const touchBySession = new Map<string, number>();
        for (const item of batch) {
          const prev = touchBySession.get(item.sessionKey);
          if (prev === undefined || item.recordedAtMs > prev) {
            touchBySession.set(item.sessionKey, item.recordedAtMs);
          }
        }
        let batchError: unknown;
        let begun = false;
        try {
          const touchStmt = this.stmt(db, TOUCH_SESSION_SQL);
          db.exec("BEGIN IMMEDIATE");
          begun = true;
          for (const item of batch) this.insertRecordInTxn(db, item);
          for (const [sessionKey, atMs] of touchBySession) touchStmt.run(atMs, sessionKey);
          db.exec("COMMIT");
          continue;
        } catch (error) {
          batchError = error;
          if (begun) {
            try { db.exec("ROLLBACK"); } catch { /* ignore */ }
          }
        }
        if (!isRowScopedSqliteError(batchError)) {
          // DB/lock/IO/disk-full failure affects the whole batch; emit ONE aggregated event per session.
          this.emitAggregatedFlushErrors(batch, batchError);
          abortDrain = true;
          break;
        }
        // Fast-path batch hit a row-scoped failure (conflict or constraint/trigger ABORT).
        // Retry per row so one bad record never drops healthy neighbors.
        for (let i = 0; i < batch.length; i += 1) {
          const item = batch[i]!;
          try {
            this.writeSingleRecord(db, item);
          } catch (error) {
            if (!isRowScopedSqliteError(error)) {
              abortDrain = true;
              this.emitAggregatedFlushErrors(batch.slice(i), error);
              break;
            }
            this.emitSingleFlushError(item, error);
          }
        }
      }
    } finally {
      this.flushing = false;
      if (this.closeRequested) {
        this.finalizeClose();
      } else if (this.pendingRecords.length > 0) {
        this.scheduleFlush();
      }
    }
  }

  private cacheActiveEpoch(sessionKey: string, epoch: number): void {
    if (this.activeEpochs.has(sessionKey)) {
      this.activeEpochs.delete(sessionKey);
    } else if (this.activeEpochs.size >= MAX_ACTIVE_EPOCH_CACHE) {
      const oldest = this.activeEpochs.keys().next().value;
      if (oldest !== undefined) this.activeEpochs.delete(oldest);
    }
    this.activeEpochs.set(sessionKey, epoch);
  }

  private resolveActiveEpoch(db: DatabaseSync, sessionKey: string): number {
    const cached = this.activeEpochs.get(sessionKey);
    if (cached !== undefined) return cached;
    const row = this.stmt(db, "SELECT stream_epoch, status FROM oar_sessions WHERE session_key = ?").get(sessionKey);
    const epoch = typeof row?.stream_epoch === "number" ? row.stream_epoch : 0;
    if (row?.status === "open") this.cacheActiveEpoch(sessionKey, epoch);
    return epoch;
  }

  private stmt(db: DatabaseSync, sql: string): StatementSync {
    let cached = this.stmtCache.get(sql);
    if (!cached) {
      cached = db.prepare(sql);
      this.stmtCache.set(sql, cached);
    }
    return cached;
  }

  private ensureOpen(): DatabaseSync {
    if (this.db !== null) return this.db;
    const { driver } = sqliteAuthorityRuntime();
    preparePrivateDatabase(this.dbPath);
    const db = new driver.DatabaseSync(this.dbPath, { allowExtension: false });
    try {
      db.exec(`PRAGMA busy_timeout = ${this.busyTimeoutMs};`);
      db.exec("PRAGMA journal_mode = WAL;");
      db.exec("PRAGMA journal_size_limit = 67108864;");
      db.exec("PRAGMA temp_store = MEMORY;");
      db.exec("PRAGMA synchronous = NORMAL;");
      db.exec("PRAGMA foreign_keys = ON;");
      db.exec("BEGIN IMMEDIATE;");
      const version = db.prepare("PRAGMA user_version").get()?.user_version;
      if (version !== 0 && version !== 1 && version !== 2 && version !== 3 && version !== 4) {
        throw new Error(`Unsupported OAR session database version: ${String(version)}`);
      }
      db.exec(SCHEMA_DDL);
      if (version === 1) {
        // Older metadata imports marked sessions open without attaching an OAR stream.
        db.exec(`UPDATE oar_sessions SET status = 'closed', closed_at_ms = updated_at_ms
          WHERE legacy_session_id IS NOT NULL AND status = 'open'
            AND NOT EXISTS (SELECT 1 FROM oar_records WHERE session_key = oar_sessions.session_key)`);
      }
      if (version !== 4) {
        const sessionCols = db.prepare("PRAGMA table_info(oar_sessions)").all().map(row => row.name);
        if (!sessionCols.includes("owner_slot")) db.exec("ALTER TABLE oar_sessions ADD COLUMN owner_slot INTEGER");
        if (!sessionCols.includes("archive_health")) db.exec("ALTER TABLE oar_sessions ADD COLUMN archive_health TEXT");
        if (!sessionCols.includes("stream_epoch")) db.exec("ALTER TABLE oar_sessions ADD COLUMN stream_epoch INTEGER NOT NULL DEFAULT 0");
        const recordInfo = db.prepare("PRAGMA table_info(oar_records)").all();
        const recordCols = recordInfo.map(row => row.name);
        const pkCols = recordInfo
          .filter(row => Number(row.pk) > 0)
          .sort((a, b) => Number(a.pk) - Number(b.pk))
          .map(row => row.name);
        const needsEpochRebuild =
          !recordCols.includes("stream_epoch") ||
          pkCols.length !== 3 ||
          pkCols[0] !== "session_key" ||
          pkCols[1] !== "stream_epoch" ||
          pkCols[2] !== "seq";
        if (needsEpochRebuild) {
          const hasEpochCol = recordCols.includes("stream_epoch");
          db.exec(`CREATE TABLE oar_records_new (
            session_key TEXT NOT NULL,
            stream_epoch INTEGER NOT NULL DEFAULT 0,
            seq INTEGER NOT NULL,
            native_session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            record_json TEXT NOT NULL,
            recorded_at_ms INTEGER NOT NULL,
            PRIMARY KEY (session_key, stream_epoch, seq)
          );
          INSERT INTO oar_records_new (session_key, stream_epoch, seq, native_session_id, kind, record_json, recorded_at_ms)
            SELECT session_key, ${hasEpochCol ? "stream_epoch" : "0"}, seq, native_session_id, kind, record_json, recorded_at_ms
            FROM oar_records;
          DROP TABLE oar_records;
          ALTER TABLE oar_records_new RENAME TO oar_records;`);
        }
        db.exec("CREATE INDEX IF NOT EXISTS idx_oar_open_owner ON oar_sessions(owner_slot) WHERE status = 'open'");
        db.exec("PRAGMA user_version = 4;");
      }
      if (!db.prepare("SELECT 1 FROM sqlite_schema WHERE type = 'trigger' AND name = 'oar_session_owner_transition'").get()) {
        db.exec(`UPDATE oar_sessions SET owner_slot = NULL WHERE status = 'closed' AND owner_slot IS NOT NULL;
          CREATE TRIGGER oar_session_owner_transition AFTER UPDATE OF status ON oar_sessions
          WHEN (NEW.status = 'closed' AND NEW.owner_slot IS NOT NULL)
            OR (OLD.status = 'closed' AND NEW.status = 'open' AND NEW.owner_slot IS NULL)
          BEGIN
            -- An already-running v2 writer can resume a recordless legacy row.
            -- It owns no slot and cannot certify the new archive as complete.
            UPDATE oar_sessions SET owner_slot = NULL, archive_health = CASE
              WHEN NEW.status = 'open' AND json_extract(archive_health, '$.degraded') IS NOT 1 THEN NULL
              ELSE archive_health END
            WHERE session_key = NEW.session_key;
          END`);
      }
      db.exec("COMMIT;");
      this.db = db;
      return db;
    } catch (error) {
      db.close();
      throw error;
    }
  }

  // SQLite owns the lock for this connection's lifetime, including abrupt exits.
  // Reuse vacant slots so their count is bounded by simultaneous writers.
  private claimVacantSlot(slot: number): DatabaseSync | null {
    const file = `${this.dbPath}.owner-${slot}`;
    preparePrivateDatabase(file);
    const { driver } = sqliteAuthorityRuntime();
    const lock = new driver.DatabaseSync(file, { allowExtension: false });
    try {
      lock.exec("PRAGMA busy_timeout = 0; BEGIN IMMEDIATE");
    } catch (error) {
      lock.close();
      if ((error as { errcode?: number }).errcode === 5) return null; // SQLITE_BUSY
      throw error;
    }
    try {
      this.ensureOpen().prepare(`UPDATE oar_sessions SET status = 'closed', closed_at_ms = updated_at_ms
        WHERE status = 'open' AND owner_slot = ?`).run(slot);
      return lock;
    } catch (error) {
      lock.close();
      throw error;
    }
  }

  private writerSlot(): number {
    if (this.ownerLease) return this.ownerLease.slot;
    for (let slot = 0; ; slot++) {
      const lock = this.claimVacantSlot(slot);
      if (lock) {
        this.ownerLease = { slot, lock };
        return slot;
      }
    }
  }

  private reconcileOpenOwners(sessionKey?: string): void {
    const db = this.ensureOpen();
    const query = "SELECT DISTINCT owner_slot FROM oar_sessions WHERE status = 'open' AND owner_slot IS NOT NULL";
    const owners = sessionKey === undefined ? db.prepare(query).all()
      : db.prepare(query + " AND session_key = ?").all(sessionKey);
    for (const { owner_slot: slot } of owners) {
      if (typeof slot === "number" && slot !== this.ownerLease?.slot) this.claimVacantSlot(slot)?.close();
    }
  }

  private finalizeClose(): void {
    this.closeRequested = false;
    try {
      this.tryDrainPendingOnClose();
    } finally {
      this.stmtCache.clear();
      this.activeEpochs.clear();
      try {
        this.db?.close();
      } finally {
        this.db = null;
        this.ownerLease?.lock.close();
        this.ownerLease = null;
      }
    }
  }

  close(): void {
    this.cancelFlushTimer();
    if (this.flushing) {
      this.closeRequested = true;
      return;
    }
    try {
      this.flush();
    } finally {
      this.finalizeClose();
    }
  }

  upsertSession(params: {
    readonly sessionKey: string;
    readonly runtimeId: string;
    readonly nativeSessionId: string;
    readonly cwd: string;
    readonly permissionMode: string;
    readonly model?: string | null;
    readonly effort?: string | null;
    readonly serviceTier?: string | null;
    readonly openedAtMs?: number;
    readonly legacySessionId?: string | null;
    readonly openStream?: boolean;
  }): PersistenceHealth | null {
    this.flush();
    const db = this.ensureOpen();
    const now = Date.now();
    const opened = params.openedAtMs ?? now;
    const metadataOnly = params.legacySessionId != null && !params.openStream;
    const result = db.prepare(
      `INSERT INTO oar_sessions (
        session_key, runtime_id, native_session_id, cwd, permission_mode,
        model, effort, service_tier, status, opened_at_ms, updated_at_ms, closed_at_ms, legacy_session_id, owner_slot
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(session_key) DO UPDATE SET
        cwd = excluded.cwd,
        permission_mode = excluded.permission_mode,
        model = COALESCE(excluded.model, oar_sessions.model),
        effort = COALESCE(excluded.effort, oar_sessions.effort),
        service_tier = COALESCE(excluded.service_tier, oar_sessions.service_tier),
        status = CASE WHEN excluded.status = 'open' THEN 'open' ELSE oar_sessions.status END,
        owner_slot = CASE WHEN excluded.status = 'open' THEN excluded.owner_slot ELSE oar_sessions.owner_slot END,
        archive_health = CASE
          WHEN excluded.status <> 'open' THEN oar_sessions.archive_health
          WHEN json_extract(oar_sessions.archive_health, '$.degraded') = 0 THEN NULL
          ELSE COALESCE(oar_sessions.archive_health, ?) END,
        updated_at_ms = excluded.updated_at_ms,
        closed_at_ms = CASE WHEN excluded.status = 'open' THEN NULL ELSE oar_sessions.closed_at_ms END,
        legacy_session_id = COALESCE(excluded.legacy_session_id, oar_sessions.legacy_session_id)
      WHERE oar_sessions.runtime_id = excluded.runtime_id
        AND oar_sessions.native_session_id = excluded.native_session_id
        AND (excluded.status <> 'open' OR oar_sessions.status <> 'open' OR oar_sessions.owner_slot = excluded.owner_slot)
        AND (? = 0 OR (oar_sessions.legacy_session_id IS NOT NULL AND oar_sessions.status = 'closed' AND NOT EXISTS (
          SELECT 1 FROM oar_records WHERE session_key = excluded.session_key
        ))) RETURNING archive_health`,
    ).get(
      params.sessionKey,
      params.runtimeId,
      params.nativeSessionId,
      params.cwd,
      params.permissionMode,
      params.model ?? null,
      params.effort ?? null,
      params.serviceTier ?? null,
      metadataOnly ? "closed" : "open",
      opened,
      now,
      metadataOnly ? now : null,
      params.legacySessionId ?? null,
      metadataOnly ? null : this.writerSlot(),
      JSON.stringify({ degraded: null, failedRecordCount: null, failedRecordSeqs: [], lastError: null }),
      params.openStream ? 1 : 0,
    );
    if (!result) {
      throw new EffectRuntimeRequestError(
        `OAR session key '${params.sessionKey}' already belongs to a persisted stream`,
        "oar_session_exists",
      );
    }
    this.activeEpochs.delete(params.sessionKey);
    return typeof result.archive_health === "string" ? JSON.parse(result.archive_health) as PersistenceHealth : null;
  }

  savePersistenceFailure(sessionKey: string, health: PersistenceHealth): void {
    if (!this.flushing) this.flush();
    const db = this.ensureOpen();
    // Diagnostic health writes must fail fast on a locked DB instead of stalling another busy_timeout.
    db.exec("PRAGMA busy_timeout = 0;");
    try {
      db.prepare("UPDATE oar_sessions SET archive_health = ? WHERE session_key = ? AND owner_slot = ?")
        .run(JSON.stringify(health), sessionKey, this.ownerLease?.slot ?? null);
    } finally {
      try { db.exec(`PRAGMA busy_timeout = ${this.busyTimeoutMs};`); } catch { /* ignore */ }
    }
  }

  releaseFailedOpen(sessionKey: string, health: PersistenceHealth): boolean {
    this.flush();
    if (health.degraded === false) {
      // Only release a fresh placeholder owned by this writer. A legacy
      // identity, a replayed event, or a failure receipt is durable history.
      const result = this.ensureOpen().prepare(
        `DELETE FROM oar_sessions WHERE session_key = ? AND owner_slot = ? AND status = 'open'
         AND legacy_session_id IS NULL AND archive_health IS NULL AND NOT EXISTS (
           SELECT 1 FROM oar_records WHERE session_key = oar_sessions.session_key
         )`,
      ).run(sessionKey, this.ownerLease?.slot ?? null);
      if (result.changes) {
        this.activeEpochs.delete(sessionKey);
        return true;
      }
    }
    return this.markSessionClosed(sessionKey, Date.now(), health.degraded ? health : undefined);
  }

  markSessionClosed(sessionKey: string, closedAtMs = Date.now(), health?: PersistenceHealth): boolean {
    this.flush();
    const db = this.ensureOpen();
    const result = db.prepare(
      `UPDATE oar_sessions
       SET status = 'closed', updated_at_ms = ?, closed_at_ms = ?, archive_health = COALESCE(?, archive_health)
       WHERE session_key = ? AND owner_slot = ?`,
    ).run(closedAtMs, closedAtMs, health ? JSON.stringify(health) : null, sessionKey, this.ownerLease?.slot ?? null);
    if (result.changes) this.activeEpochs.delete(sessionKey);
    return Boolean(result.changes);
  }

  archiveHealth(sessionKey: string): PersistenceHealth | null {
    this.flush();
    const row = this.ensureOpen().prepare("SELECT archive_health FROM oar_sessions WHERE session_key = ?").get(sessionKey);
    return typeof row?.archive_health === "string" ? JSON.parse(row.archive_health) as PersistenceHealth : null;
  }

  activeStreamEpoch(sessionKey: string): number {
    this.flush();
    return this.resolveActiveEpoch(this.ensureOpen(), sessionKey);
  }

  epochCursorBase(sessionKey: string, streamEpoch: number): number {
    this.flush();
    if (streamEpoch <= 0) return 0;
    const { ranges } = this.epochRanges(sessionKey);
    let base = 0;
    for (const range of ranges) {
      if (range.streamEpoch >= streamEpoch) break;
      base = range.endCursor + 1;
    }
    return base;
  }

  advanceStreamEpoch(sessionKey: string): number {
    this.flush();
    const db = this.ensureOpen();
    if (this.ownerLease === null) {
      throw new Error(`OAR session '${sessionKey}' is not owned by this writer`);
    }
    const row = this.stmt(
      db,
      "UPDATE oar_sessions SET stream_epoch = stream_epoch + 1, updated_at_ms = ? WHERE session_key = ? AND owner_slot = ? RETURNING stream_epoch",
    ).get(Date.now(), sessionKey, this.ownerLease.slot);
    if (!row || typeof row.stream_epoch !== "number") {
      throw new Error(`OAR session '${sessionKey}' is not owned by this writer or does not exist`);
    }
    this.cacheActiveEpoch(sessionKey, row.stream_epoch);
    return row.stream_epoch;
  }

  appendRecord(sessionKey: string, nativeSessionId: string, record: RawEvent, options?: AppendRecordOptions): void {
    const db = this.ensureOpen();
    const now = Date.now();
    const encoded = JSON.stringify(record);
    const activeEpoch = this.resolveActiveEpoch(db, sessionKey);
    const streamEpoch = options?.streamEpoch ?? activeEpoch;
    if (streamEpoch < activeEpoch) {
      throw new Error("OAR record stream_epoch precedes the active session epoch");
    }
    if (streamEpoch > activeEpoch) {
      throw new Error("OAR record stream_epoch exceeds the active session epoch");
    }
    const key = this.pendingKey(sessionKey, streamEpoch, record.seq);
    const pendingEncoded = this.pendingByKey.get(key);
    if (pendingEncoded !== undefined) {
      if (pendingEncoded === encoded) return;
      throw new Error("OAR record conflicts with the persisted stream");
    }
    const buffered = options?.buffered === true && this.flushIntervalMs > 0;
    const item: PendingRecord = {
      sessionKey,
      nativeSessionId,
      streamEpoch,
      seq: record.seq,
      kind: record.kind,
      encoded,
      recordedAtMs: now,
    };
    if (this.flushing) {
      // Preserve FIFO ordering across re-entrant calls from flush error listeners.
      // Outer flush() loop will drain this queue and schedule a timer if aborted.
      this.pendingRecords.push(item);
      this.pendingByKey.set(key, encoded);
      return;
    }
    if (!buffered) {
      // Preserve synchronous error/conflict semantics for direct callers and lifecycle events.
      if (this.pendingRecords.length > 0) this.flush();
      this.writeSingleRecord(db, item);
      return;
    }
    this.pendingRecords.push(item);
    this.pendingByKey.set(key, encoded);
    if (this.pendingRecords.length >= this.maxBatchSize) {
      this.flush();
    } else {
      this.scheduleFlush();
    }
  }

  getSession(sessionKey: string): PersistedOarSession | null {
    this.flush();
    const db = this.ensureOpen();
    this.reconcileOpenOwners(sessionKey);
    const row = db
      .prepare(
        `SELECT ${SESSION_FIELDS}
         FROM oar_sessions
         WHERE session_key = ?`,
      )
      .get(sessionKey) as PersistedOarSession | undefined;
    return row ?? null;
  }

  listSessions(options: { readonly limit?: number; readonly status?: PersistedOarSession["status"] } = {}): readonly PersistedOarSession[] {
    this.flush();
    const db = this.ensureOpen();
    const bounded = Math.max(1, Math.min(500, options.limit ?? 100));
    this.reconcileOpenOwners();
    if (options.status) {
      return db
        .prepare(
          `SELECT * FROM (SELECT ${SESSION_FIELDS} FROM oar_sessions)
           WHERE status = ? ORDER BY updated_at_ms DESC LIMIT ?`,
        )
        .all(options.status, bounded) as unknown as PersistedOarSession[];
    }
    return db
      .prepare(
        `SELECT ${SESSION_FIELDS}
         FROM oar_sessions
         ORDER BY updated_at_ms DESC
         LIMIT ?`,
      )
      .all(bounded) as unknown as PersistedOarSession[];
  }

  private epochRanges(sessionKey: string): { readonly ranges: readonly EpochRange[]; readonly lastSeq: number } {
    const db = this.ensureOpen();
    const rows = this.stmt(
      db,
      `SELECT stream_epoch, MAX(seq) AS max_seq
       FROM oar_records
       WHERE session_key = ?
       GROUP BY stream_epoch
       ORDER BY stream_epoch`,
    ).all(sessionKey);
    const ranges: EpochRange[] = [];
    let nextBase = 0;
    for (const row of rows) {
      if (typeof row.stream_epoch !== "number" || typeof row.max_seq !== "number" || row.max_seq < 0) continue;
      const base = nextBase;
      const endCursor = base + row.max_seq;
      ranges.push({ streamEpoch: row.stream_epoch, base, maxSeq: row.max_seq, endCursor });
      nextBase = endCursor + 1;
    }
    const lastSeq = ranges.length > 0 ? ranges[ranges.length - 1]!.endCursor : -1;
    return { ranges, lastSeq };
  }

  lastRecordSeq(sessionKey: string): number {
    this.flush();
    return this.epochRanges(sessionKey).lastSeq;
  }

  private *recordEntriesFromRanges(
    sessionKey: string,
    ranges: readonly EpochRange[],
    afterSeq: number,
    lastSeq: number,
  ): Iterable<{ readonly cursor: number; readonly recordJson: string }> {
    const db = this.ensureOpen();
    // Fresh statement per generator so interleaved iterators never invalidate each other.
    const stmt = db.prepare(
      "SELECT seq, record_json FROM oar_records WHERE session_key = ? AND stream_epoch = ? AND seq > ? AND seq <= ? ORDER BY seq",
    );
    for (const range of ranges) {
      if (range.endCursor <= afterSeq) continue;
      if (range.base > lastSeq) break;
      const minSeq = afterSeq - range.base;
      const maxSeq = Math.min(range.maxSeq, lastSeq - range.base);
      const rows = stmt.iterate(sessionKey, range.streamEpoch, minSeq, maxSeq);
      for (const row of rows) {
        yield { cursor: range.base + (row.seq as number), recordJson: row.record_json as string };
      }
    }
  }

  recordEntriesBetween(
    sessionKey: string,
    afterSeq: number,
    lastSeq: number,
  ): Iterable<{ readonly cursor: number; readonly recordJson: string }> {
    this.flush();
    const { ranges } = this.epochRanges(sessionKey);
    const self = this;
    return (function* () {
      yield* self.recordEntriesFromRanges(sessionKey, ranges, afterSeq, lastSeq);
    })();
  }

  recordJsonBetween(sessionKey: string, afterSeq: number, lastSeq: number): Iterable<string> {
    this.flush();
    const { ranges } = this.epochRanges(sessionKey);
    const self = this;
    return (function* () {
      for (const entry of self.recordEntriesFromRanges(sessionKey, ranges, afterSeq, lastSeq)) {
        yield entry.recordJson;
      }
    })();
  }

  readRecords(
    sessionKey: string,
    options: { readonly afterSeq?: number; readonly limit?: number; readonly maxBytes?: number; readonly maxSeq?: number } = {},
  ) {
    this.flush();
    const { ranges, lastSeq: computedLastSeq } = this.epochRanges(sessionKey);
    const lastSeq = options.maxSeq !== undefined ? Math.min(computedLastSeq, options.maxSeq) : computedLastSeq;
    const afterSeq = options.afterSeq ?? -1;
    const limit = Math.max(1, Math.min(2_000, options.limit ?? 500));
    const maxBytes = options.maxBytes ?? Infinity;
    if (ranges.length <= 1 && (ranges.length === 0 || ranges[0]!.base === 0)) {
      const rows = this.recordEntriesFromRanges(sessionKey, ranges, afterSeq, lastSeq);
      const jsonRows = (function* () {
        for (const entry of rows) yield entry.recordJson;
      })();
      const { page, usedBytes } = oarRecordPageWithBytes(jsonRows, lastSeq, limit, maxBytes);
      return { lastSeq, ...page, usedBytes };
    }
    const records: RawEvent[] = [];
    let usedBytes = 2;
    let remaining = maxBytes;
    let lastCursor: number | null = null;
    for (const entry of this.recordEntriesFromRanges(sessionKey, ranges, afterSeq, lastSeq)) {
      if (Number.isFinite(remaining)) {
        const size = Buffer.byteLength(entry.recordJson) + 1;
        if (size > remaining) {
          if (records.length) break;
          throw new EffectRuntimeRequestError("One OAR record cannot fit in the requested response", "response_too_large");
        }
        remaining -= size;
        usedBytes += size;
      }
      records.push(JSON.parse(entry.recordJson) as RawEvent);
      lastCursor = entry.cursor;
      if (records.length >= limit) break;
    }
    return {
      lastSeq,
      records,
      next_after_seq: lastCursor !== null && lastCursor < lastSeq ? lastCursor : null,
      usedBytes,
    };
  }

  *recordsThrough(sessionKey: string, lastSeq: number): Iterable<RawEvent> {
    for (const json of this.recordJsonBetween(sessionKey, -1, lastSeq)) yield JSON.parse(json) as RawEvent;
  }

  readLegacySessionMetadata(sessionKey: string, legacyRoot: string): {
    readonly upstreamThreadId: string | null;
    readonly session: Record<string, unknown>;
  } | null {
    if (!safeOpaqueSessionId(sessionKey)) {
      return null;
    }
    const sessionPath = path.join(legacyRoot, sessionKey, "session.json");
    let parsed: Record<string, unknown>;
    try {
      const raw = JSON.parse(readFileSync(sessionPath, "utf8")) as unknown;
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
      parsed = raw as Record<string, unknown>;
    } catch {
      return null;
    }
    if (parsed.schema_version !== CHAT_SESSION_STATE_SCHEMA && parsed.schema_version !== LEGACY_CHAT_SESSION_SCHEMA) {
      return null;
    }
    const upstreamThreadId =
      typeof parsed.upstream_thread_id === "string" && parsed.upstream_thread_id.trim()
        ? parsed.upstream_thread_id.trim()
        : null;
    return { upstreamThreadId, session: parsed };
  }

  /**
   * Dual-Read helper: reads from `sessions.sqlite` first; when absent and a
   * matching legacy `~/.loopx/chat/sessions/<sessionKey>/session.json` exists,
   * returns a read-only projection so historical JSONL conversations remain
   * readable and resumable without migration downtime.
   */
  readSessionWithLegacyFallback(
    sessionKey: string,
    options: {
      readonly legacyChatSessionsDir?: string;
      readonly afterSeq?: number;
      readonly limit?: number;
      readonly legacyOffset?: number;
      readonly persistence?: DualReadSessionResult["persistence"];
    } = {},
  ): DualReadSessionResult | null {
    const { legacyChatSessionsDir: legacyRoot, legacyOffset } = options;
    const offset = legacyOffset ?? 0;
    if (!Number.isSafeInteger(offset) || offset < 0) {
      throw new EffectRuntimeRequestError("legacy_offset must be a nonnegative byte offset", "invalid_request");
    }
    this.flush();
    const sqlite = this.getSession(sessionKey);
    const old = !sqlite && legacyRoot ? this.readLegacySessionMetadata(sessionKey, legacyRoot) : null;
    if (!sqlite && !old) return null;
    const legacyId = sqlite ? sqlite.legacy_session_id : sessionKey;
    const base = {
      schema_version: OAR_SESSIONS_SQLITE_SCHEMA,
      source: sqlite ? "sqlite" : "legacy_jsonl",
      session_key: sessionKey,
      resumable_thread_id: sqlite ? sqlite.native_session_id : old!.upstreamThreadId,
      session: sqlite ? { ...sqlite } : old!.session,
      ...(sqlite && options.persistence ? { persistence: options.persistence } : {}),
    } as const;
    const budget = remainingOarRecordBytes(base);
    const paged = sqlite && legacyOffset === undefined
      ? this.readRecords(sessionKey, { ...options, maxBytes: budget })
      : { records: [] as RawEvent[], next_after_seq: null, usedBytes: 2 };
    const { records, next_after_seq, usedBytes } = paged;
    // Only the initial mixed page carries both histories. Each cursor then
    // advances its own stream without replaying the other stream's first page.
    const includeLegacy = !sqlite || legacyOffset !== undefined || (options.afterSeq ?? -1) < 0;
    const legacy = includeLegacy && legacyRoot && legacyId && safeOpaqueSessionId(legacyId)
      ? readLegacyPage(path.join(legacyRoot, legacyId, "messages.jsonl"), offset,
        Math.max(1, Math.min(2000, options.limit ?? 500)),
        Math.max(0, budget - usedBytes), records.length > 0)
      : { legacy_messages: [], next_legacy_offset: null };
    return { ...base, records, next_after_seq, ...legacy };
  }

  /**
   * Single-Write upgrade: import metadata from a legacy JSONL chat session into
   * `sessions.sqlite` when resuming so subsequent turns write exclusively to SQLite.
   */
  importLegacySessionMetadata(
    sessionKey: string,
    options: {
      readonly legacyChatSessionsDir: string;
      readonly runtimeId: string;
      readonly cwd: string;
      readonly permissionMode?: string;
    },
  ): PersistedOarSession | null {
    const saved = this.getSession(sessionKey);
    if (saved) return saved;
    const legacy = this.readLegacySessionMetadata(sessionKey, options.legacyChatSessionsDir);
    if (!legacy?.upstreamThreadId) return null;
    const nativeSessionId = legacy.upstreamThreadId;
    const model =
      typeof legacy.session.agent_model_id === "string" && legacy.session.agent_model_id.trim()
        ? legacy.session.agent_model_id.trim()
        : null;
    const effort =
      typeof legacy.session.agent_reasoning_effort === "string" && legacy.session.agent_reasoning_effort.trim()
        ? legacy.session.agent_reasoning_effort.trim()
        : null;
    this.upsertSession({
      sessionKey,
      runtimeId: options.runtimeId,
      nativeSessionId,
      cwd: options.cwd,
      permissionMode: options.permissionMode ?? "read_only",
      model,
      effort,
      legacySessionId: sessionKey,
    });
    return this.getSession(sessionKey);
  }
}
