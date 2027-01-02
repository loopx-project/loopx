/** Single TypeScript owner for autonomous replan obligation composition and run-history ack/scoping. */
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {
  ensureReplanNoveltyPolicy,
  evaluateAutonomousReplanPolicy,
} from "./autonomous_replan_policy_rules.ts";

export const AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA =
  "work_item_autonomous_replan_obligation_request_v0";
export const AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA =
  "work_item_autonomous_replan_obligation_result_v0";

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function requireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string`);
  }
  return value;
}

function requireBool(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${label} must be a boolean`);
  }
  return value;
}

function requireInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isInteger(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an integer`);
  }
  return value;
}

function optionalString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value;
}

function requireStringList(value: unknown, label: string): string[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`);
  }
  return value.map((item, idx) => requireString(item, `${label}[${idx}]`));
}

function requireJsonArray(value: unknown, label: string): JsonValue[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`);
  }
  return value as JsonValue[];
}

function parsePythonInt(raw: string): number {
  const trimmed = stripPythonWhitespace(raw);
  if (!/^[+-]?[0-9](?:_?[0-9])*$/.test(trimmed)) {
    throw new EffectRuntimeRequestError(
      `invalid literal for int() with base 10: ${JSON.stringify(raw)}`,
    );
  }
  const normalized = trimmed.replaceAll("_", "");
  const parsed = Number.parseInt(normalized, 10);
  if (!Number.isSafeInteger(parsed)) {
    throw new EffectRuntimeRequestError(`integer threshold out of range: ${raw}`);
  }
  return parsed;
}

function resolveDeadMonitorStallThreshold(
  rawThreshold: unknown,
  fallback: number,
): number {
  if (typeof rawThreshold === "boolean") {
    return rawThreshold ? 1 : fallback;
  }
  if (typeof rawThreshold === "number") {
    return rawThreshold !== 0 && Number.isFinite(rawThreshold)
      ? Math.trunc(rawThreshold)
      : fallback;
  }
  if (typeof rawThreshold === "string") {
    return rawThreshold.length > 0 ? parsePythonInt(rawThreshold) : fallback;
  }
  return fallback;
}

function composeObligationPayload(options: {
  schemaVersion: string;
  stallThreshold: number;
  triggerCount: number;
  triggers: JsonValue[];
  guidanceActions: string[];
  todoActions: JsonValue[];
  stopCondition: string;
  recommendedAction: string;
  agentId: string | null;
  includeAgentId: boolean;
  rearmedAfterObligationId: string | null;
  extraFields: JsonObject | null;
}): JsonObject {
  const payload: JsonObject = {
    schema_version: options.schemaVersion,
    required: true,
    stall_threshold: options.stallThreshold,
    trigger_count: options.triggerCount,
    triggers: [...options.triggers],
    guidance_actions: [...options.guidanceActions],
    todo_actions: [...options.todoActions],
    stop_condition: options.stopCondition,
    recommended_action: options.recommendedAction,
  };
  if (options.includeAgentId || options.agentId !== null) {
    payload.agent_id = options.agentId;
  }
  if (options.extraFields && Object.keys(options.extraFields).length > 0) {
    for (const [key, value] of Object.entries(options.extraFields)) {
      payload[key] = value;
    }
  }
  if (options.rearmedAfterObligationId !== null) {
    payload.rearmed_after_obligation_id = options.rearmedAfterObligationId;
  }
  return ensureReplanNoveltyPolicy(payload);
}

function handleBuildPayload(params: JsonObject): JsonObject {
  const schemaVersion = requireString(params.schema_version_value, "schema_version_value");
  const stallThreshold = requireInt(params.stall_threshold, "stall_threshold");
  const triggerCount = requireInt(params.trigger_count, "trigger_count");
  const triggers = requireJsonArray(params.triggers, "triggers");
  const guidanceActions = requireStringList(params.guidance_actions, "guidance_actions");
  const todoActions = requireJsonArray(params.todo_actions, "todo_actions");
  const stopCondition = requireString(params.stop_condition, "stop_condition");
  const recommendedAction = requireString(params.recommended_action, "recommended_action");
  const agentId = optionalString(params.agent_id, "agent_id");
  const includeAgentId = requireBool(params.include_agent_id, "include_agent_id");
  const rearmedAfterObligationId = optionalString(
    params.rearmed_after_obligation_id,
    "rearmed_after_obligation_id",
  );
  let extraFields: JsonObject | null = null;
  if (params.extra_fields !== null && params.extra_fields !== undefined) {
    if (!isRecord(params.extra_fields)) {
      throw new EffectRuntimeRequestError("extra_fields must be an object or null");
    }
    extraFields = params.extra_fields;
  }

  return {
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
    obligation: composeObligationPayload({
      schemaVersion,
      stallThreshold,
      triggerCount,
      triggers,
      guidanceActions,
      todoActions,
      stopCondition,
      recommendedAction,
      agentId,
      includeAgentId,
      rearmedAfterObligationId,
      extraFields,
    }),
  };
}

function handleBuildObligation(params: JsonObject): JsonObject {
  const evidence = requireJsonArray(params.evidence, "evidence");
  const autonomousReplanSchemaVersion = requireString(
    params.autonomous_replan_schema_version,
    "autonomous_replan_schema_version",
  );
  const autonomousReplanStallThreshold = requireInt(
    params.autonomous_replan_stall_threshold,
    "autonomous_replan_stall_threshold",
  );
  const deadMonitorRepeatThreshold = requireInt(
    params.dead_monitor_repeat_threshold,
    "dead_monitor_repeat_threshold",
  );
  const deadMonitorRepeatSchemaVersion = requireString(
    params.dead_monitor_repeat_schema_version,
    "dead_monitor_repeat_schema_version",
  );
  const stopCondition = requireString(params.stop_condition, "stop_condition");
  const firstOpenText = optionalString(params.first_open_text, "first_open_text");
  const firstOpenPriority =
    params.first_open_priority !== undefined ? params.first_open_priority : null;
  const firstOpenClaimedBy = optionalString(
    params.first_open_claimed_by,
    "first_open_claimed_by",
  );

  const summary = evaluateAutonomousReplanPolicy({
    operation: "summarize_trigger_evidence",
    evidence,
  });
  const deadMonitor = isRecord(summary.dead_monitor) ? summary.dead_monitor : null;
  const blockedSuccessor = isRecord(summary.blocked_successor)
    ? summary.blocked_successor
    : null;
  const hasAgentAttribution = Boolean(summary.has_agent_attribution);

  const agentIds = new Set<string>();
  if (Array.isArray(summary.agent_ids)) {
    for (const rawAgent of summary.agent_ids) {
      const text = String(rawAgent ?? "");
      if (stripPythonWhitespace(text)) {
        agentIds.add(text);
      }
    }
  }
  let replanAgentId: string | null =
    agentIds.size === 1 ? (agentIds.values().next().value ?? null) : null;
  if (replanAgentId === null && !hasAgentAttribution && firstOpenClaimedBy !== null) {
    const trimmed = stripPythonWhitespace(firstOpenClaimedBy);
    replanAgentId = trimmed || null;
  }

  const guidanceActions = deadMonitor
    ? ["set_watch_expiry", "write_blocker", "supersede_monitor", "create_successor"]
    : blockedSuccessor
      ? [
          "discover_safe_successor",
          "create_successor",
          "write_blocker",
          "record_coverage_terminal",
        ]
      : ["keep", "split", "add", "retire", "ask_decision"];

  const stallThreshold = deadMonitor
    ? resolveDeadMonitorStallThreshold(
        deadMonitor.threshold,
        deadMonitorRepeatThreshold,
      )
    : autonomousReplanStallThreshold;

  const todoActionsResult = evaluateAutonomousReplanPolicy({
    operation: "todo_actions_for_summary",
    summary,
    first_open_text: firstOpenText,
    first_open_priority: firstOpenPriority,
  });
  const todoActions = Array.isArray(todoActionsResult.todo_actions)
    ? todoActionsResult.todo_actions
    : [];

  const recommendedActionResult = evaluateAutonomousReplanPolicy({
    operation: "recommended_action_for_summary",
    summary,
  });
  const recommendedAction =
    typeof recommendedActionResult.recommended_action === "string"
      ? recommendedActionResult.recommended_action
      : "";

  const extraFieldsResult = evaluateAutonomousReplanPolicy({
    operation: "extra_fields_for_summary",
    summary,
  });
  const extraFields = isRecord(extraFieldsResult.extra_fields)
    ? extraFieldsResult.extra_fields
    : null;

  const obligation = composeObligationPayload({
    schemaVersion: autonomousReplanSchemaVersion,
    stallThreshold,
    triggerCount: evidence.length,
    triggers: evidence,
    guidanceActions,
    todoActions,
    stopCondition,
    recommendedAction,
    agentId: replanAgentId,
    includeAgentId: false,
    rearmedAfterObligationId: null,
    extraFields,
  });

  if (deadMonitor) {
    obligation.dead_monitor_detector = {
      schema_version: deadMonitorRepeatSchemaVersion,
      monitor_target_id: deadMonitor.monitor_target_id ?? null,
      run_count: deadMonitor.run_count ?? null,
      threshold: deadMonitor.threshold ?? null,
      required_resolution: [
        "watch_lane_expiry",
        "blocker",
        "todo_supersede",
        "successor_runnable_todo",
      ],
    };
  }

  return {
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
    obligation,
  };
}

function handleMonitorWaitAcknowledged(params: JsonObject): JsonObject {
  const rows = requireJsonArray(params.rows, "rows");
  const neutralClassifications = new Set(
    requireStringList(params.neutral_classifications, "neutral_classifications"),
  );

  for (let idx = 0; idx < rows.length; idx += 1) {
    const row = rows[idx];
    if (!isRecord(row)) {
      throw new EffectRuntimeRequestError(`rows[${idx}] must be an object`);
    }
    const ackRecorded = requireBool(row.ack_recorded, `rows[${idx}].ack_recorded`);
    if (ackRecorded) {
      return {
        schema_version: AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
        acknowledged: true,
      };
    }
    const classification = stripPythonWhitespace(
      requireString(row.classification, `rows[${idx}].classification`),
    );
    if (!classification || neutralClassifications.has(classification)) {
      continue;
    }
    if (classification === "quota_monitor_poll") {
      continue;
    }
    return {
      schema_version: AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
      acknowledged: false,
    };
  }

  return {
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
    acknowledged: false,
  };
}

function handleSelectExternalReviewIndices(params: JsonObject): JsonObject {
  const rows = requireJsonArray(params.rows, "rows");
  const neutralClassifications = new Set(
    requireStringList(params.neutral_classifications, "neutral_classifications"),
  );
  const rawAgentId = optionalString(params.agent_id, "agent_id");
  let accountableAgentId = rawAgentId ? stripPythonWhitespace(rawAgentId) : "";

  const parsedRows: Array<{index: number; classification: string; owner: string | null}> =
    [];
  for (let idx = 0; idx < rows.length; idx += 1) {
    const row = rows[idx];
    if (!isRecord(row)) {
      throw new EffectRuntimeRequestError(`rows[${idx}] must be an object`);
    }
    parsedRows.push({
      index: requireInt(row.index, `rows[${idx}].index`),
      classification: stripPythonWhitespace(
        requireString(row.classification, `rows[${idx}].classification`),
      ),
      owner: optionalString(row.owner, `rows[${idx}].owner`),
    });
  }

  if (!accountableAgentId) {
    for (const row of parsedRows) {
      if (neutralClassifications.has(row.classification)) {
        continue;
      }
      if (row.owner) {
        accountableAgentId = row.owner;
        break;
      }
    }
  }

  const indices: number[] = [];
  for (const row of parsedRows) {
    if (
      !accountableAgentId ||
      row.owner === null ||
      row.owner === accountableAgentId
    ) {
      indices.push(row.index);
    }
  }

  return {
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
    indices,
  };
}

export function evaluateAutonomousReplanObligationPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `work_item.autonomous_replan_obligation.evaluate requires schema_version=${AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "build_obligation") {
    return handleBuildObligation(params);
  }
  if (operation === "build_payload") {
    return handleBuildPayload(params);
  }
  if (operation === "monitor_wait_acknowledged") {
    return handleMonitorWaitAcknowledged(params);
  }
  if (operation === "select_external_review_indices") {
    return handleSelectExternalReviewIndices(params);
  }
  throw new EffectRuntimeRequestError(
    `unsupported work_item.autonomous_replan_obligation.evaluate operation: ${String(operation)}`,
  );
}
