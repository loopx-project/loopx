/** Current nonterminal mutation proof. Admission stays in the lifecycle owner;
 * this boundary never acquires, renews, releases or transfers a lease. */
import {retiredHandoffModeRejection} from "./handoff_mode_policy.ts";
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";
import {indexCoordinationProjection} from "./coordination_projection.ts";
import {canonicalTaskLease, canonicalTaskLeaseAcquireFacts} from "./task_lease_state.ts";
import {coordinationTodoWriteScopes} from "./todo_write_scopes.ts";
import {decideTaskLeaseAcquire} from "../work_items/task_lease_acquire_decision.ts";
import {leaseOwnerRejection, leaseExecutionTargetRejection} from "../work_items/task_lease_eligibility.ts";
import type {CoordinationTodoUpdateInput} from "./todo_update_intent.ts";
import {deferredReopenRejection, isDeferredReopen, isOwnerDeferral} from "./todo_deferred_lifecycle.ts";
import {blockedLifecycleRejection, isBlockedLifecycleTransition} from "./todo_blocked_lifecycle.ts";
import {TODO_WORK_REQUIREMENT_FIELDS} from "../todos/work_requirements.ts";
import {isOwnerWorkRequirementsRevision} from "./todo_work_requirements_lifecycle.ts";
import {acceptanceWorkGuard} from "../goals/acceptance_contract.ts";
import {leaseEpoch} from "../work_items/task_lease_acquire.ts";
import {leaseRepositoryRejection} from "../work_items/task_lease_repository.ts";
import {evaluateCoordinationTerminalFence, COORDINATION_TERMINAL_FENCE_REQUEST_SCHEMA} from "./todo_lifecycle_decision.ts";
import {evaluateCoordinationTodoClaimDecision} from "./todo_claim.ts";
import {reviewedTodoUpdateClaimRetry} from "./claim_execution_recovery.ts";
import {todoExecutionDependencyRejection} from "./todo_execution_dependency.ts";

export interface TaskLeaseProof {
  idempotency_key: string;
  expected_version: number;
}

/** A reminder's bound actor owns copy edits, not an agent execution claim.
 * This classifies normalized intent only; shared actor admission and the
 * current lease/provider fences still decide whether an edit may commit. */
export function isBoundUserActionMetadataUpdate(todo: JsonObject, input: CoordinationTodoUpdateInput): boolean {
  return todo.role === "user" && todo.task_class === "user_action" &&
    todo.status === "open" && todo.claimed_by == null &&
    input.actor_agent_id !== null && todo.bound_agent === input.actor_agent_id &&
    input.registered_agents.includes(input.actor_agent_id) &&
    input.completion === undefined && input.completion_validation_revision === undefined &&
    input.monitor_observation === undefined &&
    Object.keys(input.planning_intent ?? {}).every(field => field === "evidence" || field === "supervise_recommendation");
}

/** Released history survives policy migration but is not a soft-claim execution
 * grant. Only current-owner copy edits qualify; planning and terminal mutations
 * keep their existing fences. Actor/exclusion/binding admission runs separately. */
export function isSoftClaimReleasedCopyUpdate(todo: JsonObject, lease: JsonObject | undefined,
  input: CoordinationTodoUpdateInput): boolean {
  if (lease?.status !== "released" || todo.role !== "agent" || todo.status !== "open" ||
      input.actor_agent_id === null || todo.claimed_by !== input.actor_agent_id ||
      lease.owner !== input.actor_agent_id || input.completion !== undefined ||
      input.completion_validation_revision !== undefined || input.monitor_observation !== undefined ||
      Object.keys(input.planning_intent ?? {}).length !== 0) return false;
  canonicalTaskLease(lease, input.goal_id, input.todo_id);
  return leaseRepositoryRejection(todo, lease) === null;
}

/** Current-owner planning copy is administrative state, not task execution.
 * Keep this bounded: work requirements, ownership, dependencies, validators,
 * Monitor observations and terminal effects retain their separate fences. */
