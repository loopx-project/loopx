/** Read committed peer messages and record local delivery against their result rows. */
import queries from "./peer_message_queries.json" with {type: "json"};
import {AsyncLocalStorage} from "node:async_hooks";
import {lstatSync} from "node:fs";
import {basename, dirname, join} from "node:path";
import sqlite, {type DatabaseSync} from "node:sqlite";
import {
  SqliteHardeningError,
  type VerifiedSqliteTarget,
  applyReadOnlySqlitePragmas,
  applyWritableSqlitePragmas,
  assertRegularSqliteFile,
  ensurePrivateSqliteModes,
  sqliteNonCreatingWriteLocation,
  validateSqliteFilePath,
  verifyOpenedSqliteTarget,
} from "../coordination/sqlite_file_hardening.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {
  EffectRuntimePermanentIOError,
  EffectRuntimeRequestError,
  EffectRuntimeTransientIOError,
} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import type {JsonObject} from "../effect_program.ts";

type MailboxConnection = {db: DatabaseSync; version: number; writerConfigured: boolean};
const readers = new AsyncLocalStorage<MailboxConnection | null>();
const CANDIDATE_BATCH_SIZE = 128;
const SQLITE_BUSY = 5;
const SQLITE_IOERR = 10;
const SQLITE_CORRUPT = 11;
const SQLITE_FULL = 13;
const SQLITE_CANTOPEN = 14;
const SQLITE_NOTADB = 26;
const SQLITE_READONLY_ROLLBACK = 776;

function sqliteErrorCode(error: unknown): number | null {
  if (typeof error !== "object" || error === null) return null;
  const {code, errcode} = error as {code?: unknown; errcode?: unknown};
  return code === "ERR_SQLITE_ERROR" && typeof errcode === "number" ? errcode : null;
}

export function isPeerMailboxBusy(error: unknown): boolean {
  return ((sqliteErrorCode(error) ?? 0) & 0xff) === SQLITE_BUSY;
}

function rethrowMailboxError(error: unknown, opening = false): never {
  const code = (sqliteErrorCode(error) ?? 0) & 0xff;
  if (code === SQLITE_CORRUPT || code === SQLITE_NOTADB) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox database is damaged. Restore the existing mailbox and retry the same operation.",
      "io_failure",
    );
  }
  if (opening && (code === SQLITE_CANTOPEN || (error instanceof SqliteHardeningError && error.code === "ENOENT"))) {
    throw unavailableMailbox(error instanceof SqliteHardeningError ? " (ENOENT)" : "");
  }
  if (code === SQLITE_BUSY) {
    throw new EffectRuntimeTransientIOError("Peer mailbox database is busy (SQLITE_BUSY). Retry the same Inbox operation.", "io_busy");
  }
  if (code === SQLITE_FULL) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox storage is full. Free disk space and retry the same Inbox operation.", "io_space_exhausted",
    );
  }
  if (error instanceof SqliteHardeningError && error.code === "ENOTREGULAR") {
    throw new EffectRuntimePermanentIOError(
      `${error.message}. Check disk space and storage access, then retry.`, "io_failure",
    );
  }
  if (code === SQLITE_CANTOPEN || code === SQLITE_IOERR) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox storage could not complete this Inbox operation. Check disk space and storage access, then retry.",
      "io_failure",
    );
  }
  throw error;
}

function unavailableMailbox(detail = ""): EffectRuntimePermanentIOError {
  return new EffectRuntimePermanentIOError(
    `Peer mailbox database cannot be opened${detail}. Restore the existing database or its access and retry the same operation.`,
    "io_failure",
  );
}

function openMailbox(dbPath: string, writable: boolean): {db: DatabaseSync; target: VerifiedSqliteTarget} {
  let db: DatabaseSync | undefined;
  try {
    const preOpen = assertRegularSqliteFile(dbPath, "peer mailbox database");
    // Encode the native Windows path to preserve the extended-length prefix.
    const location = !writable ? dbPath : process.platform === "win32"
      ? `file:${encodeURIComponent(dbPath)}?mode=rw`
      : sqliteNonCreatingWriteLocation(dbPath);
    db = new sqlite.DatabaseSync(location, {readOnly: !writable, allowExtension: false});
    const target = verifyOpenedSqliteTarget(db, dbPath, preOpen, "peer mailbox database");
    return {db, target};
  } catch (error) {
    db?.close();
    rethrowMailboxError(error, true);
  }
}

function readMailboxVersion(db: DatabaseSync, dbPath: string, writable: boolean): number {
  try {
    return Number(db.prepare("PRAGMA user_version").get()?.user_version);
  } catch (error) {
    if (writable || sqliteErrorCode(error) !== SQLITE_READONLY_ROLLBACK) throw error;
    // Only journal recovery uses a writable handle. The caller's read stays read-only.
    const {db: recovery, target} = openMailbox(dbPath, true);
    try {
      applyWritableSqlitePragmas(recovery);
      recovery.exec("PRAGMA busy_timeout=0");
      ensurePrivateSqliteModes(target, "peer mailbox database");
      const version = Number(recovery.prepare("PRAGMA user_version").get()?.user_version);
      ensurePrivateSqliteModes(target, "peer mailbox database", {allowSidecarCleanup: true});
      return version;
    } finally { recovery.close(); }
  }
}

