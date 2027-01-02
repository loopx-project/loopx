/** Deferred work suspends execution; resuming it requires a fresh grant.
 * Todo status and lease retirement commit through the same provider CAS. */
import type {JsonObject} from "../effect_program.ts";
import type {CoordinationProjectionMutation} from "./coordination_projection.ts";
import type {CoordinationTodoUpdateInput} from "./todo_update_intent.ts";
import {canonicalTaskLease} from "./task_lease_state.ts";
import {leaseIsActive, leaseVersion, leaseEpoch} from "../work_items/task_lease_acquire.ts";
import {ownerAdministrativeRepositoryRejection} from "../work_items/task_lease_repository.ts";
import {releasedTaskLeaseRecord} from "../work_items/task_lease_lifecycle_decision.ts";

const REOPEN_FIELDS = new Set(["status", "clear_resume_when", "reason", "evidence"]);

export function isDeferredReopen(input: CoordinationTodoUpdateInput, todo: JsonObject): boolean {
  const intent = input.planning_intent ?? {};
  return todo.role === "agent" && todo.status === "deferred" &&
    intent.status === "open" && intent.resume_when == null && intent.clear_resume_when !== false &&
    typeof todo.resume_when === "string" && Boolean(todo.resume_when) &&
    Object.keys(input.patch).every(field => field === "note") && input.clear_fields.length === 0 &&
    Object.keys(intent).every(field => REOPEN_FIELDS.has(field));
}

/** The current holder may suspend unchanged work with its live execution proof.
 * Admission validates that proof; this predicate never grants authority. */
export function isOwnerDeferral(input: CoordinationTodoUpdateInput, todo: JsonObject): boolean {
  const intent = input.planning_intent ?? {};
  return todo.role === "agent" && todo.status === "open" && intent.status === "deferred" &&
    typeof intent.resume_when === "string" && Boolean(intent.resume_when.trim()) &&
    typeof intent.reason === "string" && Boolean(intent.reason.trim()) &&
    Object.keys(input.patch).every(field => field === "note") && input.clear_fields.length === 0 &&
    Object.keys(intent).every(field => ["status", "resume_when", "reason", "evidence"].includes(field));
}

export type PauseResumeTransitionKind = "blocked" | "deferred_resume";
export type PauseResumeActorState = "registered" | "unscoped_zero_agent" | "unregistered";
export type PauseResumeLeaseState = "absent" | "released" | "expired" | "active";
export type PauseResumeRejectionCode = "actor_not_registered" | "execution_proof_not_allowed" |
  "lease_repository_divergence" | "active_lease";
export type PauseResumeLeaseAdmissionObservation = {
  kind: PauseResumeTransitionKind; actorState: PauseResumeActorState;
  hasExplicitProof: boolean; proofValidated: boolean; leaseState: PauseResumeLeaseState;
  sameLeaseOwner: boolean; allowCurrentHolder: boolean; repositoryAligned: boolean;
};

export function classifyPauseResumeLeaseAdmission(o: PauseResumeLeaseAdmissionObservation): PauseResumeRejectionCode | null {
  if (o.actorState === "unregistered") return "actor_not_registered";
  if (o.hasExplicitProof && !(o.kind === "blocked" && o.proofValidated)) return "execution_proof_not_allowed";
  if (o.leaseState === "absent") return null;
  if (!o.repositoryAligned) return "lease_repository_divergence";
  if (o.leaseState === "active" && !(o.kind === "blocked" && o.allowCurrentHolder && o.sameLeaseOwner)) {
    return "active_lease";
  }
  return o.actorState === "unscoped_zero_agent" ? "actor_not_registered" : null;
}

export interface PauseResumeLeaseInput {
  goal_id: string; todo_id: string; todo: JsonObject; actor_agent_id: string | null;
  registered_agents: readonly string[]; lease: JsonObject | undefined;
  lease_idempotency_key: string | null; lease_expected_version: number | null;
  now: Date;
}

