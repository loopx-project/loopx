/** Pure canonical EGM bundle planner.
 *
 * One bundle mutation updates the owning Goal projection and the provider-wide
 * checkout index in the same logical transaction. This module performs no I/O;
 * the provider adapter must persist the returned envelope atomically.
 */

import { createHash } from "node:crypto";

import type { JsonObject } from "../effect_program.ts";
import { canonicalAuthorityObject } from "../coordination/authority_store_codec.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { leaseOwnerRejection } from "../work_items/task_lease_eligibility.ts";
import {
  EgmModelError,
  assertCheckoutIndexConsistency,
  createCheckoutIndexEntries,
  createReservation,
  retireCheckoutIndexEntries,
  transitionReservation,
  type EgmCheckoutIndexEntry,
  type EgmLeaseReadFact,
  type EgmReservation,
  type EgmReserveInput,
  type EgmTransition,
} from "./model.ts";

export const EGM_BUNDLE_SCHEMA_VERSION = "loopx_egm_canonical_bundle_v0";

export interface EgmBundleState {
  readonly goals: Readonly<Record<string, JsonObject>>;
  readonly goal_revisions: Readonly<Record<string, string>>;
  readonly checkout_index: Readonly<Record<string, EgmCheckoutIndexEntry>>;
  readonly index_revision: string;
}

export interface EgmReserveBundle {
  readonly kind: "reserve";
  readonly operation_id: string;
  readonly expected_goal_revision: string;
  readonly expected_index_revision: string;
  readonly reservation: EgmReserveInput;
}

export interface EgmTransitionBundle {
  readonly kind: "transition";
  readonly operation_id: string;
  readonly goal_id: string;
  readonly reservation_id: string;
  readonly expected_goal_revision: string;
  readonly expected_index_revision: string;
  readonly expected_reservation_revision: number;
  readonly transition: EgmTransition;
  readonly lease_fact: EgmLeaseReadFact;
  readonly todo_mutation?: {readonly todo_id: string; readonly new_owner: string; readonly updated_at: string};
  readonly lease_mutation?: {readonly todo_id: string; readonly new_owner: string; readonly lease_epoch: number; readonly new_idempotency_key: string; readonly ttl_seconds: number; readonly updated_at: string};
}

export type EgmBundleMutation = EgmReserveBundle | EgmTransitionBundle;

export interface EgmBundleCommit {
  readonly schema_version: typeof EGM_BUNDLE_SCHEMA_VERSION;
  readonly operation_id: string;
  readonly goal_id: string;
  readonly expected_goal_revision: string | null;
  readonly expected_index_revision: string;
  readonly next_goal_projection: JsonObject;
  readonly next_goal_revision: string;
  readonly next_index_revision: string;
  readonly checkout_index_upserts: readonly EgmCheckoutIndexEntry[];
  readonly checkout_index_retires: readonly string[];
  readonly mutation_sha256: string;
  readonly previous_bundle_sha256: string;
  readonly next_bundle_sha256: string;
}

export interface EgmBundleApplyResult {
  readonly state: EgmBundleState;
  readonly commit: EgmBundleCommit;
}

function fail(code: EgmModelError["code"], message: string): never {
  throw new EgmModelError(code, message);
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value !== null && typeof value === "object") {
    return `{${Object.keys(value as JsonObject).sort().map((key) =>
      `${JSON.stringify(key)}:${canonical((value as JsonObject)[key])}`,
    ).join(",")}}`;
  }
  return JSON.stringify(value);
}

function digest(value: unknown): string {
  return createHash("sha256").update(canonical(value), "utf8").digest("hex");
}

function goalProjection(state: EgmBundleState, goalId: string): JsonObject {
  const projection = state.goals[goalId];
  if (projection === undefined) fail("invalid_identity", `Goal projection is missing: ${goalId}`);
  if (projection.goal_id !== goalId) fail("invalid_identity", `Goal projection identity mismatch: ${goalId}`);
  return projection;
}

function reservations(projection: JsonObject): EgmReservation[] {
  const value = projection.egm_reservations;
  if (value === undefined) return [];
  if (!Array.isArray(value)) fail("index_inconsistent", "Goal egm_reservations must be an array");
  return value as EgmReservation[];
}

function setReservations(projection: JsonObject, next: readonly EgmReservation[]): JsonObject {
  return {...projection, egm_reservations: [...next].sort((left, right) => left.reservation_id.localeCompare(right.reservation_id))};
}

function indexMap(state: EgmBundleState): Map<string, EgmCheckoutIndexEntry> {
  return new Map(Object.entries(state.checkout_index));
}

function indexObject(index: ReadonlyMap<string, EgmCheckoutIndexEntry>): Record<string, EgmCheckoutIndexEntry> {
  return Object.fromEntries([...index.entries()].sort(([left], [right]) => left.localeCompare(right)));
}