export function isOwnerAdministrativeCopyUpdate(todo: JsonObject, input: CoordinationTodoUpdateInput): boolean {
  return todo.role === "agent" && ["open", "blocked", "deferred"].includes(String(todo.status)) &&
    input.actor_agent_id !== null && (todo.claimed_by == null || todo.claimed_by === input.actor_agent_id) &&
    input.completion === undefined && input.completion_validation_revision === undefined &&
    input.monitor_observation === undefined &&
    Object.keys(input.patch).every(field => field === "text" || field === "note") &&
    input.clear_fields.every(field => field === "note") &&
    Object.entries(input.planning_intent ?? {}).every(([field, value]) =>
      ["evidence", "reason", "priority", "clear_priority"].includes(field) ||
      (field === "status" && value === todo.status));
}

export function decodeTaskLeaseProof(value: unknown): TaskLeaseProof | null {
  if (value == null) return null;
  const proof = requireJsonObject(value, "lease_proof");
  if (Object.keys(proof).some(key => key !== "idempotency_key" && key !== "expected_version")) {
    throw new EffectRuntimeRequestError("lease_proof accepts only idempotency_key and expected_version");
  }
  if (typeof proof.idempotency_key !== "string" || !proof.idempotency_key.trim() ||
      proof.idempotency_key !== proof.idempotency_key.trim() ||
      typeof proof.expected_version !== "number" || !Number.isSafeInteger(proof.expected_version) || proof.expected_version < 1) {
    throw new EffectRuntimeRequestError("lease_proof requires an unpadded execution key and positive safe-integer version");
  }
  return {idempotency_key: proof.idempotency_key, expected_version: proof.expected_version};
}

export function evaluateCanonicalTaskLeaseProof(input: {
  todo: JsonObject; lease: JsonObject | undefined; handoff_mode: string;
  actor_agent_id: string | null; registered_agents: readonly string[];
  lease_idempotency_key: string | null; lease_expected_version: number | null; now: Date;
}) {
  const retired = retiredHandoffModeRejection(input.handoff_mode);
  if (retired !== null) return {outcome: "rejected", code: retired};
  const targetRejection = leaseExecutionTargetRejection(input.todo);
  if (targetRejection !== null) return {outcome: "rejected", code: targetRejection};
  const {lease} = input;
  if (!(input.now instanceof Date) || !Number.isFinite(input.now.valueOf())) {
    throw new EffectRuntimeRequestError("lease proof requires a valid transaction clock");
  }
  const expires = lease === undefined ? null :
    typeof lease.expires_at === "string" ? parseIsoTimestamp(lease.expires_at) : null;
  if (lease?.status === "active" && expires === null) {
    throw new EffectRuntimeRequestError("active lease expiry is invalid");
  }
  const decision = evaluateCoordinationTerminalFence({
    schema_version: COORDINATION_TERMINAL_FENCE_REQUEST_SCHEMA,
    todo: input.todo, registered_agents: input.registered_agents,
    actor_agent_id: input.actor_agent_id,
    // Retained execution lineage must not become an unfenced metadata edit.
    handoff_mode: lease !== undefined ? "hard_lease" : input.handoff_mode,
    lease: lease === undefined ? null : {...lease, present: true,
      active: lease.status === "active" && expires !== null && expires > input.now,
      lease_epoch: leaseEpoch(lease)},
    lease_idempotency_key: input.lease_idempotency_key,
    lease_expected_version: input.lease_expected_version,
    allow_user_gate_auto_acquire: false, delegated_authority: false,
    require_active_when_fence_supplied: true,
  });
  // Strip the terminal owner's release proposal: callers receive only a
  // decision, so an observation cannot accidentally apply terminal effects.
  return {outcome: decision.outcome, code: decision.code};
}

export type TodoUpdateLeaseRecovery = JsonObject & {
  action: "inspect_current_proof" | "reconcile_lease_owner" | "resolve_acquire_rejection" |
    "resolve_lifecycle_edit" | "acquire_fresh_lease" | "claim_task";
  lease_state: "absent" | "active" | "released" | "expired";
  owner_relation: "none" | "same_owner" | "foreign_owner";
};