export async function withPeerMailbox<T>(root: string, writable: boolean, read: () => Promise<T>): Promise<T> {
  const resolvedRoot = validateSqliteFilePath(root, "peer mailbox root");
  const folder = join(resolvedRoot, "peer-mailbox-v1");
  const folderStat = lstatSync(folder, {bigint: true, throwIfNoEntry: false});
  if (!folderStat) {
    if (!lstatSync(`${folder}.initialized`, {throwIfNoEntry: false})) return readers.run(null, read);
    throw unavailableMailbox();
  }
  if (folderStat.isSymbolicLink() || !folderStat.isDirectory()) {
    throw new SqliteHardeningError(
      "peer mailbox directory must be a regular directory (symlinks are not permitted)",
      "symlink",
      folderStat.isSymbolicLink() ? "ELOOP" : "ENOTDIR",
    );
  }
  const dbPath = join(folder, "messages.sqlite3");
  const {db, target} = openMailbox(dbPath, writable);
  try {
    if (writable) {
      applyWritableSqlitePragmas(db, {deferFullSynchronization: true});
      ensurePrivateSqliteModes(target, "peer mailbox database");
    } else {
      applyReadOnlySqlitePragmas(db);
    }
    // The caller retries database contention after releasing the Goal fence.
    db.exec("PRAGMA busy_timeout=0");
    const version = readMailboxVersion(db, dbPath, writable);
    const result = await readers.run({db, version, writerConfigured: false}, read);
    if (writable) {
      ensurePrivateSqliteModes(target, "peer mailbox database", {allowSidecarCleanup: true});
    }
    return result;
  } catch (error) {
    rethrowMailboxError(error);
  } finally { db.close(); }
}

export function peerResultNames(folder: string): string[] {
  const db = readers.getStore()?.db;
  return db?.prepare(queries.resultKeys).all(basename(folder)).map(row => String(row.id) + ".json") ?? [];
}

function* mergeCandidatePages(fileIds: Iterable<string>, start: string,
    fetch: (cursor: string, first: boolean) => string[]): Generator<string> {
  const files = fileIds[Symbol.iterator]();
  let file = files.next();
  let cursor = start, first = true;
  while (true) {
    const page = fetch(cursor, first);
    if (!page.length) break;
    first = false;
    for (const id of page) {
      while (!file.done && file.value < id) { yield file.value; file = files.next(); }
      if (!file.done && file.value === id) file = files.next();
      yield id;
      cursor = id;
    }
  }
  while (!file.done) { yield file.value; file = files.next(); }
}

/** Read the cursor's own operation first because it may contain further results. */
export function* peerReturnCandidates(folder: string, after: string, fileIds: string[]): Generator<string> {
  const db = readers.getStore()?.db;
  if (!db) { yield* fileIds; return; }
  const scope = basename(folder);
  const query = (bound: ">=" | ">") => db.prepare(`
    SELECT DISTINCT operation AS id FROM results
    WHERE recipient_scope=? AND operation ${bound} ? AND consumed IS NULL ORDER BY operation LIMIT ?`);
  const initial = query(">="), following = query(">");
  yield* mergeCandidatePages(fileIds, after, (cursor, first) =>
    (first ? initial : following).all(scope, cursor, CANDIDATE_BATCH_SIZE).map(row => String(row.id)));
}

/** Merge unverified File addresses with a SQLite keyset scan of the requested view. */
export function* peerRequestCandidates(folder: string, after: string, fileIds: string[],
    view: "inbox" | "agenda" | "attention"): Generator<string> {
  const reader = readers.getStore();
  if (!reader) { yield* fileIds; return; }
  const {db, version} = reader;
  const scope = basename(folder), outgoing = basename(dirname(folder)) === "peer-operations";
  const key = outgoing ? "operation" : "request_id";
  const address = outgoing ? "sender_scope" : "receiver_scope";
  const settled = view === "inbox" ? (version >= 1 ? "receiver_settled" : null)
    : version >= (view === "attention" ? 3 : 2) ? "agenda_settled" : null;
  const pending = db.prepare(`SELECT ${key} AS id FROM requests WHERE ${address}=? AND ${key}>?
    ${settled ? `AND ${settled}=0` : ""} ORDER BY ${key} LIMIT ?`);
  // Probe legacy filenames by their addresses. Repeatedly scanning the whole
  // receiver/sender history here would defeat the pending index.
  const hidden = settled && view !== "attention" ? db.prepare(`SELECT ${key} AS id FROM json_each(?) CROSS JOIN requests
    ON ${key}=json_each.value WHERE ${address}=? AND ${settled}=1`) : null;

  function* legacy(): Generator<string> {
    for (let offset = 0; offset < fileIds.length; offset += CANDIDATE_BATCH_SIZE) {
      const batch = fileIds.slice(offset, offset + CANDIDATE_BATCH_SIZE);
      const archived = new Set(hidden?.all(JSON.stringify(batch), scope).map(row => row.id));
      for (const id of batch) if (!archived.has(id)) yield id;
    }
  }

  yield* mergeCandidatePages(legacy(), after, cursor =>
    pending.all(scope, cursor, CANDIDATE_BATCH_SIZE).map(row => String(row.id)));
}

