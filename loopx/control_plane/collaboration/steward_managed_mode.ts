/** Source-bound managed Session identity and native host policy.
 *
 * Identity preparation grants no execution. Host policy maps only the original
 * already-admitted Task and existing approval. Goal bootstrap, registration,
 * scheduling and execution retain their owners; a prepared identity never
 * advertises a running monitor or enabled host.
 */
import { createHash } from "node:crypto";
import {posix, win32} from "node:path";
import {isDeepStrictEqual} from "node:util";
import type { JsonObject } from "../runtime_decode.ts";
import { jsonObject, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { floorEpochSecondsMicros, parseIsoTimestamp, parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { unresolvedHostStart } from "../turn_driver/turn_journal_effect_readback.ts";
import {
  boundConversationExecutorMatches,
  goalAgentConversationIdentity,
  qualifiedFlexibleStewardPoolSession,
  resolveConversationScope,
} from "./conversation_scope.ts";
import {readTurnSelectionRejection} from "../turn_driver/selection_rejection.ts";
import {readDelegationReviewFrontierRevision} from "../work_items/replan_semantics.ts";
import {repeatableTurnStart} from "../capability_hooks.ts";
import {recoverableProgress} from "./managed_progress.ts";
import {EffectiveAction} from "../quota/effective_action.generated.ts";
import {isQuotaExhaustedHostFailure, quotaCooldownSeconds} from "../quota/run_decision.ts";
import {turnPlanWorkSource} from "../quota/turn_envelope.ts";
import {projectGoalCreationExecutionRequest} from "../goals/creation_execution.ts";
import {
  headBindingExplicitlyBindsCurrentHead,
  isCommentedRequestChangesObjection,
  parseHeadCommitTime,
} from "../capabilities/pr_review_approval_closeout.ts";
import {
  evaluateDelegationObservation,
  normalizeDelegationFilter,
  planStewardMonitorPresets,
  projectStewardMonitorPresets,
  STEWARD_MONITOR_MAX_CADENCE_MINUTES,
  STEWARD_MONITOR_MIN_CADENCE_MINUTES,
  STEWARD_STANDARD_MONITOR_PRESETS,
} from "./steward_monitor_presets.ts";

export {projectStewardMonitorPresets, STEWARD_STANDARD_MONITOR_PRESETS};

/** A stopped observation may get a new Chat carrier for the same native
 * identity. After a recovery starts, only another proven process restart or a
 * cooldown-bounded pre-poll transient failure can continue it. The host reads
 * the stopped worker lock, journals and native poll receipts. Normal admission
 * still checks ownership, deadline, permissions and user work. */
const WORKER_EXITED_ERROR =
  "The LoopX Chat execution worker exited before this turn finished. Your conversation is saved; execution may have occurred. This turn was not retried automatically.";
// Frozen Chat encoding for the old missing-lane refusal only. The same
// diagnostic code also covers user gates. A new poll still needs fresh Quota admission.
const MISSING_MONITOR_LANE =
  "the native steward operation was not committed: monitor_poll_admission_rejected: "
  + "monitor-poll requires monitor_quiet_skip, due monitor todo, external monitor observation, or exact blocked successor wait";
const FILE_LOCK_TIMEOUT_ERROR_PATTERN =
  /^file lock acquisition timed out \((?:recorded holder pid [1-9]\d*|lock busy, current holder unknown)\)$/;
const READONLY_STEWARD_ADMIT_TIMEOUT_ERROR_PATTERN =
  /^TypeScript Effect runtime (?:returned no verifiable response for collaboration\.steward\.managed_turn\.admit \(request budget \d+(?:\.\d+)?(?:e[+-]?\d+)?s\); the operation may have committed\. Read its exact durable receipt before any retry|did not connect for collaboration\.steward\.managed_turn\.admit within \d+(?:\.\d+)?(?:e[+-]?\d+)?s)$/;
const MONITOR_RECOVERY_RETRY_COOLDOWN_MICROS = 300_000_000n;
const REPORT_VALIDATOR_PREFIX =
  "from pathlib import Path; from loopx.capabilities.periodic_report.private_generation import validate_private_generation; "
  + "validate_private_generation(Path(";

function sameReportValidatorCommand(frozenCmd: unknown, requestCmd: unknown): boolean {
  return Array.isArray(frozenCmd) && Array.isArray(requestCmd)
    && frozenCmd.length === 3 && requestCmd.length === 3
    && frozenCmd.every(part => typeof part === "string" && part.length > 0 && !part.includes("\0"))
    && requestCmd.every(part => typeof part === "string" && part.length > 0 && !part.includes("\0"))
    && frozenCmd[1] === "-c" && requestCmd[1] === "-c"
    && frozenCmd[2] === requestCmd[2]
    && frozenCmd[2].startsWith(REPORT_VALIDATOR_PREFIX)
    && frozenCmd[2].endsWith("))");
}

function sameReportRequestField(key: string, priorValue: unknown, requestValue: unknown): boolean {
  if (key === "validation_command" && sameReportValidatorCommand(priorValue, requestValue)) {
    return true;
  }
  return JSON.stringify(priorValue) === JSON.stringify(requestValue);
}

function sameReportRequest(priorValue: unknown, request: JsonObject): boolean {
  const prior = jsonObject(priorValue);
  if (!prior) return false;
  const keys = Object.keys(request);
  return Object.keys(prior).length === keys.length
    && keys.every(key => Object.hasOwn(prior, key) && sameReportRequestField(key, prior[key], request[key]));
}

function hasSingleManagerContextEvidence(basis: JsonObject, prior: JsonObject, events: unknown): boolean {
  if (requireJsonObject(prior.actor, "original watch actor").schema_version !== "loopx_steward_managed_actor_v0"
      || !Array.isArray(basis.contexts) || basis.contexts.length !== 1
      || !Array.isArray(basis.phases) || basis.phases.length !== 1
      || requireJsonObject(basis.phases[0], "original watch phase").phase !== "manager_context"
      || !Array.isArray(events)
      || events.filter(kind => kind === "agent.phase").length !== 1
      || events.filter(kind => kind === "manager.context").length !== 1) {
    return false;
  }
  return requireJsonObject(basis.contexts[0], "watch context").schema_version === "manager_turn_context_v1";
}

function admitMonitorRestartRecovery(
  params: JsonObject,
  request: JsonObject,
  session: JsonObject,
  legacySessionId?: string,
  queuedTurnCount?: unknown,
): void {
  if (request.monitor_restart_recovery === undefined) {
    if (params.monitor_restart_basis != null) throw new EffectRuntimeRequestError("watch recovery lacks its original request");
    return;
  }
  const recovery = requireJsonObject(request.monitor_restart_recovery, "original watch continuation");
  const basis = requireJsonObject(params.monitor_restart_basis, "original watch observation");
  const original = requireJsonObject(basis.original, "original stopped watch");
  const prior = requireJsonObject(original.loopx_request, "original watch request");
  const keys = Object.keys(request).filter(key => key !== "monitor_restart_recovery");
  const priorKeys = Object.keys(prior).filter(key => key !== "monitor_restart_recovery");
  const predecessor = prior.monitor_restart_recovery === undefined ? null :
    requireJsonObject(prior.monitor_restart_recovery, "previous watch continuation");
  const events = basis.event_kinds;
  // Compatibility with persisted Chat failures: the exact error alone is not
  // proof. Require the original collector's single, empty typed refusal too.
  // Fresh scope/provider checks below still decide the new observation.
  let scopeRefused = false;
  if (original.error_code === "runtime_error" && original.error === "the portfolio observation omitted authorized Goals"
      && requireJsonObject(prior.actor, "original watch actor").schema_version === "loopx_steward_managed_actor_v0"
      && Array.isArray(basis.contexts) && basis.contexts.length === 1) {
    const context = requireJsonObject(basis.contexts[0], "refused watch context");
    const coverage = requireJsonObject(context.coverage, "refused watch coverage");
    scopeRefused = context.schema_version === "manager_turn_context_v1"
      && Array.isArray(context.goals) && context.goals.length === 0
      && Array.isArray(context.warnings) && context.warnings.length === 1 && context.warnings[0] === "external_authorization_changed"
      && coverage.discovered === null && coverage.verified === 0 && coverage.complete === false
      && context.authorization_scope_id === undefined;
  }
  // A provider identity read may fail inside the original read-only context
  // collector, before it publishes any context. Retained legacy errors have no
  // typed failure code: require the collector's exact phase independently of
  // the error, plus the strict no-effect evidence below. Current binding and
  // provider verification still run before a new carrier can be accepted.
  const identityRefused = original.error_code === "runtime_error"
    && original.error === "the selected App identity could not be verified"
    && requireJsonObject(prior.actor, "original watch actor").schema_version === "loopx_steward_managed_actor_v0"
    && Array.isArray(basis.contexts) && basis.contexts.length === 0
    && Array.isArray(basis.phases) && basis.phases.length === 1
    && requireJsonObject(basis.phases[0], "original watch phase").phase === "manager_context"
    && Array.isArray(events) && events.filter(kind => kind === "agent.phase").length === 1;
  // Post-context monitor failures (external signal outage, daemon worker exit,
  // storage I/O or file lock timeout, or runtime unavailability) before any poll
  // receipt or upstream model turn may recover once immediately and retry only
  // after a bounded cooldown when strict single-context and zero-effect journal
  // proofs hold; pre-context unknown worker launches remain closed.
  const postContextWatchRecoverable = hasSingleManagerContextEvidence(basis, prior, events) && (
    original.error_code === "runtime_unavailable"
    || original.error_code === "lock_acquire_timeout"
    || original.error_code === "runtime_error" && (
      original.error === "steward monitor external signal source temporarily unavailable"
      || (original.error === MISSING_MONITOR_LANE
        && isDeepStrictEqual(events, ["turn.queued", "agent.phase", "manager.context", "turn.failed"]))
      || original.error === "the portfolio scope changed after observation"
      || original.error === "disk I/O error"
      || original.error === WORKER_EXITED_ERROR
      || (typeof original.error === "string" && (
        FILE_LOCK_TIMEOUT_ERROR_PATTERN.test(original.error)
        || READONLY_STEWARD_ADMIT_TIMEOUT_ERROR_PATTERN.test(original.error)
      ))
    )
  );
  const completedAt = typeof original.completed_at === "string"
    ? parseTodoTimestampMicros(original.completed_at.trim()) : null;
  const observedAt = floorEpochSecondsMicros(basis.observed_at);
  const chainedPostContextWatchRecoverable = postContextWatchRecoverable
    && completedAt !== null && observedAt !== null
    && observedAt - completedAt >= MONITOR_RECOVERY_RETRY_COOLDOWN_MICROS;
  const effectiveQueuedCount = queuedTurnCount !== undefined ? queuedTurnCount : params.queued_turn_count;
  const originalSessionMatches = original.session_id === session.session_id
    || (legacySessionId !== undefined && original.session_id === legacySessionId);
  if (Object.keys(recovery).join() !== "original_turn_id"
      || recovery.original_turn_id !== original.turn_id || typeof original.turn_id !== "string"
      || !/^[a-f0-9]{32}$/.test(original.turn_id) || !originalSessionMatches
      || original.status !== "failed"
      || !(original.error_code === "server_restarted" || scopeRefused || identityRefused || postContextWatchRecoverable)
      || original.origin !== "native_loopx" || original.loopx_execution !== true
      || original.response !== null || original.upstream_turn_id !== null || original.delta_count !== 0
      || prior.work_kind !== "monitor" || request.work_kind !== "monitor" || request.validation_command !== null
      || (predecessor !== null && (!(original.error_code === "server_restarted" || chainedPostContextWatchRecoverable)
        || Object.keys(predecessor).join() !== "original_turn_id"
        || typeof predecessor.original_turn_id !== "string" || !/^[a-f0-9]{32}$/.test(predecessor.original_turn_id)
        || predecessor.original_turn_id === original.turn_id))
      || basis.old_worker_excluded !== true || basis.poll_absent !== true || basis.lease_available !== true
      || !Array.isArray(events) || !events.includes("turn.failed")
      || events.some(kind => !["turn.queued", "agent.phase", "manager.context", "turn.failed"].includes(String(kind)))
      || priorKeys.length !== keys.length
      || keys.some(key => key !== "monitor_lease_version" && JSON.stringify(request[key]) !== JSON.stringify(prior[key]))
      || Number(effectiveQueuedCount) !== 0) {
    throw new EffectRuntimeRequestError("watch restart requires independent proof before any native observation");
  }
}

/** One new report Turn after a provider-proven untouched quota refusal.
 * This does not reopen the original Chat/kernel Turn or relax its recovery.
 * Native metadata and usable allowance are host observations, never model input.
 */
function admitReportQuotaRecovery(params: JsonObject, request: JsonObject, session: JsonObject): void {
  if (request.report_quota_recovery === undefined) {
    if (params.report_quota_basis != null) throw new EffectRuntimeRequestError("quota recovery lacks its original report");
    return;
  }
  const recovery = requireJsonObject(request.report_quota_recovery, "report quota continuation");
  const observation = requireJsonObject(recovery.native_observation, "native quota observation");
  const basis = requireJsonObject(params.report_quota_basis, "original quota failure basis");
  const original = requireJsonObject(basis.original, "original failed Chat Turn");
  const prior = requireJsonObject(original.loopx_request, "original report request");
  const result = requireJsonObject(requireJsonObject(original.response, "original response").native_loopx, "original failure");
  const failure = requireJsonObject(result.host_failure, "original host failure");
  const effects = requireJsonObject(result.effects, "original effects");
  const receipt = requireJsonObject(result.receipt, "original native receipt");
  const inspection = requireJsonObject(basis.inspection, "original native inspection");
  const recorded = requireJsonObject(inspection.recorded_effects, "original recorded effects");
  const actor = requireJsonObject(request.actor, "original report actor");
  const lineage = requireJsonObject(receipt.lineage, "original report lineage");
  const keys = Object.keys(request).filter(key => key !== "report_quota_recovery");
  const accepting = params.turn == null && params.report_settlement_recovery == null;
  const history = session.upstream_context_history ?? [];
  if (!Array.isArray(history)) throw new EffectRuntimeRequestError("invalid native context provenance");
  const nativeThreads = [session.upstream_thread_id, ...history.map(value => {
    const item = requireJsonObject(value, "native context provenance");
    if (item.manager_context_version !== null && (!Number.isSafeInteger(item.manager_context_version)
        || Number(item.manager_context_version) < 0)) {
      throw new EffectRuntimeRequestError("invalid native context provenance");
    }
    return requireNonEmptyString(item.thread_id, "original native context thread");
  })];
  if (request.work_kind !== "report" || prior.work_kind !== "report"
      || prior.report_quota_recovery !== undefined || prior.report_timeout_recovery !== undefined
      || request.report_timeout_recovery !== undefined
      || request.resume_turn_key !== undefined || prior.resume_turn_key !== undefined
      || Object.keys(recovery).sort().join() !== "native_observation,original_turn_id"
      || typeof original.turn_id !== "string" || !/^[a-f0-9]{32}$/.test(original.turn_id)
      || recovery.original_turn_id !== original.turn_id || original.session_id !== session.session_id
      || original.origin !== "native_loopx" || original.loopx_execution !== true || original.status !== "completed"
      || original.delta_count !== 0 || typeof original.upstream_turn_id !== "string" || !original.upstream_turn_id
      || Object.keys(prior).length !== keys.length
      || keys.some(key => !Object.hasOwn(prior, key) || (key === "turn_instance_id"
        ? request[key] !== String(prior[key]) + ".quota-recovery"
        : !sameReportRequestField(key, prior[key], request[key])))
      || result.schema_version !== "loopx_turn_execution_v0" || result.ok !== false || result.mode !== "run_once"
      || result.status !== "failed" || result.result_kind !== "host_failure"
      || failure.schema_version !== "loopx_turn_host_failure_v0" || failure.attempt !== 1
      || effects.host_invoked !== true
      || ["state_written", "quota_spent", "scheduler_acknowledged"].some(key => effects[key] !== false || recorded[key] !== false)
      || receipt.ok !== true || receipt.failed_phase !== "host_execute" || receipt.status !== "failed"
      || JSON.stringify(receipt.completed_phases) !== "[]" || JSON.stringify(inspection.completed_phases) !== "[]"
      || lineage.goal_id !== actor.goal_id || lineage.agent_id !== actor.agent_id || lineage.todo_id !== request.todo_id
      || inspection.schema_version !== "loopx_turn_journal_inspection_v1" || inspection.ok !== true
      || ["goal_matches", "owner_matches", "turn_key_matches", "journal_consistent"].some(key => inspection[key] !== true)
      || inspection.journal_status !== "failed"
      || ![null, true].includes(recorded.host_invoked as null | boolean)
      || !nativeThreads.includes(observation.thread_id) || typeof observation.thread_id !== "string" || !observation.thread_id
      || observation.turn_id !== original.upstream_turn_id || observation.only_original_user_item !== true
      || observation.codex_error_info !== "usageLimitExceeded" || observation.quota_available !== true
      || typeof observation.quota_observed_at !== "number" || !Number.isFinite(observation.quota_observed_at)
      || typeof basis.observed_at !== "number" || !Number.isFinite(basis.observed_at)
      || accepting && (basis.generation_present !== false
        || basis.observed_at < observation.quota_observed_at || basis.observed_at - observation.quota_observed_at > 60)) {
    throw new EffectRuntimeRequestError("report continuation requires its original native user-only quota refusal and current usable allowance");
  }
}

/** One new report Turn in an isolated cascade after an untouched Antigravity timeout.
 * Preserves the failed Turn and its immutable artifacts without rewriting or resuming it.
 */
function admitReportTimeoutRecovery(params: JsonObject, request: JsonObject, session: JsonObject): void {
  if (request.report_timeout_recovery === undefined) {
    if (params.report_timeout_basis != null) throw new EffectRuntimeRequestError("timeout recovery lacks its original report");
    return;
  }
  if (request.report_quota_recovery !== undefined) {
    throw new EffectRuntimeRequestError("report continuation cannot combine quota and timeout recovery");
  }
  const recovery = requireJsonObject(request.report_timeout_recovery, "report timeout continuation");
  const observation = requireJsonObject(recovery.native_observation, "native timeout observation");
  const basis = requireJsonObject(params.report_timeout_basis, "original timeout failure basis");
  const original = requireJsonObject(basis.original, "original failed Chat Turn");
  const prior = requireJsonObject(original.loopx_request, "original report request");
  const result = requireJsonObject(requireJsonObject(original.response, "original response").native_loopx, "original failure");
  const failure = requireJsonObject(result.host_failure, "original host failure");
  const effects = requireJsonObject(result.effects, "original effects");
  const receipt = requireJsonObject(result.receipt, "original native receipt");
  const inspection = requireJsonObject(basis.inspection, "original native inspection");
  const recorded = requireJsonObject(inspection.recorded_effects, "original recorded effects");
  const actor = requireJsonObject(request.actor, "original report actor");
  const lineage = requireJsonObject(receipt.lineage, "original report lineage");
  const keys = Object.keys(request).filter(key => key !== "report_timeout_recovery");
  const accepting = params.turn == null && params.report_settlement_recovery == null;
  if (request.work_kind !== "report" || prior.work_kind !== "report"
      || prior.report_timeout_recovery !== undefined || prior.report_quota_recovery !== undefined
      || request.resume_turn_key !== undefined || prior.resume_turn_key !== undefined
      || Object.keys(recovery).sort().join() !== "native_observation,original_turn_id"
      || typeof original.turn_id !== "string" || !/^[a-f0-9]{32}$/.test(original.turn_id)
      || recovery.original_turn_id !== original.turn_id || original.session_id !== session.session_id
      || original.origin !== "native_loopx" || original.loopx_execution !== true || original.status !== "completed"
      || original.delta_count !== 0 || typeof original.upstream_turn_id !== "string" || !original.upstream_turn_id
      || Object.keys(prior).length !== keys.length
      || keys.some(key => !Object.hasOwn(prior, key) || (key === "turn_instance_id"
        ? request[key] !== String(prior[key]) + ".timeout-recovery"
        : !sameReportRequestField(key, prior[key], request[key])))
      || result.schema_version !== "loopx_turn_execution_v0" || result.ok !== false || result.mode !== "run_once"
      || result.status !== "failed" || result.result_kind !== "host_failure"
      || failure.schema_version !== "loopx_turn_host_failure_v0" || failure.attempt !== 1
      || effects.host_invoked !== true
      || ["state_written", "quota_spent", "scheduler_acknowledged"].some(key => effects[key] !== false || recorded[key] !== false)
      || receipt.ok !== true || receipt.failed_phase !== "host_execute" || receipt.status !== "failed"
      || JSON.stringify(receipt.completed_phases) !== "[]" || JSON.stringify(inspection.completed_phases) !== "[]"
      || lineage.goal_id !== actor.goal_id || lineage.agent_id !== actor.agent_id || lineage.todo_id !== request.todo_id
      || inspection.schema_version !== "loopx_turn_journal_inspection_v1" || inspection.ok !== true
      || ["goal_matches", "owner_matches", "turn_key_matches", "journal_consistent"].some(key => inspection[key] !== true)
      || inspection.journal_status !== "failed"
      || ![null, true].includes(recorded.host_invoked as null | boolean)
      || observation.adapter_kind !== "antigravity_ls"
      || typeof observation.thread_id !== "string" || !observation.thread_id
      || observation.turn_id !== original.upstream_turn_id
      || observation.cascade_idle !== true || observation.no_final_response !== true
      || observation.native_timeout !== true || observation.quota_available !== true
      || typeof observation.quota_observed_at !== "number" || !Number.isFinite(observation.quota_observed_at)
      || typeof basis.observed_at !== "number" || !Number.isFinite(basis.observed_at)
      || accepting && (basis.generation_present !== false
        || basis.observed_at < observation.quota_observed_at || basis.observed_at - observation.quota_observed_at > 60)) {
    throw new EffectRuntimeRequestError("report timeout continuation requires its original idle Antigravity timeout observation and current usable allowance");
  }
}

/** A native refusal before execution can owe governance, never a business replay. */
function admitReportSelectionRecovery(params: JsonObject, request: JsonObject, sessionId: unknown): void {
  if (params.report_selection_recovery == null) return;
  if (request.work_kind !== "report")
    throw new EffectRuntimeRequestError("selection recovery belongs only to its original report");
  const proof = requireJsonObject(params.report_selection_recovery, "original selection refusal");
  const original = requireJsonObject(proof.original, "original refused Chat Turn");
  const prior = requireJsonObject(original.loopx_request, "original refused request");
  const result = requireJsonObject(requireJsonObject(original.response, "original response").native_loopx, "native refusal");
  const refusal = readTurnSelectionRejection(result.selection_rejection, request.todo_id);
  const effects = requireJsonObject(result.effects, "original invocation effects");
  if (original.session_id !== sessionId || original.origin !== "native_loopx"
      || original.loopx_execution !== true || original.status !== "completed"
      || original.delta_count !== 0 || original.upstream_turn_id !== null
      || !sameReportRequest(prior, request)
      || result.schema_version !== "loopx_turn_execution_v0" || result.ok !== false
      || result.mode !== "run_once" || result.effects_scope !== "current_invocation"
      || result.error_code !== "turn_todo_selection_deferred" || result.resume_turn_key != null
      || refusal.state !== "deferred" || refusal.reason_code !== "autonomous_replan"
      || refusal.recovery_action !== "reenter_guard_without_selection"
      || refusal.status_health_ok !== true || refusal.contract_error_count !== 0
      || !(refusal.delivery_preemptions as unknown[]).includes("autonomous_replan")
      || Object.keys(effects).length !== 4
      || ["host_invoked", "state_written", "quota_spent", "scheduler_acknowledged"].some(key => effects[key] !== false)
      || proof.generation_present !== false) {
    throw new EffectRuntimeRequestError("report selection recovery requires the original proven pre-execution replan refusal");
  }
  if (proof.probe == null) return;
  const probe = requireJsonObject(proof.probe, "original host admission probe");
  const observed = requireJsonObject(probe.turn, "original probe Chat Turn");
  const journal = requireJsonObject(probe.journal, "canonical probe journal");
  const inspection = requireJsonObject(probe.inspection, "canonical probe inspection");
  const recovery = requireJsonObject(inspection.recovery_decision, "probe recovery decision");
  const recorded = requireJsonObject(inspection.recorded_effects, "probe effects");
  const plan = requireJsonObject(journal.plan, "probe plan");
  const route = requireJsonObject(plan.route, "probe route");
  const envelope = turnPlanWorkSource(plan, probe.source_number_tokens).work;
  const identity = requireJsonObject(requireJsonObject(requireJsonObject(plan.transaction, "probe transaction")
    .settlement_plan, "probe settlement").identity, "probe identity");
  const host = requireJsonObject(journal.host, "probe host");
  const actor = requireJsonObject(request.actor, "report actor");
  const runningHere = params.turn != null && requireJsonObject(params.turn, "current Chat Turn").turn_id === observed.turn_id
    && ["starting", "running"].includes(String(observed.status));
  const commonInvalid = observed.session_id !== sessionId || typeof observed.turn_id !== "string"
    || !/^[a-f0-9]{32}$/.test(observed.turn_id) || observed.turn_id === original.turn_id
    || observed.origin !== "native_loopx" || observed.loopx_execution !== true
    || observed.error_code != null || observed.error != null
    || !sameReportRequest(observed.loopx_request, request)
    || !(runningHere || observed.status === "completed"
      && JSON.stringify(requireJsonObject(observed.response, "probe response").native_loopx) === JSON.stringify(result))
    || journal.schema_version !== "loopx_turn_journal_v0" || !ENVELOPED_SHA256_PATTERN.test(String(journal.turn_key))
    || journal.goal_id !== envelope.goal_id || journal.host_attempt_count !== 1
    || host.kind !== request.host || host.executable !== "built-in"
    || inspection.schema_version !== "loopx_turn_journal_inspection_v1" || inspection.ok !== true
    || inspection.goal_matches !== true || inspection.owner_matches !== true || inspection.turn_key_matches !== true
    || inspection.journal_consistent !== true
    || recovery.action !== "return_existing" || recovery.reinvoke_host !== false
    || recorded.host_invoked !== true
    || ["state_written", "quota_spent", "scheduler_acknowledged"].some(key => recorded[key] !== false)
    || identity.goal_id !== envelope.goal_id || identity.agent_id !== envelope.agent_id
    || identity.goal_id !== actor.goal_id || identity.agent_id !== actor.agent_id
    || identity.turn_instance_id !== request.turn_instance_id + ".replan";
  if (commonInvalid) {
    throw new EffectRuntimeRequestError("report continuation requires its canonical host-only admission stop; retain all model or unknown work");
  }
  if (journal.status === "failed" && journal.result_kind === "validation_failed"
      && (journal.validation_stage === "host_result_contract"
        || journal.validation_stage === "task_postcondition")) {
    // Only once the blocking autonomous replan obligation is cleared elsewhere
    // may a report whose prior governance probe failed pre-commit validation
    // resume cleanly via one bounded .admission-resume carrier.
    const receipt = requireJsonObject(journal.receipt, "probe receipt");
    const eligibility = requireJsonObject(receipt.commit_eligibility, "probe commit eligibility");
    const guard = requireJsonObject(probe.current_guard, "current guard observation");
    if (inspection.journal_status !== "failed"
        || JSON.stringify(journal.completed_phases) !== JSON.stringify(["host_execute", "typed_result"])
        || receipt.ok !== true || receipt.failed_phase !== "validation" || receipt.status !== "failed"
        || ["writeback", "quota_spend", "scheduler_ack"].some(key => eligibility[key] !== false)
        || route.kind !== "replan_required"
        || route.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED
        || envelope.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED
        || identity.binding_kind !== "autonomous_replan"
        || guard.effective_action !== EffectiveAction.NORMAL_RUN
        || guard.replan_action_packet != null) {
      throw new EffectRuntimeRequestError("report continuation after validation failure requires a zero-write governance refusal and cleared replan");
    }
    return;
  }
  // The original host returned before calling its model when a fresh guard
  // no longer owed governance. Absence of output alone cannot prove that.
  const action = requireJsonObject(envelope.action, "probe action");
  const selected = requireJsonObject(action.selected_todo, "probe selected task");
  const stopped = requireJsonObject(journal.host_result, "probe host result");
  if (observed.delta_count !== 0 || observed.upstream_turn_id !== null
      || journal.status !== "stopped" || journal.result_kind !== "wait"
      || JSON.stringify(journal.completed_phases) !== JSON.stringify(["host_execute", "typed_result", "validation"])
      || stopped.schema_version !== "loopx_turn_result_v0" || stopped.turn_key !== journal.turn_key
      || stopped.result_kind !== "wait" || stopped.classification !== "report_replan_not_admitted"
      || inspection.journal_status !== "stopped"
      || route.kind !== "ready_for_host" || route.effective_action !== EffectiveAction.NORMAL_RUN
      || envelope.effective_action !== EffectiveAction.NORMAL_RUN || envelope.replan_action_packet != null
      || action.must_attempt !== true || action.delivery_allowed !== true || selected.todo_id !== identity.todo_id
      || typeof identity.todo_id !== "string" || !/^todo_[A-Za-z0-9_-]{1,100}$/.test(identity.todo_id)) {
    throw new EffectRuntimeRequestError("report continuation requires its canonical host-only admission stop; retain all model or unknown work");
  }
}

function codexTaskPermission(mode: unknown): boolean {
  return mode === "read_only" || mode === "workspace_write" || mode === "unrestricted_explicit";
}

const OAR_MANAGED_AGENT_ENDPOINTS = new Set(["agy-cli", "claude-code", "pi", "opencode"]);
const OAR_MANAGED_RUNTIME_IDS = new Set(["antigravity", "claude", "pi", "opencode"]);

function managedEndpoint(agent: unknown) {
  if (agent === "codex") return {host: "codex-app-server", adapter: "codex_app_server"} as const;
  if (typeof agent === "string" && OAR_MANAGED_AGENT_ENDPOINTS.has(agent)) {
    return {host: "oar", adapter: "oar_runtime"} as const;
  }
  return null;
}

function managedSessionHostForSession(session: JsonObject) {
  const endpoint = managedEndpoint(session.agent_id);
  return endpoint && session.executor_endpoint_id === session.agent_id && session.adapter_kind === endpoint.adapter
    ? endpoint.host : null;
}

function requireDeliveryWorktree(params: JsonObject, agentId: unknown): void {
  const decision = requireJsonObject(params.workspace_repair, "managed workspace admission");
  const guard = requireJsonObject(decision.workspace_guard, "independent worktree guard");
  if (typeof agentId !== "string" || decision.should_run !== true || decision.effective_action !== EffectiveAction.AGENT_WORKSPACE_REPAIR
      || decision.workspace_repair_allowed !== true || guard.agent_id !== agentId
      || guard.action !== "move_to_independent_worktree" || guard.required_workspace !== "independent_git_worktree"
      || guard.blocks_delivery !== true || guard.current_workspace !== "canonical_checkout"
      || (guard.repository_source !== "goal.repo" && !(guard.repository_source === "selected_todo.task_repository"
        && typeof guard.task_repository === "string" && guard.task_repository === params.registered_repository))) {
    throw new EffectRuntimeRequestError("the managed Goal cannot prepare this delivery worktree");
  }
}

/** Reconnecting transports never proves a read. A failed reader must present
 * its own client id in addition to the committed turn, then read again. */
function reconnectProofMatches(move: JsonObject): boolean {
  const stored = jsonObject(move.reconnect_evidence);
  if (!stored || !Array.isArray(stored.tail) || stored.session_id !== move.session_id
      || stored.turn_id !== move.reconnect_after_turn_id) return false;
  const last = jsonObject(stored.tail.at(-1));
  if (!last || last.turn_id !== stored.turn_id) return false;
  if (move.failed_read_client_turn_id === undefined) {
    return last.role === "agent" && stored.status === "completed";
  }
  const first = jsonObject(stored.tail.at(-2));
  return typeof move.failed_read_client_turn_id === "string" && !!move.failed_read_client_turn_id.trim()
    && stored.client_turn_id === move.failed_read_client_turn_id && stored.origin === "web"
    && stored.status === "failed" && typeof stored.completed_at === "string" && !!stored.completed_at.trim()
    && stored.same_request === true && stored.delta_count === 0 && stored.has_response === false && stored.turn_messages === 2
    && first?.role === "user" && first.turn_id === stored.turn_id && last.role === "error"
    && (stored.error_code === "usage_limit_exceeded" || stored.error_code === "quota_exhausted"
      || stored.error_code === "model_auth_unavailable");
}

/** Registration and current Goal lifetime are observed by the host, never by
 * a message or the selected executor/model. This creates no scheduling grant. */
export function admitManagedSessionIdentity(params: JsonObject): JsonObject {
  const goal = requireJsonObject(params.goal, "original registered Goal");
  let identity: JsonObject;
  try {
    identity = goalAgentConversationIdentity({goal_id: goal.goal_id, managed_agent_id: params.managed_agent_id});
  } catch {
    throw new EffectRuntimeRequestError("select an exact registered Goal and Agent");
  }
  if (params.goal_active !== true || !Array.isArray(goal.registered_agents)
      || !goal.registered_agents.includes(identity.managed_agent_id)
      || goal.goal_instance_id != null && (typeof goal.goal_instance_id !== "string"
        || !/^[A-Za-z0-9._-]{1,160}$/.test(goal.goal_instance_id))
      || params.workspace_path !== goal.workspace_path) {
    throw new EffectRuntimeRequestError("the managed Agent must belong to the active local Goal and workspace");
  }
  // A directory-bound executor needs its delivery checkout before the first
  // native thread exists. Only the normal workspace repair decision permits it.
  if (params.opening_worktree !== undefined) {
    const opening = requireJsonObject(params.opening_worktree, "managed opening");
    if (params.session != null || params.request != null || params.turn != null || params.handoff !== undefined
        || typeof opening.executor !== "string" || !OAR_MANAGED_AGENT_ENDPOINTS.has(opening.executor)
        || goal.registered_agents.length < 2
        || opening.goal_instance_id !== (goal.goal_instance_id ?? null)
        || typeof opening.session_id !== "string" || !/^[a-f0-9]{32}$/.test(opening.session_id)) {
      throw new EffectRuntimeRequestError("the initial managed workspace requires the original new member Session");
    }
    requireDeliveryWorktree(opening, identity.managed_agent_id);
    return {...identity, goal_instance_id: goal.goal_instance_id ?? null, prepare_worktree: true};
  }
  if (params.session != null) {
    const session = requireJsonObject(params.session, "original managed Session");
    const sessionHost = managedSessionHostForSession(session);
    if (resolveConversationScope(session).kind !== "owner_goal"
        || session.project_context != null || session.steward_context != null
        || session.session_mode !== "managed_runtime" || sessionHost === null
        || session.upstream_mode === "goal"
        || session.status === "closed" || session.goal_id !== goal.goal_id
        || (session.goal_instance_id ?? null) !== goal.goal_instance_id
        || session.managed_agent_id !== identity.managed_agent_id
        || session.managed_workspace_path !== goal.workspace_path || session.channel_id !== identity.channel_id) {
      throw new EffectRuntimeRequestError("the original managed Agent Session identity is unavailable");
    }
  }
  if (params.handoff !== undefined) {
    const source = requireJsonObject(params.session, "original managed Session");
    const move = requireJsonObject(params.handoff, "managed executor handoff");
    const host = managedSessionHostForSession(source);
    const target = typeof move.executor === "string" && OAR_MANAGED_AGENT_ENDPOINTS.has(move.executor);
    const reconnect = move.reconnect_after_turn_id !== undefined;
    if (!reconnect && (move.reconnect_evidence !== undefined || move.failed_read_client_turn_id !== undefined)) {
      throw new EffectRuntimeRequestError("only a reconnection may carry turn evidence");
    }
    if (reconnect) {
      const history = source.upstream_context_history;
      const prior = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
      // Only the just-published handoff may replace a missing transport.
      // Even an explicit pause supersedes that original session version.
      if (host !== "oar" || !target || move.executor !== source.agent_id || move.permission_only !== undefined
          || prior?.agent_id !== "codex" || prior.handoff_at !== source.updated_at || source.continue_goal != null
          || typeof source.upstream_thread_id !== "string" || !source.upstream_thread_id.trim()
          || typeof prior.thread_id !== "string" || !prior.thread_id.trim() || source.upstream_thread_id === prior.thread_id
          || source.managed_subscription != null
          || typeof move.reconnect_after_turn_id !== "string" || !/^[a-f0-9]{32}$/.test(move.reconnect_after_turn_id)
          || !reconnectProofMatches(move)
          || source.agent_model_id !== move.agent_model_id || source.requested_agent_model_id !== move.agent_model_id
          || (source.requested_agent_reasoning_effort ?? null) !== move.agent_reasoning_effort) {
        throw new EffectRuntimeRequestError("only the unchanged handoff receiver may reconnect");
      }
    }
    const checkout = source.managed_worktree == null
      ? goal.registered_agents.length === 1 && source.managed_worktree_registration == null
      : typeof source.managed_worktree === "string" && hasWorktreeRegistration(source);
    if (move.goal_id !== goal.goal_id || move.goal_instance_id !== (goal.goal_instance_id ?? null)
        || move.managed_agent_id !== identity.managed_agent_id
        || typeof move.session_id !== "string" || !/^[a-f0-9]{32}$/.test(move.session_id)
        || source.session_id !== move.session_id || source.status !== "ready" || source.active_turn_id != null
        || typeof move.if_session_updated_at !== "string" || !move.if_session_updated_at
        || source.updated_at !== move.if_session_updated_at || !checkout || source.parked_native_working != null
        || (host !== "codex-app-server" && host !== "oar")
        || source.upstream_mode !== (host === "oar" ? "default" : "chat")
        || move.from_executor !== source.agent_id
        || (move.permission_only === true
          ? move.executor !== "codex" || source.agent_id !== "codex" || move.subscription_slot !== undefined
          : !reconnect && move.executor === source.agent_id)
        || (!target && move.executor !== "codex")
        || move.confirm_unrestricted !== (move.if_permission_mode === "unrestricted_explicit")
        || (target ? move.if_permission_mode !== "unrestricted_explicit" : !codexTaskPermission(move.if_permission_mode))
        || (target && move.subscription_slot !== undefined) || params.request != null || params.turn != null) {
      throw new EffectRuntimeRequestError("handoff requires the unchanged idle managed member and a confirmed local executor");
    }
    return {...identity, goal_instance_id: goal.goal_instance_id ?? null, executor: move.executor,
      ...(reconnect && {reconnect_after_turn_id: move.reconnect_after_turn_id})};
  }
  return {...identity, goal_instance_id: goal.goal_instance_id ?? null};
}

function hasWorktreeRegistration(session: JsonObject): boolean {
  return typeof session.managed_worktree_registration === "string"
    && BARE_SHA256_PATTERN.test(session.managed_worktree_registration);
}

function matchesReplanAttempt(prior: JsonObject, request: JsonObject, attempt: string, obligation: unknown): boolean {
  if (obligation == null) return !attempt.startsWith("replan.");
  if (typeof obligation !== "string" || !obligation || request.todo_id != null) return false;
  const replan = "replan." + createHash("sha256").update(obligation).digest("hex").slice(0, 40);
  // Match the current Quota obligation, including later automatic reviews.
  if (attempt === replan) return true;
  const prefix = replan + ".review.", index = attempt.slice(prefix.length);
  return prior.automatic_advancement === true && attempt.startsWith(prefix)
    && /^[1-9][0-9]*$/u.test(index) && Number.isSafeInteger(Number(index));
}

/** The immediately preceding executor may differ. Never change the
 * revision set, checkout or actor and never authorize a task replay. */
function sameWorkAfterHandoff(session: JsonObject, request: JsonObject, prior: JsonObject, receiverStart?: bigint): boolean {
  const history = session.upstream_context_history;
  const previous = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
  const source = managedEndpoint(previous?.agent_id);
  if (!previous || !source || previous.agent_id === session.agent_id
      || typeof previous.thread_id !== "string" || !previous.thread_id
      || typeof session.upstream_thread_id !== "string" || !session.upstream_thread_id
      || previous.thread_id === session.upstream_thread_id
      || !isDeepStrictEqual(prior.loopx_request, {...request, host: source.host})) return false;
  // Original cutovers recorded only the endpoint. Within one transport
  // we must know the interruption preceded this particular handoff.
  if (previous.handoff_at === undefined) return source.host !== request.host
    && (receiverStart === undefined || Array.isArray(history) && history.length === 1);
  const end = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  const cutover = typeof previous.handoff_at === "string" ? parseTodoTimestampMicros(previous.handoff_at) : null;
  return end !== null && cutover !== null && end <= cutover
    && (receiverStart === undefined || cutover <= receiverStart);
}

/** Selection may reserve cadence or save an observation even if admission
 * changes before dispatch. Neither binds a task. Always recheck the offer. */
function unboundSelectionRejection(event: JsonObject, choiceTodoId: string): boolean {
  try {
    const refusal = readTurnSelectionRejection(event.selection_rejection, choiceTodoId);
    return refusal.schema_version === "loopx_turn_selection_rejection_v0"
      && refusal.source === "quota.should-run"
      && refusal.requested_todo_id === choiceTodoId
      && refusal.state === "rejected"
      && refusal.recovery_action === "reenter_guard_without_selection"
      && refusal.status_health_ok === true
      && refusal.contract_error_count === 0;
  } catch {
    return false;
  }
}

function unboundSelection(prior: JsonObject, request: JsonObject, basis: JsonObject, moved: boolean): boolean {
  const event = jsonObject(basis.selection_event), choice = jsonObject(event?.agent_selection);
  const completed = prior.status === "completed" && isDeepStrictEqual(jsonObject(prior.response)?.native_loopx, event);
  const interrupted = moved && prior.status === "interrupted" && prior.response === null;
  const effects = jsonObject(event?.effects);
  const rejectedChoice = completed && event?.error_code === "turn_todo_selection_rejected"
    && choice?.host_invoked === true && typeof choice.todo_id === "string" && !!choice.todo_id
    && unboundSelectionRejection(event, choice.todo_id);
  if (!event || !(completed || interrupted) || prior.has_error !== false || prior.error_code !== null
      || typeof prior.started_at !== "string" || typeof prior.first_event_at !== "string"
      || event.ok !== false || event.schema_version !== "loopx_turn_execution_v0" || event.mode !== "run_once"
      || event.effects_scope !== "current_invocation"
      || (!rejectedChoice && choice?.todo_id !== null)
      || !effects || Object.keys(effects).length !== 4 || typeof effects.state_written !== "boolean"
      || effects.scheduler_acknowledged !== false || effects.quota_spent !== false
      || effects.host_invoked !== choice?.host_invoked || (event.replayed != null && event.replayed !== false)
      || !Object.keys(event).every(k => ["ok", "schema_version", "mode", "effects", "effects_scope",
        "agent_selection", "error_code", "quota_reset_seconds", "selection_required", "selection_rejection",
        "turn_instance_id", "replayed", "turn_start_capability_hook_dispatch"].includes(k))
      || !repeatableTurnStart(event, completed))
    return false;
  const unselected = event.selection_required === undefined && event.turn_instance_id === undefined;
  if (choice.host_invoked === false) {
    return completed && unselected && Object.keys(choice).length === 2 && event.quota_reset_seconds === undefined
      && event.selection_rejection === undefined
      && (event.error_code === "quota_canonical_source_changed" || event.error_code === "goal_authority_unavailable");
  }
  return choice.host_invoked === true
    && Object.keys(choice).every(k => ["host_invoked", "todo_id", "usage"].includes(k))
    && ((rejectedChoice && unselected && event.quota_reset_seconds === undefined)
      || (event.selection_rejection === undefined
        && (unselected && (event.error_code === undefined || event.error_code === "quota_exhausted"
            || (interrupted && event.error_code === "interrupted"))
          || event.error_code === "action_selection_required" && event.selection_required === true
            && event.turn_instance_id === request.turn_instance_id)));
}

/** The same failed worker receipt and ledger must qualify for both
 * direct retries and a new choice following a rejected selector. */
function quotaWorkerRefusal(
  actor: JsonObject, todoId: string, result: JsonObject, basis: JsonObject,
): boolean {
  const receipt = jsonObject(result.receipt), lineage = jsonObject(receipt?.lineage);
  const eligibility = jsonObject(receipt?.commit_eligibility);
  const inspection = jsonObject(basis.inspection), recorded = jsonObject(inspection?.recorded_effects);
  return repeatableTurnStart(result, true) && isQuotaExhaustedHostFailure(result)
    && result.quota_slot_spend_count === 0
    && typeof result.resume_turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key)
    && receipt?.turn_key === result.resume_turn_key && receipt.status === "failed"
    && receipt.result_kind === "host_failure" && receipt.failed_phase === "host_execute"
    && isDeepStrictEqual(receipt.completed_phases, [])
    && eligibility?.writeback === false && eligibility.quota_spend === false && eligibility.scheduler_ack === false
    && lineage !== null && lineage.goal_id === actor.goal_id && lineage.agent_id === actor.agent_id && lineage.todo_id === todoId
    && basis.journal === "zero_write"
    && inspection?.schema_version === "loopx_turn_journal_inspection_v1" && inspection.ok === true
    && inspection.journal_consistent === true && inspection.journal_status === "failed"
    && inspection.goal_matches === true && inspection.owner_matches === true && inspection.turn_key_matches === true
    && isDeepStrictEqual(inspection.completed_phases, [])
    && recorded?.state_written === false && recorded.quota_spent === false && recorded.scheduler_acknowledged === false;
}

/** Both selectors must pass their own admission checks. The remaining
 * admission slot can follow a quota reset, or a verified executor handoff
 * between the two selections or after both of them. */
function selectionRetry(session: JsonObject, request: JsonObject, prior: JsonObject, basis: JsonObject,
                        sameRequest: boolean): boolean {
  const source = jsonObject(basis.selection_source);
  const instance = String(request.turn_instance_id).slice(0, -".precommit-retry".length);
  const end = typeof source?.completed_at === "string" ? parseTodoTimestampMicros(source.completed_at) : null;
  const start = typeof prior.started_at === "string" ? parseTodoTimestampMicros(prior.started_at) : null;
  if (!source || prior.status !== "completed" || source.session_id !== session.session_id
      || source.origin !== "native_loopx" || source.client_turn_id !== "managed." + instance.slice("managed-session.".length)
      || end === null || start === null || end >= start) return false;
  const original = {...request, turn_instance_id: instance};
  if (source.response !== undefined) {
    const result = jsonObject(jsonObject(source.response)?.native_loopx);
    const choice = jsonObject(result?.agent_selection), effects = jsonObject(result?.effects);
    const actor = jsonObject(request.actor), choices = jsonObject(request.advancement_choices);
    return sameRequest && isDeepStrictEqual(source.loopx_request, original)
      && source.automatic_advancement === true && source.delta_count === 0
      && jsonObject(basis.selection_event)?.error_code === "action_selection_required"
      && !!result && repeatableFailure(source, result) && result.replayed === false
      && effects?.state_written === false && effects.host_invoked === true
      && effects.quota_spent === false && effects.scheduler_acknowledged === false
      && choice?.host_invoked === true && typeof choice.todo_id === "string"
      && !!choices && Object.hasOwn(choices, choice.todo_id) && !!actor
      && quotaWorkerRefusal(actor, choice.todo_id, result, source);
  }
  if (sameRequest) {
    return sameWorkAfterHandoff(session, original, source, start)
      || (basis.selection_quota_recovery === true && isDeepStrictEqual(source.loopx_request, original));
  }
  // The caller proved sameWorkAfterHandoff for the second attempt. Require
  // a dated cutover and the same previous host for both selectors.
  const history = session.upstream_context_history;
  const previous = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
  const completed = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  return typeof previous?.handoff_at === "string" && completed !== null && start <= completed
    && isDeepStrictEqual(source.loopx_request, {...jsonObject(prior.loopx_request), turn_instance_id: instance});
}

function repeatableFailure(prior: JsonObject, result: JsonObject): boolean {
  return prior.status === "completed" && prior.error_code == null && prior.has_error !== true
    && result.schema_version === "loopx_turn_execution_v0" && result.mode === "run_once"
    && result.ok === false && (result.replayed == null || result.replayed === false)
    && repeatableTurnStart(result);
}

function preHostRefusalCode(code: unknown): boolean {
  return code === "lock_acquire_timeout" || code === "quota_canonical_source_changed";
}

function refusedBeforeHost(result: JsonObject, effects: JsonObject, journal: unknown): boolean {
  const selection = jsonObject(result.agent_selection);
  const plannedLockTimeoutKey = result.error_code === "lock_acquire_timeout"
    && typeof result.resume_turn_key === "string"
    && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key);
  return effects.state_written === false && effects.quota_spent === false && effects.scheduler_acknowledged === false
    && result.effects_scope === "current_invocation" && effects.host_invoked === false
    && (result.agent_selection == null || (selection?.host_invoked === false && selection.todo_id == null))
    && (result.resume_turn_key == null || plannedLockTimeoutKey)
    && (result.quota_slot_spend_count == null || result.quota_slot_spend_count === 0)
    && result.status == null && result.result_kind == null && result.receipt == null && journal === "absent";
}