/** Metadata editing cannot replace a retained execution grant's work contract. */
export function leasedTodoEditRejection(todo: JsonObject, intent: JsonObject): {code: string; reason: string} | null {
  if (TODO_WORK_REQUIREMENT_FIELDS.some(field => Object.hasOwn(intent, field))) {
    return {code: "update_lease_requirements_transition_unsupported",
      reason: "Changing leased work requirements requires a new execution grant; metadata update leaves the lease unchanged"};
  }
  if (typeof intent.status === "string" && intent.status.toLowerCase() !== todo.status) {
    return {code: "update_lease_status_transition_unsupported",
      reason: "Changing a leased Todo status requires an atomic lifecycle operation; planning update leaves the lease unchanged"};
  }
  return null;
}

export function actorlessHardLeaseRecovery(registeredAgents: readonly string[]): {
  action: "resolve_acquire_rejection";
  execution_authority_granted: false;
  reason_code: "owner_not_registered" | "actor_required";
  reason: string;
} {
  if (registeredAgents.length === 0) {
    return {
      action: "resolve_acquire_rejection",
      execution_authority_granted: false,
      reason_code: "owner_not_registered",
      reason:
        "This hard_lease Goal has no registered agents, so no execution lease can be acquired. " +
        "Register an agent with `loopx register-agent --goal-id <goal-id> --agent-id <agent-id> --execute` " +
        "before claiming work, or review switching policy when quiescent (`loopx handoff-mode set --goal-id <goal-id> --mode soft_claim`).",
    };
  }
  return {
    action: "resolve_acquire_rejection",
    execution_authority_granted: false,
    reason_code: "actor_required",
    reason:
      "This hard_lease Todo operation requires --agent-id for a registered agent holding the claim " +
      "and active execution lease. Pass --agent-id and claim or inspect this Todo before retrying.",
  };
}

/** Diagnostic only: acquisition still rechecks the current head and its CAS.
 * Reuse admission rather than recommend a new lease solely from its expiry. */
