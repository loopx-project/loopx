import {authoritativeLeaseConflictDiagnostics} from "./lease_conflict_diagnostics.ts";
import {withFileMutationLock} from "../effect_runtime_io.ts";
import {isRegistryGoalActive} from "../scheduler/heartbeat_commit.ts";
import {ClaimWorkspaceMismatch, claimExecutionProof, maintainClaimExecution, type ClaimWorkspaceObserver} from "./claim_execution.ts";
import {LEASE_WORKSPACE_DIVERGENCE} from "../work_items/task_lease_record.ts";
import {claimExecutionRecovery} from "./claim_execution_recovery.ts";
import {canonicalTaskLease} from "./task_lease_state.ts";
import {executeCoordinationTodoClaim} from "./todo_claim.ts";
import {leaseIsActive, leaseVersion} from "../work_items/task_lease_acquire.ts";
import {releasedTaskLeaseRecord} from "../work_items/task_lease_lifecycle_decision.ts";
import {AUTHORITY_SOURCE_CHANGED, uncheckedAuthoritySource, type AuthoritySourceCheck} from "./authority_source.ts";
import type { JsonObject } from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {acceptanceWorkGuard} from "../goals/acceptance_contract.ts";
import type { AuthorityStore, AuthorityStoreCommit } from "./authority_store.ts";
import {
  AuthorityStoreProtocolError,
  authorityUnicodeCompare,
  canonicalAuthorityObject,
  canonicalAuthoritySha256,
  requireAuthorityStoreId,
} from "./authority_store_codec.ts";
import {
  indexCoordinationProjection,
  prepareCoordinationProjectionCommit,
  validateCoordinationTodoReadModel,
} from "./coordination_projection.ts";

import {planMonitorCycleTransition} from "./todo_monitor_cycle.ts";
import {isDeferredReopen, isOwnerDeferral, planDeferredLifecycle} from "./todo_deferred_lifecycle.ts";
import {isBlockedLifecycleTransition, planBlockedLifecycleTransition} from "./todo_blocked_lifecycle.ts";
import {isOwnerWorkRequirementsRevision, planWorkRequirementsRevision} from "./todo_work_requirements_lifecycle.ts";
import {todoUpdateAdmissionRejection} from "./todo_update_admission.ts";
import { CoordinationCommandReceipt } from "./command_receipt.ts";
import {canonicalTodoRecord} from "./todo_presentation.ts";

export const COORDINATION_TODO_UPDATE_REQUEST_SCHEMA =
  "loopx_local_coordination_todo_update_request_v0";
// Older runtimes must reject planning requests rather than commit only their copy patch.
export const COORDINATION_TODO_PLANNING_UPDATE_REQUEST_SCHEMA =
  "loopx_local_coordination_todo_update_request_v1";
// Admission witnesses and reviewed CAS must never be silently ignored by v0/v1.
export const COORDINATION_TODO_REVIEWED_UPDATE_REQUEST_SCHEMA =
  "loopx_local_coordination_todo_update_request_v2";
export const COORDINATION_TODO_UPDATE_RESULT_SCHEMA =
  "loopx_coordination_todo_update_result_v0";
export const COORDINATION_TODO_UPDATE_RECEIPT_SCHEMA =
  "loopx_coordination_todo_update_receipt_v0";

export const COORDINATION_TODO_COMPLETION_UPDATE_REQUEST_SCHEMA =
  "loopx_local_coordination_todo_update_request_v3";
export const COORDINATION_TODO_OBSERVATION_UPDATE_REQUEST_SCHEMA =
  "loopx_local_coordination_todo_update_request_v4";
export const COORDINATION_TODO_VALIDATION_REVISION_REQUEST_SCHEMA =
  "loopx_local_coordination_todo_update_request_v5";
