import {isDeepStrictEqual} from "node:util";
import {HANDOFF_MODES} from "../coordination/handoff_mode_vocabulary.ts";
import {HANDOFF_MODE_RETIRED_REASON, retiredHandoffModeRejection} from "../coordination/handoff_mode_policy.ts";
import type {JsonObject} from "../effect_program.ts";
import {canonicalTaskLease} from "../coordination/task_lease_state.ts";
import {isPreparationLeaseKey, leaseEpoch, leaseIsActive, LEASE_WORKSPACE_DIVERGENCE} from "./task_lease_record.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {
  jsonObject,
  optionalNonEmptyString,
  requireBoolean,
  requireJsonObject,
  requireInteger,
  requireNonEmptyString,
  requireStringLiteral,
} from "../runtime_decode.ts";
import {
  EXECUTION_PREPARATION_FACTS_SCHEMA_VERSION, EXECUTION_PREPARATION_SCHEMA_VERSION,
} from "./execution_preparation_schema.ts";

export {EXECUTION_PREPARATION_FACTS_SCHEMA_VERSION, EXECUTION_PREPARATION_SCHEMA_VERSION};

const LEASE_STATUSES = ["active", "released", "unknown"] as const;

function leaseFact(value: unknown, label: string): JsonObject {
  const lease = requireJsonObject(value, label);
  const status = requireStringLiteral(lease.status, LEASE_STATUSES, `${label}.status`);
  const active = requireBoolean(lease.active, `${label}.active`);
  const owner = optionalNonEmptyString(lease.owner, `${label}.owner`);
  if (active && status !== "active") {
    throw new EffectRuntimeRequestError(`${label}.active requires status=active`);
  }
  let proof: JsonObject | undefined;
  if (lease.lease_proof !== undefined) {
    proof = requireJsonObject(lease.lease_proof, `${label}.lease_proof`);
    const key = requireNonEmptyString(proof.idempotency_key, `${label}.lease_proof.idempotency_key`);
    const version = requireInteger(proof.expected_version, `${label}.lease_proof.expected_version`);
    if (key !== key.trim() || !Number.isSafeInteger(version) || version < 1) {
      throw new EffectRuntimeRequestError(`${label}.lease_proof requires an exact key and positive safe-integer version`);
    }
    proof = {idempotency_key: key, expected_version: version};
  }
  return {status, active, ...(owner === null ? {} : {owner}),
    ...(proof === undefined ? {} : {lease_proof: proof, lease_epoch: leaseEpoch(lease)}),
    ...(lease.bound_turn_instance_id === undefined ? {} : {bound_turn_instance_id: requireNonEmptyString(lease.bound_turn_instance_id, `${label}.bound_turn_instance_id`)}),
    ...(lease.workspace_matches === undefined ? {}
      : {workspace_matches: requireBoolean(lease.workspace_matches, `${label}.workspace_matches`)})};
}

/** Quota has no single execution preparation before an explicit choice.
 * Observe all offered tasks at one revision. A same-owner claim can still
 * enter normal adoption checks. An execution lease belongs to its Turn. */
export function executionHolds(snapshot: JsonObject, offered: JsonObject[], actor: string, at: Date): string[] {
  const goal = requireNonEmptyString(snapshot.goal_id, "goal_id");
  const mode = requireStringLiteral(snapshot.handoff_mode, HANDOFF_MODES, "handoff_mode");
  if (mode !== "hard_lease") return [];
  if (!Array.isArray(snapshot.leases) || !Number.isFinite(at.valueOf())) {
    throw new EffectRuntimeRequestError("execution holds require current lease observations");
  }
  const ids = new Set(offered.map(todo => todo.todo_id));
  const held: string[] = [];
  for (const raw of snapshot.leases) {
    const row = requireJsonObject(raw, "task lease");
    const todo = requireNonEmptyString(row.todo_id, "lease.todo_id");
    if (!ids.has(todo)) continue;
    const lease = canonicalTaskLease(row, goal, todo);
    if (!leaseIsActive(lease, at)) continue;
    if (lease.owner === actor && isPreparationLeaseKey(lease.idempotency_key, lease.bound_turn_instance_id)) continue;
    held.push(todo);
  }
  return held;
}

