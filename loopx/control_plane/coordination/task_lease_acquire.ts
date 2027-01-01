import {authoritativeLeaseConflictDiagnostics} from "./lease_conflict_diagnostics.ts";
import {leaseWorkspace, sameLeaseWorkspace, type LeaseWorkspace} from "../work_items/task_lease_workspace.ts";
/** A lease acquisition is one full-head admission/CAS with a retained receipt.
 * Unlike historical maintenance replay, success here must supply current proof. */
import type {JsonObject} from "../effect_program.ts";
import type {AuthorityStore} from "./authority_store.ts";
import {AuthorityStoreProtocolError, canonicalAuthorityObject, canonicalAuthoritySha256} from "./authority_store_codec.ts";
import {CoordinationCommandReceipt, commandReceiptResult} from "./command_receipt.ts";
import {indexCoordinationProjection, prepareCoordinationProjectionCommit} from "./coordination_projection.ts";
import {canonicalTaskLease} from "./task_lease_state.ts";
import {canonicalWriteScope, comparisonWriteScopes, decideTaskLeaseAcquire, materializeTaskLeaseAcquire} from "../work_items/task_lease_acquire_decision.ts";
import {acquisitionFacts, currentLeaseAcquisitionProof} from "./lease_acquisition_proof.ts";
import {acceptanceWorkGuard} from "../goals/acceptance_contract.ts";
import {goalObjectiveWorkGuard} from "../goals/goal_objective.ts";
import {todoExecutionDependencyRejection} from "./todo_execution_dependency.ts";
import {normalizeGoalId, normalizeTodoId, normalizeOwner, normalizeIdempotencyKey,
  requireWriteScopes, normalizeTtl, leaseEpoch, leaseVersion, leaseIsActive,
  TaskLeaseAcquireError} from "../work_items/task_lease_acquire.ts";

export interface CanonicalTaskLeaseAcquireInput {
  goal_id: string; todo_id: string; owner: string; idempotency_key: string;
  expected_version: number | null; ttl_seconds: number | null;
  bound_turn_instance_id?: string;
  write_workspace?: LeaseWorkspace | null;
  write_worktree?: string | null;
  write_scopes: readonly string[]; registered_agents: readonly string[]; now: Date;
}

export function leaseAcquireOperationId({goal_id, todo_id, owner, idempotency_key}:
  Pick<CanonicalTaskLeaseAcquireInput, "goal_id" | "todo_id" | "owner" | "idempotency_key">): string {
  return `lease-acquire:${canonicalAuthoritySha256({goal_id, todo_id, owner, idempotency_key})}`;
}

