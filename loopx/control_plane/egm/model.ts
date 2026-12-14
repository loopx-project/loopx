import { canonicalAuthoritySha256 } from "../coordination/authority_store_codec.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";

/** Pure EGM fill-lifecycle state and checkout-index invariants.
 *
 * This module owns no I/O, command execution, persistence, or authority grant.
 * Transitions are evaluated against one canonical read set by the transaction
 * adapter. Persisted state is internal LoopX authority, not an exchanged record
 * schema or a reusable verification token.
 */

export const EGM_RESERVATION_STATES = Object.freeze([
  "reserved",
  "baseline_passed",
  "fill_authorized",
  "validating",
  "fill_settled",
  "claimed",
  "admitted",
  "registered",
  "blocked",
  "released",
] as const);

export type EgmReservationState = (typeof EGM_RESERVATION_STATES)[number];
export type EgmWriterRole = "executor" | "controller" | "host" | "none";

export interface EgmCheckoutIdentity {
  readonly host: string;
  readonly storage: string;
  readonly canonical_root_id: string;
  readonly physical_root_id: string;
  readonly common_directory_id: string;
  readonly repository_id: string;
  readonly base_commit: string;
}

export interface EgmCheckoutIndexEntry {
  readonly schema_version: "loopx_egm_checkout_index_v0";
  readonly checkout_key: string;
  readonly reservation_id: string;
  readonly goal_id: string;
  readonly writer_generation: number;
  readonly state: "active" | "retired";
}

export interface EgmPackageIdentity {
  readonly skeleton_version: string;
  readonly manifest_sha256: string;
  readonly snapshot_digest: string;
}

/** Already loaded EGM approval handoff consumed by the thin LoopX adapter.
 *
 * `approvedVersion` is `finalizeApproval(...).version`, `approvedManifestSha256`
 * is the raw digest of the approved manifest, and `snapshotSha256sums` is
 * `finalizeApproval(...).snapshot.sha256sums` (not the digest of the written
 * checksum file, whose trailing newline is excluded from the snapshot digest).
 */
export interface EgmApprovalHandoffIdentity {
  readonly approvedVersion: string;
  readonly approvedManifestSha256: string;
  readonly snapshotSha256sums: string;
}

/** Pure EGM approval handoff → LoopX package identity projection.
 *
 * The mapper trusts an approval handoff that the established loader and
 * trusted readback already validated. It performs no filesystem, network,
 * process, or reviewer calls, no approval verification, member enumeration, or
 * body parsing, and it never re-derives the snapshot digest. Missing approvals
 * and digest mismatches remain loader/readback failures, and `createReservation`
 * remains the sole validator of the resulting identity fields.
 */
export function toEgmPackageIdentity(handoff: EgmApprovalHandoffIdentity): EgmPackageIdentity {
  return Object.freeze({
    skeleton_version: handoff.approvedVersion,
    manifest_sha256: handoff.approvedManifestSha256,
    snapshot_digest: handoff.snapshotSha256sums,
  });
}

export interface EgmReadinessSelection {
  readonly host_build_id: string;
  readonly bridge_build_id: string;
  readonly contract_sha256: string;
  readonly p0_reference: string;
  readonly runtime_profile: string;
}

export interface EgmLeaseBinding {
  readonly goal_id: string;
  readonly todo_id: string;
  readonly owner: string;
  readonly acquisition_operation_id: string;
  readonly lease_idempotency_key: string;
  readonly lease_epoch: number;
}

export interface EgmControllerVerificationReference {
  readonly operation_id: string;
  readonly reservation_id: string;
  readonly grant_id: string;
  readonly submission_id: string;
  readonly evidence_sha256: string;
  readonly input_set_sha256: string;
  readonly binding_sha256: string;
}

