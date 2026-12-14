import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {mkdtempSync, rmSync} from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

import {EgmSqliteBundleStore} from "../../loopx/control_plane/egm/sqlite_store.ts";
import type {EgmLeaseReadFact, EgmReservation, EgmReserveInput, EgmTransition} from "../../loopx/control_plane/egm/model.ts";

const D = "a".repeat(64);
const O = "b".repeat(64);
const NOW = "2026-12-13T08:00:00.000Z";
const LATER = "2026-12-13T08:01:00.000Z";
const CHECKOUT = "/tmp/egm-reserved-checkout";
const SCRATCH = "/tmp/egm-controller-scratch";
const manifest = {checks: [
  {id: "L1", argv: ["python3", "-c", "ast-check"], required: true},
  {id: "L0", argv: ["python3", "-c", "collect-check"], required: true},
  {id: "C1", argv: ["python3", "-m", "pytest"], required: true},
]};
const MANIFEST_BYTES = JSON.stringify(manifest);
const MANIFEST_SHA256 = createHash("sha256").update(MANIFEST_BYTES).digest("hex");

function reservationInput(): EgmReserveInput {
  return {
    reservation_id: "reservation-a",
    goal_id: "goal-a",
    todo_id: "todo-a",
    checkout: {host: D, storage: D, canonical_root_id: D, physical_root_id: O, common_directory_id: D, repository_id: D, base_commit: "c".repeat(40)},
    package: {skeleton_version: "skeleton-a", manifest_sha256: MANIFEST_SHA256, snapshot_digest: O},
    readiness: {host_build_id: "host-build-a", bridge_build_id: "bridge-build-a", contract_sha256: D, p0_reference: "p0-a", runtime_profile: "runtime-profile-a"},
    lease: {goal_id: "goal-a", todo_id: "todo-a", owner: "executor-a", acquisition_operation_id: "lease-acquire:canonical-operation", lease_idempotency_key: "canonical-idempotency-key", lease_epoch: 1},
    prepared_receipt_id: "receipt-a",
    now: NOW,
  };
}

function leaseFact(reservation: EgmReservation): EgmLeaseReadFact {
  return {owner: reservation.lease.owner, acquisition_operation_id: reservation.lease.acquisition_operation_id,
    lease_idempotency_key: reservation.lease.lease_idempotency_key,
    lease_epoch: reservation.lease.lease_epoch, active: true, expires_at: "2026-12-13T09:00:00.000Z", observed_at: LATER};
}

function getReservation(store: EgmSqliteBundleStore): EgmReservation {
  const rows = store.loadState().goals["goal-a"]!.egm_reservations;
  assert.ok(Array.isArray(rows));
  assert.equal(rows.length, 1);
  return rows[0] as EgmReservation;
}

function applyTransition(store: EgmSqliteBundleStore, reservation: EgmReservation, operationId: string, transition: EgmTransition) {
  const state = store.loadState();
  return store.apply({
    kind: "transition",
    operation_id: operationId,
    goal_id: "goal-a",
    reservation_id: reservation.reservation_id,
    expected_goal_revision: state.goal_revisions["goal-a"]!,
    expected_index_revision: state.index_revision,
    expected_reservation_revision: reservation.revision,
    transition,
    lease_fact: leaseFact(reservation),
  });
}

function validatingStore(): {store: EgmSqliteBundleStore; directory: string; reservation: EgmReservation} {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-settlement-"));
  const store = new EgmSqliteBundleStore(directory);
  store.open();
  store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a", handoff_mode: "hard_lease", registered_agents: ["executor-a", "host-a"],
    todos: [{todo_id: "todo-a", goal_id: "goal-a", status: "open", role: "agent", task_class: "advancement_task", archive_state: "active", excluded_agents: [], claimed_by: "executor-a", updated_at: NOW}],
    leases: [{schema_version: "task_lease_v0", goal_id: "goal-a", todo_id: "todo-a", owner: "executor-a",
      idempotency_key: "canonical-idempotency-key", version: 1, lease_epoch: 1, status: "active", write_scopes: [], expires_at: "2026-12-13T09:00:00.000Z", updated_at: NOW}]}});
  const initial = store.loadState();
  assert.equal(store.apply({kind: "reserve", operation_id: "reserve-a", expected_goal_revision: initial.goal_revisions["goal-a"]!,
    expected_index_revision: initial.index_revision, reservation: reservationInput()}).status, "applied");
  let reservation = getReservation(store);
  for (const [operationId, transition] of [
    ["baseline-a", {kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER}],
    ["grant-a", {kind: "fill_authorized", grant_id: "grant-a", now: LATER}],
    ["submission-a", {kind: "submitted", submission_id: "submission-a", now: LATER}],
  ] as const) {
    const applied = applyTransition(store, reservation, operationId, transition);
    assert.equal(applied.status, "applied", JSON.stringify(applied));
    reservation = getReservation(store);
  }
  return {store, directory, reservation};
}

