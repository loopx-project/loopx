/** Resume only the remaining validation or settlement of one returned managed Turn.
 * Chat supplies observations. The native Turn journal owns the effect decision. */
import {createHash} from "node:crypto";
import {isDeepStrictEqual} from "node:util";
import {settlementIdentity, settlementIdentityFromPlan} from "../effect_program.ts";
import {EffectRuntimeLockTimeoutError} from "../effect_runtime_errors.ts";
import type {JsonObject} from "../runtime_decode.ts";
import {jsonObject} from "../runtime_decode.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";
import {
  awaitingScheduler, beforeSpend, beforeValidation, contendedWriteback, interruptedInvocation, interruptedInvocationEffects,
  interruptedSchedulerRead, interruptedTurnSpend,
  matchesOriginalTask, pendingReviewWrite, preparedSpend, preparedWriteback, reachedSpend, reachedWriteback,
  recoverableWrite, unpreparedWrite,
} from "../turn_driver/turn_journal_effect_readback.ts";
import {BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN} from "../content_digest.ts";

export function matchesReplanAttempt(automatic: unknown, request: JsonObject, attempt: string, obligation: unknown): boolean {
  if (obligation == null) return !attempt.startsWith("replan.");
  if (typeof obligation !== "string" || !obligation || request.todo_id != null) return false;
  const replan = "replan." + createHash("sha256").update(obligation).digest("hex").slice(0, 40);
  // Match the current Quota obligation, including later automatic reviews.
  if (attempt === replan) return true;
  const prefix = replan + ".review.", index = attempt.slice(prefix.length);
  return automatic === true && attempt.startsWith(prefix)
    && /^[1-9][0-9]*$/u.test(index) && Number.isSafeInteger(Number(index));
}

function observedTime(value: unknown): Date | null {
  return typeof value === "string" ? parseIsoTimestamp(value) : null;
}

function rejectedSettlement(failure: JsonObject, original: JsonObject): boolean {
  const decision = jsonObject(original.recovery_decision);
  const effects = jsonObject(original.recorded_effects);
  return failure.status === "failed" && original.journal_status === "failed"
    && decision?.action === "return_existing" && decision.can_continue === false
    && decision.reason === "failed_retry_not_requested" && effects?.quota_spent === false
    && (failure.result_kind === "quota_spend_failed" && reachedSpend(original)
      || failure.result_kind === "writeback_failed" && reachedWriteback(original) && effects.state_written === false);
}

function spendConflict(code: unknown): boolean {
  return code === "index_digest_conflict" || code === "quota_canonical_source_changed";
}

function matchesDebitReceipt(receipt: JsonObject | null, key: string, identity: JsonObject): boolean {
  const source = jsonObject(receipt?.lineage);
  return receipt?.turn_key === key && receipt.failed_phase === "quota_spend"
    && receipt.settlement_effect_id === identity.effect_id && source?.replan_obligation_id === identity.replan_obligation_id
    && source?.todo_id === (identity.todo_id ?? "") && source.goal_id === identity.goal_id && source.agent_id === identity.agent_id;
}

function matchesSpendRefusal(refusal: JsonObject | null, ref: string): refusal is JsonObject {
  return refusal?.kind === "quota_spend_rejected" && refusal.step_kind === "quota_spend"
    && refusal.effect_ref === ref && spendConflict(refusal.error_code);
}

/** Chat retains the first failure. Only the latest journal can prove that
 * recovery itself hit a pre-write refusal, rather than a budget or IO failure. */
function retryableDebit(facts: JsonObject, failure: JsonObject, inspection: JsonObject, ref: string): boolean {
  const fromWrite = failure.result_kind === "writeback_failed" && failure.error_code === "quota_canonical_source_changed";
  if (facts.attempt !== null || !(fromWrite || failure.result_kind === "quota_spend_failed" && spendConflict(failure.error_code))) return false;
  const last = inspection.last_recovery, refusal = jsonObject(facts.spend_refusal);
  if (fromWrite && last === null) return false;
  if (last === null && failure.error_code === "index_digest_conflict" && refusal?.error_code === undefined) {
    return true; // Original index conflicts predate journalled refusal details.
  }
  if (!matchesSpendRefusal(refusal, ref)) return false;
  if (last === null) return refusal.error_code === failure.error_code;
  const planned = jsonObject(jsonObject(last)?.planned), actual = jsonObject(jsonObject(last)?.actual);
  return planned?.action === "continue" && planned.retry_failed === true
    && (planned.resume_from === "quota_spend" || fromWrite && planned.resume_from === "durable_writeback")
    && planned.reinvoke_host === false && actual?.status === "finished" && actual.journal_status === "failed"
    && actual.host_invoked === false;
}

