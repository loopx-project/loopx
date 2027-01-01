/** Dependent effects of an admitted User completion over one complete snapshot.
 * This plan grants no authority. Callers commit it with the source completion,
 * under their existing lock/CAS; replay returns the original transaction receipt.
 */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireBoolean, requireJsonObject, requireStringLiteral} from "../runtime_decode.ts";
import {decisionScopeCovers} from "./decision_scope.ts";
import {normalizeTodoDecisionScope, normalizeTodoRequiredDecisionScopes} from "./decision_metadata.ts";
import type {DecisionOutcome, ResumeState} from "./user_completion_types.ts";
import {TODO_DECISION_SCOPE_OUTCOME_SCHEMA_VERSION} from "./user_completion_types.ts";

interface ResumeReceipt extends JsonObject { readonly state: ResumeState; }

export interface UserCompletionPlan extends JsonObject {
  readonly updates: JsonObject;
  readonly unblock_resume: ResumeReceipt | null;
  readonly decision_scope_resolution: JsonObject | null;
}
export const isInactiveUserCompletionTarget = (todo: JsonObject): boolean => todo.archive_state === "archive" ||
  todo.done === true || todo.superseded_by != null || !["open", "blocked"].includes(String(todo.status || "open"));

export type UserBlockerStatus = "open" | "blocked" | "deferred" | "done" | "other";
export interface UserBlockerObservation {
  archived: boolean;
  status: UserBlockerStatus;
  doneFlag: boolean;
  superseded: boolean;
}

// Deferred User work still needs an explicit decision, even with a legacy done flag.
export function classifyUserBlockerAvailable(o: UserBlockerObservation): boolean {
  return !o.archived && !o.superseded &&
    (o.status === "deferred" || (!o.doneFlag && (o.status === "open" || o.status === "blocked")));
}

export function isUnavailableUserBlocker(todo: JsonObject): boolean {
  const status = String(todo.status || "open");
  return !classifyUserBlockerAvailable({archived: todo.archive_state === "archive",
    status: status === "open" || status === "blocked" || status === "deferred" || status === "done" ? status : "other",
    doneFlag: todo.done === true, superseded: todo.superseded_by != null});
}

export type UserCompletionSourceKind = "user_gate" | "user_action" | "other";
type SourceState = "ineligible" | "gate_approve" | "gate_reject" | "gate_cancel" | "action_complete" | "action_cancel";
type TargetState = "missing" | "inactive" | "open" | "blocked_ordinary" | "blocked_blocker";

export function classifyUserCompletionSource(kind: UserCompletionSourceKind, available: boolean,
  hasTargetLink: boolean, outcome: DecisionOutcome | null): SourceState {
  if (!available || !hasTargetLink) return "ineligible";
  if (kind === "user_gate" && outcome !== null) return `gate_${outcome}`;
  if (kind === "user_action" && outcome === null) return "action_complete";
  if (kind === "user_action" && outcome === "cancel") return "action_cancel";
  return "ineligible";
}

export interface UserCompletionFollowthroughObservation {
  sourceState: SourceState;
  targetState: TargetState;
  hasGateScope: boolean;
  hasOtherActiveUserBlocker: boolean;
  hasRemainingRequirementsOrRejection: boolean;
}
export type UserCompletionFollowthroughAction = Exclude<ResumeState, "decision_rejected" | "decision_cancelled"> |
  "noop" | "decision_cancelled_noop" | "record_gate_rejection" | "record_gate_cancellation";