/** A historical observation, never retry permission. The ledger must separately
 * prove that the entire handoff generation has no other activity. */
function unstartedHandoffReview(session: JsonObject, request: JsonObject, basis: JsonObject): boolean {
  const base = request.turn_instance_id;
  if (request.host !== "oar" || request.work_kind !== "native_turn" || request.todo_id !== null
      || typeof base !== "string" || !/^managed-session\.replan\.[a-f0-9]{40}$/u.test(base)
      || !Array.isArray(basis.attempts) || !basis.attempts.length) return false;
  let last: bigint | null = null;
  for (const [index, value] of basis.attempts.entries()) {
    const attempt = jsonObject(value);
    const prior = jsonObject(attempt?.prior);
    const result = jsonObject(jsonObject(prior?.response)?.native_loopx);
    const instance = index === 0 ? base : `${base}.quota-retry.${index}`;
    if (!prior || prior.session_id !== session.session_id || prior.origin !== "native_loopx"
        || prior.automatic_advancement !== true || prior.loopx_execution !== true
        || prior.client_turn_id !== "managed." + instance.slice("managed-session.".length)
        || !isDeepStrictEqual(prior.loopx_request, {...request, turn_instance_id: instance})
        || !result || result.agent_selection != null || result.turn_start_capability_hook_dispatch == null
        || (index === 0 && result.resume_turn_key == null)
        || !refusedReviewStart(prior, attempt?.journal)) return false;
    for (const time of [prior.created_at, prior.started_at, prior.first_event_at, prior.completed_at]) {
      const at = typeof time === "string" ? parseTodoTimestampMicros(time) : null;
      if (at === null || (last !== null && at < last)) return false;
      last = at;
    }
  }
  return true;
}

