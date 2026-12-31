/**
 * Canonical OAR error & failure taxonomy adapter for LoopX.
 *
 * Replaces duplicated vendor-specific regex/status failure classifiers across
 * Python host adapters (`hosts/dsh/host_failure_map.py`, `codex_cli.py`) with
 * one typed mapping over OAR's structured `FailureClass`, `failureAdvice`, and
 * typed session errors (`SessionNotFoundError`, `SessionUnavailableError`,
 * `ResumeCwdError`, `UnsupportedOptionError`, `RuntimeFailureError`,
 * `ModelConfirmationError`).
 */
import { failureAdvice, type FailureAdvice } from "@botiverse/oar/observe";
import { ResumeCwdError, type FailureClass, type TurnOutcome } from "@botiverse/oar";

import { parseIsoTimestamp } from "../runtime_timestamp.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";

export type LoopxHostFailureKind =
  | "auth_failed"
  | "quota_exhausted"
  | "rate_limited"
  | "provider_capacity"
  | "provider_overloaded"
  | "contract_rejected"
  | "transport_lost"
  | "executor_timeout"
  | "output_budget_exhausted"
  | "session_missing"
  | "unknown";

export type LoopxRecoveryKind = "resume_session" | "invalidate_session" | null;

export interface LoopxMappedOarFailure {
  readonly failure_class: FailureClass;
  readonly failure_kind: LoopxHostFailureKind;
  readonly retryable: boolean;
  readonly session_invalidated: boolean;
  readonly recovery_kind: LoopxRecoveryKind;
  readonly reason: string;
  readonly status: number | null;
  readonly resets_at: string | null;
  readonly quota_reset_seconds?: number;
  readonly rate_limit_type: string | null;
  readonly credential_problem: string | null;
  readonly advice: FailureAdvice;
}

const FAILURE_CLASS_TO_LOOPX_KIND: Readonly<Record<FailureClass, LoopxHostFailureKind>> = {
  auth: "auth_failed",
  quota: "quota_exhausted",
  billing: "quota_exhausted",
  rate_limited: "rate_limited",
  overloaded: "provider_overloaded",
  provider: "provider_overloaded",
  model_unavailable: "contract_rejected",
  input_too_large: "contract_rejected",
  model_refused: "contract_rejected",
  invalid_request: "contract_rejected",
  output_schema: "contract_rejected",
  limit_reached: "output_budget_exhausted",
  runtime_exited: "transport_lost",
  unknown: "unknown",
};

const RESUMABLE_FAILURE_CLASSES = new Set<FailureClass>([
  "rate_limited",
  "overloaded",
  "provider",
  "runtime_exited",
]);

const RESUME_CWD_REASONS = new Set([
  "not_listed",
  "other_cwd",
  "cwd_unreported",
  "listing_unavailable",
]);

function resumeCwdReason(record: Record<string, unknown>): string | undefined {
  // OAR's ResumeCwdError keeps `name = "UnsupportedOptionError"` and exposes
  // its discriminator as `reason`. Also accept a serialized details.reason
  // object so older host boundaries do not turn this into message guessing.
  const details = record.details;
  const nested = details && typeof details === "object"
    ? (details as Record<string, unknown>)
    : undefined;
  const reasons = [record.reason, record.resume_cwd_reason, nested?.reason, nested?.resume_cwd_reason]
    .filter(value => value !== undefined);
  if (!reasons.length) return undefined;
  const [reason] = reasons;
  return typeof reason === "string" && RESUME_CWD_REASONS.has(reason) && reasons.every(value => value === reason)
    ? reason : "listing_unavailable";
}

function resumeCwdPath(record: Record<string, unknown>, camel: string, snake: string): string | undefined {
  const details = record.details;
  const nested = details && typeof details === "object"
    ? (details as Record<string, unknown>)
    : undefined;
  const values = [record[camel], record[snake], nested?.[camel], nested?.[snake]]
    .filter(value => value !== undefined && value !== null);
  if (!values.length) return undefined;
  const [first] = values;
  return typeof first === "string" && first.trim().length > 0 && values.every(value => value === first)
    ? first
    : undefined;
}

const INVALIDATING_FAILURE_CLASSES = new Set<FailureClass>([
  "model_unavailable",
  "output_schema",
]);

export function mapOarFailureClassToLoopxKind(failureClass: FailureClass): LoopxHostFailureKind {
  return FAILURE_CLASS_TO_LOOPX_KIND[failureClass] ?? "unknown";
}

