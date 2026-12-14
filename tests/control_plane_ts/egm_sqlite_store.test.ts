import assert from "node:assert/strict";
import { existsSync, mkdtempSync, rmSync, statSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { execFile } from "node:child_process";
import { promisify } from "node:util";

import { EgmSqliteBundleStore } from "../../loopx/control_plane/egm/sqlite_store.ts";
import type { EgmLeaseReadFact, EgmReservation, EgmReserveInput, EgmTransition } from "../../loopx/control_plane/egm/model.ts";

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
    package: {skeleton_version: `skeleton-${goalId}`, manifest_sha256: DIGEST, snapshot_digest: OTHER_DIGEST},
    readiness: {host_build_id: "host-build-a", bridge_build_id: "bridge-build-a", contract_sha256: DIGEST, p0_reference: "p0-a", runtime_profile: "runtime-profile-a"},
    lease: {goal_id: goalId, todo_id: `todo-${goalId}`, owner: `executor-${goalId}`, acquisition_operation_id: `lease-acquire:${goalId}`, lease_idempotency_key: `idempotency-${goalId}`, lease_epoch: 1},
    prepared_receipt_id: `receipt-${goalId}`,
    now: NOW,
  };
}

function leaseFact(reservation: EgmReservation): EgmLeaseReadFact {
  return {owner: reservation.lease.owner, acquisition_operation_id: reservation.lease.acquisition_operation_id,
    lease_idempotency_key: reservation.lease.lease_idempotency_key,
    lease_epoch: reservation.lease.lease_epoch, active: true, expires_at: "2026-12-13T09:00:00.000Z", observed_at: LATER};
}

function reservationFrom(store: EgmSqliteBundleStore, goalId: string, reservationId: string): EgmReservation {
  const value = store.loadState().goals[goalId]!.egm_reservations;
  assert.ok(Array.isArray(value));
  const found = value.filter((entry) => (entry as EgmReservation).reservation_id === reservationId);
  assert.equal(found.length, 1);
  return found[0] as EgmReservation;
}

function reserve(store: EgmSqliteBundleStore, goalId: string, reservationId: string, operationId: string) {
  const state = store.loadState();
  return store.apply({
    kind: "reserve",
    operation_id: operationId,
    expected_goal_revision: state.goal_revisions[goalId]!,
    expected_index_revision: state.index_revision,
    reservation: input(goalId, reservationId),
  });
}

function transition(store: EgmSqliteBundleStore, goalId: string, reservationId: string, operationId: string, change: EgmTransition) {
  const state = store.loadState();
  const reservation = reservationFrom(store, goalId, reservationId);
  return store.apply({
    kind: "transition",
    operation_id: operationId,
    goal_id: goalId,
    reservation_id: reservationId,
    expected_goal_revision: state.goal_revisions[goalId]!,
    expected_index_revision: state.index_revision,
    expected_reservation_revision: reservation.revision,
    transition: change,
    lease_fact: leaseFact(reservation),
  });
}

function withStore(callback: (store: EgmSqliteBundleStore, directory: string) => void): void {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-sqlite-bundle-"));
  const store = new EgmSqliteBundleStore(directory);
  try { store.open(); callback(store, directory); }
  finally { store.close(); rmSync(directory, {recursive: true, force: true}); }
}

test("enrollment and reservation persist atomically and survive reopen", () => {
  withStore((store, directory) => {
    const enrolled = store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a", todos: [], leases: []}});
    assert.equal(enrolled.status, "applied");
    const reserved = reserve(store, "goal-a", "reservation-a", "reserve-a");
    assert.equal(reserved.status, "applied");
    assert.equal(Object.keys(store.loadState().checkout_index).length, 2);
    assert.equal(store.readReceipt("reserve-a")?.status, "applied");
    store.close();
    const reopened = new EgmSqliteBundleStore(directory, {existingOnly: true});
    try {
      reopened.open();
      assert.equal(Object.keys(reopened.loadState().checkout_index).length, 2);
      assert.equal(reservationFrom(reopened, "goal-a", "reservation-a").state, "reserved");
      assert.equal(reopened.identity().startsWith("egm-sqlite:"), true);
    } finally { reopened.close(); }
  });
});

test("cross-Goal reservation conflict rolls back the entire bundle", () => {
  withStore((store) => {
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    store.enrollGoal({operation_id: "enroll-b", goal_id: "goal-b", projection: {goal_id: "goal-b"}});
    assert.equal(reserve(store, "goal-a", "reservation-a", "reserve-a").status, "applied");
    const before = store.loadState();
    const conflict = reserve(store, "goal-b", "reservation-b", "reserve-b");
    assert.equal(conflict.status, "conflict");
    assert.equal(conflict.reason_code, "index_conflict");
    assert.deepEqual(store.loadState(), before);
    assert.equal(store.readReceipt("reserve-b"), null);
  });
});

