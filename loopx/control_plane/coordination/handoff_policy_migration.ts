/** Shared ownership migration rules; store promotion and policy upgrade use one owner. */
import type {JsonObject} from "../effect_program.ts";
import {requireStringLiteral} from "../runtime_decode.ts";
import {
  AuthorityStoreProtocolError, canonicalAuthorityObjectList, canonicalAuthoritySha256, requireAuthorityStoreId,
} from "./authority_store_codec.ts";
import {CoordinationProjectionRead} from "./coordination_projection.ts";
import {
  HANDOFF_MODES,
  type HandoffMode,
} from "./handoff_mode_policy.ts";
import {canonicalTaskLease, canonicalLeaseTodoFact} from "./task_lease_state.ts";
import {leaseRepositoryRejection} from "../work_items/task_lease_repository.ts";
import {leaseOwnerRejection} from "../work_items/task_lease_eligibility.ts";
import {leaseEpoch, leaseIsActive, leaseVersion} from "../work_items/task_lease_acquire.ts";
import {normalizeRegisteredTodoAgents, normalizeTodoAgent} from "./todo_agents.ts";
import {coordinationTodoWriteScopes} from "./todo_write_scopes.ts";

export type HandoffPolicyLeaseStatus = "active" | "released";
export type HandoffPolicyLeaseDisposition = "preserved_released" | "preserved_active" | "preserved_expired" | "conflict";
export type HandoffPolicyLeaseConflictKind = "active_lease_incompatible_with_soft_claim" | "active_lease_not_safe_to_preserve";

export interface HandoffPolicyLeaseMigrationObservation {
  readonly validate_ownership: boolean;
  readonly target_mode: HandoffMode;
  readonly lease_status: HandoffPolicyLeaseStatus;
  readonly lease_time_active: boolean;
  readonly owner_eligible: boolean;
  readonly scope_match: boolean;
  readonly repository_match: boolean;
}

export type HandoffPolicyLeaseMigrationVerdict =
  | {readonly disposition: Exclude<HandoffPolicyLeaseDisposition, "conflict">; readonly conflict_kind: null}
  | {readonly disposition: "conflict"; readonly conflict_kind: HandoffPolicyLeaseConflictKind};

export function classifyHandoffPolicyLeaseMigration(
  observation: HandoffPolicyLeaseMigrationObservation,
): HandoffPolicyLeaseMigrationVerdict {
  if (observation.lease_status === "released") return {disposition: "preserved_released", conflict_kind: null};
  // Expiry alone cannot prove the Host stopped. A downgrade must retain its fence.
  if (observation.validate_ownership && observation.target_mode === "soft_claim") {
    return {disposition: "conflict", conflict_kind: "active_lease_incompatible_with_soft_claim"};
  }
  if (!observation.lease_time_active) return {disposition: "preserved_expired", conflict_kind: null};
  if (observation.validate_ownership &&
      !(observation.owner_eligible && observation.scope_match && observation.repository_match)) {
    return {disposition: "conflict", conflict_kind: "active_lease_not_safe_to_preserve"};
  }
  return {disposition: "preserved_active", conflict_kind: null};
}

export interface HandoffPolicyMigrationPlan {
  readonly ready: boolean;
  readonly reason_code?: string;
  readonly reason?: string;
  readonly previous_mode: HandoffMode;
  readonly target_mode: HandoffMode;
  readonly changed: boolean;
  readonly preserved_claims: readonly JsonObject[];
  readonly lease_dispositions: readonly JsonObject[];
  readonly conflicts: readonly JsonObject[];
  readonly target_projection: JsonObject;
  readonly target_projection_sha256: string;
}

