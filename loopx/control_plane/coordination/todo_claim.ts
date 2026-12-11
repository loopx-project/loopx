import {authoritativeLeaseConflictDiagnostics} from "./lease_conflict_diagnostics.ts";
import {ClaimWorkspaceMismatch, prepareClaimExecution, type ClaimWorkspaceObserver} from "./claim_execution.ts";
import {LEASE_WORKSPACE_DIVERGENCE} from "../work_items/task_lease_record.ts";
import {matchesObservedLeaseWorkspace} from "../work_items/task_lease_workspace.ts";
import {retiredHandoffModeRejection, HANDOFF_MODE_RETIRED_REASON,
  EXECUTION_HANDOFF_MODES, type ExecutionHandoffMode} from "./handoff_mode_policy.ts";
import {AUTHORITY_SOURCE_CHANGED, uncheckedAuthoritySource, type AuthoritySourceCheck} from "./authority_source.ts";
import {currentLeaseAcquisitionProof} from "./lease_acquisition_proof.ts";
import {canonicalTaskLease, canonicalTaskLeaseAcquireFacts} from "./task_lease_state.ts";
import {evaluateTaskLeaseAcquireDecision, materializeTaskLeaseAcquire} from "../work_items/task_lease_acquire_decision.ts";
import type { JsonObject } from "../effect_program.ts";
import type { AuthorityStore, AuthorityStoreCommit } from "./authority_store.ts";
import {
  AuthorityStoreProtocolError,
  canonicalAuthorityObject,
  canonicalAuthoritySha256,
  requireAuthorityBoolean,
  requireAuthorityDate,
  requireAuthorityStoreId,
} from "./authority_store_codec.ts";
import {validateContinuationNote, computeContinuationTodoFacts} from "./continuation_note.ts";
import {CoordinationCommandReceipt} from "./command_receipt.ts";
import {acceptanceWorkGuard} from "../goals/acceptance_contract.ts";
import {goalObjectiveWorkGuard} from "../goals/goal_objective.ts";
import {todoExecutionDependencyRejection} from "./todo_execution_dependency.ts";
import {normalizeRegisteredTodoAgents, normalizeTodoAgent} from "./todo_agents.ts";
import {
  prepareCoordinationProjectionCommit,
  indexCoordinationProjection,
  validateCoordinationTodoReadModel,
  type CoordinationProjectionMutation,
} from "./coordination_projection.ts";
import {
  leaseInteger,
  leaseIsActive,
  normalizeIdempotencyKey,
  normalizeTtl,
} from "../work_items/task_lease_acquire.ts";

export const COORDINATION_TODO_CLAIM_RESULT_SCHEMA =
  "loopx_coordination_todo_claim_result_v0";
export const COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA =
  "loopx_coordination_todo_claim_receipt_v0";
export const COORDINATION_TODO_CLAIM_DECISION_SCHEMA =
  "loopx_coordination_todo_claim_decision_v0";

export interface CoordinationTodoClaimTransferGrant {
  readonly schema_version: "todo_transfer_grant_v0";
  readonly source_agent_id: string;
  readonly target_agent_id: string;
  readonly todo_id: string;
  readonly expected_revision: string;
  readonly continuation_note_facts: string;
}

export interface CoordinationTodoClaimInput {
  readonly goal_id: string;
  readonly todo_id: string;
  readonly claimed_by: string;
  readonly actor_agent_id: string | null;
  readonly expected_role: string | null;
  readonly registered_agents: readonly string[];
  readonly operation_id: string;
  readonly expected_provider_revision?: string;
  readonly transfer_grant?: CoordinationTodoClaimTransferGrant;
  /** Optional causal binding materialized atomically with an actual runnable claim. */
  readonly replan_obligation_id?: string;
  readonly lease_request?: CoordinationTodoClaimLeaseRequest | null;
  /** Admission constraint binding this claim to one observed active lease
   * generation, not a new business intent. The claim commits only while the
   * canonical lease is still active, owned by the claiming agent, and carries
   * exactly this key and version; anything else fails closed without touching
   * the Todo or the lease. */
  readonly required_active_lease?: {
    readonly idempotency_key: string;
    readonly expected_version: number;
  } | null;
  readonly manage_execution?: boolean;
  readonly ttl_seconds?: number;
  /** Admission constraint on every attempt and replay, not a new business intent. */
  readonly required_handoff_mode?: ExecutionHandoffMode;
  readonly dry_run: boolean;
  readonly now: Date;
}

export interface CoordinationTodoClaimLeaseRequest {
  readonly idempotency_key: string;
  readonly expected_version: number | null;
  readonly ttl_seconds: number;
}

export type CoordinationTodoClaimResult = JsonObject & {
  readonly schema_version: typeof COORDINATION_TODO_CLAIM_RESULT_SCHEMA;
};

export interface CoordinationTodoClaimAcceptedDecision extends JsonObject {
  readonly schema_version: typeof COORDINATION_TODO_CLAIM_DECISION_SCHEMA;
  readonly status: "accepted";
  readonly owner: string;
  readonly actor: string | null;
  readonly mode: "single_agent_compatibility" | "registered_peer_actor";
  readonly mutation_authority: JsonObject;
}

export interface CoordinationTodoClaimRejectedDecision extends JsonObject {
  readonly schema_version: typeof COORDINATION_TODO_CLAIM_DECISION_SCHEMA;
  readonly status: "rejected";
  readonly reason_code: string;
  readonly reason: string;
}

