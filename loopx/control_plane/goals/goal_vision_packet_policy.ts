/** Single TypeScript owner for Goal vision packet read-path compaction. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";

export const GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA = "goal_vision_packet_compact_request_v0";
export const GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA = "goal_vision_packet_compact_result_v0";
export const GOAL_VISION_PACKET_PATH_DELTA_SCHEMA_VERSION = "goal_path_delta_v0";

const VISION_PATCH_FIELD_LIMITS: ReadonlyArray<readonly [string, number]> = [
  ["vision_summary", 420],
  ["role_scope", 280],
  ["acceptance_summary", 420],
  ["advancement_policy", 32],
  ["replan_trigger_summary", 240],
  ["dreaming_policy", 240],
  ["last_patch_summary", 240],
];

const PATH_DELTA_SCALAR_LIMITS: ReadonlyArray<readonly [string, number]> = [
  ["prior_assumption", 320],
  ["observed_reality", 320],
  ["reentry_condition", 180],
];

const PATH_DELTA_LIST_LIMITS: ReadonlyArray<readonly [string, number, number]> = [
  ["retained", 3, 120],
  ["changed", 3, 120],
  ["stopped", 3, 120],
  ["unresolved_questions", 2, 140],
  ["evidence_refs", 4, 140],
];

const VISION_BUDGET_FIELDS = [
  "schema_version",
  "status",
  "field_usage",
  "total_limit",
  "total_usage",
] as const;

const VALIDATION_FIELDS = [
  "budget_checked",
  "budget_status",
  "write_correctness_checked",
] as const;

const FALLBACK_DECLARATION_ENTRY_LIMIT = 4;
const FALLBACK_DECLARATION_ID_LIMIT = 120;
const FALLBACK_DECLARATION_FIELDS = ["target_todo_id", "successor_todo_id"] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** A successfully authored Vision carries its own usage. The source writer's
 * field limits are instructions for authoring, not evidence of a route change.
 * Keep all diagnostics on rejected or unknown budgets. */
export function visionDecisionBasis(value: unknown): unknown {
  if (!isRecord(value) || !isRecord(value.vision_budget)) return value;
  const budget = value.vision_budget;
  if (budget.schema_version !== "goal_vision_budget_v0" || budget.status !== "ok") return value;
  const {field_limits: _limits, ...usage} = budget;
  return {...value, vision_budget: usage};
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (typeof value === "string") return value.length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pyScalarStr(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (value === null || value === undefined) return "";
  return String(value);
}

function sliceCodePoints(text: string, limit: number): string {
  if (text.length <= limit) return text;
  const points = Array.from(text);
  return points.length <= limit ? text : points.slice(0, limit).join("");
}

function compactPublicText(value: unknown, limit: number): string | null {
  if (!pyTruthy(value)) return null;
  const text = compactPythonWhitespace(pyScalarStr(value));
  if (!text) return null;
  return sliceCodePoints(text, limit);
}

function isValidPathDeltaOutcome(outcome: string | null): outcome is string {
  switch (outcome) {
    case "continue":
    case "replan":
    case "wait":
    case "no_change":
    case "ask_human":
    case "stop":
      return true;
    default:
      return false;
  }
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

export function compactGoalPathDelta(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const schemaVersion =
    compactPublicText(value.schema_version, 80) ?? GOAL_VISION_PACKET_PATH_DELTA_SCHEMA_VERSION;
  const compact: JsonObject = {schema_version: schemaVersion};
  const outcome = compactPublicText(value.outcome, 32);
  if (isValidPathDeltaOutcome(outcome)) {
    compact.outcome = outcome;
  }
  for (const [field, limit] of PATH_DELTA_SCALAR_LIMITS) {
    const text = compactPublicText(value[field], limit);
    if (text !== null) compact[field] = text;
  }
  for (const [field, maxItems, itemLimit] of PATH_DELTA_LIST_LIMITS) {
    const rawItems = value[field];
    if (!Array.isArray(rawItems)) continue;
    const items: string[] = [];
    for (const item of rawItems.slice(0, maxItems)) {
      const text = compactPublicText(item, itemLimit);
      if (text !== null) items.push(text);
    }
    if (items.length > 0) compact[field] = items;
  }
  return Object.keys(compact).length > 1 ? compact : null;
}

export function compactFallbackDeclarations(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  const declarations: JsonObject[] = [];
  const seen = new Set<string>();
  for (const raw of value.slice(0, FALLBACK_DECLARATION_ENTRY_LIMIT)) {
    if (!isRecord(raw)) continue;
    const declarationId = compactPublicText(raw.declaration_id, FALLBACK_DECLARATION_ID_LIMIT);
    if (declarationId === null || seen.has(declarationId)) continue;
    seen.add(declarationId);
    const entry: JsonObject = {declaration_id: declarationId};
    for (const field of FALLBACK_DECLARATION_FIELDS) {
      const text = compactPublicText(raw[field], FALLBACK_DECLARATION_ID_LIMIT);
      if (text !== null) entry[field] = text;
    }
    declarations.push(entry);
  }
  return declarations;
}

export function compactGoalVisionPacket(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const compact: JsonObject = {};
  for (const field of ["schema_version", "goal_id", "agent_id", "state"] as const) {
    const text = compactPublicText(value[field], 120);
    if (text !== null) compact[field] = text;
  }

  const patch = isRecord(value.vision_patch) ? value.vision_patch : {};
  const compactPatch: JsonObject = {};
  for (const [field, limit] of VISION_PATCH_FIELD_LIMITS) {
    const text = compactPublicText(patch[field], limit);
    if (text !== null) compactPatch[field] = text;
  }
  if (Object.keys(compactPatch).length > 0) {
    compact.vision_patch = compactPatch;
  }

  const pathDelta = compactGoalPathDelta(value.path_delta);
  if (pathDelta !== null) {
    compact.path_delta = pathDelta;
  }

  const todoDelta: string[] = [];
  if (Array.isArray(value.todo_delta)) {
    for (const item of value.todo_delta.slice(0, 8)) {
      const text = compactPublicText(item, 80);
      if (text !== null) todoDelta.push(text);
    }
  }
  if (todoDelta.length > 0) {
    compact.todo_delta = todoDelta;
  }

  if (isRecord(value.stride_decision)) {
    compact.stride_decision = cloneJsonValue(value.stride_decision);
  }

  const declarations = compactFallbackDeclarations(value.fallback_declarations);
  if (declarations.length > 0) {
    compact.fallback_declarations = declarations;
  }

  const budget = isRecord(value.vision_budget) ? value.vision_budget : {};
  const compactBudget: JsonObject = {};
  for (const field of VISION_BUDGET_FIELDS) {
    if (Object.hasOwn(budget, field)) compactBudget[field] = budget[field];
  }
  if (Object.keys(compactBudget).length > 0) {
    compact.vision_budget = compactBudget;
  }

  const validation = isRecord(value.validation) ? value.validation : {};
  const compactValidation: JsonObject = {};
  for (const field of VALIDATION_FIELDS) {
    if (Object.hasOwn(validation, field)) compactValidation[field] = validation[field];
  }
  if (Object.keys(compactValidation).length > 0) {
    compact.validation = compactValidation;
  }

  return Object.keys(compact).length > 0 ? compact : null;
}

export function evaluateGoalVisionPacketCompact(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `goal.vision_packet.compact requires schema_version=${GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA}`,
    );
  }
  return {
    schema_version: GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA,
    packet: compactGoalVisionPacket(params.packet),
  };
}