function reservationById(projection: JsonObject, reservationId: string): EgmReservation {
  const found = reservations(projection).filter((reservation) => reservation.reservation_id === reservationId);
  if (found.length !== 1) fail("invalid_identity", `EGM reservation is missing or ambiguous: ${reservationId}`);
  return found[0]!;
}

function assertExpectedRevisions(state: EgmBundleState, goalId: string, expectedGoalRevision: string, expectedIndexRevision: string): void {
  if (!BARE_SHA256_PATTERN.test(expectedGoalRevision) || !BARE_SHA256_PATTERN.test(expectedIndexRevision)) {
    fail("invalid_identity", "expected Goal and index revisions must be lowercase SHA-256 digests");
  }
  if (state.goal_revisions[goalId] !== expectedGoalRevision) {
    fail("stale_revision", `Goal revision changed before bundle commit: ${goalId}`);
  }
  if (state.index_revision !== expectedIndexRevision) {
    fail("stale_revision", "checkout index revision changed before bundle commit");
  }
}

function assertUniqueReservationId(state: EgmBundleState, reservationId: string): void {
  for (const projection of Object.values(state.goals)) {
    if (reservations(projection).some((reservation) => reservation.reservation_id === reservationId)) {
      fail("index_conflict", `reservation id already exists: ${reservationId}`);
    }
  }
}

function replaceReservation(projection: JsonObject, reservation: EgmReservation): JsonObject {
  const current = reservations(projection);
  const index = current.findIndex((entry) => entry.reservation_id === reservation.reservation_id);
  if (index < 0) fail("invalid_identity", `EGM reservation is missing: ${reservation.reservation_id}`);
  const next = [...current];
  next[index] = reservation;
  return setReservations(projection, next);
}

function assertIndexMatchesReservation(
  state: EgmBundleState,
  reservation: EgmReservation,
): void {
  assertCheckoutIndexConsistency(reservation, indexMap(state));
}

function replaceRecord(records: unknown, idField: string, id: string, record: JsonObject, label: string): JsonObject[] {
  if (!Array.isArray(records)) fail("invalid_identity", `${label} projection must be an array`);
  const index = records.findIndex((entry) => entry !== null && typeof entry === "object" && (entry as JsonObject)[idField] === id);
  if (index < 0) fail("invalid_identity", `${label} record is missing: ${id}`);
  const next = [...records] as JsonObject[];
  next[index] = record;
  return next;
}