test("same operation replays and conflicting operation identity is rejected", () => {
  withStore((store) => {
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    const state = store.loadState();
    const mutation = {
      kind: "reserve",
      operation_id: "reserve-a",
      expected_goal_revision: state.goal_revisions["goal-a"]!,
      expected_index_revision: state.index_revision,
      reservation: input("goal-a", "reservation-a"),
    } as const;
    const first = store.apply(mutation);
    const replay = store.apply(mutation);
    assert.equal(first.status, "applied");
    assert.deepEqual(replay, first);
    const conflict = store.apply({...mutation, reservation: {...mutation.reservation, prepared_receipt_id: "receipt-other"}});
    assert.equal(conflict.status, "conflict");
    assert.equal(conflict.reason_code, "operation_id_exists");
  });
});

test("stale caller revisions are rejected before any write", () => {
  withStore((store) => {
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    const state = store.loadState();
    const result = store.apply({
      kind: "reserve",
      operation_id: "reserve-a",
      expected_goal_revision: "f".repeat(64),
      expected_index_revision: state.index_revision,
      reservation: input("goal-a", "reservation-a"),
    });
    assert.equal(result.status, "conflict");
    assert.equal(result.reason_code, "stale_revision");
    assert.deepEqual(store.loadState(), state);
  });
});

test("enrollment is idempotent for the same operation and rejects reuse", () => {
  withStore((store) => {
    const enrollment = {operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}} as const;
    const first = store.enrollGoal(enrollment);
    assert.equal(first.status, "applied");
    assert.deepEqual(store.enrollGoal(enrollment), first);
    assert.equal(store.enrollGoal({...enrollment, projection: {goal_id: "goal-a", changed: true}}).status, "conflict");
  });
});

test("release persists retired index entries and permits later reservation", () => {
  withStore((store) => {
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    assert.equal(reserve(store, "goal-a", "reservation-a", "reserve-a").status, "applied");
    assert.equal(transition(store, "goal-a", "reservation-a", "block-a", {kind: "blocked", blocked_reason: "operator_stop", now: LATER}).status, "applied");
    assert.equal(transition(store, "goal-a", "reservation-a", "termination-a", {kind: "termination_recorded", termination_reference: "termination-a", now: LATER}).status, "applied");
    assert.equal(transition(store, "goal-a", "reservation-a", "release-a", {kind: "released", now: LATER}).status, "applied");
    const state = store.loadState();
    assert.equal(Object.values(state.checkout_index).every((entry) => entry.state === "retired"), true);
    assert.equal(reserve(store, "goal-a", "reservation-b", "reserve-b").status, "applied");
  });
});

test("store identity and private file modes are enforced on reopen", () => {
  withStore((store, directory) => {
    const identity = store.identity();
    assert.equal((statSync(store.path).mode & 0o777), 0o600);
    store.close();
    assert.throws(() => new EgmSqliteBundleStore(directory, {existingOnly: true, expectedIdentity: "egm-sqlite:" + "0".repeat(32)}).open());
    const reopened = new EgmSqliteBundleStore(directory, {existingOnly: true, expectedIdentity: identity});
    try { reopened.open(); assert.equal(reopened.identity(), identity); }
    finally { reopened.close(); }
  });
});

test("expected identity cannot create a missing selected store", () => {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-sqlite-missing-"));
  try {
    assert.throws(() => new EgmSqliteBundleStore(directory, {expectedIdentity: "egm-sqlite:" + "0".repeat(32)}).open());
    assert.equal(existsSync(path.join(directory, "egm-authority.sqlite")), false);
  } finally { rmSync(directory, {recursive: true, force: true}); }
});

test("cross-process reservation race admits one checkout winner", async () => {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-sqlite-process-race-"));
  const store = new EgmSqliteBundleStore(directory);
  const run = promisify(execFile);
  try {
    store.open();
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    store.enrollGoal({operation_id: "enroll-b", goal_id: "goal-b", projection: {goal_id: "goal-b"}});
    const state = store.loadState();
    const script = `
      import {EgmSqliteBundleStore} from './loopx/control_plane/egm/sqlite_store.ts';
      const [directory, goalId, operationId, expectedGoal, expectedIndex, reservationJson] = process.argv.slice(1);
      const store = new EgmSqliteBundleStore(directory, {existingOnly: true});
      store.open();
      const result = store.apply({kind: "reserve", operation_id: operationId, expected_goal_revision: expectedGoal,
        expected_index_revision: expectedIndex, reservation: JSON.parse(reservationJson)});
      store.close();
      process.stdout.write(JSON.stringify(result));
    `;
    const invoke = (goalId: string, operationId: string) => run(process.execPath, [
      "--no-warnings", "--experimental-sqlite", "--experimental-strip-types", "--input-type=module", "-e", script,
      directory, goalId, operationId, state.goal_revisions[goalId]!, state.index_revision, JSON.stringify(input(goalId, `reservation-${goalId}`)),
    ], {cwd: process.cwd(), timeout: 30_000, maxBuffer: 1024 * 1024});
    const results = await Promise.all([invoke("goal-a", "reserve-a"), invoke("goal-b", "reserve-b")]);
    const statuses = results.map((result) => JSON.parse(result.stdout).status).sort();
    assert.deepEqual(statuses, ["applied", "conflict"]);
    assert.equal(Object.keys(store.loadState().checkout_index).length, 2);
  } finally { store.close(); rmSync(directory, {recursive: true, force: true}); }
});

