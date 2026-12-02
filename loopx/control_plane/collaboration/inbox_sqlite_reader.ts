/** Read the same immutable peer messages that the publication adapter committed. */
import queries from "./peer_message_queries.json" with {type: "json"};
import {AsyncLocalStorage} from "node:async_hooks";
import {statSync} from "node:fs";
import {basename, dirname, join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {EffectRuntimeRequestError, EffectRuntimeTransientIOError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import type {JsonObject} from "../effect_program.ts";

const readers = new AsyncLocalStorage<{db: DatabaseSync; indexed: boolean} | null>();
const SQLITE_BUSY = 5;

export function isPeerMailboxBusy(error: unknown): boolean {
  if (typeof error !== "object" || error === null) return false;
  const {code, errcode} = error as {code?: unknown; errcode?: unknown};
  return code === "ERR_SQLITE_ERROR" && typeof errcode === "number" && (errcode & 0xff) === SQLITE_BUSY;
}

export async function withPeerMailbox<T>(root: string, writable: boolean, read: () => Promise<T>): Promise<T> {
  const folder = join(root, "peer-mailbox-v1");
  try { statSync(folder); }
  catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return readers.run(null, read);
    throw err;
  }
  try {
    const db = new DatabaseSync(join(folder, "messages.sqlite3"), {readOnly: !writable});
    try {
      // DatabaseSync waits on the shared Effect event loop. Surface contention
      // to the caller so this mailbox cannot stall unrelated work.
      db.exec("PRAGMA busy_timeout=0");
      if (writable) db.exec("PRAGMA synchronous=FULL");
      const indexed = Number(db.prepare("PRAGMA user_version").get()?.user_version) >= 1;
      return await readers.run({db, indexed}, read);
    }
    finally { db.close(); }
  } catch (error) {
    if (!isPeerMailboxBusy(error)) throw error;
    throw new EffectRuntimeTransientIOError("Peer mailbox database is busy (SQLITE_BUSY). Retry the same Inbox operation.", "io_busy");
  }
}

export function peerMessageNames(folder: string, resultsAfter?: string): string[] {
  const db = readers.getStore()?.db;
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

/** Merge the old file view with a keyset scan of current receiver candidates. */
export function* peerInboxCandidates(folder: string, after: string, fileIds: string[]): Generator<string> {
  const reader = readers.getStore();
  if (!reader) { yield* fileIds; return; }
  const {db, indexed} = reader;
  const scope = basename(folder);
  const batchSize = 128;
  const pending = db.prepare(`SELECT request_id FROM requests WHERE receiver_scope=? AND request_id>?
    ${indexed ? "AND receiver_settled=0" : ""} ORDER BY request_id LIMIT ?`);
  // Probe each supplied legacy id. Scanning the receiver's history first
  // repeats the entire history for every batch of filenames.
  const hidden = indexed ? db.prepare(`SELECT request_id FROM json_each(?) CROSS JOIN requests
    ON request_id=json_each.value WHERE receiver_scope=? AND receiver_settled=1`) : null;

  function* legacy(): Generator<string> {
    for (let offset = 0; offset < fileIds.length; offset += batchSize) {
      const batch = fileIds.slice(offset, offset + batchSize);
      const settled = new Set(hidden?.all(JSON.stringify(batch), scope).map(row => row.request_id));
      for (const id of batch) if (!settled.has(id)) yield id;
    }
  }

  const files = legacy();
  let file = files.next();
  let cursor = after;
  while (true) {
    const batch = pending.all(scope, cursor, batchSize);
    if (!batch.length) break;
    for (const row of batch) {
      const id = String(row.request_id);
      while (!file.done && file.value < id) { yield file.value; file = files.next(); }
      if (!file.done && file.value === id) file = files.next();
      yield id;
      cursor = id;
    }
  }
  while (!file.done) { yield file.value; file = files.next(); }
}

export function peerMessage(path: string): JsonObject | null {
  const reader = readers.getStore();
  if (!reader) return null;
  const {db, indexed} = reader;
  const folder = dirname(path), lane = basename(dirname(folder)), key = basename(path, ".json");
  const consumed = lane === "replies" && /^conclusion(?:-[0-9]{8})?\.consumed$/.test(key);
  const decision = indexed && basename(folder) === "decisions" && BARE_SHA256_PATTERN.test(key);
  const sql = decision ? queries.receiverDecision : lane === "entries" ? queries.receiver
    : consumed ? queries.consumption
    : lane === "peer-operations" ? queries.operation
    : lane === "replies" && /^conclusion(?:-[0-9]{8})?$/.test(key)
      ? queries.result : null;
  if (!sql) return null;
  const statement = db.prepare(sql);
  const row = decision ? statement.get(key)
    : statement.get(basename(folder), consumed ? key.slice(0, -".consumed".length) : key);
  if (!row) return null;
  if (typeof row.body !== "string" || Buffer.byteLength(row.body) > 128000) throw new EffectRuntimeRequestError("invalid peer message body");
  let value: unknown;
  try {
    value = JSON.parse(row.body, (_, field) => {
      if (typeof field === "number" && !Number.isFinite(field)) throw new SyntaxError();
      return field;
    });
  } catch { throw new EffectRuntimeRequestError("invalid peer message body"); }
  const message = requireJsonObject(value, "peer message");
  return lane === "entries" && row.delivered_at != null ? {...message, delivered_at: row.delivered_at} : message;
}

export function updatePeerReceiver(path: string, entry: JsonObject): void {
  const reader = readers.getStore()?.db;
  if (!reader) return;
  const folder = dirname(path), receiver = basename(folder), id = basename(path, ".json");
  reader.prepare(queries.updateReceiver)
    .run(JSON.stringify(entry), receiver, id);
}
