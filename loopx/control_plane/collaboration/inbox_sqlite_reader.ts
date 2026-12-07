/** Read the same immutable peer messages that the publication adapter committed. */
import queries from "./peer_message_queries.json" with {type: "json"};
import {AsyncLocalStorage} from "node:async_hooks";
import {lstatSync} from "node:fs";
import {basename, dirname, join} from "node:path";
import sqlite, {type DatabaseSync} from "node:sqlite";
import {
  SqliteHardeningError,
  applyReadOnlySqlitePragmas,
  applyWritableSqlitePragmas,
  assertRegularSqliteFile,
  ensurePrivateSqliteModes,
  sqliteNonCreatingWriteLocation,
  validateSqliteFilePath,
  verifyOpenedSqliteTarget,
} from "../coordination/sqlite_file_hardening.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import type {JsonObject} from "../effect_program.ts";

const readers = new AsyncLocalStorage<DatabaseSync | null>();

export async function withPeerMailbox<T>(root: string, writable: boolean, read: () => Promise<T>): Promise<T> {
  const resolvedRoot = validateSqliteFilePath(root, "peer mailbox root");
  const folder = join(resolvedRoot, "peer-mailbox-v1");
  let folderStat;
  try { folderStat = lstatSync(folder, {bigint: true}); }
  catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return readers.run(null, read);
    throw err;
  }
  if (folderStat.isSymbolicLink() || !folderStat.isDirectory()) {
    throw new SqliteHardeningError(
      "peer mailbox directory must be a regular directory (symlinks are not permitted)",
      "symlink",
      folderStat.isSymbolicLink() ? "ELOOP" : "ENOTDIR",
    );
  }
  const dbPath = join(folder, "messages.sqlite3");
  const preOpen = assertRegularSqliteFile(dbPath, "peer mailbox database");
  const openLocation = writable && process.platform !== "win32"
    ? sqliteNonCreatingWriteLocation(dbPath)
    : dbPath;
  const db = new sqlite.DatabaseSync(openLocation, {readOnly: !writable, allowExtension: false});
  try {
    const target = verifyOpenedSqliteTarget(db, dbPath, preOpen, "peer mailbox database");
    if (writable) {
      applyWritableSqlitePragmas(db);
      ensurePrivateSqliteModes(target, "peer mailbox database");
    } else {
      applyReadOnlySqlitePragmas(db);
    }
    const result = await readers.run(db, read);
    if (writable) {
      ensurePrivateSqliteModes(target, "peer mailbox database", {allowSidecarCleanup: true});
    }
    return result;
  }
  finally { db.close(); }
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
