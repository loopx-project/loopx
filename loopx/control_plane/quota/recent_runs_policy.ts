/** Single TypeScript owner for quota recent-run lane filtering, monitor debt arbitration, and delivery continuity. */
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {id as normalizeTodoId} from "../todos/read_codec.ts";
import {
  MATERIAL_DELIVERY_OUTCOMES,
  isProgressDeliveryOutcome,
} from "../work_items/delivery_outcome.ts";
import {QUOTA_MONITOR_POLL_CLASSIFICATION} from "./monitor_poll_codec.ts";

export const QUOTA_RECENT_RUNS_REQUEST_SCHEMA =
  "quota_recent_runs_request_v0";
export const QUOTA_RECENT_RUNS_RESULT_SCHEMA =
  "quota_recent_runs_result_v0";

const MONITOR_DEBT_ARBITRATION_OUTPUT_SCHEMA = "monitor_debt_arbitration_v0";
const NON_WORK_RUN_CLASSIFICATIONS: ReadonlySet<string> = new Set([
  "state_refreshed",
]);
const MATERIAL_OUTCOME_SET: ReadonlySet<string> = new Set(
  MATERIAL_DELIVERY_OUTCOMES,
);

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function pyStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function cloneJsonValue(value: JsonValue): JsonValue {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(cloneJsonValue);
  const copy: JsonObject = {};
  for (const [key, item] of Object.entries(value)) {
    if (item !== undefined) copy[key] = cloneJsonValue(item);
  }
  return copy;
}

function runIsUnchangedMonitorObservation(run: JsonObject): boolean {
  if (pyStrOrEmpty(run.classification) !== QUOTA_MONITOR_POLL_CLASSIFICATION) {
    return false;
  }
  const monitorEvent = isRecord(run.monitor_event) ? run.monitor_event : {};
  if (monitorEvent.material_change === true || run.material_change === true) {
    return false;
  }
  const monitorMode = stripPythonWhitespace(
    pyStrOrEmpty(monitorEvent.monitor_mode),
  );
  if (monitorMode) {
    return (
      monitorMode.endsWith("_observed_without_material_transition") ||
      monitorMode === "monitor_quiet_until_material_transition"
    );
  }
  const healthCheck = stripPythonWhitespace(
    pyStrOrEmpty(run.health_check),
  ).toLowerCase();
  return (
    healthCheck.includes("monitor observation unchanged") ||
    healthCheck.includes("monitor-only poll unchanged")
  );
}

function runIsControllerBookkeeping(run: JsonObject): boolean {
  const classification = stripPythonWhitespace(
    pyStrOrEmpty(run.classification),
  );
  return (
    classification.startsWith("quota_slot_") ||
    classification.startsWith("quota_scheduler_") ||
    NON_WORK_RUN_CLASSIFICATIONS.has(classification)
  );
}

function runOwner(run: JsonObject, requireOwner: boolean): string | null {
  if (requireOwner) {
    if (Object.hasOwn(run, "raw_owner")) {
      return typeof run.raw_owner === "string" && run.raw_owner.length > 0
        ? run.raw_owner
        : null;
    }
    const raw = stripPythonWhitespace(pyStrOrEmpty(run.agent_id));
    return raw || null;
  }
  if (Object.hasOwn(run, "history_owner")) {
    return typeof run.history_owner === "string" && run.history_owner.length > 0
      ? run.history_owner
      : null;
  }
  const raw = stripPythonWhitespace(pyStrOrEmpty(run.agent_id));
  return raw || null;
}

function laneWork(
  runs: readonly JsonObject[],
  agentId: string | null,
  requireOwner = false,
): JsonObject[] {
  const result: JsonObject[] = [];
  for (const run of runs) {
    const owner = runOwner(run, requireOwner);
    if (agentId && owner !== agentId && (owner || requireOwner)) {
      continue;
    }
    if (!runIsControllerBookkeeping(run)) {
      result.push(run);
    }
  }
  return result;
}

function buildObservation(run: JsonObject): JsonObject {
  const event = isRecord(run.monitor_event) ? run.monitor_event : null;
  const mode = event !== null ? event.monitor_mode : null;
  const monitorMode =
    stripPythonWhitespace(pyStrOrEmpty(mode)) ||
    "monitor_observed_without_material_transition";
  return {
    classification: QUOTA_MONITOR_POLL_CLASSIFICATION,
    generated_at: run.generated_at ?? null,
    agent_id: runOwner(run, false),
    monitor_mode: monitorMode,
  };
}