export function mapOarTurnOutcomeToLoopxFailure(
  outcome: TurnOutcome,
  nowMs = Date.now(),
): LoopxMappedOarFailure | null {
  if (outcome.kind !== "failed") return null;
  const failureClass: FailureClass = outcome.failure;
  const advice = failureAdvice(failureClass);
  const failureKind = mapOarFailureClassToLoopxKind(failureClass);
  const sessionInvalidated = INVALIDATING_FAILURE_CLASSES.has(failureClass);
  const recoveryKind: LoopxRecoveryKind = sessionInvalidated
    ? "invalidate_session"
    : RESUMABLE_FAILURE_CLASSES.has(failureClass)
      ? "resume_session"
      : null;

  const status = "status" in outcome && typeof outcome.status === "number"
    ? outcome.status
    : null;
  const resetsAt = "resetsAt" in outcome && typeof outcome.resetsAt === "string"
    ? outcome.resetsAt
    : null;
  // Convert only an attributable quota instant. The scheduler owns cooldown bounds.
  const reset = failureClass === "quota" && resetsAt?.endsWith("Z") ? parseIsoTimestamp(resetsAt) : null;
  const resetSeconds = reset ? Math.ceil((reset.getTime() - nowMs) / 1000) : 0;
  const rateLimitType = "rateLimitType" in outcome && typeof outcome.rateLimitType === "string"
    ? outcome.rateLimitType
    : null;
  const credentialProblem = "credential" in outcome && typeof outcome.credential === "string"
    ? outcome.credential
    : null;

  return {
    failure_class: failureClass,
    failure_kind: failureKind,
    retryable: advice.retry !== "no",
    session_invalidated: sessionInvalidated,
    recovery_kind: recoveryKind,
    reason: typeof outcome.reason === "string" ? outcome.reason : "",
    status,
    resets_at: resetsAt,
    ...(resetSeconds > 0 ? { quota_reset_seconds: resetSeconds } : {}),
    rate_limit_type: rateLimitType,
    credential_problem: credentialProblem,
    advice,
  };
}

/**
 * Convert typed OAR session/runtime exceptions into structured
 * `EffectRuntimeRequestError` codes so Python callers never parse vendor error
 * messages to distinguish missing sessions, occupied sessions, cwd mismatch, or
 * unsupported options.
 */
export function normalizeOarError(
  error: unknown,
  opening?: { readonly resume?: string; readonly cwd: string; readonly fork?: unknown },
): EffectRuntimeRequestError {
  if (error instanceof EffectRuntimeRequestError) {
    return error;
  }
  const err = error instanceof Error ? error : new Error(String(error));
  const name = err.name;
  const record = err as unknown as Record<string, unknown>;

  if (name === "SessionNotFoundError") {
    return new EffectRuntimeRequestError(
      err.message || "OAR session not found",
      "oar_session_not_found",
    );
  }
  if (name === "SessionUnavailableError") {
    const reason = typeof record.reason === "string" ? record.reason : "unavailable";
    return new EffectRuntimeRequestError(
      err.message || `OAR session unavailable (${reason})`,
      reason === "in_use"
        ? "oar_session_in_use"
        : reason === "archived"
          ? "oar_session_archived"
          : "oar_session_unavailable",
    );
  }
  const resumeReason = resumeCwdReason(record);
  if (
    error instanceof ResumeCwdError
    || name === "ResumeCwdError"
    || (name === "UnsupportedOptionError" && record.option === "cwd" && resumeReason !== undefined)
  ) {
    // In @botiverse/oar >= 0.145 ResumeCwdError intentionally retains the
    // UnsupportedOptionError name. Its cwd option plus typed reason is the
    // stable discriminator; never classify a generic cwd option error here.
    // Only the native error for this exact open can authorize empty-thread recovery.
    if (opening && (!(error instanceof ResumeCwdError) || !opening.resume || opening.fork ||
        error.sessionId !== opening.resume || error.requestedCwd !== opening.cwd)) {
      return new EffectRuntimeRequestError(
        "Could not match directory evidence to this resume", "oar_resume_cwd_unverified", undefined, "listing_unavailable",
      );
    }
    const reason = resumeReason ?? "other_cwd";
    const code = reason === "not_listed"
      ? "oar_resume_cwd_unlisted"
      : reason === "listing_unavailable" || reason === "cwd_unreported"
        ? "oar_resume_cwd_unverified"
        : "oar_resume_cwd_mismatch";
    const savedCwd = resumeReason === "other_cwd" ? resumeCwdPath(record, "savedCwd", "saved_cwd") : undefined;
    const requestedCwd = resumeCwdPath(record, "requestedCwd", "requested_cwd");
    return new EffectRuntimeRequestError(
      err.message || "OAR could not confirm the saved resume directory",
      code,
      undefined,
      reason,
      savedCwd || requestedCwd ? { ...(savedCwd ? { savedCwd } : {}), ...(requestedCwd ? { requestedCwd } : {}) } : undefined,
    );
  }
  if (name === "UnsupportedOptionError") {
    const option = typeof record.option === "string" ? record.option : "unknown";
    return new EffectRuntimeRequestError(
      err.message || `OAR runtime refused option '${option}'`,
      "oar_unsupported_session_option",
    );
  }
  if (name === "ModelConfirmationError") {
    return new EffectRuntimeRequestError(
      err.message || "OAR runtime did not confirm requested model",
      "oar_model_confirmation_failed",
    );
  }
  if (name === "RuntimeFailureError") {
    return new EffectRuntimeRequestError(
      err.message || "OAR runtime failure",
      "oar_runtime_failure",
    );
  }
  return new EffectRuntimeRequestError(
    err.message || "OAR session host operation failed",
    "oar_host_error",
  );
}