export type CoordinationTodoClaimDecision =
  | CoordinationTodoClaimAcceptedDecision
  | CoordinationTodoClaimRejectedDecision;

type ClaimRejection = CoordinationTodoClaimRejectedDecision | null;

function normalizeExcludedAgents(value: unknown): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new AuthorityStoreProtocolError("todo.excluded_agents must be an array");
  }
  const normalized = value.map((agent, index) =>
    normalizeTodoAgent(agent, `todo.excluded_agents[${index}]`)
  );
  if (new Set(normalized).size !== normalized.length) {
    throw new AuthorityStoreProtocolError(
      "todo.excluded_agents must contain unique public-safe agent ids",
    );
  }
  return normalized;
}

type CoordinationTodoClaimFailureKind =
  | "decision_rejection"
  | "protocol_failure";

function failure(
  code: string,
  reason: string,
  detail: JsonObject = {},
  kind: CoordinationTodoClaimFailureKind = "protocol_failure",
): CoordinationTodoClaimResult {
  return {
    ...detail,
    schema_version: COORDINATION_TODO_CLAIM_RESULT_SCHEMA,
    status: "failed",
    failure_kind: kind,
    reason_code: code,
    reason,
  };
}

function decisionFailure(
  code: string,
  reason: string,
  detail: JsonObject = {},
): CoordinationTodoClaimRejectedDecision {
  return {
    ...detail,
    schema_version: COORDINATION_TODO_CLAIM_DECISION_SCHEMA,
    status: "rejected",
    reason_code: code,
    reason,
  };
}

/** The legacy claim contract must never imply unimplemented lifetime binding. */
export function unqualifiedGoalRefClaimFailure(value: object): CoordinationTodoClaimResult | null {
  return Object.hasOwn(value, "goal_ref") ? failure("goal_ref_claim_contract_unqualified",
    "This claim contract does not bind the head and operation receipt to GoalRef; a qualified lifetime-bound claim owner is required.") : null;
}

function rejectInvalidClaimActor(
  input: CoordinationTodoClaimInput,
): ClaimRejection {
  const { registered_agents: registered, claimed_by: owner, actor_agent_id: actor } = input;
  if (!registered.includes(owner)) {
    return decisionFailure(
      "actor_not_registered",
      "claimed_by is not registered for this goal",
      { claimed_by: owner },
    );
  }
  if (actor !== null && !registered.includes(actor)) {
    return decisionFailure(
      "actor_not_registered",
      "actor_agent_id is not registered for this goal",
      { actor_agent_id: actor },
    );
  }
  if (registered.length > 1 && actor === null) {
    return decisionFailure(
      "actor_required",
      "multi-agent Todo claim requires actor_agent_id",
    );
  }
  return actor !== null && actor !== owner
    ? decisionFailure(
      "claim_actor_mismatch",
      "Todo claim requires claimed_by to match actor_agent_id",
      { actor_agent_id: actor, claimed_by: owner },
    )
    : null;
}

function rejectIneligibleTodo(
  todo: JsonObject,
  input: CoordinationTodoClaimInput,
): ClaimRejection {
  if (todo.role !== "agent") {
    return decisionFailure("todo_not_agent", "claimed_by is only valid for agent Todos");
  }
  if (input.expected_role !== null && input.expected_role !== todo.role) {
    return decisionFailure(
      "todo_role_mismatch",
      "Todo does not have the requested role",
      { requested_role: input.expected_role, todo_role: todo.role },
    );
  }
  if (todo.bound_agent != null && todo.bound_agent !== "" &&
      normalizeTodoAgent(todo.bound_agent, "todo.bound_agent") !== input.claimed_by) {
    return decisionFailure("bound_agent_mismatch", "Todo is bound to another agent");
  }
  if (todo.status !== "open") {
    return decisionFailure(
      "todo_not_open",
      "todo claim requires status=open",
      { todo_status: todo.status },
    );
  }
  if (todo.archive_state !== "active") {
    return decisionFailure("todo_archived", "Todo claim requires an active Todo");
  }
  return typeof todo.removed_continuation_policy === "string" &&
      todo.removed_continuation_policy.length > 0
    ? decisionFailure(
      "removed_continuation_policy",
      "Todo uses a removed continuation policy and must be repaired before claiming",
    )
    : null;
}