export type {CoordinationTodoUpdateInput} from "./todo_update_intent.ts";
import {
  normalizeTodoUpdateEnvelope,
  normalizeTodoUpdateInput,
  prepareUpdatedTodo,
  type CoordinationTodoUpdateInput,
  type NormalizedCoordinationTodoUpdateInput,
} from "./todo_update_intent.ts";
import {executeCoordinationTodoTerminalLifecycle} from "./todo_terminal_lifecycle.ts";
import {
  COMPLETION_VALIDATION_BINDING_RECEIPT_SCHEMA,
  COMPLETION_VALIDATION_REVISION_RECEIPT_SCHEMA,
  completionValidationRevisionHistory,
  planCompletionValidationRevision,
} from "../todos/completion_validation_revision.ts";

export type CoordinationTodoUpdateResult = JsonObject & {
  readonly schema_version: typeof COORDINATION_TODO_UPDATE_RESULT_SCHEMA;
};

type CoordinationTodoUpdateFailureKind = "decision_rejection" | "protocol_failure";

function failure(
  code: string,
  reason: string,
  kind: CoordinationTodoUpdateFailureKind = "protocol_failure",
): CoordinationTodoUpdateResult {
  return {schema_version: COORDINATION_TODO_UPDATE_RESULT_SCHEMA, status: "failed",
    changed: false, failure_kind: kind, reason_code: code, reason};
}

function rejection(code: string, reason: string): CoordinationTodoUpdateResult {
  return failure(code, reason, "decision_rejection");
}

function isFailure(value: JsonObject): value is CoordinationTodoUpdateResult {
  return value.schema_version === COORDINATION_TODO_UPDATE_RESULT_SCHEMA &&
    value.status === "failed";
}

function updateReceipt(input: CoordinationTodoUpdateInput, requestSha: string) {
  return new CoordinationCommandReceipt({result_schema: COORDINATION_TODO_UPDATE_RESULT_SCHEMA,
    identity: {schema_version: COORDINATION_TODO_UPDATE_RECEIPT_SCHEMA,
      operation_id: input.operation_id, goal_id: input.goal_id, todo_id: input.todo_id,
      request_sha256: requestSha},
    failure: (code, reason) => failure(code, reason,
      code === "coordination_operation_identity_mismatch"
        ? "decision_rejection"
        : "protocol_failure"),
    decode(original) {
      if (typeof original.changed !== "boolean") throw new AuthorityStoreProtocolError("update receipt changed must be boolean");
      // A later edit may already be current. Bind the historical transition to
      // this request without consulting today's Todo or granting a new edit.
      const edit = input.completion_validation_revision;
      if (edit !== undefined) {
        const row = canonicalAuthorityObject(original.completion_validation_revision, "Validator update receipt");
        const binding = edit.expected_declaration_sha256 === null;
        const nextDigest = canonicalAuthoritySha256(edit.declaration);
        if (!original.changed || input.actor_agent_id === null ||
            row.operation_id !== input.operation_id || row.actor_agent_id !== input.actor_agent_id ||
            row.schema_version !== (binding ? COMPLETION_VALIDATION_BINDING_RECEIPT_SCHEMA :
              COMPLETION_VALIDATION_REVISION_RECEIPT_SCHEMA) ||
            !Number.isSafeInteger(row.revision) || Number(row.revision) < 1 ||
            row.previous_declaration_sha256 !== edit.expected_declaration_sha256 ||
            row.declaration_sha256 !== nextDigest ||
            row.declaration_sha256 === row.previous_declaration_sha256) {
          throw new AuthorityStoreProtocolError("Validator update receipt contradicts the requested revision");
        }
        // Only a first binding supplies the complete history through this edit.
        if (binding) completionValidationRevisionHistory([row], 1, nextDigest);
      } else if (original.completion_validation_revision !== undefined) {
        throw new AuthorityStoreProtocolError("Unexpected validator revision in update receipt");
      }
      return {fields: {todo_id: input.todo_id, original_receipt: original,
        ...(input.monitor_observation === undefined ? {} : {
          monitor_poll_transition: canonicalAuthorityObject(original.monitor_poll_transition, "Monitor update receipt transition")}),
        ...(original.monitor_lifecycle_transition === undefined ? {} : {monitor_lifecycle_transition:
          canonicalAuthorityObject(original.monitor_lifecycle_transition, "Monitor lifecycle receipt transition")}),
        ...(original.deferred_transition === undefined ? {} : {deferred_transition:
          canonicalAuthorityObject(original.deferred_transition, "Deferred lifecycle receipt transition")}),
        ...(original.deferred_resume_transition === undefined ? {} : {deferred_resume_transition:
          canonicalAuthorityObject(original.deferred_resume_transition, "Deferred resume receipt transition")}),
        ...(original.blocked_lifecycle_transition === undefined ? {} : {blocked_lifecycle_transition:
          canonicalAuthorityObject(original.blocked_lifecycle_transition, "Blocked lifecycle receipt transition")}),
        ...(original.work_requirements_transition === undefined ? {} : {work_requirements_transition:
          canonicalAuthorityObject(original.work_requirements_transition, "Work requirements receipt transition")})}, changed: original.changed};
    }});
}