export function todoUpdateLeaseRecovery(head: JsonObject, input: CoordinationTodoUpdateInput, mode: string): TodoUpdateLeaseRecovery {
  const index = indexCoordinationProjection(head, input.goal_id);
  const facts = canonicalTaskLeaseAcquireFacts(index, input.goal_id, input.todo_id,
    input.registered_agents, input.now);
  const lease = facts.lease;
  const leaseState: TodoUpdateLeaseRecovery["lease_state"] = lease === null ? "absent" : lease.active ? "active"
    : lease.status === "released" ? "released" : "expired";
  const sameOwner = lease !== null && lease.owner === input.actor_agent_id;
  const ownerRelation: TodoUpdateLeaseRecovery["owner_relation"] =
    lease === null ? "none" : sameOwner ? "same_owner" : "foreign_owner";
  const todo = index.todos.get(input.todo_id)!;
  const base = {
    lease_state: leaseState,
    owner_relation: ownerRelation,
    observed_version: lease?.version ?? 0,
    observed_owner: lease?.owner ?? null,
    todo_status: todo.status,
    claimed_by: todo.claimed_by ?? null,
    inspect: {command: "loopx task-lease inspect", goal_id: input.goal_id, todo_id: input.todo_id,
      cli_args: ["task-lease", "inspect", "--goal-id", input.goal_id, "--todo-id", input.todo_id]},
    execution_authority_granted: false,
  };
  const intent = input.planning_intent ?? {};
  if (mode === "hard_lease" && isOwnerWorkRequirementsRevision(todo, input) &&
      (input.lease_idempotency_key != null || input.lease_expected_version != null)) {
    return {...base, action: "inspect_current_proof",
      reason: "The explicit proof did not qualify. Inspect the current generation; do not replace its key/version or silently retry without proof. A separately reviewed proof-free requirement revision retires only the actor's own current grant and grants no execution."};
  }
  if (mode === "hard_lease" && isOwnerWorkRequirementsRevision(todo, input) && lease !== null && !sameOwner) {
    return {...base, action: "reconcile_lease_owner",
      reason: "This Todo retains another holder's execution history. Inspect that holder and reconcile the ownership through its lifecycle before preparing a requirement revision; this request cannot retire foreign history, borrow proof or acquire on the holder's behalf."};
  }
  if ((intent.status === "blocked" || intent.status === "deferred") &&
      (input.lease_idempotency_key != null || input.lease_expected_version != null)) {
    return {...base, action: "inspect_current_proof", reason: "This lifecycle request supplied execution proof that did not qualify. Inspect the current lease and review the intended operation; do not silently replace its key or version. A proof-free administrative pause is a new, explicit request, not a retry of the stale execution."};
  }
  if (lease?.active && !sameOwner) {
    return {...base, action: "reconcile_lease_owner", reason: "Another active holder owns this execution. Its owner must release or explicitly hand it over through the lease lifecycle; this request cannot borrow its proof or take over. Inspect the current holder before retrying."};
  }
  // Both a bundled edit and a wait revision may need the same administrative
  // resume. Probe its existing owner once; this never changes admission.
  const reopen = {...input, patch: {}, clear_fields: [], planning_intent: {
    status: "open", reason: "Reviewed lifecycle recovery", clear_resume_when: true,
  }};
  const lifecycleFacts = {goal_id: input.goal_id, todo_id: input.todo_id,
    actor_agent_id: input.actor_agent_id, registered_agents: input.registered_agents,
    lease: lease === null ? undefined : index.leases.get(input.todo_id),
    lease_idempotency_key: input.lease_idempotency_key ?? null,
    lease_expected_version: input.lease_expected_version ?? null, now: input.now};
  const canReopen = mode === "hard_lease" && isBlockedLifecycleTransition(reopen, todo) &&
    blockedLifecycleRejection(lifecycleFacts) === null;
  const canResume = (mode === "hard_lease" || lease !== null) && isDeferredReopen(reopen, todo) &&
    deferredReopenRejection(lifecycleFacts) === null;
  const reopenRetry = {command: "loopx todo update --status open --reason '<reviewed reason>'",
    cli_args: ["todo", "update", "--goal-id", input.goal_id, "--todo-id", input.todo_id,
      ...(input.actor_agent_id ? ["--agent-id", input.actor_agent_id] : []), "--status", "open"],
    goal_id: input.goal_id, todo_id: input.todo_id, agent_id: input.actor_agent_id,
    requires_flags: ["--reason"],
    remove_flags: ["--text", "--claimed-by", "--required-write-scope", "--successor-todo-id"],
    proof_source: "fresh_lifecycle_admission"};
  if (todo.status === "deferred" && intent.status === "deferred") {
    if (!canResume) {
      return {...base, action: "resolve_lifecycle_edit",
        reason: "This deferred Todo cannot currently resume through its administrative lifecycle. Inspect the retained execution and wait before revising it; an active lease must be released by its holder first. Do not repeat the deferred update or acquire execution on suspended work.",
        ...(lease?.active && sameOwner ? {release: {command: "loopx task-lease release",
          requires_flags: ["--owner", "--idempotency-key", "--expected-version"],
          proof_source: "current_owner_lease_readback"}} : {})};
    }
    return {...base, action: "resolve_lifecycle_edit",
      reason: "Review the existing wait, then explicitly resume the unchanged Todo before reapplying the reviewed deferral. Use a separate update operation and current provider revision for each step; remove the old resume condition from the resume request. No acquire or old execution proof is needed, and neither transition grants execution. Keep the original requirements, ownership and history.",
      retry: {...reopenRetry, cli_args: [...reopenRetry.cli_args, "--clear-resume-when"],
        requires_flags: ["--reason", "--update-operation-id", "--update-expected-provider-revision"],
        remove_flags: [...reopenRetry.remove_flags, "--resume-when"]}};
  }
  if (intent.status === "blocked" || intent.status === "deferred") {
    return {...base, action: "resolve_lifecycle_edit",
      reason: "Pause with a reason and optional note/evidence in one Todo update. The current holder's lease is retired atomically; no acquire or separate release is needed. Work requirements, text, ownership and successor changes are separate operations. A foreign active holder cannot be retired by this request; explicit stale proof is never replaced.",
      retry: {command: "loopx todo update", cli_args: ["todo", "update", "--goal-id", input.goal_id,
        "--todo-id", input.todo_id, ...(input.actor_agent_id ? ["--agent-id", input.actor_agent_id] : []), "--status", intent.status],
        requires_flags: ["--reason", ...(intent.status === "deferred" ? ["--resume-when"] : [])],
        remove_flags: ["--text", "--claimed-by", "--required-write-scope", "--successor-todo-id"],
        proof_source: "fresh_lifecycle_admission"}};
  }
  if (leaseExecutionTargetRejection(todo) !== null) {
    if (!isBoundUserActionMetadataUpdate(todo, input)) {
      return {...base, action: "resolve_lifecycle_edit", reason_code: "todo_not_executable",
        reason: "User actions cannot acquire execution leases. Use the registered bound actor and the supported administrative text, note or evidence edit; other changes require their owning lifecycle. A new lease cannot authorize this request."};
    }
    if (lease === null || lease.status === "released") {
      return {...base, action: "resolve_lifecycle_edit", reason_code: "todo_not_executable",
        reason: "User actions do not grant execution leases. Retry this bound administrative copy edit without either lease proof flag, using a fresh update operation and current provider revision. Preserve released history; do not acquire another lease.",
        retry: {command: "loopx todo update", goal_id: input.goal_id, todo_id: input.todo_id,
          agent_id: input.actor_agent_id,
          requires_flags: ["--update-operation-id", "--update-expected-provider-revision"]}};
    }
    return {...base, action: "reconcile_lease_owner", reason_code: "todo_not_executable",
      reason: "The retained User-action execution must be released by its holder using the exact current owner/key/version, including after expiry. Then retry the bound administrative copy edit without lease proof under a fresh operation and current provider revision. Do not borrow the holder's proof or acquire another lease.",
      release: {command: "loopx task-lease release",
        requires_flags: ["--owner", "--idempotency-key", "--expected-version"],
        proof_source: "current_owner_lease_readback"}};
  }
  if (mode === "soft_claim" && isSoftClaimReleasedCopyUpdate(todo,
      index.leases.get(input.todo_id), input)) {
    return {...base, action: "resolve_lifecycle_edit",
      reason: "The released lease is retained history in soft_claim. Retry this owner copy edit without either task-lease proof flag, using a fresh update operation and current provider revision. Keep the history; do not acquire a replacement lease. Planning, ownership and terminal edits remain subject to their own admission.",
      retry: {command: "loopx todo update", goal_id: input.goal_id, todo_id: input.todo_id,
        agent_id: input.actor_agent_id,
        requires_flags: ["--update-operation-id", "--update-expected-provider-revision"]}};
  }
  // A blocked/deferred Todo cannot acquire execution authority. A bundled edit must
  // first use the existing administrative reopen, rather than reconcile a
  // claim/acquire a lease that the blocked status itself makes ineligible.
  // This is a diagnostic probe only; the actual retry rechecks owner admission
  // and the lifecycle fence in the ordinary provider transaction.
  if (intent.status === "open" && (canReopen || canResume)) {
    const nextEdit = mode === "soft_claim"
      ? "Then retry only a permitted owner copy edit without either lease proof flag. Planning, ownership and terminal edits keep their own admission; do not acquire a lease in soft_claim."
      : "Ordinary owner metadata then needs no execution lease; other work still uses its execution or lifecycle admission.";
    return {...base, action: "resolve_lifecycle_edit",
      reason: `Reopen this ${todo.status} Todo with status=open and a reviewed reason; optional note/evidence can commit with it. Keep text, work requirements, ownership and successors separate. Use a fresh update operation and current provider revision after reviewing the wait. An omitted wait is cleared by this explicit resume. ${nextEdit} Reopening alone grants no execution authority.`,
      retry: reopenRetry};
  }
  const editRejection = lease === null || isOwnerDeferral(input, todo) ? null : leasedTodoEditRejection(todo, intent);
  if (editRejection !== null) {
    return {...base, action: "resolve_lifecycle_edit", reason_code: editRejection.code,
      reason: "This edit changes leased work requirements or status. Use the owning lifecycle transition; reacquiring a lease alone cannot authorize this metadata edit."};
  }
  const omittedProof = input.lease_idempotency_key == null && input.lease_expected_version == null;
  const reclaimExpired = omittedProof && mode === "hard_lease" && leaseState === "expired" &&
    evaluateCoordinationTodoClaimDecision(todo, {goal_id: input.goal_id, todo_id: input.todo_id,
      claimed_by: input.actor_agent_id ?? "", actor_agent_id: input.actor_agent_id,
      expected_role: input.expected_role, registered_agents: input.registered_agents,
      operation_id: "recovery-probe", manage_execution: true, dry_run: true, now: input.now},
      null, lease?.owner).status === "accepted";
  const claimedBy = typeof todo.claimed_by === "string" && todo.claimed_by.length > 0 ? todo.claimed_by : null;
  if (mode === "hard_lease" && input.actor_agent_id === null &&
      (claimedBy === null || input.registered_agents.length === 0)) {
    return {...base, ...actorlessHardLeaseRecovery(input.registered_agents)};
  }
  if (claimedBy !== input.actor_agent_id && !reclaimExpired && !isBoundUserActionMetadataUpdate(todo, input)) {
    return {...base, action: "reconcile_lease_owner",
      reason: "A leased update requires the actor to own the Todo claim. Reconcile ownership before acquiring execution authority."};
  }
  const dependency = todoExecutionDependencyRejection(index.todos, input.todo_id, input.now);
  // Execution must continue to wait. If the owner has instead reviewed this
  // dependency as obsolete, expose the existing administrative lifecycle;
  // clearing it directly with an inactive execution proof is still rejected.
  const dependencyPause = {...input, patch: {}, clear_fields: [],
    lease_idempotency_key: null, lease_expected_version: null,
    planning_intent: {status: "blocked", clear_resume_when: true, reason: "Reviewed obsolete dependency"}};
  if (dependency !== null && mode === "hard_lease" && leaseState === "released" &&
      sameOwner && todo.claimed_by === input.actor_agent_id && todo.task_class === "advancement_task" &&
      isBlockedLifecycleTransition(dependencyPause, todo) &&
      blockedLifecycleRejection({goal_id: input.goal_id, todo_id: input.todo_id,
        actor_agent_id: input.actor_agent_id, registered_agents: input.registered_agents,
        lease: index.leases.get(input.todo_id), lease_idempotency_key: null,
        lease_expected_version: null, now: input.now}) === null) {
    return {...base, action: "resolve_lifecycle_edit", reason_code: dependency.code,
      reason: "Keep waiting if the dependency remains valid. For an evidence-backed owner replan, first block the unchanged Todo and clear its obsolete wait through the existing lifecycle, then reopen it. Each step requires fresh provider CAS and its own operation identity; neither consumes an old lease or grants execution. Optional note/evidence may accompany the transition; text, requirements and ownership edits remain separate. Actual execution still needs a fresh lease afterwards.",
      lifecycle_replan: {condition: "owner_reviewed_obsolete_dependency", steps: [
        {command: "loopx todo update --status blocked --clear-resume-when --reason '<reviewed obsolete dependency>'"},
        {command: "loopx todo update --status open --clear-resume-when --reason '<reviewed new route>'"},
      ], goal_id: input.goal_id, todo_id: input.todo_id, agent_id: input.actor_agent_id,
      requires_flags: ["--update-operation-id", "--update-expected-provider-revision"],
      execution_proof: "omit", next_execution: "acquire_fresh_lease"}};
  }
  if (dependency !== null) return {...base, action: "resolve_acquire_rejection",
    reason_code: dependency.code, reason: dependency.reason};
  const managedRecovery = (): TodoUpdateLeaseRecovery => ({
    action: "claim_task", lease_state: leaseState, owner_relation: ownerRelation,
    todo_status: todo.status, claimed_by: todo.claimed_by ?? null,
    execution_authority_granted: false,
    claim: {command: "loopx todo claim", cli_args: ["todo", "claim", "--goal-id", input.goal_id,
      "--todo-id", input.todo_id, "--agent-id", input.actor_agent_id!, "--claimed-by", input.actor_agent_id!]},
    ...(input.expected_provider_revision === undefined ? {
      reason: "Claim this Todo through the ordinary task operation, then retry with its returned claim_operation_id. Claim rechecks current eligibility and ownership; update and completion manage execution internally. Keep the returned reference on retries; it cannot revive expired or replaced execution.",
      retry: {command: "loopx todo update", requires_flags: ["--claim-operation-id"],
        reference_source: "claim_operation_id_from_claim"},
    } : reviewedTodoUpdateClaimRetry(input)),
  });
  const retry = {command: "loopx todo update",
    requires_flags: ["--task-lease-idempotency-key", "--task-lease-expected-version"],
    proof_source: "current_owner_lease_readback"};
  if (lease?.active) {
    const repositoryRejection = leaseRepositoryRejection(facts.todo, lease);
    if (repositoryRejection !== null) return {...base, action: "resolve_acquire_rejection",
      reason_code: repositoryRejection, reason: "Todo repository differs from its frozen execution grant. Reconcile the owning lifecycle; inspection cannot grant replacement authority."};
    const eligible = sameOwner && leaseOwnerRejection(facts.todo,
      input.actor_agent_id, input.registered_agents) === null;
    if (mode === "hard_lease" && eligible && omittedProof) return managedRecovery();
    return {...base, action: eligible ? "inspect_current_proof" : "reconcile_lease_owner",
      reason: eligible
        ? "Inspect the active lease and retry with its current owner proof; do not acquire a competing execution."
        : "Reconcile the Todo claim and active lease holder through the lease lifecycle before retrying; do not borrow another holder's proof.",
      ...(eligible ? {retry} : {})};
  }
  const scopes = coordinationTodoWriteScopes(todo);
  // This hypothetical fresh identity is never published or returned as proof.
  const key = lease?.idempotency_key === "recovery-probe" ? "recovery-probe-next" : "recovery-probe";
  const decision = decideTaskLeaseAcquire({handoff_mode: mode, registered_agents: input.registered_agents,
    ...facts, todo: reclaimExpired && facts.todo ? {...facts.todo, claimed_by: input.actor_agent_id} : facts.todo,
    command: {owner: input.actor_agent_id ?? "", idempotency_key: key,
      ttl_seconds: 60, write_scopes: scopes, expected_version: lease?.version ?? 0}});
  const acceptance = acceptanceWorkGuard(head, input.goal_id, input.todo_id);
  const blocked = decision.outcome !== "apply" ? decision.code
    : acceptance !== null && !acceptance.allowed ? String(acceptance.reason_code) : null;
  if (blocked !== null) {
    return {...base, action: "resolve_acquire_rejection", reason_code: blocked,
      reason: "Current mode, Todo eligibility, acceptance or write scopes reject acquisition. Resolve that condition before retrying the edit; changing handoff mode is not a recovery shortcut."};
  }
  if (omittedProof) return managedRecovery();
  return {...base, action: "acquire_fresh_lease",
    reason: "Inspect the current version, acquire a short lease with a fresh key, retry the edit with the returned proof, then release that lease. Acquisition revalidates current authority.",
    acquire: {command: "loopx task-lease acquire", goal_id: input.goal_id, todo_id: input.todo_id,
      owner: input.actor_agent_id, expected_version: lease?.version ?? 0,
      ttl_seconds: 60, write_scopes: scopes, fresh_idempotency_key_required: true,
      recheck_version_with_inspect: true},
    retry,
    release: {command: "loopx task-lease release",
      requires_flags: ["--owner", "--idempotency-key", "--expected-version"],
      proof_source: "current_owner_lease_readback"}};
}