export function classifyUserCompletionFollowthrough(o: UserCompletionFollowthroughObservation): UserCompletionFollowthroughAction {
  const {sourceState, targetState} = o;
  if (sourceState === "ineligible") return "noop";
  if (sourceState === "action_cancel") return "decision_cancelled_noop";
  const negative = sourceState === "gate_reject" || sourceState === "gate_cancel";
  if (targetState === "missing") return negative ? "target_or_decision_scope_not_found" : "target_not_found";
  if (targetState === "inactive") return "target_not_active";
  if (negative) {
    if (!o.hasGateScope) return "target_or_decision_scope_not_found";
    return sourceState === "gate_reject" ? "record_gate_rejection" : "record_gate_cancellation";
  }
  if (targetState === "open") return "target_not_blocked";
  if (targetState === "blocked_blocker") return "explicit_blocker_repair_required";
  if (o.hasOtherActiveUserBlocker) return "other_user_blockers_active";
  return o.hasRemainingRequirementsOrRejection ? "decision_requirements_remaining" : "resumed";
}

/** Shared outcome semantics with each caller's existing presence contract.
 * Native Gate closure may omit a decision; the legacy explicit bridge cannot.
 */
export function requireCompletionDecisionOutcome(
  source: JsonObject, outcome: DecisionOutcome | null, materialized = true, gateOutcomeRequired = false,
): DecisionOutcome | null {
  if (source.role !== "user" || source.task_class !== "user_gate") {
    if (outcome !== null && !(source.role === "user" &&
        source.task_class === "user_action" && outcome === "cancel")) {
      throw new EffectRuntimeRequestError("decision_outcome is only valid when completing a user_gate or cancelling a user_action");
    }
    return outcome;
  }
  if (outcome === null) {
    if (gateOutcomeRequired) throw new EffectRuntimeRequestError("user_gate completion requires decision_outcome=approve, reject, or cancel");
    return null;
  }
  if (!materialized) throw new EffectRuntimeRequestError("event-projected user_gate completion must first materialize the gate in active state so its decision outcome is durable");
  return outcome;
}

