/** Typed Managed LoopX attempt-slot ledger and retry-transition rules.
 *
 * Centralizes operation-slot parsing, attempt-stage classification, retry
 * ordinal arithmetic, transient exponential backoff, and pre-host failure
 * predicates so admission and continuation logic operate on typed ledger state
 * instead of scattered string-suffix regexes.
 */
import type { JsonObject } from "../runtime_decode.ts";
import { jsonObject } from "../runtime_decode.ts";
import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { repeatableTurnStart } from "../capability_hooks.ts";
import { readTurnSelectionRejection } from "../turn_driver/selection_rejection.ts";

export type ManagedAttemptStage =
  | "primary"
  | "precommit_retry"
  | "admission_retry"
  | "precommit_admission_retry"
  | "quota_retry";

export type ManagedAttemptKind = "advancement_bound" | "advancement_choice" | "replan";

export interface ManagedAttemptSlot {
  readonly operation: string;
  readonly base_slot: string;
  readonly kind: ManagedAttemptKind;
  readonly stage: ManagedAttemptStage;
  readonly quota_ordinal: number;
  readonly is_primary: boolean;
}

export type ManagedRetryDecision =
  | { retry_allowed: true; retry_operation: string }
  | { retry_allowed: false }
  | { retry_allowed: false; next_eligible_at_ms: number; reason: string };