export function evaluateCoordinationTodoClaimDecision(
  todo: JsonObject,
  input: CoordinationTodoClaimInput,
  activeLeaseOwner?: string | null,
  expiredLeaseOwner?: string | null,
): CoordinationTodoClaimDecision {
  const registered = input.registered_agents;
  const owner = input.claimed_by;
  const actor = input.actor_agent_id;
  const rejection = rejectInvalidClaimActor(input) ?? rejectIneligibleTodo(todo, input);
  if (rejection !== null) return rejection;
  const excluded = normalizeExcludedAgents(todo.excluded_agents);
  if (excluded.includes(owner)) {
    return decisionFailure(
      "actor_excluded",
      "claiming agent is excluded from this Todo",
      { actor_agent_id: owner },
    );
  }
  const existing = typeof todo.claimed_by === "string" && todo.claimed_by.length > 0
    ? normalizeTodoAgent(todo.claimed_by, "todo.claimed_by")
    : null;
  // A managed hard-lease claim can replace the matching expired holder.
  // This fact is derived from canonical state, never a caller bypass flag.
  // Other cross-agent transfer requires an explicit handoff transfer grant.
  // The grant binds source owner, target owner, todo id, revision, and
  // current continuation-note facts; it can only be produced by the handoff
  // flow. Without expiry or a valid grant, foreign-owner claims are rejected.
  // The final claim authority reuses the shared validateContinuationNote so
  // the prepared-note invariant is enforced in one place: an arbitrary JSON
  // note with matching hash is rejected because it lacks the typed marker,
  // bounded fields, and current todo_facts.
  if (existing !== null && existing !== owner) {
    const grant = input.transfer_grant;
    let grantValid = false;
    if (grant != null) {
      // Validate the continuation note using the shared predicate. This
      // enforces the typed loopx-explicit-continuation invariant: marker,
      // bounded fields, source session, and current todo_facts. An invalid
      // note yields empty noteFacts, which cannot match a real grant.
      const noteValidation = validateContinuationNote(todo.note, computeContinuationTodoFacts(todo));
      grantValid = noteValidation.valid
        && grant.schema_version === "todo_transfer_grant_v0"
        && grant.source_agent_id === existing
        && grant.target_agent_id === owner
        && grant.todo_id === todo.todo_id
        && grant.expected_revision === input.expected_provider_revision
        && grant.continuation_note_facts === noteValidation.noteFacts
        && registered.includes(existing)
        && registered.includes(owner);
    }
    const leasedByOther = activeLeaseOwner !== undefined && activeLeaseOwner !== null && activeLeaseOwner === existing;
    if (leasedByOther || !(grantValid || expiredLeaseOwner === existing)) {
      return decisionFailure(
        "claim_owner_mismatch",
        "Todo is already claimed by another agent",
        { claim_owner: existing },
      );
    }
  }
  const mode = registered.length <= 1 ? "single_agent_compatibility" : "registered_peer_actor";
  return {
    schema_version: COORDINATION_TODO_CLAIM_DECISION_SCHEMA,
    status: "accepted",
    owner,
    actor,
    mode,
    mutation_authority: {
      schema_version: "todo_mutation_authority_v0",
      command: "claim",
      mode,
      actor_agent_id: actor,
      todo_id: todo.todo_id,
      registered_agent_count: registered.length,
      ...(mode === "registered_peer_actor" ? { claim_owner: existing } : {}),
    },
  };
}

function normalizeLeaseRequest(value: unknown): CoordinationTodoClaimLeaseRequest | null {
  if (value === undefined || value === null) return null;
  const request = canonicalAuthorityObject(value, "lease_request");
  const expectedVersion = request.expected_version;
  if (expectedVersion !== null && expectedVersion !== undefined &&
      (!Number.isSafeInteger(expectedVersion) || Number(expectedVersion) < 0)) {
    throw new AuthorityStoreProtocolError(
      "lease_request.expected_version must be a non-negative safe integer or null",
    );
  }
  return {
    idempotency_key: normalizeIdempotencyKey(request.idempotency_key),
    expected_version: expectedVersion === undefined ? null : expectedVersion as number | null,
    ttl_seconds: normalizeTtl(request.ttl_seconds),
  };
}

function normalizeRequiredActiveLease(value: unknown):
    { idempotency_key: string; expected_version: number } | null {
  if (value === undefined || value === null) return null;
  const binding = canonicalAuthorityObject(value, "required_active_lease");
  const expectedVersion = binding.expected_version;
  if (!Number.isSafeInteger(expectedVersion) || Number(expectedVersion) < 0) {
    throw new AuthorityStoreProtocolError(
      "required_active_lease.expected_version must be a non-negative safe integer",
    );
  }
  return {
    idempotency_key: normalizeIdempotencyKey(binding.idempotency_key),
    expected_version: expectedVersion as number,
  };
}

function activeLeaseForOwner(
  lease: JsonObject | undefined,
  owner: string,
  now: Date,
): boolean {
  if (lease === undefined || lease.status !== "active" ||
      typeof lease.owner !== "string" || typeof lease.expires_at !== "string") return false;
  let leaseOwner: string;
  try {
    leaseOwner = normalizeTodoAgent(lease.owner, "lease.owner");
  } catch {
    return false;
  }
  if (leaseOwner !== owner) return false;
  const expiresAt = new Date(lease.expires_at);
  return !Number.isNaN(expiresAt.valueOf()) && expiresAt.valueOf() > now.valueOf();
}

/**
 * Claim one Todo against the canonical provider head.
 *
 * The transaction is store-neutral: file, NoKV, and PostgreSQL adapters share
 * the same semantic decision, complete-record replacement, CAS, and receipt.
 * No caller-supplied projection is accepted.
 */
export async function executeCoordinationTodoClaim(
  store: AuthorityStore,
  rawInput: CoordinationTodoClaimInput,
  authoritySourcesCurrent: AuthoritySourceCheck = uncheckedAuthoritySource,
  observeWorkspace?: ClaimWorkspaceObserver,
): Promise<CoordinationTodoClaimResult> {
  // Retry only a conclusive provider CAS rejection. Each attempt rereads the
  // original receipt and the complete head, then rechecks source authorization,
  // claim ownership, acceptance and lease/write-scope exclusion. Pinned revisions
  // (including handoff grants) must return to their caller for a fresh observation.
  for (let attempt = 0; ; attempt++) {
    const result = await executeClaimAttempt(store, rawInput, authoritySourcesCurrent, observeWorkspace);
    if (attempt >= 2 || rawInput.expected_provider_revision !== undefined ||
        rawInput.transfer_grant !== undefined || result.status !== "conflict" ||
        result.conflict_kind !== "provider_revision_mismatch") return result;
  }
}

