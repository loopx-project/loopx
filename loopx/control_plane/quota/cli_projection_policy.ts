/** Domain-neutral TypeScript policy owner for Quota CLI payload compaction
 * (`quota monitor-poll` and `quota should-run` hot-path field compaction).
 *
 * Untouched top-level fields and numeric precision stay local to the caller;
 * this owner computes pure compaction patches over the bounded projection slice. */

import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";

const todoSummaryDetailCommand = "quota should-run --include-detail agent-todos";
const boundaryAuthorityCompactionSchema = "quota_cli_boundary_authority_compaction_v0";
const boundaryAuthorityDetailCommand = "quota should-run --include-detail goal-boundary";
const visionCompactionSchema = "quota_cli_vision_continuation_compaction_v0";
const visionDetailCommand = "quota should-run --include-detail vision";
const monitorPollDecisionCompactionSchema = "quota_cli_monitor_poll_decision_compaction_v0";
const monitorPollDecisionDetailCommand = "quota monitor-poll --include-detail decisions";

const retainedMonitorPollSelectedTodoFields: readonly string[] = [
  "schema_version",
  "source",
  "todo_id",
  "index",
  "role",
  "priority",
  "status",
  "task_class",
  "action_kind",
  "task_domain",
  "task_repository",
  "claimed_by",
  "unblocks_todo_id",
  "agent_id",
  "selected_by",
  "selection_binding",
];

const retainedMonitorPollInteractionFields: Readonly<Record<string, readonly string[]>> = {
  user_channel: ["action_required", "notify", "max_items", "actions", "non_blocking"],
  agent_channel: ["must_attempt", "delivery_allowed", "quiet_noop_allowed", "primary_action"],
  cli_channel: [
    "spend_allowed_now",
    "spend_after_validation",
    "spend_policy",
    "delivery_workspace_causality",
    "settlement_resume_ref",
  ],
};

const retainedMonitorPollResponsePlanFields: readonly string[] = [
  "schema_version",
  "kind",
  "decision",
  "action_sequence",
  "silent_wait_allowed",
];

const retainedMonitorPollFollowUpSummaryFields: readonly string[] = [
  "should_run",
  "effective_action",
  "state",
];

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

function deepEqual(left: unknown, right: unknown): boolean {
  if (left === right) {
    return true;
  }
  if (left === null || right === null || typeof left !== typeof right) {
    return false;
  }
  if (Array.isArray(left)) {
    if (!Array.isArray(right) || left.length !== right.length) {
      return false;
    }
    for (let i = 0; i < left.length; i += 1) {
      if (!deepEqual(left[i], right[i])) {
        return false;
      }
    }
    return true;
  }
  if (Array.isArray(right)) {
    return false;
  }
  if (typeof left === "object" && typeof right === "object") {
    const leftObj = left as Record<string, unknown>;
    const rightObj = right as Record<string, unknown>;
    const leftKeys = Object.keys(leftObj);
    const rightKeys = Object.keys(rightObj);
    if (leftKeys.length !== rightKeys.length) {
      return false;
    }
    for (const key of leftKeys) {
      if (!Object.hasOwn(rightObj, key) || !deepEqual(leftObj[key], rightObj[key])) {
        return false;
      }
    }
    return true;
  }
  return false;
}

function pickKeys(source: JsonObject, keys: readonly string[]): JsonObject {
  const out: JsonObject = {};
  for (const key of keys) {
    if (Object.hasOwn(source, key)) {
      out[key] = source[key]!;
    }
  }
  return out;
}