/** Recheck all current work constraints for each bounded retry. */
function retryBeforeStart(session: JsonObject, request: JsonObject, basis: JsonObject): boolean {
  const prior = jsonObject(basis.prior);
  const response = jsonObject(prior?.response);
  const result = jsonObject(response?.native_loopx);
  const effects = jsonObject(result?.effects);
  const actor = requireJsonObject(request.actor, "managed actor");
  const instance = String(request.turn_instance_id);
  const operation = instance.slice("managed-session.".length);
  const attempt = prior?.status === "failed" && operation.endsWith(".precommit-retry")
    ? operation.slice(0, -".precommit-retry".length) : operation;
  const oarInputRefusal = request.host === "oar" && basis.oar_prestart_refusal === true
    && result?.error_code === "input_too_large"
    && typeof prior?.upstream_turn_id === "string" && prior.upstream_turn_id.length > 0;
  if (session.continue_goal !== true || request.work_kind !== "native_turn"
      || request.creation_request !== undefined || !instance.startsWith("managed-session.")
      || !prior || prior.session_id !== session.session_id || prior.client_turn_id !== "managed." + operation
      || prior.origin !== "native_loopx" || prior.loopx_execution !== true
      || prior.delta_count !== 0 || (prior.upstream_turn_id != null && !oarInputRefusal)
      || basis.cooled !== true || basis.before_start !== true
      || !matchesReplanAttempt(prior, request, attempt, basis.obligation)) return false;
  const codex = request.host === "codex-app-server";
  const sameRequest = isDeepStrictEqual(prior.loopx_request, request);
  const automatic = prior.automatic_advancement === true && basis.journal === "absent" && basis.obligation == null
    && request.registered_watch === undefined && request.idle_delegation === undefined
    && operation.startsWith("advancement.") && (request.advancement_choices !== undefined || request.todo_id != null)
    && session.status === "ready" && session.active_turn_id == null;
  const moved = automatic && sameWorkAfterHandoff(session, request, prior);
  if (basis.selection_event !== undefined) {
    const receiver = operation.endsWith(".precommit-retry");
    return automatic && (sameRequest || moved) && request.advancement_choices !== undefined
      && /^advancement\.choice\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?(?:\.precommit-retry)?$/u.test(operation)
      && (receiver
        ? selectionRetry(session, request, prior, basis, sameRequest)
        : basis.selection_source === undefined && basis.selection_quota_recovery === undefined)
      && unboundSelection(prior, request, basis, moved);
  }
  if (!sameRequest && !moved) {
    // The current checkout and Goal lifetime have already been admitted.
    // An automatic attempt that never started may predate checkout isolation.
    // Only that one directory change is allowed, never a different revision.
    // Before the origin flag, only the automatic path supplied a choice
    // set, validated by requireAdvancementChoices. Explicit IDs are arbitrary.
    const legacyChoice = prior.automatic_advancement === undefined && request.advancement_choices !== undefined;
    if (!codex || basis.journal !== "absent" || basis.obligation != null || (!legacyChoice && prior.automatic_advancement !== true)
        || request.registered_watch !== undefined || !operation.startsWith("advancement.")
        || (request.advancement_choices === undefined && request.todo_id === null)
        || typeof session.managed_worktree !== "string" || actor.workspace_path !== session.managed_worktree
        || !hasWorktreeRegistration(session)
        || !isDeepStrictEqual(prior.loopx_request, {
          ...request, actor: {...actor, workspace_path: session.managed_workspace_path},
        })) return false;
  }
  const changed = result?.error_code === "quota_canonical_source_changed";
  const refused = preHostRefusalCode(result?.error_code);
  if (!sameRequest && moved && !refused) return false;
  if (prior.status === "failed") {
    return codex && prior.error_code === "model_auth_unavailable" && prior.started_at === null && prior.first_event_at === null
      && prior.response === null && prior.upstream_turn_id === null && basis.journal === "absent"
      && !operation.endsWith(".admission-retry");
  }
  if (!result || !effects || !repeatableFailure(prior, result)) return false;
  if (result.error_code === "stale_goal_authority") {
    // The journal still blocks replay. Only a refused launch corroborated by
    // the original idle thread and Quota can offer a fresh admission once.
    const launch = jsonObject(basis.refused_launch), original = jsonObject(basis.observation);
    const current = jsonObject(basis.inspection);
    return codex && sameRequest && prior.automatic_advancement === true && basis.obligation == null
      && (session.upstream_context_history == null || isDeepStrictEqual(session.upstream_context_history, []))
      && /^advancement\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/.test(operation)
      && request.registered_watch === undefined && request.advancement_choices === undefined
      && typeof request.todo_id === "string" && !!request.todo_id && result.agent_selection == null
      && result.effects_scope === "current_invocation" && result.receipt == null && result.result_kind == null
      && result.status == null && result.quota_slot_spend_count == null && basis.journal === "unknown"
      && isDeepStrictEqual(effects, {host_invoked: null, state_written: null, quota_spent: null, scheduler_acknowledged: null})
      && typeof basis.idle_thread === "string" && !!basis.idle_thread && session.upstream_thread_id === basis.idle_thread
      && typeof result.resume_turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key)
      && launch?.source_thread_id === basis.idle_thread && launch.turn_key === result.resume_turn_key
      && launch.attempts === 1 && launch.result_present === false
      && launch.settlement_phase === "open" && launch.recorded === false
      && original?.scope === "original_turn" && original.status === "observed" && unresolvedHostStart(original)
      && current?.schema_version === "loopx_turn_journal_inspection_v1" && current.ok === true
      && current.goal_matches === true && current.owner_matches === true && current.turn_key_matches === true
      && isDeepStrictEqual(current.host_attempt_usage, {recorded_attempts: 1, measurements: [], unobserved_attempts: 1})
      && unresolvedHostStart(current);
  }
  // Admission already bound the host to this session. A refusal before any
  // model started has the same evidence on all hosts. Only legacy Codex
  // lock failures may use the original checkout migration above.
  if (refused) {
    if ((changed || !codex) && ((!sameRequest && !moved) || prior.automatic_advancement !== true)) return false;
    return refusedBeforeHost(result, effects, basis.journal);
  }
  if (effects.state_written !== false
      || effects.quota_spent !== false || effects.scheduler_acknowledged !== false) return false;
  const receipt = jsonObject(result.receipt), lineage = jsonObject(receipt?.lineage);
  const eligibility = jsonObject(receipt?.commit_eligibility);
  const inspection = jsonObject(basis.inspection), recovery = jsonObject(inspection?.recovery_decision);
  const zeroWriteHostFailure = basis.journal === "zero_write"
    && effects.host_invoked === true && result.status === "failed" && result.result_kind === "host_failure"
    && result.replayed === false && result.quota_slot_spend_count === 0 && result.agent_selection == null
    && eligibility?.writeback === false && eligibility.quota_spend === false && eligibility.scheduler_ack === false
    && typeof result.resume_turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key)
    && receipt?.turn_key === result.resume_turn_key && receipt.status === "failed" && receipt.result_kind === "host_failure"
    && receipt.failed_phase === "host_execute" && isDeepStrictEqual(receipt.completed_phases, [])
    && lineage?.goal_id === actor.goal_id && lineage?.agent_id === actor.agent_id
    && inspection?.schema_version === "loopx_turn_journal_inspection_v1" && inspection.ok === true
    && inspection.journal_consistent === true && inspection.journal_status === "failed"
    && inspection.goal_matches === true && inspection.owner_matches === true && inspection.turn_key_matches === true
    && isDeepStrictEqual(inspection.completed_phases, []) && recovery?.action === "continue" && recovery.retry_failed === true
    && recovery.can_continue === true && recovery.reinvoke_host === true && recovery.resume_from === "host_execute";
  if (oarInputRefusal) {
    const matchesWork = basis.obligation != null
      ? lineage?.replan_obligation_id === basis.obligation
      : (request.registered_watch === undefined && request.advancement_choices === undefined
        && typeof request.todo_id === "string" && !!request.todo_id
        && /^advancement\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/u.test(operation)
        && lineage?.todo_id === request.todo_id && lineage?.replan_obligation_id == null);
    return sameRequest && prior.automatic_advancement === true && zeroWriteHostFailure && matchesWork
      && isDeepStrictEqual(inspection?.recorded_effects, {
        host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false,
      })
      && isDeepStrictEqual(inspection?.effects, []);
  }
  if (!codex) return false;
  return basis.obligation != null && zeroWriteHostFailure
    && typeof basis.idle_thread === "string" && !!basis.idle_thread && session.upstream_thread_id === basis.idle_thread
    && lineage?.replan_obligation_id === basis.obligation;
}

/** A bound retry can move with the task only when the failed attempt
 * falls inside the outgoing executor's recorded tenure. */
function boundQuotaHandoff(session: JsonObject, request: JsonObject, prior: JsonObject, nowMs: number): boolean {
  const history = session.upstream_context_history;
  if (!Array.isArray(history) || typeof jsonObject(history.at(-1))?.handoff_at !== "string"
      || !Number.isSafeInteger(nowMs) || !sameWorkAfterHandoff(session, request, prior, BigInt(nowMs) * 1000n)) return false;
  const start = typeof prior.started_at === "string" ? parseTodoTimestampMicros(prior.started_at) : null;
  const end = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  if (start === null || end === null || start > end) return false;
  if (history.length === 1) return true;
  const entered = jsonObject(history.at(-2))?.handoff_at;
  const lower = typeof entered === "string" ? parseTodoTimestampMicros(entered) : null;
  return lower !== null && lower <= start;
}

function failedBeforeDispatch(turn: JsonObject): boolean {
  return turn.status === "failed" && turn.response === null && turn.upstream_turn_id === null
    && turn.delta_count === 0 && turn.first_event_at === null && typeof turn.error_code === "string"
    && ["resume_failed", "runtime_unavailable", "model_auth_unavailable", "server_restarted"].includes(turn.error_code);
}

/** The short retry must follow a matching unstarted attempt in the same slot. */
function resumeFailureAfterRefusal(
  request: JsonObject, slot: string, basis: JsonObject, retry: JsonObject, stop: bigint,
): boolean {
  const first = jsonObject(basis.preparation_source);
  if (!first || first.session_id !== retry.session_id || first.client_turn_id !== "managed." + slot
      || first.origin !== "native_loopx" || first.loopx_execution !== true || first.automatic_advancement !== true
      || retry.started_at !== null || retry.error_code !== "resume_failed"
      || !isDeepStrictEqual(first.loopx_request, {...request, turn_instance_id: "managed-session." + slot})) return false;
  const end = typeof first.completed_at === "string" ? parseTodoTimestampMicros(first.completed_at) : null;
  const next = typeof retry.created_at === "string" ? parseTodoTimestampMicros(retry.created_at) : null;
  if (end === null || next === null || end >= next || next > stop) return false;
  if (basis.obligation == null) {
    return failedBeforeDispatch(first) && first.started_at === null && first.error_code === "resume_failed";
  }
  return refusedReviewStart(first, basis.journal);
}

function refusedReviewStart(prior: JsonObject, journal: unknown): boolean {
  const result = jsonObject(jsonObject(prior.response)?.native_loopx);
  const effects = jsonObject(result?.effects);
  return prior.delta_count === 0 && prior.upstream_turn_id === null && result !== null && effects !== null
    && preHostRefusalCode(result.error_code)
    && repeatableFailure(prior, result) && refusedBeforeHost(result, effects, journal);
}

