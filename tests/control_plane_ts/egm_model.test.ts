import assert from "node:assert/strict";
import test from "node:test";

import {
  EgmModelError,
  controllerVerificationBindingSha256,
  assertCheckoutIndexConsistency,
  assertCurrentLease,
  checkoutIndexKeys,
  createCheckoutIndexEntries,
  createReservation,
  receiptEligibility,
  retireCheckoutIndexEntries,
  toEgmPackageIdentity,
  transitionReservation,
  writerRole,
  type EgmApprovalHandoffIdentity,
  type EgmCheckoutIndexEntry,
  type EgmLeaseReadFact,
  type EgmReservation,
  type EgmReserveInput,
} from "../../loopx/control_plane/egm/model.ts";

const DIGEST = "a".repeat(64);
const OTHER_DIGEST = "b".repeat(64);
const NOW = "2026-12-13T08:00:00.000Z";
const LATER = "2026-12-13T08:01:00.000Z";

function reserveInput(): EgmReserveInput {
  return {
    reservation_id: "reservation-a",
    goal_id: "goal-a",
    todo_id: "todo-a",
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
      skeleton_version: "skeleton-version-a",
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
      goal_id: "goal-a",
      todo_id: "todo-a",
      owner: "executor-a",
      acquisition_operation_id: "lease-acquire:canonical-operation",
      lease_idempotency_key: "canonical-idempotency-key",
      lease_epoch: 1,
    },
    prepared_receipt_id: "receipt-a",
    now: NOW,
  };
}

function leaseFact(reservation: EgmReservation, now = LATER): EgmLeaseReadFact {
  return {
    owner: reservation.lease.owner,
    acquisition_operation_id: reservation.lease.acquisition_operation_id,
    lease_idempotency_key: reservation.lease.lease_idempotency_key,
    lease_epoch: reservation.lease.lease_epoch,
    active: true,
    expires_at: "2026-12-13T09:00:00.000Z",
    observed_at: now,
  };
}

function indexFor(reservation: EgmReservation): Map<string, EgmCheckoutIndexEntry> {
  return new Map(createCheckoutIndexEntries(reservation).map((entry) => [entry.checkout_key, entry]));
}

function step(reservation: EgmReservation, transition: Parameters<typeof transitionReservation>[1], now = LATER): EgmReservation {
  return transitionReservation(reservation, transition, {
    expected_revision: reservation.revision,
    lease_fact: leaseFact(reservation, now),
  });
}

function verificationFor(reservation: EgmReservation) {
  return {
    operation_id: "controller-verification-a",
    reservation_id: reservation.reservation_id,
    grant_id: reservation.grant_id!,
    submission_id: reservation.submission_id!,
    evidence_sha256: DIGEST,
    input_set_sha256: OTHER_DIGEST,
    binding_sha256: controllerVerificationBindingSha256(reservation, OTHER_DIGEST),
  };
}

function settledReservation(): EgmReservation {
  let reservation = createReservation(reserveInput(), new Map());
  reservation = step(reservation, { kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER });
  reservation = step(reservation, { kind: "fill_authorized", grant_id: "grant-a", now: LATER });
  reservation = step(reservation, { kind: "submitted", submission_id: "submission-a", now: LATER });
  const verification = verificationFor(reservation);
  return Object.freeze({...reservation, state: "fill_settled", grant_state: "closed", controller_verification: verification,
    settlement_operation_id: "settlement-a", revision: reservation.revision + 1, updated_at: LATER});
}

test("reservation allocates two consistent checkout index keys", () => {
  const input = reserveInput();
  const keys = checkoutIndexKeys(input.checkout);
  assert.equal(keys.length, 2);
  assert.notEqual(keys[0], keys[1]);
  const reservation = createReservation(input, new Map());
  assert.deepEqual(reservation.checkout_index_keys, keys);
  const index = indexFor(reservation);
  assert.equal(index.size, 2);
  assert.doesNotThrow(() => assertCheckoutIndexConsistency(reservation, index));
  for (const entry of index.values()) {
    assert.equal(entry.reservation_id, reservation.reservation_id);
    assert.equal(entry.writer_generation, 1);
    assert.equal(entry.state, "active");
  }
});

test("reservation rejects an occupied checkout index", () => {
  const first = createReservation(reserveInput(), new Map());
  const index = indexFor(first);
  assert.throws(
    () => createReservation({ ...reserveInput(), reservation_id: "reservation-b", prepared_receipt_id: "receipt-b" }, index),
    (error) => error instanceof EgmModelError && error.code === "index_conflict",
  );
});

