/** Disabled-route SQLite persistence for canonical EGM bundles.
 *
 * This store is intentionally not wired into local provider selection. It is
 * the first persistence slice: one BEGIN IMMEDIATE transaction updates a Goal
 * head, the provider-wide checkout index, the commit row and its receipt.
 */

import { createHash, randomUUID } from "node:crypto";
import { chmodSync, closeSync, existsSync, mkdirSync, openSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import type { DatabaseSync } from "node:sqlite";

import type { JsonObject } from "../effect_program.ts";
import { canonicalAuthorityBytes, canonicalAuthorityObject, canonicalAuthoritySha256 } from "../coordination/authority_store_codec.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { sqliteAuthorityRuntime } from "../coordination/sqlite_runtime.ts";
import {
  applyEgmBundle,
  type EgmBundleMutation,
  type EgmBundleState,
} from "./bundle.ts";
import { EgmModelError, assertControllerVerificationBinding, assertCurrentLease, type EgmCheckoutIndexEntry, type EgmLeaseReadFact, type EgmReservation } from "./model.ts";
import { executeControllerVerification, type EgmControllerCommandRunner } from "./verification.ts";

export const EGM_SQLITE_BUNDLE_SCHEMA = "loopx_egm_sqlite_bundle_store_v1";

const DDL = `
CREATE TABLE metadata (
  singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
  schema_version TEXT NOT NULL,
  store_identity TEXT NOT NULL,
  index_revision TEXT NOT NULL CHECK(length(index_revision) = 64)
);
CREATE TABLE goal_heads (
  goal_id TEXT PRIMARY KEY,
  goal_revision TEXT NOT NULL CHECK(length(goal_revision) = 64),
  projection TEXT NOT NULL,
  projection_digest TEXT NOT NULL CHECK(length(projection_digest) = 64)
);
CREATE TABLE checkout_index (
  checkout_key TEXT PRIMARY KEY,
  entry_json TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('active', 'retired')),
  reservation_id TEXT NOT NULL,
  goal_id TEXT NOT NULL,
  writer_generation INTEGER NOT NULL CHECK(writer_generation > 0)
);
CREATE INDEX checkout_index_reservation ON checkout_index(reservation_id);
CREATE INDEX checkout_index_goal ON checkout_index(goal_id);
CREATE TABLE egm_commits (
  cursor INTEGER PRIMARY KEY CHECK(cursor > 0),
  operation_id TEXT NOT NULL UNIQUE,
  goal_id TEXT NOT NULL,
  commit_digest TEXT NOT NULL CHECK(length(commit_digest) = 64),
  mutation_digest TEXT,
  commit_json TEXT NOT NULL
);
CREATE TABLE egm_receipts (
  operation_id TEXT PRIMARY KEY,
  cursor INTEGER NOT NULL REFERENCES egm_commits(cursor),
  goal_id TEXT NOT NULL,
  result_json TEXT NOT NULL
);
PRAGMA user_version = 1;
`;

export interface EgmSqliteBundleResult {
  readonly status: "applied" | "conflict" | "ambiguous" | "failed";
  readonly operation_id: string;
  readonly goal_id: string;
  readonly goal_revision: string | null;
  readonly index_revision: string | null;
  readonly cursor: string | null;
  readonly reason_code?: string;
  readonly reason?: string;
}

export interface EgmSqliteEnrollInput {
  readonly operation_id: string;
  readonly goal_id: string;
  readonly projection: JsonObject;
}

export interface EgmSqliteSettleInput {
  readonly operation_id: string;
  readonly goal_id: string;
  readonly reservation_id: string;
  readonly checkout_root: string;
  readonly scratch_root: string;
  readonly manifest_bytes: string | Uint8Array;
  readonly base_environment: Readonly<Record<string, string | undefined>>;
  readonly input_set_sha256: string;
  readonly runner: EgmControllerCommandRunner;
  readonly lease_observer: () => Promise<EgmLeaseReadFact>;
  readonly observe_checkout?: Parameters<typeof executeControllerVerification>[0]["observe_checkout"];
  readonly timeout_ms?: number;
  readonly now?: string;
}

function protocol(message: string): never {
  throw new EgmModelError("invalid_identity", message);
}

function parseObject(value: string, label: string): JsonObject {
  try { return canonicalAuthorityObject(JSON.parse(value) as unknown, label); }
  catch (error) { protocol(`${label} is invalid: ${error instanceof Error ? error.message : String(error)}`); }
}

function requireDigest(value: unknown, label: string): string {
  if (typeof value !== "string" || !BARE_SHA256_PATTERN.test(value)) protocol(`${label} must be a lowercase SHA-256 digest`);
  return value;
}

function requireToken(value: unknown, label: string): string {
  if (typeof value !== "string" || !/^[A-Za-z0-9_.:-]{1,160}$/u.test(value)) protocol(`${label} must be a bounded public-safe token`);
  return value;
}

function encode(value: unknown): string {
  return canonicalAuthorityBytes(value).toString("utf8");
}

export function egmSqliteBundlePath(directory: string): string {
  return join(resolve(directory), "egm-authority.sqlite");
}

export class EgmSqliteBundleStore {
  readonly path: string;
  readonly #existingOnly: boolean;
  readonly #expectedIdentity: string | undefined;
  #db: DatabaseSync | null = null;

  constructor(directory: string, options: {existingOnly?: boolean; expectedIdentity?: string} = {}) {
    this.path = egmSqliteBundlePath(directory);
    this.#existingOnly = options.existingOnly ?? false;
    this.#expectedIdentity = options.expectedIdentity;
  }

  open(): void {
    if (this.#db !== null) return;
    if (this.#existingOnly && !existsSync(this.path)) protocol("selected EGM SQLite bundle store is missing");
    if (this.#expectedIdentity !== undefined && !existsSync(this.path)) protocol("expected EGM SQLite bundle store identity cannot create a missing store");
    const directory = dirname(this.path);
    const directoryExisted = existsSync(directory);
    mkdirSync(directory, {recursive: true, mode: 0o700});
    if (!directoryExisted) chmodSync(directory, 0o700);
    if (!existsSync(this.path)) {
      const descriptor = openSync(this.path, "a", 0o600);
      closeSync(descriptor);
    }
    chmodSync(this.path, 0o600);
    const {driver} = sqliteAuthorityRuntime();
    const db = new driver.DatabaseSync(this.path, {readOnly: false, allowExtension: false});
    try {
      db.exec("PRAGMA busy_timeout = 5000; PRAGMA foreign_keys = ON; PRAGMA synchronous = FULL; PRAGMA temp_store = MEMORY;");
      db.exec("PRAGMA journal_mode = WAL;");
      chmodSync(this.path, 0o600);
      for (const sidecar of [`${this.path}-wal`, `${this.path}-shm`]) {
        if (existsSync(sidecar)) chmodSync(sidecar, 0o600);
      }
      db.exec("BEGIN IMMEDIATE");
      const version = Number(db.prepare("PRAGMA user_version").get()?.user_version ?? 0);
      if (version === 0) {
        if (this.#expectedIdentity !== undefined) protocol("expected EGM SQLite bundle store identity cannot create a missing store");
        if (db.prepare("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").get()) {
          protocol("EGM SQLite bundle store is not an empty database");
        }
        db.exec(DDL);
        db.prepare("INSERT INTO metadata VALUES (1, ?, ?, ?)").run(
          EGM_SQLITE_BUNDLE_SCHEMA,
          `egm-sqlite:${randomUUID().replaceAll("-", "")}`,
          "0".repeat(64),
        );
        db.exec("COMMIT");
      } else {
        if (version !== 1) protocol(`unsupported EGM SQLite bundle store version: ${version}`);
        const metadata = db.prepare("SELECT schema_version, store_identity FROM metadata WHERE singleton = 1").get();
        if (metadata?.schema_version !== EGM_SQLITE_BUNDLE_SCHEMA) protocol("EGM SQLite bundle store schema mismatch");
        if (this.#expectedIdentity !== undefined && metadata.store_identity !== this.#expectedIdentity) {
          protocol("EGM SQLite bundle store identity changed");
        }
        db.exec("ROLLBACK");
      }
      this.#db = db;
    } catch (error) {
      try { db.exec("ROLLBACK"); } catch { /* close also abandons the transaction */ }
      db.close();
      throw error;
    }
  }

  close(): void {
    this.#db?.close();
    this.#db = null;
  }

  #database(): DatabaseSync {
    if (this.#db === null) this.open();
    return this.#db!;
  }

  #verifiedReceipt(db: DatabaseSync, operationId: string): EgmSqliteBundleResult | null {
    const row = db.prepare(`SELECT c.cursor, c.goal_id, c.commit_digest, c.mutation_digest, c.commit_json, r.result_json
      FROM egm_commits c JOIN egm_receipts r ON r.cursor = c.cursor AND r.operation_id = c.operation_id
      WHERE c.operation_id = ?`).get(operationId);
    if (row === undefined) return null;
    const commit = parseObject(String(row.commit_json), "stored EGM bundle commit");
    const result = parseObject(String(row.result_json), "stored EGM bundle receipt") as unknown as EgmSqliteBundleResult;
    if (requireDigest(String(row.commit_digest), "commit_digest") !== canonicalAuthoritySha256(commit) ||
        requireDigest(String(row.mutation_digest), "mutation_digest") !== commit.mutation_sha256 ||
        commit.operation_id !== operationId || commit.goal_id !== row.goal_id ||
        result.operation_id !== operationId || result.goal_id !== row.goal_id || result.cursor !== String(row.cursor) || result.status !== "applied") {
      protocol(`stored EGM bundle receipt verification failed: ${operationId}`);
    }
    if (commit.schema_version === "loopx_egm_goal_enrollment_v0") {
      if (result.goal_revision !== commit.goal_revision) protocol(`stored EGM enrollment receipt revision mismatch: ${operationId}`);
    } else if (commit.schema_version === "loopx_egm_canonical_bundle_v0") {
      if (result.goal_revision !== commit.next_goal_revision || result.index_revision !== commit.next_index_revision) {
        protocol(`stored EGM bundle receipt revision mismatch: ${operationId}`);
      }
    } else {
      protocol(`stored EGM commit schema is unknown: ${operationId}`);
    }
    return result;
  }

  #verifyCommittedState(db: DatabaseSync, loaded: EgmBundleState): void {
    const goals: Record<string, JsonObject> = {};
    const revisions: Record<string, string> = {};
    const index: Record<string, EgmCheckoutIndexEntry> = {};
    let indexRevision = "0".repeat(64);
    const rows = db.prepare(`SELECT cursor, operation_id, goal_id, commit_digest, mutation_digest, commit_json
      FROM egm_commits ORDER BY cursor`).all() as unknown as Record<string, unknown>[];
    for (const row of rows) {
      const commit = parseObject(String(row.commit_json), "retained EGM commit");
      if (requireDigest(String(row.commit_digest), "commit_digest") !== canonicalAuthoritySha256(commit) ||
          requireDigest(String(row.mutation_digest), "mutation_digest") !== commit.mutation_sha256 ||
          commit.operation_id !== row.operation_id || commit.goal_id !== row.goal_id) {
        protocol("retained EGM commit verification failed");
      }
      if (commit.schema_version === "loopx_egm_goal_enrollment_v0") {
        const goalId = String(commit.goal_id);
        const projection = canonicalAuthorityObject(commit.projection, "enrolled Goal projection");
        if (projection.goal_id !== goalId || goals[goalId] !== undefined ||
            (projection.egm_reservations !== undefined && (!Array.isArray(projection.egm_reservations) || projection.egm_reservations.length !== 0))) {
          protocol("retained EGM enrollment is inconsistent");
        }
        goals[goalId] = projection;
        revisions[goalId] = requireDigest(String(commit.goal_revision), "enrolled Goal revision");
      } else if (commit.schema_version === "loopx_egm_canonical_bundle_v0") {
        const goalId = String(commit.goal_id);
        if (goals[goalId] === undefined) protocol("retained EGM bundle has no enrolled Goal");
        goals[goalId] = canonicalAuthorityObject(commit.next_goal_projection, "bundle Goal projection");
        revisions[goalId] = requireDigest(String(commit.next_goal_revision), "bundle Goal revision");
        indexRevision = requireDigest(String(commit.next_index_revision), "bundle index revision");
        for (const raw of commit.checkout_index_upserts as unknown[]) {
          const entry = canonicalAuthorityObject(raw, "bundle checkout upsert") as unknown as EgmCheckoutIndexEntry;
          index[entry.checkout_key] = entry;
        }
        for (const key of commit.checkout_index_retires as unknown[]) {
          const checkoutKey = String(key);
          const entry = index[checkoutKey];
          if (entry === undefined) protocol("retained EGM bundle retires a missing checkout key");
          index[checkoutKey] = {...entry, state: "retired"};
        }
      } else {
        protocol("retained EGM commit schema is unknown");
      }
    }
    const expected = {goals, goal_revisions: revisions, checkout_index: index, index_revision: indexRevision};
    if (canonicalAuthorityBytes(expected).toString("utf8") !== canonicalAuthorityBytes(loaded).toString("utf8")) {
      protocol("current EGM heads do not match retained commits");
    }
  }

  #loadState(db: DatabaseSync): EgmBundleState {
    const metadata = db.prepare("SELECT index_revision FROM metadata WHERE singleton = 1").get();
    if (metadata === undefined) protocol("EGM SQLite bundle store metadata is missing");
    const goals: Record<string, JsonObject> = {};
    const goalRevisions: Record<string, string> = {};
    for (const row of db.prepare("SELECT goal_id, goal_revision, projection, projection_digest FROM goal_heads ORDER BY goal_id").all() as unknown as Record<string, unknown>[]) {
      const goalId = requireToken(row.goal_id, "goal_id");
      const projection = parseObject(String(row.projection), `goal projection ${goalId}`);
      if (projection.goal_id !== goalId) protocol("stored Goal projection identity mismatch");
      if (requireDigest(String(row.projection_digest), `projection_digest ${goalId}`) !== canonicalAuthoritySha256(projection)) {
        protocol(`stored Goal projection digest mismatch: ${goalId}`);
      }
      goals[goalId] = projection;
      goalRevisions[goalId] = requireDigest(String(row.goal_revision), `goal_revision ${goalId}`);
    }
    const checkoutIndex: Record<string, EgmCheckoutIndexEntry> = {};
    for (const row of db.prepare("SELECT checkout_key, entry_json, state, reservation_id, goal_id, writer_generation FROM checkout_index ORDER BY checkout_key").all() as unknown as Record<string, unknown>[]) {
      const key = String(row.checkout_key);
      if (!/^(?:canonical|physical):[0-9a-f]{64}:[0-9a-f]{64}:[0-9a-f]{64}$/u.test(key)) protocol("checkout_key has an invalid format");
      const entry = parseObject(String(row.entry_json), `checkout index ${key}`) as unknown as EgmCheckoutIndexEntry;
      if (entry.schema_version !== "loopx_egm_checkout_index_v0" || entry.checkout_key !== key ||
          entry.state !== String(row.state) || entry.reservation_id !== String(row.reservation_id) || entry.goal_id !== String(row.goal_id) ||
          entry.writer_generation !== Number(row.writer_generation) || !["active", "retired"].includes(entry.state)) {
        protocol(`stored checkout index row mismatch: ${key}`);
      }
      checkoutIndex[key] = entry;
    }
    const loaded: EgmBundleState = {goals, goal_revisions: goalRevisions, checkout_index: checkoutIndex, index_revision: requireDigest(String(metadata.index_revision), "index_revision")};
    this.#verifyCommittedState(db, loaded);
    return loaded;
  }

  loadState(): EgmBundleState {
    const db = this.#database();
    db.exec("BEGIN");
    try { return this.#loadState(db); }
    finally { db.exec("ROLLBACK"); }
  }

  enrollGoal(input: EgmSqliteEnrollInput): EgmSqliteBundleResult {
    const operationId = requireToken(input.operation_id, "operation_id");
    const goalId = requireToken(input.goal_id, "goal_id");
    const projection = canonicalAuthorityObject(input.projection, "goal projection");
    if (projection.goal_id !== goalId) protocol("Goal projection identity mismatch");
    if (projection.egm_reservations !== undefined && (!Array.isArray(projection.egm_reservations) || projection.egm_reservations.length !== 0)) {
      protocol("Goal enrollment must not contain EGM reservation state");
    }
    const db = this.#database();
    let committing = false;
    try {
      db.exec("BEGIN IMMEDIATE");
      const existing = this.#verifiedReceipt(db, operationId);
      if (existing !== null) {
        db.exec("ROLLBACK");
        const expectedDigest = canonicalAuthoritySha256({schema_version: "loopx_egm_goal_enrollment_v0", operation_id: operationId, goal_id: goalId,
          goal_revision: canonicalAuthoritySha256({goal_id: goalId, projection}), projection, projection_digest: canonicalAuthoritySha256(projection),
          mutation_sha256: canonicalAuthoritySha256(input)});
        const retained = db.prepare("SELECT goal_id, commit_digest FROM egm_commits WHERE operation_id = ?").get(operationId);
        if (retained?.goal_id !== goalId || retained.commit_digest !== expectedDigest) {
          return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
            reason_code: "operation_id_exists", reason: "operation identity already exists with a different enrollment"};
        }
        return existing;
      }
      if (db.prepare("SELECT goal_id FROM goal_heads WHERE goal_id = ?").get(goalId)) {
        db.exec("ROLLBACK");
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
          reason_code: "goal_already_enrolled", reason: "Goal is already enrolled in the EGM bundle store"};
      }
      const revision = canonicalAuthoritySha256({goal_id: goalId, projection});
      const projectionJson = encode(projection);
      const digest = canonicalAuthoritySha256(projection);
      const commit = {
        schema_version: "loopx_egm_goal_enrollment_v0",
        operation_id: operationId,
        goal_id: goalId,
        goal_revision: revision,
        projection,
        projection_digest: digest,
        mutation_sha256: canonicalAuthoritySha256(input),
      };
      const cursor = db.prepare("INSERT INTO egm_commits(operation_id, goal_id, commit_digest, mutation_digest, commit_json) VALUES (?, ?, ?, ?, ?)")
        .run(operationId, goalId, canonicalAuthoritySha256(commit), canonicalAuthoritySha256(input), encode(commit));
      db.prepare("INSERT INTO goal_heads VALUES (?, ?, ?, ?)").run(goalId, revision, projectionJson, digest);
      const result: EgmSqliteBundleResult = {status: "applied", operation_id: operationId, goal_id: goalId, goal_revision: revision, index_revision: null, cursor: String(cursor.lastInsertRowid)};
      db.prepare("INSERT INTO egm_receipts VALUES (?, ?, ?, ?)").run(operationId, cursor.lastInsertRowid, goalId, encode(result));
      committing = true;
      db.exec("COMMIT");
      committing = false;
      return result;
    } catch (error) {
      try { db.exec("ROLLBACK"); } catch { /* close also abandons the transaction */ }
      if (!committing && error instanceof EgmModelError && ["index_conflict", "stale_revision", "lease_mismatch", "lease_inactive", "receipt_not_eligible", "invalid_transition", "release_not_proven", "launch_not_issued"].includes(error.code)) {
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
          reason_code: error.code, reason: error.message};
      }
      return {status: committing ? "ambiguous" : "failed", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
        reason_code: committing ? "commit_outcome_unknown" : "provider_transaction_failed", reason: error instanceof Error ? error.message : String(error)};
    }
  }

  apply(mutation: EgmBundleMutation): EgmSqliteBundleResult {
    const operationId = requireToken(mutation.operation_id, "operation_id");
    const goalId = mutation.kind === "reserve" ? mutation.reservation.goal_id : mutation.goal_id;
    const db = this.#database();
    let committing = false;
    try {
      db.exec("BEGIN IMMEDIATE");
      const existing = this.#verifiedReceipt(db, operationId);
      if (existing !== null) {
        db.exec("ROLLBACK");
        const retained = db.prepare("SELECT goal_id, mutation_digest FROM egm_commits WHERE operation_id = ?").get(operationId);
        if (retained?.goal_id !== goalId || retained.mutation_digest !== canonicalAuthoritySha256(mutation)) {
          return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
            reason_code: "operation_id_exists", reason: "operation identity already exists with a different mutation"};
        }
        return existing;
      }
      const state = this.#loadState(db);
      const applied = applyEgmBundle(state, mutation);
      if (applied.commit.expected_goal_revision !== state.goal_revisions[goalId]) {
        db.exec("ROLLBACK");
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: state.goal_revisions[goalId] ?? null,
          index_revision: state.index_revision, cursor: null, reason_code: "goal_revision_mismatch", reason: "Goal revision changed before commit"};
      }
      if (applied.commit.expected_index_revision !== state.index_revision) {
        db.exec("ROLLBACK");
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: state.goal_revisions[goalId] ?? null,
          index_revision: state.index_revision, cursor: null, reason_code: "index_revision_mismatch", reason: "checkout index revision changed before commit"};
      }
      const commitJson = encode(applied.commit);
      const commitDigest = canonicalAuthoritySha256(applied.commit);
      const cursor = db.prepare("INSERT INTO egm_commits(operation_id, goal_id, commit_digest, mutation_digest, commit_json) VALUES (?, ?, ?, ?, ?)")
        .run(operationId, goalId, commitDigest, canonicalAuthoritySha256(mutation), commitJson);
      db.prepare("INSERT INTO goal_heads VALUES (?, ?, ?, ?) ON CONFLICT(goal_id) DO UPDATE SET goal_revision = excluded.goal_revision, projection = excluded.projection, projection_digest = excluded.projection_digest")
        .run(goalId, applied.state.goal_revisions[goalId], encode(applied.commit.next_goal_projection), canonicalAuthoritySha256(applied.commit.next_goal_projection));
      const upsert = db.prepare("INSERT INTO checkout_index VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(checkout_key) DO UPDATE SET entry_json = excluded.entry_json, state = excluded.state, reservation_id = excluded.reservation_id, goal_id = excluded.goal_id, writer_generation = excluded.writer_generation");
      for (const entry of applied.commit.checkout_index_upserts) {
        upsert.run(entry.checkout_key, encode(entry), entry.state, entry.reservation_id, entry.goal_id, entry.writer_generation);
      }
      const retire = db.prepare("UPDATE checkout_index SET state = 'retired', entry_json = ? WHERE checkout_key = ?");
      for (const key of applied.commit.checkout_index_retires) {
        const row = db.prepare("SELECT entry_json FROM checkout_index WHERE checkout_key = ?").get(key);
        if (row === undefined) protocol(`checkout index key is missing during retire: ${key}`);
        const entry = parseObject(String(row.entry_json), `checkout index ${key}`) as unknown as EgmCheckoutIndexEntry;
        retire.run(encode({...entry, state: "retired"}), key);
      }
      db.prepare("UPDATE metadata SET index_revision = ? WHERE singleton = 1").run(applied.state.index_revision);
      const result: EgmSqliteBundleResult = {status: "applied", operation_id: operationId, goal_id: goalId,
        goal_revision: applied.state.goal_revisions[goalId]!, index_revision: applied.state.index_revision, cursor: String(cursor.lastInsertRowid)};
      db.prepare("INSERT INTO egm_receipts VALUES (?, ?, ?, ?)").run(operationId, cursor.lastInsertRowid, goalId, encode(result));
      committing = true;
      db.exec("COMMIT");
      committing = false;
      return result;
    } catch (error) {
      try { db.exec("ROLLBACK"); } catch { /* close also abandons the transaction */ }
      if (!committing && error instanceof EgmModelError && ["index_conflict", "stale_revision", "lease_mismatch", "lease_inactive", "receipt_not_eligible", "invalid_transition", "release_not_proven", "launch_not_issued"].includes(error.code)) {
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
          reason_code: error.code, reason: error.message};
      }
      return {status: committing ? "ambiguous" : "failed", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
        reason_code: committing ? "commit_outcome_unknown" : "provider_transaction_failed", reason: error instanceof Error ? error.message : String(error)};
    }
  }

  async settle(input: EgmSqliteSettleInput): Promise<EgmSqliteBundleResult> {
    const operationId = requireToken(input.operation_id, "operation_id");
    const goalId = requireToken(input.goal_id, "goal_id");
    const reservationId = requireToken(input.reservation_id, "reservation_id");
    const db = this.#database();
    let committing = false;
    const manifestBytes = typeof input.manifest_bytes === "string" ? Buffer.from(input.manifest_bytes, "utf8") : Buffer.from(input.manifest_bytes);
    const requestDigest = canonicalAuthoritySha256({
      operation_id: operationId,
      goal_id: goalId,
      reservation_id: reservationId,
      checkout_root: input.checkout_root,
      scratch_root: input.scratch_root,
      manifest_sha256: createHash("sha256").update(manifestBytes).digest("hex"),
      input_set_sha256: input.input_set_sha256,
      base_environment: input.base_environment,
    });
    try {
      db.exec("BEGIN");
      const prior = this.#verifiedReceipt(db, operationId);
      db.exec("ROLLBACK");
      if (prior !== null) {
        const retained = db.prepare("SELECT goal_id, mutation_digest FROM egm_commits WHERE operation_id = ?").get(operationId);
        if (retained?.goal_id !== goalId || retained.mutation_digest !== requestDigest) {
          return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
            reason_code: "operation_id_exists", reason: "operation identity already exists with a different settlement request"};
        }
        return prior;
      }
      const observedState = await this.loadState();
      db.exec("BEGIN");
      const afterObservedState = this.#verifiedReceipt(db, operationId);
      db.exec("ROLLBACK");
      if (afterObservedState !== null) {
        const retained = db.prepare("SELECT goal_id, mutation_digest FROM egm_commits WHERE operation_id = ?").get(operationId);
        if (retained?.goal_id !== goalId || retained.mutation_digest !== requestDigest) {
          return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
            reason_code: "operation_id_exists", reason: "operation identity already exists with a different settlement request"};
        }
        return afterObservedState;
      }
      const observedProjection = observedState.goals[goalId];
      if (observedProjection === undefined) protocol(`Goal is not enrolled: ${goalId}`);
      const observedRows = observedProjection.egm_reservations;
      if (!Array.isArray(observedRows)) protocol("Goal egm_reservations must be an array");
      const matches = observedRows.filter((row) => (row as {reservation_id?: unknown}).reservation_id === reservationId);
      if (matches.length !== 1) protocol(`EGM reservation is missing or ambiguous: ${reservationId}`);
      const observedReservation = matches[0] as EgmReservation;
      if (observedReservation.state !== "validating") protocol(`EGM reservation is not validating: ${reservationId}`);
      const verification = await executeControllerVerification({
        operation_id: operationId,
        reservation_id: reservationId,
        grant_id: observedReservation.grant_id!,
        submission_id: observedReservation.submission_id!,
        reservation: observedReservation,
        checkout_root: input.checkout_root,
        scratch_root: input.scratch_root,
        manifest_bytes: input.manifest_bytes,
        base_environment: input.base_environment,
        input_set_sha256: input.input_set_sha256,
        runner: input.runner,
        observe_checkout: input.observe_checkout,
        timeout_ms: input.timeout_ms,
      });
      if (!verification.ok) {
        return {status: "failed", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
          reason_code: "controller_verification_failed", reason: verification.reason};
      }
      const leaseFact = await input.lease_observer();
      const now = input.now ?? new Date().toISOString();
      db.exec("BEGIN IMMEDIATE");
      const concurrent = this.#verifiedReceipt(db, operationId);
      if (concurrent !== null) {
        db.exec("ROLLBACK");
        const retained = db.prepare("SELECT goal_id, mutation_digest FROM egm_commits WHERE operation_id = ?").get(operationId);
        if (retained?.goal_id !== goalId || retained.mutation_digest !== requestDigest) {
          return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
            reason_code: "operation_id_exists", reason: "operation identity already exists with a different settlement request"};
        }
        return concurrent;
      }
      const state = this.#loadState(db);
      const projection = state.goals[goalId];
      if (projection === undefined) protocol(`Goal is not enrolled: ${goalId}`);
      const rows = projection.egm_reservations;
      if (!Array.isArray(rows)) protocol("Goal egm_reservations must be an array");
      const currentMatches = rows.filter((row) => (row as {reservation_id?: unknown}).reservation_id === reservationId);
      if (currentMatches.length !== 1) protocol(`EGM reservation is missing or ambiguous: ${reservationId}`);
      const current = currentMatches[0] as EgmReservation;
      if (current.state !== "validating" || current.revision !== observedReservation.revision) {
        db.exec("ROLLBACK");
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: state.goal_revisions[goalId]!, index_revision: state.index_revision,
          cursor: null, reason_code: "stale_revision", reason: "reservation changed during controller verification"};
      }
      assertControllerVerificationBinding(current, verification);
      const settled: EgmReservation = Object.freeze({
        ...current,
        state: "fill_settled",
        grant_state: "closed",
        controller_verification: verification,
        settlement_operation_id: operationId,
        revision: current.revision + 1,
        updated_at: now,
      });
      // Re-evaluate time and lease at the commit boundary after all controller checks.
      const nowMs = Date.parse(now);
      if (!Number.isFinite(nowMs) || nowMs < Date.parse(current.updated_at)) {
        db.exec("ROLLBACK");
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: state.goal_revisions[goalId]!, index_revision: state.index_revision,
          cursor: null, reason_code: "invalid_identity", reason: "settlement time is invalid or precedes the current reservation revision"};
      }
      assertCurrentLease(current, leaseFact, now);
      const nextRows = rows.map((row) => row === current ? settled : row).sort((left, right) =>
        String((left as {reservation_id?: unknown}).reservation_id).localeCompare(String((right as {reservation_id?: unknown}).reservation_id)));
      const nextProjection = {...projection, egm_reservations: nextRows};
      const previousBundleSha256 = canonicalAuthoritySha256({goal_id: goalId, goal_projection: projection,
        checkout_index: state.checkout_index, index_revision: state.index_revision});
      const nextGoalRevision = createHash("sha256")
        .update(`${state.goal_revisions[goalId]}\0${requestDigest}\0${previousBundleSha256}`).digest("hex");
      const nextIndexRevision = state.index_revision;
      const commit = {
        schema_version: "loopx_egm_canonical_bundle_v0",
        operation_id: operationId,
        goal_id: goalId,
        expected_goal_revision: state.goal_revisions[goalId]!,
        expected_index_revision: state.index_revision,
        next_goal_projection: nextProjection,
        next_goal_revision: nextGoalRevision,
        next_index_revision: nextIndexRevision,
        checkout_index_upserts: [],
        checkout_index_retires: [],
        mutation_sha256: requestDigest,
        previous_bundle_sha256: previousBundleSha256,
        next_bundle_sha256: canonicalAuthoritySha256({goal_id: goalId, goal_projection: nextProjection,
          goal_revision: nextGoalRevision, checkout_index: state.checkout_index, index_revision: nextIndexRevision}),
      };
      const commitJson = encode(commit);
      const commitDigest = canonicalAuthoritySha256(commit);
      const cursor = db.prepare("INSERT INTO egm_commits(operation_id, goal_id, commit_digest, mutation_digest, commit_json) VALUES (?, ?, ?, ?, ?)")
        .run(operationId, goalId, commitDigest, requestDigest, commitJson);
      db.prepare("INSERT INTO goal_heads VALUES (?, ?, ?, ?) ON CONFLICT(goal_id) DO UPDATE SET goal_revision = excluded.goal_revision, projection = excluded.projection, projection_digest = excluded.projection_digest")
        .run(goalId, nextGoalRevision, encode(nextProjection), canonicalAuthoritySha256(nextProjection));
      const result: EgmSqliteBundleResult = {status: "applied", operation_id: operationId, goal_id: goalId,
        goal_revision: nextGoalRevision, index_revision: nextIndexRevision, cursor: String(cursor.lastInsertRowid)};
      db.prepare("INSERT INTO egm_receipts VALUES (?, ?, ?, ?)").run(operationId, cursor.lastInsertRowid, goalId, encode(result));
      committing = true;
      db.exec("COMMIT");
      committing = false;
      return result;
    } catch (error) {
      try { db.exec("ROLLBACK"); } catch { /* close also abandons the transaction */ }
      if (!committing && error instanceof EgmModelError && ["index_conflict", "stale_revision", "lease_mismatch", "lease_inactive", "invalid_identity", "receipt_not_eligible", "invalid_transition", "release_not_proven", "launch_not_issued"].includes(error.code)) {
        return {status: "conflict", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null, reason_code: error.code, reason: error.message};
      }
      return {status: committing ? "ambiguous" : "failed", operation_id: operationId, goal_id: goalId, goal_revision: null, index_revision: null, cursor: null,
        reason_code: committing ? "commit_outcome_unknown" : "provider_transaction_failed", reason: error instanceof Error ? error.message : String(error)};
    }
  }

  readReceipt(operationId: string): EgmSqliteBundleResult | null {
    const db = this.#database();
    db.exec("BEGIN");
    try { return this.#verifiedReceipt(db, requireToken(operationId, "operation_id")); }
    finally { db.exec("ROLLBACK"); }
  }

  hasRetainedEnrollment(operationId: string, goalId: string, goalRevision: string): boolean {
    const db = this.#database();
    db.exec("BEGIN");
    try {
      const receipt = this.#verifiedReceipt(db, requireToken(operationId, "operation_id"));
      return receipt?.status === "applied" && receipt.goal_id === goalId && receipt.goal_revision === goalRevision;
    } finally { db.exec("ROLLBACK"); }
  }

  identity(): string {
    const db = this.#database();
    const row = db.prepare("SELECT store_identity FROM metadata WHERE singleton = 1").get();
    if (row === undefined) protocol("EGM SQLite bundle store metadata is missing");
    return String(row.store_identity);
  }
}