/** One delayed retry sequence per slot, including automatic reviews. */
function quotaRecoveryAttempt(
  session: JsonObject,
  request: JsonObject,
  basis: JsonObject,
): {retry_allowed: true; retry_operation: string} | {retry_allowed: false; next_eligible_at_ms?: number} {
  const prior = jsonObject(basis.prior);
  const response = jsonObject(prior?.response);
  const result = jsonObject(response?.native_loopx);
  const effects = jsonObject(result?.effects);
  const actor = requireJsonObject(request.actor, "managed actor");
  const instance = String(request.turn_instance_id);
  const operation = instance.slice("managed-session.".length);
  if (session.continue_goal !== true || session.status !== "ready" || session.active_turn_id != null
      || request.work_kind !== "native_turn" || request.creation_request !== undefined
      || request.registered_watch !== undefined || request.idle_delegation !== undefined
      || !instance.startsWith("managed-session.")
      || !prior || prior.session_id !== session.session_id || prior.client_turn_id !== "managed." + operation
      || prior.origin !== "native_loopx" || prior.loopx_execution !== true || prior.automatic_advancement !== true) {
    return {retry_allowed: false};
  }
  const sameRequest = isDeepStrictEqual(prior.loopx_request, request);
  const completedMicros = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  const nowMs = typeof basis.now_ms === "number" && Number.isFinite(basis.now_ms) ? basis.now_ms : null;
  // Derive the next slot and backoff from the exact recorded attempt. A caller
  // cannot restart the exponential delay by submitting a smaller ordinal.
  if (completedMicros === null || nowMs === null) return {retry_allowed: false};
  const review = basis.obligation != null;
  const numbered = /^(.+)\.quota-retry\.([1-9][0-9]*)$/u.exec(operation);
  const preliminary = /^(.+?)\.(precommit-retry(?:\.admission-retry)?|admission-retry)$/u.exec(operation);
  const slot = numbered?.[1] ?? preliminary?.[1] ?? operation;
  const ordinal = Number(numbered?.[2] ?? 0);
  const choices = request.advancement_choices !== undefined;
  const refusedReview = review && numbered !== null && refusedReviewStart(prior, basis.journal);
  // The ordinary precommit path handles clean primary attempts. Local hook
  // writes need the same journal inspection as later quota retries.
  const primary = !review && !numbered && !preliminary;
  if (review) {
    if (choices || request.material_review_page_ref !== undefined
        || basis.pre_dispatch_recovery !== true
        || (!refusedReview && (prior.started_at !== null || prior.error_code !== "resume_failed"))
        || !matchesReplanAttempt(prior, request, slot, basis.obligation)) {
      return {retry_allowed: false};
    }
  } else {
    const task = /^advancement\.(choice\.)?[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/u.exec(slot);
    if (!task || Boolean(task[1]) !== choices) return {retry_allowed: false};
    if (primary && (choices || !sameRequest || basis.pre_dispatch_recovery === true
        || effects?.state_written !== true)) return {retry_allowed: false};
  }
  // A review can fail on its first preparation. Tasks exhaust their short retries first.
  const firstAttempt = review || primary ? 1 : preliminary?.[2] === "precommit-retry.admission-retry" ? 3 : 2;
  const quotaAttempt = firstAttempt + ordinal;
  if (!Number.isSafeInteger(quotaAttempt)
      || (basis.quota_attempt !== undefined && basis.quota_attempt !== quotaAttempt)) return {retry_allowed: false};
  const retryOperation = primary ? `${slot}.precommit-retry` : `${slot}.quota-retry.${ordinal + 1}`;
  const afterDelay = (seconds: number) => {
    const dueMs = Number(completedMicros / 1000n) + seconds * 1000;
    return nowMs < dueMs
      ? {retry_allowed: false as const, next_eligible_at_ms: dueMs}
      : {retry_allowed: true as const, retry_operation: retryOperation};
  };
  if (basis.pre_dispatch_recovery === true) {
    const validTarget = review || choices
      ? request.todo_id === null
      : typeof request.todo_id === "string" && !!request.todo_id;
    if (!sameRequest || !validTarget || basis.journal !== "absent" || (!refusedReview && !failedBeforeDispatch(prior))) {
      return {retry_allowed: false};
    }
    if (preliminary && (preliminary[2] !== "precommit-retry"
        || !resumeFailureAfterRefusal(request, slot, basis, prior, completedMicros))) {
      return {retry_allowed: false};
    }
    const backoffSeconds = Math.min(3600, 60 * (2 ** Math.min(quotaAttempt - 1, 6)));
    return afterDelay(backoffSeconds);
  }
  if (prior.status !== "completed" || prior.error_code != null || prior.has_error === true
      || !result || result.ok !== false || result.schema_version !== "loopx_turn_execution_v0"
      || result.mode !== "run_once" || (result.replayed != null && result.replayed !== false)
      || !effects || effects.quota_spent !== false
      || effects.scheduler_acknowledged !== false) {
    return {retry_allowed: false};
  }
  let qualified = false;
  if (request.advancement_choices !== undefined) {
    const event = jsonObject(basis.selection_event);
    const selectionQuota = event?.error_code === "quota_exhausted" || basis.selection_quota_exhausted === true;
    const selectionRejected = event?.error_code === "turn_todo_selection_rejected"
      && basis.selection_rejected === true;
    qualified = sameRequest && request.todo_id === null && basis.journal === "absent"
      && unboundSelection(prior, request, basis, false)
      && (selectionQuota || selectionRejected);
    if (qualified && selectionRejected) {
      const backoffSeconds = Math.min(3600, 60 * (2 ** Math.min(quotaAttempt - 1, 6)));
      return afterDelay(backoffSeconds);
    }
  } else if (typeof request.todo_id === "string" && !!request.todo_id) {
    qualified = result.agent_selection == null && quotaWorkerRefusal(actor, request.todo_id, result, basis)
      && (effects.state_written === false || (effects.host_invoked === true && result.replayed === false))
      && (sameRequest || (effects.host_invoked === true && result.replayed === false
        && boundQuotaHandoff(session, request, prior, nowMs)));
  }
  if (!qualified) return {retry_allowed: false};
  return afterDelay(quotaCooldownSeconds(result, quotaAttempt));
}

function requireAdvancementChoices(request: JsonObject, session: JsonObject, turn: JsonObject | null): void {
  const entries = Object.entries(requireJsonObject(request.advancement_choices, "automatic advancement revisions"));
  if (request.work_kind !== "native_turn" || (!turn && session.continue_goal !== true) || request.todo_id !== null ||
      request.creation_request !== undefined || entries.length < 2 ||
      entries.some(([id, rev]) => !/^todo_[A-Za-z0-9_-]{1,100}$/.test(id) || typeof rev !== "string" || !/^advancement\.[a-f0-9]{40}$/.test(rev))) {
    throw new EffectRuntimeRequestError("automatic choice requires original Todo revisions on an opted-in conversation");
  }
  const digest = createHash("sha256").update(entries.map(([, value]) => value).sort().join("|")).digest("hex").slice(0, 40);
  const base = `managed-session.advancement.choice.${digest}`;
  if (request.turn_instance_id !== base && !String(request.turn_instance_id).startsWith(base + ".")) {
    throw new EffectRuntimeRequestError("automatic choice belongs to a different set of Todo revisions");
  }
}

/** Local owner Sessions reuse the same governed Turn host. Registration is a
 * selection, not a grant: the native Turn owner still admits the actual work.
 * A bound steward keeps its stricter provider/source admission below.
 */
export function admitManagedSessionTurn(params: JsonObject): JsonObject {
  const session = requireJsonObject(params.session, "managed Session");
  const goal = requireJsonObject(params.goal, "original Goal");
  const request = requireJsonObject(params.request, "native Turn request");
  const actor = requireJsonObject(request.actor, "managed Session actor");
  const turn = params.turn == null ? null : requireJsonObject(params.turn, "current Chat Turn");
  admitManagedSessionIdentity({...params, managed_agent_id: actor.agent_id, workspace_path: goal.workspace_path});
  const expectedHost = managedSessionHostForSession(session);
  if (expectedHost === null) {
    throw new EffectRuntimeRequestError("the original managed Agent Session identity is unavailable");
  }
  // A linked Git checkout changes the delivery directory only. Registration,
  // lifetime and owner scope remain tied to the original Goal above.
  const checkout = session.managed_worktree;
  const restoring = params.missing_worktree !== undefined;
  const absent = params.absent_checkout !== undefined;
  if ((restoring ? params.missing_worktree : absent ? params.absent_checkout : params.observed_worktree) !== checkout ||
      (checkout !== undefined && (typeof checkout !== "string" || checkout === goal.workspace_path
        || !(posix.isAbsolute(checkout) || win32.isAbsolute(checkout))))) {
    throw new EffectRuntimeRequestError("the original managed worktree is unavailable");
  }
  if (absent) {
    const contract = jsonObject(params.workspace_contract);
    const preview = !turn && request.turn_instance_id === "managed-session.preview" && request.todo_id === null;
    const independent = typeof request.todo_id === "string" && contract?.todo_id === request.todo_id
      && contract.requirement === "not_required" && session.continue_goal === true;
    if (restoring || params.observed_worktree !== undefined || !hasWorktreeRegistration(session)
        || request.work_kind !== "native_turn" || request.advancement_choices !== undefined
        || request.creation_request !== undefined || !(preview || independent)) {
      throw new EffectRuntimeRequestError("this task requires its original managed worktree");
    }
  }
  const delivery = absent ? goal.workspace_path : checkout ?? goal.workspace_path;
  const fields = ["schema_version", "goal_id", "goal_instance_id", "agent_id", "session_id", "workspace_path"];
  if (Object.keys(actor).some(key => !fields.includes(key))
      || actor.schema_version !== "loopx_managed_session_actor_v0"
      || actor.goal_id !== goal.goal_id || actor.goal_instance_id !== goal.goal_instance_id
      || actor.workspace_path !== delivery
      || actor.session_id !== session.session_id
      || typeof actor.agent_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$/.test(actor.agent_id)
      || typeof actor.session_id !== "string" || !/^[a-f0-9]{32}$/.test(actor.session_id)) {
    throw new EffectRuntimeRequestError("the native Turn must retain its original managed Session and Goal lifetime");
  }
  const baseFields = ["operation", "host", "actor", "turn_instance_id", "todo_id", "validation_command", "work_kind"];
  if (request.work_kind === "owner_instruction") {
    // A local operator can direct the active Loop. This grants no scheduler,
    // Todo, validation, delegation, or settlement authority.
    const mode = expectedHost === "oar" ? "unrestricted_explicit" :
      session.managed_permission_mode === undefined ? "workspace_write" : session.managed_permission_mode;
    const instance = request.turn_instance_id;
    const instructionFields = [...baseFields, "executor_id", "permission_mode"];
    const paths = typeof delivery === "string" && posix.isAbsolute(delivery) ? posix : win32;
    if (request.operation !== "native_turn" || request.host !== expectedHost || request.executor_id !== session.agent_id
        || request.permission_mode !== mode || (mode !== "workspace_write" && mode !== "unrestricted_explicit")
        || request.todo_id !== null || request.validation_command !== null
        || Object.keys(request).some(key => !instructionFields.includes(key))
        || typeof instance !== "string" || !/^managed-session\.[A-Za-z0-9._:-]{1,120}$/.test(instance)
        || session.upstream_mode !== (expectedHost === "oar" ? "default" : "chat")
        || session.loopx_tools === true || jsonObject(session.loopx_mode)?.enabled === true
        || typeof delivery !== "string" || !paths.isAbsolute(delivery)
        || paths.resolve(delivery) !== delivery || delivery === paths.parse(delivery).root || restoring
        || (turn && (turn.origin !== "web" || turn.session_id !== session.session_id || turn.turn_id !== session.active_turn_id
          || turn.loopx_execution !== true || !["starting", "running"].includes(String(turn.status))
          || turn.client_turn_id !== "managed.input." + instance.slice("managed-session.".length)
          || turn.collaboration_request !== undefined || JSON.stringify(turn.loopx_request) !== JSON.stringify(request)))) {
      throw new EffectRuntimeRequestError("the original managed instruction or its permission is no longer current");
    }
    const policy = expectedHost === "oar" ? {type: mode, permissionMode: mode, workspacePath: delivery,
      sandboxEnforced: false, readOnlyEnforced: false} : codexWritePolicy(delivery, mode === "unrestricted_explicit", false);
    // The exact owner input is dispatched directly, without manager framing.
    return {actor, workspace_path: delivery, instruction_policy: policy, defer_manager_status: true};
  }
  const observationOnly = request.work_kind === "monitor";
  const reportWork = request.work_kind === "report";
  const scheduledWork = request.work_kind === "scheduled_task";
  const requestFields = [...baseFields,
    ...(request.creation_request === undefined ? [] : ["creation_request"]),
    ...(request.advancement_choices === undefined ? [] : ["advancement_choices"]),
    ...(request.idle_delegation === undefined ? [] : ["idle_delegation"]),
    ...(request.material_review_page_ref === undefined ? [] : ["material_review_page_ref"]),
    ...(request.registered_watch === undefined ? [] : ["registered_watch"]),
    ...(observationOnly ? ["monitor_deadline", "monitor_lease_version", "monitor_restart_recovery"] : []),
    ...(reportWork ? ["report_window_id", "report_subscription_revision", "report_quota_recovery", "report_timeout_recovery"] : []),
    ...(scheduledWork ? ["schedule_window_id", "schedule_subscription_revision"] : [])];
  if (Object.keys(request).some(key => !requestFields.includes(key))
      || request.operation !== "native_turn" || request.host !== expectedHost || !["native_turn", "monitor", "report", "scheduled_task"].includes(String(request.work_kind))
      || request.validation_command !== null
      || typeof request.turn_instance_id !== "string" || !/^[A-Za-z0-9._:-]{1,160}$/.test(request.turn_instance_id)
      || request.todo_id !== null && (typeof request.todo_id !== "string" || !/^todo_[A-Za-z0-9_-]{1,100}$/.test(request.todo_id))) {
    throw new EffectRuntimeRequestError("managed work uses the native task's existing validation, without caller commands");
  }
  if (params.preflight_observation !== undefined) {
    const basis = requireJsonObject(params.preflight_observation, "original handoff preflight");
    return {unstarted: !turn && !restoring && !absent && Object.keys(request).every(key => baseFields.includes(key))
      && unstartedHandoffReview(session, request, basis)};
  }
  if (request.advancement_choices !== undefined) requireAdvancementChoices(request, session, turn);
  const page = request.material_review_page_ref;
  if (page !== undefined || request.idle_delegation !== undefined) {
    if (request.work_kind !== "native_turn" || request.todo_id !== null || request.advancement_choices !== undefined ||
      request.creation_request !== undefined || request.registered_watch !== undefined || session.continue_goal !== true ||
      (turn && turn._automatic_continuation !== true) || (page !== undefined && request.idle_delegation !== undefined)) {
      throw new EffectRuntimeRequestError("idle review requires one automatic review source and no task");
    }
  }
  if (page !== undefined && (typeof page !== "string" || !ENVELOPED_SHA256_PATTERN.test(page))) {
    throw new EffectRuntimeRequestError("inbox review requires the original page");
  }
  if (request.idle_delegation !== undefined) {
    const proof = requireJsonObject(request.idle_delegation, "idle delegation review");
    if (!/^managed-session\.replan\.[a-f0-9]{40}(?:\.|$)/.test(request.turn_instance_id) ||
      Object.keys(proof).length !== 2 || typeof proof.held_advancement_digest !== "string" ||
      !BARE_SHA256_PATTERN.test(proof.held_advancement_digest) ||
      !readDelegationReviewFrontierRevision("unlinked_incoming_delegation", proof.frontier_revision)) {
      throw new EffectRuntimeRequestError("idle review requires the original automatic delegation revision");
    }
  }
  if (request.registered_watch !== undefined) {
    const source = requireJsonObject(params.registered_watch, "current watch source");
    const watch = requireJsonObject(request.registered_watch, "original watch source");
    if (request.work_kind !== "native_turn"
        || expectedHost !== "codex-app-server"
        || actor.agent_id === AGENT_ID
        || request.creation_request !== undefined || request.advancement_choices !== undefined
        || !request.todo_id || source.todo_id !== request.todo_id || (!turn && session.continue_goal !== true)
        || Object.keys(source).length !== Object.keys(watch).length
        || Object.keys(source).some(key => watch[key] !== source[key])) {
      throw new EffectRuntimeRequestError("the original managed watch or deadline changed");
    }
  }
  if (request.creation_request !== undefined) {
    const original = projectGoalCreationExecutionRequest({proposal: params.creation_proposal,
      session, goal, current_original_task: params.current_original_task});
    const retained = requireJsonObject(request.creation_request, "original creation execution request");
    if (request.work_kind !== "native_turn" || original === null
        || Object.keys(retained).length !== Object.keys(original).length
        || Object.entries(original).some(([key, value]) => JSON.stringify(retained[key]) !== JSON.stringify(value))
        || request.todo_id !== original.todo_id
        || request.turn_instance_id !== `managed-session.${original.operation_id}`) {
      throw new EffectRuntimeRequestError("native execution must retain its exact confirmed original creation request");
    }
  }
  if (observationOnly) {
    const monitor = requireJsonObject(params.monitor_todo, "original managed Session monitor");
    if (monitor.target_key !== `managed-session-watch.${session.session_id}`
        || monitor.task_class !== "continuous_monitor" || monitor.action_kind !== "local_runtime_observe"
        || monitor.claimed_by !== actor.agent_id || ![true, "true"].includes(monitor.watch_only as boolean | string)
        || monitor.status !== "open" || monitor.todo_id !== request.todo_id
        || typeof request.monitor_deadline !== "string" || request.monitor_deadline !== monitor.next_due_at
        || !Number.isSafeInteger(request.monitor_lease_version) || Number(request.monitor_lease_version) < 0) {
      throw new EffectRuntimeRequestError("a local watch must retain its original Agent, Session, Todo and deadline");
    }
  }
  admitMonitorRestartRecovery(params, request, session);
  if (reportWork) {
    const window = requireJsonObject(params.report_window, "original report window");
    const subscription = requireJsonObject(params.report_subscription, "current report subscription");
    const todo = requireJsonObject(params.report_todo, "original report Todo");
    const recovery = params.report_settlement_recovery == null ? null
      : requireJsonObject(params.report_settlement_recovery, "native original report recovery");
    const settlementOnly = reportSettlementOnly(params, request, todo);
    if (subscription.enabled !== true || subscription.profile_preset !== "weekly-progress"
        || subscription.route_ref !== `managed-session:${session.session_id}`
        || subscription.effective_revision !== request.report_subscription_revision
        || window.subscription_revision !== request.report_subscription_revision
        || window.window_id !== request.report_window_id || window.goal_id !== actor.goal_id
        || window.agent_id !== actor.agent_id || todo.todo_id !== request.todo_id
        || todo.target_key !== window.window_id || todo.claimed_by !== actor.agent_id
        || todo.action_kind !== "generate_periodic_report" || !(todo.status === "open" && !recovery || settlementOnly)) {
      throw new EffectRuntimeRequestError("report execution requires the original Session subscription, window and task");
    }
  } else if (params.report_settlement_recovery != null || params.report_frozen_contract_recovery != null) {
    throw new EffectRuntimeRequestError("report recovery belongs only to its original calendar report");
  }
  if (scheduledWork) {
    const basis = requireJsonObject(params.scheduled_task, "original scheduled task");
    const subscription = requireJsonObject(basis.subscription, "current task subscription");
    const window = requireJsonObject(basis.window, "original calendar window");
    const todo = requireJsonObject(basis.todo, "original finite task");
    const frozen = requireJsonObject(basis.definition, "original task definition");
    const originalActor = requireJsonObject(frozen.actor, "original task actor");
    const task = requireJsonObject(subscription.task, "configured task");
    const frozenTask = requireJsonObject(frozen.task, "frozen task");
    const sourceTask = requireJsonObject(basis.source_task, "current completed source Task");
    const originalSource = requireJsonObject(frozen.source_task, "original source Task");
    const inherited = ["action_kind", "task_domain", "task_repository", "capability_binding_ref", "priority",
      "required_write_scopes", "required_capabilities", "target_capabilities", "required_decision_scopes", "excluded_agents"];
    const originalFields = [...inherited, "todo_id", "text", "claimed_by", "status", "task_class",
      "completion_validation_sha256", "completion_validation_revision", "completion_turn_key"];
    if (subscription.enabled !== true || subscription.source !== "goal_override"
        || subscription.profile_preset !== "session-task" || subscription.route_ref !== `managed-session:${session.session_id}`
        || subscription.effective_revision !== request.schedule_subscription_revision
        || window.subscription_revision !== request.schedule_subscription_revision
        || window.window_id !== request.schedule_window_id || window.goal_id !== actor.goal_id || window.agent_id !== actor.agent_id
        || fields.some(key => originalActor[key] !== actor[key])
        || frozenTask.source_todo_id !== task.source_todo_id || task.source_todo_id !== sourceTask.todo_id
        || originalFields.some(key => JSON.stringify(sourceTask[key] ?? null) !== JSON.stringify(originalSource[key] ?? null))
        || sourceTask.claimed_by !== actor.agent_id || sourceTask.status !== "done"
        || sourceTask.task_class !== "advancement_task" || sourceTask.completion_validation_required !== true
        || sourceTask.action_kind === "generate_periodic_report" || /^cadence_[a-f0-9]{64}$/.test(String(sourceTask.target_key ?? ""))
        || todo.todo_id !== request.todo_id || todo.target_key !== window.window_id
        || todo.claimed_by !== actor.agent_id || todo.task_class !== "advancement_task"
        || todo.status !== "open" || todo.text !== frozen.todo_text
        || ["action_kind", "task_domain", "task_repository", "capability_binding_ref", "priority"].some(key => todo[key] !== sourceTask[key])
        || ["required_write_scopes", "required_capabilities", "target_capabilities", "required_decision_scopes", "excluded_agents"]
          .some(key => JSON.stringify(todo[key] ?? []) !== JSON.stringify(sourceTask[key] ?? []))
        || todo.completion_validation_required !== true) {
      throw new EffectRuntimeRequestError("scheduled work requires its original explicit task, validation, Session and calendar window");
    }
  }
  const creation = jsonObject(request.creation_request);
  const queuedCreation = turn !== null && creation !== null && turn.status === "queued"
    && turn.started_at === null && turn.upstream_turn_id === null && turn.delta_count === 0
    && !Object.hasOwn(turn, "_acceptance")
    && turn.client_turn_id === `managed.${creation.operation_id}`;
  const activeInboxMention = turn !== null
    && session.continue_goal === true
    && !restoring
    && request.work_kind === "native_turn"
    && request.turn_instance_id === "managed-session.inbox-steer"
    && request.todo_id == null
    && creation === null
    && params.progress_settlement === undefined
    && params.continuation_retry === undefined
    && params.workspace_repair === undefined
    && turn.session_id === session.session_id
    && turn.turn_id === session.active_turn_id
    && turn.status === "running"
    && turn.origin === "lark"
    && turn.loopx_execution !== true
    && turn.loopx_request == null
    && typeof turn.client_turn_id === "string"
    && turn.client_turn_id.startsWith("inbox.")
    && BARE_SHA256_PATTERN.test(turn.client_turn_id.slice("inbox.".length));
  if (turn ? (!activeInboxMention && (turn.session_id !== session.session_id || turn.turn_id !== session.active_turn_id
      || !(["starting", "running"].includes(String(turn.status)) || queuedCreation) || turn.origin !== "native_loopx"
      || turn.loopx_execution !== true || JSON.stringify(turn.loopx_request) !== JSON.stringify(request)))
    : session.active_turn_id || params.queued_turn_count !== 0) {
    throw new EffectRuntimeRequestError("the original conversation is busy or no longer owns this Turn; retain its current work");
  }
  if (restoring) {
    if (turn !== null || session.continue_goal !== true || params.observed_worktree !== undefined
        || request.work_kind !== "native_turn" || request.turn_instance_id !== "managed-session.preview"
        || request.todo_id != null || creation || params.workspace_repair !== undefined
        || !hasWorktreeRegistration(session)) {
      throw new EffectRuntimeRequestError("only an idle enrolled Session may restore its original worktree");
    }
    return {restore_worktree: true};
  }
  admitReportSelectionRecovery(params, request, session.session_id);
  admitReportQuotaRecovery(params, request, session);
  admitReportTimeoutRecovery(params, request, session);
  if (params.progress_settlement !== undefined) {
    const resolution = !turn && params.workspace_repair === undefined && params.continuation_retry === undefined
      ? recoverableProgress(session, request, actor, requireJsonObject(params.progress_settlement, "managed progress"))
      : null;
    return {resume_progress: resolution !== null, ...resolution};
  }
  if (params.continuation_retry !== undefined) {
    const retry = requireJsonObject(params.continuation_retry, "prior attempt");
    if (retry.quota_recovery === true) {
      if (turn || params.workspace_repair !== undefined) return {retry_allowed: false};
      return quotaRecoveryAttempt(session, request, retry);
    }
    return {retry_allowed: !turn && params.workspace_repair === undefined
      && retryBeforeStart(session, request, retry)};
  }
  if (params.workspace_repair !== undefined) {
    if (turn !== null || observationOnly || reportWork || scheduledWork || request.todo_id != null
        || session.managed_worktree !== undefined || session.active_turn_id != null || params.queued_turn_count !== 0) {
      throw new EffectRuntimeRequestError("the managed Goal cannot prepare this delivery worktree");
    }
    requireDeliveryWorktree(params, actor.agent_id);
    return {actor, workspace_path: delivery, prepare_worktree: true};
  }
  return {actor, workspace_path: delivery, goal_workspace_path: goal.workspace_path,
    host: expectedHost, observation_only: observationOnly,
    // Managed work consumes the checked Core envelope. Other work kinds
    // retain their existing evidence contracts, including observation.
    defer_manager_status: request.work_kind === "native_turn",
    ...(jsonObject(request.creation_request)?.permission === "read_only" ? {creation_read_only: true} : {})};
}

/** Both original conversation hosts use the native journal's no-model recovery. */
function reportSettlementOnly(params: JsonObject, request: JsonObject, todo: JsonObject): boolean {
  if (params.report_settlement_recovery == null) {
    if (params.report_frozen_contract_recovery != null) {
      throw new EffectRuntimeRequestError("original report recovery requires validated remaining effects without a model");
    }
    return false;
  }
  const recovery = requireJsonObject(params.report_settlement_recovery, "native original report recovery");
  const decision = requireJsonObject(recovery.recovery_decision, "native journal recovery decision");
  if (params.report_frozen_contract_recovery != null) {
    const frozen = requireJsonObject(params.report_frozen_contract_recovery, "frozen report contract recovery");
    const effects = requireJsonObject(recovery.recorded_effects, "native recorded effects");
    const commonProof = recovery.schema_version === "loopx_turn_journal_inspection_v1" && recovery.ok === true
      && recovery.goal_matches === true && recovery.owner_matches === true && recovery.turn_key_matches === true
      && recovery.journal_consistent === true && todo.status === "open"
      && effects.host_invoked === true && effects.state_written === false
      && effects.quota_spent === false && effects.scheduler_acknowledged === false
      && typeof frozen.turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(frozen.turn_key)
      && frozen.host_attempt_count === 1
      && frozen.generation_verified === true && frozen.saved_candidate_verified === true;
    const acceptedFrozen = commonProof && recovery.journal_status === "failed"
      && Array.isArray(recovery.completed_phases) && recovery.completed_phases.length === 2
      && recovery.completed_phases[0] === "host_execute" && recovery.completed_phases[1] === "typed_result"
      && decision.action === "continue" && decision.resume_from === "host_execute" && decision.reinvoke_host === true
      && frozen.result_kind === "validation_failed" && frozen.validation_stage === "host_result_contract";
    const acceptedStoppedCandidate = commonProof && recovery.journal_status === "stopped"
      && Array.isArray(recovery.completed_phases) && recovery.completed_phases.length === 3
      && recovery.completed_phases[0] === "host_execute" && recovery.completed_phases[1] === "typed_result"
      && recovery.completed_phases[2] === "validation"
      && decision.action === "return_existing" && decision.resume_from === null && decision.reinvoke_host === false
      && frozen.result_kind === "wait" && frozen.classification === "no_typed_host_result"
      && !Object.hasOwn(frozen, "validation_stage");
    if ((!acceptedFrozen && !acceptedStoppedCandidate) || params.preparing_model_context === true) {
      throw new EffectRuntimeRequestError("original report recovery requires validated remaining effects without a model");
    }
    return true;
  }
  const cachedGeneration = todo.status === "open" && recovery.journal_status === "failed"
    && decision.action === "continue" && decision.resume_from === "validation"
    && Array.isArray(recovery.completed_phases) && recovery.completed_phases.length === 2
    && recovery.completed_phases[0] === "host_execute" && recovery.completed_phases[1] === "typed_result";
  const completedGeneration = todo.status === "done"
    && [request.turn_instance_id, `${String(request.turn_instance_id)}.saved-candidate`].includes(String(todo.completion_turn_key))
    && (decision.action === "continue" && ["durable_writeback", "quota_spend", "scheduler_apply", "scheduler_ack"].includes(String(decision.resume_from))
      || decision.action === "return_existing" && recovery.journal_status === "committed");
  const accepted = recovery.schema_version === "loopx_turn_journal_inspection_v1" && recovery.ok === true
    && recovery.goal_matches === true && recovery.owner_matches === true && recovery.turn_key_matches === true
    && recovery.journal_consistent === true && decision.reinvoke_host === false
    && (cachedGeneration || completedGeneration);
  if (!accepted || params.preparing_model_context === true) {
    throw new EffectRuntimeRequestError("original report recovery requires validated remaining effects without a model");
  }
  return true;
}

export const STEWARD_MANAGED_ACTOR_SCHEMA = "loopx_steward_managed_actor_v0";
export const STEWARD_BACKGROUND_SESSION_PREFIX = "steward.background.";
export const STEWARD_BACKGROUND_CHANNEL_PREFIX = "manager.external.steward.background.";
const AGENT_ID = "steward";

function text(value: unknown, name: string, expression?: RegExp): string {
  const result = requireNonEmptyString(value, name);
  if (result.length > 200 || (expression && !expression.test(result))) {
    throw new EffectRuntimeRequestError(`invalid ${name}`);
  }
  return result;
}

export function stewardBackgroundSessionId(bindingId: string): string {
  const id = text(bindingId, "binding identity", /^[a-f0-9]{24}$/);
  return `${STEWARD_BACKGROUND_SESSION_PREFIX}${id}`;
}

function validateStewardBackgroundCarrier(carrierRaw: unknown, bindingId: string, parentContext: JsonObject): JsonObject {
  const carrier = requireJsonObject(carrierRaw, "steward background carrier Session");
  const bgContext = requireJsonObject(carrier.steward_background_context, "steward background carrier authority");
  if (carrier.session_id !== stewardBackgroundSessionId(bindingId)
      || carrier.channel_id !== `${STEWARD_BACKGROUND_CHANNEL_PREFIX}${bindingId}`
      || carrier.goal_id !== "loopx-manager"
      || carrier.session_mode !== "managed_runtime"
      || carrier.status === "closed"
      || carrier.project_context != null
      || carrier.steward_context != null
      || carrier.managed_agent_id != null
      || bgContext.kind !== "bound_steward"
      || bgContext.audience !== "bound_owner"
      || bgContext.grant !== "portfolio_read"
      || (parentContext.kind !== undefined && bgContext.kind !== parentContext.kind)
      || (parentContext.audience !== undefined && bgContext.audience !== parentContext.audience)
      || (parentContext.grant !== undefined && bgContext.grant !== parentContext.grant)
      || ["binding_id", "source_ref", "provider_ref", "operator_ref", "project_ref"].some(
        key => bgContext[key] !== parentContext[key])) {
    throw new EffectRuntimeRequestError("the steward background watch carrier Session is invalid");
  }
  return carrier;
}

export function normalizeStewardManagedActor(value: unknown): JsonObject {
  const row = requireJsonObject(value, "managed steward identity");
  const fields = ["schema_version", "goal_id", "goal_instance_id", "agent_id", "session_id", "source_ref", "creation_operation_id"];
  if (Object.keys(row).some(key => !fields.includes(key)) || row.schema_version !== STEWARD_MANAGED_ACTOR_SCHEMA
      || row.agent_id !== AGENT_ID) throw new EffectRuntimeRequestError("invalid managed steward identity");
  return {schema_version: STEWARD_MANAGED_ACTOR_SCHEMA,
    goal_id: text(row.goal_id, "managed Goal", /^[a-z0-9][a-z0-9._-]{0,119}$/),
    // Ordinary registries have no source-session lifetime token. Preserve
    // null, as the existing native Goal/Agent binding contract does; never
    // fabricate a token. Source-session registries retain their exact token.
    goal_instance_id: row.goal_instance_id === null ? null : text(row.goal_instance_id, "managed Goal lifetime"), agent_id: AGENT_ID,
    session_id: text(row.session_id, "original steward Session", /^[a-f0-9]{32}$/),
    source_ref: text(row.source_ref, "original steward source", /^[a-f0-9]{24}$/),
    creation_operation_id: text(row.creation_operation_id, "managed Goal creation")};
}

/** Supported native host metadata, never authorization or a request to switch hosts. */
export function observeStewardNativeExecutor(params: JsonObject): JsonObject {
  const binding = requireJsonObject(params.binding, "steward binding");
  const session = requireJsonObject(params.session, "original steward Session");
  const supported = (session.agent_id === "codex" && (binding.executor_endpoint_id === "codex"
    || qualifiedFlexibleStewardPoolSession(binding, session)))
    || (session.agent_id === "antigravity"
      && (binding.executor_endpoint_id === "codex" || binding.executor_endpoint_id === "antigravity")
      && qualifiedFlexibleStewardPoolSession({...binding, executor_endpoint_id: "codex"}, session));
  return {execution_available: supported, ...(!supported ? {execution_error_code: "unsupported_executor"} : {})};
}

export function stewardManagedBasis(params: JsonObject, executing = false) {
  const binding = requireJsonObject(params.binding, "steward binding");
  const session = requireJsonObject(params.session, "original steward Session");
  const context = requireJsonObject(session.steward_context, "original steward authority");
  const observation = requireJsonObject(params.observation, "current provider observation");
  const id = text(binding.binding_id, "binding identity", /^[a-f0-9]{24}$/);
  const source = text(context.source_ref, "steward source", /^[a-f0-9]{24}$/);
  const hasCarrier = params.carrier_session != null;
  if (hasCarrier && jsonObject(params.request)?.work_kind !== "monitor") {
    throw new EffectRuntimeRequestError("steward background carrier is reserved for observation-only monitor work");
  }
  const carrier = hasCarrier ? validateStewardBackgroundCarrier(params.carrier_session, id, context) : null;
  if (binding.context_kind !== "steward" || binding.grant !== "portfolio_read" || binding.enabled !== true
      || binding.audience === "group" || observeStewardNativeExecutor(params).execution_available !== true
      || session.goal_id !== "loopx-manager"
      || session.session_mode === "attached_host" || session.status === "closed"
      || session.channel_id !== `manager.external.native.${id}.${source}`
      || !executing && !hasCarrier && (session.active_turn_id || params.queued_turn_count !== 0)) {
    throw new EffectRuntimeRequestError("prepare the original idle private steward, retaining its current work");
  }
  for (const key of ["binding_id", "provider_ref", "operator_ref", "project_ref"]) {
    if (context[key] !== binding[key]) throw new EffectRuntimeRequestError("steward authority changed");
  }
  if (observation.verified !== true || observation.transport_ref !== binding.transport_ref
      || observation.provider_ref !== binding.provider_ref || observation.operator_ref !== binding.operator_ref) {
    throw new EffectRuntimeRequestError("the original provider and owner must be verified");
  }
  const workspace = requireNonEmptyString(params.workspace_path, "private steward workspace");
  const sessionId = text(session.session_id, "original steward Session", /^[a-f0-9]{32}$/);
  const goalId = `steward-agent-${id}`;
  const creation = `steward-managed:${id}:${source}`;
  const goal = params.goal == null ? null : requireJsonObject(params.goal, "native steward Goal");
  if (goal && (goal.goal_id !== goalId || goal.workspace_path !== workspace || goal.creation_operation_id !== creation)) {
    throw new EffectRuntimeRequestError("the target Goal belongs to another creation or workspace");
  }
  const actor = binding.managed_actor == null ? null : normalizeStewardManagedActor(binding.managed_actor);
  if (actor && (!goal || actor.goal_id !== goalId || actor.session_id !== sessionId || actor.source_ref !== source
      || actor.creation_operation_id !== creation || actor.goal_instance_id !== goal.goal_instance_id
      || !Array.isArray(goal.registered_agents) || !goal.registered_agents.includes(AGENT_ID))) {
    throw new EffectRuntimeRequestError("the prepared steward identity or its original Goal lifetime is unavailable");
  }
  return {binding, session, id, source, workspace, sessionId, goalId, creation, goal, actor, carrier};
}

/** Bind an internal host dispatch to the prepared actor and original Core Turn.
 * This is conversation admission only; the native quota/Turn owner still
 * decides whether this exact work can run and commits its result.
 */
export function admitStewardManagedTurn(params: JsonObject): JsonObject {
  const turn = params.turn == null ? null : requireJsonObject(params.turn, "current Chat Turn");
  const current = stewardManagedBasis(params, turn !== null);
  if (!current.actor || !current.goal || params.goal_active !== true) {
    throw new EffectRuntimeRequestError("the original prepared steward Goal must be active");
  }
  const request = requireJsonObject(params.request, "native steward Turn request");
  const expectedHost = managedSessionHostForSession(current.session) ?? "codex-app-server";
  const fields = ["operation", "host", "actor", "turn_instance_id", "todo_id", "validation_command", "work_kind",
    "monitor_deadline", "monitor_lease_version", "monitor_restart_recovery", "report_window_id", "report_subscription_revision", "resume_turn_key", "report_quota_recovery", "report_timeout_recovery"];
  if (Object.keys(request).some(key => !fields.includes(key))
      || request.operation !== "native_turn" || request.host !== expectedHost
      || ![undefined, "native_turn", "monitor", "report"].includes(request.work_kind as string | undefined)
      || JSON.stringify(normalizeStewardManagedActor(request.actor)) !== JSON.stringify(current.actor)
      || typeof request.turn_instance_id !== "string" || !/^[A-Za-z0-9._:-]{1,160}$/.test(request.turn_instance_id)
      || request.todo_id !== null && (typeof request.todo_id !== "string" || !/^todo_[A-Za-z0-9_-]{1,100}$/.test(request.todo_id))) {
    throw new EffectRuntimeRequestError("native work must retain the exact prepared steward identity");
  }
  if (request.validation_command !== null && (!Array.isArray(request.validation_command)
      || request.validation_command.length < 1 || request.validation_command.length > 100
      || request.validation_command.some(value => typeof value !== "string" || !value || value.includes("\0") || value.length > 10000))) {
    throw new EffectRuntimeRequestError("the host's native validator must be a bounded argv");
  }
  admitReportSelectionRecovery(params, request, current.sessionId);
  admitReportQuotaRecovery(params, request, current.session);
  admitReportTimeoutRecovery(params, request, current.session);
  if (current.carrier !== null) {
    const rawCarrierQueued = params.carrier_queued_turn_count ?? 0;
    if (!Number.isSafeInteger(rawCarrierQueued) || Number(rawCarrierQueued) < 0) {
      throw new EffectRuntimeRequestError("invalid steward background carrier queue count");
    }
    const carrierQueuedCount = Number(rawCarrierQueued);
    admitMonitorRestartRecovery(params, request, current.carrier, current.sessionId, carrierQueuedCount);
    if (turn === null) {
      if (current.carrier.active_turn_id || carrierQueuedCount !== 0) {
        throw new EffectRuntimeRequestError("the steward background watch carrier is busy; retain its current observation");
      }
    } else if (turn.session_id !== current.carrier.session_id || turn.turn_id !== current.carrier.active_turn_id
        || !["starting", "running"].includes(String(turn.status)) || turn.origin !== "native_loopx"
        || turn.loopx_execution !== true || JSON.stringify(turn.loopx_request) !== JSON.stringify(request)) {
      throw new EffectRuntimeRequestError("the original native Chat Turn no longer owns execution");
    }
  } else {
    admitMonitorRestartRecovery(params, request, current.session);
    if (turn && (turn.session_id !== current.sessionId || turn.turn_id !== current.session.active_turn_id
        || !["starting", "running"].includes(String(turn.status)) || turn.origin !== "native_loopx"
        || turn.loopx_execution !== true || JSON.stringify(turn.loopx_request) !== JSON.stringify(request))) {
      throw new EffectRuntimeRequestError("the original native Chat Turn no longer owns execution");
    }
  }
  const monitor = params.monitor_todo == null ? null : requireJsonObject(params.monitor_todo, "native monitor");
  const observationOnly = request.work_kind === "monitor";
  if (monitor && !observationOnly) {
    throw new EffectRuntimeRequestError("a native watch must retain its no-model observation transport");
  }
  if (observationOnly && (!monitor || !isStewardNativeMonitorTodo(monitor)
      || monitor.todo_id !== request.todo_id || monitor.status !== "open"
      || typeof request.monitor_deadline !== "string" || request.monitor_deadline !== monitor.next_due_at
      || !Number.isSafeInteger(request.monitor_lease_version) || Number(request.monitor_lease_version) < 0)) {
    throw new EffectRuntimeRequestError("observation-only execution requires the original native watch Todo");
  }
  if (request.work_kind === "report") {
    const window = requireJsonObject(params.report_window, "original report window");
    const subscription = requireJsonObject(params.report_subscription, "current report subscription");
    const todo = requireJsonObject(params.report_todo, "original report Todo");
    const recovery = params.report_settlement_recovery == null ? null
      : requireJsonObject(params.report_settlement_recovery, "native original report recovery");
    const settlementOnly = reportSettlementOnly(params, request, todo);
    if (request.validation_command === null || subscription.enabled !== true || subscription.profile_preset !== "portfolio-progress"
        || subscription.route_ref !== `steward-private:${current.id}:${current.source}`
        || subscription.effective_revision !== request.report_subscription_revision
        || window.subscription_revision !== request.report_subscription_revision
        || window.window_id !== request.report_window_id || window.goal_id !== current.actor.goal_id
        || window.agent_id !== current.actor.agent_id || todo.todo_id !== request.todo_id
        || todo.target_key !== window.window_id || todo.claimed_by !== AGENT_ID
        || todo.action_kind !== "generate_periodic_report" || !(todo.status === "open" && !recovery || settlementOnly)) {
      throw new EffectRuntimeRequestError("report execution requires the original live subscription, window and task");
    }
    if (request.resume_turn_key !== undefined) {
      if (typeof request.resume_turn_key !== "string" || !ENVELOPED_SHA256_PATTERN.test(request.resume_turn_key)) {
        throw new EffectRuntimeRequestError("report recovery requires the original native Turn key");
      }
      // An already accepted worker retains its ordinary active-Turn fence.
      // Before acceptance, qualify one exact transport refusal against native
      // history. This code is emitted only before turn/start publication by
      // the first-party launch owner; absent events or a timeout do not qualify.
      if (!turn) {
        const proof = requireJsonObject(params.report_launch_recovery, "original launch rejection");
        const original = requireJsonObject(proof.original, "original rejected Chat Turn");
        const prior = requireJsonObject(original.loopx_request, "original rejected request");
        const result = requireJsonObject(requireJsonObject(original.response, "original response").native_loopx, "native rejection");
        const journal = requireJsonObject(proof.inspection, "canonical original Turn inspection");
        const retained = requireJsonObject(proof.journal, "canonical rejected native Turn");
        const failure = requireJsonObject(retained.host_failure, "recorded pre-publication rejection");
        const receipt = requireJsonObject(retained.receipt, "recorded host failure receipt");
        const decision = requireJsonObject(journal.recovery_decision, "original native recovery decision");
        const effects = requireJsonObject(journal.recorded_effects, "original native effects");
        const invocation = requireJsonObject(result.effects, "original invocation effects");
        const keys = Object.keys(request).filter(key => key !== "resume_turn_key");
        if (original.session_id !== current.sessionId || original.origin !== "native_loopx"
            || original.loopx_execution !== true || original.status !== "completed"
            || original.delta_count !== 0 || original.upstream_turn_id !== null
            || Object.keys(prior).length !== keys.length
            || keys.some(key => !Object.hasOwn(prior, key) || !sameReportRequestField(key, prior[key], request[key]))
            || result.schema_version !== "loopx_turn_execution_v0" || result.ok !== false
            || result.mode !== "run_once" || result.status !== "failed" || result.result_kind !== "host_failure"
            || result.reason !== "first-party Host runtime rejected: stale_goal_authority"
            || result.resume_turn_key !== request.resume_turn_key
            || proof.turn_key !== request.resume_turn_key || retained.turn_key !== request.resume_turn_key
            || retained.status !== "failed" || retained.result_kind !== "host_failure"
            || retained.reason !== result.reason || retained.host_result != null
            || retained.host_attempt_count !== 1 || failure.kind !== "contract_rejected"
            || failure.schema_version !== "loopx_turn_host_failure_v0" || failure.attempt !== 1 || failure.retryable !== false
            || JSON.stringify(result.host_failure) !== JSON.stringify(retained.host_failure)
            || receipt.failed_phase !== "host_execute"
            || !Array.isArray(retained.completed_phases) || retained.completed_phases.length !== 0
            || invocation.host_invoked !== true || invocation.state_written !== false
            || invocation.quota_spent !== false || invocation.scheduler_acknowledged !== false
            || journal.schema_version !== "loopx_turn_journal_inspection_v1" || journal.ok !== true
            || journal.goal_matches !== true || journal.owner_matches !== true || journal.turn_key_matches !== true
            || journal.journal_consistent !== true || journal.journal_status !== "failed"
            || !Array.isArray(journal.completed_phases) || journal.completed_phases.length !== 0
            || proof.host_attempt_count !== 1 || proof.generation_present !== false
            || effects.host_invoked !== null || effects.state_written !== false
            || effects.quota_spent !== false || effects.scheduler_acknowledged !== false
            || decision.action !== "continue" || decision.reinvoke_host !== true || decision.resume_from !== "host_execute") {
          throw new EffectRuntimeRequestError("report launch recovery is not proven safe by the original native rejection");
        }
      }
    } else if (params.report_launch_recovery != null) {
      throw new EffectRuntimeRequestError("launch recovery must retain the original native Turn key");
    }
  } else if (request.report_window_id !== undefined || request.report_subscription_revision !== undefined
      || request.resume_turn_key !== undefined || params.report_settlement_recovery != null
      || params.report_frozen_contract_recovery != null || params.report_launch_recovery != null) {
    throw new EffectRuntimeRequestError("report fields belong only to an original calendar report");
  }
  let refreshScope = false;
  let rebindContext = false;
  if (turn) {
    const scope = requireJsonObject(params.scope, "original steward scope observation");
    if (typeof scope.current !== "string" || !scope.current) {
      throw new EffectRuntimeRequestError("the original portfolio scope is unavailable");
    }
    if (current.session.manager_authorization_scope_id !== scope.current) {
      // Preparing this actor added exactly its own registered Goal. Admit that
      // known creation without forking the original native conversation. Any
      // other inventory/lifetime or selected-scope change retains the existing
      // external-conversation isolation boundary.
      const knownSelfRegistration = current.binding.goal_scope === "all_registered"
        && scope.without_actor && current.session.manager_authorization_scope_id === scope.without_actor;
      // A due report or steward native follow-up may enter only the existing
      // context-preparation owner. It must discard old model context before
      // strict execution admission; this phase never updates the saved scope
      // hash or permits a model call.
      const supportsContextRebind = request.work_kind === "report"
        || request.work_kind === "native_turn" || request.work_kind === undefined;
      rebindContext = !knownSelfRegistration && current.binding.goal_scope === "all_registered"
        && supportsContextRebind && params.preparing_model_context === true;
      if (!knownSelfRegistration && !observationOnly && !rebindContext) {
        throw new EffectRuntimeRequestError("the original portfolio changed beyond the prepared steward creation");
      }
      // A pure native watch uses only the fresh scoped reader and cannot
      // invoke, reuse or mutate model context. Other changes leave the model's
      // old scope hash untouched so its existing isolation owner still wins.
      refreshScope = Boolean(knownSelfRegistration);
    }
  }
  return {actor: current.actor, workspace_path: current.workspace, host: expectedHost,
    refresh_original_scope: refreshScope, observation_only: observationOnly,
    ...(rebindContext ? {context_rebind_required: true} : {})};
}

export const STEWARD_MONITOR_TARGET = "steward-portfolio-watch";

function isStewardMonitorTodo(row: JsonObject): boolean {
  return row.target_key === STEWARD_MONITOR_TARGET && row.task_class === "continuous_monitor"
    && row.claimed_by === AGENT_ID && (row.watch_only === true || row.watch_only === "true");
}

function isStewardNativeMonitorTodo(row: JsonObject): boolean {
  if (row.target_key === STEWARD_MONITOR_TARGET) return isStewardMonitorTodo(row);
  return row.task_class === "continuous_monitor" && row.claimed_by === AGENT_ID
    && typeof row.target_key === "string"
    && !row.target_key.startsWith("managed-session-watch.")
    && !row.target_key.startsWith("steward-monitor-followup:")
    && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$/.test(row.target_key);
}

/** The monitor Todo is the configuration authority; the binding stores no toggle. */
export function planStewardMonitor(params: JsonObject): JsonObject {
  const current = stewardManagedBasis(params, true);
  if (!current.actor || !current.goal || (params.operation === "enable" && params.presets == null && params.goal_active !== true)) {
    throw new EffectRuntimeRequestError("prepare the original active steward first");
  }
  if (!["enable", "pause"].includes(String(params.operation))
      || !Number.isSafeInteger(params.cadence_minutes)
      || Number(params.cadence_minutes) < STEWARD_MONITOR_MIN_CADENCE_MINUTES
      || Number(params.cadence_minutes) > STEWARD_MONITOR_MAX_CADENCE_MINUTES
      || !Array.isArray(params.todos)) {
    throw new EffectRuntimeRequestError(
      `select a monitor operation and a cadence of ${STEWARD_MONITOR_MIN_CADENCE_MINUTES}..${STEWARD_MONITOR_MAX_CADENCE_MINUTES} minutes`,
    );
  }
  const todos = params.todos.map(value => requireJsonObject(value, "native Todo"));
  const {primaryTodo, plannedPresets} = planStewardMonitorPresets({
    actor: current.actor,
    operation: String(params.operation),
    cadence_minutes: Number(params.cadence_minutes),
    todos,
    presets: params.presets,
    enable_standard_presets: params.enable_standard_presets,
    authorized_goals: params.authorized_goals,
    goal_active: params.goal_active === true,
  });
  const planId = createHash("sha256").update(JSON.stringify([
    current.actor, params.operation, params.cadence_minutes, primaryTodo, plannedPresets,
  ])).digest("hex");
  return {schema_version: "loopx_steward_monitor_plan_v0", plan_id: planId,
    actor: current.actor, operation: params.operation, cadence_minutes: params.cadence_minutes,
    target_key: STEWARD_MONITOR_TARGET, todo: primaryTodo, presets: plannedPresets, model_invoked: false};
}

/** Hash observed material fields, not collection clocks or the monitor's own bookkeeping. */
export function observeStewardPortfolio(params: JsonObject): JsonObject {
  const context = requireJsonObject(params.context, "current portfolio observation");
  if (!Array.isArray(params.goal_ids) || !Array.isArray(context.goals)) {
    throw new EffectRuntimeRequestError("the complete authorized portfolio is unavailable");
  }
  const expected = [...params.goal_ids].map(String).sort();
  const goals = context.goals.map(value => requireJsonObject(value, "observed Goal"));
  if (JSON.stringify(goals.map(row => String(row.goal_id)).sort()) !== JSON.stringify(expected)) {
    throw new EffectRuntimeRequestError("the portfolio observation omitted authorized Goals");
  }
  const facts = goals.filter(row => row.goal_id !== params.actor_goal_id)
    .sort((a, b) => String(a.goal_id).localeCompare(String(b.goal_id)))
    .map(row => Object.fromEntries(["goal_id", "goal_instance_id", "activation_state", "quality",
      "attention", "progress", "goal_lifecycle", "agents", "deliveries"].map(key => [key, row[key] ?? null])));
  return {...monitorObservation(facts, params.previous_hash),
    coverage: context.coverage ?? null, observed_goal_count: goals.length,
    own_monitor_bookkeeping_excluded: true};
}

function monitorObservation(facts: unknown, previousHash: unknown): JsonObject {
  // These are diagnostic projection clocks, not source event timestamps.
  const clocks = new Set(["snapshot_id", "portfolio_snapshot_id", "collected_at",
    "collection_completed_at", "generated_at", "evaluated_at", "age_seconds"]);
  function canonical(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value)
      .filter(([key]) => !clocks.has(key)).sort(([a], [b]) => a.localeCompare(b))
      .map(([key, item]) => [key, canonical(item)]));
    return value;
  }
  const resultHash = "sha256:" + createHash("sha256").update(JSON.stringify(canonical(facts))).digest("hex");
  return {result_hash: resultHash, material_change: previousHash != null && previousHash !== resultHash};
}

