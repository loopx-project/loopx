import {parseWireExactGoalRef, readGoalAcceptanceLifecycle, sameExactGoalRef} from "../goals/acceptance_lifecycle.ts";
import {configuredGoalChecks} from "../goals/acceptance_contract.ts";
/** Byte-bounded canonical reads. Continuations are positions in one immutable
 * provider revision, never permission to combine independently current heads. */
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {MAX_LOCAL_SNAPSHOT_BYTES} from "../effect_runtime_snapshot.ts";
import {decodeProjectionReadback, confirmProjectionReadback} from "../todos/projection_delivery.ts";
import {authorityStoreSourceAuthority, readAuthoritySnapshot, type AuthorityStore} from "./authority_store.ts";
import {AuthorityStoreProtocolError, canonicalAuthoritySha256, hasExactAuthorityKeys, requireAuthorityStoreId} from "./authority_store_codec.ts";
import {canonicalTodoCollection} from "./local_authority_read.ts";
import {canonicalAuthorityRouteFailure, requireCanonicalAuthority} from "./local_authority_write.ts";
import {openRuntimeAuthorityStore, requireLocalAuthorityRuntimeRoot, localAuthorityOpenFailure,
  type LocalAuthorityProviderDependencies} from "./local_authority_provider.ts";

import {LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_REQUEST_SCHEMA as CANONICAL_SNAPSHOT_PAGE_REQUEST,
  LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_RESULT_SCHEMA as CANONICAL_SNAPSHOT_PAGE_RESULT} from "./coordination_state_contract.generated.ts";
export {CANONICAL_SNAPSHOT_PAGE_REQUEST, CANONICAL_SNAPSHOT_PAGE_RESULT};
// Leave room for the RPC envelope below the unchanged 2 MiB transport limit.
export const CANONICAL_SNAPSHOT_PAGE_BYTES = 1792 * 1024;
export const CANONICAL_SNAPSHOT_PAGE_ITEMS = 4096;
// The private file already has a 64 MiB transport ceiling. Reserve the entire
// 2 MiB request ceiling for its response envelope (including the request id).
export const CANONICAL_SNAPSHOT_LOCAL_BYTES = MAX_LOCAL_SNAPSHOT_BYTES - 2 * 1024 * 1024;
interface Snapshot extends JsonObject {
  goal_id: string; store_identity: string; provider_revision: string; cursor: string;
  query_sha256: string; todo_count: number; lease_count: number;
}
interface Position {snapshot: Snapshot; todo_offset: number; lease_offset: number}
class SnapshotReadError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {super(message); this.code = code;}
}
function check(condition: unknown, code: string, message: string): asserts condition {
  if (!condition) throw new SnapshotReadError(code, message);
}
function count(value: unknown): number {
  check(typeof value === "number" && Number.isSafeInteger(value) && value >= 0,
    "canonical_snapshot_request_invalid", "snapshot position must be a non-negative safe integer");
  return value;
}
function decodePosition(value: unknown): Position | null {
  if (value === null) return null;
  const row = requireJsonObject(value, "snapshot continuation");
  check(hasExactAuthorityKeys(row, ["snapshot", "todo_offset", "lease_offset"]),
    "canonical_snapshot_request_invalid", "invalid continuation fields");
  const raw = requireJsonObject(row.snapshot, "snapshot identity");
  check(hasExactAuthorityKeys(raw, ["goal_id", "store_identity", "provider_revision", "cursor", "query_sha256", "todo_count", "lease_count"]),
    "canonical_snapshot_request_invalid", "invalid snapshot fields");
  const snapshot: Snapshot = {
    goal_id: requireAuthorityStoreId(raw.goal_id, "goal id"),
    store_identity: requireAuthorityStoreId(raw.store_identity, "store identity"),
    provider_revision: requireAuthorityStoreId(raw.provider_revision, "provider revision"),
    cursor: requireAuthorityStoreId(raw.cursor, "cursor"),
    query_sha256: requireAuthorityStoreId(raw.query_sha256, "query digest"),
    todo_count: count(raw.todo_count), lease_count: count(raw.lease_count),
  };
  const todo = count(row.todo_offset), lease = count(row.lease_offset);
  check(todo <= snapshot.todo_count && lease <= snapshot.lease_count && todo + lease > 0 &&
    todo + lease < snapshot.todo_count + snapshot.lease_count && (lease === 0 || todo === snapshot.todo_count),
  "canonical_snapshot_request_invalid", "continuation must advance within the ordered snapshot");
  return {snapshot, todo_offset: todo, lease_offset: lease};
}