/** Chat remembers the refusal even if the retry stopped before its reply.
 * The prepared marker authorizes a locked probe, never an unchecked debit. */
function interruptedDebitRetry(facts: JsonObject, inspection: JsonObject, original: JsonObject, ref: string): boolean {
  const last = jsonObject(inspection.last_recovery);
  const planned = jsonObject(last?.planned), actual = jsonObject(last?.actual);
  if (planned?.action !== "continue" || planned.can_continue !== true || planned.reinvoke_host !== false
      || actual?.status !== "started" || actual.host_invoked !== null) return false;
  if (planned.resume_from === "scheduler_apply") {
    return awaitingScheduler(inspection) && planned.reason === "resume_in_progress"
      && actual.journal_status === "in_progress" && isDeepStrictEqual(actual.completed_phases, inspection.completed_phases);
  }
  const first = planned.reason === "retry_failed_phase" && planned.retry_failed === true && actual.journal_status === "failed";
  const probe = planned.reason === "resolve_prepared_effect" && planned.retry_failed === false && actual.journal_status === "in_progress";
  if (planned.resume_from !== "quota_spend" || !(first || probe)
      || !isDeepStrictEqual(actual.completed_phases, original.completed_phases)) return false;
  if (awaitingScheduler(inspection)) return true;
  return preparedSpend(inspection)
    && matchesSpendRefusal(jsonObject(facts.spend_refusal), ref);
}

/** A later reply is a boundary unless its receipt proves another binding.
 * Candidate membership is not selection. A replan is bound to its obligation. */
function independentReplies(
  later: unknown, prior: JsonObject, actor: JsonObject, host: unknown, originalTodo: unknown, debitOnly: boolean,
): boolean {
  if (!Array.isArray(later) || !later.length || later.length >= 64 || prior._automatic_continuation !== true
      || typeof originalTodo !== "string" || !originalTodo
      || typeof actor.goal_id !== "string" || typeof actor.agent_id !== "string") return false;
  let boundary = observedTime(prior.completed_at);
  const seen = new Set([prior.client_turn_id]);
  for (let i = later.length - 1; i >= 0; i--) {
    const row = jsonObject(later[i]), next = jsonObject(row?.request), result = jsonObject(row?.execution);
    const receipt = jsonObject(row?.receipt), lineage = jsonObject(receipt?.lineage);
    const client = row?.client_turn_id, start = observedTime(row?.created_at), end = observedTime(row?.completed_at);
    if (!boundary || !start || !end || start < boundary || end < start
        || !row || row.session_id !== actor.session_id || row.status !== "completed" || row.delivery !== false
        || typeof client !== "string" || !client || seen.has(client)) return false;
    seen.add(client);
    boundary = end;
    if (debitOnly) {
      if (row.origin !== "web" || row.loopx_execution !== undefined || row._automatic_continuation !== undefined
          || row.request !== undefined || row.execution !== undefined || row.receipt !== undefined) return false;
      continue;
    }
    if (row.origin !== "native_loopx"
        || row.loopx_execution !== true || row._automatic_continuation !== true || row.same_actor !== true
        || row.other_work !== false
        || next?.operation !== "native_turn" || next.work_kind !== "native_turn" || next.host !== host
        || next.turn_instance_id !== "managed-session." + client.slice("managed.".length)
        || result?.schema_version !== "loopx_turn_execution_v0" || result.mode !== "run_once"
        || receipt?.schema_version !== "loopx_turn_receipt_validation_v0" || receipt.ok !== true
        || receipt.status !== result.status || receipt.result_kind !== result.result_kind
        || typeof receipt.turn_key !== "string" || !ENVELOPED_SHA256_PATTERN.test(receipt.turn_key)
        || receipt.turn_key !== result.resume_turn_key || lineage?.goal_id !== actor.goal_id
        || lineage.agent_id !== actor.agent_id) return false;
    const todo = lineage.todo_id, obligation = lineage.replan_obligation_id;
    if (todo === "") {
      if (typeof obligation !== "string" || !obligation || next.todo_id !== null || row.choice !== false
          || row.selection !== null || !client.startsWith("managed.replan.")
          || !(result.result_kind === "replan_required" && result.status === "committed" && result.ok === true
            || result.result_kind === "validation_failed" && result.status === "failed" && result.ok === false)) return false;
    } else {
      if (typeof todo !== "string" || !todo || todo.trim() !== todo || todo === originalTodo || obligation != null
          || !client.startsWith("managed.advancement.") || result.ok !== true || result.status !== "committed"
          || result.result_kind !== "validated_progress") return false;
      if (row.choice === true) {
        if (next.todo_id !== null || row.selection !== todo || row.selected_from_choices !== true) return false;
      } else if (row.choice !== false || next.todo_id !== todo || row.selection !== null) return false;
    }
    const identity = settlementIdentity({goal_id: actor.goal_id, agent_id: actor.agent_id,
      todo_id: todo, turn_instance_id: next.turn_instance_id,
      replan_obligation_id: typeof obligation === "string" ? obligation : null});
    if (identity.effect_id !== receipt.settlement_effect_id) return false;
  }
  return true;
}

