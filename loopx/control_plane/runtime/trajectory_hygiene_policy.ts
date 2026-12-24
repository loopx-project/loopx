/** Single TypeScript owner for compact-history trajectory hygiene classification and metrics. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactPythonWhitespace, stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import {MATERIAL_DELIVERY_OUTCOMES} from "../work_items/delivery_outcome.ts";

export const TRAJECTORY_HYGIENE_REQUEST_SCHEMA = "runtime_trajectory_hygiene_request_v0";
export const TRAJECTORY_HYGIENE_RESULT_SCHEMA = "runtime_trajectory_hygiene_result_v0";
export const TRAJECTORY_HYGIENE_SCHEMA_VERSION = "trajectory_hygiene_summary_v0";

const MATERIAL_OUTCOME_SET: ReadonlySet<string> = new Set(MATERIAL_DELIVERY_OUTCOMES);

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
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

function isTruthyFlag(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  const normalized = stripPythonWhitespace(pyScalarStr(value)).toLowerCase();
  return normalized === "1" || normalized === "true" || normalized === "yes";
}

function ratio4(numerator: number, denominator: number): number {
  if (denominator <= 0) return 0;
  const scaled = (numerator / denominator) * 10000;
  const floored = Math.floor(scaled);
  const frac = scaled - floored;
  let rounded: number;
  if (Math.abs(frac - 0.5) < 1e-12) {
    rounded = floored % 2 === 0 ? floored : floored + 1;
  } else {
    rounded = Math.round(scaled);
  }
  return rounded / 10000;
}

function sortJsonKeys(value: JsonValue): JsonValue {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(sortJsonKeys);
  const obj = value as JsonObject;
  const sorted: JsonObject = {};
  const keys = Object.keys(obj).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  for (const key of keys) {
    const entry = obj[key];
    if (entry !== undefined) sorted[key] = sortJsonKeys(entry);
  }
  return sorted;
}

function compactChars(run: JsonObject): number {
  const serialized = JSON.stringify(sortJsonKeys(run));
  return Array.from(serialized).length;
}

export function compactHistoryEventChannel(run: JsonObject): string {
  if (isRecord(run.human_reward) || isRecord(run.operator_gate)) {
    return "human_decision";
  }
  const classification = pyTruthy(run.classification)
    ? stripPythonWhitespace(pyScalarStr(run.classification)).toLowerCase()
    : "";
  if (classification === "state_refreshed" || classification.startsWith("quota_")) {
    return "controller";
  }
  const deliveryOutcome = pyTruthy(run.delivery_outcome)
    ? stripPythonWhitespace(pyScalarStr(run.delivery_outcome))
    : "";
  if (MATERIAL_OUTCOME_SET.has(deliveryOutcome)) {
    return "outcome";
  }
  return "task_event";
}

function isMaterialTransition(run: JsonObject, channel: string): boolean {
  if (isTruthyFlag(run.material_change)) return true;
  if (channel === "human_decision") return true;
  const deliveryOutcome = pyTruthy(run.delivery_outcome)
    ? stripPythonWhitespace(pyScalarStr(run.delivery_outcome))
    : "";
  return MATERIAL_OUTCOME_SET.has(deliveryOutcome);
}

export function buildTrajectoryHygieneSummary(history: JsonObject): JsonObject {
  const rawRuns = Array.isArray(history.runs) ? history.runs : [];
  const runs = rawRuns.filter(isRecord);
  const channelCounts = new Map<string, number>();
  const classificationCounts = new Map<string, number>();
  let controllerChars = 0;
  let totalChars = 0;
  let nonMaterialCount = 0;
  let learningCandidateCount = 0;
  let learningActionCount = 0;
  let learningOutcomeCount = 0;
  let decisionAnchorCount = 0;
  const actionCounts = new Map<string, number>();

  for (const run of runs) {
    const channel = compactHistoryEventChannel(run);
    channelCounts.set(channel, (channelCounts.get(channel) ?? 0) + 1);
    const rawClassification = pyTruthy(run.classification) ? pyScalarStr(run.classification) : "unknown";
    const classification = stripPythonWhitespace(rawClassification) || "unknown";
    classificationCounts.set(classification, (classificationCounts.get(classification) ?? 0) + 1);

    const charCount = compactChars(run);
    totalChars += charCount;
    if (channel === "controller") {
      controllerChars += charCount;
    }
    if (!isMaterialTransition(run, channel)) {
      nonMaterialCount += 1;
    }
    if (channel === "controller") {
      continue;
    }

    learningCandidateCount += 1;
    const action = pyTruthy(run.recommended_action)
      ? compactPythonWhitespace(pyScalarStr(run.recommended_action))
      : "";
    const outcome = pyTruthy(run.delivery_outcome)
      ? stripPythonWhitespace(pyScalarStr(run.delivery_outcome))
      : "";
    if (action) {
      learningActionCount += 1;
      actionCounts.set(action, (actionCounts.get(action) ?? 0) + 1);
    }
    if (outcome) {
      learningOutcomeCount += 1;
    }
    if (action && outcome) {
      decisionAnchorCount += 1;
    }
  }

  let duplicateActionCount = 0;
  for (const count of actionCounts.values()) {
    if (count > 1) duplicateActionCount += count - 1;
  }
  const totalCount = runs.length;
  const controllerCount = channelCounts.get("controller") ?? 0;

  const sortedChannelCounts: JsonObject = {};
  for (const key of Array.from(channelCounts.keys()).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))) {
    sortedChannelCounts[key] = channelCounts.get(key)!;
  }
  const sortedClassificationCounts: JsonObject = {};
  for (const [key, count] of Array.from(classificationCounts.entries()).sort((a, b) => b[1] - a[1])) {
    sortedClassificationCounts[key] = count;
  }

  return {
    ok: true,
    schema_version: TRAJECTORY_HYGIENE_SCHEMA_VERSION,
    goal_filter: history.goal_filter ?? null,
    sample: {
      compact_history_row_count: totalCount,
      goal_count: history.goal_count ?? null,
      source: "public_safe_compact_run_index",
    },
    channel_counts: sortedChannelCounts,
    classification_counts: sortedClassificationCounts,
    metrics: {
      controller_event_ratio: ratio4(controllerCount, totalCount),
      compact_controller_char_ratio: ratio4(controllerChars, totalChars),
      non_material_event_ratio: ratio4(nonMaterialCount, totalCount),
      learning_candidate_count: learningCandidateCount,
      learning_action_coverage: ratio4(learningActionCount, learningCandidateCount),
      learning_outcome_coverage: ratio4(learningOutcomeCount, learningCandidateCount),
      decision_anchor_coverage: ratio4(decisionAnchorCount, learningCandidateCount),
      duplicate_learning_action_ratio: ratio4(duplicateActionCount, learningActionCount),
    },
    training_boundary: {
      raw_session_read: false,
      raw_trajectory_read: false,
      run_artifact_read: false,
      compact_index_only: true,
      seed_model_training_eligible: false,
      reason:
        "compact history is an audit baseline, not a learning trajectory; " +
        "export model-visible task turns separately and link controller events by stable ids",
    },
  };
}

export function evaluateTrajectoryHygienePolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== TRAJECTORY_HYGIENE_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `runtime.trajectory_hygiene.project requires schema_version=${TRAJECTORY_HYGIENE_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (typeof operation !== "string") {
    throw new EffectRuntimeRequestError("runtime.trajectory_hygiene.project requires string operation");
  }
  let result: JsonValue;
  switch (operation) {
    case "classify_channel":
      if (!isRecord(params.run)) {
        throw new EffectRuntimeRequestError("classify_channel requires run object");
      }
      result = compactHistoryEventChannel(params.run);
      break;
    case "build_summary":
      if (!isRecord(params.history)) {
        throw new EffectRuntimeRequestError("build_summary requires history object");
      }
      result = buildTrajectoryHygieneSummary(params.history);
      break;
    default:
      throw new EffectRuntimeRequestError(
        `unsupported runtime.trajectory_hygiene.project operation: ${operation}`,
      );
  }
  return {
    schema_version: TRAJECTORY_HYGIENE_RESULT_SCHEMA,
    result,
  };
}