export interface EgmReservation {
  readonly schema_version: "loopx_egm_reservation_v0";
  readonly reservation_id: string;
  readonly goal_id: string;
  readonly todo_id: string;
  readonly state: EgmReservationState;
  readonly revision: number;
  readonly writer_generation: number;
  readonly checkout: EgmCheckoutIdentity;
  readonly checkout_index_keys: readonly [string, string];
  readonly package: EgmPackageIdentity;
  readonly readiness: EgmReadinessSelection;
  readonly lease: EgmLeaseBinding;
  readonly baseline_reference: string | null;
  readonly grant_id: string | null;
  readonly grant_state: "not_issued" | "active" | "closed";
  readonly prepared_receipt_id: string;
  readonly submission_id: string | null;
  readonly controller_verification: EgmControllerVerificationReference | null;
  readonly settlement_operation_id: string | null;
  readonly claim_operation_id: string | null;
  readonly admission_id: string | null;
  readonly supervisor_identity: string | null;
  readonly launch_right: "not_issued" | "issued" | "consumed" | "disabled";
  readonly registered_run_id: string | null;
  readonly ever_registered: boolean;
  readonly terminal_audit_reference: string | null;
  readonly termination_reference: string | null;
  readonly recovery_reference: string | null;
  readonly blocked_reason: string | null;
  readonly created_at: string;
  readonly updated_at: string;
}

export interface EgmLeaseReadFact {
  readonly owner: string;
  readonly acquisition_operation_id: string;
  readonly lease_idempotency_key: string;
  readonly lease_epoch: number;
  readonly active: boolean;
  readonly expires_at: string;
  readonly observed_at: string;
}

export interface EgmReserveInput {
  readonly reservation_id: string;
  readonly goal_id: string;
  readonly todo_id: string;
  readonly checkout: EgmCheckoutIdentity;
  readonly package: EgmPackageIdentity;
  readonly readiness: EgmReadinessSelection;
  readonly lease: EgmLeaseBinding;
  readonly prepared_receipt_id: string;
  readonly now: string;
}

export type EgmTransition =
  | { readonly kind: "baseline_passed"; readonly baseline_reference: string; readonly now: string }
  | { readonly kind: "fill_authorized"; readonly grant_id: string; readonly now: string }
  | { readonly kind: "submitted"; readonly submission_id: string; readonly now: string }
  | {
      readonly kind: "claimed";
      readonly claim_operation_id: string;
      readonly lease: EgmLeaseBinding;
      readonly now: string;
    }
  | {
      readonly kind: "admitted";
      readonly admission_id: string;
      readonly supervisor_identity: string;
      readonly now: string;
    }
  | { readonly kind: "launch_consumed"; readonly now: string }
  | { readonly kind: "registered"; readonly registered_run_id: string; readonly now: string }
  | { readonly kind: "terminal_audit_recorded"; readonly terminal_audit_reference: string; readonly now: string }
  | { readonly kind: "termination_recorded"; readonly termination_reference: string; readonly now: string }
  | { readonly kind: "recovery_recorded"; readonly recovery_reference: string; readonly now: string }
  | { readonly kind: "blocked"; readonly blocked_reason: string; readonly now: string }
  | { readonly kind: "released"; readonly now: string };

export class EgmModelError extends Error {
  readonly code:
    | "invalid_identity"
    | "invalid_transition"
    | "stale_revision"
    | "lease_mismatch"
    | "lease_inactive"
    | "index_conflict"
    | "index_inconsistent"
    | "receipt_not_eligible"
    | "launch_not_issued"
    | "release_not_proven";

  constructor(code: EgmModelError["code"], message: string) {
    super(message);
    this.name = "EgmModelError";
    this.code = code;
  }
}

const DIGEST = BARE_SHA256_PATTERN;
const TOKEN = /^[A-Za-z0-9_.:-]{1,160}$/u;
const COMMIT = /^[0-9a-f]{7,64}$/u;

function requireToken(value: string, label: string): string {
  if (typeof value !== "string" || !TOKEN.test(value)) {
    throw new EgmModelError("invalid_identity", `${label} must be a bounded public-safe token`);
  }
  return value;
}

function requireDigest(value: string, label: string): string {
  if (typeof value !== "string" || !DIGEST.test(value)) {
    throw new EgmModelError("invalid_identity", `${label} must be a lowercase SHA-256 digest`);
  }
  return value;
}