function updateRequestSha(input: CoordinationTodoUpdateInput): string {
  return canonicalAuthoritySha256({goal_id: input.goal_id,
    todo_id: input.todo_id, expected_role: input.expected_role,
    actor_agent_id: input.actor_agent_id, patch: input.patch,
    ...(input.expected_provider_revision === undefined ? {} :
      {expected_provider_revision: input.expected_provider_revision}),
    ...(input.expected_registry_sha256 === undefined ? {} :
      {expected_registry_sha256: input.expected_registry_sha256}),
    ...(input.authority_reason == null ? {} : {authority_reason: input.authority_reason}),
    // An ordinary replacement receipt cannot attest to preserving the source note.
    ...(input.idle_continuation ? {idle_continuation: true} : {}),
    ...(input.continuation_draft_id === undefined ? {} : {continuation_draft_id: input.continuation_draft_id}),
    clear_fields: input.clear_fields, dry_run: input.dry_run,
    ...(input.monitor_observation === undefined ? {} : {monitor_observation: input.monitor_observation}),
    ...(input.completion_validation_revision === undefined ? {} :
      {completion_validation_revision: input.completion_validation_revision}),
    ...(Object.keys(input.planning_intent ?? {}).length ? {planning_intent: input.planning_intent} : {}),
    ...(input.claim_operation_id === undefined ? {} : {claim_operation_id: input.claim_operation_id}),
    // Preserve receipt identity for pre-proof requests already persisted in v0.
    ...(input.lease_idempotency_key != null || input.lease_expected_version != null ? {
      lease_idempotency_key: input.lease_idempotency_key,
      lease_expected_version: input.lease_expected_version,
    } : {}),
  });
}

function loadUpdateTarget(
  head: JsonObject, input: CoordinationTodoUpdateInput,
): {todo: JsonObject; leases: ReadonlyMap<string, JsonObject>} | CoordinationTodoUpdateResult {
  try {
    validateCoordinationTodoReadModel(head, input.goal_id);
    const projection = indexCoordinationProjection(head, input.goal_id);
    const found = projection.todos.get(input.todo_id);
    return found === undefined
      ? rejection("todo_not_found", "canonical Todo is missing")
      : {todo: found, leases: projection.leases};
  } catch (error) {
    return failure("invalid_coordination_projection",
      error instanceof Error ? error.message : "invalid coordination projection");
  }
}

/** Shared by the one-shot claim plan and the released-generation readback. */
export function idleDraftOperation(draftId: string): string {
  return "handoff-draft:" + draftId;
}