test("index consistency rejects missing and mismatched entries", () => {
  const reservation = createReservation(reserveInput(), new Map());
  const index = indexFor(reservation);
  const firstKey = reservation.checkout_index_keys[0];
  index.delete(firstKey);
  assert.throws(
    () => assertCheckoutIndexConsistency(reservation, index),
    (error) => error instanceof EgmModelError && error.code === "index_inconsistent",
  );
  const restored = indexFor(reservation);
  restored.set(firstKey, { ...restored.get(firstKey)!, writer_generation: 2 });
  assert.throws(
    () => assertCheckoutIndexConsistency(reservation, restored),
    (error) => error instanceof EgmModelError && error.code === "index_inconsistent",
  );
});

test("Option B transition sequence grants writer roles and receipt eligibility", () => {
  const reserved = createReservation(reserveInput(), new Map());
  assert.equal(writerRole(reserved), "none");
  assert.equal(receiptEligibility(reserved), "ineligible");

  const baseline = step(reserved, { kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER });
  assert.equal(writerRole(baseline), "none");

  const authorized = step(baseline, { kind: "fill_authorized", grant_id: "grant-a", now: LATER });
  assert.equal(writerRole(authorized), "executor");
  assert.equal(receiptEligibility(authorized), "ineligible");

  const validating = step(authorized, { kind: "submitted", submission_id: "submission-a", now: LATER });
  assert.equal(writerRole(validating), "controller");
  assert.equal(receiptEligibility(validating), "ineligible");

  const settled = Object.freeze({...validating, state: "fill_settled" as const, grant_state: "closed" as const,
    controller_verification: verificationFor(validating), settlement_operation_id: "settlement-a",
    revision: validating.revision + 1, updated_at: LATER});
  assert.equal(writerRole(settled), "none");
  assert.equal(receiptEligibility(settled), "eligible");
  assert.equal(settled.controller_verification?.operation_id, "controller-verification-a");
  assert.equal(settled.grant_id, "grant-a");
});

test("settlement cannot be inferred from executor evidence", () => {
  let reservation = createReservation(reserveInput(), new Map());
  reservation = step(reservation, { kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER });
  reservation = step(reservation, { kind: "fill_authorized", grant_id: "grant-a", now: LATER });
  assert.throws(
    () => step(reservation, {
      kind: "fill_settled",
      settlement_operation_id: "settlement-a",
      controller_verification: verificationFor(reservation),
      now: LATER,
    } as never),
    (error) => error instanceof EgmModelError && error.code === "invalid_transition",
  );
});

test("claim consumes the exact receipt and advances writer generation", () => {
  const settled = settledReservation();
  const claimed = step(settled, {
    kind: "claimed",
    claim_operation_id: "claim-a",
    lease: {
      goal_id: "goal-a",
      todo_id: "todo-a",
      owner: "host-a",
      acquisition_operation_id: "lease-acquire:canonical-operation",
      lease_idempotency_key: "claim-idempotency-key",
      lease_epoch: 2,
    },
    now: LATER,
  });
  assert.equal(claimed.state, "claimed");
  assert.equal(claimed.writer_generation, settled.writer_generation + 1);
  assert.equal(receiptEligibility(claimed), "consumed");
  assert.equal(writerRole(claimed), "none");
  assert.throws(
    () => step(claimed, {
      kind: "claimed",
      claim_operation_id: "claim-b",
      lease: { ...claimed.lease, owner: "host-b", lease_epoch: 3 },
      now: LATER,
    }),
    (error) => error instanceof EgmModelError && error.code === "invalid_transition",
  );
});

test("claim rejects same-owner or non-increasing lease epoch", () => {
  const settled = settledReservation();
  for (const lease of [
    { ...settled.lease },
    { ...settled.lease, owner: "host-a", lease_epoch: 1 },
  ]) {
    assert.throws(
      () => step(settled, { kind: "claimed", claim_operation_id: "claim-a", lease, now: LATER }),
      (error) => error instanceof EgmModelError && error.code === "lease_mismatch",
    );
  }
});

