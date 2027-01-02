/**
 * Stateless OAR session telemetry and public status projections shared by
 * `chat_oar_runtime.ts` and native Chat HTTP routes.
 */

import type { JsonObject } from "../effect_program.ts";
import { isRecord } from "./chat_store_io.ts";

export function boundLiveStatus(telemetry: JsonObject, sessionKey: string): JsonObject | null {
  if (telemetry.session_key !== sessionKey || telemetry.exited === true) return null;
  const status = telemetry.status;
  if (!isRecord(status)) return null;
  if ((status.kind === "idle" || status.kind === "running") && status.released !== true) {
    return status;
  }
  return null;
}

function isPrintableStatusText(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 160 &&
    value.trim().length > 0 &&
    !/[\x00-\x1f\x7f-\x9f]/.test(value)
  );
}

export function isOarSessionEndedTelemetry(
  telemetry: JsonObject,
  key: string,
): boolean {
  if (telemetry.session_key !== key) return false;
  if (telemetry.exited === true) return true;
  const status = telemetry.status;
  if (typeof status === "string") {
    return status === "closed" || status === "released" || status === "exited";
  }
  if (isRecord(status)) {
    return (
      status.released === true ||
      status.kind === "closed" ||
      status.kind === "released" ||
      status.kind === "exited"
    );
  }
  return false;
}

/**
 * Project only user-facing OAR session status for the currently bound session.
 * Matches ``loopx/hosts/oar_client.py:public_oar_status_or_none``.
 */
export function publicOarStatusOrNone(
  telemetry: JsonObject,
  key: string,
): JsonObject | null {
  if (isOarSessionEndedTelemetry(telemetry, key)) return null;
  const status = boundLiveStatus(telemetry, key);
  if (status === null) return null;
  const result: JsonObject = { kind: status.kind };
  for (const field of ["model", "effort"] as const) {
    const value = telemetry[field];
    if (isPrintableStatusText(value)) {
      result[field] = value;
    }
  }
  const phase = status.phase;
  if (status.kind === "running") {
    if (
      phase === "waiting_model" ||
      phase === "thinking" ||
      phase === "responding" ||
      phase === "compacting"
    ) {
      result.phase = phase;
    } else if (isRecord(phase) && typeof phase.tool === "string") {
      result.phase = "tool";
    }
  }
  const outcome = status.lastTurnOutcome;
  if (
    status.kind === "idle" &&
    isRecord(outcome) &&
    (outcome.kind === "completed" ||
      outcome.kind === "aborted" ||
      outcome.kind === "failed")
  ) {
    result.last_outcome = outcome.kind;
  }
  const context = telemetry.context_usage;
  const percent = isRecord(context) ? context.percent : null;
  if (
    typeof percent === "number" &&
    Number.isFinite(percent) &&
    percent >= 0 &&
    percent <= 100
  ) {
    result.context_percent = percent;
  }
  const persistence = telemetry.persistence;
  if (isRecord(persistence) && persistence.degraded === true) {
    result.persistence_degraded = true;
    const failedCount = persistence.failed_record_count;
    if (
      typeof failedCount === "number" &&
      Number.isInteger(failedCount) &&
      failedCount > 0
    ) {
      result.failed_record_count = failedCount;
    }
  }
  return result;
}

export function isOarRootEvent(
  event: Record<string, unknown>,
  nativeSessionId: string,
): boolean {
  return (
    Boolean(nativeSessionId) &&
    event.sessionId === nativeSessionId &&
    Array.isArray(event.agentPath) &&
    event.agentPath.length === 0
  );
}

const LEGACY_COMPACTION_EVENTS = new Set([
  "context_compaction", "contextCompaction", "compacted", "session.context_compaction", "thread/compacted",
]);

export function oarEventIndicatesCompaction(event: Record<string, unknown>, nativeSessionId: string): boolean {
  if (event.kind === "compaction_ended") {
    return event.outcome === "completed" && isOarRootEvent(event, nativeSessionId);
  }
  if (("sessionId" in event || "agentPath" in event) && !isOarRootEvent(event, nativeSessionId)) return false;
  const tag = event.kind || event.type || event.event || event.method;
  if (tag == null) return event.compacted === true || event.compaction_observed === true;
  return typeof tag === "string" && LEGACY_COMPACTION_EVENTS.has(tag);
}