/** Update mutable Todo metadata from the canonical provider head. */
export async function executeCoordinationTodoUpdate(
  store: AuthorityStore, rawInput: CoordinationTodoUpdateInput,
  authoritySourcesCurrent: AuthoritySourceCheck = uncheckedAuthoritySource,
  observeWorkspace?: ClaimWorkspaceObserver,
): Promise<CoordinationTodoUpdateResult> {
  let input: CoordinationTodoUpdateInput;
  try { input = normalizeTodoUpdateEnvelope(rawInput); } catch (error) {
    return rejection("invalid_coordination_todo_update",
      error instanceof Error ? error.message : "invalid Todo update");
  }
  if (input.idle_continuation && (!input.continuation_draft_id || !input.expected_provider_revision ||
      !input.expected_registry_sha256 || !observeWorkspace || authoritySourcesCurrent === uncheckedAuthoritySource ||
      input.expected_role !== "agent" || input.claim_operation_id != null || input.lease_idempotency_key != null ||
      input.lease_expected_version != null || input.completion || input.monitor_observation ||
      input.completion_validation_revision || Object.keys(input.planning_intent ?? {}).length ||
      input.clear_fields.length || Object.keys(input.patch).length !== 1 || typeof input.patch.note !== "string")) {
    return rejection("invalid_continuation_request", "An idle draft can only save the reviewed note");
  }
  if (input.completion !== undefined) {
    const completion = input.completion;
    const object = (field: string) => completion[field] == null ? null :
      canonicalAuthorityObject(completion[field], field);
    const intent = input.planning_intent!;
    const result = await executeCoordinationTodoTerminalLifecycle(store, {
      goal_id: input.goal_id, todo_id: input.todo_id, expected_role: input.expected_role as "user" | "agent" | null,
      command: "complete", actor_agent_id: input.actor_agent_id, registered_agents: input.registered_agents,
      lifecycle_grants: input.lifecycle_grants ?? [], authority_reason: input.authority_reason ?? null,
      decision_outcome: null, operation_identity: {kind: "explicit", operation_id: input.operation_id},
      ...(input.claim_operation_id === undefined ? {} : {claim_operation_id: input.claim_operation_id}),
      lease_idempotency_key: input.lease_idempotency_key ?? null, lease_expected_version: input.lease_expected_version ?? null,
      allow_user_gate_auto_acquire: input.lease_idempotency_key == null && input.lease_expected_version == null, requested_no_followup: intent.no_followup === true,
      requested_completion_turn_key: null, requested_completion_identity_source: null,
      linked_successor_todo_ids: (intent.successor_todo_ids ?? []) as string[], successor_intents: [],
      note: null, evidence: null, reason: null, clear_claim: intent.clear_claim === true,
      validation_declaration: object("validation_declaration"), validation_receipt: object("validation_receipt"),
      completion_policy_request: object("completion_policy_request"),
      goal_acceptance_source_binding: object("goal_acceptance_source_binding"),
      goal_acceptance_validation_receipts: completion.goal_acceptance_validation_receipts,
      dry_run: input.dry_run, now: input.now, user_update: {
        patch: input.patch, clear_fields: input.clear_fields, planning_intent: intent,
        ...(input.expected_provider_revision === undefined ? {} : {expected_provider_revision: input.expected_provider_revision}),
        ...(input.expected_registry_sha256 === undefined ? {} : {expected_registry_sha256: input.expected_registry_sha256}),
        ...(completion.source_provider_revision == null ? {} : {
          validation_source_provider_revision: requireAuthorityStoreId(completion.source_provider_revision, "completion source provider revision")}),
      },
    }, authoritySourcesCurrent, null, undefined, observeWorkspace);
    return {...result, schema_version: COORDINATION_TODO_UPDATE_RESULT_SCHEMA};
  }
  const requestSha = updateRequestSha(input);
  const receipt = updateReceipt(input, requestSha);
  const replay = await receipt.read(store);
  if (replay !== null) return replay;
  const sourceChanged = () => rejection(
    AUTHORITY_SOURCE_CHANGED.code,
    AUTHORITY_SOURCE_CHANGED.reason,
  );
  if (!await authoritySourcesCurrent()) return sourceChanged();
  // Legacy single-agent callers historically omitted actor_agent_id for an
  // unowned Todo. Keep that narrow compatibility path, while retaining the
  // registered-actor requirement for multi-agent or explicitly-owned work.
  if (input.actor_agent_id === null) {
    if (input.registered_agents.length > 1) {
      return rejection("actor_not_registered", "Todo update requires a registered actor");
    }
  } else if (input.registered_agents.length === 0 ||
      !input.registered_agents.includes(input.actor_agent_id)) {
    return rejection("actor_not_registered", "Todo update requires a registered actor");
  }
  const observation = await receipt.observe(store);
  if (observation.kind === "receipt") return observation.result;
  const head = observation.authority;
  if (head.status !== "loaded") {
    return {schema_version: COORDINATION_TODO_UPDATE_RESULT_SCHEMA, ...head, changed: false};
  }
  if (input.expected_provider_revision !== undefined &&
      input.expected_provider_revision !== head.provider_revision) {
    let todo: JsonObject | undefined;
    let lease: JsonObject | undefined;
    try {
      const projection = indexCoordinationProjection(head.head, input.goal_id);
      todo = projection.todos.get(input.todo_id);
      lease = projection.leases.get(input.todo_id);
    } catch {
      // Malformed projections still report the revision mismatch cleanly.
    }
    return {
      ...rejection(
        "provider_revision_mismatch",
        `Current revision changed (expected ${input.expected_provider_revision}, current ${head.provider_revision}). Inspect the current Todo before choosing a new change.`,
      ),
      ...authoritativeLeaseConflictDiagnostics({
        command: "todo_update",
        goal_id: input.goal_id,
        todo_id: input.todo_id,
        reason_code: "provider_revision_mismatch",
        todo,
        lease,
        provider_revision: head.provider_revision,
        now: input.now,
        actor_agent_id: input.actor_agent_id,
      }),
    };
  }

  const target = loadUpdateTarget(head.head, input);
  if (isFailure(target)) return target;
  const currentLease = target.leases.get(input.todo_id);
  // Plan the ordinary claim at the same pinned head. No active grant escapes
  // this transaction, even if the client disappears between save and readback.
  // Receipt replay above never acquires a second generation.
  let nextLease: JsonObject | null = null;
  if (input.idle_continuation) {
    const owner = input.actor_agent_id;
    if (!owner || target.todo.claimed_by !== owner || target.todo.status !== "open" ||
        (currentLease && leaseIsActive(currentLease, input.now))) {
      return rejection("todo_lease_conflict", "Review an idle task still assigned to you");
    }
    const plan = await executeCoordinationTodoClaim(store, {
      goal_id: input.goal_id, todo_id: input.todo_id, actor_agent_id: owner, claimed_by: owner,
      expected_role: "agent", registered_agents: input.registered_agents, now: input.now,
      expected_provider_revision: head.provider_revision, operation_id: idleDraftOperation(input.continuation_draft_id!),
      dry_run: true, required_handoff_mode: "hard_lease", manage_execution: true,
    }, authoritySourcesCurrent, observeWorkspace);
    if (plan.status !== "planned" || plan.todo_changed !== false || plan.lease_changed !== true) {
      return rejection(String(plan.reason_code ?? "continuation_not_ready"), "Cannot obtain a new execution for this task");
    }
    const lease = canonicalTaskLease(canonicalAuthorityObject(plan.lease, "draft execution"), input.goal_id, input.todo_id);
    target.leases = new Map(target.leases).set(input.todo_id, lease);
    input = {...input, lease_idempotency_key: String(lease.idempotency_key), lease_expected_version: leaseVersion(lease)};
    nextLease = releasedTaskLeaseRecord(lease, input.now);
  }
  const claimReference = input.claim_operation_id;
  if (claimReference !== undefined) {
    try { input = {...input, ...await claimExecutionProof(store, head.head, input, claimReference, observeWorkspace), claim_operation_id: undefined}; }
    catch (error) {
      if (error instanceof ClaimWorkspaceMismatch) {
        return {
          ...rejection(LEASE_WORKSPACE_DIVERGENCE.code, error.message),
          ...authoritativeLeaseConflictDiagnostics({
            command: "todo_update",
            goal_id: input.goal_id,
            todo_id: input.todo_id,
            reason_code: LEASE_WORKSPACE_DIVERGENCE.code,
            todo: target.todo,
            lease: currentLease,
            provider_revision: head.provider_revision,
            now: input.now,
            actor_agent_id: input.actor_agent_id,
          }),
        };
      }
      const recovery = await claimExecutionRecovery(store, {...input, claim_operation_id: claimReference,
        caller_expected_provider_revision: input.expected_provider_revision,
        expected_provider_revision: head.provider_revision}, "update", error, authoritySourcesCurrent, observeWorkspace);
      return {
        ...rejection("claim_execution_unavailable", error instanceof Error ? error.message : "Original task claim unavailable"),
        ...(recovery === undefined ? {} : {handoff_mode: head.head.handoff_mode, recovery}),
        ...authoritativeLeaseConflictDiagnostics({
          command: "todo_update",
          goal_id: input.goal_id,
          todo_id: input.todo_id,
          reason_code: "claim_execution_unavailable",
          todo: target.todo,
          lease: currentLease,
          provider_revision: head.provider_revision,
          now: input.now,
          actor_agent_id: input.actor_agent_id,
          recovery,
        }),
      };
    }
  }
  const rejected = todoUpdateAdmissionRejection(head.head, target.todo, target.leases, input);
  if (rejected !== null) {
    return {
      ...rejection(rejected.code, rejected.reason),
      ...(rejected.handoff_mode === undefined ? {} : {handoff_mode: rejected.handoff_mode}),
      ...(rejected.recovery === undefined ? {} : {recovery: rejected.recovery}),
      ...authoritativeLeaseConflictDiagnostics({
        command: "todo_update",
        goal_id: input.goal_id,
        todo_id: input.todo_id,
        reason_code: rejected.code,
        todo: target.todo,
        lease: currentLease,
        provider_revision: head.provider_revision,
        now: input.now,
        actor_agent_id: input.actor_agent_id,
        recovery: rejected.recovery,
      }),
    };
  }
  let normalizedInput: NormalizedCoordinationTodoUpdateInput;
  let prepared: ReturnType<typeof prepareUpdatedTodo>;
  try {
    normalizedInput = normalizeTodoUpdateInput(input);
    prepared = prepareUpdatedTodo(target.todo, normalizedInput, head.head);
  }
  catch (error) { return rejection(
    error instanceof EffectRuntimeRequestError
      ? error.code
      : "invalid_coordination_todo_update",
    error instanceof Error ? error.message : "invalid updated Todo"); }
  let {next, changed, clearFields, writtenFields} = prepared;
  let completionValidationRevisionReceipt: JsonObject | null = null;
  if (input.completion_validation_revision !== undefined) {
    try {
      const planned = planCompletionValidationRevision({
        todo: target.todo,
        revision: input.completion_validation_revision,
        actor_agent_id: input.actor_agent_id,
        operation_id: input.operation_id,
        revised_at: input.now.toISOString().replace(/\.\d{3}Z$/u, "Z"),
      });
      next = {
        ...next,
        ...planned.updates,
        last_actor_agent_id: input.actor_agent_id,
        updated_at: input.now.toISOString().replace(/\.\d{3}Z$/u, "Z"),
      };
      completionValidationRevisionReceipt = planned.receipt;
      changed = true;
      clearFields = clearFields.filter(
        (field) => !Object.hasOwn(planned.updates, field),
      );
      writtenFields = [...new Set([...writtenFields, ...Object.keys(planned.updates)])].sort(
        authorityUnicodeCompare,
      );
      canonicalTodoRecord(next, "updated Todo");
    } catch (error) {
      return rejection(
        "invalid_completion_validation_revision",
        error instanceof Error
          ? error.message
          : "invalid completion validation revision",
      );
    }
  }
  let cycle: ReturnType<typeof planMonitorCycleTransition>;
  let deferredCycle: ReturnType<typeof planDeferredLifecycle> | null = null;
  let blockedCycle: ReturnType<typeof planBlockedLifecycleTransition> | null = null;
  let workRequirements: ReturnType<typeof planWorkRequirementsRevision> | null = null;
  try {
    cycle = planMonitorCycleTransition({goal_id: input.goal_id, before: target.todo, after: next,
      lease: target.leases.get(input.todo_id), handoff_mode: head.head.handoff_mode, now: input.now});
    if ((head.head.handoff_mode === "hard_lease" || target.leases.has(input.todo_id)) &&
        (isDeferredReopen(normalizedInput, target.todo) || isOwnerDeferral(normalizedInput, target.todo))) {
      deferredCycle = planDeferredLifecycle({goal_id: input.goal_id, before: target.todo, after: next,
        lease: target.leases.get(input.todo_id), now: input.now});
    }
    if (head.head.handoff_mode === "hard_lease" &&
        isBlockedLifecycleTransition(normalizedInput, target.todo)) {
      blockedCycle = planBlockedLifecycleTransition({goal_id: input.goal_id, before: target.todo, after: next,
        lease: target.leases.get(input.todo_id), now: input.now});
    }
    if (head.head.handoff_mode === "hard_lease" && isOwnerWorkRequirementsRevision(target.todo, normalizedInput)) {
      workRequirements = planWorkRequirementsRevision({goal_id: input.goal_id, before: target.todo, after: next,
        lease: target.leases.get(input.todo_id), now: input.now});
    }
  } catch (error) {
    return failure(
      "invalid_coordination_projection",
      error instanceof Error ? error.message : "invalid retained lease",
      error instanceof EffectRuntimeRequestError
        ? "decision_rejection"
        : "protocol_failure",
    );
  }
  const deferredTransition = deferredCycle?.transition == null ? {} : {
    [isOwnerDeferral(normalizedInput, target.todo)
      ? "deferred_transition"
      : "deferred_resume_transition"]: deferredCycle.transition,
  };
  const workRequirementsTransition = workRequirements?.transition == null ? {} : {
    work_requirements_transition: workRequirements.transition,
  };
  if (claimReference !== undefined && target.todo.status === "open" && next.status === "open" &&
      input.lease_idempotency_key != null &&
      ![...cycle.mutations, ...(deferredCycle?.mutations ?? []), ...(blockedCycle?.mutations ?? []),
        ...(workRequirements?.mutations ?? [])].some(m => m.kind === "lease_upsert")) {
    try { nextLease = maintainClaimExecution(head.head, input, canonicalTaskLease(target.leases.get(input.todo_id)!, input.goal_id, input.todo_id)); }
    catch (error) { return rejection("claim_execution_unavailable", error instanceof Error ? error.message : "Task execution maintenance rejected"); }
  }
  const todoChanged = changed;
  changed ||= nextLease !== null;
  const commit: AuthorityStoreCommit = changed ? prepareCoordinationProjectionCommit({
    goal_id: input.goal_id, operation_id: input.operation_id,
    expected_provider_revision: head.provider_revision, projection: head.head,
    mutations: [...(todoChanged ? [{kind: "todo_upsert" as const, todo: next, clear_fields: clearFields}] : []),
      ...(nextLease ? [{kind: "lease_upsert" as const, lease: nextLease}] : []),
      ...cycle.mutations, ...(deferredCycle?.mutations ?? []), ...(blockedCycle?.mutations ?? []),
      ...(workRequirements?.mutations ?? [])],
  }) : {operation_id: input.operation_id,
    expected_provider_revision: head.provider_revision, next_projection: head.head,
    events: [], receipts: []};
  // Planning can assign a claim too. Admit that assignment against the full
  // candidate head so a simultaneous semantic edit cannot retain stale approval.
  if (input.planning_intent?.claimed_by != null) {
    const acceptance = acceptanceWorkGuard(commit.next_projection, input.goal_id, input.todo_id);
    if (acceptance !== null && !acceptance.allowed) {
      return {...rejection(String(acceptance.reason_code), `${String(acceptance.reason)} Inspect Goal acceptance and ask the owner to configure or rebind this Todo.`),
        goal_acceptance_guard: acceptance};
    }
  }
  // The provider CAS covers Todo/lease state. Registry configuration is a
  // separate source witness, not part of a distributed transaction.
  if (!await authoritySourcesCurrent()) return sourceChanged();
  if (input.dry_run) {
    if (input.active_goal_registry_path !== undefined &&
        !(await isRegistryGoalActive(input.active_goal_registry_path, input.goal_id))) {
      return rejection("goal_stopped", "Goal is stopped; cannot mutate Todo");
    }
    return {schema_version: COORDINATION_TODO_UPDATE_RESULT_SCHEMA,
      status: changed ? "planned" : "no_change", changed, todo_id: input.todo_id,
      provider_revision: head.provider_revision, cursor: head.cursor, dry_run: true,
      ...(prepared.monitorTransition ? {monitor_poll_transition: prepared.monitorTransition} : {}),
      ...(completionValidationRevisionReceipt === null ? {} :
        {completion_validation_revision: completionValidationRevisionReceipt}),
      ...(cycle.transition === null ? {} : {monitor_lifecycle_transition: cycle.transition}),
      ...deferredTransition,
      ...workRequirementsTransition,
      ...(blockedCycle?.transition == null ? {} : {blocked_lifecycle_transition: blockedCycle.transition})};
  }
  commit.receipts = [{schema_version: COORDINATION_TODO_UPDATE_RECEIPT_SCHEMA,
    operation_id: input.operation_id, goal_id: input.goal_id,
    todo_id: input.todo_id, request_sha256: requestSha, changed,
    written_fields: writtenFields,
    ...(prepared.monitorTransition ? {monitor_poll_transition: prepared.monitorTransition} : {}),
    ...(completionValidationRevisionReceipt === null ? {} :
      {completion_validation_revision: completionValidationRevisionReceipt}),
    ...(cycle.transition === null ? {} : {monitor_lifecycle_transition: cycle.transition}),
    ...deferredTransition,
    ...workRequirementsTransition,
    ...(blockedCycle?.transition == null ? {} : {blocked_lifecycle_transition: blockedCycle.transition})}];
  const commitResult = async (): Promise<CoordinationTodoUpdateResult> => {
    const result = await receipt.commit(store, commit);
    if (result.status !== "conflict") return result;
    let latestTodo: JsonObject | undefined = target.todo;
    let latestLease: JsonObject | undefined = currentLease;
    let latestRevision: string = head.provider_revision;
    try {
      const reloaded = await store.loadAuthority();
      if (reloaded.status === "loaded") {
        latestRevision = reloaded.provider_revision;
        const projection = indexCoordinationProjection(reloaded.head, input.goal_id);
        latestTodo = projection.todos.get(input.todo_id);
        latestLease = projection.leases.get(input.todo_id);
      }
    } catch {
      // Keep the conflict result even if reload fails.
    }
    return {
      ...result,
      ...authoritativeLeaseConflictDiagnostics({
        command: "todo_update",
        goal_id: input.goal_id,
        todo_id: input.todo_id,
        reason_code: String(result.reason_code ?? result.conflict_kind ?? "provider_revision_mismatch"),
        todo: latestTodo,
        lease: latestLease,
        provider_revision: latestRevision,
        now: input.now,
        actor_agent_id: input.actor_agent_id,
      }),
    };
  };
  if (input.active_goal_registry_path === undefined) {
    return await commitResult();
  }
  const activeGoalRegistryPath = input.active_goal_registry_path;
  return await withFileMutationLock(activeGoalRegistryPath, async () => {
    if (!await authoritySourcesCurrent()) return sourceChanged();
    if (!(await isRegistryGoalActive(activeGoalRegistryPath, input.goal_id))) {
      return rejection("goal_stopped", "Goal is stopped; cannot mutate Todo");
    }
    return await commitResult();
  });
}
