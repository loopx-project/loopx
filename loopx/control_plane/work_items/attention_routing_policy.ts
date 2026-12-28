/** Single TypeScript owner for Goal attention routing decision policy. */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const ATTENTION_ROUTING_REQUEST_SCHEMA =
  "work_item_attention_routing_request_v0";
export const ATTENTION_ROUTING_RESULT_SCHEMA =
  "work_item_attention_routing_result_v0";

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

function requireStringSet(value: unknown, label: string): Set<string> {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be a string array`);
  }
  const set = new Set<string>();
  for (const item of value) {
    if (typeof item !== "string") {
      throw new EffectRuntimeRequestError(`${label} items must be strings`);
    }
    set.add(item);
  }
  return set;
}

export interface AttentionRoutingInput {
  goal_id: string;
  goal_status: string;
  adapter_status: string;
  adapter_kind: string;
  has_current_run: boolean;
  has_history: boolean;
  json_exists: boolean;
  markdown_exists: boolean;
  classification: string;
  recommended_action: string;
  registry_waiting_on: string;
  registry_attention_status: string;
  registry_recommended_action: string;
  has_registry_operator_question: boolean;
  normalized_operator_question: string | null;
  has_registry_next_handoff_condition: boolean;
  registry_next_handoff_condition: string;
  planned_operator_question: string | null;
  planned_controller_opt_in_recommended_action: string;
  has_external_evidence_watch_signal: boolean;
  connected_adapter_statuses: Set<string>;
  connected_delivery_adapter_statuses: Set<string>;
  registry_waiting_on_overrides: Set<string>;
  blocking_classifications: Set<string>;
  user_or_controller_classifications: Set<string>;
  codex_ready_classifications: Set<string>;
}

export function routeGoalAttention(
  input: AttentionRoutingInput,
): JsonObject | null {
  if (!input.has_current_run) {
    if (
      input.connected_adapter_statuses.has(input.adapter_status) ||
      input.connected_delivery_adapter_statuses.has(input.adapter_status)
    ) {
      return {
        status: input.has_history ? "unknown" : "connected_without_run",
        waiting_on: "codex",
        severity: "action",
        recommended_action: input.has_history
          ? "inspect the active goal state; existing history has no goal-level status run"
          : "run the first read-only adapter tick and save a compact run record",
        source: "run_history",
        include_attention_fields: false,
        extra_fields: {},
      };
    }
    if (
      input.adapter_status === "planned" &&
      input.adapter_kind.endsWith("_read_only_map_v0")
    ) {
      return {
        status: input.goal_status || "planned",
        waiting_on: "user_or_controller",
        severity: "action",
        recommended_action: input.planned_controller_opt_in_recommended_action,
        source: "registry",
        include_attention_fields: false,
        extra_fields: {
          operator_question: input.planned_operator_question,
          agent_command: `loopx read-only-map --goal-id ${input.goal_id} --dry-run`,
        },
      };
    }
    return {
      status: input.goal_status || "no_run",
      waiting_on: "controller",
      severity: "action",
      recommended_action:
        "connect an adapter or run a read-only map before expecting runtime status",
      source: "registry",
      include_attention_fields: false,
      extra_fields: {},
    };
  }

  if (!input.json_exists || !input.markdown_exists) {
    return {
      status: "run_artifact_missing",
      waiting_on: "codex",
      severity: "high",
      recommended_action:
        "repair or regenerate the latest run artifacts before trusting status",
      source: "run_history",
      include_attention_fields: true,
      extra_fields: {},
    };
  }

  const classification = input.classification || "unknown";
  const action =
    input.recommended_action ||
    "inspect the latest run and choose one next action";

  if (input.registry_waiting_on_overrides.has(input.registry_waiting_on)) {
    const extraFields: JsonObject = {};
    if (input.has_registry_operator_question) {
      extraFields.operator_question = input.normalized_operator_question;
    }
    if (input.has_registry_next_handoff_condition) {
      extraFields.next_handoff_condition = input.registry_next_handoff_condition;
    }
    return {
      status: input.registry_attention_status || classification,
      waiting_on: input.registry_waiting_on,
      severity:
        input.registry_waiting_on === "external_evidence" ? "watch" : "action",
      recommended_action: input.registry_recommended_action || action,
      source: "registry",
      include_attention_fields: true,
      extra_fields: extraFields,
    };
  }

  if (input.blocking_classifications.has(classification)) {
    return {
      status: classification,
      waiting_on: "user_or_controller",
      severity: "high",
      recommended_action: action,
      source: "latest_run",
      include_attention_fields: true,
      extra_fields: {},
    };
  }
  if (input.user_or_controller_classifications.has(classification)) {
    return {
      status: classification,
      waiting_on: "user_or_controller",
      severity: "action",
      recommended_action: action,
      source: "latest_run",
      include_attention_fields: true,
      extra_fields: {},
    };
  }
  if (input.codex_ready_classifications.has(classification)) {
    return {
      status: classification,
      waiting_on: "codex",
      severity: "action",
      recommended_action: action,
      source: "latest_run",
      include_attention_fields: true,
      extra_fields: {},
    };
  }
  if (input.connected_delivery_adapter_statuses.has(input.adapter_status)) {
    return {
      status: classification,
      waiting_on: "codex",
      severity: "action",
      recommended_action: action,
      source: "latest_run",
      include_attention_fields: true,
      extra_fields: {},
    };
  }
  if (input.has_external_evidence_watch_signal) {
    return {
      status: classification,
      waiting_on: "external_evidence",
      severity: "watch",
      recommended_action: action,
      source: "latest_run",
      include_attention_fields: true,
      extra_fields: {},
    };
  }
  if (input.connected_adapter_statuses.has(input.adapter_status)) {
    return {
      status: classification,
      waiting_on: "codex",
      severity: "action",
      recommended_action: action,
      source: "latest_run",
      include_attention_fields: true,
      extra_fields: {},
    };
  }
  return null;
}

export function evaluateAttentionRoutingPolicy(params: JsonObject): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== ATTENTION_ROUTING_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `work_item.attention_routing.evaluate requires schema_version=${ATTENTION_ROUTING_REQUEST_SCHEMA}`,
    );
  }
  const normalizedQuestion =
    params.normalized_operator_question === null ||
    params.normalized_operator_question === undefined
      ? null
      : requireString(
          params.normalized_operator_question,
          "normalized_operator_question",
        );
  const plannedQuestion =
    params.planned_operator_question === null ||
    params.planned_operator_question === undefined
      ? null
      : requireString(
          params.planned_operator_question,
          "planned_operator_question",
        );

  const route = routeGoalAttention({
    goal_id: requireString(params.goal_id, "goal_id"),
    goal_status: requireString(params.goal_status, "goal_status"),
    adapter_status: requireString(params.adapter_status, "adapter_status"),
    adapter_kind: requireString(params.adapter_kind, "adapter_kind"),
    has_current_run: requireBool(params.has_current_run, "has_current_run"),
    has_history: requireBool(params.has_history, "has_history"),
    json_exists: requireBool(params.json_exists, "json_exists"),
    markdown_exists: requireBool(params.markdown_exists, "markdown_exists"),
    classification: requireString(params.classification, "classification"),
    recommended_action: requireString(
      params.recommended_action,
      "recommended_action",
    ),
    registry_waiting_on: requireString(
      params.registry_waiting_on,
      "registry_waiting_on",
    ),
    registry_attention_status: requireString(
      params.registry_attention_status,
      "registry_attention_status",
    ),
    registry_recommended_action: requireString(
      params.registry_recommended_action,
      "registry_recommended_action",
    ),
    has_registry_operator_question: requireBool(
      params.has_registry_operator_question,
      "has_registry_operator_question",
    ),
    normalized_operator_question: normalizedQuestion,
    has_registry_next_handoff_condition: requireBool(
      params.has_registry_next_handoff_condition,
      "has_registry_next_handoff_condition",
    ),
    registry_next_handoff_condition: requireString(
      params.registry_next_handoff_condition,
      "registry_next_handoff_condition",
    ),
    planned_operator_question: plannedQuestion,
    planned_controller_opt_in_recommended_action: requireString(
      params.planned_controller_opt_in_recommended_action,
      "planned_controller_opt_in_recommended_action",
    ),
    has_external_evidence_watch_signal: requireBool(
      params.has_external_evidence_watch_signal,
      "has_external_evidence_watch_signal",
    ),
    connected_adapter_statuses: requireStringSet(
      params.connected_adapter_statuses,
      "connected_adapter_statuses",
    ),
    connected_delivery_adapter_statuses: requireStringSet(
      params.connected_delivery_adapter_statuses,
      "connected_delivery_adapter_statuses",
    ),
    registry_waiting_on_overrides: requireStringSet(
      params.registry_waiting_on_overrides,
      "registry_waiting_on_overrides",
    ),
    blocking_classifications: requireStringSet(
      params.blocking_classifications,
      "blocking_classifications",
    ),
    user_or_controller_classifications: requireStringSet(
      params.user_or_controller_classifications,
      "user_or_controller_classifications",
    ),
    codex_ready_classifications: requireStringSet(
      params.codex_ready_classifications,
      "codex_ready_classifications",
    ),
  });
  return {
    schema_version: ATTENTION_ROUTING_RESULT_SCHEMA,
    route,
  };
}