test("admission, launch and registration remain separate gates", () => {
  const settled = settledReservation();
  const claimed = step(settled, {
    kind: "claimed",
    claim_operation_id: "claim-a",
    lease: { ...settled.lease, owner: "host-a", lease_epoch: 2 },
    now: LATER,
  });
  assert.throws(
    () => step(claimed, { kind: "registered", registered_run_id: "run-a", now: LATER }),
    (error) => error instanceof EgmModelError && error.code === "invalid_transition",
  );
  const admitted = step(claimed, {
    kind: "admitted",
    admission_id: "admission-a",
    supervisor_identity: "supervisor-a",
    now: LATER,
  });
  assert.equal(admitted.launch_right, "issued");
  assert.equal(writerRole(admitted), "none");
  assert.throws(
    () => step(admitted, { kind: "registered", registered_run_id: "run-a", now: LATER }),
    (error) => error instanceof EgmModelError && error.code === "launch_not_issued",
  );
  const launched = step(admitted, { kind: "launch_consumed", now: LATER });
  assert.equal(launched.launch_right, "consumed");
  const registered = step(launched, { kind: "registered", registered_run_id: "run-a", now: LATER });
  assert.equal(registered.state, "registered");
  assert.equal(writerRole(registered), "host");
});

test("release requires termination evidence and retires both index keys", () => {
  const settled = settledReservation();
  const claimed = step(settled, {
    kind: "claimed",
    claim_operation_id: "claim-a",
    lease: { ...settled.lease, owner: "host-a", lease_epoch: 2 },
    now: LATER,
  });
  assert.throws(
    () => step(claimed, { kind: "released", now: LATER }),
    (error) => error instanceof EgmModelError && error.code === "release_not_proven",
  );
  const admitted = step(claimed, {
    kind: "admitted",
    admission_id: "admission-a",
    supervisor_identity: "supervisor-a",
    now: LATER,
  });
  const blocked = step(admitted, { kind: "blocked", blocked_reason: "no_start", now: LATER });
  const terminated = step(blocked, { kind: "termination_recorded", termination_reference: "termination-a", now: LATER });
  const released = step(terminated, { kind: "released", now: LATER });
  assert.equal(released.state, "released");
  const index = indexFor(claimed);
  const retired = retireCheckoutIndexEntries(released, index);
  assert.deepEqual(retired.map((entry) => entry.state), ["retired", "retired"]);
  const nextIndex = new Map(retired.map((entry) => [entry.checkout_key, entry]));
  assert.doesNotThrow(() => createReservation(
    { ...reserveInput(), reservation_id: "reservation-b", prepared_receipt_id: "receipt-b" },
    nextIndex,
  ));
});

test("stale revision and lease mismatch fail closed", () => {
  const reservation = createReservation(reserveInput(), new Map());
  assert.throws(
    () => transitionReservation(reservation, { kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER }, {
      expected_revision: 2,
      lease_fact: leaseFact(reservation),
    }),
    (error) => error instanceof EgmModelError && error.code === "stale_revision",
  );
  assert.throws(
    () => transitionReservation(reservation, { kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER }, {
      expected_revision: 1,
      lease_fact: { ...leaseFact(reservation), owner: "other-executor" },
    }),
    (error) => error instanceof EgmModelError && error.code === "lease_mismatch",
  );
  assert.throws(
    () => assertCurrentLease(reservation, { ...leaseFact(reservation), active: false }, LATER),
    (error) => error instanceof EgmModelError && error.code === "lease_inactive",
  );
  assert.throws(
    () => assertCurrentLease(reservation, { ...leaseFact(reservation), expires_at: NOW }, LATER),
    (error) => error instanceof EgmModelError && error.code === "lease_inactive",
  );
});

test("model rejects invalid identities and backward time", () => {
  assert.throws(
    () => createReservation({ ...reserveInput(), reservation_id: "bad/id" }, new Map()),
    (error) => error instanceof EgmModelError && error.code === "invalid_identity",
  );
  const reservation = createReservation(reserveInput(), new Map());
  assert.throws(
    () => step(reservation, { kind: "baseline_passed", baseline_reference: "baseline-a", now: "2026-12-13T07:00:00.000Z" }),
    (error) => error instanceof EgmModelError && error.code === "invalid_identity",
  );
});

test("blocked fill closes the grant before release", () => {
  let reservation = createReservation(reserveInput(), new Map());
  reservation = step(reservation, { kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER });
  reservation = step(reservation, { kind: "fill_authorized", grant_id: "grant-a", now: LATER });
  assert.equal(reservation.grant_state, "active");
  reservation = step(reservation, { kind: "blocked", blocked_reason: "verification_failure", now: LATER });
  assert.equal(reservation.grant_state, "closed");
  reservation = step(reservation, { kind: "termination_recorded", termination_reference: "termination-a", now: LATER });
  const released = step(reservation, { kind: "released", now: LATER });
  assert.equal(released.state, "released");
});