export function peerMessage(path: string): JsonObject | null {
  const reader = readers.getStore();
  if (!reader) return null;
  const {db, version} = reader;
  const folder = dirname(path), lane = basename(dirname(folder)), key = basename(path, ".json");
  const receipt = lane === "replies" && /^(conclusion(?:-[0-9]{8})?)\.(consumed|delivery)$/.exec(key);
  const decision = version >= 1 && basename(folder) === "decisions" && BARE_SHA256_PATTERN.test(key);
  const sql = decision ? queries.receiverDecision : lane === "entries" ? queries.receiver
    : receipt ? (receipt[2] === "consumed" ? queries.consumption : version >= 3 ? queries.delivery : null)
    : lane === "peer-operations" ? queries.operation
    : lane === "replies" && /^conclusion(?:-[0-9]{8})?$/.test(key)
      ? queries.result : null;
  if (!sql) return null;
  const statement = db.prepare(sql);
  const row = decision ? statement.get(key)
    : statement.get(basename(folder), receipt ? receipt[1] : key);
  if (!row) return null;
  const message = decodeMessage(row.body);
  return lane === "entries" && row.delivered_at != null ? {...message, delivered_at: row.delivered_at} : message;
}

export function peerReturnRoute(id: string): JsonObject | null {
  const row = readers.getStore()?.db.prepare(queries.requestById).get(id);
  if (!row) return null;
  const request = decodeMessage(row.body);
  return {kind: "peer", channel_id: "peer", ...Object.fromEntries(
    queries.routeFields.filter(field => Object.hasOwn(request, field)).map(field => [field, request[field]]))};
}

function decodeMessage(body: unknown): JsonObject {
  if (typeof body !== "string" || Buffer.byteLength(body) > 128000) throw new EffectRuntimeRequestError("invalid peer message body");
  let value: unknown;
  try {
    value = JSON.parse(body, (_, field) => {
      if (typeof field === "number" && !Number.isFinite(field)) throw new SyntaxError();
      return field;
    });
  } catch { throw new EffectRuntimeRequestError("invalid peer message body"); }
  return requireJsonObject(value, "peer message");
}

function configureWriter(connection: MailboxConnection): void {
  if (!connection.writerConfigured) {
    connection.db.exec("PRAGMA synchronous=FULL");
    connection.writerConfigured = true;
  }
}

type DeliveryAddress = {id: string; key: string};

/** Commit the SQLite rows of a page together. The recorder must stay synchronous. */
export function recordPeerDeliveryPage<T extends DeliveryAddress>(
    candidates: T[], recipient: string, record: (item: T) => JsonObject | null): Set<T> {
  const connection = readers.getStore();
  if (!connection || connection.version < 3 || !candidates.length) return new Set();
  const {db} = connection;
  const lookup = db.prepare("SELECT recipient_scope, consumed, delivery FROM results WHERE request_id=? AND result_key=?");
  const handled = new Set<T>();
  const writes: {item: T; previous: string | null; body: string}[] = [];
  for (const item of candidates) {
    const row = lookup.get(item.id, item.key);
    if (!row) continue;
    if (row.recipient_scope !== recipient) throw new EffectRuntimeRequestError("peer return scope mismatch");
    if (row.consumed !== null) throw new EffectRuntimeRequestError("peer result changed before read recording; repeat the Inbox read");
    const receipt = record(item);
    if (receipt) writes.push({item, previous: row.delivery as string | null, body: JSON.stringify(receipt)});
    handled.add(item);
  }
  if (!writes.length) return handled;

  // Prepare receipts outside the write lock. The Goal fence still covers this
  // operation, and the conditional update rejects a changed or consumed row.
  configureWriter(connection);
  db.exec("BEGIN IMMEDIATE");
  try {
    const write = db.prepare(`UPDATE results SET delivery=? WHERE request_id=? AND result_key=?
      AND recipient_scope=? AND consumed IS NULL AND delivery IS ?`);
    for (const {item, previous, body} of writes) {
      if (write.run(body, item.id, item.key, recipient, previous).changes !== 1) {
        throw new EffectRuntimeRequestError("peer result changed before read recording; repeat the Inbox read");
      }
    }
    db.exec("COMMIT");
    return handled;
  } finally {
    if (db.isTransaction) db.exec("ROLLBACK");
  }
}

export function updatePeerReceiver(path: string, entry: JsonObject): void {
  const reader = readers.getStore();
  if (!reader) return;
  configureWriter(reader);
  const folder = dirname(path), receiver = basename(folder), id = basename(path, ".json");
  reader.db.prepare(queries.updateReceiver).run(JSON.stringify(entry), receiver, id);
}
