import assert from "node:assert/strict";
import test from "node:test";

import {
  applyEgmBundle,
  egmBundleStateWithGoal,
  emptyEgmBundleState,
  type EgmBundleState,
} from "../../loopx/control_plane/egm/bundle.ts";
import {
  EgmModelError,
  controllerVerificationBindingSha256,
  type EgmLeaseReadFact,
  type EgmReservation,
  type EgmReserveInput,
  type EgmTransition,
} from "../../loopx/control_plane/egm/model.ts";

const DIGEST = "a".repeat(64);
const OTHER_DIGEST = "b".repeat(64);
const NOW = "2026-12-13T08:00:00.000Z";
const LATER = "2026-12-13T08:01:00.000Z";

function input(goalId: string, reservationId: string): EgmReserveInput {
  return {
    reservation_id: reservationId,
    goal_id: goalId,
    todo_id: `todo-${goalId}`,
    checkout: {
      host: DIGEST,
      storage: DIGEST,
      canonical_root_id: DIGEST,
      physical_root_id: OTHER_DIGEST,
      common_directory_id: DIGEST,
      repository_id: DIGEST,
      base_commit: "c".repeat(40),
    },
    package: {
      skeleton_version: `skeleton-${goalId}`,
      manifest_sha256: DIGEST,
      snapshot_digest: OTHER_DIGEST,
    },
    readiness: {
      host_build_id: "host-build-a",
      bridge_build_id: "bridge-build-a",
      contract_sha256: DIGEST,
      p0_reference: "p0-a",
      runtime_profile: "runtime-profile-a",
    },
    lease: {
      goal_id: goalId,
      todo_id: `todo-${goalId}`,
      owner: `executor-${goalId}`,
      acquisition_operation_id: `lease-acquire:${goalId}`,
      lease_idempotency_key: `idempotency-${goalId}`,
      lease_epoch: 1,
    },
    prepared_receipt_id: `receipt-${goalId}`,
    now: NOW,
  };
}

function baseState(): EgmBundleState {
  return egmBundleStateWithGoal("goal-a", {goal_id: "goal-a", provider_revision: "goal-revision-a"},
    egmBundleStateWithGoal("goal-b", {goal_id: "goal-b", provider_revision: "goal-revision-b"}));
}

function leaseFact(reservation: EgmReservation): EgmLeaseReadFact {
  return {
    owner: reservation.lease.owner,
    acquisition_operation_id: reservation.lease.acquisition_operation_id,
    lease_idempotency_key: reservation.lease.lease_idempotency_key,
    lease_epoch: reservation.lease.lease_epoch,
    active: true,
    expires_at: "2026-12-13T09:00:00.000Z",
    observed_at: LATER,
  };
}

function reservationFrom(state: EgmBundleState, goalId: string, reservationId: string): EgmReservation {
  const value = state.goals[goalId]!.egm_reservations;
  assert.ok(Array.isArray(value));
  const found = value.filter((entry) => (entry as EgmReservation).reservation_id === reservationId);
  assert.equal(found.length, 1);
  return found[0] as EgmReservation;
}

function reserve(state: EgmBundleState, goalId: string, reservationId: string, operationId: string) {
  return applyEgmBundle(state, {
    kind: "reserve",
    operation_id: operationId,
    expected_goal_revision: state.goal_revisions[goalId]!,
    expected_index_revision: state.index_revision,
    reservation: input(goalId, reservationId),
  });
}

function transition(state: EgmBundleState, goalId: string, reservationId: string, operationId: string,
  change: EgmTransition, fact: EgmLeaseReadFact) {
  const reservation = reservationFrom(state, goalId, reservationId);
  return applyEgmBundle(state, {
    kind: "transition",
    operation_id: operationId,
    goal_id: goalId,
    reservation_id: reservationId,
    expected_goal_revision: state.goal_revisions[goalId]!,
    expected_index_revision: state.index_revision,
    expected_reservation_revision: reservation.revision,
    transition: change,
    lease_fact: fact,
  });
}

function verificationFor(reservation: EgmReservation) {
  return {
    operation_id: "verification-a",
    reservation_id: reservation.reservation_id,
    grant_id: reservation.grant_id!,
    submission_id: reservation.submission_id!,
    evidence_sha256: DIGEST,
    input_set_sha256: OTHER_DIGEST,
    binding_sha256: controllerVerificationBindingSha256(reservation, OTHER_DIGEST),
  };
}

test("reservation commit contains Goal aggregate and both checkout index entries", () => {
  const state = baseState();
  const result = reserve(state, "goal-a", "reservation-a", "reserve-a");
  assert.equal(result.commit.goal_id, "goal-a");
  assert.equal(result.commit.expected_index_revision, state.index_revision);
  assert.equal(result.commit.checkout_index_upserts.length, 2);
  assert.equal(result.commit.checkout_index_retires.length, 0);
  assert.equal(result.state.checkout_index[result.commit.checkout_index_upserts[0]!.checkout_key]!.reservation_id, "reservation-a");
  assert.equal(reservationFrom(result.state, "goal-a", "reservation-a").state, "reserved");
  assert.equal(state.goals["goal-a"]!.egm_reservations, undefined, "input state remains immutable");
});

