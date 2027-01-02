/** Single TypeScript owner for capability-skip monitor fallback contract selection. */
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA =
  "work_item_capability_monitor_fallback_request_v0";
export const CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA =
  "work_item_capability_monitor_fallback_result_v0";

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function requireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string`);
  }
  return value;
}

function requireNonNegInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new EffectRuntimeRequestError(`${label} must be a non-negative integer`);
  }
  return value;
}

function safeCount(value: unknown): number {
  if (value === null || value === undefined || value === false || value === "") {
    return 0;
  }
  if (typeof value === "boolean") {
    return value ? 1 : 0;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return 0;
    return Math.max(0, Math.trunc(value));
  }
  if (typeof value === "string") {
    const trimmed = stripPythonWhitespace(value);
    if (!/^[+-]?[0-9](?:_?[0-9])*$/.test(trimmed)) {
      return 0;
    }
    const parsed = Number.parseInt(trimmed.replaceAll("_", ""), 10);
    return Number.isSafeInteger(parsed) ? Math.max(0, parsed) : 0;
  }
  return 0;
}

function evaluateFallbackContract(params: JsonObject): JsonObject {
  const gateAction = params.capability_gate_action;
  const monitorOpenCount = requireNonNegInt(
    params.monitor_open_count,
    "monitor_open_count",
  );
  if (gateAction !== "skip" || monitorOpenCount === 0) {
    return {
      schema_version: CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA,
      matched: false,
      mode: null,
      contract: null,
      fallback: null,
    };
  }

  const workLaneSchemaVersion = requireString(
    params.work_lane_schema_version,
    "work_lane_schema_version",
  );
  const fallbackSchemaVersion = requireString(
    params.fallback_schema_version,
    "fallback_schema_version",
  );
  const rawClasses = params.blocked_candidate_classes;
  if (!Array.isArray(rawClasses)) {
    throw new EffectRuntimeRequestError("blocked_candidate_classes must be an array");
  }
  let blockedAdvancementCount = 0;
  let blockedDueMonitorCount = 0;
  for (const item of rawClasses) {
    if (item === "advancement_task") {
      blockedAdvancementCount += 1;
    } else if (item === "continuous_monitor") {
      blockedDueMonitorCount += 1;
    }
  }

  const capabilityUnavailableReason =
    blockedAdvancementCount > 0
      ? "advancement_unavailable_by_capability"
      : "due_monitor_unavailable_by_capability";

  let fallbackReason: string;
  if (blockedAdvancementCount > 0 && blockedDueMonitorCount > 0) {
    fallbackReason =
      "advancement and due-monitor candidates require unavailable capabilities, " +
      "so remaining current-agent monitor work must stay visible to the scheduler";
  } else if (blockedDueMonitorCount > 0) {
    fallbackReason =
      "due-monitor candidates require unavailable capabilities, so their " +
      "diagnostic monitor state must stay visible to the scheduler";
  } else {
    fallbackReason =
      "all advancement candidates require unavailable capabilities, so " +
      "current-agent monitor work must remain visible to the scheduler";
  }

  const baseFallback: JsonObject = {
    schema_version: fallbackSchemaVersion,
    source: "quota.capability_gate",
    capability_gate_action: "skip",
    blocked_advancement_count: blockedAdvancementCount,
    blocked_due_monitor_count: blockedDueMonitorCount,
    reason: fallbackReason,
  };

  const monitorDueCount = safeCount(params.monitor_due_count);
  const monitorDueItemsCount = requireNonNegInt(
    params.monitor_due_items_count,
    "monitor_due_items_count",
  );
  if (monitorDueCount > 0 && monitorDueItemsCount > 0) {
    return {
      schema_version: CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA,
      matched: true,
      mode: "due_monitor_attempt",
      contract: {
        schema_version: workLaneSchemaVersion,
        lane: "continuous_monitor",
        monitor_kind: "todo_monitor_due",
        next_lane: "continuous_monitor",
        obligation: "attempt_due_monitor",
        must_attempt_work: true,
        reason_codes: [capabilityUnavailableReason, "monitor_due"],
        monitor_policy:
          "attempt_due_monitor_once_then_writeback_or_no_spend_if_unchanged",
        monitor_due_count: monitorDueCount,
        selected_todo_id: params.first_due_todo_id ?? null,
        selected_next_due_at: params.first_due_next_due_at ?? null,
        action:
          "attempt the selected due continuous_monitor todo because all " +
          "advancement candidates are unavailable to this agent",
      },
      fallback: {
        ...baseFallback,
        mode: "due_monitor_attempt",
      },
    };
  }

  const monitorScheduleGapCount = safeCount(params.monitor_schedule_gap_count);
  const monitorScheduleGapItemsCount = requireNonNegInt(
    params.monitor_schedule_gap_items_count,
    "monitor_schedule_gap_items_count",
  );
  if (monitorScheduleGapCount > 0 && monitorScheduleGapItemsCount > 0) {
    return {
      schema_version: CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA,
      matched: true,
      mode: "monitor_schedule_metadata_repair",
      contract: {
        schema_version: workLaneSchemaVersion,
        lane: "advancement_task",
        monitor_kind: "todo_monitor_schedule_gap",
        next_lane: "continuous_monitor",
        obligation: "repair_monitor_schedule_metadata",
        must_attempt_work: true,
        reason_codes: [
          capabilityUnavailableReason,
          "monitor_schedule_metadata_gap",
        ],
        monitor_policy: "repair_schedule_metadata_before_quiet_wait",
        monitor_schedule_gap_count: monitorScheduleGapCount,
        selected_todo_id: params.first_gap_todo_id ?? null,
        action:
          "repair the selected continuous_monitor todo by adding cadence/" +
          "next_due_at, superseding it, or recording an explicit no-schedule " +
          "policy before quiet scheduler backoff",
      },
      fallback: {
        ...baseFallback,
        mode: "monitor_schedule_metadata_repair",
      },
    };
  }

  return {
    schema_version: CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA,
    matched: true,
    mode: "monitor_quiet_wait",
    contract: {
      schema_version: workLaneSchemaVersion,
      lane: "continuous_monitor",
      monitor_kind: "todo_monitor",
      next_lane: "continuous_monitor",
      obligation: "quiet_until_material_monitor_transition",
      must_attempt_work: false,
      reason_codes: [capabilityUnavailableReason, "monitor_todo_present"],
      monitor_policy: "write_once_per_material_transition_else_no_spend",
      monitor_open_count: monitorOpenCount,
      material_transition:
        "a monitor todo may write back only material state transitions, regressions, or concrete blockers",
      action: "wait quietly for material monitor evidence",
    },
    fallback: {
      ...baseFallback,
      mode: "monitor_quiet_wait",
    },
  };
}

export function evaluateCapabilityMonitorFallbackPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `work_item.capability_monitor_fallback.evaluate requires schema_version=${CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA}`,
    );
  }
  if (params.operation === "build_fallback_contract") {
    return evaluateFallbackContract(params);
  }
  throw new EffectRuntimeRequestError(
    `unsupported work_item.capability_monitor_fallback.evaluate operation: ${String(params.operation)}`,
  );
}
