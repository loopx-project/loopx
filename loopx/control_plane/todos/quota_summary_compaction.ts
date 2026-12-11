/** Domain-neutral TypeScript policy owner for Quota and Agent-Lane Status
 * Todo summary payload compaction and Project-Asset reference projection.
 *
 * Keeps hot-path Todo summaries bounded without altering decision input. */

import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";

const monitorDueItemLimit = 1;
const quotaPayloadItemTextLimit = 180;
const quotaPayloadVisibilityLaneLimit = 2;
const quotaPayloadUserActionItemLimit = 3;
const quotaPayloadDiagnosticLaneLimit = 2;
const defaultCompletedTodoChainReplanThreshold = 5;

const quotaPayloadCompactionSchema = "quota_todo_summary_payload_compaction_v0";
const agentLaneStatusCompactionSchema = "agent_lane_status_todo_summary_compaction_v1";
const agentLaneStatusReferenceSchema = "agent_lane_status_todo_reference_v0";

const quotaPayloadItemFields: readonly string[] = [
  "goal_acceptance_guard",
  "schema_version",
  "index",
  "text",
  "title",
  "todo_id",
  "status",
  "priority",
  "task_class",
  "action_kind",
  "task_domain",
  "decision_scope",
  "required_decision_scopes",
  "task_repository",
  "continuation_policy",
  "required_capabilities",
  "missing_capabilities",
  "claimed_by",
  "bound_agent",
  "goal_bound",
  "blocks_agent",
  "excluded_agents",
  "global_gate",
  "unblocks_todo_id",
  "resume_when",
  "resume_monitor_generation",
  "resume_condition",
  "resume_ready",
  "blocked_retry",
  "blocking_monitor_todo_id",
  "no_followup",
  "successor_todo_ids",
  "completion_continuation",
  "completion_recovery",
  "replan_obligation_id",
  "target_key",
  "cadence",
  "next_due_at",
  "expires_at",
  "watch_only",
  "last_checked_at",
  "result_hash",
  "consecutive_no_change",
  "material_change",
  "material_change_generation",
  "material_change_scope",
  "material_change_scope_generations",
  "max_no_change_before_replan",
  "route_continuation_replan_required",
  "route_continuation_reason",
  "route_id",
  "route_key",
  "completed_at",
  "updated_at",
  "gate_state",
  "reason",
];

const agentLaneStatusTodoItemFields: readonly string[] = [
  "schema_version",
  "index",
  "todo_id",
  "text",
  "title",
  "status",
  "priority",
  "task_class",
  "action_kind",
  "task_domain",
  "claimed_by",
  "bound_agent",
  "blocks_agent",
  "global_gate",
  "unblocks_todo_id",
  "required_capabilities",
  "missing_capabilities",
  "resume_ready",
  "next_due_at",
];

const agentLaneStatusTodoLanes: Readonly<Record<string, readonly string[]>> = {
  agent: ["current_agent_blocker_items", "items"],
  user: ["current_agent_blocker_items", "gate_open_items", "items", "user_action_items"],
};

const agentLaneStatusTodoLaneLimits: Readonly<Record<string, number>> = {
  gate_open_items: 3,
  user_action_items: 3,
};

const agentLaneStatusDictFields = new Set<string>([
  "monitor_writeback",
  "work_counts",
  "deferred_work_counts",
]);

const agentLaneStatusRefFields: readonly string[] = [
  "schema_version",
  "source_section",
  "open",
  "done",
  "total",
  "deferred_count",
  "claimed_open_count",
  "unclaimed_open_count",
  "projection_view",
  "detail_pointer",
];