function requireCommit(value: string, label: string): string {
  if (typeof value !== "string" || !COMMIT.test(value)) {
    throw new EgmModelError("invalid_identity", `${label} must be a Git commit identity`);
  }
  return value;
}

function requireTime(value: string, label: string): string {
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) throw new EgmModelError("invalid_identity", `${label} must be an ISO timestamp`);
  return value;
}

function requirePositiveInteger(value: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new EgmModelError("invalid_identity", `${label} must be a positive safe integer`);
  }
  return value;
}

function validateLeaseBinding(lease: EgmLeaseBinding, goalId: string, todoId: string): void {
  requireToken(lease.owner, "lease.owner");
  requireToken(lease.acquisition_operation_id, "lease.acquisition_operation_id");
  requireToken(lease.lease_idempotency_key, "lease.lease_idempotency_key");
  requirePositiveInteger(lease.lease_epoch, "lease.lease_epoch");
  if (lease.goal_id !== goalId || lease.todo_id !== todoId) {
    throw new EgmModelError("lease_mismatch", "lease binding does not match the reservation Goal and Todo");
  }
}

export function checkoutIndexKeys(checkout: EgmCheckoutIdentity): readonly [string, string] {
  for (const [label, value] of [
    ["host", checkout.host],
    ["storage", checkout.storage],
    ["canonical_root_id", checkout.canonical_root_id],
    ["physical_root_id", checkout.physical_root_id],
    ["common_directory_id", checkout.common_directory_id],
    ["repository_id", checkout.repository_id],
  ] as const) requireDigest(value, `checkout.${label}`);
  requireCommit(checkout.base_commit, "checkout.base_commit");
  if (checkout.canonical_root_id === checkout.physical_root_id) {
    throw new EgmModelError("invalid_identity", "checkout canonical and physical root identities must be distinct");
  }
  return Object.freeze([
    `canonical:${checkout.host}:${checkout.storage}:${checkout.canonical_root_id}`,
    `physical:${checkout.host}:${checkout.storage}:${checkout.physical_root_id}`,
  ]);
}

export function createReservation(input: EgmReserveInput, index: ReadonlyMap<string, EgmCheckoutIndexEntry>): EgmReservation {
  const reservationId = requireToken(input.reservation_id, "reservation_id");
  const goalId = requireToken(input.goal_id, "goal_id");
  const todoId = requireToken(input.todo_id, "todo_id");
  const preparedReceiptId = requireToken(input.prepared_receipt_id, "prepared_receipt_id");
  const now = requireTime(input.now, "now");
  const keys = checkoutIndexKeys(input.checkout);
  for (const key of keys) {
    const existing = index.get(key);
    if (existing !== undefined && existing.state === "active") {
      throw new EgmModelError("index_conflict", `checkout index key is already reserved: ${key}`);
    }
  }
  requireDigest(input.package.manifest_sha256, "package.manifest_sha256");
  requireDigest(input.package.snapshot_digest, "package.snapshot_digest");
  requireToken(input.package.skeleton_version, "package.skeleton_version");
  requireDigest(input.readiness.contract_sha256, "readiness.contract_sha256");
  for (const [label, value] of [
    ["host_build_id", input.readiness.host_build_id],
    ["bridge_build_id", input.readiness.bridge_build_id],
    ["p0_reference", input.readiness.p0_reference],
    ["runtime_profile", input.readiness.runtime_profile],
    ["lease.owner", input.lease.owner],
    ["lease.acquisition_operation_id", input.lease.acquisition_operation_id],
    ["lease.lease_idempotency_key", input.lease.lease_idempotency_key],
  ] as const) requireToken(value, label);
  validateLeaseBinding(input.lease, goalId, todoId);
  return Object.freeze({
    schema_version: "loopx_egm_reservation_v0",
    reservation_id: reservationId,
    goal_id: goalId,
    todo_id: todoId,
    state: "reserved",
    revision: 1,
    writer_generation: 1,
    checkout: Object.freeze({ ...input.checkout }),
    checkout_index_keys: keys,
    package: Object.freeze({ ...input.package }),
    readiness: Object.freeze({ ...input.readiness }),
    lease: Object.freeze({ ...input.lease }),
    baseline_reference: null,
    grant_id: null,
    grant_state: "not_issued",
    prepared_receipt_id: preparedReceiptId,
    submission_id: null,
    controller_verification: null,
    settlement_operation_id: null,
    claim_operation_id: null,
    admission_id: null,
    supervisor_identity: null,
    launch_right: "not_issued",
    registered_run_id: null,
    ever_registered: false,
    terminal_audit_reference: null,
    termination_reference: null,
    recovery_reference: null,
    blocked_reason: null,
    created_at: now,
    updated_at: now,
  });
}