export function consecutiveUnchangedMonitorObservations(options: {
  runs: readonly JsonObject[];
  agentId: string | null;
  scanLimit: number;
}): JsonObject[] {
  const work = laneWork(options.runs, options.agentId, false);
  const limit = Math.max(1, options.scanLimit);
  const observations: JsonObject[] = [];
  for (const run of work.slice(0, limit)) {
    if (!runIsUnchangedMonitorObservation(run)) {
      break;
    }
    const event = isRecord(run.monitor_event) ? run.monitor_event : {};
    const todoId = isPythonTruthy(event.todo_id)
      ? event.todo_id!
      : (run.todo_id ?? null);
    const targetKey = isPythonTruthy(event.target_key)
      ? event.target_key!
      : (run.target_key ?? null);
    observations.push({
      ...buildObservation(run),
      todo_id: todoId,
      target_key: targetKey,
    });
  }
  return observations;
}

export function buildMonitorDebtArbitration(options: {
  runs: readonly JsonObject[];
  agentId: string | null;
  threshold: number;
}): JsonObject {
  const safeThreshold = Math.max(1, Math.trunc(options.threshold));
  const observations = consecutiveUnchangedMonitorObservations({
    runs: options.runs,
    agentId: options.agentId,
    scanLimit: 12,
  });
  const count = observations.length;
  return {
    schema_version: MONITOR_DEBT_ARBITRATION_OUTPUT_SCHEMA,
    active: count >= safeThreshold,
    consecutive_unchanged_monitor_turns: count,
    threshold: safeThreshold,
    policy:
      "after the threshold, same-or-higher-priority runnable advancement " +
      "wins over unchanged monitor catch-up; reply_due and material " +
      "monitor transitions reset or preempt this backoff",
  };
}

function deliveryAnchor(run: JsonObject, agentId: string): JsonObject | null {
  const todoId = normalizeTodoId(run.todo_id);
  const deliveryOutcome = stripPythonWhitespace(
    pyStrOrEmpty(run.delivery_outcome),
  );
  if (!todoId || !MATERIAL_OUTCOME_SET.has(deliveryOutcome)) {
    return null;
  }
  const anchor: JsonObject = {
    todo_id: todoId,
    delivery_outcome: deliveryOutcome,
    generated_at: run.generated_at ?? null,
  };
  const checkpoint = run.vision_checkpoint;
  if (
    isRecord(checkpoint) &&
    checkpoint.agent_id === agentId &&
    checkpoint.schema_version === "vision_checkpoint_v0"
  ) {
    anchor.delivery_boundary = Object.hasOwn(checkpoint, "delivery_boundary")
      ? checkpoint.delivery_boundary
      : "semantic_closeout";
  }
  const vision = run.agent_vision;
  if (
    isRecord(vision) &&
    vision.agent_id === agentId &&
    isRecord(vision.path_delta)
  ) {
    anchor.path_delta = cloneJsonValue(vision.path_delta);
  }
  return anchor;
}

export function agentDeliveryHistory(options: {
  runs: readonly JsonObject[];
  agentId: string;
  scanLimit: number;
}): {anchor: JsonObject | null; progress: string[]} {
  let anchor: JsonObject | null = null;
  const seen = new Map<string, string>();
  const lane = laneWork(options.runs, options.agentId, true);
  for (let index = 0; index < lane.length; index += 1) {
    const run = lane[index]!;
    if (index === 0 && options.scanLimit > 0) {
      anchor = deliveryAnchor(run, options.agentId);
    }
    if (
      run.classification === QUOTA_MONITOR_POLL_CLASSIFICATION ||
      isRecord(run.monitor_event)
    ) {
      continue;
    }
    const turn = Object.hasOwn(run, "progress_turn_instance_id")
      ? typeof run.progress_turn_instance_id === "string" &&
        run.progress_turn_instance_id.length > 0
        ? run.progress_turn_instance_id
        : null
      : typeof run.turn_instance_id === "string" &&
          run.turn_instance_id.length > 0
        ? run.turn_instance_id
        : null;
    const todo = normalizeTodoId(run.todo_id);
    const rawOutcome =
      run.delivery_outcome === null || run.delivery_outcome === undefined
        ? "None"
        : String(run.delivery_outcome);
    if (!turn || !todo || !isProgressDeliveryOutcome(rawOutcome)) {
      break;
    }
    const prior = seen.get(turn);
    if (prior !== undefined) {
      if (prior !== todo) {
        return {anchor, progress: []};
      }
    } else {
      seen.set(turn, todo);
    }
    if (seen.size >= options.scanLimit) {
      break;
    }
  }
  return {anchor, progress: Array.from(seen.values())};
}

