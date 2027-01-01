/** Steward periodic-report and monitor-restart recovery admission rules. */
import {isDeepStrictEqual} from "node:util";
import type { JsonObject } from "../runtime_decode.ts";
import { jsonObject, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { floorEpochSecondsMicros, parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { readTurnSelectionRejection } from "../turn_driver/selection_rejection.ts";
import { repeatableTurnStart } from "../capability_hooks.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import {isQuotaExhaustedHostFailure} from "../quota/run_decision.ts";
import { turnPlanWorkSource } from "../quota/turn_envelope.ts";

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
// A lost Chat acknowledgement is not a failed write. Only the exact
// persisted context frontier plus independent poll/lease proofs permits
// another observation. Never repeat the ambiguous Chat mutation itself.
const CHAT_STORE_ACK_TIMEOUT =
  /^TypeScript Effect runtime returned no verifiable response for chat\.store\.transact \(request budget \d+(?:\.\d+)?s\); the operation may have committed\. Read its exact durable receipt before any retry$/;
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

export function sameReportRequestField(key: string, priorValue: unknown, requestValue: unknown): boolean {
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

function hasCompactedEventRevision(original: JsonObject): boolean {
  const rev = original.event_compaction_revision;
  // rev is [st_ino, st_size, st_mtime_ns]; 64-bit nanosecond timestamps exceed
  // Number.MAX_SAFE_INTEGER (~9e15) when parsed into JS numbers, so check
  // finite non-negative integer rather than Number.isSafeInteger.
  return Array.isArray(rev)
    && rev.length === 3
    && rev.every(value => typeof value === "number" && Number.isFinite(value) && Number.isInteger(value) && value >= 0);
}

function hasSingleManagerContextEvidence(
  basis: JsonObject,
  prior: JsonObject,
  events: unknown,
  original: JsonObject,
): boolean {
  if (requireJsonObject(prior.actor, "original watch actor").schema_version !== "loopx_steward_managed_actor_v0"
      || !Array.isArray(basis.contexts) || basis.contexts.length !== 1
      || !Array.isArray(basis.phases)
      || !Array.isArray(events)
      || events.filter(kind => kind === "manager.context").length !== 1) {
    return false;
  }
  const uncompactedPhase = basis.phases.length === 1
    && requireJsonObject(basis.phases[0], "original watch phase").phase === "manager_context"
    && events.filter(kind => kind === "agent.phase").length === 1;
  const compactedPhase = hasCompactedEventRevision(original)
    && basis.phases.length === 0
    && events.filter(kind => kind === "agent.phase").length === 0
    && isDeepStrictEqual(events, ["turn.queued", "manager.context", "turn.failed"]);
  if (!uncompactedPhase && !compactedPhase) {
    return false;
  }
  return requireJsonObject(basis.contexts[0], "watch context").schema_version === "manager_turn_context_v1";
}

export function admitMonitorRestartRecovery(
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
  const postContextWatchRecoverable = hasSingleManagerContextEvidence(basis, prior, events, original) && (
    original.error_code === "runtime_unavailable"
    || original.error_code === "lock_acquire_timeout"
    || original.error_code === "runtime_error" && (
      original.error === "steward monitor external signal source temporarily unavailable"
      || original.error === "the selected App identity could not be verified"
      || (original.error === MISSING_MONITOR_LANE
        && isDeepStrictEqual(events, ["turn.queued", "agent.phase", "manager.context", "turn.failed"]))
      || original.error === "the portfolio scope changed after observation"
      || original.error === "disk I/O error"
      || original.error === WORKER_EXITED_ERROR
      || (typeof original.error === "string" && (
        FILE_LOCK_TIMEOUT_ERROR_PATTERN.test(original.error)
        || READONLY_STEWARD_ADMIT_TIMEOUT_ERROR_PATTERN.test(original.error)
        || (CHAT_STORE_ACK_TIMEOUT.test(original.error)
          && isDeepStrictEqual(events, ["turn.queued", "agent.phase", "manager.context", "turn.failed"]))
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
export function admitReportQuotaRecovery(params: JsonObject, request: JsonObject, session: JsonObject): void {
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
export function admitReportTimeoutRecovery(params: JsonObject, request: JsonObject, session: JsonObject): void {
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
export function admitReportSelectionRecovery(params: JsonObject, request: JsonObject, sessionId: unknown): void {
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
      || ["host_invoked", "quota_spent", "scheduler_acknowledged"].some(key => effects[key] !== false)
      || typeof effects.state_written !== "boolean"
      || !repeatableTurnStart(result, true)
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


export function reportSettlementOnly(params: JsonObject, request: JsonObject, todo: JsonObject): boolean {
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