/** Exported for provider conformance, using the same store contract as the
 * shipped local entrypoint. No test-only pagination implementation is used. */
export async function readCanonicalSnapshotFromStore(value: unknown, store: AuthorityStore,
  completeBytes = 0): Promise<JsonObject> {
  const input = requireJsonObject(value, "canonical snapshot request");
  const ref = Object.hasOwn(input, "goal_ref") ? parseWireExactGoalRef(input.goal_ref, "snapshot goal_ref") : null;
  const leaseOnly = Object.hasOwn(input, "lease_todo_ids");
  const omitConfirmed = Object.hasOwn(input, "omit_confirmed_todos");
  check(hasExactAuthorityKeys(input, ["schema_version", "runtime_root", "goal_id", "include_leases", "projection_readback", "after",
    ...(ref ? ["goal_ref"] : []), ...(leaseOnly ? ["lease_todo_ids"] : []),
    ...(omitConfirmed ? ["omit_confirmed_todos"] : [])]) &&
    input.schema_version === CANONICAL_SNAPSHOT_PAGE_REQUEST && typeof input.include_leases === "boolean",
  "canonical_snapshot_request_invalid", "invalid canonical snapshot request");
  const selectedLeaseIds = input.lease_todo_ids;
  check(!leaseOnly || input.include_leases && input.projection_readback === null && Array.isArray(selectedLeaseIds),
    "canonical_snapshot_request_invalid", "lease selection requires Todo ids, leases enabled and no projection confirmation");
  const leaseSelection = Array.isArray(selectedLeaseIds)
    ? new Set(selectedLeaseIds.map(id => requireAuthorityStoreId(id, "lease Todo id"))) : null;
  const goal = requireAuthorityStoreId(input.goal_id, "goal id");
  check(!ref || (ref.goal_id === goal && input.include_leases === false && input.projection_readback === null),
    "canonical_snapshot_request_invalid", "exact Goal snapshots require a matching read-only Todo request");
  const after = decodePosition(input.after);
  const readback = input.projection_readback === null ? null : decodeProjectionReadback(input.projection_readback);
  check(!omitConfirmed || (input.omit_confirmed_todos === true && readback !== null &&
    !input.include_leases && !ref && !leaseOnly),
    "canonical_snapshot_request_invalid", "row omission requires a projection confirmation without leases or Goal selection");
  const source = authorityStoreSourceAuthority(store);
  const base = {schema_version: CANONICAL_SNAPSHOT_PAGE_RESULT, source_authority: source,
    decision_read_from_provider: true, legacy_fallback_used: false};
  const {identity, authority: head} = await readAuthoritySnapshot(store);
  if (identity.status !== "available") {
    // A promoted but absent store has the same caller contract as the old
    // single-read path: recovery must see "missing". Identity is unavailable
    // before a store exists, so distinguish absence from an identity failure
    // without opening a replacement authority.
    if (identity.status === "unavailable") {
      if (head.status === "missing") return {...base, ...head};
    }
    return {...base, ...identity};
  }
  if (head.status !== "loaded") return {...base, ...head};
  if (ref) {
    const lifecycle = readGoalAcceptanceLifecycle(head.head, goal);
    const intent = head.head.shared_goal_intent === undefined ? null :
      (await import("../goals/goal_amendment_authority.ts")).sharedGoalIntentRef(head.head);
    // Require positive lifetime evidence and reject disagreement between owners.
    check((lifecycle !== null || intent !== null) &&
      (!lifecycle || (lifecycle.state === "active" && sameExactGoalRef(lifecycle.goal_ref, ref))) &&
      (!intent || sameExactGoalRef(intent, ref)),
      "canonical_snapshot_changed", "canonical Todo lifetime is unavailable or has changed");
  }
  const query = canonicalAuthoritySha256({goal_id: goal, ...(ref ? {goal_ref: ref} : {}), include_leases: input.include_leases, projection_readback: readback,
    ...(leaseSelection === null ? {} : {lease_todo_ids: [...leaseSelection].sort()}),
    ...(omitConfirmed ? {omit_confirmed_todos: true} : {})});
  // Fail before expensive projection work when a continuation is already stale.
  if (after !== null) check(after.snapshot.goal_id === goal && after.snapshot.store_identity === identity.store_identity &&
    after.snapshot.provider_revision === head.provider_revision && after.snapshot.cursor === head.cursor &&
    after.snapshot.query_sha256 === query,
  "canonical_snapshot_changed", "canonical snapshot changed; restart the complete read, never append a newer page");
  let collection: ReturnType<typeof canonicalTodoCollection>;
  try {
    collection = canonicalTodoCollection(head.head, goal, input.include_leases);
  } catch (error) {
    // The request is already decoded. A rejected persisted contract belongs to
    // the reader/authority boundary, not to the caller's request arguments.
    if (!(error instanceof AuthorityStoreProtocolError)) throw error;
    throw new SnapshotReadError("canonical_snapshot_projection_invalid", error.message);
  }
  const {projection, todoReadModel: readModel, leaseIndex: leases, acceptance, oracleObservationBasis, projectWorkGuards} = collection;
  // Validate the full canonical source first. Only the transported rows and
  // Todo-specific metadata are scoped to this read.
  const confirmation = readback === null ? null : confirmProjectionReadback(readback, head.provider_revision);
  // A durable matching projection needs only its source proof. A stale result
  // retains the complete snapshot for the existing retry owner, including when
  // its attempt bound or pinned target ends this call with pending delivery.
  const omitTodos = omitConfirmed && confirmation !== null && confirmation.status !== "pending";
  const metadataOnly = leaseOnly || omitTodos;
  const todoIds = metadataOnly ? [] : projection.todo_ids;
  const allLeaseIds = leases?.lease_todo_ids ?? [];
  const leaseIds = leaseSelection === null ? allLeaseIds : allLeaseIds.filter(id => leaseSelection.has(id));
  const hasChecks = !metadataOnly && configuredGoalChecks(acceptance);
  const snapshot: Snapshot = {goal_id: goal, store_identity: identity.store_identity,
    provider_revision: head.provider_revision, cursor: head.cursor, query_sha256: query,
    todo_count: todoIds.length, lease_count: leaseIds.length};
  if (after !== null) check(after.snapshot.todo_count === snapshot.todo_count && after.snapshot.lease_count === snapshot.lease_count,
    "canonical_snapshot_changed", "snapshot population changed");
  const observedIdentity = await store.storeIdentity();
  check(observedIdentity.status === "available" && observedIdentity.store_identity === identity.store_identity,
    "canonical_snapshot_changed", "store incarnation changed while loading the snapshot");
  const todoStart = after?.todo_offset ?? 0, leaseStart = after?.lease_offset ?? 0;
  const metadata = {todo_read_model: readModel,
    ...(!metadataOnly && (hasChecks || acceptance.outcome_requirements || acceptance.goal_objective) ? {goal_acceptance_contract: acceptance} : {}),
    ...(metadataOnly || oracleObservationBasis === null ? {} : {goal_acceptance_oracle_observation_basis: oracleObservationBasis}),
    handoff_mode: head.head.handoff_mode ?? "legacy",
    ...(confirmation === null ? {} : {projection_readback: confirmation})};
  function result(chosenTodos: readonly string[], chosenLeases: readonly string[], guards: JsonObject): JsonObject {
    const todoEnd = todoStart + chosenTodos.length, leaseEnd = leaseStart + chosenLeases.length;
    return {...base, status: "page", snapshot, metadata,
      todos: chosenTodos.map(id => projection.todos.get(id)!),
      ...(leases === null ? {} : {leases: chosenLeases.map(id => leases.leases.get(id)!)}),
      ...(!hasChecks ? {} : {goal_acceptance_work_guards: Object.fromEntries(
        chosenTodos.filter(id => Object.hasOwn(guards, id)).map(id => [id, guards[id]]))}),
      next: todoEnd === snapshot.todo_count && leaseEnd === snapshot.lease_count ? null :
        {snapshot, todo_offset: todoEnd, lease_offset: leaseEnd}};
  }
  const bytes = (result: JsonObject) => Buffer.byteLength(JSON.stringify(result), "utf8");
  // Only a new complete read may use the explicit private-file entrypoint.
  // Reuse this same admission, metadata and identity; never cache a provider
  // head between RPCs or substitute the older unguarded todo_list endpoint.
  let completeGuards: JsonObject | null = null;
  if (after === null && completeBytes > 0) {
    completeGuards = hasChecks ? projectWorkGuards(todoIds) : {};
    const complete = result(todoIds, leaseIds, completeGuards);
    if (completeBytes === Number.POSITIVE_INFINITY ||
        bytes(complete) <= Math.min(completeBytes, CANONICAL_SNAPSHOT_LOCAL_BYTES)) {
      return complete;
    }
  }
  // A snapshot beyond the private-file capacity still uses the original page
  // bounds and continuation checks. No lost oversized response or retry occurs.
  const pageTodoIds = todoIds.slice(todoStart, todoStart + CANONICAL_SNAPSHOT_PAGE_ITEMS);
  const pageLeaseIds = leaseIds.slice(leaseStart, leaseStart + CANONICAL_SNAPSHOT_PAGE_ITEMS - pageTodoIds.length);
  const guards = completeGuards ?? (hasChecks ? projectWorkGuards(pageTodoIds) : {});
  const page = (size: number) => result(pageTodoIds.slice(0, size),
    pageLeaseIds.slice(0, Math.max(0, size - pageTodoIds.length)), guards);
  const available = pageTodoIds.length + pageLeaseIds.length;
  const complete = page(available);
  if (bytes(complete) <= CANONICAL_SNAPSHOT_PAGE_BYTES) return complete;
  check(bytes(page(0)) <= CANONICAL_SNAPSHOT_PAGE_BYTES, "canonical_snapshot_metadata_too_large", "snapshot metadata exceeds the page budget");
  let low = 0, high = available;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (bytes(page(middle)) <= CANONICAL_SNAPSHOT_PAGE_BYTES) low = middle;
    else high = middle - 1;
  }
  check(available === 0 || low > 0, "canonical_snapshot_record_too_large", "one canonical record exceeds the page budget; records are never truncated");
  return page(low);
}