test("corrupted receipt and projection digest fail closed", async () => {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-sqlite-corrupt-"));
  const store = new EgmSqliteBundleStore(directory);
  try {
    store.open();
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    store.close();
    const {DatabaseSync} = await import("node:sqlite");
    const db = new DatabaseSync(store.path, {readOnly: false, allowExtension: false});
    try {
      db.exec("BEGIN IMMEDIATE");
      db.prepare("UPDATE egm_receipts SET result_json = ? WHERE operation_id = ?").run("{}", "enroll-a");
      db.prepare("UPDATE goal_heads SET projection_digest = ? WHERE goal_id = ?").run("0".repeat(64), "goal-a");
      db.exec("COMMIT");
    } finally { db.close(); }
    store.open();
    assert.throws(() => store.readReceipt("enroll-a"));
    assert.throws(() => store.loadState());
  } finally { store.close(); rmSync(directory, {recursive: true, force: true}); }
});

test("corrupted mutation digest cannot replay a different mutation", async () => {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-sqlite-mutation-corrupt-"));
  const store = new EgmSqliteBundleStore(directory);
  try {
    store.open();
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    const state = store.loadState();
    const mutation = {
      kind: "reserve",
      operation_id: "reserve-a",
      expected_goal_revision: state.goal_revisions["goal-a"]!,
      expected_index_revision: state.index_revision,
      reservation: input("goal-a", "reservation-a"),
    } as const;
    assert.equal(store.apply(mutation).status, "applied");
    store.close();
    const {DatabaseSync} = await import("node:sqlite");
    const {createHash} = await import("node:crypto");
    const db = new DatabaseSync(store.path, {readOnly: false, allowExtension: false});
    try {
      db.exec("BEGIN IMMEDIATE");
      const other = {...mutation, reservation: {...mutation.reservation, prepared_receipt_id: "receipt-other"}};
      const corrupted = createHash("sha256").update(JSON.stringify(other)).digest("hex");
      db.prepare("UPDATE egm_commits SET mutation_digest = ? WHERE operation_id = ?").run(corrupted, "reserve-a");
      db.exec("COMMIT");
    } finally { db.close(); }
    store.open();
    const result = store.apply({...mutation, reservation: {...mutation.reservation, prepared_receipt_id: "receipt-other"}});
    assert.notEqual(result.status, "applied");
  } finally { store.close(); rmSync(directory, {recursive: true, force: true}); }
});

test("current Goal revision must match retained commits", async () => {
  const directory = mkdtempSync(path.join(os.tmpdir(), "egm-sqlite-head-corrupt-"));
  const store = new EgmSqliteBundleStore(directory);
  try {
    store.open();
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    store.close();
    const {DatabaseSync} = await import("node:sqlite");
    const db = new DatabaseSync(store.path, {readOnly: false, allowExtension: false});
    try {
      db.exec("BEGIN IMMEDIATE");
      db.prepare("UPDATE goal_heads SET goal_revision = ? WHERE goal_id = ?").run("f".repeat(64), "goal-a");
      db.exec("COMMIT");
    } finally { db.close(); }
    store.open();
    assert.throws(() => store.loadState());
  } finally { store.close(); rmSync(directory, {recursive: true, force: true}); }
});

test("inactive lease is a conflict, not a storage failure", () => {
  withStore((store) => {
    store.enrollGoal({operation_id: "enroll-a", goal_id: "goal-a", projection: {goal_id: "goal-a"}});
    assert.equal(reserve(store, "goal-a", "reservation-a", "reserve-a").status, "applied");
    const state = store.loadState();
    const reservation = reservationFrom(store, "goal-a", "reservation-a");
    const result = store.apply({
      kind: "transition",
      operation_id: "baseline-a",
      goal_id: "goal-a",
      reservation_id: "reservation-a",
      expected_goal_revision: state.goal_revisions["goal-a"]!,
      expected_index_revision: state.index_revision,
      expected_reservation_revision: reservation.revision,
      transition: {kind: "baseline_passed", baseline_reference: "baseline-a", now: LATER},
      lease_fact: {...leaseFact(reservation), active: false},
    });
    assert.equal(result.status, "conflict");
    assert.equal(result.reason_code, "lease_inactive");
  });
});
