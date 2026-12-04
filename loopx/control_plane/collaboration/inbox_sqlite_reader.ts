/** Read the same immutable peer messages that the publication adapter committed. */
import queries from "./peer_message_queries.json" with {type: "json"};
import {AsyncLocalStorage} from "node:async_hooks";
import {lstatSync, statSync} from "node:fs";
import {basename, dirname, join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import {EffectRuntimePermanentIOError, EffectRuntimeRequestError, EffectRuntimeTransientIOError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import type {JsonObject} from "../effect_program.ts";

const readers = new AsyncLocalStorage<DatabaseSync | null>();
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

function rethrowMailboxError(error: unknown, opening = false): never {
  const code = (sqliteErrorCode(error) ?? 0) & 0xff;
  if (code === SQLITE_CORRUPT || code === SQLITE_NOTADB) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox database is damaged. Restore the existing mailbox and retry the same operation.",
      "io_failure",
    );
  }
  if (opening && code === SQLITE_CANTOPEN) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox database cannot be opened. Restore the existing database or its access and retry the same operation.",
      "io_failure",
    );
  }
  if (code === SQLITE_BUSY) {
    throw new EffectRuntimeTransientIOError("Peer mailbox database is busy (SQLITE_BUSY). Retry the same Inbox operation.", "io_busy");
  }
  if (code === SQLITE_FULL) {
    throw new EffectRuntimePermanentIOError(
      "Peer mailbox storage is full. Free disk space and retry the same Inbox operation.", "io_space_exhausted",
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

function recoverBeforeRead(db: DatabaseSync, filename: string): void {
  try {
    db.prepare("PRAGMA user_version").get();
  } catch (error) {
    if (sqliteErrorCode(error) !== SQLITE_READONLY_ROLLBACK) throw error;
    // Let SQLite undo the interrupted transaction before starting the Inbox read.
    const recovery = new DatabaseSync(`file:${filename}?mode=rw`);
    try {
      recovery.exec("PRAGMA busy_timeout=0; PRAGMA synchronous=FULL");
      recovery.prepare("PRAGMA user_version").get();
    } finally { recovery.close(); }
  }
}

export async function withPeerMailbox<T>(root: string, writable: boolean, read: () => Promise<T>): Promise<T> {
  const folder = join(root, "peer-mailbox-v1");
  try { statSync(folder); }
  catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw err;
    if (!lstatSync(`${folder}.initialized`, {throwIfNoEntry: false})) return readers.run(null, read);
  }
  // Only peer publication initializes the mailbox. Use the native filename in
  // the URI path to preserve both reserved characters and Windows prefixes.
  const filename = encodeURIComponent(join(folder, "messages.sqlite3"));
  let db: DatabaseSync;
  try {
    db = new DatabaseSync(`file:${filename}?mode=${writable ? "rw" : "ro"}`, {readOnly: !writable});
  } catch (error) {
    rethrowMailboxError(error, true);
  }
  try {
    db.exec("PRAGMA busy_timeout=5000");
    if (writable) db.exec("PRAGMA synchronous=FULL");
    else recoverBeforeRead(db, filename);
    return await readers.run(db, read);
  } catch (error) {
    rethrowMailboxError(error);
  } finally { db.close(); }
}

export function peerMessageNames(folder: string, resultsAfter?: string): string[] {
  const db = readers.getStore();
  if (!db) return [];
  const lane = basename(dirname(folder));
  if (resultsAfter !== undefined && lane === "peer-operations") {
    return db.prepare("SELECT DISTINCT operation FROM results WHERE recipient_scope=? AND operation>=? AND consumed IS NULL ORDER BY operation")
      .all(basename(folder), resultsAfter).map(row => String(row.operation) + ".json");
  }
  const sql = lane === "entries" ? "SELECT request_id AS id FROM requests WHERE receiver_scope=?"
    : lane === "peer-operations" ? "SELECT operation AS id FROM requests WHERE sender_scope=?"
    : lane === "replies" ? queries.resultKeys : null;
  return sql ? db.prepare(sql).all(basename(folder)).map(row => String(row.id) + ".json") : [];
}

export function peerMessage(path: string): JsonObject | null {
  const db = readers.getStore();
  if (!db) return null;
  const folder = dirname(path), lane = basename(dirname(folder)), key = basename(path, ".json");
  const consumed = lane === "replies" && /^conclusion(?:-[0-9]{8})?\.consumed$/.test(key);
  const sql = lane === "entries" ? queries.receiver
    : consumed ? queries.consumption
    : lane === "peer-operations" ? queries.operation
    : lane === "replies" && /^conclusion(?:-[0-9]{8})?$/.test(key)
      ? queries.result : null;
  if (!sql) return null;
  const row = db.prepare(sql).get(basename(folder), consumed ? key.slice(0, -".consumed".length) : key);
  if (!row) return null;
  const message = decodeMessage(row.body);
  return lane === "entries" && row.delivered_at != null ? {...message, delivered_at: row.delivered_at} : message;
}

export function peerReturnRoute(id: string): JsonObject | null {
  const row = readers.getStore()?.prepare(queries.requestById).get(id);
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

export function updatePeerReceiver(path: string, entry: JsonObject): void {
  const reader = readers.getStore();
  if (!reader) return;
  const folder = dirname(path), receiver = basename(folder), id = basename(path, ".json");
  reader.prepare(queries.updateReceiver)
    .run(JSON.stringify(entry), receiver, id);
}