function compactQuotaDecision(decision: JsonObject): JsonObject {
  const quota = isJsonObject(decision.quota) ? decision.quota : {};
  return {
    should_run: isPythonTruthy(decision.should_run),
    normal_delivery_allowed: isPythonTruthy(decision.normal_delivery_allowed),
    recovery_delivery_allowed: isPythonTruthy(decision.recovery_delivery_allowed),
    effective_action: (decision.effective_action ?? null) as JsonValue,
    self_repair_allowed: isPythonTruthy(decision.self_repair_allowed),
    capability_repair_allowed: isPythonTruthy(decision.capability_repair_allowed),
    workspace_repair_allowed: isPythonTruthy(decision.workspace_repair_allowed),
    state: isPythonTruthy(decision.state) ? String(decision.state) : "",
    safe_bypass_allowed: isPythonTruthy(decision.safe_bypass_allowed),
    safe_bypass_kind: (decision.safe_bypass_kind ?? null) as JsonValue,
    blocked_action_scope: (decision.blocked_action_scope ?? null) as JsonValue,
    compute: (quota.compute ?? null) as JsonValue,
    window_hours: (quota.window_hours ?? null) as JsonValue,
    slot_minutes: (quota.slot_minutes ?? null) as JsonValue,
    spent_slots: (quota.spent_slots ?? null) as JsonValue,
    allowed_slots: (quota.allowed_slots ?? null) as JsonValue,
  };
}

function compactMonitorPollInteractionContract(contract: unknown): JsonObject | null {
  if (!isJsonObject(contract)) {
    return null;
  }
  const compact = pickKeys(contract, ["schema_version", "mode"]);
  for (const [channelName, retainedFields] of Object.entries(retainedMonitorPollInteractionFields)) {
    const channel = contract[channelName];
    if (isJsonObject(channel)) {
      compact[channelName] = pickKeys(channel, retainedFields);
    }
  }
  if (isJsonObject(contract.response_plan)) {
    compact.response_plan = pickKeys(contract.response_plan, retainedMonitorPollResponsePlanFields);
  }
  if (isJsonObject(contract.repository_delivery)) {
    compact.repository_delivery = contract.repository_delivery;
  }
  return compact;
}

function compactMonitorPollDecision(decision: JsonObject): JsonObject {
  const compact = compactQuotaDecision(decision);
  if (isJsonObject(decision.selected_todo)) {
    compact.selected_todo = pickKeys(decision.selected_todo, retainedMonitorPollSelectedTodoFields);
  }
  return compact;
}

function evaluateCompactMonitorPoll(params: JsonObject): JsonObject {
  const decisionSummary: JsonObject = isJsonObject(params.decision_summary)
    ? {...params.decision_summary}
    : {};
  const omittedFields: Record<string, number> = {};
  const updates: JsonObject = {};
  let updateMonitorEventBefore = false;

  for (const phase of ["before", "after"] as const) {
    const fullDecision = params[phase];
    if (!isJsonObject(fullDecision)) {
      continue;
    }
    const summaryDecision = compactMonitorPollDecision(fullDecision);
    let compactDecision: JsonObject = summaryDecision;
    if (phase === "after") {
      compactDecision = {...summaryDecision};
      const interactionContract = compactMonitorPollInteractionContract(
        fullDecision.interaction_contract,
      );
      if (interactionContract !== null) {
        compactDecision.interaction_contract = interactionContract;
      }
    }
    updates[phase] = compactDecision;
    decisionSummary[phase] =
      phase === "after"
        ? pickKeys(summaryDecision, retainedMonitorPollFollowUpSummaryFields)
        : summaryDecision;
    omittedFields[phase] = Math.max(
      0,
      Object.keys(fullDecision).length - Object.keys(compactDecision).length,
    );
    if (phase === "before" && params.has_monitor_event === true) {
      updateMonitorEventBefore = true;
    }
  }

  if (Object.keys(decisionSummary).length > 0) {
    updates.decision_summary = decisionSummary;
  }
  if (Object.keys(omittedFields).length > 0) {
    const payloadCompaction: JsonObject = isJsonObject(params.payload_compaction)
      ? {...params.payload_compaction}
      : {};
    payloadCompaction.decisions = {
      schema_version: monitorPollDecisionCompactionSchema,
      omitted_top_level_fields: omittedFields,
      detail_ref: {
        request: monitorPollDecisionDetailCommand,
      },
    };
    updates.payload_compaction = payloadCompaction;
  }

  return {
    updates,
    update_monitor_event_before: updateMonitorEventBefore,
  };
}