/** Read-only RPC owner. A failed page never supplies a partial success or a
 * legacy fallback; the client must discard any earlier pages of that read. */
export async function readCanonicalSnapshotPage(value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {}, completeBytes = 0): Promise<JsonObject> {
  try {
    const input = requireJsonObject(value, "canonical snapshot request");
    const root = requireLocalAuthorityRuntimeRoot(input.runtime_root);
    const goal = requireAuthorityStoreId(input.goal_id, "goal id");
    await requireCanonicalAuthority(root, goal, "todo_snapshot");
    const store = await openRuntimeAuthorityStore(root, goal, dependencies, {existingOnly: true});
    return await readCanonicalSnapshotFromStore(input, store, completeBytes);
  } catch (error) {
    return {schema_version: CANONICAL_SNAPSHOT_PAGE_RESULT, status: "failed",
      reason_code: error instanceof SnapshotReadError ? error.code : "canonical_snapshot_request_invalid",
      reason: error instanceof Error ? error.message : "canonical snapshot read failed",
      decision_read_from_provider: true, legacy_fallback_used: false,
      ...localAuthorityOpenFailure(error), ...canonicalAuthorityRouteFailure(error)};
  }
}

/** Same canonical contract, opting into the existing same-UID file transport.
 * Too-large collections keep bounded pages; failures never supply partial rows. */
export async function readCanonicalSnapshot(value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {}): Promise<JsonObject> {
  return readCanonicalSnapshotPage(value, dependencies, CANONICAL_SNAPSHOT_LOCAL_BYTES);
}

/** Same canonical contract for in-process Node callers that immediately consume
 * the complete validated snapshot without RPC framing serialization. */
export async function readCanonicalSnapshotInProcess(value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {}): Promise<JsonObject> {
  return readCanonicalSnapshotPage(value, dependencies, Number.POSITIVE_INFINITY);
}