export function createCheckoutIndexEntries(reservation: EgmReservation): readonly EgmCheckoutIndexEntry[] {
  return Object.freeze(reservation.checkout_index_keys.map((checkoutKey) => Object.freeze({
    schema_version: "loopx_egm_checkout_index_v0" as const,
    checkout_key: checkoutKey,
    reservation_id: reservation.reservation_id,
    goal_id: reservation.goal_id,
    writer_generation: reservation.writer_generation,
    state: "active" as const,
  })));
}

export function assertCheckoutIndexConsistency(
  reservation: EgmReservation,
  index: ReadonlyMap<string, EgmCheckoutIndexEntry>,
): void {
  for (const key of reservation.checkout_index_keys) {
    const entry = index.get(key);
    if (entry === undefined) {
      throw new EgmModelError("index_inconsistent", `checkout index key is missing: ${key}`);
    }
    if (entry.state !== "active" || entry.reservation_id !== reservation.reservation_id ||
        entry.goal_id !== reservation.goal_id || entry.writer_generation !== reservation.writer_generation) {
      throw new EgmModelError("index_inconsistent", `checkout index entry does not match the reservation: ${key}`);
    }
  }
}

export function assertCurrentLease(
  reservation: EgmReservation,
  fact: EgmLeaseReadFact,
  now: string,
  maxObservationAgeMs = 30_000,
): void {
  const observedAt = Date.parse(fact.observed_at);
  const currentAt = Date.parse(now);
  const expiresAt = Date.parse(fact.expires_at);
  if (![observedAt, currentAt, expiresAt].every(Number.isFinite)) {
    throw new EgmModelError("invalid_identity", "lease observation timestamps must be valid ISO times");
  }
  if (observedAt > currentAt || observedAt < Date.parse(reservation.updated_at) || currentAt - observedAt > maxObservationAgeMs) {
    throw new EgmModelError("invalid_identity", "lease observation must be current at the transaction boundary");
  }
  if (fact.owner !== reservation.lease.owner ||
      fact.acquisition_operation_id !== reservation.lease.acquisition_operation_id ||
      fact.lease_idempotency_key !== reservation.lease.lease_idempotency_key ||
      fact.lease_epoch !== reservation.lease.lease_epoch) {
    throw new EgmModelError("lease_mismatch", "current lease does not match the reservation acquisition identity");
  }
  if (!fact.active || expiresAt <= currentAt) {
    throw new EgmModelError("lease_inactive", "current lease is inactive or expired at the transaction boundary");
  }
}

export function receiptEligibility(reservation: EgmReservation): "eligible" | "consumed" | "ineligible" {
  if (reservation.state === "fill_settled") return "eligible";
  if (["claimed", "admitted", "registered"].includes(reservation.state)) return "consumed";
  return "ineligible";
}

export function writerRole(reservation: EgmReservation): EgmWriterRole {
  if (reservation.state === "fill_authorized") return "executor";
  if (reservation.state === "validating") return "controller";
  if (reservation.state === "registered") return "host";
  return "none";
}

function requireState(reservation: EgmReservation, expected: EgmReservationState): void {
  if (reservation.state !== expected) {
    throw new EgmModelError("invalid_transition", `cannot transition from ${reservation.state}; expected ${expected}`);
  }
}

