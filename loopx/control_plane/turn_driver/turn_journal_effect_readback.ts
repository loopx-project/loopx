import { ACTION_PORTFOLIO_SELECTION_RESULT_SCHEMA } from "../coordination/coordination_state_contract.generated.ts";
import { isDeepStrictEqual } from "node:util";
import { turnStartHookMutation } from "../capability_hooks.ts";
import { blockedCloseout } from "./blocked_closeout.ts";
/** Lower-bound observations of the original Turn, never new execution effects. */
export interface RecordedTurnEffects {
  host_invoked: boolean | null;
  state_written: boolean | null;
  quota_spent: boolean | null;
  scheduler_acknowledged: boolean | null;
}

type JsonObject = Record<string, unknown>;

function object(value: unknown): JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as JsonObject : {};
}

export function selectedOriginalTask(todo: unknown, original: JsonObject): boolean {
  const selection = object(original.agent_selection);
  return typeof todo === "string" && !!todo.trim()
    && selection.host_invoked === true && selection.todo_id === todo;
}

/** Reconcile the request, the pre-execution choice and the actual journal
 * binding. A revision digest alone does not bind a choice to a Todo key. */
export function matchesOriginalTask(
  todo: unknown, request: JsonObject, original: JsonObject, automatic: unknown, journalSelection?: unknown,
): boolean {
  if (typeof todo !== "string" || !todo.trim()) return false;
  if (Object.hasOwn(request, "advancement_choices")) {
    if (request.todo_id !== null || !Object.hasOwn(object(request.advancement_choices), todo)) return false;
    if (journalSelection === undefined) return selectedOriginalTask(todo, original);
    // Only a settled automatic replay can use the pre-dispatch Quota
    // qualification. A surviving selector receipt must agree with it.
    const choice = object(journalSelection);
    return automatic === true && choice.schema_version === ACTION_PORTFOLIO_SELECTION_RESULT_SCHEMA
      && choice.state === "qualified" && choice.requested_todo_id === todo
      && object(choice.selected_todo).todo_id === todo
      && (!Object.hasOwn(original, "agent_selection") || selectedOriginalTask(todo, original));
  }
  if (Object.hasOwn(original, "agent_selection") && !selectedOriginalTask(todo, original)) return false;
  // A manual single Turn can leave the choice to the Turn planner.
  return request.todo_id === todo || (request.todo_id === null && automatic !== true);
}

function pendingHostStart(observation: JsonObject, invoked: false | null): boolean {
  return observation.journal_status === "in_progress" && observation.journal_consistent === true
    && isDeepStrictEqual(observation.completed_phases, [])
    && object(observation.recovery_decision).resume_from === "host_execute"
    && isDeepStrictEqual(observation.recorded_effects, {host_invoked: invoked, state_written: false,
      quota_spent: false, scheduler_acknowledged: false});
}

/** An unresolved first launch cannot by itself authorize another execution. */
export function unresolvedHostStart(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  return pendingHostStart(observation, null) && decision.action === "blocked" && decision.reason === "host_outcome_unknown"
    && decision.can_continue === false && decision.reinvoke_host === false;
}

/** The journal explicitly permits execution before the first host attempt. */
export function unstartedHost(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  return pendingHostStart(observation, false) && decision.action === "continue" && decision.reason === "resume_in_progress"
    && decision.can_continue === true && decision.reinvoke_host === true;
}

export function reachedWriteback(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  const recorded = object(observation.recorded_effects);
  return observation.journal_consistent === true && decision.reinvoke_host === false
    && decision.resume_from === "durable_writeback" && recorded.host_invoked === true
    && recorded.quota_spent === false && recorded.scheduler_acknowledged === false
    && isDeepStrictEqual(observation.completed_phases, ["host_execute", "typed_result", "validation"]);
}

export function interruptedInvocation(original: JsonObject): boolean {
  return original.mode === "run_once" && original.effects_scope === "current_invocation"
    && !["receipt", "status", "result_kind", "quota_slot_spend_count", "replayed", "settlement_result",
         "dry_run", "execution_mode"].some(key => Object.hasOwn(original, key));
}

function beforePreparation(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  return observation.journal_status === "in_progress" && decision.action === "continue"
    && decision.can_continue === true && decision.reason === "resume_in_progress";
}

export function beforeValidation(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  return beforePreparation(observation) && observation.journal_consistent === true
    && decision.reinvoke_host === false && decision.resume_from === "validation" && decision.retry_failed === false
    && isDeepStrictEqual(observation.completed_phases, ["host_execute", "typed_result"])
    && isDeepStrictEqual(observation.recorded_effects, {
      host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false,
    });
}

