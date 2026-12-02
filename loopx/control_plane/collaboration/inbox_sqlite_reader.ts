/** Read committed peer messages and record local delivery against their result rows. */
import queries from "./peer_message_queries.json" with {type: "json"};
import {AsyncLocalStorage} from "node:async_hooks";
import {statSync} from "node:fs";
import {basename, dirname, join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {EffectRuntimeRequestError, EffectRuntimeTransientIOError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import type {JsonObject} from "../effect_program.ts";

type MailboxConnection = {db: DatabaseSync; version: number; writerConfigured: boolean};
const readers = new AsyncLocalStorage<MailboxConnection | null>();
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
      const version = Number(db.prepare("PRAGMA user_version").get()?.user_version);
      return await readers.run({db, version, writerConfigured: false}, read);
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

/** Merge unverified File addresses with a SQLite keyset scan of the requested view. */
export function* peerRequestCandidates(folder: string, after: string, fileIds: string[],
    view: "inbox" | "agenda"): Generator<string> {
  const reader = readers.getStore();
  if (!reader) { yield* fileIds; return; }
  const {db, version} = reader;
  const scope = basename(folder), outgoing = basename(dirname(folder)) === "peer-operations";
  const key = outgoing ? "operation" : "request_id";
  const address = outgoing ? "sender_scope" : "receiver_scope";
  const settled = view === "agenda" ? (version >= 2 ? "agenda_settled" : null)
    : version >= 1 ? "receiver_settled" : null;
  const batchSize = 128;
  const pending = db.prepare(`SELECT ${key} AS id FROM requests WHERE ${address}=? AND ${key}>?
    ${settled ? `AND ${settled}=0` : ""} ORDER BY ${key} LIMIT ?`);
  // Probe legacy filenames by their addresses. Repeatedly scanning the whole
  // receiver/sender history here would defeat the pending index.
  const hidden = settled ? db.prepare(`SELECT ${key} AS id FROM json_each(?) CROSS JOIN requests
    ON ${key}=json_each.value WHERE ${address}=? AND ${settled}=1`) : null;

  function* legacy(): Generator<string> {
    for (let offset = 0; offset < fileIds.length; offset += batchSize) {
      const batch = fileIds.slice(offset, offset + batchSize);
      const archived = new Set(hidden?.all(JSON.stringify(batch), scope).map(row => row.id));
      for (const id of batch) if (!archived.has(id)) yield id;
    }
  }

  const files = legacy();
  let file = files.next();
  let cursor = after;
  while (true) {
    const batch = pending.all(scope, cursor, batchSize);
    if (!batch.length) break;
    for (const row of batch) {
      const id = String(row.id);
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