export async function executeCanonicalTaskLeaseAcquire(store: AuthorityStore, raw: CanonicalTaskLeaseAcquireInput,
  beforeCommit?: (lease: JsonObject) => Promise<void>): Promise<JsonObject> {
  const schema = "loopx_canonical_task_lease_acquire_result_v0";
  const failed = (code: string, reason: string, detail: JsonObject = {}): JsonObject & {schema_version: typeof schema} =>
    ({schema_version: schema, status: "failed", changed: false, reason_code: code, reason, failure_stage: "validation", ...detail});
  let input: CanonicalTaskLeaseAcquireInput & {ttl_seconds: number};
  try {
    input = {...raw, goal_id: normalizeGoalId(raw.goal_id), todo_id: normalizeTodoId(raw.todo_id),
      owner: normalizeOwner(raw.owner), idempotency_key: normalizeIdempotencyKey(raw.idempotency_key),
      write_workspace: leaseWorkspace(raw.write_workspace),
      write_scopes: requireWriteScopes(raw.write_scopes), ttl_seconds: normalizeTtl(raw.ttl_seconds),
      registered_agents: raw.registered_agents.map(normalizeOwner)};
    if (input.expected_version !== null && (!Number.isSafeInteger(input.expected_version) || input.expected_version < 0)) {
      return failed("invalid_expected_version", "expected lease version must be a non-negative safe integer");
    }
    if (!(input.now instanceof Date) || !Number.isFinite(input.now.valueOf())) return failed("invalid_clock", "lease acquire requires a valid clock");
  } catch (error) {
    return failed(error instanceof TaskLeaseAcquireError ? error.code : "invalid_canonical_acquire_request",
      error instanceof Error ? error.message : "invalid canonical lease acquire");
  }
  const identityFields = {goal_id: input.goal_id, todo_id: input.todo_id, owner: input.owner, idempotency_key: input.idempotency_key};
  const identity = {schema_version: "loopx_canonical_task_lease_acquire_receipt_v0",
    operation_id: leaseAcquireOperationId(input), goal_id: input.goal_id,
    request_sha256: canonicalAuthoritySha256({...identityFields, expected_version: input.expected_version,
      ...(input.bound_turn_instance_id ? {bound_turn_instance_id: input.bound_turn_instance_id} : {}),
      ...(input.write_workspace ? {write_workspace: input.write_workspace} : {}),
      ttl_seconds: input.ttl_seconds, write_scopes: [...input.write_scopes].sort()})};
  const receipt = new CoordinationCommandReceipt({result_schema: schema, identity, failure: failed,
    decode(original) {
      const payload = commandReceiptResult(original);
      const lease = canonicalTaskLease(canonicalAuthorityObject(payload.fields.lease, "acquire receipt lease"), input.goal_id, input.todo_id);
      const retainedScopes = (lease.write_scopes ?? []) as string[];
      if (retainedScopes.some(scope => canonicalWriteScope(scope) === null)) {
        throw new AuthorityStoreProtocolError("acquire receipt contains an invalid write scope");
      }
      const scopes = comparisonWriteScopes(retainedScopes).sort();
      if (lease.bound_turn_instance_id !== input.bound_turn_instance_id
          || !sameLeaseWorkspace(lease.write_workspace, input.write_workspace) || JSON.stringify(scopes) !== JSON.stringify(comparisonWriteScopes(input.write_scopes).sort()) ||
          (lease.acquire_ttl_seconds != null && lease.acquire_ttl_seconds !== input.ttl_seconds) ||
          (input.expected_version !== null && leaseVersion(lease) !== input.expected_version + (payload.changed ? 1 : 0))) {
        throw new AuthorityStoreProtocolError("acquire receipt does not match its original parameters");
      }
      if (lease.owner !== input.owner || lease.idempotency_key !== input.idempotency_key || lease.status !== "active" ||
          leaseVersion(lease) < 1 || leaseEpoch(lease) < 1 || !leaseIsActive(lease, new Date(String(lease.acquired_at)))) {
        throw new AuthorityStoreProtocolError("acquire receipt does not match its execution identity");
      }
      return {...payload, fields: {...payload.fields, operation_id: identity.operation_id}};
    }});

  const currentProof = (result: JsonObject & {schema_version: typeof schema}) =>
    currentLeaseAcquisitionProof(store, {...input, operation_id: identity.operation_id}, result, failed);

  let committed = false;
  try {
    const replay = await receipt.read(store);
    if (replay !== null) return await currentProof(replay);
    const observation = await receipt.observe(store);
    if (observation.kind === "receipt") return await currentProof(observation.result);
    const {head, facts, mode} = acquisitionFacts(observation.authority, input);
    if (head.status !== "loaded" || facts === null) return failed("canonical_lease_authority_unavailable",
      "canonical lease authority is unavailable; restore the selected provider before retrying", {...head});
    const index = indexCoordinationProjection(head.head, input.goal_id);
    const writeWorktree = typeof input.write_worktree === "string" && input.write_worktree.trim().length > 0
      ? input.write_worktree
      : null;
    const diagnostics = (code: string, ownConflictingTodoId?: string | null) =>
      authoritativeLeaseConflictDiagnostics({
        command: "task_lease_acquire",
        goal_id: input.goal_id,
        todo_id: input.todo_id,
        reason_code: code,
        todo: index.todos.get(input.todo_id),
        lease: index.leases.get(input.todo_id),
        provider_revision: head.provider_revision,
        now: input.now,
        owner: input.owner,
        idempotency_key: input.idempotency_key,
        ttl_seconds: input.ttl_seconds,
        acquire_request_context: {
          write_scopes: input.write_scopes,
          write_worktree: writeWorktree,
          write_workspace_bound: input.write_workspace != null,
          ttl_seconds: input.ttl_seconds,
        },
        own_conflicting_todo_id: ownConflictingTodoId,
      });
    const decision = decideTaskLeaseAcquire({handoff_mode: mode!, registered_agents: input.registered_agents,
      ...facts, command: input});
    if (decision.outcome === "rejected" || decision.outcome === "conflict") {
      const conflictLeases = decision.conflict_indexes.map(i => facts.other_leases[i]);
      const ownConflicts = conflictLeases.filter(lease => lease.owner === input.owner);
      const foreignConflictCount = conflictLeases.length - ownConflicts.length;
      const ownConflict = ownConflicts.length === 1 ? ownConflicts[0] : null;
      const ownConflictLease = ownConflict === null ? null : canonicalTaskLease(
        index.leases.get(String(ownConflict.todo_id))!,
        input.goal_id, String(ownConflict.todo_id));
      const ownConflictRecovery = ownConflict === null || ownConflictLease === null ? {} : {
        own_conflicting_lease: {
          todo_id: ownConflict.todo_id,
          owner: ownConflict.owner,
          write_scopes: ownConflict.write_scopes,
          version: leaseVersion(ownConflictLease),
        },
        recovery: {
          action: "inspect_own_conflicting_lease",
          execution_authority_granted: false,
          reason: foreignConflictCount > 0
            ? "Inspect the active lease for your other Todo. Releasing it after execution has stopped will not clear the other listed conflicting holder(s); coordinate shared writes or use an isolated worktree for independent code edits."
            : "Inspect the active lease for your other Todo. Release it only after confirming that execution has stopped; otherwise keep it and use an isolated worktree for independent code edits.",
          inspect: {command: "loopx task-lease inspect", cli_args: ["task-lease", "inspect",
            "--goal-id", input.goal_id, "--todo-id", String(ownConflict.todo_id)]},
          release: {command: "loopx task-lease release", cli_args: ["task-lease", "release",
            "--goal-id", input.goal_id, "--todo-id", String(ownConflict.todo_id),
            "--owner", input.owner, "--idempotency-key", String(ownConflictLease.idempotency_key),
            "--expected-version", String(leaseVersion(ownConflictLease))]},
        },
        ...(foreignConflictCount > 0 ? {foreign_conflict_count: foreignConflictCount} : {}),
      };
      const actualVersion = leaseVersion(facts.current);
      const conflictReason = decision.code === "handoff_mode_retired"
        ? "Legacy ownership cannot grant new execution; release retained leases and review handoff-mode plan-migration/migrate before acquiring again."
        : decision.code === "version_mismatch"
          ? `Lease version mismatch: expected ${input.expected_version}, current authoritative version is ${actualVersion}`
          : decision.code === "todo_lease_conflict" && facts.current
            ? `Todo ${input.todo_id} is actively leased by '${facts.current.owner}' (v${actualVersion}, expires_at=${facts.current.expires_at})`
            : `canonical task lease acquire rejected: ${decision.code}`;
      return failed(decision.code, conflictReason, {
        ...(decision.code === "workspace_lease_conflict" ? {recommended_action:
          "Use an independent Git worktree and acquire with --write-worktree, or release your conflicting lease; two active leases cannot share one physical checkout. Never take over a foreign lease."} : {}),
        handoff_mode: mode, expected_version: input.expected_version, actual_version: actualVersion,
        ...(facts.todo ? {todo_status: facts.todo.status, claimed_by: facts.todo.claimed_by, excluded_agents: [...facts.todo.excluded_agents]} : {}),
        ...ownConflictRecovery,
        ...(conflictLeases.length ? {conflicts: conflictLeases} : {}),
        ...diagnostics(decision.code, ownConflict ? String(ownConflict.todo_id) : null)});
    }
    const objective = decision.outcome === "apply" ? goalObjectiveWorkGuard(head.head, input.owner) : null;
    if (objective !== null) return failed(String(objective.reason_code), String(objective.reason),
      {goal_objective_guard: objective, ...diagnostics(String(objective.reason_code))});
    const acceptance = acceptanceWorkGuard(head.head, input.goal_id, input.todo_id);
    if (acceptance !== null && !acceptance.allowed) {
      return failed(String(acceptance.reason_code), `${String(acceptance.reason)} Inspect Goal acceptance and ask the owner to configure or rebind this Todo.`,
        {goal_acceptance_guard: acceptance, ...diagnostics(String(acceptance.reason_code))});
    }
    const dependency = todoExecutionDependencyRejection(
      index.todos, input.todo_id, input.now);
    if (dependency !== null) return failed(dependency.code, dependency.reason,
      {resume_condition: dependency.condition, ...diagnostics(dependency.code)});
    const changed = decision.outcome === "apply";
    const lease = changed ? {...materializeTaskLeaseAcquire(input, input, decision, input.now),
      ...(input.bound_turn_instance_id ? {bound_turn_instance_id: input.bound_turn_instance_id} : {})} : facts.current;
    if (!lease) throw new AuthorityStoreProtocolError("accepted acquire lacks a lease");
    if (lease.bound_turn_instance_id !== input.bound_turn_instance_id) {
      return failed("idempotency_key_reuse", "an existing lease cannot change its Turn binding");
    }
    const commit = changed ? prepareCoordinationProjectionCommit({goal_id: input.goal_id,
      operation_id: identity.operation_id, expected_provider_revision: head.provider_revision, projection: head.head,
      mutations: [{kind: "lease_upsert", lease}]}) : {operation_id: identity.operation_id,
        expected_provider_revision: head.provider_revision, next_projection: head.head, events: [], receipts: []};
    const overlaps = (decision.overlap_advisory_indexes ?? []).map(i => ({todo_id: facts.other_leases[i].todo_id, owner: facts.other_leases[i].owner ?? null,
      write_scopes: facts.other_leases[i].write_scopes, reason: "independent_worktree_integration_overlap"}));
    commit.receipts = [{...identity, result: {changed, lease, handoff_mode: mode,
      ...(overlaps.length ? {integration_overlap_advisories: overlaps} : {})}}];
    await beforeCommit?.(lease);
    committed = true;
    const result = await receipt.commit(store, commit);
    return await currentProof(result);
  } catch (error) {
    if (committed) return {...failed("canonical_acquire_recovery_required", "acquire may be durable; retry the same request"),
      status: "ambiguous", failure_stage: "durable_writeback", recovery: {operation_id: identity.operation_id, retry_with_same_operation_id: true}};
    return failed(error instanceof TaskLeaseAcquireError ? error.code : "invalid_canonical_acquire_state",
      error instanceof Error ? error.message : "canonical acquisition state is invalid");
  }
}