function buildQuotaPayloadLaneLimits(completedThreshold: number): Record<string, number> {
  return {
    monitor_due_items: monitorDueItemLimit,
    watch_only_monitor_due_items: monitorDueItemLimit,
    non_watch_only_monitor_due_items: monitorDueItemLimit,
    monitor_capability_blocked_due_items: quotaPayloadDiagnosticLaneLimit,
    monitor_schedule_gap_items: monitorDueItemLimit,
    first_open_items: 3,
    first_executable_items: 3,
    active_next_action_items: 3,
    active_next_action_executable_items: 3,
    monitor_open_items: quotaPayloadVisibilityLaneLimit,
    backlog_items: quotaPayloadVisibilityLaneLimit,
    executable_backlog_items: quotaPayloadVisibilityLaneLimit,
    unclaimed_priority_open_items: quotaPayloadVisibilityLaneLimit,
    claimed_open_items: quotaPayloadVisibilityLaneLimit,
    claimed_advancement_open_items: quotaPayloadVisibilityLaneLimit,
    claimed_monitor_open_items: quotaPayloadVisibilityLaneLimit,
    current_agent_claimed_open_items: quotaPayloadVisibilityLaneLimit,
    current_agent_claimed_advancement_items: quotaPayloadVisibilityLaneLimit,
    current_agent_claimed_monitor_items: quotaPayloadVisibilityLaneLimit,
    current_agent_blocker_items: quotaPayloadDiagnosticLaneLimit,
    recent_completed_advancement_items: completedThreshold,
    claimed_by_others_items: quotaPayloadDiagnosticLaneLimit,
    other_agent_scoped_items: quotaPayloadDiagnosticLaneLimit,
    other_agent_bound_user_action_items: quotaPayloadDiagnosticLaneLimit,
    user_action_items: quotaPayloadUserActionItemLimit,
    resume_blocked_items: quotaPayloadDiagnosticLaneLimit,
    handoff_gates: quotaPayloadDiagnosticLaneLimit,
    current_agent_handoff_gates: quotaPayloadDiagnosticLaneLimit,
    current_agent_cleared_without_successor_handoff_gates: quotaPayloadDiagnosticLaneLimit,
  };
}

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "" || value === 0) {
    return false;
  }
  if (typeof value === "number") {
    return !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function truncateQuotaPayloadText(value: unknown, limit: number): JsonValue {
  if (typeof value !== "string") {
    return value as JsonValue;
  }
  const trimmed = value.trim();
  const codePoints = Array.from(trimmed);
  if (codePoints.length <= limit) {
    return trimmed;
  }
  return `${codePoints.slice(0, Math.max(0, limit - 3)).join("").trimEnd()}...`;
}

function compactPayloadItemFields(item: unknown, fields: readonly string[]): JsonValue {
  if (!isJsonObject(item)) {
    return item as JsonValue;
  }
  const compact: JsonObject = {};
  for (const key of fields) {
    const value = item[key];
    if (value === null || value === undefined) {
      continue;
    }
    compact[key] =
      key === "text" || key === "title"
        ? truncateQuotaPayloadText(value, quotaPayloadItemTextLimit)
        : value;
  }
  return compact;
}

function compactQuotaPayloadItem(item: unknown): JsonValue {
  const compact = compactPayloadItemFields(item, quotaPayloadItemFields);
  if (
    isJsonObject(item) &&
    isJsonObject(compact) &&
    !Object.hasOwn(compact, "text") &&
    item.text !== null &&
    item.text !== undefined
  ) {
    compact.text = truncateQuotaPayloadText(item.text, quotaPayloadItemTextLimit);
  }
  return compact;
}

function compactQuotaPayloadItemList(items: unknown, limit: number): JsonValue[] {
  if (!Array.isArray(items)) {
    return [];
  }
  return items.slice(0, limit).map((item) => compactQuotaPayloadItem(item));
}

function compactNestedItemLists(value: unknown, itemsSuffixOnly: boolean): JsonValue {
  if (!isJsonObject(value)) {
    return value as JsonValue;
  }
  const out: JsonObject = {};
  for (const [key, child] of Object.entries(value)) {
    out[key] =
      Array.isArray(child) && (!itemsSuffixOnly || key.endsWith("items"))
        ? compactQuotaPayloadItemList(child, quotaPayloadDiagnosticLaneLimit)
        : child;
  }
  return out;
}

function compactLaneItems(
  key: string,
  value: readonly unknown[],
  limit: number,
  itemCompactor: (item: unknown) => JsonValue,
  compactedLanes: Record<string, JsonObject>,
): JsonValue[] {
  if (value.length > limit) {
    compactedLanes[key] = {shown: limit, total: value.length};
  }
  return value.slice(0, limit).map((item) => itemCompactor(item));
}

function compactQuotaTodoSummary(
  summary: JsonObject,
  frontierDeadline: unknown,
  completedThreshold: number,
): JsonObject {
  const laneLimits = buildQuotaPayloadLaneLimits(completedThreshold);
  const compact: JsonObject = {};
  const compactedLanes: Record<string, JsonObject> = {};

  for (const [key, value] of Object.entries(summary)) {
    if (
      key === "advancement_frontier_revision_index" ||
      key === "source_completeness" ||
      key === "closure_intent"
    ) {
      continue;
    }
    if (Array.isArray(value)) {
      const limit = Object.hasOwn(laneLimits, key)
        ? laneLimits[key]!
        : quotaPayloadVisibilityLaneLimit;
      compact[key] = compactLaneItems(
        key,
        value,
        limit,
        compactQuotaPayloadItem,
        compactedLanes,
      );
    } else if (key === "claim_scope") {
      compact[key] = compactNestedItemLists(value, false);
    } else if (isJsonObject(value)) {
      compact[key] = compactNestedItemLists(value, true);
    } else {
      compact[key] = value;
    }
  }

  if (isPythonTruthy(frontierDeadline)) {
    compact.frontier_deadline = frontierDeadline as JsonValue;
  }
  compact.payload_compaction = {
    schema_version: quotaPayloadCompactionSchema,
    item_text_limit: quotaPayloadItemTextLimit,
    visibility_lane_item_limit: quotaPayloadVisibilityLaneLimit,
    diagnostic_lane_item_limit: quotaPayloadDiagnosticLaneLimit,
    compacted_lanes: compactedLanes,
    full_detail_cold_path: "status, todo list, or active state",
  };
  return compact;
}

function compactAgentLaneStatusTodoSummary(summary: JsonObject, role: string): JsonObject {
  const retainedList = agentLaneStatusTodoLanes[role];
  if (!retainedList) {
    throw new EffectRuntimeRequestError(`unsupported agent-lane todo role: ${role}`);
  }
  const retainedSet = new Set(retainedList);
  const compact: JsonObject = {};
  const omittedLanes: string[] = [];
  const compactedLanes: Record<string, JsonObject> = {};

  for (const [key, value] of Object.entries(summary)) {
    if (key === "payload_compaction") {
      continue;
    }
    if (Array.isArray(value)) {
      if (!retainedSet.has(key)) {
        if (value.length > 0) {
          omittedLanes.push(key);
        }
        continue;
      }
      const limit = Object.hasOwn(agentLaneStatusTodoLaneLimits, key)
        ? agentLaneStatusTodoLaneLimits[key]!
        : 1;
      compact[key] = compactLaneItems(
        key,
        value,
        limit,
        (item) => compactPayloadItemFields(item, agentLaneStatusTodoItemFields),
        compactedLanes,
      );
      continue;
    }
    if (isJsonObject(value)) {
      if (agentLaneStatusDictFields.has(key)) {
        compact[key] = compactNestedItemLists(value, true);
      }
      continue;
    }
    compact[key] = value;
  }

  compact.payload_compaction = {
    schema_version: agentLaneStatusCompactionSchema,
    item_text_limit: quotaPayloadItemTextLimit,
    retained_lanes: [...retainedList],
    omitted_nonempty_lane_count: omittedLanes.length,
    compacted_lanes: compactedLanes,
    full_detail_cold_path: "status without --agent-id, todo list, or active state",
  };
  return compact;
}

function projectAssetTodoReference(summary: JsonObject, role: string): JsonObject {
  const reference: JsonObject = {};
  for (const key of agentLaneStatusRefFields) {
    const value = summary[key];
    if (value !== null && value !== undefined) {
      reference[key] = value;
    }
  }
  reference.payload_reference = {
    schema_version: agentLaneStatusReferenceSchema,
    canonical_path: `attention_queue.items[].${role}_todos`,
    full_detail_cold_path: "status without --agent-id, todo list, or active state",
  };
  return reference;
}

function compactAgentLaneStatusItems(params: JsonObject): JsonObject {
  const rows = Array.isArray(params.items) ? params.items : [];
  let compactedCount = 0;
  let referenceCount = 0;
  const results: JsonObject[] = [];

  for (const rawRow of rows) {
    if (!isJsonObject(rawRow)) {
      continue;
    }
    const entry: JsonObject = {index: rawRow.index as JsonValue};
    for (const [key, role] of [
      ["user_todos", "user"],
      ["agent_todos", "agent"],
    ] as const) {
      const summary = rawRow[key];
      if (isJsonObject(summary)) {
        entry[key] = compactAgentLaneStatusTodoSummary(summary, role);
        compactedCount += 1;
      }
      const assetKey = `project_asset_${key}`;
      const assetSummary = rawRow[assetKey];
      if (isJsonObject(assetSummary)) {
        entry[assetKey] = projectAssetTodoReference(assetSummary, role);
        referenceCount += 1;
      }
    }
    results.push(entry);
  }

  const response: JsonObject = {items: results};
  if (compactedCount > 0) {
    response.agent_lane_todo_summary_compaction = {
      schema_version: agentLaneStatusCompactionSchema,
      compacted_summary_count: compactedCount,
      project_asset_reference_count: referenceCount,
      reason:
        "status --agent-id keeps one compact todo summary per role and " +
        "replaces nested project-asset duplicates with references",
    };
  }
  return response;
}

export function evaluateQuotaSummaryCompaction(rawParams: unknown): JsonObject {
  const params = requireJsonObject(rawParams, "quota summary compaction params");
  const action = params.action;
  if (action === "compact_quota_todo_summary") {
    const summary = requireJsonObject(params.summary, "quota todo summary");
    const threshold =
      typeof params.completed_todo_chain_replan_threshold === "number" &&
      Number.isInteger(params.completed_todo_chain_replan_threshold) &&
      params.completed_todo_chain_replan_threshold >= 1
        ? params.completed_todo_chain_replan_threshold
        : defaultCompletedTodoChainReplanThreshold;
    return {
      compact: compactQuotaTodoSummary(summary, params.frontier_deadline, threshold),
    };
  }
  if (action === "compact_agent_lane_todo_summary") {
    const summary = requireJsonObject(params.summary, "agent-lane todo summary");
    const role = typeof params.role === "string" ? params.role : "";
    return {compact: compactAgentLaneStatusTodoSummary(summary, role)};
  }
  if (action === "compact_agent_lane_status_items") {
    return compactAgentLaneStatusItems(params);
  }
  throw new EffectRuntimeRequestError(
    `unsupported quota summary compaction action: ${String(action ?? "")}`,
  );
}