export function planHandoffPolicyMigration(
  head: JsonObject, goalId: string, targetMode: HandoffMode,
  registeredAgentsValue: readonly string[], observedAt: Date,
  validateOwnership = true,
): HandoffPolicyMigrationPlan {
  const registeredAgents = normalizeRegisteredTodoAgents(registeredAgentsValue);
  const read = new CoordinationProjectionRead(head, goalId);
  const {todos} = read.todoIndex;
  let leases: ReadonlyMap<string, JsonObject>;
  let graphError: AuthorityStoreProtocolError | undefined;
  try {
    leases = read.coordinationIndex.leases;
  } catch (error) {
    // A dangling edge fails indexing before we can report todo_not_found.
    // Inspect the original rows for diagnostics only, never to authorize a write.
    if (!validateOwnership || !(error instanceof AuthorityStoreProtocolError) || !Array.isArray(head.leases)) throw error;
    graphError = error;
    const rows = canonicalAuthorityObjectList(head.leases, "projection.leases");
    const diagnostic = new Map(rows.map(row => [requireAuthorityStoreId(row.todo_id, "lease.todo_id"), row]));
    if (diagnostic.size !== rows.length) throw error;
    leases = diagnostic;
  }
  read.validateTodoReadModel();
  const previousMode = requireStringLiteral(head.handoff_mode ?? "legacy", HANDOFF_MODES, "source handoff_mode");
  const conflicts: JsonObject[] = [];
  const preservedClaims = [...todos.values()]
    .filter((todo) => todo.archive_state === "active" && todo.done !== true &&
      typeof todo.claimed_by === "string" && todo.claimed_by.trim().length > 0)
    .map((todo) => {
      const claimedBy = normalizeTodoAgent(todo.claimed_by, "todo.claimed_by");
      if (validateOwnership && !registeredAgents.includes(claimedBy)) {
        conflicts.push({
          kind: "claim_owner_not_registered",
          reason_code: "claim_owner_not_registered",
          todo_id: todo.todo_id,
          claimed_by: claimedBy,
        });
      }
      return {
        todo_id: todo.todo_id,
        claimed_by: claimedBy,
        status: todo.status,
        disposition: targetMode === "hard_lease"
          ? "preserved_assignment_requires_lease"
          : "preserved_assignment",
      };
    });

  const leaseDispositions: JsonObject[] = [];
  let orphanConflict = false;
  for (const [todoId, rawLease] of leases) {
    const lease = canonicalTaskLease(rawLease, goalId, todoId);
    const active = leaseIsActive(lease, observedAt);
    const rawTodo = todos.get(todoId);
    const validateActive = validateOwnership && active;
    const ownerRejection = validateActive
      ? leaseOwnerRejection(canonicalLeaseTodoFact(rawTodo), normalizeTodoAgent(lease.owner, "lease.owner"), registeredAgents)
      : null;
    const repositoryRejection = validateActive ? leaseRepositoryRejection(rawTodo, lease) : null;
    const granted = Array.isArray(lease.write_scopes) ? lease.write_scopes : [];
    // Standalone grants may contain extra scopes. Require only the named requirements.
    const scopeMatch = validateActive && rawTodo !== undefined &&
      coordinationTodoWriteScopes(rawTodo).every(scope => granted.includes(scope));
    const {disposition, conflict_kind} = classifyHandoffPolicyLeaseMigration({
      validate_ownership: validateOwnership, target_mode: targetMode,
      lease_status: lease.status === "released" ? "released" : "active", lease_time_active: active,
      owner_eligible: ownerRejection === null, scope_match: scopeMatch, repository_match: repositoryRejection === null,
    });
    if (conflict_kind === "active_lease_incompatible_with_soft_claim") {
      conflicts.push({kind: conflict_kind, reason_code: conflict_kind, todo_id: todoId,
        owner: lease.owner, target_mode: targetMode});
    } else if (conflict_kind === "active_lease_not_safe_to_preserve") {
      conflicts.push({kind: conflict_kind, todo_id: todoId, owner: lease.owner,
        reason_code: ownerRejection ?? repositoryRejection ?? "active_lease_scope_mismatch",
        scope_match: scopeMatch, repository_match: repositoryRejection === null});
    }
    if (rawTodo === undefined && disposition === "conflict") orphanConflict = true;
    leaseDispositions.push({
      todo_id: todoId,
      owner: lease.owner,
      status: lease.status,
      active,
      version: leaseVersion(lease),
      lease_epoch: leaseEpoch(lease),
      disposition,
    });
  }

  if (graphError && !orphanConflict) throw graphError;
  const targetProjection = previousMode === targetMode ? head : {...head, handoff_mode: targetMode};
  const firstConflict = conflicts[0];
  return {
    ready: conflicts.length === 0,
    ...(firstConflict === undefined ? {} : {
      reason_code: String(firstConflict.reason_code ?? "handoff_mode_migration_conflict"),
      reason: "claim or lease facts cannot be preserved under the requested handoff-mode migration",
    }),
    previous_mode: previousMode,
    target_mode: targetMode,
    changed: previousMode !== targetMode,
    preserved_claims: preservedClaims,
    lease_dispositions: leaseDispositions,
    conflicts,
    target_projection: targetProjection,
    target_projection_sha256: canonicalAuthoritySha256(targetProjection),
  };
}