export function planUserCompletion(
  source: JsonObject, todos: readonly JsonObject[], outcome: DecisionOutcome | null,
): UserCompletionPlan {
  const empty: UserCompletionPlan = {updates: {}, unblock_resume: null, decision_scope_resolution: null};
  const id = source.unblocks_todo_id;
  const kind = source.role === "user" && (source.task_class === "user_gate" || source.task_class === "user_action")
    ? source.task_class : "other";
  const sourceState = classifyUserCompletionSource(kind, !isUnavailableUserBlocker(source), typeof id === "string", outcome);
  const needsTarget = sourceState !== "ineligible" && sourceState !== "action_cancel";
  const target = needsTarget ? todos.find(row => row.todo_id === id && row.role === "agent" && row.archive_state !== "archive") : undefined;
  const scope = needsTarget && kind === "user_gate" ? normalizeTodoDecisionScope(source.decision_scope) : null;
  const active = target && !isInactiveUserCompletionTarget(target) ? target : undefined;
  const status = String(active?.status || "open");
  const targetState = !target ? "missing" : !active ? "inactive" : status !== "blocked" ? "open" :
    active.task_class === "blocker" ? "blocked_blocker" : "blocked_ordinary";
  const requirements = normalizeTodoRequiredDecisionScopes(active?.required_decision_scopes) ?? [];
  const rawOutcomes = active?.decision_scope_outcomes ?? [];
  if (!Array.isArray(rawOutcomes)) throw new TypeError("decision_scope_outcomes must be an array");
  const outcomes = rawOutcomes.map(item => requireJsonObject(item, "decision scope outcome"));
  const approval = sourceState === "gate_approve" ? scope : null;
  const resolved = approval ? requirements.filter(item => decisionScopeCovers(approval, item)) : [];
  const remaining = requirements.filter(item => !resolved.includes(item));
  const remainingOutcomes = approval ? outcomes.filter(item => !decisionScopeCovers(approval, item.decision_scope)) : outcomes;
  const canResume = sourceState === "gate_approve" || sourceState === "action_complete";
  const blockers = canResume && targetState === "blocked_ordinary" ? todos.filter(row => row.role === "user" &&
    row.todo_id !== source.todo_id && row.unblocks_todo_id === id && !isUnavailableUserBlocker(row)) : [];
  const action = classifyUserCompletionFollowthrough({sourceState, targetState, hasGateScope: scope !== null,
    hasOtherActiveUserBlocker: blockers.length > 0, hasRemainingRequirementsOrRejection: remaining.length > 0 ||
      remainingOutcomes.some(item => item.outcome === "reject" || item.outcome === "cancel")});

  const base = {schema_version: "todo_unblock_resume_v0", source_todo_id: source.todo_id,
    target_todo_id: id, changed: false};
  if (action === "noop") return empty;
  if (action === "decision_cancelled_noop") return {...empty, unblock_resume: {...base, state: "decision_cancelled"}};
  if (action === "target_not_found" || action === "target_or_decision_scope_not_found")
    return {...empty, unblock_resume: {...base, state: action}};
  if (action === "target_not_active") return {...empty, unblock_resume: {...base, state: action, status: target?.status}};
  if (action === "record_gate_rejection" || action === "record_gate_cancellation") {
    const recorded = {schema_version: TODO_DECISION_SCOPE_OUTCOME_SCHEMA_VERSION, outcome,
      decision_scope: scope, source_todo_id: source.todo_id};
    // Match the legacy codec: the newest decision replaces the same exact
    // scope in place, while independent scopes retain their order and evidence.
    const previous = outcomes.findIndex(item => decisionScopeCovers(scope, item.decision_scope) &&
      decisionScopeCovers(item.decision_scope, scope));
    const nextOutcomes = [...outcomes];
    if (previous < 0) nextOutcomes.push(recorded);
    else nextOutcomes[previous] = recorded;
    return {updates: {status: "blocked", decision_scope_outcomes: nextOutcomes},
      decision_scope_resolution: null, unblock_resume: {...base, changed: true, status: "blocked",
        state: action === "record_gate_rejection" ? "decision_rejected" : "decision_cancelled"}};
  }
  const updates: JsonObject = {};
  let resolution: JsonObject | null = null;
  if (resolved.length || remainingOutcomes.length !== outcomes.length) {
    updates.decision_scope_outcomes = remainingOutcomes;
  }
  if (resolved.length) {
    updates.required_decision_scopes = remaining;
    resolution = {schema_version: "todo_decision_scope_resolution_v0", state: "resolved",
      source_todo_id: source.todo_id, target_todo_id: id, decision_scope: scope,
      resolved_required_decision_scopes: resolved, remaining_required_decision_scopes: remaining,
      changed: true, target_status: status};
  }
  const resume: ResumeReceipt = {...base, previous_status: status, status, state: action};
  if (action === "other_user_blockers_active") {
    resume.remaining_user_blocker_todo_ids = [...new Set(blockers.map(row => String(row.todo_id)))].sort();
  }
  if (action === "resumed") {
    updates.status = "open";
    updates.reason = `authorization satisfied by completed user todo ${source.todo_id}`;
    resume.changed = true;
    resume.status = "open";
    if (active?.claimed_by) resume.claimed_by = active.claimed_by;
  }
  return {updates, decision_scope_resolution: resolution, unblock_resume: resume};
}

/** Legacy bridge: transport the whole decision once, not one RPC per scope. */
export function evaluateUserCompletion(value: unknown): UserCompletionPlan {
  const request = requireJsonObject(value, "user completion request");
  if (request.schema_version !== "todo_user_completion_request_v0" || !Array.isArray(request.todos)) {
    throw new TypeError("invalid user completion snapshot");
  }
  const source = requireJsonObject(request.source, "source");
  const outcome = request.decision_outcome == null ? null :
    requireStringLiteral(request.decision_outcome, ["approve", "reject", "cancel"] as const, "decision_outcome");
  requireCompletionDecisionOutcome(source, outcome, request.materialized === undefined
    ? true : requireBoolean(request.materialized, "materialized"), true);
  return planUserCompletion(source, request.todos.map(row => requireJsonObject(row, "todo")), outcome);
}