/** The host result survived, but the caller lost the checkpoint acknowledgement.
 * This observation alone grants neither another launch nor a settlement. */
export function interruptedTaskValidation(result: JsonObject): boolean {
  const observed = object(result.journal_observation);
  return result.error_code == null && interruptedInvocation(result) && interruptedInvocationEffects(result)
    && !("agent_selection" in result || "host_failure" in result || "scheduler" in result)
    && observed.scope === "original_turn" && observed.status === "observed" && beforeValidation(observed);
}

export function beforeWriteback(observation: JsonObject): boolean {
  return beforePreparation(observation) && reachedWriteback(observation)
    && object(observation.recorded_effects).state_written === false;
}

/** A Goal authority check stopped a validated Turn before its first effect.
 * Quota and the original Goal lifetime still have to admit the write. */
export function interruptedTurnWrite(result: JsonObject, observation: JsonObject): boolean {
  const effects = object(result.effects);
  return interruptedInvocation(result)
    && (result.error_code === "stale_goal_authority" || result.error_code === "goal_authority_unavailable")
    && beforeWriteback(observation)
    && observation.scope === "original_turn" && observation.status === "observed" && effects.host_invoked === true
    && effects.quota_spent === false && effects.scheduler_acknowledged === false
    && typeof effects.state_written === "boolean" && effects.state_written === turnStartHookMutation(result, true);
}

export function preparedWriteback(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  return observation.journal_status === "in_progress" && reachedWriteback(observation)
    && decision.action === "continue" && decision.can_continue === true && decision.reason === "resolve_prepared_effect"
    && object(observation.recorded_effects).state_written === null;
}

export function recoverableWrite(
  facts: JsonObject, effectId: string, {unprepared = false, allowReceipt = false, completed = false} = {},
): boolean {
  // A prepared write can lose its acknowledgement on either side of the
  // refresh event. Only Quota can confirm delivery with the original debit due.
  const receiptOnly = allowReceipt && facts.pending_writeback === false;
  const effects = object(facts.observed_effects);
  const delivered = receiptOnly && effects.state === "spend_required";
  // Quota matched the event to this Goal, Agent, Turn and effect. Only a
  // completed Todo can owe refresh before there is a corresponding Run.
  const completion = object(effects.completion);
  if (completed && (!receiptOnly || completion.event_kind !== "todo_complete" || completion.status !== "completed"
      || completion.todo_id !== object(facts.identity).todo_id
      || object(completion.details).settlement_effect_id !== effectId)) return false;
  const needsRun = receiptOnly && !(completed && effects.state === "writeback_required");
  const attempt = object(facts.writeback_attempt);
  return (unprepared || (attempt?.status === "prepared" && attempt.effect_ref === effectId + "#durable_writeback"))
    && isDeepStrictEqual(facts.observed_effects, {
      state: delivered ? "spend_required" : needsRun ? "writeback_receipt_required" : "writeback_required",
      writeback: delivered ? null : "writeback_missing", spend: "receipt_missing", recorded: false,
      completion: completed ? completion : null, refresh: delivered, pending_spend: delivered,
      phase: receiptOnly ? "settlement_pending" : "open",
      run: needsRun ? {settlement_identity: facts.identity} : null,
    });
}

export function unpreparedWrite(result: JsonObject, inspection: JsonObject, facts: JsonObject): boolean {
  return interruptedTurnWrite(result, object(result.journal_observation)) && beforeWriteback(inspection)
    && inspection.last_recovery === null && facts.writeback_attempt === null;
}

/** Only a confirmed local start hook can explain a write in an otherwise
 * unknown invocation. The journal independently proves the remaining phase. */
export function interruptedInvocationEffects(result: JsonObject): boolean {
  const hook = turnStartHookMutation(result, true);
  return hook !== null && isDeepStrictEqual(result.effects, {
    host_invoked: null, state_written: hook ? true : null, quota_spent: null, scheduler_acknowledged: null,
  });
}

export function contendedWriteback(result: JsonObject): boolean {
  return result.error_code === "lock_acquire_timeout" && preparedWriteback(object(result.journal_observation))
    && interruptedInvocationEffects(result);
}

/** Both resuming the original review and considering a changed basis need the
 * same proof that the original validated result has no durable effects. */
export function pendingReviewWrite(result: JsonObject, inspection: JsonObject, facts: JsonObject, effectId: string): boolean {
  const original = object(result.journal_observation);
  const unprepared = unpreparedWrite(result, inspection, facts);
  const contended = contendedWriteback(result) && preparedWriteback(inspection);
  return original.scope === "original_turn" && original.status === "observed"
    && interruptedInvocation(result) && !Object.hasOwn(result, "agent_selection")
    && !Object.hasOwn(result, "host_failure") && !Object.hasOwn(result, "scheduler") && (contended || unprepared)
    && facts.pending_writeback === true && recoverableWrite(facts, effectId, {unprepared});
}