function matchingObserver(expectedPath: string) {
  return async (observedPath: string) => observedPath === expectedPath
    ? {host: D, common_directory: D, worktree: D, repository: D}
    : {host: O, common_directory: O, worktree: O, repository: O};
}

const passingRunner = {run: async () => ({status: "passed", exitCode: 0, signal: null, stdout: "", stderr: "", quiescence: "proven" as const})};

function withStore(callback: (store: EgmSqliteBundleStore) => void): void {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-settlement-enroll-"));
  const store = new EgmSqliteBundleStore(directory);
  try { store.open(); callback(store); }
  finally { store.close(); rmSync(directory, {recursive: true, force: true}); }
}

test("store settlement executes controller verification for the exact reservation", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    const result = await store.settle({
      operation_id: "settlement-a",
      goal_id: "goal-a",
      reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT,
      scratch_root: SCRATCH,
      manifest_bytes: MANIFEST_BYTES,
      base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D,
      runner: passingRunner,
      lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT),
      now: LATER,
    });
    assert.equal(result.status, "applied");
    assert.equal(getReservation(store).state, "fill_settled");
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("wrong-checkout verification and generic apply cannot settle", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    const result = await store.settle({
      operation_id: "settlement-a",
      goal_id: "goal-a",
      reservation_id: reservation.reservation_id,
      checkout_root: "/tmp/DIFFERENT-checkout",
      scratch_root: SCRATCH,
      manifest_bytes: MANIFEST_BYTES,
      base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D,
      runner: passingRunner,
      lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT),
      now: LATER,
    });
    assert.notEqual(result.status, "applied");
    const state = store.loadState();
    const generic = store.apply({
      kind: "transition",
      operation_id: "settlement-direct",
      goal_id: "goal-a",
      reservation_id: reservation.reservation_id,
      expected_goal_revision: state.goal_revisions["goal-a"]!,
      expected_index_revision: state.index_revision,
      expected_reservation_revision: reservation.revision,
      transition: {kind: "fill_settled", settlement_operation_id: "settlement-direct", controller_verification: {
        operation_id: "fake", reservation_id: reservation.reservation_id, grant_id: reservation.grant_id!, submission_id: reservation.submission_id!,
        evidence_sha256: D, input_set_sha256: D, binding_sha256: O,
      }, now: LATER} as never,
      lease_fact: leaseFact(reservation),
    });
    assert.notEqual(generic.status, "applied");
    assert.equal(getReservation(store).state, "validating");
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("settlement rejects manifest bytes that do not match the reservation", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    const result = await store.settle({
      operation_id: "settlement-a",
      goal_id: "goal-a",
      reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT,
      scratch_root: SCRATCH,
      manifest_bytes: JSON.stringify({checks: []}),
      base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D,
      runner: passingRunner,
      lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT),
      now: LATER,
    });
    assert.notEqual(result.status, "applied");
    assert.equal(getReservation(store).state, "validating");
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("same settlement request replays the applied receipt after state changes", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    const request = {
      operation_id: "settlement-a",
      goal_id: "goal-a",
      reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT,
      scratch_root: SCRATCH,
      manifest_bytes: MANIFEST_BYTES,
      base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D,
      runner: passingRunner,
      lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT),
      now: LATER,
    };
    const first = await store.settle(request);
    const replay = await store.settle(request);
    assert.equal(first.status, "applied");
    assert.deepEqual(replay, first);
    const changed = await store.settle({...request, input_set_sha256: O});
    assert.equal(changed.status, "conflict");
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("claim after settlement advances both checkout index generations", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    const settled = await store.settle({operation_id: "settlement-a", goal_id: "goal-a", reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT, scratch_root: SCRATCH, manifest_bytes: MANIFEST_BYTES, base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D, runner: passingRunner, lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT), now: LATER});
    assert.equal(settled.status, "applied");
    const current = getReservation(store);
    const state = store.loadState();
    const claimed = store.apply({kind: "transition", operation_id: "claim-a", goal_id: "goal-a", reservation_id: current.reservation_id,
      expected_goal_revision: state.goal_revisions["goal-a"]!, expected_index_revision: state.index_revision,
      expected_reservation_revision: current.revision, transition: {kind: "claimed", claim_operation_id: "claim-a",
        lease: {...current.lease, owner: "host-a", lease_idempotency_key: "claim-a", lease_epoch: 2}, now: LATER}, lease_fact: leaseFact(current),
      todo_mutation: {todo_id: "todo-a", new_owner: "host-a", updated_at: LATER},
      lease_mutation: {todo_id: "todo-a", new_owner: "host-a", lease_epoch: 2, new_idempotency_key: "claim-a", ttl_seconds: 3600, updated_at: LATER}});
    assert.equal(claimed.status, "applied", JSON.stringify(claimed));
    const claimedState = store.loadState();
    assert.equal(Object.values(claimedState.checkout_index).every((entry) => entry.writer_generation === 2), true);
    assert.equal((claimedState.goals["goal-a"]!.todos as Array<{claimed_by: string}>)[0]!.claimed_by, "host-a");
    assert.equal((claimedState.goals["goal-a"]!.leases as Array<{owner: string; lease_epoch: number}>)[0]!.owner, "host-a");
    assert.equal((claimedState.goals["goal-a"]!.leases as Array<{owner: string; lease_epoch: number}>)[0]!.lease_epoch, 2);
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("enrollment rejects fabricated settled EGM state", () => {
  withStore((store) => {
    assert.throws(() => store.enrollGoal({operation_id: "enroll-fabricated", goal_id: "goal-a", projection: {goal_id: "goal-a",
      egm_reservations: [{reservation_id: "fabricated", state: "fill_settled", controller_verification: {operation_id: "fake"}}]}}));
    assert.equal(store.loadState().goals["goal-a"], undefined);
  });
});