async function executeClaimAttempt(
  store: AuthorityStore,
  rawInput: CoordinationTodoClaimInput,
  authoritySourcesCurrent: AuthoritySourceCheck,
  observeWorkspace?: ClaimWorkspaceObserver,
): Promise<CoordinationTodoClaimResult> {
  let input: CoordinationTodoClaimInput;
  try {
    const scopeFailure = unqualifiedGoalRefClaimFailure(rawInput);
    if (scopeFailure !== null) return scopeFailure;
    input = {
      ...rawInput,
      goal_id: requireAuthorityStoreId(rawInput.goal_id, "goal id"),
      todo_id: requireAuthorityStoreId(rawInput.todo_id, "todo id"),
      operation_id: requireAuthorityStoreId(rawInput.operation_id, "operation id"),
      claimed_by: normalizeTodoAgent(rawInput.claimed_by, "claimed_by"),
      actor_agent_id: rawInput.actor_agent_id === null
        ? null : normalizeTodoAgent(rawInput.actor_agent_id, "actor_agent_id"),
      registered_agents: normalizeRegisteredTodoAgents(rawInput.registered_agents),
      lease_request: normalizeLeaseRequest(rawInput.lease_request),
      required_active_lease: normalizeRequiredActiveLease(rawInput.required_active_lease),
      ttl_seconds: rawInput.ttl_seconds === undefined || rawInput.ttl_seconds === null
        ? undefined : normalizeTtl(rawInput.ttl_seconds),
    };
    if (input.manage_execution !== undefined) requireAuthorityBoolean(input.manage_execution, "manage_execution");
    if (input.required_handoff_mode !== undefined && !EXECUTION_HANDOFF_MODES.includes(input.required_handoff_mode)) {
      throw new AuthorityStoreProtocolError("required_handoff_mode must be a current execution mode");
    }
    if (input.manage_execution && (input.lease_request != null || input.actor_agent_id !== input.claimed_by)) {
      throw new AuthorityStoreProtocolError("Managed execution requires the claiming actor and no explicit lease request");
    }
    if (input.required_active_lease != null &&
        (input.lease_request != null || input.manage_execution === true ||
         input.actor_agent_id !== input.claimed_by)) {
      throw new AuthorityStoreProtocolError(
        "A bound recovery claim requires the claiming actor, no explicit lease request, and no managed execution",
      );
    }
    if (input.ttl_seconds !== undefined && !input.manage_execution) {
      throw new AuthorityStoreProtocolError("Managed execution TTL requires manage_execution and no explicit lease request");
    }
    requireAuthorityBoolean(input.dry_run, "dry_run");
    requireAuthorityDate(input.now, "now");
  } catch (error) {
    return failure(
      "invalid_coordination_todo_claim",
      error instanceof Error ? error.message : "invalid Todo claim",
    );
  }
  if (input.replan_obligation_id !== undefined &&
      (typeof input.replan_obligation_id !== "string" || !/^replan-[a-f0-9]{16}$/.test(input.replan_obligation_id) ||
       input.actor_agent_id !== input.claimed_by)) {
    return failure("invalid_replan_successor_claim", "A replan successor claim requires an exact obligation and the claiming Agent");
  }
  const leaseRequest = input.lease_request ?? null;

  // Intent identity excludes observation time and current authorization facts.
  // A receipt proves historical acceptance, never a renewed/current lease.
  const requestIdentity = {
    goal_id: input.goal_id,
    todo_id: input.todo_id,
    claimed_by: input.claimed_by,
    actor_agent_id: input.actor_agent_id,
    expected_role: input.expected_role,
    ...(input.expected_provider_revision === undefined ? {} :
      {expected_provider_revision: input.expected_provider_revision}),
    ...(input.transfer_grant === undefined ? {} : {transfer_grant: input.transfer_grant}),
    dry_run: input.dry_run,
    ...(leaseRequest === null ? {} : {lease_request: leaseRequest}),
    ...(input.manage_execution ? {manage_execution: true} : {}),
    ...(input.ttl_seconds === undefined ? {} : {ttl_seconds: input.ttl_seconds}),
    ...(input.replan_obligation_id === undefined ? {} : {replan_obligation_id: input.replan_obligation_id}),
  };
  const requestSha = canonicalAuthoritySha256(requestIdentity);
  const receipt = new CoordinationCommandReceipt({result_schema: COORDINATION_TODO_CLAIM_RESULT_SCHEMA,
    identity: {schema_version: COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA,
      operation_id: input.operation_id, goal_id: input.goal_id, request_sha256: requestSha},
    failure: (code, reason) => failure(code === "invalid_coordination_command_receipt"
      ? "invalid_coordination_todo_claim_receipt" : code, reason),
    decode(original) {
      const result = canonicalAuthorityObject(original.result, "original claim result");
      if (result.todo_id !== input.todo_id || result.claimed_by !== input.claimed_by ||
          (result.changed !== undefined && typeof result.changed !== "boolean") ||
          (result.changed !== false && typeof result.updated_at !== "string") ||
          typeof result.handoff_mode !== "string" ||
          (input.required_handoff_mode !== undefined && result.handoff_mode !== input.required_handoff_mode) ||
          result.mutation_authority === null || typeof result.mutation_authority !== "object") {
        throw new AuthorityStoreProtocolError("original claim result is invalid");
      }
      if (input.manage_execution && (result.execution_managed !== true || result.claim_operation_id !== input.operation_id)) {
        throw new AuthorityStoreProtocolError("managed claim receipt lost its execution reference");
      }
      if (input.replan_obligation_id !== undefined && result.replan_obligation_id !== input.replan_obligation_id) {
        throw new AuthorityStoreProtocolError("claim replan binding differs from its original receipt");
      }
      if (leaseRequest !== null || result.execution_managed === true && result.handoff_mode === "hard_lease") {
        const lease = canonicalAuthorityObject(result.lease, "original claim lease");
        if (lease.todo_id !== input.todo_id || lease.owner !== input.claimed_by ||
            leaseRequest !== null && lease.idempotency_key !== leaseRequest.idempotency_key) {
          throw new AuthorityStoreProtocolError("original claim lease identity is invalid");
        }
      }
      // Pre-change claim receipts may omit changed; those encoded a real mutation.
      return {fields: {...result, original_receipt: original}, changed: result.changed !== false};
  }});
  const currentProof = async (result: CoordinationTodoClaimResult): Promise<CoordinationTodoClaimResult> => {
    if (!await authoritySourcesCurrent()) return failure(AUTHORITY_SOURCE_CHANGED.code, AUTHORITY_SOURCE_CHANGED.reason,
      {original_receipt: result.original_receipt}, "decision_rejection");
    if (leaseRequest !== null || result.execution_managed === true && result.handoff_mode === "hard_lease") {
      try {
        const key = leaseRequest?.idempotency_key ?? String(canonicalAuthorityObject(result.lease, "managed claim lease").idempotency_key);
        result = await currentLeaseAcquisitionProof(store, {...input, owner: input.claimed_by,
          idempotency_key: key, required_handoff_mode: "hard_lease"}, result,
          (code, reason, detail = {}) => failure(code, reason, detail, "decision_rejection"));
        if (result.execution_managed === true && (result.status === "replayed" || result.status === "recovered")) {
          const current = canonicalAuthorityObject(result.lease, "current task lease");
          if (!await matchesObservedLeaseWorkspace(current.write_workspace, observeWorkspace)) {
            return failure(LEASE_WORKSPACE_DIVERGENCE.code, LEASE_WORKSPACE_DIVERGENCE.reason,
              {todo_id: input.todo_id, original_receipt: result.original_receipt}, "decision_rejection");
          }
        }
      } catch (error) {
        return failure("invalid_coordination_task_lease", error instanceof Error ? error.message : "invalid canonical task lease",
          {original_receipt: result.original_receipt});
      }
    } else if (["replayed", "recovered"].includes(String(result.status))) {
      // A plain historical claim has no lease proof to grant, but an enabled
      // acceptance contract still governs adoption of that work.
      const current = await store.loadAuthority();
      if (current.status === "loaded") {
        const guard = acceptanceWorkGuard(current.head, input.goal_id, input.todo_id);
        if (guard !== null && !guard.allowed) return failure(String(guard.reason_code),
          `${String(guard.reason)} Inspect Goal acceptance and ask the owner to configure or rebind this Todo.`,
          {goal_acceptance_guard: guard}, "decision_rejection");
      }
    }
    if (!await authoritySourcesCurrent()) return failure(AUTHORITY_SOURCE_CHANGED.code, AUTHORITY_SOURCE_CHANGED.reason,
      {original_receipt: result.original_receipt}, "decision_rejection");
    return result;
  };
  const recoverProof = async (result: CoordinationTodoClaimResult): Promise<CoordinationTodoClaimResult> => {
    if (input.manage_execution && result.reason_code === "coordination_operation_identity_mismatch") {
      const legacyIntent = {...requestIdentity};
      if (input.expected_provider_revision !== undefined) {
        // An earlier managed claim had no reviewed revision. Decode its exact
        // historical intent without submitting a new claim without a revision.
        delete legacyIntent.expected_provider_revision;
        const historical = new CoordinationCommandReceipt({...receipt.contract,
          identity: {...receipt.contract.identity, request_sha256: canonicalAuthoritySha256(legacyIntent)}});
        return currentProof(await historical.read(store) ?? result);
      }
      const original = await store.readReceipt(input.operation_id);
      delete legacyIntent.manage_execution;
      if (original.status === "found" && original.receipts.length === 1 &&
          original.receipts[0]?.schema_version === COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA &&
          original.receipts[0]?.goal_id === input.goal_id &&
          original.receipts[0]?.request_sha256 === canonicalAuthoritySha256(legacyIntent)) {
        // Preserve pre-upgrade assignment recovery. It remains historical, not
        // a new managed execution; fresh work needs a new ordinary claim.
        return executeClaimAttempt(store, {...input, manage_execution: false}, authoritySourcesCurrent);
      }
    }
    return currentProof(result);
  };
  const existing = await receipt.read(store);
  if (existing !== null) return recoverProof(existing);
  if (!await authoritySourcesCurrent()) return failure(AUTHORITY_SOURCE_CHANGED.code, AUTHORITY_SOURCE_CHANGED.reason, {}, "decision_rejection");
  const observation = await receipt.observe(store);
  if (observation.kind === "receipt") return recoverProof(observation.result);
  const head = observation.authority;
  if (head.status !== "loaded") {
    return {
      schema_version: COORDINATION_TODO_CLAIM_RESULT_SCHEMA,
      ...head,
    } as CoordinationTodoClaimResult;
  }

  if (input.expected_provider_revision !== undefined &&
      input.expected_provider_revision !== head.provider_revision) {
    let todo: JsonObject | undefined;
    let lease: JsonObject | undefined;
    try {
      const idx = indexCoordinationProjection(head.head, input.goal_id);
      todo = idx.todos.get(input.todo_id);
      lease = idx.leases.get(input.todo_id);
    } catch {
      // Malformed projections still report revision mismatch cleanly.
    }
    return failure(
      "provider_revision_mismatch",
      `Current revision changed (expected ${input.expected_provider_revision}, current ${head.provider_revision}); inspect again before continuing`,
      authoritativeLeaseConflictDiagnostics({
        command: "todo_claim",
        goal_id: input.goal_id,
        todo_id: input.todo_id,
        reason_code: "provider_revision_mismatch",
        todo,
        lease,
        provider_revision: head.provider_revision,
        now: input.now,
        actor_agent_id: input.actor_agent_id,
        claimed_by: input.claimed_by,
        lease_idempotency_key: leaseRequest?.idempotency_key ?? null,
      }),
    );
  }

  let projection: ReturnType<typeof indexCoordinationProjection>;
  try {
    projection = indexCoordinationProjection(head.head, input.goal_id);
    validateCoordinationTodoReadModel(head.head, input.goal_id);
  } catch (error) {
    return failure(
      "invalid_coordination_projection",
      error instanceof Error ? error.message : "invalid coordination projection",
    );
  }
  // Only pre-commit decisions can retire this attempt. A failed replay or
  // provider read may concern a claim that was already committed.
  const rejectClaim = (code: string, reason: string, detail: JsonObject = {}, decisionCode = code) => {
    const targetTodo = projection.todos.get(input.todo_id);
    const targetLease = projection.leases.get(input.todo_id);
    const diagnostics = authoritativeLeaseConflictDiagnostics({
      command: "todo_claim",
      goal_id: input.goal_id,
      todo_id: input.todo_id,
      reason_code: code,
      todo: targetTodo,
      lease: targetLease,
      provider_revision: head.provider_revision,
      now: input.now,
      actor_agent_id: input.actor_agent_id,
      claimed_by: input.claimed_by,
      lease_idempotency_key: leaseRequest?.idempotency_key ?? null,
    });
    const claim = input.manage_execution && !input.dry_run ? {
      claim_decision: decisionFailure(decisionCode, reason, {goal_id: input.goal_id,
        todo_id: input.todo_id, actor_agent_id: input.actor_agent_id, claim_operation_id: input.operation_id,
        ...(typeof detail.claim_owner === "string" ? {claim_owner: detail.claim_owner} : {}),
        ...(detail.own_conflicting_lease ? {own_conflicting_lease: detail.own_conflicting_lease} : {})}),
    } : {};
    return failure(code, reason, {...diagnostics, ...detail, ...claim}, "decision_rejection");
  };
  const todo = projection.todos.get(input.todo_id);
  if (todo === undefined) {
    return rejectClaim("todo_not_found", "Todo is missing from the canonical provider head", {todo_id: input.todo_id});
  }

  if (input.replan_obligation_id !== undefined &&
      (todo.role !== "agent" || todo.status !== "open" || todo.task_class !== "advancement_task" ||
       typeof todo.action_kind !== "string" || !todo.action_kind.trim() ||
       !(typeof todo.target_key === "string" && todo.target_key.trim()) ||
       (todo.replan_obligation_id !== undefined && todo.replan_obligation_id !== input.replan_obligation_id))) {
    return failure("invalid_replan_successor_claim", "A successor must be open advancement work with a concrete action/target and unchanged causal identity");
  }
  const activeLeaseOwner = projection.leases.get(input.todo_id);
  let authority: ReturnType<typeof evaluateCoordinationTodoClaimDecision>;
  try {
    const activeLeaseActive = activeLeaseOwner !== undefined && leaseIsActive(activeLeaseOwner, input.now);
    const activeLeaseHolder = activeLeaseActive && activeLeaseOwner !== undefined && typeof activeLeaseOwner.owner === "string"
      ? normalizeTodoAgent(activeLeaseOwner.owner, "lease.owner")
      : null;
    let expiredLeaseHolder: string | null = null;
    if (head.head.handoff_mode === "hard_lease" && input.manage_execution === true && activeLeaseOwner) {
      const retained = canonicalTaskLease(activeLeaseOwner, input.goal_id, input.todo_id);
      if (retained.status === "active" && !leaseIsActive(retained, input.now)) {
        expiredLeaseHolder = normalizeTodoAgent(retained.owner, "lease.owner");
      }
    }
    authority = evaluateCoordinationTodoClaimDecision(todo, input, activeLeaseHolder, expiredLeaseHolder);
  } catch (error) {
    return failure(
      "invalid_coordination_todo_claim",
      error instanceof Error ? error.message : "invalid Todo claim",
    );
  }
  if (authority.status === "rejected") {
    return rejectClaim(authority.reason_code, authority.reason, authority);
  }

  // A bound recovery claim commits only while the canonical lease is still the
  // exact active generation the recovery packet observed. Anything else —
  // expired, released, taken over, or advanced — fails closed here: the
  // execution-loss closeout this recovery names requires that generation to
  // stay put, and silently allocating a new lease would break its proof. The
  // caller must re-read the original Turn recovery packet instead.
  const requiredLease = input.required_active_lease ?? null;
  if (requiredLease !== null) {
    const observedLease = projection.leases.get(input.todo_id);
    const boundLease = observedLease !== undefined
      && activeLeaseForOwner(observedLease, input.claimed_by, input.now)
      && observedLease.idempotency_key === requiredLease.idempotency_key
      && observedLease.version === requiredLease.expected_version;
    if (!boundLease) return rejectClaim("required_active_lease_mismatch",
      "The observed active task lease generation changed or expired, so this bound claim did not run; keep the Todo and lease state and re-run the guard for the original Turn to read a fresh recovery packet.",
      {todo_id: input.todo_id,
       required_lease_idempotency_key: requiredLease.idempotency_key,
       required_lease_expected_version: requiredLease.expected_version,
       ...(observedLease === undefined ? {} : {
         observed_lease_status: typeof observedLease.status === "string" ? observedLease.status : null,
         observed_lease_owner: typeof observedLease.owner === "string" ? observedLease.owner : null,
         observed_lease_version: typeof observedLease.version === "number" ? observedLease.version : null})});
  }

  const handoffMode = typeof head.head.handoff_mode === "string"
    ? head.head.handoff_mode
    : "legacy";
  if (!["legacy", "soft_claim", "hard_lease"].includes(handoffMode)) {
    return failure("invalid_handoff_mode", "canonical projection has an invalid handoff mode");
  }
  const retired = retiredHandoffModeRejection(handoffMode);
  if (retired !== null) return rejectClaim(retired, HANDOFF_MODE_RETIRED_REASON,
    {todo_id: input.todo_id, handoff_mode: handoffMode});
  if (input.required_handoff_mode !== undefined && handoffMode !== input.required_handoff_mode) {
    return failure("claim_handoff_mode_mismatch", "Current handoff mode does not satisfy the claim's admission constraint",
      {todo_id: input.todo_id, handoff_mode: handoffMode, required_handoff_mode: input.required_handoff_mode}, "decision_rejection");
  }
  if (leaseRequest !== null && handoffMode !== "hard_lease") {
    return failure(
      "claim_lease_requires_hard_lease",
      "atomic Todo claim and lease acquire requires handoff_mode=hard_lease",
      { todo_id: input.todo_id, handoff_mode: handoffMode },
      "decision_rejection",
    );
  }

  let lease: JsonObject | null = null;
  let leaseChanged = false;
  let leaseIdempotent = false;
  let overlapAdvisories: JsonObject[] = [];
  try {
    const currentLease = projection.leases.get(input.todo_id);
    if (handoffMode === "hard_lease" && input.manage_execution === true) {
      const prepared = await prepareClaimExecution(head.head, input, observeWorkspace);
      if ("conflict" in prepared) return rejectClaim("invalid_coordination_task_lease",
        `Task claim execution rejected: ${prepared.conflict}`,
        {todo_id: input.todo_id, ...(prepared.holder ? {claim_owner: prepared.holder} : {}),
          ...(prepared.ownConflictingLease ? {own_conflicting_lease: prepared.ownConflictingLease} : {})}, prepared.conflict);
      lease = prepared.lease;
      leaseChanged = prepared.changed;
      leaseIdempotent = !leaseChanged;
      overlapAdvisories = prepared.overlapAdvisories ?? [];
    } else if (handoffMode === "hard_lease" && leaseRequest !== null) {
      const writeScopes: string[] = [];
      const facts = canonicalTaskLeaseAcquireFacts(projection, input.goal_id, input.todo_id, input.registered_agents, input.now);
      const decision = evaluateTaskLeaseAcquireDecision({handoff_mode: handoffMode,
        registered_agents: [...input.registered_agents], ...facts,
        command: {owner: authority.owner, idempotency_key: leaseRequest.idempotency_key,
          ttl_seconds: leaseRequest.ttl_seconds, write_scopes: writeScopes,
          expected_version: leaseRequest.expected_version}});
      if (decision.outcome === "no_change") {
        if (currentLease === undefined) {
          throw new AuthorityStoreProtocolError(
            "lease acquire replay is missing its canonical lease",
          );
        }
        lease = currentLease;
        leaseIdempotent = true;
      } else if (decision.outcome === "apply") {
        if (decision.next_lease === null) {
          throw new AuthorityStoreProtocolError("lease acquire apply is missing next_lease");
        }
        lease = materializeTaskLeaseAcquire(input, {owner: authority.owner,
          idempotency_key: leaseRequest.idempotency_key, ttl_seconds: leaseRequest.ttl_seconds,
          write_scopes: writeScopes, expected_version: leaseRequest.expected_version}, decision, input.now);
        leaseChanged = true;
      } else {
        return failure(
          decision.code,
          `canonical task lease acquire rejected the Todo claim: ${decision.code}`,
          {
            ...authoritativeLeaseConflictDiagnostics({
              command: "todo_claim",
              goal_id: input.goal_id,
              todo_id: input.todo_id,
              reason_code: decision.code,
              todo,
              lease: currentLease,
              provider_revision: head.provider_revision,
              now: input.now,
              actor_agent_id: input.actor_agent_id,
              claimed_by: authority.owner,
              lease_idempotency_key: leaseRequest.idempotency_key,
            }),
            actor_agent_id: authority.owner,
            lease_decision: decision,
          },
          "decision_rejection",
        );
      }
    } else if (handoffMode === "hard_lease" &&
        !activeLeaseForOwner(currentLease, authority.owner, input.now)) {
      const existingVersion = currentLease !== undefined
        ? (leaseInteger(currentLease, "version") ?? 0)
        : null;
      const expectedVersionGuidance = existingVersion !== null
        ? `; specify --task-lease-expected-version ${existingVersion} to match the existing canonical lease version`
        : "; provide --task-lease-expected-version if a canonical lease already exists";
      return failure(
        "handoff_mode_requires_lease",
        `hard_lease Todo claim requires an active canonical lease held by the claiming agent; ` +
          `retry with \`loopx todo claim --task-lease-idempotency-key <key>\`${expectedVersionGuidance}`,
        {
          ...authoritativeLeaseConflictDiagnostics({
            command: "todo_claim",
            goal_id: input.goal_id,
            todo_id: input.todo_id,
            reason_code: "handoff_mode_requires_lease",
            todo,
            lease: currentLease,
            provider_revision: head.provider_revision,
            now: input.now,
            actor_agent_id: input.actor_agent_id,
            claimed_by: authority.owner,
          }),
          actor_agent_id: authority.owner,
          handoff_mode: handoffMode,
          recovery: {
            command: "loopx todo claim",
            requires_flags: ["--task-lease-idempotency-key"],
            optional_flags: ["--task-lease-expected-version"],
            expected_version: existingVersion,
            expected_version_required: existingVersion !== null,
          },
        },
        "decision_rejection",
      );
    }
  } catch (error) {
    if (error instanceof ClaimWorkspaceMismatch) return failure(LEASE_WORKSPACE_DIVERGENCE.code, error.message,
      {todo_id: input.todo_id}, "decision_rejection");
    return failure(
      "invalid_coordination_task_lease",
      error instanceof Error ? error.message : "invalid canonical task lease",
      {todo_id: input.todo_id},
    );
  }

  const objective = goalObjectiveWorkGuard(head.head, authority.owner);
  if (objective !== null) return rejectClaim(String(objective.reason_code), String(objective.reason),
    {goal_objective_guard: objective});
  const acceptance = acceptanceWorkGuard(head.head, input.goal_id, input.todo_id);
  if (acceptance !== null && !acceptance.allowed) {
    return rejectClaim(String(acceptance.reason_code), `${String(acceptance.reason)} Inspect Goal acceptance and ask the owner to configure or rebind this Todo.`,
      {goal_acceptance_guard: acceptance});
  }
  if (leaseRequest !== null || input.manage_execution) {
    const dependency = todoExecutionDependencyRejection(projection.todos, input.todo_id, input.now);
    if (dependency !== null) return rejectClaim(dependency.code, dependency.reason,
      {resume_condition: dependency.condition});
  }

  const mutationAuthority = canonicalAuthorityObject(
    authority.mutation_authority,
    "Todo claim mutation authority",
  );
  const updatedAt = input.now.toISOString().replace(/\.\d{3}Z$/u, "Z");
  const todoChanged = todo.claimed_by !== authority.owner ||
    (input.replan_obligation_id !== undefined && todo.replan_obligation_id !== input.replan_obligation_id);
  const changed = todoChanged || leaseChanged;
  const result = {
    todo_id: input.todo_id,
    claimed_by: authority.owner,
    ...(input.replan_obligation_id === undefined ? {} : {replan_obligation_id: input.replan_obligation_id}),
    changed,
    handoff_mode: handoffMode,
    ...(changed ? {updated_at: updatedAt} : {}),
    mutation_authority: mutationAuthority,
    ...(overlapAdvisories.length ? {integration_overlap_advisories: overlapAdvisories} : {}),
    ...(input.manage_execution ? {execution_managed: true, claim_operation_id: input.operation_id} : {}),
    ...(leaseRequest === null && !(input.manage_execution && handoffMode === "hard_lease") ? {} : {
      todo_changed: todoChanged,
      lease_changed: leaseChanged,
      lease_idempotent: leaseIdempotent,
      lease,
    }),
  };

  if (!await authoritySourcesCurrent()) return failure(AUTHORITY_SOURCE_CHANGED.code, AUTHORITY_SOURCE_CHANGED.reason, {}, "decision_rejection");
  if (input.dry_run) {
    return {
      ...result,
      schema_version: COORDINATION_TODO_CLAIM_RESULT_SCHEMA,
      status: changed ? "planned" : "no_change",
      dry_run: true,
      provider_revision: head.provider_revision,
      cursor: head.cursor,
    };
  }

  // A successful no-op still consumes its operation identity. Commit only its
  // receipt under the observed head's CAS; never fabricate a Todo mutation.
  const mutations: CoordinationProjectionMutation[] = [
    ...(leaseChanged && lease !== null
      ? [{kind: "lease_upsert" as const, lease}]
      : []),
    ...(todoChanged
      ? [{ kind: "todo_upsert" as const, todo: {...todo,
        claimed_by: authority.owner, updated_at: updatedAt,
        ...(input.replan_obligation_id === undefined ? {} : {replan_obligation_id: input.replan_obligation_id})} }]
      : []),
  ];
  const commit: AuthorityStoreCommit = mutations.length > 0 ? prepareCoordinationProjectionCommit({
    goal_id: input.goal_id,
    operation_id: input.operation_id,
    expected_provider_revision: head.provider_revision,
    projection: head.head,
    mutations,
  }) : {
    operation_id: input.operation_id,
    expected_provider_revision: head.provider_revision,
    next_projection: head.head,
    events: [],
    receipts: [],
  };
  // Reuse the validated reduction and event, but persist claim intent/result:
  // a full replacement's digest depends on state and cannot identify a retry.
  commit.receipts = [{
    schema_version: COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA,
    operation_id: input.operation_id,
    goal_id: input.goal_id,
    request_sha256: requestSha,
    result,
  }];
  return currentProof(await receipt.commit(store, commit));
}
