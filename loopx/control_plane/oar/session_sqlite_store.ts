/**
 * Independent WAL SQLite store (`sessions.sqlite`) for OAR session metadata,
 * redacted `RecordEnvelope` streams, steering reservations, and dual-read
 * compatibility with legacy `~/.loopx/chat/sessions/` JSONL transcripts.
 *
 * Strictly isolated from `authority-*.sqlite` so SQLite Authority v2 commit
 * proof chains and migrations remain 100% untouched.
 */
import { randomUUID } from "node:crypto";
import { chmodSync, closeSync, fstatSync, lstatSync, mkdirSync, openSync, readFileSync, readSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { DatabaseSync } from "node:sqlite";
import type { RawEvent } from "@botiverse/oar";

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { sqliteAuthorityRuntime } from "../coordination/sqlite_runtime.ts";

export const OAR_SESSIONS_SQLITE_SCHEMA = "loopx_oar_sessions_sqlite_v1";
const CHAT_SESSION_STATE_SCHEMA = "loopx_chat_session_state_v1";
const LEGACY_CHAT_SESSION_SCHEMA = "loopx_chat_session_v1";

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

export interface PersistedSteeringReservation {
  readonly reservation_id: string;
  readonly session_key: string;
  readonly input_id: string | null;
  readonly expected_turn_id: string | null;
  readonly status: "pending" | "steered" | "queued" | "rejected";
  readonly created_at_ms: number;
  readonly settled_at_ms: number | null;
}

export interface DualReadSessionResult {
  readonly schema_version: typeof OAR_SESSIONS_SQLITE_SCHEMA;
  readonly source: "sqlite" | "legacy_jsonl";
  readonly session_key: string;
  readonly resumable_thread_id: string | null;
  readonly session: Record<string, unknown>;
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
      if ((info.mode & 0o777) !== 0o600) chmodSync(file, 0o600);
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
  seq INTEGER NOT NULL,
  native_session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  record_json TEXT NOT NULL,
  recorded_at_ms INTEGER NOT NULL,
  PRIMARY KEY (session_key, seq)
);
CREATE INDEX IF NOT EXISTS idx_oar_records_session_seq ON oar_records(session_key, seq);

CREATE TABLE IF NOT EXISTS oar_steering_reservations (
  reservation_id TEXT PRIMARY KEY,
  session_key TEXT NOT NULL,
  input_id TEXT,
  expected_turn_id TEXT,
  status TEXT NOT NULL CHECK(status IN ('pending', 'steered', 'queued', 'rejected')),
  created_at_ms INTEGER NOT NULL,
  settled_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_oar_steering_session ON oar_steering_reservations(session_key, created_at_ms DESC);
`;

function safeOpaqueSessionId(sessionKey: string): boolean {
  return sessionKey !== "." && sessionKey !== ".." && /^[A-Za-z0-9._-]{1,160}$/u.test(sessionKey);
}

// Leave envelope space below the Python client's 16 MiB NDJSON frame limit.
const ARCHIVE_RESPONSE_BUDGET = 16 * 1024 * 1024 - 1024;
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
        if (next - rowStart > ARCHIVE_RESPONSE_BUDGET) {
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

export class OarSessionSqliteStore {
  readonly dbPath: string;
  private db: DatabaseSync | null = null;
  private ownerLease: { slot: number; lock: DatabaseSync } | null = null;

  constructor(dbPath: string) {
    this.dbPath = path.resolve(dbPath);
  }

  private ensureOpen(): DatabaseSync {
    if (this.db !== null) return this.db;
    const { driver } = sqliteAuthorityRuntime();
    preparePrivateDatabase(this.dbPath);
    const db = new driver.DatabaseSync(this.dbPath);
    try {
      db.exec("PRAGMA busy_timeout = 5000;");
      db.exec("PRAGMA journal_mode = WAL;");
      db.exec("PRAGMA synchronous = NORMAL;");
      db.exec("PRAGMA foreign_keys = ON;");
      db.exec("BEGIN IMMEDIATE;");
      const version = db.prepare("PRAGMA user_version").get()?.user_version;
      if (version !== 0 && version !== 1 && version !== 2 && version !== 3) {
        throw new Error(`Unsupported OAR session database version: ${String(version)}`);
      }
      db.exec(SCHEMA_DDL);
      if (version === 1) {
        // Older metadata imports marked sessions open without attaching an OAR stream.
        db.exec(`UPDATE oar_sessions SET status = 'closed', closed_at_ms = updated_at_ms
          WHERE legacy_session_id IS NOT NULL AND status = 'open'
            AND NOT EXISTS (SELECT 1 FROM oar_records WHERE session_key = oar_sessions.session_key)`);
      }
      if (version !== 3) {
        const columns = db.prepare("PRAGMA table_info(oar_sessions)").all().map(row => row.name);
        if (!columns.includes("owner_slot")) db.exec("ALTER TABLE oar_sessions ADD COLUMN owner_slot INTEGER");
        if (!columns.includes("archive_health")) db.exec("ALTER TABLE oar_sessions ADD COLUMN archive_health TEXT");
        db.exec("CREATE INDEX IF NOT EXISTS idx_oar_open_owner ON oar_sessions(owner_slot) WHERE status = 'open'");
        db.exec("PRAGMA user_version = 3;");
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
    const lock = new driver.DatabaseSync(file);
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

  close(): void {
    try {
      this.db?.close();
    } finally {
      this.db = null;
      this.ownerLease?.lock.close();
      this.ownerLease = null;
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
    return typeof result.archive_health === "string" ? JSON.parse(result.archive_health) as PersistenceHealth : null;
  }

  savePersistenceFailure(sessionKey: string, health: PersistenceHealth): void {
    this.ensureOpen().prepare("UPDATE oar_sessions SET archive_health = ? WHERE session_key = ? AND owner_slot = ?")
      .run(JSON.stringify(health), sessionKey, this.ownerLease?.slot ?? null);
  }

  markSessionClosed(sessionKey: string, closedAtMs = Date.now(), health?: PersistenceHealth): boolean {
    const db = this.ensureOpen();
    const result = db.prepare(
      `UPDATE oar_sessions
       SET status = 'closed', updated_at_ms = ?, closed_at_ms = ?, archive_health = COALESCE(?, archive_health)
       WHERE session_key = ? AND owner_slot = ?`,
    ).run(closedAtMs, closedAtMs, health ? JSON.stringify(health) : null, sessionKey, this.ownerLease?.slot ?? null);
    return Boolean(result.changes);
  }

  archiveHealth(sessionKey: string): PersistenceHealth | null {
    const row = this.ensureOpen().prepare("SELECT archive_health FROM oar_sessions WHERE session_key = ?").get(sessionKey);
    return typeof row?.archive_health === "string" ? JSON.parse(row.archive_health) as PersistenceHealth : null;
  }

  appendRecord(sessionKey: string, nativeSessionId: string, record: RawEvent): void {
    const db = this.ensureOpen();
    const now = Date.now();
    const encoded = JSON.stringify(record);
    const inserted = db.prepare(
      `INSERT INTO oar_records (session_key, seq, native_session_id, kind, record_json, recorded_at_ms)
       SELECT session_key, ?, native_session_id, ?, ?, ? FROM oar_sessions
       WHERE session_key = ? AND native_session_id = ?
       ON CONFLICT(session_key, seq) DO NOTHING`,
    ).run(record.seq, record.kind, encoded, now, sessionKey, nativeSessionId);
    if (!inserted.changes) {
      const existing = db.prepare(
        "SELECT record_json FROM oar_records WHERE session_key = ? AND seq = ? AND native_session_id = ?",
      ).get(sessionKey, record.seq, nativeSessionId);
      if (existing?.record_json === encoded) return;
      throw new Error("OAR record conflicts with the persisted stream");
    }
    db.prepare(`UPDATE oar_sessions SET updated_at_ms = ? WHERE session_key = ?`).run(
      now,
      sessionKey,
    );
  }

  createSteeringReservation(params: {
    readonly sessionKey: string;
    readonly inputId?: string | null;
    readonly expectedTurnId?: string | null;
  }): string {
    const db = this.ensureOpen();
    const reservationId = `steer_${randomUUID().replaceAll("-", "")}`;
    db.prepare(
      `INSERT INTO oar_steering_reservations (
        reservation_id, session_key, input_id, expected_turn_id, status, created_at_ms, settled_at_ms
      ) VALUES (?, ?, ?, ?, 'pending', ?, NULL)`,
    ).run(
      reservationId,
      params.sessionKey,
      params.inputId ?? null,
      params.expectedTurnId ?? null,
      Date.now(),
    );
    return reservationId;
  }

  settleSteeringReservation(
    reservationId: string,
    status: "steered" | "queued" | "rejected",
  ): void {
    const db = this.ensureOpen();
    db.prepare(
      `UPDATE oar_steering_reservations
       SET status = ?, settled_at_ms = ?
       WHERE reservation_id = ?`,
    ).run(status, Date.now(), reservationId);
  }

  listSteeringReservations(sessionKey: string, limit = 100): readonly PersistedSteeringReservation[] {
    const db = this.ensureOpen();
    const bounded = Math.max(1, Math.min(500, limit));
    const rows = db
      .prepare(
        `SELECT reservation_id, session_key, input_id, expected_turn_id, status, created_at_ms, settled_at_ms
         FROM oar_steering_reservations
         WHERE session_key = ?
         ORDER BY created_at_ms DESC
         LIMIT ?`,
      )
      .all(sessionKey, bounded) as unknown as PersistedSteeringReservation[];
    return rows;
  }

  getSession(sessionKey: string): PersistedOarSession | null {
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

  readRecords(
    sessionKey: string,
    options: { readonly afterSeq?: number; readonly limit?: number; readonly maxBytes?: number } = {},
  ): { readonly records: readonly RawEvent[]; readonly lastSeq: number } {
    const db = this.ensureOpen();
    const afterSeq = options.afterSeq ?? -1;
    const bounded = Math.max(1, Math.min(2_000, options.limit ?? 500));
    const rows = db
      .prepare(
        `SELECT seq, record_json
         FROM oar_records
         WHERE session_key = ? AND seq > ?
         ORDER BY seq ASC
         LIMIT ?`,
      )
      .iterate(sessionKey, afterSeq, bounded);
    const lastRow = db
      .prepare(`SELECT MAX(seq) AS max_seq FROM oar_records WHERE session_key = ?`)
      .get(sessionKey) as { readonly max_seq?: number | null } | undefined;
    const records: RawEvent[] = [];
    let bytesLeft = options.maxBytes ?? Infinity;
    for (const row of rows) {
      const json = row.record_json as string;
      if (options.maxBytes !== undefined) {
        const size = Buffer.byteLength(json) + 1;
        if (bytesLeft < size) {
          if (records.length) break;
          throw new EffectRuntimeRequestError("One archived record exceeds the OAR response limit", "response_too_large");
        }
        bytesLeft -= size;
      }
      records.push(JSON.parse(json) as RawEvent);
    }
    return {
      records,
      lastSeq: typeof lastRow?.max_seq === "number" ? lastRow.max_seq : -1,
    };
  }

  *recordsThrough(sessionKey: string, lastSeq: number): Iterable<RawEvent> {
    const rows = this.ensureOpen().prepare(
      "SELECT record_json FROM oar_records WHERE session_key = ? AND seq <= ? ORDER BY seq",
    ).iterate(sessionKey, lastSeq);
    for (const row of rows) yield JSON.parse(row.record_json as string) as RawEvent;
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
    options: { readonly legacyChatSessionsDir?: string; readonly afterSeq?: number; readonly limit?: number; readonly legacyOffset?: number } = {},
  ): DualReadSessionResult | null {
    const { legacyChatSessionsDir: legacyRoot, legacyOffset } = options;
    const offset = legacyOffset ?? 0;
    if (!Number.isSafeInteger(offset) || offset < 0) {
      throw new EffectRuntimeRequestError("legacy_offset must be a nonnegative byte offset", "invalid_request");
    }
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
    } as const;
    const budget = ARCHIVE_RESPONSE_BUDGET - Buffer.byteLength(JSON.stringify(base));
    if (budget <= 0) throw new EffectRuntimeRequestError("Archived session metadata exceeds the OAR response limit", "response_too_large");
    const { records, lastSeq } = sqlite && legacyOffset === undefined
      ? this.readRecords(sessionKey, { ...options, maxBytes: budget }) : { records: [], lastSeq: -1 };
    const lastReturned = records.at(-1);
    const next_after_seq = lastReturned && lastReturned.seq < lastSeq ? lastReturned.seq : null;
    // Only the initial mixed page carries both histories. Each cursor then
    // advances its own stream without replaying the other stream's first page.
    const includeLegacy = !sqlite || legacyOffset !== undefined || (options.afterSeq ?? -1) < 0;
    const legacy = includeLegacy && legacyRoot && legacyId && safeOpaqueSessionId(legacyId)
      ? readLegacyPage(path.join(legacyRoot, legacyId, "messages.jsonl"), offset,
        Math.max(1, Math.min(2000, options.limit ?? 500)),
        budget - Buffer.byteLength(JSON.stringify(records)), records.length > 0)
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
