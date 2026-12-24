import { resolve, sep } from "node:path";
import type { JsonObject } from "../effect_program.ts";

/**
 * Bounded in-process proof cache for live SQLite authority heads.
 *
 * Every hit still reads `metadata`, `head`, `commits` bounds, the head commit
 * row, parent digest, and checkpoint existence inside the active SQLite
 * transaction, and requires exact bit-for-bit equality across all persisted
 * columns before skipping redundant canonical re-serialization and SHA-256
 * verification. Callers always receive a freshly `JSON.parse()`d object.
 */
export interface VerifiedSqliteHeadProof {
  readonly identity: string;
  readonly sequence: string;
  readonly stateDigest: string;
  readonly rawProjection: string;
  readonly operationId: string;
  readonly commitDigest: string;
  readonly parentStateDigest: string | null;
  readonly rawDelta: string;
  readonly rawEvents: string;
  readonly rawReceipts: string;
}

const MAX_VERIFIED_HEAD_ENTRIES = 16;
const MAX_CACHED_PROJECTION_BYTES = 2 * 1024 * 1024;
const MAX_CACHED_PROOF_BYTES = 4 * 1024 * 1024;
const verifiedHeads = new Map<string, VerifiedSqliteHeadProof>();
const verifiedProjectionProofs = new WeakMap<JsonObject, { key: string; proof: VerifiedSqliteHeadProof }>();
const verifiedTodoReadModels = new WeakMap<VerifiedSqliteHeadProof, Map<string, JsonObject>>();

function proofByteLength(proof: VerifiedSqliteHeadProof): number {
  let bytes = 0;
  for (const value of [
    proof.identity,
    proof.sequence,
    proof.stateDigest,
    proof.rawProjection,
    proof.operationId,
    proof.commitDigest,
    proof.parentStateDigest,
    proof.rawDelta,
    proof.rawEvents,
    proof.rawReceipts,
  ]) {
    if (value !== null) bytes += Buffer.byteLength(value, "utf8");
  }
  return bytes;
}

export function matchVerifiedSqliteHead(
  dbPath: string,
  identity: string,
  sequence: string,
  stateDigest: unknown,
  rawProjection: unknown,
  retained: Record<string, unknown> | undefined,
): boolean {
  if (retained === undefined || typeof rawProjection !== "string" || typeof stateDigest !== "string") {
    return false;
  }
  const key = resolve(dbPath);
  const cached = verifiedHeads.get(key);
  if (cached === undefined) return false;
  if (
    cached.identity !== identity ||
    cached.sequence !== sequence ||
    cached.stateDigest !== stateDigest ||
    cached.rawProjection !== rawProjection ||
    retained.sequence !== sequence ||
    retained.state_digest !== stateDigest ||
    retained.operation_id !== cached.operationId ||
    retained.commit_digest !== cached.commitDigest ||
    retained.parent_state_digest !== cached.parentStateDigest ||
    retained.delta !== cached.rawDelta ||
    retained.events !== cached.rawEvents ||
    retained.receipts !== cached.rawReceipts
  ) {
    return false;
  }
  verifiedHeads.delete(key);
  verifiedHeads.set(key, cached);
  return true;
}

export function recordVerifiedSqliteHead(
  dbPath: string,
  proof: VerifiedSqliteHeadProof,
): void {
  if (
    Buffer.byteLength(proof.rawProjection, "utf8") > MAX_CACHED_PROJECTION_BYTES ||
    proofByteLength(proof) > MAX_CACHED_PROOF_BYTES
  ) {
    return;
  }
  const key = resolve(dbPath);
  verifiedHeads.delete(key);
  verifiedHeads.set(key, proof);
  while (verifiedHeads.size > MAX_VERIFIED_HEAD_ENTRIES) {
    const oldest = verifiedHeads.keys().next().value;
    if (oldest === undefined) break;
    verifiedHeads.delete(oldest);
  }
}

export function evictVerifiedSqliteHead(pathOrPrefix?: string): void {
  if (pathOrPrefix === undefined) {
    verifiedHeads.clear();
    return;
  }
  const target = resolve(pathOrPrefix);
  const prefix = target.endsWith(sep) ? target : `${target}${sep}`;
  for (const key of [...verifiedHeads.keys()]) {
    if (key === target || key.startsWith(prefix)) {
      verifiedHeads.delete(key);
    }
  }
}

export function tagVerifiedSqliteProjection(projection: JsonObject, dbPath: string): void {
  const key = resolve(dbPath);
  const proof = verifiedHeads.get(key);
  if (proof !== undefined) {
    verifiedProjectionProofs.set(projection, { key, proof });
  }
}

export function getVerifiedSqliteTodoReadModel(
  projection: JsonObject,
  goalId: string,
): JsonObject | undefined {
  const tagged = verifiedProjectionProofs.get(projection);
  if (tagged === undefined || verifiedHeads.get(tagged.key) !== tagged.proof) {
    return undefined;
  }
  return verifiedTodoReadModels.get(tagged.proof)?.get(goalId);
}

export function recordVerifiedSqliteTodoReadModel(
  projection: JsonObject,
  goalId: string,
  readModel: JsonObject,
): void {
  const tagged = verifiedProjectionProofs.get(projection);
  if (tagged === undefined || verifiedHeads.get(tagged.key) !== tagged.proof) {
    return;
  }
  let byGoal = verifiedTodoReadModels.get(tagged.proof);
  if (byGoal === undefined) {
    byGoal = new Map();
    verifiedTodoReadModels.set(tagged.proof, byGoal);
  }
  byGoal.set(goalId, readModel);
}