const PR_SIGNAL_VERDICTS = new Set(["APPROVE", "REQUEST_CHANGES", "NONE"]);
const PR_AUTHOR_MODES = new Set(["include", "exclude"]);
const SIGNAL_SCOPE_SCHEMA = "steward_signal_monitor_scope_v0";
const REPO_SLUG_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

function normalizeRepositorySlug(value: unknown, label: string): string {
  const slug = requireNonEmptyString(value, label).trim();
  if (!REPO_SLUG_PATTERN.test(slug)) {
    throw new EffectRuntimeRequestError(`invalid ${label}: ${slug}`);
  }
  const [owner, repo] = slug.split("/");
  if (owner === "." || owner === ".." || repo === "." || repo === "..") {
    throw new EffectRuntimeRequestError(`invalid ${label}: ${slug}`);
  }
  return slug;
}

function positiveStalledHours(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    throw new EffectRuntimeRequestError(`pr_filter.${field} must be a positive finite number`);
  }
  return value;
}

function normalizeVerdictHours(filter: JsonObject): Record<string, number> {
  const field = "min_stalled_hours_by_verdict";
  const hours = requireJsonObject(filter[field], `pr_filter.${field}`);
  const keys = Object.keys(hours).sort();
  if (!keys.length || keys.some(key => !PR_SIGNAL_VERDICTS.has(key))) {
    throw new EffectRuntimeRequestError(`pr_filter.${field} needs at least one supported verdict and no other keys`);
  }
  if (filter.effective_verdicts !== undefined || filter.min_stalled_hours !== undefined) {
    throw new EffectRuntimeRequestError(`pr_filter.${field} replaces effective_verdicts and min_stalled_hours`);
  }
  return Object.fromEntries(keys.map(key => [key, positiveStalledHours(hours[key], `${field}.${key}`)]));
}