function compactBoundaryAuthority(
  authority: JsonObject,
  compactionSchema: string,
  detailCommand: string,
): JsonObject | null {
  if (!Array.isArray(authority.entries)) {
    return null;
  }
  const compactAuthority: JsonObject = {};
  for (const [key, value] of Object.entries(authority)) {
    if (key !== "entries") {
      compactAuthority[key] = value;
    }
  }
  compactAuthority.payload_compaction = {
    schema_version: compactionSchema,
    omitted_entry_count: authority.entries.length,
    full_detail_cold_path: detailCommand,
  };
  return compactAuthority;
}

function compactVisionAuditPayloadCompaction(): JsonObject {
  return {
    schema_version: visionCompactionSchema,
    mode: "compact_hot_path",
    omitted_fields: [],
    full_detail_cold_path: visionDetailCommand,
  };
}

function deduplicateNextActionWarning(
  warning: JsonObject,
  sources: {
    hasActiveState: boolean;
    activeState: unknown;
    hasLatestRun: boolean;
    latestRun: unknown;
    hasAgentLane: boolean;
    agentLane: unknown;
  },
): JsonObject {
  const compact: JsonObject = {...warning};
  const projectionRefs: Record<string, string> = {};
  const entries: Array<[string, boolean, unknown]> = [
    ["active_state_next_action", sources.hasActiveState, sources.activeState],
    ["latest_run_recommended_action", sources.hasLatestRun, sources.latestRun],
    [
      "agent_lane_next_action",
      sources.hasAgentLane,
      isJsonObject(sources.agentLane) ? sources.agentLane.text : sources.agentLane,
    ],
  ];
  for (const [key, present, projectedValue] of entries) {
    if (!Object.hasOwn(compact, key) || !present) {
      continue;
    }
    if (!deepEqual(compact[key], projectedValue)) {
      continue;
    }
    delete compact[key];
    projectionRefs[key] = `$.${key}`;
  }
  if (Object.keys(projectionRefs).length > 0) {
    compact.projection_refs = projectionRefs;
  }
  return compact;
}

function deduplicateAgentLaneNextAction(item: JsonObject): JsonObject {
  const text = item.text;
  const title = item.title;
  if (
    typeof title === "string" &&
    typeof text === "string" &&
    (text === title || text.endsWith(` ${title}`))
  ) {
    const compact: JsonObject = {};
    for (const [key, value] of Object.entries(item)) {
      if (key !== "title") {
        compact[key] = value;
      }
    }
    return compact;
  }
  return item;
}

function compactGoalRouteHint(route: JsonObject): JsonObject {
  const otherActions = route.other_agent_next_actions;
  if (!Array.isArray(otherActions) || otherActions.length === 0) {
    return route;
  }
  const compact: JsonObject = {};
  for (const [key, value] of Object.entries(route)) {
    if (key !== "other_agent_next_actions") {
      compact[key] = value;
    }
  }
  compact.other_agent_next_action_count = otherActions.length;
  compact.other_agent_next_actions_detail_ref = todoSummaryDetailCommand;
  return compact;
}