export function recoverableProgress(
  session: JsonObject, request: JsonObject, actor: JsonObject, facts: JsonObject,
): {lease_key?: string; retry_spend?: true; validate_progress?: true} | null {
  const prior = jsonObject(facts.prior), failure = jsonObject(facts.failure);
  const journal = jsonObject(facts.journal), host = jsonObject(journal?.host);
  const identity = jsonObject(facts.identity), selected = jsonObject(facts.selected);
  const inspection = jsonObject(facts.inspection), recovery = jsonObject(inspection?.recovery_decision);
  const recorded = jsonObject(inspection?.recorded_effects), validation = jsonObject(journal?.task_validation);
  const todo = jsonObject(facts.todo), admitted = jsonObject(facts.admitted);
  const invocation = jsonObject(facts.invocation);
  const key = invocation ? invocation.turn_key : failure?.resume_turn_key;
  if (session.continue_goal !== true || session.active_turn_id || request.work_kind !== "native_turn"
      || request.registered_watch !== undefined || request.creation_request !== undefined
      || !prior || prior.origin !== "native_loopx" || prior.loopx_execution !== true
      || prior.session_id !== actor.session_id || typeof prior.client_turn_id !== "string"
      || !prior.client_turn_id.startsWith("managed.")
      || request.turn_instance_id !== "managed-session." + prior.client_turn_id.slice("managed.".length)
      || typeof key !== "string" || !ENVELOPED_SHA256_PATTERN.test(key)
      || journal?.schema_version !== "loopx_turn_journal_v0" || journal.turn_key !== key
      || journal.goal_id !== actor.goal_id || journal.host_attempt_count !== 1
      || host?.kind !== request.host || host?.executable !== "built-in"
      || inspection?.schema_version !== "loopx_turn_journal_inspection_v1" || inspection.ok !== true
      || inspection.goal_matches !== true || inspection.owner_matches !== true || inspection.turn_key_matches !== true
      || inspection.journal_consistent !== true || inspection.journal_status !== journal.status
      || recovery?.reinvoke_host !== false || recorded?.host_invoked !== true
      || identity?.goal_id !== actor.goal_id || identity?.agent_id !== actor.agent_id
      || identity?.turn_instance_id !== request.turn_instance_id) return null;
  const bound = settlementIdentityFromPlan({settlement_plan: {identity}}).value;
  const replan = bound?.binding_kind === "autonomous_replan";
  if (replan && (prior._automatic_continuation !== true || request.todo_id !== null
      || request.advancement_choices !== undefined || facts.later !== undefined
      || facts.obligation !== bound.replan_obligation_id || journal.host_result_kind !== "replan_required")) return null;
  const currentReview = replan && facts.current_obligation === facts.obligation
    && typeof facts.context === "string" && !!facts.context && facts.context === facts.current_context;
  if (invocation) {
    // Chat binds the invocation. Only Core can authorize continuing at validation without another host call.
    const attempt = prior.client_turn_id.slice("managed.".length);
    if (!replan || !matchesReplanAttempt(prior._automatic_continuation, request, attempt, facts.obligation)
        || typeof session.upstream_thread_id !== "string" || !session.upstream_thread_id
        || typeof prior.turn_id !== "string" || !prior.turn_id
        || typeof prior.upstream_turn_id !== "string" || !prior.upstream_turn_id
        || prior.status !== "failed" || prior.interrupt_requested !== false
        || (prior.error_code !== "server_restarted" && prior.error_code !== "execution_worker_exited")
        || request.host !== "codex-app-server" || request.material_review_page_ref !== undefined
        || request.idle_delegation !== undefined || request.held_frontier_bypass !== undefined
        || invocation.session_id !== prior.session_id
        || invocation.turn_id !== prior.turn_id || invocation.upstream_turn_id !== prior.upstream_turn_id
        || invocation.upstream_thread_id !== session.upstream_thread_id
        || !currentReview
        || journal.status !== "in_progress"
        || journal.result_kind !== journal.host_result_kind || inspection.last_recovery !== null
        || recovery.action !== "continue" || recovery.can_continue !== true || recovery.resume_from !== "validation"
        || recorded.state_written !== false || recorded.quota_spent !== false || recorded.scheduler_acknowledged !== false) return null;
    return {};
  }
  if (prior.status !== "completed" || failure?.ok !== false || failure.schema_version !== "loopx_turn_execution_v0"
      || failure.mode !== "run_once") return null;
  const leaseFailure = failure.error_code === "refresh_task_lease_unavailable";
  const original = jsonObject(failure.journal_observation);
  const observed = original?.scope === "original_turn" && original.status === "observed";
  const interrupted = observed && failure.status === undefined && failure.result_kind === undefined;
  // A lost checkpoint reply can strand a returned result one phase earlier
  // than a write interruption. Reuse the original task, source and lease fences.
  const validate = interrupted && beforeValidation(original) && beforeValidation(inspection)
    && !replan && prior._automatic_continuation === true && facts.later === undefined
    && typeof prior._managed_source_thread_id === "string" && !!prior._managed_source_thread_id
    && prior._managed_source_thread_id === session.upstream_thread_id
    && failure.error_code == null && interruptedInvocation(failure) && interruptedInvocationEffects(failure)
    && !("agent_selection" in failure || "host_failure" in failure || "scheduler" in failure)
    && request.validation_command === null && request.advancement_choices === undefined
    && journal.result_kind === "validated_progress" && journal.host_result_kind === journal.result_kind
    && isDeepStrictEqual(validation, {}) && journal.validation_stage === undefined
    && inspection.last_recovery === null && facts.writeback_attempt === null && facts.pending_writeback === true;
  if (!validate && (journal.validation_stage !== "task_postcondition"
      || validation?.ok !== true || validation.status !== "passed")) return null;
  const spendInterrupted = observed && preparedSpend(original);
  // File and Effect locks can interrupt the same prepared debit. Never
  // generalize a runtime timeout to permission to start work or write again.
  const runtimeLock = failure.error_code === EffectRuntimeLockTimeoutError.code;
  const lockTimeout = interrupted && (failure.error_code === "lock_acquire_timeout" || runtimeLock);
  const interruptedWrite = interrupted && preparedWriteback(original);
  // A transport interruption does not say whether a write landed. Both
  // observations, the bound effect and durable readback must agree below.
  const prepared = interruptedWrite && (lockTimeout || failure.error_code == null
    || failure.error_code === "request_too_large");
  const owed = jsonObject(facts.unsettled_host_turn_recovery);
  if (runtimeLock || facts.unsettled_host_turn_recovery !== undefined) {
    if (prior._automatic_continuation !== true || (runtimeLock && facts.later !== undefined) || !interrupted
        || !spendInterrupted || !interruptedInvocation(failure) || "agent_selection" in failure
        || "host_failure" in failure || "scheduler" in failure
        || !interruptedInvocationEffects(failure)) return null;
  }
  if (facts.unsettled_host_turn_recovery !== undefined) {
    // Quota may name a prior delivery even when its original interruption
    // lost the error code. Only the last automatic single-task attempt is
    // eligible, once. Do not fall through to unrelated recovery paths.
    if (!owed || owed.schema_version !== "unsettled_host_turn_recovery_v0" || owed.state !== "recovery_required"
        || owed.reason_code !== "required_closeout_receipt_missing" || owed.repair !== "resume_prior_turn"
        || owed.binding_kind !== "todo" || bound?.binding_kind !== "todo" || owed.binding_id !== identity.todo_id
        || owed.prior_turn_instance_id !== identity.turn_instance_id || owed.resume_turn_instance_id !== identity.turn_instance_id
        || owed.settlement_effect_id !== bound.effect_id || !isDeepStrictEqual(owed.missing_receipts, ["quota_spend_receipt"])
        || request.todo_id !== identity.todo_id || !preparedSpend(inspection) || "error_code" in failure
        || inspection.last_recovery !== null || journal.host_result_kind !== "validated_progress"
        || journal.result_kind !== journal.host_result_kind) return null;
  }
  // After writeback the original effect owns settlement. A fresh review
  // preview cannot authorize or replace that debit.
  const writeInterrupted = interrupted && contendedWriteback(failure) && interruptedInvocation(failure)
    && !("agent_selection" in failure || "host_failure" in failure || "scheduler" in failure);
  const reviewWrite = replan && writeInterrupted && isDeepStrictEqual(facts.receipt, {});
  const interruptedSettlement = replan && lockTimeout && journal.result_kind === journal.host_result_kind
    && (spendInterrupted || reviewWrite) && (preparedSpend(inspection) || awaitingScheduler(inspection));
  if (replan && validation?.validator_kind !== "callback") return null;
  if (!replan && (bound?.binding_kind !== "todo" || typeof identity.todo_id !== "string"
      || !matchesOriginalTask(identity.todo_id, request, failure, prior._automatic_continuation)
      || selected?.todo_id !== identity.todo_id || selected.agent_id !== actor.agent_id)) return null;

  const displaced = facts.later !== undefined;
  if (displaced && !independentReplies(facts.later, prior, actor, request.host, identity.todo_id, !!owed)) return null;

  const originalTask = todo && todo.todo_id === identity.todo_id && todo.claimed_by === actor.agent_id
    && todo.role === "agent" && todo.task_class === "advancement_task"
    && typeof todo.content_revision === "string" && ENVELOPED_SHA256_PATTERN.test(todo.content_revision)
    && admitted?.content_revision === todo.content_revision && admitted.todo_id === todo.todo_id
    && admitted.agent_id === actor.agent_id && admitted.claimed_by === actor.agent_id;
  // Todo completion retires its lease before refresh. Resume the journal
  // without reacquiring the task. Turn rechecks durable completion under lock.
  if (prepared && !replan && journal.host_result_kind === "validated_completion"
      && journal.result_kind === journal.host_result_kind && preparedWriteback(inspection)) {
    return prior._automatic_continuation === true
      && originalTask && todo.status === "done"
      && todo.completion_turn_key === identity.turn_instance_id && facts.lease_active === false
      && recoverableWrite(facts, bound.effect_id, {allowReceipt: true, completed: true})
      ? {retry_spend: true} : null;
  }

  // With no debit attempt, only the original Turn may reacquire authority.
  // Never treat a prepared or ambiguous debit as a first attempt.
  if (original && interruptedTurnSpend(failure, original)) {
    return prior._automatic_continuation === true && facts.later === undefined
      && journal.result_kind === (replan ? "replan_required" : "validated_progress")
      && journal.host_result_kind === journal.result_kind && beforeSpend(inspection)
      && inspection.last_recovery === null && facts.attempt === null && facts.writeback_confirmed === true
      && facts.pending_spend === true && isDeepStrictEqual(facts.spend_run, {}) && (!replan || facts.settled === false)
      ? {retry_spend: true} : null;
  }
  // Chat keeps the interruption even when a later recovery loses the debit race.
  // Bind both observations to the same effect before using the ordinary retry path.
  const recoveredConflict = interrupted && journal.result_kind === "quota_spend_failed";
  if (recoveredConflict) {
    const receipt = jsonObject(facts.journal_receipt), refusal = jsonObject(facts.spend_refusal);
    const last = jsonObject(inspection.last_recovery);
    const planned = jsonObject(last?.planned), actual = jsonObject(last?.actual);
    const automaticProgress = prior._automatic_continuation === true && !displaced
      && journal.host_result_kind === "validated_progress";
    const interruptedDebit = lockTimeout && spendInterrupted && interruptedInvocation(failure)
      && !("host_failure" in failure || "scheduler" in failure)
      && (replan || automaticProgress);
    const fromWrite = replan ? reviewWrite : writeInterrupted && automaticProgress;
    const first = planned?.resume_from === (fromWrite ? "durable_writeback" : "quota_spend") && planned.retry_failed === false
      && planned.reason === "resolve_prepared_effect";
    const repeated = planned?.resume_from === "quota_spend" && planned.retry_failed === true;
    if (!(fromWrite || interruptedDebit)
        || receipt?.status !== "failed" || receipt.result_kind !== journal.result_kind
        || !matchesDebitReceipt(receipt, key, identity) || !rejectedSettlement(journal, inspection)
        || inspection.replay_legal !== true || facts.attempt !== null
        || planned?.action !== "continue" || planned.can_continue !== true || planned.reinvoke_host !== false
        || !(first || repeated) || actual?.status !== "finished" || actual.journal_status !== "failed"
        || actual.host_invoked !== false || !isDeepStrictEqual(actual.completed_phases, inspection.completed_phases)
        || !matchesSpendRefusal(refusal, bound.effect_id + "#quota_spend")) return null;
  } else if (replan && interrupted) {
    if (!interruptedSettlement) {
      return currentReview && journal.result_kind === journal.host_result_kind
        && pendingReviewWrite(failure, inspection, facts, bound.effect_id) ? {retry_spend: true} : null;
    }
  } else if (replan) {
    const effects = jsonObject(failure.effects), receipt = jsonObject(facts.receipt);
    if (!spendConflict(failure.error_code)
        || failure.result_kind !== "quota_spend_failed"
        || failure.replayed !== false || failure.quota_slot_spend_count !== 0 || effects?.host_invoked !== true
        || effects.state_written !== true || effects.quota_spent !== false || effects.scheduler_acknowledged !== false
        || !matchesDebitReceipt(receipt, key, identity)) return null;
  }

  const schedulerRead = interruptedSchedulerRead(failure);
  // Chat records the original failure. A continuation can finish the write
  // and then lose the debit race. Validate each phase against its own record.
  const rejected = observed && rejectedSettlement(failure, original);
  // A completed Todo has left the runnable set. Its recorded work still
  // owns the rejected debit, never another validation or writeback.
  const completedTask = !replan && prior._automatic_continuation === true
    && journal.host_result_kind === "validated_completion" && jsonObject(journal.completion)?.todo_id === identity.todo_id;
  const completionDebit = completedTask && rejected && failure.result_kind === "quota_spend_failed"
    && spendConflict(failure.error_code);
  const paidCompletion = completedTask && (completionDebit || prepared) && journal.status === "committed"
    && journal.result_kind === "validated_completion" && recorded.quota_spent === true;
  const retry = rejected && prior._automatic_continuation === true
    && (replan || journal.host_result_kind === "validated_progress" || completionDebit && journal.result_kind === failure.result_kind)
    && rejectedSettlement(journal, inspection) && inspection.replay_legal === true;
  const spendRef = bound.effect_id + "#quota_spend";
  const interruptedRetry = rejected && !replan && !displaced && prior._automatic_continuation === true
    && failure.result_kind === "quota_spend_failed" && spendConflict(failure.error_code)
    && journal.host_result_kind === "validated_progress" && journal.result_kind === journal.host_result_kind
    && interruptedDebitRetry(facts, inspection, original, spendRef);
  const debitRace = recoveredConflict || (retry && journal.result_kind === "quota_spend_failed"
    && retryableDebit(facts, failure, inspection, spendRef));
  const staleWrite = validate || facts.pending_writeback === true && facts.later === undefined && (
    (interrupted && unpreparedWrite(failure, inspection, facts) && prior._automatic_continuation === true && journal.result_kind === "validated_progress"
      && journal.host_result_kind === journal.result_kind)
    || (retry && journal.result_kind === "writeback_failed" && inspection.last_recovery === null && failure.error_code === "quota_canonical_source_changed"
      && failure.result_kind === "writeback_failed" && facts.writeback_attempt === null));
  // A repair is a validated request for further work, never a completed task.
  // Expiry alone says nothing about delivery. Require the same original prepared
  // effect as a lock timeout, but retain the expired-generation lease check below.
  const repair = interruptedWrite && (lockTimeout || leaseFailure)
    && journal.host_result_kind === "repair_required" && journal.result_kind === "repair_required"
    && prior._automatic_continuation === true && facts.later === undefined
    && (awaitingScheduler(inspection) || (preparedWriteback(inspection) && facts.pending_writeback === true));
  // After a successful debit the failure receipt has been superseded.
  // Only the scheduler handoff can still be due on that original identity.
  const paidReview = replan && rejected && journal.result_kind === "replan_required" && awaitingScheduler(inspection);
  if (replan) {
    if (!interruptedSettlement && !paidReview && !recoveredConflict && !(debitRace && facts.original_receipt === true)) return null;
  } else if (!debitRace && !staleWrite && !repair && !paidCompletion && (journal.result_kind !== "validated_progress"
      || !(leaseFailure || prepared || schedulerRead || spendInterrupted || interruptedRetry
        || journal.status === "committed" && rejected && failure.result_kind === "quota_spend_failed"))) return null;

  if (displaced && request.advancement_choices !== undefined && !schedulerRead && !completionDebit && !paidCompletion) return null;

  // A crash between settlement and Chat publication needs no new execution lease.
  // A committed typed_blocked_writeback_no_spend journal legitimately has quota_spent === false.
  if (journal.status === "committed") {
    const completedPhases = Array.isArray(inspection.completed_phases) ? inspection.completed_phases : [];
    const committedNoSpend = !schedulerRead && recorded.quota_spent === false
      && completedPhases.includes("typed_blocked_writeback_no_spend");
    return recovery.action === "return_existing" && inspection.replay_legal === true
      && recorded.state_written === true && (recorded.quota_spent === true || committedNoSpend) ? {} : null;
  }

  const run = jsonObject(facts.spend_run);
  const paid = run?.classification === "quota_slot_spent" && run.effect_ref === spendRef
    && run.goal_id === actor.goal_id && run.agent_id === actor.agent_id;

  // Recovery can itself stop after the debit. The original observation
  // identifies the interruption, the current journal owns the remaining work.
  if (awaitingScheduler(inspection)) {
    return (schedulerRead || lockTimeout || repair || paidReview || interruptedRetry)
      && facts.settled === true && paid && journal.scheduler === undefined
      && journal.effect_attempts === undefined ? {} : null;
  }
  if (schedulerRead) return null; // Never move a paid turn back to a debit.
  if (debitRace || preparedSpend(inspection)) {
    const attempt = jsonObject(facts.attempt);
    if (facts.writeback_confirmed !== true) return null;
    const pending = (!displaced || completionDebit || owed) && isDeepStrictEqual(run, {}) && facts.pending_spend === true;
    if (!debitRace && (attempt?.status !== "prepared" || attempt.effect_ref !== spendRef)) return null;
    // A native guard can settle the same replan before the managed wake.
    // Confirm its debit under the Turn lock without calling the provider.
    if (replan && (paid || facts.settled !== false)) {
      // A resumed write can lose the debit reply. A matching run permits
      // locked confirmation only. The original write timeout cannot authorize another debit.
      const missingReceipt = reviewWrite && !debitRace && facts.settled === false && facts.spend_receipt_missing === true;
      return paid && (facts.settled === true || missingReceipt) && facts.pending_spend === false ? {} : null;
    }
    if (debitRace) return pending ? {retry_spend: true} : null;
    if (paid) return {};
    // Never retry an ambiguous invocation on a missing receipt alone. A
    // fresh same-Turn closeout goes through Turn's locked provider probe.
    return pending && (interruptedRetry || spendInterrupted && (lockTimeout || owed)) ? {retry_spend: true} : null;
  }
  if ((prepared || repair || staleWrite || displaced) && !recoverableWrite(facts, bound.effect_id, {
    unprepared: staleWrite,
    allowReceipt: prepared && !repair && !displaced && prior._automatic_continuation === true,
  })) return null;
  if (!(staleWrite || (leaseFailure || prepared) && preparedWriteback(inspection))
      || !originalTask || todo.status !== "open"
      || (!validate && validation?.validator_kind !== "undeclared_progress_boundary")
      || facts.validation_reason !== "no_declaration" || todo.completion_validation_required === true) return null;

  // A retry must refer either to the original expired generation or the
  // precise CAS attempt made by this journal against this same Todo source.
  const execution = jsonObject(facts.preparation), proof = jsonObject(execution?.lease_proof);
  const lease = jsonObject(facts.lease);
  const version = lease?.version, epoch = lease?.lease_epoch;
  const positive = (x: unknown): x is number => typeof x === "number" && Number.isSafeInteger(x) && x > 0;
  if (execution?.handoff_mode !== "hard_lease" || execution.delivery_allowed !== true
      || execution.agent_id !== actor.agent_id || execution.todo_id !== todo.todo_id
      || lease?.schema_version !== "task_lease_v0" || typeof facts.lease_active !== "boolean"
      || lease.goal_id !== actor.goal_id || lease.owner !== actor.agent_id || lease.todo_id !== todo.todo_id
      || typeof facts.progress_source !== "string" || !BARE_SHA256_PATTERN.test(facts.progress_source)
      || typeof facts.writeback_source !== "string" || !BARE_SHA256_PATTERN.test(facts.writeback_source)
      || !positive(version) || !positive(epoch) || !positive(proof?.expected_version)
      || !positive(execution.lease_epoch) || proof.idempotency_key !== request.turn_instance_id) return null;

  const delta = version - proof.expected_version;
  if (delta < 0 || epoch - execution.lease_epoch !== delta) return null;
  const leaseKey = (source: string, generation: number) => "progress." + createHash("sha256")
    .update(JSON.stringify([key, source, request.turn_instance_id, proof.expected_version,
      execution.lease_epoch])).digest("hex") + ".validation-recovery." + generation;
  const resume = (lease_key: string) => validate ? {lease_key, validate_progress: true as const} : {lease_key};
  if (delta === 0) {
    const expired = observedTime(lease.expires_at), completed = observedTime(prior.completed_at);
    const released = observedTime(lease.released_at);
    if (lease.idempotency_key !== proof.idempotency_key || facts.lease_active || !completed || !expired) return null;
    if (prepared || staleWrite) {
      const started = observedTime(prior.created_at), acquired = observedTime(lease.acquired_at);
      if (lease.status !== "released" || !started || !acquired || !released
          || acquired < started || released < acquired || released > completed) return null;
    } else if (expired > completed
        || !(lease.status === "active" || (lease.status === "released" && released && released >= expired))) return null;
  } else {
    // A retained pre-upgrade lease is valid only with its exact original fence.
    // Reuse an active key verbatim. New generations always bind to the task.
    const acquisition = jsonObject(facts.acquisition_source);
    const matches = (source: unknown) => typeof source === "string" && BARE_SHA256_PATTERN.test(source)
      && lease.idempotency_key === leaseKey(source, version - 1);
    if (typeof lease.idempotency_key !== "string" ||
        !(matches(facts.progress_source) || matches(facts.writeback_source) ||
          acquisition?.progress_source === facts.progress_source && matches(acquisition.writeback_source))) return null;
    if (lease.status === "active" && facts.lease_active) return resume(lease.idempotency_key);
    if (facts.lease_active || (lease.status !== "active" && lease.status !== "released")) return null;
  }
  return resume(leaseKey(facts.progress_source, version));
}