function monitoredVerdicts(filter: JsonObject | null): Set<string> | null {
  const hours = jsonObject(filter?.min_stalled_hours_by_verdict);
  if (hours) return new Set(Object.keys(hours));
  return Array.isArray(filter?.effective_verdicts) ? new Set(filter.effective_verdicts.map(String)) : null;
}

export function normalizeStewardSignalMonitorScope(value: unknown): JsonObject | null {
  if (value === undefined || value === null) return null;
  const scope = requireJsonObject(value, "steward monitor signal scope");
  const allowedKeys = new Set([
    "schema_version", "include_portfolio", "include_inbox", "repositories", "pr_filter", "delegation_filter",
  ]);
  for (const key of Object.keys(scope)) {
    if (!allowedKeys.has(key)) {
      throw new EffectRuntimeRequestError(`unsupported signal_scope field: ${key}`);
    }
  }
  if (scope.schema_version !== SIGNAL_SCOPE_SCHEMA) {
    throw new EffectRuntimeRequestError(`signal_scope requires schema_version=${SIGNAL_SCOPE_SCHEMA}`);
  }
  const includePortfolio = scope.include_portfolio === undefined ? true : scope.include_portfolio;
  const includeInbox = scope.include_inbox === undefined ? true : scope.include_inbox;
  if (typeof includePortfolio !== "boolean" || typeof includeInbox !== "boolean") {
    throw new EffectRuntimeRequestError("signal_scope include_portfolio and include_inbox must be booleans");
  }
  let normalizedRepositories: string[] | null = null;
  if (scope.repositories !== undefined && scope.repositories !== null) {
    if (!Array.isArray(scope.repositories) || scope.repositories.length === 0) {
      throw new EffectRuntimeRequestError("signal_scope.repositories must be a non-empty array");
    }
    const slugs = scope.repositories.map((entry) => normalizeRepositorySlug(entry, "signal_scope.repositories[]"));
    normalizedRepositories = [...new Set(slugs)].sort((a, b) => a.localeCompare(b));
  }
  let normalizedFilter: JsonObject | null = null;
  if (scope.pr_filter !== undefined && scope.pr_filter !== null) {
    const rawFilter = requireJsonObject(scope.pr_filter, "PR signal filter");
    const allowedFilterKeys = new Set([
      "exclude_drafts",
      "exclude_conflicting",
      "exclude_architecture_frozen",
      "effective_verdicts",
      "required_approver_declarations",
      "author_mode",
      "authors",
      "min_stalled_hours",
      "min_stalled_hours_by_verdict",
    ]);
    for (const key of Object.keys(rawFilter)) {
      if (!allowedFilterKeys.has(key)) {
        throw new EffectRuntimeRequestError(`unsupported pr_filter field: ${key}`);
      }
    }
    const nextFilter: JsonObject = {};
    for (const boolKey of ["exclude_drafts", "exclude_conflicting", "exclude_architecture_frozen"] as const) {
      if (rawFilter[boolKey] !== undefined) {
        if (typeof rawFilter[boolKey] !== "boolean") {
          throw new EffectRuntimeRequestError(`pr_filter.${boolKey} must be a boolean`);
        }
        nextFilter[boolKey] = rawFilter[boolKey];
      }
    }
    if (rawFilter.required_approver_declarations !== undefined) {
      if (!Array.isArray(rawFilter.required_approver_declarations) || rawFilter.required_approver_declarations.length === 0) {
        throw new EffectRuntimeRequestError("pr_filter.required_approver_declarations must be a non-empty array");
      }
      const tokens = rawFilter.required_approver_declarations.map((entry) =>
        requireNonEmptyString(entry, "pr_filter.required_approver_declarations[]").toLowerCase(),
      );
      nextFilter.required_approver_declarations = [...new Set(tokens)].sort();
    }
    if (rawFilter.effective_verdicts !== undefined) {
      if (!Array.isArray(rawFilter.effective_verdicts) || rawFilter.effective_verdicts.length === 0) {
        throw new EffectRuntimeRequestError("pr_filter.effective_verdicts must be a non-empty array");
      }
      const verdicts = rawFilter.effective_verdicts.map((item) => {
        if (typeof item !== "string" || !PR_SIGNAL_VERDICTS.has(item)) {
          throw new EffectRuntimeRequestError(`invalid pr_filter.effective_verdicts entry: ${String(item)}`);
        }
        return item;
      });
      nextFilter.effective_verdicts = [...new Set(verdicts)];
    }
    if (rawFilter.author_mode !== undefined || rawFilter.authors !== undefined) {
      if (typeof rawFilter.author_mode !== "string" || !PR_AUTHOR_MODES.has(rawFilter.author_mode)) {
        throw new EffectRuntimeRequestError("pr_filter.author_mode must be include or exclude");
      }
      if (!Array.isArray(rawFilter.authors) || rawFilter.authors.length === 0) {
        throw new EffectRuntimeRequestError("pr_filter.authors must be a non-empty array when author_mode is set");
      }
      const authors = rawFilter.authors.map((entry) => requireNonEmptyString(entry, "pr_filter.authors[]").toLowerCase());
      nextFilter.author_mode = rawFilter.author_mode;
      nextFilter.authors = [...new Set(authors)].sort();
    }
    if (rawFilter.min_stalled_hours_by_verdict !== undefined) {
      nextFilter.min_stalled_hours_by_verdict = normalizeVerdictHours(rawFilter);
    } else if (rawFilter.min_stalled_hours !== undefined) {
      nextFilter.min_stalled_hours = positiveStalledHours(rawFilter.min_stalled_hours, "min_stalled_hours");
    }
    normalizedFilter = nextFilter;
  }
  const normalizedDelegationFilter = scope.delegation_filter !== undefined && scope.delegation_filter !== null
    ? normalizeDelegationFilter(scope.delegation_filter)
    : null;
  return {
    schema_version: SIGNAL_SCOPE_SCHEMA,
    include_portfolio: includePortfolio,
    include_inbox: includeInbox,
    ...(normalizedRepositories !== null ? { repositories: normalizedRepositories } : {}),
    ...(normalizedFilter !== null ? { pr_filter: normalizedFilter } : {}),
    ...(normalizedDelegationFilter !== null ? { delegation_filter: normalizedDelegationFilter } : {}),
  };
}

function prAuthorLogin(item: JsonObject): string {
  const authorObj = jsonObject(item.author);
  const raw = authorObj ? authorObj.login : item.author;
  return typeof raw === "string" ? raw.trim().toLowerCase() : "";
}

// Align with pr_review_approval_closeout.ts repositoryReviewers.
const REPOSITORY_REVIEWER_ASSOCIATIONS = new Set([
  "OWNER",
  "MEMBER",
  "COLLABORATOR",
  "CONTRIBUTOR",
]);

function isDisqualifiedIndependentApprover(review: JsonObject): boolean {
  if (review.author_is_bot === true) return true;
  if (typeof review.author_association === "string" && review.author_association.trim() !== "") {
    return !REPOSITORY_REVIEWER_ASSOCIATIONS.has(review.author_association.trim().toUpperCase());
  }
  return false;
}

function isIndependentRepositoryReview(review: JsonObject): boolean {
  if (review.author_is_pr_author === true || review.author_is_bot === true) return false;
  if (review.independent_review === true) return !isDisqualifiedIndependentApprover(review);
  return (
    typeof review.author_association === "string"
    && REPOSITORY_REVIEWER_ASSOCIATIONS.has(review.author_association.trim().toUpperCase())
  );
}

