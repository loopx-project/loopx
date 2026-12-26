/** Frozen administrative archival record for a side-effect-free historical Turn. */
import {DEFAULT_TASK_LEASE_TTL_SECONDS} from "../work_items/task_lease_record.ts";
import type {JsonObject} from "../effect_program.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";

export const SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA = "quota_side_effect_free_turn_archival_v0";
export const SIDE_EFFECT_FREE_TURN_ARCHIVAL_TRIGGERS = ["auto_stale_turn", "explicit_archive"] as const;
export type SideEffectFreeTurnArchivalTrigger = (typeof SIDE_EFFECT_FREE_TURN_ARCHIVAL_TRIGGERS)[number];

export const STALE_UNSETTLED_TURN_AUTO_ARCHIVE_SECONDS = DEFAULT_TASK_LEASE_TTL_SECONDS + 3600;

/** A preflight observation never replaces the commit-time check under lock. */
export function autoArchiveCooldownElapsed(recordedAt: unknown, observedMicros: bigint | null): boolean {
  if (typeof recordedAt !== "string" || observedMicros === null) return false;
  const recordedMicros = parseTodoTimestampMicros(recordedAt, true);
  return recordedMicros !== null &&
    observedMicros - recordedMicros >= BigInt(STALE_UNSETTLED_TURN_AUTO_ARCHIVE_SECONDS) * 1_000_000n;
}

/** Historical readback validates the frozen record shape without reading current leases. */
export function isSideEffectFreeTurnArchival(
  value: unknown,
  bindingKind: string,
  bindingId: string | null,
): boolean {
  const record = typeof value === "object" && value !== null && !Array.isArray(value) ? value as JsonObject : null;
  if (!record || record.schema_version !== SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA
      || (bindingKind !== "todo" && bindingKind !== "autonomous_replan")
      || !bindingId || record.binding_kind !== bindingKind || record.binding_id !== bindingId
      || record.source !== "turn_settlement"
      || !SIDE_EFFECT_FREE_TURN_ARCHIVAL_TRIGGERS.includes(record.trigger as SideEffectFreeTurnArchivalTrigger)
      || Object.keys(record).sort().join("|") !== [
        "schema_version", "effect_id", "binding_kind", "binding_id", "source",
        "observed_at", "original_receipt_event_id", "trigger", "observation_fingerprint",
      ].sort().join("|")) {
    return false;
  }
  return typeof record.observed_at === "string"
    && parseTodoTimestampMicros(record.observed_at, true) !== null
    && typeof record.effect_id === "string" && !!record.effect_id
    && typeof record.original_receipt_event_id === "string" && !!record.original_receipt_event_id
    && /^[a-f0-9]{16}$/u.test(String(record.observation_fingerprint));
}

/** Validate a standalone archival record payload using its self-declared binding. */
export function isSideEffectFreeTurnArchivalRecord(value: unknown): boolean {
  const record = typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as JsonObject : null;
  if (!record || typeof record.binding_kind !== "string" || typeof record.binding_id !== "string") {
    return false;
  }
  return isSideEffectFreeTurnArchival(record, record.binding_kind, record.binding_id);
}