function claimAction(goalId: string, todoId: string, agentId: string): JsonObject {
  return {
    command: "loopx todo claim",
    cli_args: [
      "todo", "claim", "--goal-id", goalId, "--todo-id", todoId,
      "--agent-id", agentId, "--claimed-by", agentId,
    ],
    host_execution_allowed: true,
    postcondition: "rerun quota should-run and require execution_preparation.state=ready",
    safety: "ordinary managed claim atomically rechecks current ownership, write scopes, workspace isolation, and lease generation",
  };
}

function readyLeasePreparation(
  base: JsonObject, leaseProof: unknown, leaseEpochValue: unknown,
): JsonObject {
  return {...base, state: "ready", delivery_allowed: true,
    reason_code: "matching_active_task_lease",
    // Capture the admitted generation once. Recovery must not borrow a replacement.
    ...(leaseProof === undefined ? {} : {lease_proof: leaseProof, lease_epoch: leaseEpochValue})};
}

/** The Worker does not need the launcher's lease transaction record after admission. */
export function isKnownReadyLeasePreparation(
  value: unknown, agentId: unknown, todoId: string | null,
): boolean {
  const record = jsonObject(value);
  const proof = jsonObject(record?.lease_proof);
  const key = proof?.idempotency_key, version = proof?.expected_version, epoch = record?.lease_epoch;
  if (typeof agentId !== "string" || !agentId || !todoId || typeof key !== "string" ||
      !key || key !== key.trim() || typeof version !== "number" ||
      !Number.isSafeInteger(version) || version < 1 ||
      typeof epoch !== "number" || !Number.isSafeInteger(epoch) || epoch < 1) return false;
  return isDeepStrictEqual(record, readyLeasePreparation({
    schema_version: EXECUTION_PREPARATION_SCHEMA_VERSION,
    todo_id: todoId, agent_id: agentId, handoff_mode: "hard_lease",
  }, {idempotency_key: key, expected_version: version}, epoch));
}

/** Decide whether the selected Todo can execute under its current hard lease.
 *
 * This is a read-model decision.  It never acquires a lease.  A capable Host
 * may execute the returned ordinary claim before starting the model; every
 * authority and workspace check remains owned by that atomic claim.
 */