test("registered run cannot bypass terminal audit through blocked", () => {
  let reservation = settledReservation();
  reservation = step(reservation, {
    kind: "claimed",
    claim_operation_id: "claim-a",
    lease: {...reservation.lease, owner: "host-a", lease_epoch: 2},
    now: LATER,
  });
  reservation = step(reservation, {
    kind: "admitted",
    admission_id: "admission-a",
    supervisor_identity: "supervisor-a",
    now: LATER,
  });
  reservation = step(reservation, {kind: "launch_consumed", now: LATER});
  reservation = step(reservation, {kind: "registered", registered_run_id: "run-a", now: LATER});
  reservation = step(reservation, {kind: "blocked", blocked_reason: "post_registration_issue", now: LATER});
  reservation = step(reservation, {kind: "termination_recorded", termination_reference: "termination-a", now: LATER});
  assert.throws(
    () => step(reservation, {kind: "released", now: LATER}),
    (error) => error instanceof EgmModelError && error.code === "release_not_proven",
  );
});

test("claim rejects malformed lease identity and epoch", () => {
  const settled = settledReservation();
  for (const lease of [
    {...settled.lease, owner: "", lease_epoch: 2},
    {...settled.lease, owner: "host-a", acquisition_operation_id: "", lease_epoch: 2},
    {...settled.lease, owner: "host-a", lease_epoch: 1.5},
  ]) {
    assert.throws(
      () => step(settled, {kind: "claimed", claim_operation_id: "claim-a", lease, now: LATER}),
      (error) => error instanceof EgmModelError && error.code === "invalid_identity",
    );
  }
});

test("future-dated lease observation is rejected", () => {
  const reservation = createReservation(reserveInput(), new Map());
  assert.throws(
    () => assertCurrentLease(reservation, {...leaseFact(reservation), observed_at: "2026-12-13T10:00:00.000Z"}, LATER),
    (error) => error instanceof EgmModelError && error.code === "invalid_identity",
  );
});

function handoffIdentity(): EgmApprovalHandoffIdentity {
  return {
    approvedVersion: "skeleton-version-approved-a",
    approvedManifestSha256: DIGEST,
    snapshotSha256sums: OTHER_DIGEST,
  };
}

test("approval handoff projects onto the three package identity fields only", () => {
  const handoff = handoffIdentity();
  const identity = toEgmPackageIdentity(handoff);
  assert.deepEqual(Object.keys(identity).sort(), ["manifest_sha256", "skeleton_version", "snapshot_digest"]);
  assert.deepEqual(identity, {
    skeleton_version: handoff.approvedVersion,
    manifest_sha256: handoff.approvedManifestSha256,
    snapshot_digest: handoff.snapshotSha256sums,
  });
  assert.notStrictEqual(identity, handoff);
  assert.equal(Object.isFrozen(identity), true);
});

test("snapshot digest is propagated verbatim instead of re-derived from the checksum file", () => {
  const values = ["d".repeat(64), "d".repeat(64) + "\n", "e".repeat(64)];
  for (const value of values) {
    assert.equal(toEgmPackageIdentity({...handoffIdentity(), snapshotSha256sums: value}).snapshot_digest, value);
  }
  assert.notStrictEqual(values[0], values[1]);
});

test("the mapper validates nothing and createReservation remains sole identity validator", () => {
  const unvalidated = toEgmPackageIdentity({
    approvedVersion: "",
    approvedManifestSha256: "not-a-digest",
    snapshotSha256sums: "",
  });
  assert.deepEqual(unvalidated, {skeleton_version: "", manifest_sha256: "not-a-digest", snapshot_digest: ""});
  assert.throws(
    () => createReservation({...reserveInput(), package: unvalidated}, new Map()),
    (error) => error instanceof EgmModelError && error.code === "invalid_identity",
  );
});

test("mapped approval identity is carried into the controller verification binding", () => {
  const handoff = handoffIdentity();
  const reservation = createReservation({...reserveInput(), package: toEgmPackageIdentity(handoff)}, new Map());
  assert.deepEqual(reservation.package, toEgmPackageIdentity(handoff));
  const bound = controllerVerificationBindingSha256(
    {...reservation, grant_id: "grant-a", submission_id: "submission-a"},
    DIGEST,
  );
  const otherManifest = createReservation({
    ...reserveInput(),
    package: toEgmPackageIdentity({...handoff, approvedManifestSha256: OTHER_DIGEST}),
  }, new Map());
  const rebound = controllerVerificationBindingSha256(
    {...otherManifest, grant_id: "grant-a", submission_id: "submission-a"},
    DIGEST,
  );
  assert.notStrictEqual(bound, rebound);
});