test("cross-Goal checkout race has one winner and no partial mutation", () => {
  const state = baseState();
  const first = reserve(state, "goal-a", "reservation-a", "reserve-a");
  assert.throws(
    () => reserve(first.state, "goal-b", "reservation-b", "reserve-b"),
    (error) => error instanceof EgmModelError && error.code === "index_conflict",
  );
  assert.equal(Object.keys(first.state.checkout_index).length, 2);
  assert.equal(first.state.goals["goal-b"]!.egm_reservations, undefined);
});

test("different physical checkout is allowed for another Goal", () => {
  const state = baseState();
  const first = reserve(state, "goal-a", "reservation-a", "reserve-a");
  const base = input("goal-b", "reservation-b");
  const other = {...base, checkout: {...base.checkout, canonical_root_id: OTHER_DIGEST, physical_root_id: "c".repeat(64)}};
  const second = applyEgmBundle(first.state, {
    kind: "reserve",
    operation_id: "reserve-b",
    expected_goal_revision: first.state.goal_revisions["goal-b"]!,
    expected_index_revision: first.state.index_revision,
    reservation: other,
  });
  assert.equal(Object.keys(second.state.checkout_index).length, 4);
});

test("duplicate reservation id is rejected before allocating another checkout", () => {
  const state = baseState();
  const first = reserve(state, "goal-a", "reservation-a", "reserve-a");
  const base = input("goal-a", "reservation-a");
  const other = {...base, checkout: {...base.checkout, canonical_root_id: OTHER_DIGEST, physical_root_id: "c".repeat(64)}};
  assert.throws(
    () => applyEgmBundle(first.state, {
      kind: "reserve",
      operation_id: "reserve-duplicate",
      expected_goal_revision: first.state.goal_revisions["goal-a"]!,
      expected_index_revision: first.state.index_revision,
      reservation: other,
    }),
    (error) => error instanceof EgmModelError && error.code === "index_conflict",
  );
  assert.equal(Object.keys(first.state.checkout_index).length, 2);
});

test("stale Goal or index revision is rejected before mutation", () => {
  const state = baseState();
  assert.throws(
    () => applyEgmBundle(state, {
      kind: "reserve",
      operation_id: "reserve-a",
      expected_goal_revision: "f".repeat(64),
      expected_index_revision: state.index_revision,
      reservation: input("goal-a", "reservation-a"),
    }),
    (error) => error instanceof EgmModelError && error.code === "stale_revision",
  );
  assert.throws(
    () => applyEgmBundle(state, {
      kind: "reserve",
      operation_id: "reserve-a",
      expected_goal_revision: state.goal_revisions["goal-a"]!,
      expected_index_revision: "f".repeat(64),
      reservation: input("goal-a", "reservation-a"),
    }),
    (error) => error instanceof EgmModelError && error.code === "stale_revision",
  );
});

test("release retires index keys without also upserting them", () => {
  let state = reserve(baseState(), "goal-a", "reservation-a", "reserve-a").state;
  let reservation = reservationFrom(state, "goal-a", "reservation-a");
  state = transition(state, "goal-a", "reservation-a", "block-a", {kind: "blocked", blocked_reason: "operator_stop", now: LATER}, leaseFact(reservation)).state;
  reservation = reservationFrom(state, "goal-a", "reservation-a");
  state = transition(state, "goal-a", "reservation-a", "termination-a", {kind: "termination_recorded", termination_reference: "termination-a", now: LATER}, leaseFact(reservation)).state;
  reservation = reservationFrom(state, "goal-a", "reservation-a");
  const released = transition(state, "goal-a", "reservation-a", "release-a", {kind: "released", now: LATER}, leaseFact(reservation));
  assert.equal(released.commit.checkout_index_upserts.length, 0);
  assert.deepEqual([...released.commit.checkout_index_retires].sort(), [...reservation.checkout_index_keys].sort());
  for (const key of released.commit.checkout_index_retires) assert.equal(released.state.checkout_index[key]!.state, "retired");
});

test("stale reservation revision leaves the bundle unchanged", () => {
  const state = reserve(baseState(), "goal-a", "reservation-a", "reserve-a").state;
  const reservation = reservationFrom(state, "goal-a", "reservation-a");
  const before = JSON.stringify(state);
  assert.throws(
    () => applyEgmBundle(state, {
      kind: "transition",
      operation_id: "baseline-a",
      goal_id: "goal-a",
      reservation_id: "reservation-a",
      expected_goal_revision: state.goal_revisions["goal-a"]!,
      expected_index_revision: state.index_revision,
      expected_reservation_revision: reservation.revision + 1,
      transition: {kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER},
      lease_fact: leaseFact(reservation),
    }),
    (error) => error instanceof EgmModelError && error.code === "stale_revision",
  );
  assert.equal(JSON.stringify(state), before);
});

test("empty bundle state cannot invent a Goal projection", () => {
  assert.throws(
    () => applyEgmBundle(emptyEgmBundleState(), {
      kind: "reserve",
      operation_id: "reserve-a",
      expected_goal_revision: "0".repeat(64),
      expected_index_revision: "0".repeat(64),
      reservation: input("goal-a", "reservation-a"),
    }),
    (error) => error instanceof EgmModelError && error.code === "stale_revision",
  );
});