export function recentExternalMonitorObservationUnchanged(options: {
  runs: readonly JsonObject[];
  agentId: string | null;
  scanLimit: number;
}): JsonObject | null {
  const work = laneWork(options.runs, options.agentId, false);
  const limit = Math.max(1, options.scanLimit);
  for (const run of work.slice(0, limit)) {
    if (run.classification !== QUOTA_MONITOR_POLL_CLASSIFICATION) {
      continue;
    }
    const event = run.monitor_event;
    if (
      run.material_change === true ||
      (isRecord(event) && event.material_change === true)
    ) {
      return null;
    }
    if (runIsUnchangedMonitorObservation(run)) {
      return {
        ...buildObservation(run),
        reason: "recent monitor observation was unchanged",
      };
    }
  }
  return null;
}

export function latestUnchangedMonitorObservation(options: {
  runs: readonly JsonObject[];
  agentId: string | null;
}): JsonObject | null {
  const work = laneWork(options.runs, options.agentId, false);
  const latest = work[0];
  if (latest === undefined || !runIsUnchangedMonitorObservation(latest)) {
    return null;
  }
  return {
    ...buildObservation(latest),
    reason: "latest work event was an unchanged monitor observation",
  };
}

function requireRunArray(value: unknown, label: string): JsonObject[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`);
  }
  const runs: JsonObject[] = [];
  for (let i = 0; i < value.length; i += 1) {
    const item = value[i];
    if (!isRecord(item)) {
      throw new EffectRuntimeRequestError(`${label}[${i}] must be an object`);
    }
    runs.push(item);
  }
  return runs;
}

function optionalNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value;
}

function requireInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isInteger(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an integer`);
  }
  return value;
}

export function evaluateQuotaRecentRunsPolicy(params: JsonObject): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== QUOTA_RECENT_RUNS_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `quota.recent_runs.project requires schema_version=${QUOTA_RECENT_RUNS_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  const runs = requireRunArray(params.runs, "runs");

  if (operation === "consecutive_unchanged_monitor_observations") {
    return {
      schema_version: QUOTA_RECENT_RUNS_RESULT_SCHEMA,
      observations: consecutiveUnchangedMonitorObservations({
        runs,
        agentId: optionalNullableString(params.agent_id, "agent_id"),
        scanLimit: requireInt(params.scan_limit, "scan_limit"),
      }),
    };
  }
  if (operation === "build_monitor_debt_arbitration") {
    return {
      schema_version: QUOTA_RECENT_RUNS_RESULT_SCHEMA,
      arbitration: buildMonitorDebtArbitration({
        runs,
        agentId: optionalNullableString(params.agent_id, "agent_id"),
        threshold: requireInt(params.threshold, "threshold"),
      }),
    };
  }
  if (operation === "agent_delivery_history") {
    if (typeof params.agent_id !== "string") {
      throw new EffectRuntimeRequestError("agent_id must be a string");
    }
    const {anchor, progress} = agentDeliveryHistory({
      runs,
      agentId: params.agent_id,
      scanLimit: requireInt(params.scan_limit, "scan_limit"),
    });
    return {
      schema_version: QUOTA_RECENT_RUNS_RESULT_SCHEMA,
      anchor,
      progress,
    };
  }
  if (operation === "recent_external_monitor_observation_unchanged") {
    return {
      schema_version: QUOTA_RECENT_RUNS_RESULT_SCHEMA,
      observation: recentExternalMonitorObservationUnchanged({
        runs,
        agentId: optionalNullableString(params.agent_id, "agent_id"),
        scanLimit: requireInt(params.scan_limit, "scan_limit"),
      }),
    };
  }
  if (operation === "latest_unchanged_monitor_observation") {
    return {
      schema_version: QUOTA_RECENT_RUNS_RESULT_SCHEMA,
      observation: latestUnchangedMonitorObservation({
        runs,
        agentId: optionalNullableString(params.agent_id, "agent_id"),
      }),
    };
  }
  throw new EffectRuntimeRequestError(
    `quota.recent_runs.project unsupported operation: ${String(operation)}`,
  );
}