function parseItemHeadCommitTime(item?: JsonObject): number {
  if (!item) return Number.NEGATIVE_INFINITY;
  const headOid = typeof item.headRefOid === "string" ? item.headRefOid.trim().toLowerCase() : undefined;
  return parseHeadCommitTime(item.head_committed_at, item, headOid);
}

function actionableExactHeadReviewVerdict(
  review: JsonObject,
  headCommitTime: number = Number.NEGATIVE_INFINITY,
): "DISMISSED" | "CONFLICT" | "APPROVE" | "REQUEST_CHANGES" | null {
  const state = String(review.state ?? "").trim().toUpperCase();
  if (state === "DISMISSED") return "DISMISSED";
  const verdict = review.verdict === "APPROVE" || review.verdict === "REQUEST_CHANGES" ? review.verdict : null;
  if (review.valid_verdict_review === true) {
    if (verdict === "APPROVE" && review.author_is_pr_author !== true && isDisqualifiedIndependentApprover(review)) {
      return null;
    }
    return verdict;
  }
  const formal = review.author_is_pr_author === true
    ? null
    : (review.formal_github_verdict === "APPROVE" || review.formal_github_verdict === "REQUEST_CHANGES"
      ? review.formal_github_verdict
      : null);
  if (formal === "APPROVE" && isDisqualifiedIndependentApprover(review)) {
    return null;
  }
  if (formal !== null && verdict !== null && formal !== verdict) return "CONFLICT";
  if (formal !== null) return formal;
  let coversHeadCommit: boolean | undefined;
  if (typeof review.covers_head_commit === "boolean") {
    coversHeadCommit = review.covers_head_commit;
  } else if (Number.isFinite(headCommitTime)) {
    const submittedMs = typeof review.submitted_at === "string"
      ? parseIsoTimestamp(review.submitted_at)?.getTime() ?? null
      : null;
    coversHeadCommit = submittedMs !== null && submittedMs >= headCommitTime;
  }
  const explicitHeadBinding = headBindingExplicitlyBindsCurrentHead(review.head_binding);
  const explicitlyBindsHead = explicitHeadBinding !== null
    ? explicitHeadBinding
    : review.explicitly_binds_head === true;
  if (
    isCommentedRequestChangesObjection({
      state,
      verdict,
      isPrAuthor: review.author_is_pr_author === true,
      reviewerDeclaration: review.reviewer_declaration,
      coversHeadCommit,
      explicitlyBindsHead,
    })
  ) {
    return "REQUEST_CHANGES";
  }
  return null;
}

function classifyApprovalSources(review: JsonObject): string[] {
  const sources = new Set<string>();
  const declaration = String(review.reviewer_declaration ?? "").trim().toLowerCase();
  const independent = isIndependentRepositoryReview(review);
  if (declaration) {
    if (declaration.includes("gpt") || declaration.includes("openai")) {
      sources.add("declared_gpt_openai");
    } else if (declaration.includes("gemini") || declaration.includes("google") || declaration.includes("antigravity")) {
      sources.add("declared_gemini_antigravity");
    } else {
      sources.add("declared_other");
    }
    if (independent) sources.add("independent_review");
    return [...sources].sort();
  }
  if (independent) {
    return ["independent_review"];
  }
  if (review.valid_verdict_review === true) {
    return ["legacy_bilingual_no_declaration"];
  }
  if (review.author_is_pr_author !== true && review.formal_github_verdict === "APPROVE") {
    return ["formal_github_approved_no_declaration"];
  }
  return ["other_approved"];
}

function activeExactHeadReviewMap(
  reviewSummary: JsonObject,
  headCommitTime: number = Number.NEGATIVE_INFINITY,
): { latestByActor: Map<string, { verdict: string; declaration: string; review: JsonObject }>; hasConflict: boolean } {
  const exactReviews = Array.isArray(reviewSummary.exact_head_reviews) ? reviewSummary.exact_head_reviews : [];
  const latestByActor = new Map<string, { verdict: string; declaration: string; review: JsonObject }>();
  const formalVerdictByLogin = new Map<string, string>();
  let hasConflict = reviewSummary.has_review_conflict === true;
  for (const entry of exactReviews) {
    const review = jsonObject(entry);
    if (!review) continue;
    const actionable = actionableExactHeadReviewVerdict(review, headCommitTime);
    if (actionable === null) continue;
    const loginKey = String(review.author_login ?? "").trim().toLowerCase();
    const actorKey = `${loginKey}\0${String(review.reviewer_declaration ?? "").trim().toLowerCase()}`;
    const state = String(review.state ?? "").trim().toUpperCase();
    const isNonAuthor = review.author_is_pr_author !== true;
    if (actionable === "DISMISSED") {
      latestByActor.delete(actorKey);
      if (isNonAuthor && loginKey) formalVerdictByLogin.delete(loginKey);
    } else if (actionable === "CONFLICT") {
      hasConflict = true;
      latestByActor.set(actorKey, {
        verdict: "REQUEST_CHANGES",
        declaration: String(review.reviewer_declaration ?? "").toLowerCase(),
        review,
      });
      if (isNonAuthor && loginKey && (state === "APPROVED" || state === "CHANGES_REQUESTED")) {
        formalVerdictByLogin.set(loginKey, "REQUEST_CHANGES");
      }
    } else {
      // Align with pr_review_approval_closeout.ts effectiveOpinions:
      // a non-author COMMENTED approval cannot displace that reviewer's
      // still-active formal CHANGES_REQUESTED opinion on the same head.
      if (
        isNonAuthor
        && state === "COMMENTED"
        && actionable === "APPROVE"
        && loginKey
        && formalVerdictByLogin.get(loginKey) === "REQUEST_CHANGES"
      ) {
        continue;
      }
      if (isNonAuthor && loginKey && (state === "APPROVED" || state === "CHANGES_REQUESTED")) {
        formalVerdictByLogin.set(loginKey, actionable);
      }
      latestByActor.set(actorKey, {
        verdict: actionable,
        declaration: String(review.reviewer_declaration ?? "").toLowerCase(),
        review,
      });
    }
  }
  return { latestByActor, hasConflict };
}

function hasActiveRequestChanges(latestByActor: Map<string, { verdict: string; declaration: string; review: JsonObject }>): boolean {
  return Array.from(latestByActor.values()).some((entry) => entry.verdict === "REQUEST_CHANGES");
}

function hasMatchingApprovedReviewerDeclaration(item: JsonObject, requiredTokens: string[]): boolean {
  const reviewSummary = jsonObject(item.review_summary);
  if (!reviewSummary || reviewSummary.effective_verdict !== "APPROVE" || reviewSummary.has_review_conflict === true) {
    return false;
  }
  const { latestByActor, hasConflict } = activeExactHeadReviewMap(reviewSummary, parseItemHeadCommitTime(item));
  if (hasConflict || hasActiveRequestChanges(latestByActor)) return false;
  return Array.from(latestByActor.values()).some(
    (entry) => entry.verdict === "APPROVE" && requiredTokens.some((tok) => entry.declaration.includes(tok)),
  );
}

function collectApprovalSources(item: JsonObject): string[] {
  const reviewSummary = jsonObject(item.review_summary);
  if (!reviewSummary || reviewSummary.effective_verdict !== "APPROVE" || reviewSummary.has_review_conflict === true) {
    return [];
  }
  const { latestByActor, hasConflict } = activeExactHeadReviewMap(reviewSummary, parseItemHeadCommitTime(item));
  if (hasConflict || hasActiveRequestChanges(latestByActor)) return [];
  const sources = new Set<string>();
  for (const entry of latestByActor.values()) {
    if (entry.verdict === "APPROVE") {
      for (const source of classifyApprovalSources(entry.review)) {
        sources.add(source);
      }
    }
  }
  if (sources.size === 0 && Array.isArray(reviewSummary.approval_sources)) {
    for (const raw of reviewSummary.approval_sources) {
      if (typeof raw === "string" && raw.trim()) sources.add(raw.trim());
    }
  }
  if (sources.size === 0) {
    sources.add("other_approved");
  }
  return [...sources].sort();
}

function itemRepositorySlug(item: JsonObject): string {
  return typeof item.repository === "string" ? item.repository.trim() : "";
}

function compareRepositoryItems(aRaw: unknown, bRaw: unknown): number {
  const a = jsonObject(aRaw);
  const b = jsonObject(bRaw);
  const repoCmp = (a ? itemRepositorySlug(a) : "").localeCompare(b ? itemRepositorySlug(b) : "");
  if (repoCmp !== 0) return repoCmp;
  const aNum = a && typeof a.number === "number" && Number.isInteger(a.number) ? a.number : -1;
  const bNum = b && typeof b.number === "number" && Number.isInteger(b.number) ? b.number : -1;
  if (aNum !== bNum) return aNum - bNum;
  const aHead = a && typeof a.headRefOid === "string" ? a.headRefOid : "";
  const bHead = b && typeof b.headRefOid === "string" ? b.headRefOid : "";
  return aHead.localeCompare(bHead);
}

function isMultiRepositoryObservation(
  signalScope: JsonObject | null,
  repo: JsonObject | null,
  items: readonly unknown[] | null,
): boolean {
  if (Array.isArray(signalScope?.repositories) && signalScope.repositories.length > 1) {
    return true;
  }
  if (Array.isArray(repo?.repositories) && repo.repositories.length > 1) {
    return true;
  }
  if (items !== null) {
    const seen = new Set<string>();
    for (const raw of items) {
      const obj = jsonObject(raw);
      const slug = obj ? itemRepositorySlug(obj) : "";
      if (slug) {
        seen.add(slug);
        if (seen.size > 1) return true;
      }
    }
  }
  return false;
}

function buildApprovalSourceBuckets(items: JsonObject[], qualifyWithRepository: boolean): JsonObject {
  if (!qualifyWithRepository) {
    const buckets = new Map<string, Set<number>>();
    for (const item of items) {
      const prNumber = typeof item.number === "number" && Number.isInteger(item.number) ? item.number : null;
      if (prNumber === null) continue;
      for (const source of collectApprovalSources(item)) {
        let numbers = buckets.get(source);
        if (!numbers) {
          numbers = new Set<number>();
          buckets.set(source, numbers);
        }
        numbers.add(prNumber);
      }
    }
    return Object.fromEntries(
      [...buckets.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([bucket, numbers]) => [bucket, [...numbers].sort((a, b) => a - b)]),
    );
  }
  const buckets = new Map<string, Map<string, { repo: string; number: number }>>();
  for (const item of items) {
    const prNumber = typeof item.number === "number" && Number.isInteger(item.number) ? item.number : null;
    if (prNumber === null) continue;
    const repo = itemRepositorySlug(item);
    const key = repo ? `${repo}#${prNumber}` : `#${prNumber}`;
    for (const source of collectApprovalSources(item)) {
      let entries = buckets.get(source);
      if (!entries) {
        entries = new Map<string, { repo: string; number: number }>();
        buckets.set(source, entries);
      }
      entries.set(key, { repo, number: prNumber });
    }
  }
  return Object.fromEntries(
    [...buckets.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([bucket, entries]) => [
        bucket,
        [...entries.entries()]
          .sort(([, a], [, b]) => a.repo.localeCompare(b.repo) || a.number - b.number)
          .map(([key]) => key),
      ]),
  );
}

function hasIncompleteReviewCoverage(item: JsonObject, reviewSummary: JsonObject | null): boolean {
  return item.reviews_coverage_incomplete === true || reviewSummary?.reviews_coverage_incomplete === true;
}

const MICROS_PER_HOUR = 3_600_000_000n;

function stalledAgeThresholdMicros(hours: number): bigint {
  const [mantissa, exponent = "0"] = hours.toString().split("e");
  const [whole, fraction = ""] = mantissa.split(".");
  const shift = Number(exponent) - fraction.length;
  const micros = BigInt(whole + fraction) * MICROS_PER_HOUR;
  if (shift >= 0) return micros * 10n ** BigInt(shift);
  const divisor = 10n ** BigInt(-shift);
  // Ages are integral microseconds, so a fractional cutoff must round up.
  return (micros + divisor - 1n) / divisor;
}

function classifyStalledBucket(stalledAgeMicros: bigint, authorReplyBypass: boolean): string {
  if (authorReplyBypass) return "awaiting_maintainer_reply";
  if (stalledAgeMicros >= 168n * MICROS_PER_HOUR) return "7d_plus";
  if (stalledAgeMicros >= 72n * MICROS_PER_HOUR) return "72h_plus";
  if (stalledAgeMicros >= 24n * MICROS_PER_HOUR) return "24h_to_72h";
  return "under_24h";
}

const ARCHITECTURE_FREEZE_TAG = "[架构膨胀/撞车冻结]";
const STEWARD_BLOAT_MIN_ADDITIONS = 1500;
const STEWARD_BLOAT_MAX_DEL_ADD_RATIO = 0.15;

function extractPrModuleRoots(item: JsonObject): string[] {
  const roots = new Set<string>();
  const rawFiles: string[] = [];
  for (const field of ["files", "changed_files", "key_files", "module_roots"]) {
    const val = item[field];
    if (!Array.isArray(val)) continue;
    for (const entry of val) {
      if (typeof entry === "string" && entry.trim()) rawFiles.push(entry.trim());
      else if (entry && typeof entry === "object" && typeof (entry as JsonObject).path === "string") {
        rawFiles.push(String((entry as JsonObject).path).trim());
      }
    }
  }
  for (const raw of rawFiles) {
    const norm = raw.replaceAll("\\", "/").replace(/^\/+/, "");
    const parts = norm.split("/");
    if (parts[0] === "packages" && parts.length >= 2 && parts[1] !== "README.md") {
      roots.add(`packages/${parts[1]}`);
    } else if (parts[0] === "apps" && parts[1] === "workbench" && parts[2] === "packages" && parts.length >= 6 && parts[4] === "src") {
      const seg = parts[5];
      if (!seg.includes(".")) roots.add(`apps/workbench/packages/${parts[3]}/src/${seg}`);
    } else if (parts[0] === "loopx" && (parts[1] === "control_plane" || parts[1] === "capabilities" || parts[1] === "extensions") && parts.length >= 3) {
      const seg = parts[2];
      if (!seg.includes(".")) roots.add(`loopx/${parts[1]}/${seg}`);
    }
  }
  return [...roots].sort();
}

export function detectStewardPrArchitectureAlerts(rawItems: readonly unknown[]): {
  alerts: JsonObject[];
  frozenPrKeys: Set<string>;
} {
  const alertsByKey = new Map<string, {
    repository: string;
    number: number;
    headRefOid: string | null;
    additions: number;
    deletions: number;
    del_add_ratio: number;
    reasons: Set<string>;
    overlapping_modules: Set<string>;
    colliding_prs: Set<number>;
  }>();
  const moduleToPrs = new Map<string, Array<{ repo: string; number: number; key: string }>>();

  const parsedItems: Array<{ item: JsonObject; repo: string; number: number; key: string; additions: number; deletions: number }> = [];
  for (const raw of rawItems) {
    const item = jsonObject(raw);
    if (!item || item.isDraft === true) continue;
    const state = typeof item.state === "string" ? item.state.toUpperCase() : "OPEN";
    if (state !== "OPEN") continue;
    const num = typeof item.number === "number" && Number.isInteger(item.number) ? item.number : null;
    if (num === null) continue;
    const repo = itemRepositorySlug(item);
    const key = repo ? `${repo}#${num}` : `#${num}`;
    const scale = jsonObject(item.scale);
    const additions = typeof item.additions === "number" ? item.additions : (typeof scale?.additions === "number" ? scale.additions : 0);
    const deletions = typeof item.deletions === "number" ? item.deletions : (typeof scale?.deletions === "number" ? scale.deletions : 0);
    parsedItems.push({ item, repo, number: num, key, additions, deletions });
    for (const modRoot of extractPrModuleRoots(item)) {
      const scopedMod = repo ? `${repo}:${modRoot}` : modRoot;
      const list = moduleToPrs.get(scopedMod) ?? [];
      list.push({ repo, number: num, key });
      moduleToPrs.set(scopedMod, list);
    }
  }

  function ensureAlert(entry: typeof parsedItems[number]) {
    let record = alertsByKey.get(entry.key);
    if (!record) {
      const ratio = entry.additions > 0 ? Number((entry.deletions / entry.additions).toFixed(4)) : 1;
      record = {
        repository: entry.repo,
        number: entry.number,
        headRefOid: typeof entry.item.headRefOid === "string" ? entry.item.headRefOid
          : (typeof entry.item.head_oid === "string" ? entry.item.head_oid : null),
        additions: entry.additions,
        deletions: entry.deletions,
        del_add_ratio: ratio,
        reasons: new Set<string>(),
        overlapping_modules: new Set<string>(),
        colliding_prs: new Set<number>(),
      };
      alertsByKey.set(entry.key, record);
    }
    return record;
  }

  const byKey = new Map(parsedItems.map(p => [p.key, p]));
  for (const entry of parsedItems) {
    const ratio = entry.additions > 0 ? entry.deletions / entry.additions : 1;
    if (entry.additions > STEWARD_BLOAT_MIN_ADDITIONS && ratio < STEWARD_BLOAT_MAX_DEL_ADD_RATIO) {
      ensureAlert(entry).reasons.add("architecture_bloat_pure_additive");
    }
  }

  for (const [scopedMod, owners] of moduleToPrs.entries()) {
    if (owners.length < 2) continue;
    const modName = scopedMod.includes(":") ? scopedMod.split(":", 2)[1] : scopedMod;
    for (const owner of owners) {
      const entry = byKey.get(owner.key);
      if (!entry) continue;
      const alert = ensureAlert(entry);
      alert.reasons.add("in_flight_module_collision");
      alert.overlapping_modules.add(modName);
      for (const peer of owners) {
        if (peer.number !== owner.number) alert.colliding_prs.add(peer.number);
      }
    }
  }

  const alerts: JsonObject[] = [...alertsByKey.values()]
    .sort((a, b) => a.repository.localeCompare(b.repository) || a.number - b.number)
    .map(rec => ({
      ...(rec.repository ? { repository: rec.repository } : {}),
      number: rec.number,
      headRefOid: rec.headRefOid,
      freeze_tag: ARCHITECTURE_FREEZE_TAG,
      additions: rec.additions,
      deletions: rec.deletions,
      del_add_ratio: rec.del_add_ratio,
      reasons: [...rec.reasons].sort(),
      overlapping_modules: [...rec.overlapping_modules].sort(),
      colliding_pr_numbers: [...rec.colliding_prs].sort((a, b) => a - b),
      recommended_action: "freeze_routine_review_nudge_and_escalate_for_architectural_convergence",
    }));

  return { alerts, frozenPrKeys: new Set(alertsByKey.keys()) };
}