export function reachedSpend(observation: JsonObject): boolean {
  const recorded = object(observation.recorded_effects);
  const decision = object(observation.recovery_decision);
  return observation.journal_consistent === true && decision.reinvoke_host === false
    && decision.resume_from === "quota_spend" && recorded.host_invoked === true
    && recorded.state_written === true && recorded.scheduler_acknowledged === false
    && isDeepStrictEqual(observation.completed_phases, ["host_execute", "typed_result", "validation", "durable_writeback"]);
}

/** A debit with no prepared attempt can still be admitted by the original Turn. */
export function beforeSpend(observation: JsonObject): boolean {
  return beforePreparation(observation) && reachedSpend(observation)
    && object(observation.recorded_effects).quota_spent === false;
}

export function interruptedTurnSpend(result: JsonObject, observation: JsonObject): boolean {
  return interruptedInvocation(result) && result.error_code === "goal_authority_unavailable"
    && observation.scope === "original_turn" && observation.status === "observed" && beforeSpend(observation)
    && !Object.hasOwn(result, "host_failure") && !Object.hasOwn(result, "scheduler")
    && isDeepStrictEqual(result.effects, observation.recorded_effects);
}

export function preparedSpend(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  return observation.journal_status === "in_progress" && reachedSpend(observation)
    && decision.action === "continue" && decision.can_continue === true && decision.reason === "resolve_prepared_effect"
    && object(observation.recorded_effects).quota_spent === null;
}

/** Only the read-only scheduler projection may remain after the original debit. */
export function awaitingScheduler(observation: JsonObject): boolean {
  const decision = object(observation.recovery_decision);
  const recorded = object(observation.recorded_effects);
  return observation.journal_status === "in_progress" && observation.journal_consistent === true
    && decision.action === "continue" && decision.can_continue === true && decision.reinvoke_host === false
    && decision.resume_from === "scheduler_apply" && decision.reason === "resume_in_progress"
    && isDeepStrictEqual(observation.completed_phases, [
      "host_execute", "typed_result", "validation", "durable_writeback", "quota_spend",
    ])
    && recorded.host_invoked === true && recorded.state_written === true
    && recorded.quota_spent === true && recorded.scheduler_acknowledged === null;
}

export function interruptedSchedulerRead(failure: JsonObject): boolean {
  const observed = object(failure.journal_observation);
  return (failure.error_code === "quota_canonical_source_changed" || failure.error_code === "lock_acquire_timeout")
    && failure.status === undefined && failure.result_kind === undefined
    && observed.scope === "original_turn" && observed.status === "observed" && awaitingScheduler(observed);
}

export function recordedTurnEffects(
  journal: JsonObject,
  completedPhases: readonly string[],
  lineageConsistent: boolean,
  attemptsValid: boolean,
): RecordedTurnEffects {
  const unknown: RecordedTurnEffects = {
    host_invoked: null, state_written: null,
    quota_spent: null, scheduler_acknowledged: null,
  };
  // Foreign, corrupt or contradictory lineage cannot supply effect facts.
  if (!lineageConsistent) return unknown;
  const completed = new Set(completedPhases);
  const scheduler = object(journal.scheduler);
  // Unknown or contradictory intents cannot prove non-execution. Keep only
  // facts proved by the valid lineage's already completed checkpoints.
  if (!attemptsValid) return {
    host_invoked: completed.has("host_execute") ? true : null,
    state_written: completed.has("durable_writeback") ? true : null,
    quota_spent: completed.has("quota_spend") ? true : null,
    scheduler_acknowledged: scheduler.acknowledged === true ? true : null,
  };
  const attempts = object(journal.effect_attempts);
  const pending = (step: string) => Object.hasOwn(attempts, step);
  // An attempt is persisted BEFORE confirmation/host launch. It proves neither
  // launch nor non-launch until the host checkpoint is durable.
  const hostCount = journal.host_attempt_count;
  const hostUncertain = hostCount !== 0;
  return {
    host_invoked: completed.has("host_execute") ? true : hostUncertain ? null : false,
    state_written: completed.has("durable_writeback") ? true
      : pending("durable_writeback") || pending("terminal_closeout") ? null : false,
    quota_spent: completed.has("quota_spend") ? true
      : pending("quota_spend") ? null : false,
    // A completed outer-controller phase need not acknowledge any host cadence.
    scheduler_acknowledged: typeof scheduler.acknowledged === "boolean"
      ? scheduler.acknowledged : completed.has("quota_spend") || completed.has(blockedCloseout) ? null : false,
  };
}