function evaluateCompactShouldRunFields(params: JsonObject): JsonObject {
  const includeTodoSummaryDetail = params.include_todo_summary_detail === true;
  const includeBoundaryAuthorityDetail = params.include_boundary_authority_detail === true;
  const includeVisionDetail = params.include_vision_detail === true;

  const updates: JsonObject = {};
  const removeKeys: string[] = [];
  let compactedBoundaryAuthority: JsonObject | null = null;

  if (!includeBoundaryAuthorityDetail && isJsonObject(params.boundary_authority)) {
    const schemaVersion =
      typeof params.boundary_compaction_schema === "string" && params.boundary_compaction_schema
        ? params.boundary_compaction_schema
        : boundaryAuthorityCompactionSchema;
    const detailCommand =
      typeof params.boundary_detail_command === "string" && params.boundary_detail_command
        ? params.boundary_detail_command
        : boundaryAuthorityDetailCommand;
    compactedBoundaryAuthority = compactBoundaryAuthority(
      params.boundary_authority,
      schemaVersion,
      detailCommand,
    );
  }

  let warning: JsonObject | null = null;
  let routeHint: JsonObject | null = isJsonObject(params.goal_route_hint)
    ? params.goal_route_hint
    : null;
  let agentLane: JsonObject | null = isJsonObject(params.agent_lane_next_action)
    ? params.agent_lane_next_action
    : null;
  let agentLaneChanged = false;

  if (!includeTodoSummaryDetail) {
    if (isJsonObject(params.next_action_projection_warning)) {
      warning = deduplicateNextActionWarning(params.next_action_projection_warning, {
        hasActiveState: params.has_active_state_next_action === true,
        activeState: params.active_state_next_action,
        hasLatestRun: params.has_latest_run_recommended_action === true,
        latestRun: params.latest_run_recommended_action,
        hasAgentLane: params.has_agent_lane_next_action === true,
        agentLane: params.agent_lane_next_action,
      });
      updates.next_action_projection_warning = warning;
    }
    if (agentLane !== null) {
      agentLane = deduplicateAgentLaneNextAction(agentLane);
      agentLaneChanged = true;
    }
    if (routeHint !== null) {
      routeHint = compactGoalRouteHint(routeHint);
      updates.goal_route_hint = routeHint;
    }

    if (params.has_selected_todo === true && routeHint !== null) {
      const current = routeHint.current_agent_next_action;
      if (
        isPythonTruthy(routeHint.selected_action_differs_from_durable) &&
        isJsonObject(current) &&
        deepEqual(current.todo_id ?? null, params.selected_todo_id ?? null)
      ) {
        const shadowedFields: string[] = [];
        if (isPythonTruthy(params.active_state_next_action)) {
          shadowedFields.push("active_state_next_action");
        }
        if (isPythonTruthy(params.latest_run_recommended_action)) {
          shadowedFields.push("latest_run_recommended_action");
        }
        if (shadowedFields.length > 0) {
          removeKeys.push(...shadowedFields);
          if (warning !== null) {
            const compactWarning: JsonObject = {...warning};
            if (isJsonObject(compactWarning.projection_refs)) {
              const compactRefs: JsonObject = {...compactWarning.projection_refs};
              for (const field of shadowedFields) {
                delete compactRefs[field];
              }
              if (Object.keys(compactRefs).length > 0) {
                compactWarning.projection_refs = compactRefs;
              } else {
                delete compactWarning.projection_refs;
              }
            }
            for (const field of shadowedFields) {
              delete compactWarning[field];
            }
            compactWarning.shadowed_by = "$.selected_todo";
            updates.next_action_projection_warning = compactWarning;
          }
        }
      }
    }
  }

  if (agentLane !== null && Object.hasOwn(agentLane, "content_revision")) {
    const stripped: JsonObject = {};
    for (const [key, value] of Object.entries(agentLane)) {
      if (key !== "content_revision") {
        stripped[key] = value;
      }
    }
    agentLane = stripped;
    agentLaneChanged = true;
  }
  if (agentLaneChanged && agentLane !== null) {
    updates.agent_lane_next_action = agentLane;
  }

  const result: JsonObject = {
    updates,
    remove_keys: removeKeys,
  };
  if (compactedBoundaryAuthority !== null) {
    result.boundary_authority_compacted = compactedBoundaryAuthority;
  }
  if (!includeVisionDetail && params.has_vision_audit === true) {
    result.vision_audit_compaction = compactVisionAuditPayloadCompaction();
  }
  return result;
}

export function evaluateQuotaCliProjectionPolicy(rawParams: unknown): JsonObject {
  const params = requireJsonObject(rawParams, "quota cli projection policy params");
  const action = params.action;
  if (action === "compact_monitor_poll") {
    return evaluateCompactMonitorPoll(params);
  }
  if (action === "compact_should_run_fields") {
    return evaluateCompactShouldRunFields(params);
  }
  throw new EffectRuntimeRequestError(
    `unsupported quota cli projection policy action: ${String(action ?? "")}`,
  );
}