const QUOTA_RETRY_SUFFIX_RE = /^(.+)\.quota-retry\.([1-9][0-9]*)$/u;
const PRELIMINARY_SUFFIX_RE = /^(.+?)\.(precommit-retry(?:\.admission-retry)?|admission-retry)$/u;
const ADVANCEMENT_SLOT_RE = /^advancement\.(choice\.)?[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/u;

const PRE_DISPATCH_ERROR_CODES = new Set([
  "resume_failed",
  "runtime_unavailable",
  "model_auth_unavailable",
  "server_restarted",
]);

/** Parse a managed operation identifier into a typed attempt-ledger slot. */
export function parseManagedAttemptSlot(
  operation: string,
  options: { review: boolean; choices: boolean },
): ManagedAttemptSlot | null {
  const numbered = QUOTA_RETRY_SUFFIX_RE.exec(operation);
  const preliminary = numbered ? null : PRELIMINARY_SUFFIX_RE.exec(operation);
  const baseSlot = numbered?.[1] ?? preliminary?.[1] ?? operation;
  const quotaOrdinal = numbered ? Number(numbered[2]) : 0;
  if (!Number.isSafeInteger(quotaOrdinal) || quotaOrdinal < 0) return null;

  let stage: ManagedAttemptStage;
  if (numbered) {
    stage = "quota_retry";
  } else if (preliminary?.[2] === "precommit-retry.admission-retry") {
    stage = "precommit_admission_retry";
  } else if (preliminary?.[2] === "precommit-retry") {
    stage = "precommit_retry";
  } else if (preliminary?.[2] === "admission-retry") {
    stage = "admission_retry";
  } else {
    stage = "primary";
  }

  let kind: ManagedAttemptKind;
  if (options.review) {
    if (options.choices) return null;
    kind = "replan";
  } else {
    const task = ADVANCEMENT_SLOT_RE.exec(baseSlot);
    if (!task || Boolean(task[1]) !== options.choices) return null;
    kind = options.choices ? "advancement_choice" : "advancement_bound";
  }

  return {
    operation,
    base_slot: baseSlot,
    kind,
    stage,
    quota_ordinal: quotaOrdinal,
    is_primary: !options.review && stage === "primary",
  };
}

/** Derive the monotonic quota-attempt ordinal from the parsed ledger slot. */
export function computeManagedQuotaAttempt(slot: ManagedAttemptSlot): number {
  const firstAttempt =
    slot.kind === "replan" || slot.stage === "primary"
      ? 1
      : slot.stage === "precommit_admission_retry"
        ? 3
        : 2;
  return firstAttempt + slot.quota_ordinal;
}

/** Derive the next deterministic operation slot identifier for a retry transition. */
export function nextManagedRetryOperation(slot: ManagedAttemptSlot): string {
  return slot.is_primary
    ? `${slot.base_slot}.precommit-retry`
    : `${slot.base_slot}.quota-retry.${slot.quota_ordinal + 1}`;
}

/** Bounded exponential backoff (60s -> 120s -> ... -> 3600s) for transient pre-dispatch/selection waits. */
export function managedTransientBackoffSeconds(quotaAttempt: number): number {
  const exponent = Math.max(0, Math.min(quotaAttempt - 1, 6));
  return Math.min(3600, 60 * (2 ** exponent));
}

/** Evaluate whether the retry cooldown window has elapsed for a completed prior attempt. */
export function evaluateManagedRetryDelay(
  completedMicros: bigint,
  nowMs: number,
  delaySeconds: number,
  retryOperation: string,
  reason: string,
): ManagedRetryDecision {
  const dueMs = Number(completedMicros / 1000n) + delaySeconds * 1000;
  return nowMs < dueMs
    ? { retry_allowed: false, next_eligible_at_ms: dueMs, reason }
    : { retry_allowed: true, retry_operation: retryOperation };
}

export function isManagedPreDispatchFailure(turn: JsonObject): boolean {
  return turn.status === "failed"
    && turn.response === null
    && turn.upstream_turn_id === null
    && turn.delta_count === 0
    && turn.first_event_at === null
    && typeof turn.error_code === "string"
    && PRE_DISPATCH_ERROR_CODES.has(turn.error_code);
}

/** Losing a worker during preparation requires a positive journal match.
 * Admission still verifies that the original host never started. */
export function isManagedRestartInterruptedTurn(turn: JsonObject, slot: ManagedAttemptSlot, journal: unknown): boolean {
  return turn.response === null
    && turn.delta_count === 0
    && (
      (turn.status === "failed" && turn.error_code === "server_restarted")
      || (turn.status === "failed" && turn.error_code === "execution_worker_exited"
        && slot.kind === "advancement_bound" && slot.is_primary && journal === "present")
      || (turn.status === "interrupted" && turn.error_code == null)
    );
}

/** True when a non-quota native execution failed before starting any host turn or writing state. */
export function isManagedPreHostZeroEffectFailure(
  prior: JsonObject,
  result: JsonObject,
  effects: JsonObject,
  journal: unknown,
): boolean {
  if (!(prior.status === "completed"
    && prior.error_code == null
    && prior.has_error !== true
    && prior.delta_count === 0
    && result.schema_version === "loopx_turn_execution_v0"
    && result.mode === "run_once"
    && result.ok === false
    && (result.replayed == null || result.replayed === false)
    && result.error_code !== "quota_exhausted"
    && jsonObject(result.host_failure)?.kind !== "quota_exhausted"
    && result.status == null
    && result.result_kind == null
    && result.receipt == null
    && journal === "absent")) {
    return false;
  }
  if (prior.upstream_turn_id === null
      && effects.host_invoked === false
      && effects.state_written === false
      && effects.quota_spent === false
      && effects.scheduler_acknowledged === false) {
    return true;
  }
  return result.error_code === "lock_acquire_timeout"
    && effects.state_written !== true
    && effects.quota_spent !== true
    && effects.scheduler_acknowledged !== true
    && repeatableTurnStart(result);
}

export function isManagedRepeatableFailure(prior: JsonObject, result: JsonObject): boolean {
  return prior.status === "completed"
    && prior.error_code == null
    && prior.has_error !== true
    && result.schema_version === "loopx_turn_execution_v0"
    && result.mode === "run_once"
    && result.ok === false
    && (result.replayed == null || result.replayed === false)
    && repeatableTurnStart(result);
}

export function isManagedPreHostRefusalCode(code: unknown): boolean {
  return code === "lock_acquire_timeout" || code === "quota_canonical_source_changed";
}

export function isManagedRefusedBeforeHost(
  result: JsonObject,
  effects: JsonObject,
  journal: unknown,
): boolean {
  const selection = jsonObject(result.agent_selection);
  const plannedLockTimeoutKey = result.error_code === "lock_acquire_timeout"
    && typeof result.resume_turn_key === "string"
    && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key);
  return effects.state_written === false
    && effects.quota_spent === false
    && effects.scheduler_acknowledged === false
    && result.effects_scope === "current_invocation"
    && effects.host_invoked === false
    && (result.agent_selection == null || (selection?.host_invoked === false && selection.todo_id == null))
    && (result.resume_turn_key == null || plannedLockTimeoutKey)
    && (result.quota_slot_spend_count == null || result.quota_slot_spend_count === 0)
    && result.status == null
    && result.result_kind == null
    && result.receipt == null
    && journal === "absent";
}

export function isManagedUnboundSelectionRejection(event: JsonObject, choiceTodoId: string): boolean {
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