export function assertControllerVerificationBinding(
  reservation: EgmReservation,
  verification: EgmControllerVerificationReference,
): void {
  requireToken(verification.operation_id, "controller_verification.operation_id");
  requireDigest(verification.evidence_sha256, "controller_verification.evidence_sha256");
  requireDigest(verification.input_set_sha256, "controller_verification.input_set_sha256");
  requireDigest(verification.binding_sha256, "controller_verification.binding_sha256");
  if (reservation.grant_id === null || reservation.submission_id === null) {
    throw new EgmModelError("invalid_transition", "settlement requires an active grant and submission");
  }
  if (verification.reservation_id !== reservation.reservation_id || verification.grant_id !== reservation.grant_id ||
      verification.submission_id !== reservation.submission_id) {
    throw new EgmModelError("invalid_identity", "controller verification is bound to a different reservation, grant, or submission");
  }
  if (verification.binding_sha256 !== controllerVerificationBindingSha256(reservation, verification.input_set_sha256)) {
    throw new EgmModelError("invalid_identity", "controller verification binding does not match the reservation checkout, package, or readiness");
  }
}

function advance(reservation: EgmReservation, patch: Partial<EgmReservation>, now: string): EgmReservation {
  requireTime(now, "now");
  if (Date.parse(now) < Date.parse(reservation.updated_at)) {
    throw new EgmModelError("invalid_identity", "transition time precedes the current reservation revision");
  }
  return Object.freeze({
    ...reservation,
    ...patch,
    revision: reservation.revision + 1,
    updated_at: now,
  });
}

export function controllerVerificationBindingSha256(reservation: EgmReservation, inputSetSha256: string): string {
  const payload = {
    reservation_id: reservation.reservation_id,
    grant_id: reservation.grant_id,
    submission_id: reservation.submission_id,
    checkout: reservation.checkout,
    package: reservation.package,
    readiness: reservation.readiness,
    input_set_sha256: inputSetSha256,
  };
  return canonicalAuthoritySha256(payload);
}

/** Apply one policy transition. The caller must supply the canonical read set,
 * current lease fact, checkout index, and expected revision to the transaction
 * adapter; this pure function never performs I/O. */