export function pauseResumeLeaseRejection(input: PauseResumeLeaseInput & {
  kind: PauseResumeTransitionKind; allow_current_holder?: boolean; proof_validated?: boolean;
}): {code: string; reason: string} | null {
  const {kind, actor_agent_id: actor, registered_agents: agents} = input;
  const observation: PauseResumeLeaseAdmissionObservation = {
    kind, actorState: agents.length === 0 && actor === null ? "unscoped_zero_agent" :
      actor !== null && agents.includes(actor) ? "registered" : "unregistered",
    hasExplicitProof: input.lease_idempotency_key !== null || input.lease_expected_version !== null,
    proofValidated: input.proof_validated === true, allowCurrentHolder: input.allow_current_holder === true,
    leaseState: "absent", sameLeaseOwner: false, repositoryAligned: true,
  };
  // Resolve actor and proof gates before decoding any retained execution history.
  let code = classifyPauseResumeLeaseAdmission(observation);
  if (code === null && input.lease !== undefined) {
    const lease = canonicalTaskLease(input.lease, input.goal_id, input.todo_id);
    code = classifyPauseResumeLeaseAdmission({...observation, sameLeaseOwner: lease.owner === actor,
      leaseState: leaseIsActive(lease, input.now) ? "active" : lease.status === "released" ? "released" : "expired",
      repositoryAligned: ownerAdministrativeRepositoryRejection(input.todo, lease, actor) === null});
  }
  const blocked = kind === "blocked";
  const label = blocked ? "Blocked lifecycle transition" : "Deferred resume";
  switch (code) {
    case null: return null;
    case "actor_not_registered":
      return {code, reason: label + (observation.actorState === "unscoped_zero_agent"
        ? " with retained lease history requires a registered actor" : " requires a registered actor")};
    case "lease_repository_divergence":
      return {code, reason: "Lifecycle change must preserve the execution repository"};
    case "execution_proof_not_allowed":
      return {code: blocked ? "blocked_lifecycle_execution_proof_not_allowed" : "deferred_resume_execution_proof_not_allowed",
        reason: label + " does not consume an old execution lease"};
    case "active_lease":
      return {code: blocked ? "blocked_lifecycle_active_lease" : "deferred_resume_active_lease", reason: blocked
        ? "A different or divergent execution still holds this Todo; its holder must release before this lifecycle change"
        : "Release the active execution lease before resuming deferred work"};
  }
}

export function deferredReopenRejection(input: PauseResumeLeaseInput) {
  return pauseResumeLeaseRejection({...input, kind: "deferred_resume"});
}

/** Admission has verified a live owner proof for suspension, or absence of a
 * live holder for reopening. The next execution must acquire a fresh lease. */
export function planDeferredLifecycle(input: {
  goal_id: string; before: JsonObject; after: JsonObject;
  lease: JsonObject | undefined; now: Date;
}): {mutations: CoordinationProjectionMutation[]; transition: JsonObject | null} {
  const deferring = input.before.status === "open" && input.after.status === "deferred";
  if ((!deferring && !(input.before.status === "deferred" && input.after.status === "open")) ||
      input.before.role !== "agent") return {mutations: [], transition: null};
  const lease = input.lease === undefined ? null :
    canonicalTaskLease(input.lease, input.goal_id, String(input.before.todo_id));
  const retiring = lease !== null && lease.status !== "released";
  return {
    mutations: retiring ? [{kind: "lease_upsert", lease: releasedTaskLeaseRecord(lease, input.now)}] : [],
    transition: {kind: deferring ? "todo_deferred" : "deferred_resumed", execution_authority_granted: false,
      lease_retirement: lease === null ? "absent" : retiring ? "released" : "already_released",
      next_execution: deferring ? "wait_then_acquire_fresh_lease" : "acquire_fresh_lease",
      ...(lease === null ? {} : {retired_lease_version: leaseVersion(lease),
        retired_lease_epoch: leaseEpoch(lease)})},
  };
}