function applyClaimAuthority(projection: JsonObject, previous: EgmReservation, reservation: EgmReservation, mutation: EgmTransitionBundle, now: string): JsonObject {
  if (mutation.todo_mutation === undefined || mutation.lease_mutation === undefined) {
    fail("invalid_transition", "claim requires atomic Todo and lease mutations");
  }
  const todoPatch = mutation.todo_mutation;
  const leasePatch = mutation.lease_mutation;
  if (todoPatch.todo_id !== reservation.todo_id || leasePatch.todo_id !== reservation.todo_id ||
      todoPatch.new_owner !== reservation.lease.owner || leasePatch.new_owner !== reservation.lease.owner) {
    fail("lease_mismatch", "claim patches do not match the reservation owner and Todo");
  }
  if (!Array.isArray(projection.todos) || !Array.isArray(projection.leases)) {
    fail("invalid_identity", "canonical projection must contain Todo and lease arrays");
  }
  const todoIndex = projection.todos.findIndex((row) => row !== null && typeof row === "object" && (row as JsonObject).todo_id === reservation.todo_id);
  const leaseIndex = projection.leases.findIndex((row) => row !== null && typeof row === "object" && (row as JsonObject).todo_id === reservation.todo_id);
  if (todoIndex < 0 || leaseIndex < 0) fail("invalid_identity", "claim Todo or lease record is missing");
  const todo = canonicalAuthorityObject(projection.todos[todoIndex], "claim Todo");
  const lease = canonicalAuthorityObject(projection.leases[leaseIndex], "claim lease");
  if (projection.handoff_mode !== "hard_lease" || !Array.isArray(projection.registered_agents) ||
      projection.registered_agents.some((agent) => typeof agent !== "string")) {
    fail("lease_mismatch", "claim transfer requires hard_lease mode and registered agents");
  }
  const registered = projection.registered_agents as string[];
  if (todo.goal_id !== reservation.goal_id || todo.status !== "open" || todo.role !== "agent" || todo.claimed_by !== previous.lease.owner ||
      todo.archive_state !== "active" || !Array.isArray(todo.excluded_agents)) {
    fail("lease_mismatch", "existing Todo is not an active open agent Todo owned by the reservation executor");
  }
  if (leaseOwnerRejection(todo as never, previous.lease.owner, registered) !== null ||
      leaseOwnerRejection({...todo, claimed_by: todoPatch.new_owner} as never, todoPatch.new_owner, registered) !== null) {
    fail("lease_mismatch", "source or target owner fails canonical lease eligibility");
  }
  if (lease.schema_version !== "task_lease_v0" || lease.goal_id !== reservation.goal_id || lease.owner !== previous.lease.owner ||
      lease.idempotency_key !== previous.lease.lease_idempotency_key || lease.lease_epoch !== previous.lease.lease_epoch ||
      lease.status !== "active" || typeof lease.idempotency_key !== "string" || lease.idempotency_key.length === 0 ||
      !Number.isSafeInteger(lease.version) || !Array.isArray(lease.write_scopes) || lease.write_scopes.some((scope) => typeof scope !== "string") ||
      typeof lease.expires_at !== "string" || !Number.isFinite(Date.parse(lease.expires_at)) || Date.parse(lease.expires_at) <= Date.parse(now)) {
    fail("lease_mismatch", "existing lease is not the active canonical acquisition for this reservation");
  }
  if (!/^[A-Za-z0-9_.:-]{1,160}$/u.test(todoPatch.new_owner) || !/^[A-Za-z0-9_.:-]{1,160}$/u.test(leasePatch.new_idempotency_key) ||
      leasePatch.new_idempotency_key === lease.idempotency_key || leasePatch.new_idempotency_key !== reservation.lease.lease_idempotency_key ||
      !Number.isSafeInteger(leasePatch.lease_epoch) ||
      leasePatch.lease_epoch !== reservation.lease.lease_epoch || leasePatch.lease_epoch <= previous.lease.lease_epoch ||
      !Number.isSafeInteger(leasePatch.ttl_seconds) || leasePatch.ttl_seconds < 1 || leasePatch.ttl_seconds > 86_400 ||
      todoPatch.updated_at !== now || leasePatch.updated_at !== now ||
      Date.parse(todoPatch.updated_at) < Date.parse(String(todo.updated_at)) || Date.parse(leasePatch.updated_at) < Date.parse(String(lease.updated_at))) {
    fail("invalid_identity", "claim owner, epoch, idempotency key, TTL, or timestamps are invalid");
  }
  const nextTodo = {...todo, claimed_by: todoPatch.new_owner, updated_at: now};
  const nextLease = {...lease, owner: leasePatch.new_owner, idempotency_key: leasePatch.new_idempotency_key,
    version: Number(lease.version) + 1, lease_epoch: leasePatch.lease_epoch, updated_at: now,
    expires_at: new Date(Date.parse(now) + leasePatch.ttl_seconds * 1000).toISOString()};
  const todos = [...projection.todos] as JsonObject[];
  const leases = [...projection.leases] as JsonObject[];
  todos[todoIndex] = nextTodo;
  leases[leaseIndex] = nextLease;
  return {...projection, todos, leases};
}

function buildCommit(input: {
  operationId: string;
  goalId: string;
  state: EgmBundleState;
  nextGoalProjection: JsonObject;
  index: ReadonlyMap<string, EgmCheckoutIndexEntry>;
  mutation: EgmBundleMutation;
}): EgmBundleApplyResult {
  const currentProjection = goalProjection(input.state, input.goalId);
  const beforeIndex = Object.fromEntries(Object.entries(input.state.checkout_index).sort(([left], [right]) => left.localeCompare(right)));
  const afterIndex = indexObject(input.index);
  const retires = Object.keys(beforeIndex).filter((key) => beforeIndex[key]!.state === "active" && afterIndex[key]?.state === "retired");
  const upserts = Object.values(afterIndex).filter((entry) => {
    const previous = beforeIndex[entry.checkout_key];
    if (previous === undefined) return true;
    if (previous.state === "active" && entry.state === "retired") return false;
    return canonical(previous) !== canonical(entry);
  });
  const mutationSha256 = digest(input.mutation);
  const previousBundleSha256 = digest({
    goal_id: input.goalId,
    goal_projection: currentProjection,
    checkout_index: beforeIndex,
    index_revision: input.state.index_revision,
  });
  const nextIndexRevision = createHash("sha256")
    .update(`${input.state.index_revision}\0${mutationSha256}\0${previousBundleSha256}`)
    .digest("hex");
  const nextGoalRevision = createHash("sha256")
    .update(`${input.state.goal_revisions[input.goalId] ?? "0"}\0${mutationSha256}\0${previousBundleSha256}`)
    .digest("hex");
  const nextBundleSha256 = digest({
    goal_id: input.goalId,
    goal_projection: input.nextGoalProjection,
    goal_revision: nextGoalRevision,
    checkout_index: afterIndex,
    index_revision: nextIndexRevision,
  });
  const commit: EgmBundleCommit = Object.freeze({
    schema_version: EGM_BUNDLE_SCHEMA_VERSION,
    operation_id: input.operationId,
    goal_id: input.goalId,
    expected_goal_revision: input.state.goal_revisions[input.goalId] ?? null,
    expected_index_revision: input.state.index_revision,
    next_goal_projection: input.nextGoalProjection,
    next_goal_revision: nextGoalRevision,
    next_index_revision: nextIndexRevision,
    checkout_index_upserts: Object.freeze(upserts),
    checkout_index_retires: Object.freeze(retires),
    mutation_sha256: mutationSha256,
    previous_bundle_sha256: previousBundleSha256,
    next_bundle_sha256: nextBundleSha256,
  });
  return {
    state: Object.freeze({
      goals: Object.freeze({...input.state.goals, [input.goalId]: input.nextGoalProjection}),
      goal_revisions: Object.freeze({...input.state.goal_revisions, [input.goalId]: nextGoalRevision}),
      checkout_index: Object.freeze(afterIndex),
      index_revision: nextIndexRevision,
    }),
    commit,
  };
}