export function transitionReservation(
  reservation: EgmReservation,
  transition: EgmTransition,
  options: { readonly expected_revision: number; readonly lease_fact: EgmLeaseReadFact },
): EgmReservation {
  if (options.expected_revision !== reservation.revision) {
    throw new EgmModelError("stale_revision", "reservation revision changed before the transition");
  }
  assertCurrentLease(reservation, options.lease_fact, transition.now);
  switch (transition.kind) {
    case "baseline_passed":
      requireState(reservation, "reserved");
      requireToken(transition.baseline_reference, "baseline_reference");
      return advance(reservation, { state: "baseline_passed", baseline_reference: transition.baseline_reference }, transition.now);
    case "fill_authorized":
      requireState(reservation, "baseline_passed");
      requireToken(transition.grant_id, "grant_id");
      return advance(reservation, { state: "fill_authorized", grant_id: transition.grant_id, grant_state: "active" }, transition.now);
    case "submitted":
      requireState(reservation, "fill_authorized");
      requireToken(transition.submission_id, "submission_id");
      return advance(reservation, { state: "validating", submission_id: transition.submission_id }, transition.now);
    case "claimed": {
      requireState(reservation, "fill_settled");
      if (receiptEligibility(reservation) !== "eligible") {
        throw new EgmModelError("receipt_not_eligible", "prepared receipt is not eligible for claim");
      }
      requireToken(transition.claim_operation_id, "claim_operation_id");
      validateLeaseBinding(transition.lease, reservation.goal_id, reservation.todo_id);
      if (transition.lease.owner === reservation.lease.owner || transition.lease.lease_epoch <= reservation.lease.lease_epoch) {
        throw new EgmModelError("lease_mismatch", "claim requires a new owner and a higher lease epoch for the same Todo");
      }
      return advance(reservation, {
        state: "claimed",
        claim_operation_id: transition.claim_operation_id,
        lease: Object.freeze({ ...transition.lease }),
        writer_generation: reservation.writer_generation + 1,
      }, transition.now);
    }
    case "admitted":
      requireState(reservation, "claimed");
      requireToken(transition.admission_id, "admission_id");
      requireToken(transition.supervisor_identity, "supervisor_identity");
      return advance(reservation, {
        state: "admitted",
        admission_id: transition.admission_id,
        supervisor_identity: transition.supervisor_identity,
        launch_right: "issued",
      }, transition.now);
    case "launch_consumed":
      requireState(reservation, "admitted");
      if (reservation.launch_right !== "issued") {
        throw new EgmModelError("launch_not_issued", "launch right is not issued");
      }
      return advance(reservation, { launch_right: "consumed" }, transition.now);
    case "registered":
      requireState(reservation, "admitted");
      if (reservation.launch_right !== "consumed") {
        throw new EgmModelError("launch_not_issued", "Host registration requires a consumed launch right");
      }
      requireToken(transition.registered_run_id, "registered_run_id");
      return advance(reservation, { state: "registered", registered_run_id: transition.registered_run_id, ever_registered: true }, transition.now);
    case "terminal_audit_recorded":
      if (!["registered", "blocked"].includes(reservation.state)) {
        throw new EgmModelError("invalid_transition", "terminal audit requires a registered or retained blocked run");
      }
      requireToken(transition.terminal_audit_reference, "terminal_audit_reference");
      return advance(reservation, { terminal_audit_reference: transition.terminal_audit_reference }, transition.now);
    case "termination_recorded":
      if (!["registered", "blocked"].includes(reservation.state)) {
        throw new EgmModelError("invalid_transition", "termination evidence requires a registered or retained blocked run");
      }
      requireToken(transition.termination_reference, "termination_reference");
      return advance(reservation, { termination_reference: transition.termination_reference }, transition.now);
    case "recovery_recorded":
      if (!["blocked", "registered"].includes(reservation.state)) {
        throw new EgmModelError("invalid_transition", "recovery evidence requires a retained run");
      }
      requireToken(transition.recovery_reference, "recovery_reference");
      return advance(reservation, { state: "blocked", recovery_reference: transition.recovery_reference }, transition.now);
    case "blocked":
      if (reservation.state === "released") {
        throw new EgmModelError("invalid_transition", "released reservations are terminal");
      }
      requireToken(transition.blocked_reason, "blocked_reason");
      return advance(reservation, { state: "blocked", blocked_reason: transition.blocked_reason, grant_state: "closed" }, transition.now);
    case "released":
      if (!["blocked", "registered"].includes(reservation.state) || reservation.termination_reference === null) {
        throw new EgmModelError("release_not_proven", "release requires a retained run and authoritative termination evidence");
      }
      if (reservation.grant_state !== "closed") {
        throw new EgmModelError("release_not_proven", "release requires the fill grant to be closed");
      }
      if (reservation.ever_registered && reservation.terminal_audit_reference === null) {
        throw new EgmModelError("release_not_proven", "registered-run release requires a terminal audit reference");
      }
      return advance(reservation, { state: "released" }, transition.now);
    default:
      throw new EgmModelError("invalid_transition", "unsupported EGM reservation transition");
  }
}

export function retireCheckoutIndexEntries(
  reservation: EgmReservation,
  index: ReadonlyMap<string, EgmCheckoutIndexEntry>,
): readonly EgmCheckoutIndexEntry[] {
  if (reservation.state !== "released") {
    throw new EgmModelError("invalid_transition", "only released reservations retire checkout index entries");
  }
  return Object.freeze(reservation.checkout_index_keys.map((key) => {
    const entry = index.get(key);
    if (entry === undefined || entry.reservation_id !== reservation.reservation_id) {
      throw new EgmModelError("index_inconsistent", `checkout index entry cannot be retired: ${key}`);
    }
    return Object.freeze({ ...entry, state: "retired" as const });
  }));
}