export function projectExecutionPreparation(value: unknown): JsonObject {
  const request = requireJsonObject(value, "execution preparation facts");
  if (request.schema_version !== EXECUTION_PREPARATION_FACTS_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      `execution_preparation_facts.schema_version must be ${EXECUTION_PREPARATION_FACTS_SCHEMA_VERSION}`,
    );
  }
  const goalId = requireNonEmptyString(request.goal_id, "goal_id");
  const agentId = requireNonEmptyString(request.agent_id, "agent_id");
  const handoffMode = requireStringLiteral(request.handoff_mode, HANDOFF_MODES, "handoff_mode");
  const authorityAvailable = requireBoolean(request.authority_available, "authority_available");
  const selected = requireJsonObject(request.selected_todo, "selected_todo");
  const todoId = requireNonEmptyString(selected.todo_id, "selected_todo.todo_id");
  const claimedBy = optionalNonEmptyString(selected.claimed_by, "selected_todo.claimed_by");
  const status = optionalNonEmptyString(selected.status, "selected_todo.status");
  const rawLeases = request.leases;
  if (!Array.isArray(rawLeases)) {
    throw new EffectRuntimeRequestError("leases must be an array");
  }
  const leases = rawLeases.map((lease, index) => leaseFact(lease, `leases[${index}]`));
  const base = {
    schema_version: EXECUTION_PREPARATION_SCHEMA_VERSION,
    todo_id: todoId,
    agent_id: agentId,
    handoff_mode: handoffMode,
  };

  if (!authorityAvailable) {
    return {...base, state: "authority_unavailable", delivery_allowed: false,
      reason_code: "canonical_authority_unavailable",
      reason: "Canonical Todo and lease authority is unavailable; do not start delivery work."};
  }
  const retired = retiredHandoffModeRejection(handoffMode);
  if (retired) {
    return {...base, state: "blocked_by_conflict", delivery_allowed: false,
      reason_code: retired, reason: HANDOFF_MODE_RETIRED_REASON};
  }
  if (status !== "open") {
    const retained = leases.length === 1 ? leases[0] : null;
    const retiredProof = request.include_retired_lease_for_writeback === true &&
      status !== null && handoffMode === "hard_lease" &&
      (claimedBy === null || claimedBy === agentId) &&
      retained?.status === "released" && retained.owner === agentId
      ? retained.lease_proof : undefined;
    return {...base, state: "blocked_by_conflict", delivery_allowed: false,
      reason_code: "selected_todo_not_open",
      reason: "The selected Todo is no longer open; select current work before execution.",
      ...(retiredProof === undefined ? {} : {retired_lease_proof: retiredProof, lease_epoch: retained?.lease_epoch})};
  }
  if (claimedBy !== null && claimedBy !== agentId) {
    return {...base, state: "blocked_by_conflict", delivery_allowed: false,
      reason_code: "todo_claimed_by_other_agent", owner: claimedBy,
      reason: "The selected Todo is claimed by another agent; do not take over its execution."};
  }
  if (handoffMode === "soft_claim") {
    return {...base, state: "not_required", delivery_allowed: true,
      reason_code: "soft_claim_has_no_execution_lease"};
  }

  const active = leases.filter(lease => lease.active === true);
  if (active.length > 1) {
    return {...base, state: "blocked_by_conflict", delivery_allowed: false,
      reason_code: "multiple_active_task_leases",
      reason: "Multiple active leases were observed for one Todo; repair canonical authority before execution."};
  }
  if (active.length === 1) {
    const owner = optionalNonEmptyString(active[0].owner, "active lease owner");
    if (owner !== agentId) {
      return {...base, state: "blocked_by_conflict", delivery_allowed: false,
        reason_code: "active_lease_owned_by_other_agent", ...(owner ? {owner} : {}),
        reason: "The selected Todo has an active lease owned by another agent; do not take over its execution."};
    }
    if (active[0].workspace_matches === false) {
      return {...base, state: "blocked_by_conflict", delivery_allowed: false,
        reason_code: LEASE_WORKSPACE_DIVERGENCE.code, reason: LEASE_WORKSPACE_DIVERGENCE.reason};
    }
    // A preparatory claim is transferable. A different running Turn retains
    // its execution lease even if both wake-ups have the same Agent identity.
    // Explicit Todo selection can use a manually acquired key. It cannot
    // borrow another Turn's execution lease, even on a fresh read.
    const explicit = request.explicit_selection === undefined ? false
      : requireBoolean(request.explicit_selection, "explicit_selection");
    if (request.unbound_turn_instance_id !== undefined && (!explicit || active[0].bound_turn_instance_id !== undefined)) {
      // An unbound preview has no execution identity to match. Omission still
      // preserves ordinary lease inspection and bound recovery.
      const turn = request.unbound_turn_instance_id === null
        ? null : requireNonEmptyString(request.unbound_turn_instance_id, "unbound_turn_instance_id");
      const key = active[0].bound_turn_instance_id ?? jsonObject(active[0].lease_proof)?.idempotency_key;
      if ((turn === null || key !== turn) && !isPreparationLeaseKey(key, active[0].bound_turn_instance_id)) {
        return {...base, state: "blocked_by_conflict", delivery_allowed: false,
          reason_code: "todo_lease_conflict",
          reason: "Another execution holds this task lease. Wait for release or expiry before starting new work."};
      }
    }
    return readyLeasePreparation(base, active[0].lease_proof, active[0].lease_epoch);
  }

  const prior = leases[0];
  const priorEpoch = leases.length <= 1 ? (prior === undefined ? leaseEpoch(null) : prior.lease_epoch) : undefined;
  const claimEpoch = typeof priorEpoch === "number" && priorEpoch < Number.MAX_SAFE_INTEGER ? priorEpoch + 1 : null;
  const reasonCode = prior?.status === "released"
    ? "task_lease_released"
    : prior?.status === "active"
    ? "task_lease_expired"
    : "task_lease_missing";
  return {...base, state: "claim_required", delivery_allowed: false,
    reason_code: reasonCode,
    reason: "Prepare the selected Todo with one ordinary managed claim before delivery work.",
    ...(claimEpoch === null ? {} : {claim_lease_epoch: claimEpoch}),
    claim: claimAction(goalId, todoId, agentId)};
}