export function applyEgmBundle(state: EgmBundleState, mutation: EgmBundleMutation): EgmBundleApplyResult {
  if (!/^[A-Za-z0-9_.:-]{1,160}$/u.test(mutation.operation_id)) {
    fail("invalid_identity", "operation_id must be a bounded public-safe token");
  }
  if (mutation.kind === "reserve") {
    const input = mutation.reservation;
    assertExpectedRevisions(state, input.goal_id, mutation.expected_goal_revision, mutation.expected_index_revision);
    assertUniqueReservationId(state, input.reservation_id);
    const projection = goalProjection(state, input.goal_id);
    const index = indexMap(state);
    const reservation = createReservation(input, index);
    const entries = createCheckoutIndexEntries(reservation);
    for (const entry of entries) index.set(entry.checkout_key, entry);
    const nextProjection = setReservations(projection, [...reservations(projection), reservation]);
    return buildCommit({
      operationId: mutation.operation_id,
      goalId: input.goal_id,
      state,
      nextGoalProjection: nextProjection,
      index,
      mutation,
    });
  }

  assertExpectedRevisions(state, mutation.goal_id, mutation.expected_goal_revision, mutation.expected_index_revision);
  const projection = goalProjection(state, mutation.goal_id);
  const current = reservationById(projection, mutation.reservation_id);
  assertIndexMatchesReservation(state, current);
  const next = transitionReservation(current, mutation.transition, {
    expected_revision: mutation.expected_reservation_revision,
    lease_fact: mutation.lease_fact,
  });
  if (next.state === "claimed") {
    if (mutation.todo_mutation === undefined || mutation.lease_mutation === undefined) {
      fail("invalid_transition", "claim requires atomic Todo and lease mutations");
    }
  } else if (mutation.todo_mutation !== undefined || mutation.lease_mutation !== undefined) {
    fail("invalid_transition", "Todo and lease mutations are only valid for claim");
  }
  const index = indexMap(state);
  if (next.state === "released") {
    for (const entry of retireCheckoutIndexEntries(next, index)) index.set(entry.checkout_key, entry);
  } else if (next.writer_generation !== current.writer_generation) {
    for (const key of next.checkout_index_keys) {
      const entry = index.get(key);
      if (entry === undefined) fail("index_inconsistent", `checkout index key is missing: ${key}`);
      index.set(key, {...entry, writer_generation: next.writer_generation});
    }
  }
  const reservationProjection = replaceReservation(projection, next);
  const nextProjection = next.state === "claimed" ? applyClaimAuthority(reservationProjection, current, next, mutation, mutation.transition.now) : reservationProjection;
  return buildCommit({
    operationId: mutation.operation_id,
    goalId: mutation.goal_id,
    state,
    nextGoalProjection: nextProjection,
    index,
    mutation,
  });
}

export function emptyEgmBundleState(): EgmBundleState {
  return Object.freeze({goals: Object.freeze({}), goal_revisions: Object.freeze({}), checkout_index: Object.freeze({}), index_revision: "0".repeat(64)});
}

export function egmBundleStateWithGoal(goalId: string, projection: JsonObject, state = emptyEgmBundleState(), goalRevision = "0".repeat(64)): EgmBundleState {
  if (projection.goal_id !== goalId) fail("invalid_identity", "Goal projection identity mismatch");
  if (!BARE_SHA256_PATTERN.test(goalRevision)) fail("invalid_identity", "Goal revision must be a lowercase SHA-256 digest");
  return Object.freeze({
    ...state,
    goals: Object.freeze({...state.goals, [goalId]: projection}),
    goal_revisions: Object.freeze({...state.goal_revisions, [goalId]: goalRevision}),
  });
}