test("settlement rejects invalid time and stale lease observations", async () => {
  const cases = [
    {now: "not-a-date", lease: (r: EgmReservation) => leaseFact(r)},
    {now: LATER, lease: (r: EgmReservation) => ({...leaseFact(r), expires_at: "not-a-date"})},
    {now: NOW, lease: (r: EgmReservation) => leaseFact(r)},
    {now: LATER, lease: (r: EgmReservation) => ({...leaseFact(r), observed_at: NOW})},
  ];
  for (const entry of cases) {
    const {store, directory, reservation} = validatingStore();
    try {
      const result = await store.settle({operation_id: "settlement-a", goal_id: "goal-a", reservation_id: reservation.reservation_id,
        checkout_root: CHECKOUT, scratch_root: SCRATCH, manifest_bytes: MANIFEST_BYTES, base_environment: {PATH: "/usr/bin"},
        input_set_sha256: D, runner: passingRunner, lease_observer: async () => entry.lease(reservation),
        observe_checkout: matchingObserver(CHECKOUT), now: entry.now});
      assert.notEqual(result.status, "applied");
      assert.equal(getReservation(store).state, "validating");
    } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
  }
});

test("concurrent identical settlements both return the one applied receipt", async () => {
  const {store, directory, reservation} = validatingStore();
  const second = new EgmSqliteBundleStore(directory, {existingOnly: true});
  try {
    second.open();
    let arrivals = 0;
    let release!: () => void;
    const barrier = new Promise<void>((resolve) => {release = resolve;});
    const runner = {
      calls: 0,
      async run() {
        this.calls += 1;
        if (arrivals < 2) {
          arrivals += 1;
          if (arrivals === 2) release();
          await barrier;
        }
        return {status: "passed", exitCode: 0, signal: null, stdout: "", stderr: "", quiescence: "proven" as const};
      },
    };
    const request = {
      operation_id: "settlement-a",
      goal_id: "goal-a",
      reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT,
      scratch_root: SCRATCH,
      manifest_bytes: MANIFEST_BYTES,
      base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D,
      runner,
      lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT),
      now: LATER,
    };
    const results = await Promise.all([store.settle(request), second.settle(request)]);
    assert.deepEqual(results.map((result) => result.status), ["applied", "applied"]);
    assert.equal(results[0]!.cursor, results[1]!.cursor);
    assert.equal(runner.calls, 6);
  } finally {second.close(); store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("settlement request identity includes the execution environment", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    let calls = 0;
    const runner = {run: async () => {calls += 1; return {status: "passed", exitCode: 0, signal: null, stdout: "", stderr: "", quiescence: "proven" as const};}};
    const request = {operation_id: "settlement-a", goal_id: "goal-a", reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT, scratch_root: SCRATCH, manifest_bytes: MANIFEST_BYTES, base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D, runner, lease_observer: async () => leaseFact(reservation), observe_checkout: matchingObserver(CHECKOUT), now: LATER};
    assert.equal((await store.settle(request)).status, "applied");
    assert.equal(calls, 3);
    const changed = await store.settle({...request, base_environment: {PATH: "/evil"}});
    assert.equal(changed.status, "conflict");
    assert.equal(calls, 3);
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("settlement replays a receipt committed between early check and observed-state load", async () => {
  const {store, directory, reservation} = validatingStore();
  const second = new EgmSqliteBundleStore(directory, {existingOnly: true});
  try {
    second.open();
    const request = {operation_id: "settlement-a", goal_id: "goal-a", reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT, scratch_root: SCRATCH, manifest_bytes: MANIFEST_BYTES, base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D, runner: passingRunner, lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT), now: LATER};
    const originalLoadState = store.loadState.bind(store);
    let injected = false;
    store.loadState = (async () => {
      if (!injected) {
        injected = true;
        const winner = await second.settle(request);
        assert.equal(winner.status, "applied");
      }
      return originalLoadState();
    }) as unknown as typeof store.loadState;
    const replay = await store.settle(request);
    assert.equal(replay.status, "applied");
    assert.equal(injected, true);
  } finally {second.close(); store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("claim patches cannot overwrite arbitrary Todo or lease authority fields", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    assert.equal((await store.settle({operation_id: "settlement-a", goal_id: "goal-a", reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT, scratch_root: SCRATCH, manifest_bytes: MANIFEST_BYTES, base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D, runner: passingRunner, lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT), now: LATER})).status, "applied");
    const current = getReservation(store);
    const state = store.loadState();
    const claimed = store.apply({kind: "transition", operation_id: "claim-a", goal_id: "goal-a", reservation_id: current.reservation_id,
      expected_goal_revision: state.goal_revisions["goal-a"]!, expected_index_revision: state.index_revision,
      expected_reservation_revision: current.revision, transition: {kind: "claimed", claim_operation_id: "claim-a",
        lease: {...current.lease, owner: "host-a", lease_idempotency_key: "claim-a", lease_epoch: 2}, now: LATER}, lease_fact: leaseFact(current),
      todo_mutation: {todo_id: "todo-a", new_owner: "host-a", updated_at: LATER, goal_id: "attacker-goal", status: "completed", role: "user", write_scopes: ["/"]} as never,
      lease_mutation: {todo_id: "todo-a", new_owner: "host-a", lease_epoch: 2, new_idempotency_key: "claim-a", ttl_seconds: 3600, updated_at: LATER, goal_id: "attacker-goal", idempotency_key: "forged", write_scopes: ["/"], write_repository: "https://evil.example/repo.git"} as never});
    assert.equal(claimed.status, "applied", JSON.stringify(claimed));
    const projection = store.loadState().goals["goal-a"]!;
    const todo = (projection.todos as JsonObject[])[0]!;
    const lease = (projection.leases as JsonObject[])[0]!;
    assert.equal(todo.goal_id, "goal-a");
    assert.equal(todo.status, "open");
    assert.equal(todo.role, "agent");
    assert.equal(todo.claimed_by, "host-a");
    assert.equal(lease.goal_id, "goal-a");
    assert.equal(lease.idempotency_key, "claim-a");
    assert.equal(lease.version, 2);
    assert.equal(lease.lease_epoch, 2);
    assert.deepEqual(lease.write_scopes, []);
    assert.equal(Object.hasOwn(lease, "write_repository"), false);
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});

test("claim rejects epoch desynchronization and backdated patches", async () => {
  const {store, directory, reservation} = validatingStore();
  try {
    assert.equal((await store.settle({operation_id: "settlement-a", goal_id: "goal-a", reservation_id: reservation.reservation_id,
      checkout_root: CHECKOUT, scratch_root: SCRATCH, manifest_bytes: MANIFEST_BYTES, base_environment: {PATH: "/usr/bin"},
      input_set_sha256: D, runner: passingRunner, lease_observer: async () => leaseFact(reservation),
      observe_checkout: matchingObserver(CHECKOUT), now: LATER})).status, "applied");
    const current = getReservation(store);
    for (const [operationId, leasePatch] of [
      ["claim-bad-epoch", {todo_id: "todo-a", new_owner: "host-a", lease_epoch: 3, new_idempotency_key: "claim-bad-epoch", ttl_seconds: 3600, updated_at: LATER}],
      ["claim-backdated", {todo_id: "todo-a", new_owner: "host-a", lease_epoch: 2, new_idempotency_key: "claim-backdated", ttl_seconds: 3600, updated_at: NOW}],
    ] as const) {
      const state = store.loadState();
      const result = store.apply({kind: "transition", operation_id: operationId, goal_id: "goal-a", reservation_id: current.reservation_id,
        expected_goal_revision: state.goal_revisions["goal-a"]!, expected_index_revision: state.index_revision,
        expected_reservation_revision: current.revision, transition: {kind: "claimed", claim_operation_id: operationId,
          lease: {...current.lease, owner: "host-a", lease_idempotency_key: "claim-a", lease_epoch: 2}, now: LATER}, lease_fact: leaseFact(current),
        todo_mutation: {todo_id: "todo-a", new_owner: "host-a", updated_at: leasePatch.updated_at}, lease_mutation: leasePatch});
      assert.notEqual(result.status, "applied");
    }
  } finally {store.close(); rmSync(directory, {recursive: true, force: true});}
});