function filterScopedRepositoryItems(
  rawItems: unknown[],
  filter: JsonObject | null,
  observedAtValue: unknown,
  frozenPrKeys: ReadonlySet<string> = new Set(),
): { items: JsonObject[]; observationIncomplete: boolean } {
  const hours = jsonObject(filter?.min_stalled_hours_by_verdict);
  const byVerdict = hours && new Map(Object.entries(hours).map(
    ([verdict, value]) => [verdict, stalledAgeThresholdMicros(Number(value))],
  ));
  const commonThreshold = typeof filter?.min_stalled_hours === "number"
    ? stalledAgeThresholdMicros(filter.min_stalled_hours) : null;
  const usesAge = byVerdict !== null || commonThreshold !== null;
  const observedAtMicros = usesAge && typeof observedAtValue === "string"
    ? parseTodoTimestampMicros(observedAtValue.trim()) : null;
  if (usesAge && observedAtMicros === null) {
    throw new EffectRuntimeRequestError("scoped monitor min_stalled_hours requires a valid observed_at timestamp");
  }
  const effectiveVerdicts = monitoredVerdicts(filter);
  const requiredApprovers = Array.isArray(filter?.required_approver_declarations)
    ? filter.required_approver_declarations.map(String)
    : null;
  const authorMode = typeof filter?.author_mode === "string" ? filter.author_mode : null;
  const authors = Array.isArray(filter?.authors) ? new Set(filter.authors.map(String)) : null;

  const matched: JsonObject[] = [];
  for (const rawItem of rawItems) {
    const item = jsonObject(rawItem);
    if (!item) continue;
    if (filter?.exclude_drafts === true && item.isDraft === true) continue;
    if (filter?.exclude_architecture_frozen === true && typeof item.number === "number") {
      const repoSlug = itemRepositorySlug(item);
      const itemKey = repoSlug ? `${repoSlug}#${item.number}` : `#${item.number}`;
      if (frozenPrKeys.has(itemKey)) continue;
    }
    if (authorMode !== null && authors !== null) {
      const login = prAuthorLogin(item);
      if (authorMode === "include" && (!login || !authors.has(login))) continue;
      if (authorMode === "exclude" && login && authors.has(login)) continue;
    }
    const reviewSummary = jsonObject(item.review_summary);
    if (hasIncompleteReviewCoverage(item, reviewSummary)) {
      return { items: [], observationIncomplete: true };
    }
    const exactReviewState = reviewSummary !== null
      ? activeExactHeadReviewMap(reviewSummary, parseItemHeadCommitTime(item))
      : null;
    const activeExactRequestChanges = exactReviewState !== null
      && (exactReviewState.hasConflict || hasActiveRequestChanges(exactReviewState.latestByActor));
    if (
      filter?.exclude_conflicting === true
      && (
        String(item.mergeable ?? "").toUpperCase() === "CONFLICTING"
        || reviewSummary?.has_review_conflict === true
        || exactReviewState?.hasConflict === true
      )
    ) {
      continue;
    }
    const verdict = activeExactRequestChanges ? "REQUEST_CHANGES" : reviewSummary?.effective_verdict;
    // A missing review observation cannot prove an unreviewed head.
    if (byVerdict && (typeof verdict !== "string" || !PR_SIGNAL_VERDICTS.has(verdict))) {
      return { items: [], observationIncomplete: true };
    }
    const selected = String(verdict ?? "NONE");
    if (effectiveVerdicts && !effectiveVerdicts.has(selected)) continue;
    if (requiredApprovers !== null && !hasMatchingApprovedReviewerDeclaration(item, requiredApprovers)) {
      continue;
    }
    const thresholdMicros = byVerdict?.get(selected) ?? commonThreshold;
    if (thresholdMicros !== null && observedAtMicros !== null) {
      const authorReplied = item.author_replied_after_request_changes === true
        || reviewSummary?.author_replied_after_request_changes === true;
      const hasExplicitStalledSince = Object.prototype.hasOwnProperty.call(item, "stalled_since")
        || (reviewSummary !== null && Object.prototype.hasOwnProperty.call(reviewSummary, "stalled_since"));
      const rawStalledSince = typeof item.stalled_since === "string"
        ? item.stalled_since
        : (typeof reviewSummary?.stalled_since === "string" ? reviewSummary.stalled_since : null);
      if (
        selected === "REQUEST_CHANGES" && rawStalledSince === null
        && (byVerdict !== null || (hasExplicitStalledSince && effectiveVerdicts?.size === 1))
      ) {
        continue;
      }
      // Fail closed when comment pagination did not reach the stalled anchor or a newer
      // author/maintainer reply, so evicted replies cannot drop awaiting_maintainer_reply.
      const commentsCoverageIncomplete = item.comments_coverage_incomplete === true
        || reviewSummary?.comments_coverage_incomplete === true;
      if (commentsCoverageIncomplete) {
        return { items: [], observationIncomplete: true };
      }
      const updatedAt = typeof item.updatedAt === "string" ? item.updatedAt : null;
      const basisIso = byVerdict && selected !== "REQUEST_CHANGES" ? updatedAt : rawStalledSince ?? updatedAt;
      const basisMicros = basisIso === null ? null : parseTodoTimestampMicros(basisIso.trim());
      if (byVerdict && basisMicros === null) return { items: [], observationIncomplete: true };
      const stalledAgeMicros = basisMicros === null ? null : observedAtMicros - basisMicros;
      const authorReplyBypass = authorReplied && authorMode === "exclude"
        && (byVerdict === null || selected === "REQUEST_CHANGES");
      const thresholdMet = stalledAgeMicros !== null && stalledAgeMicros >= thresholdMicros;
      if (!authorReplyBypass && !thresholdMet) {
        continue;
      }
      matched.push({
        ...item,
        stalled_threshold_met: thresholdMet,
        stalled_bucket: classifyStalledBucket(stalledAgeMicros ?? 0n, authorReplyBypass),
      });
    } else {
      matched.push(item);
    }
  }
  return { items: matched, observationIncomplete: false };
}

const PAGINATION_AND_DERIVED_ITEM_FIELDS = [
  "reviews_coverage_incomplete",
] as const;

const PAGINATION_AND_DERIVED_REVIEW_SUMMARY_FIELDS = [
  "reviews_coverage_incomplete",
  "approval_sources",
] as const;

const DERIVED_EXACT_HEAD_REVIEW_FIELDS = [
  "author_association",
  "author_is_bot",
  "independent_review",
] as const;

const AGE_FILTER_ITEM_FIELDS = [
  "stalled_since",
  "author_replied_after_request_changes",
  "comments_coverage_incomplete",
  "stalled_threshold_met",
  "stalled_bucket",
] as const;

const AGE_FILTER_REVIEW_SUMMARY_FIELDS = [
  "latest_request_changes_review_id",
  "stalled_since",
  "author_replied_after_request_changes",
  "comments_coverage_incomplete",
] as const;

function omitKeys(obj: JsonObject, keysToOmit: readonly string[]): JsonObject {
  const omit = new Set(keysToOmit);
  return Object.fromEntries(Object.entries(obj).filter(([key]) => !omit.has(key)));
}

function projectReviewSummaryForMaterialHash(
  reviewSummary: JsonObject,
  keysToOmit: readonly string[],
): JsonObject {
  const projected = omitKeys(reviewSummary, keysToOmit);
  if (Array.isArray(projected.exact_head_reviews)) {
    projected.exact_head_reviews = projected.exact_head_reviews.map((entry) => {
      const review = jsonObject(entry);
      return review ? omitKeys(review, DERIVED_EXACT_HEAD_REVIEW_FIELDS) : entry;
    });
  }
  return projected;
}

function projectRepositoryItemForMaterialHash(rawItem: unknown, usesStalledAgeFilter: boolean): unknown {
  const item = jsonObject(rawItem);
  if (!item) return rawItem;
  const reviewSummary = jsonObject(item.review_summary);
  if (usesStalledAgeFilter) {
    const hasStalledSinceClock = typeof item.stalled_since === "string"
      || typeof reviewSummary?.stalled_since === "string";
    const omittedItemFields = hasStalledSinceClock
      ? ["comments_coverage_incomplete", "updatedAt", ...PAGINATION_AND_DERIVED_ITEM_FIELDS]
      : ["comments_coverage_incomplete", ...PAGINATION_AND_DERIVED_ITEM_FIELDS];
    const projectedItem = omitKeys(item, omittedItemFields);
    if (reviewSummary !== null) {
      projectedItem.review_summary = projectReviewSummaryForMaterialHash(reviewSummary, [
        "comments_coverage_incomplete",
        ...PAGINATION_AND_DERIVED_REVIEW_SUMMARY_FIELDS,
      ]);
    }
    return projectedItem;
  }
  const projectedItem = omitKeys(item, [...AGE_FILTER_ITEM_FIELDS, ...PAGINATION_AND_DERIVED_ITEM_FIELDS]);
  if (reviewSummary !== null) {
    projectedItem.review_summary = projectReviewSummaryForMaterialHash(reviewSummary, [
      ...AGE_FILTER_REVIEW_SUMMARY_FIELDS,
      ...PAGINATION_AND_DERIVED_REVIEW_SUMMARY_FIELDS,
    ]);
  }
  return projectedItem;
}

/** Combine authorized local portfolio, inbox and optional repository signal
 * snapshots into one deterministic change gate for custom Steward monitors.
 * Unavailable external signal reads fail closed so transient provider errors
 * never overwrite the last verified hash or trigger spurious model wakeups. */
export function observeStewardSignalMonitor(params: JsonObject): JsonObject {
  const previousHash = typeof params.previous_hash === "string" && params.previous_hash
    ? params.previous_hash : null;
  const incompleteObservation: JsonObject = {
    result_hash: previousHash,
    material_change: false,
    observation_incomplete: true,
    own_monitor_bookkeeping_excluded: true,
  };
  const signalScope = normalizeStewardSignalMonitorScope(params.signal_scope);
  const repo = params.repository_snapshot == null ? null : requireJsonObject(params.repository_snapshot, "repository signal");
  if (repo !== null && (repo.status === "unavailable" || repo.truncated === true || !Array.isArray(repo.items))) {
    return incompleteObservation;
  }
  const portfolio = params.portfolio_observation == null ? null
    : requireJsonObject(params.portfolio_observation, "portfolio observation");
  const inboxItems = Array.isArray(params.inbox_items) ? params.inbox_items : [];
  const rawRepoItems = repo === null ? null : (Array.isArray(repo.items) ? repo.items : []);
  if (signalScope === null && rawRepoItems !== null) {
    for (const rawItem of rawRepoItems) {
      const item = jsonObject(rawItem);
      if (item && hasIncompleteReviewCoverage(item, jsonObject(item.review_summary))) {
        return incompleteObservation;
      }
    }
  }
  const prFilter = signalScope === null ? null : jsonObject(signalScope.pr_filter);
  const delegationFilter = signalScope === null ? null : jsonObject(signalScope.delegation_filter);
  const delegationSnapshot = params.delegation_snapshot == null ? null
    : requireJsonObject(params.delegation_snapshot, "delegation signal");
  const delegationEval = delegationFilter !== null
    ? evaluateDelegationObservation(
      delegationSnapshot,
      delegationFilter,
      params.observed_at ?? delegationSnapshot?.observed_at ?? repo?.observed_at,
    )
    : null;
  if (delegationEval?.observationIncomplete) {
    return incompleteObservation;
  }
  const usesStalledAgeFilter = prFilter?.min_stalled_hours !== undefined
    || prFilter?.min_stalled_hours_by_verdict !== undefined;
  const architectureFreeze = rawRepoItems !== null
    ? detectStewardPrArchitectureAlerts(rawRepoItems)
    : { alerts: [] as JsonObject[], frozenPrKeys: new Set<string>() };
  const scopedResult = signalScope !== null && rawRepoItems !== null
    ? filterScopedRepositoryItems(
      rawRepoItems,
      prFilter,
      params.observed_at ?? repo?.observed_at,
      architectureFreeze.frozenPrKeys,
    )
    : null;
  if (scopedResult?.observationIncomplete) {
    return incompleteObservation;
  }
  const multiRepo = isMultiRepositoryObservation(signalScope, repo, rawRepoItems);
  const scopedRepoItems = scopedResult === null
    ? null
    : (multiRepo ? [...scopedResult.items].sort(compareRepositoryItems) : scopedResult.items);
  const baseRepoItems = scopedRepoItems ?? (multiRepo && rawRepoItems !== null ? [...rawRepoItems].sort(compareRepositoryItems) : rawRepoItems);
  const hashedRepoItems = baseRepoItems === null
    ? null
    : baseRepoItems.map((item) => projectRepositoryItemForMaterialHash(item, usesStalledAgeFilter));
  const includePortfolio = signalScope === null ? true : signalScope.include_portfolio === true;
  const includeInbox = signalScope === null ? true : signalScope.include_inbox === true;
  const facts = signalScope === null
    ? {
      portfolio_hash: portfolio?.result_hash ?? null,
      inbox_items: inboxItems,
      repository_items: hashedRepoItems,
    }
    : {
      signal_scope: signalScope,
      portfolio_hash: includePortfolio ? (portfolio?.result_hash ?? null) : null,
      inbox_items: includeInbox ? inboxItems : [],
      repository_items: hashedRepoItems,
      ...(delegationEval !== null ? { delegation_buckets: delegationEval.hashedBuckets } : {}),
    };
  const clocks = new Set(["snapshot_id", "portfolio_snapshot_id", "collected_at",
    "collection_completed_at", "generated_at", "evaluated_at", "age_seconds", "observed_at"]);
  function canonical(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value)
      .filter(([key]) => !clocks.has(key)).sort(([a], [b]) => a.localeCompare(b))
      .map(([key, item]) => [key, canonical(item)]));
    return value;
  }
  const effectiveVerdicts = monitoredVerdicts(prFilter);
  const approvalSourceBuckets = scopedRepoItems !== null && effectiveVerdicts?.has("APPROVE")
    ? buildApprovalSourceBuckets(scopedRepoItems, multiRepo)
    : null;
  const resultHash = "sha256:" + createHash("sha256").update(JSON.stringify(canonical(facts))).digest("hex");
  const pureDelegation =
    delegationEval !== null
    && !includePortfolio
    && !includeInbox
    && hashedRepoItems === null;
  // Healthy work and exhausted or owner-gated stalls update the cursor quietly.
  const materialChange = previousHash !== resultHash && (!pureDelegation
    || delegationEval.buckets.newly_concluded.length > 0
    || delegationEval.buckets.stalled_unacknowledged.some(row => row.auto_nudge_eligible)
    || delegationEval.buckets.stalled_in_flight.some(row => row.auto_nudge_eligible));
  return {
    result_hash: resultHash,
    material_change: materialChange,
    observation_incomplete: false,
    own_monitor_bookkeeping_excluded: true,
    ...(scopedRepoItems !== null ? { scoped_repository_items: scopedRepoItems } : {}),
    ...(architectureFreeze.alerts.length > 0 ? { architecture_freeze_alerts: architectureFreeze.alerts } : {}),
    ...(approvalSourceBuckets !== null ? { approval_source_buckets: approvalSourceBuckets } : {}),
    ...(delegationEval !== null ? {
      delegation_buckets: delegationEval.buckets,
      delegation_summary: delegationEval.summary,
    } : {}),
  };
}

/** The local Agent watches its native work, never the private steward portfolio.
 * Complete canonical Todo rows are supplied by the existing native reader.
 * Other watches' clocks/receipts cannot manufacture a work transition. */
export function observeManagedWork(params: JsonObject): JsonObject {
  const goal = requireJsonObject(params.goal, "original Goal");
  const actor = requireJsonObject(params.actor, "original managed Agent");
  if (goal.goal_id !== actor.goal_id || goal.goal_instance_id !== actor.goal_instance_id || !Array.isArray(params.todos)) {
    throw new EffectRuntimeRequestError("the complete original Goal work source is unavailable");
  }
  const tasks = params.todos.map(value => requireJsonObject(value, "native Todo"))
    .filter(row => row.task_class !== "continuous_monitor")
    .sort((a, b) => String(a.todo_id).localeCompare(String(b.todo_id)))
    .map(row => Object.fromEntries(["todo_id", "status", "priority", "task_class", "action_kind", "claimed_by",
      "title", "note", "evidence", "reason", "completion_receipt_id"].map(key => [key, row[key] ?? null])));
  return {...monitorObservation({goal_id: goal.goal_id, goal_instance_id: goal.goal_instance_id, tasks}, params.previous_hash),
    observed_task_count: tasks.length, own_monitor_bookkeeping_excluded: true};
}

export function planStewardManagedMode(params: JsonObject): JsonObject {
  const current = stewardManagedBasis(params);
  if (!Number.isSafeInteger(params.binding_revision) || Number(params.binding_revision) < 0) {
    throw new EffectRuntimeRequestError("current conversation revision is required");
  }
  // A creation by this exact operation can be recovered after bootstrap or
  // registration loses its response. Mutable Goal state is checked above,
  // not included in the immutable pre-creation consent basis.
  const fingerprint = [current.id, current.binding.provider_ref, current.binding.operator_ref,
    current.binding.project_ref, current.source, current.sessionId, current.session.upstream_thread_id ?? null,
    current.workspace, params.binding_revision, params.runtime_profile ?? null];
  const planId = createHash("sha256").update(JSON.stringify(fingerprint)).digest("hex");
  return {schema_version: "loopx_steward_managed_mode_plan_v0", plan_id: planId,
    binding_id: current.id, session_id: current.sessionId, goal_id: current.goalId,
    agent_id: AGENT_ID, creation_operation_id: current.creation, workspace_path: current.workspace,
    already_prepared: current.actor !== null, model_invoked: false, scheduling_enabled: false,
    execution_authority_granted: false};
}

export function bindStewardManagedActor(params: JsonObject): JsonObject {
  const current = stewardManagedBasis(params);
  const goal = current.goal;
  if (!goal || !Array.isArray(goal.registered_agents) || !goal.registered_agents.includes(AGENT_ID)) {
    throw new EffectRuntimeRequestError("native Goal and Agent registration must be read back before binding");
  }
  return normalizeStewardManagedActor({schema_version: STEWARD_MANAGED_ACTOR_SCHEMA,
    goal_id: current.goalId, goal_instance_id: goal.goal_instance_id, agent_id: AGENT_ID,
    session_id: current.sessionId, source_ref: current.source, creation_operation_id: current.creation});
}

/** The Loop selects host access. Directory hints coordinate work between peers.
 * A write still requires the same admitted task, current lease and actual checkout.
 */
export function canonicalNativeTaskSandboxPolicy(params: JsonObject): JsonObject {
  const mode = params.session_permission_mode === undefined ? "workspace_write" : params.session_permission_mode;
  if (!codexTaskPermission(mode)) throw new EffectRuntimeRequestError("unknown managed permission");
  const actor = requireJsonObject(params.actor, "original native Task actor");
  const authority = requireJsonObject(params.authority, "admitted Task authority");
  const validation = requireJsonObject(params.validation, "current Task validation plan");
  const identity = requireJsonObject(authority._work_identity, "checked original work identity");
  const preparation = requireJsonObject(authority.execution_preparation, "original Task execution preparation");
  const undeclaredTask = validation.state === "unbound" && validation.reason === "no_declaration"
    && validation.source === null && validation.canonical_done === false
    && Array.isArray(validation.effects) && validation.effects.length === 0;
  const hostSupported =
    params.host === "codex-app-server"
    || params.host === "oar";
  if (!(hostSupported && actor.schema_version === "loopx_managed_session_actor_v0"
    && typeof actor.workspace_path === "string" && actor.workspace_path.length > 0
    && identity.goal_id === actor.goal_id && identity.agent_id === actor.agent_id
    && identity.todo_id === validation.todo_id && preparation.todo_id === validation.todo_id
    && preparation.agent_id === actor.agent_id && preparation.state === "ready"
    && preparation.delivery_allowed === true && authority.should_run === true
    && authority.normal_delivery_allowed === true && (validation.state === "ready" || undeclaredTask))) {
    throw new EffectRuntimeRequestError("native host policy requires the original admitted Task, validation and execution lease");
  }
  const readonly = {type: "readOnly", networkAccess: false};
  const codex = params.host === "codex-app-server";
  if (params.registered_watch !== undefined) {
    if (!codex || requireJsonObject(params.registered_watch, "original watch").todo_id !== identity.todo_id) {
      throw new EffectRuntimeRequestError("the managed watch no longer owns this observation");
    }
    return readonly;
  }
  if (params.host === "oar"
      && (typeof params.oar_runtime_id !== "string" || !OAR_MANAGED_RUNTIME_IDS.has(params.oar_runtime_id))) {
    throw new EffectRuntimeRequestError(
      "native OAR host policy requires an authorized unrestricted_explicit runtime (antigravity, claude, pi, or opencode)",
    );
  }

  if (codex && (params.creation_read_only === true || mode === "read_only")) return readonly;

  const lease = requireJsonObject(params.task_lease, "current original Task write lease");
  if (lease.schema_version !== "task_lease_v0" || lease.status !== "active"
      || lease.goal_id !== actor.goal_id || lease.todo_id !== validation.todo_id || lease.owner !== actor.agent_id
      || !Number.isSafeInteger(lease.version) || Number(lease.version) < 1
      || !Array.isArray(lease.write_scopes)) {
    throw new EffectRuntimeRequestError("native Task writes require the same current execution lease");
  }
  const paths = actor.workspace_path.startsWith("/") ? posix : win32;
  if (!paths.isAbsolute(actor.workspace_path)) {
    throw new EffectRuntimeRequestError("native filesystem policy requires the original absolute workspace");
  }
  const workspace = paths.resolve(actor.workspace_path);
  if (!codex) {
    return {type: "unrestricted_explicit", permissionMode: "unrestricted_explicit",
      oarRuntimeId: params.oar_runtime_id, sandboxEnforced: false, readOnlyEnforced: false,
      workspacePath: workspace, admittedWriteScope: "workspace_write"};
  }
  if (paths.parse(workspace).root === workspace) {
    throw new EffectRuntimeRequestError("a filesystem root is not a task checkout");
  }
  // Only a current host observation can lift the offline default of older
  // transports. Never derive permissions from the prompt or remembered capabilities.
  const selected = jsonObject(authority.selected_todo);
  const networkAccess = params.host_network_disabled === false
    && [actor.goal_id, actor.agent_id, identity.todo_id].every(id => typeof id === "string" && id.trim().length > 0)
    && selected?.task_class === "advancement_task" && selected.todo_id === identity.todo_id
    && selected.agent_id === actor.agent_id && selected.claimed_by === actor.agent_id;
  if (mode === "unrestricted_explicit") {
    // Full Access also grants network. Keep the same live task and claim checks.
    if (!networkAccess) throw new EffectRuntimeRequestError("full access requires an owned network-eligible task");
  }
  return codexWritePolicy(workspace, mode === "unrestricted_explicit", networkAccess);
}

function codexWritePolicy(workspace: string, fullAccess: boolean, networkAccess: boolean): JsonObject {
  if (fullAccess) return {type: "dangerFullAccess"};
  return {type: "workspaceWrite", writableRoots: [workspace], networkAccess,
    excludeTmpdirEnvVar: true, excludeSlashTmp: true};
}
