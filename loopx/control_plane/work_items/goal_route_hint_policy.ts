/**
 * TypeScript single-authority policy for peer-agent goal route hint synthesis.
 *
 * Owns actionable advancement filtering, compact candidate selection, handoff
 * gate projection, lane counts, and route-decision precedence for
 * `goal_route_hint_v0`. Action-text alignment (`actions_are_projection_aligned`)
 * stays with its existing owner and is passed as a typed boolean fact.
 */

import type { JsonObject, JsonValue } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject } from "../runtime_decode.ts";
import {
  compactTodoReadText,
  id as normalizeTodoId,
  readAgent as normalizeTodoAgent,
  readExcludedAgents as normalizeTodoExcludedAgents,
  taskClass as normalizeTodoTaskClass,
} from "../todos/read_codec.ts";

export const GOAL_ROUTE_HINT_POLICY_REQUEST_SCHEMA = "goal_route_hint_policy_request_v0";
export const GOAL_ROUTE_HINT_POLICY_RESULT_SCHEMA = "goal_route_hint_policy_result_v0";
export const GOAL_ROUTE_HINT_SCHEMA_VERSION = "goal_route_hint_v0";
export const GOAL_ROUTE_HINT_ITEM_LIMIT = 3;

const VALID_TODO_STATUSES: ReadonlySet<string> = new Set([
  "open",
  "done",
  "blocked",
  "deferred",
]);
const FRONTIER_HINT_KEYS: readonly string[] = [
  "decision",
  "source",
  "reason_code",
  "target_todo_id",
  "quiet_noop_allowed",
];

function isPlainObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length > 0;
  return true;
}

function pythonTruthyString(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (value === true) return "True";
  return String(value);
}

function compactText(value: unknown, limit = 220): string {
  return compactTodoReadText(pythonTruthyString(value), limit);
}

function intCount(value: unknown): number {
  if (value === null || value === undefined || value === false || value === "") return 0;
  if (value === true) return 1;
  if (typeof value === "number") {
    return Number.isFinite(value) ? Math.max(0, Math.trunc(value)) : 0;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[+-]?\d+$/.test(trimmed)) {
      const parsed = Number.parseInt(trimmed, 10);
      return Number.isSafeInteger(parsed) ? Math.max(0, parsed) : 0;
    }
  }
  return 0;
}

function normalizeTodoStatus(value: unknown): string | null {
  const candidate = pythonTruthyString(value).trim().toLowerCase();
  return VALID_TODO_STATUSES.has(candidate) ? candidate : null;
}

function isActionableAdvancement(item: unknown): item is JsonObject {
  if (!isPlainObject(item)) return false;
  if (item.done === true) return false;
  const status = normalizeTodoStatus(item.status);
  if (status && status !== "open") return false;
  return normalizeTodoTaskClass(item) === "advancement_task";
}

function compactTodo(item: unknown): JsonObject | null {
  if (!isActionableAdvancement(item)) return null;
  const text = compactText(item.text, 220);
  if (!text) return null;
  const payload: JsonObject = {};
  const todoId = normalizeTodoId(item.todo_id);
  if (todoId) payload.todo_id = todoId;
  const claimedBy = normalizeTodoAgent(item.claimed_by);
  if (claimedBy) payload.claimed_by = claimedBy;
  const blocksAgent = normalizeTodoAgent(item.blocks_agent);
  if (blocksAgent) payload.blocks_agent = blocksAgent;
  const unblocksTodoId = normalizeTodoId(item.unblocks_todo_id);
  if (unblocksTodoId) payload.unblocks_todo_id = unblocksTodoId;
  const excludedAgents = normalizeTodoExcludedAgents(item.excluded_agents);
  if (excludedAgents.length > 0) payload.excluded_agents = excludedAgents;
  for (const key of ["priority", "action_kind"] as const) {
    if (item[key] !== undefined && item[key] !== null) {
      payload[key] = item[key];
    }
  }
  if (!payload.todo_id) {
    payload.text = compactText(text, 120);
  }
  return payload;
}

function selectTodoItems(
  items: unknown,
  agentId: string,
  claim: "current" | "other" | "unclaimed",
  limit = GOAL_ROUTE_HINT_ITEM_LIMIT,
): JsonObject[] {
  if (!Array.isArray(items)) return [];
  const selected: JsonObject[] = [];
  const seen = new Set<string>();
  for (const item of items) {
    if (!isPlainObject(item)) continue;
    const claimedBy = normalizeTodoAgent(item.claimed_by);
    if (claim === "current" && claimedBy !== agentId) continue;
    if (claim === "other" && (!claimedBy || claimedBy === agentId)) continue;
    if (claim === "unclaimed" && claimedBy) continue;
    const compact = compactTodo(item);
    if (!compact) continue;
    const identity = pythonTruthyString(compact.todo_id) || pythonTruthyString(compact.text);
    if (seen.has(identity)) continue;
    seen.add(identity);
    selected.push(compact);
    if (selected.length >= limit) break;
  }
  return selected;
}

function countAdvancementItems(
  items: unknown,
  agentId: string | null,
  claim: "current" | "other" | "unclaimed" | null,
): number {
  if (!Array.isArray(items)) return 0;
  let count = 0;
  for (const item of items) {
    if (!isActionableAdvancement(item)) continue;
    const claimedBy = normalizeTodoAgent(item.claimed_by);
    if (claim === "unclaimed" && claimedBy) continue;
    if (claim === "other" && (!claimedBy || claimedBy === agentId)) continue;
    if (claim === "current" && claimedBy !== agentId) continue;
    count += 1;
  }
  return count;
}

function buildCurrentAction(agentLaneNextAction: unknown): JsonObject | null {
  if (!isPlainObject(agentLaneNextAction)) return null;
  const action: JsonObject = {};
  const todoId = normalizeTodoId(agentLaneNextAction.todo_id);
  if (todoId) action.todo_id = todoId;
  for (const key of ["selected_by", "confidence", "source"] as const) {
    if (agentLaneNextAction[key] !== undefined && agentLaneNextAction[key] !== null) {
      action[key] = agentLaneNextAction[key];
    }
  }
  if (!action.todo_id) {
    const text = compactText(agentLaneNextAction.text, 120);
    if (!text) return null;
    action.text = text;
  }
  if (agentLaneNextAction.claim_required_before_work === true) {
    action.claim_required_before_work = true;
  }
  return action;
}

function selectBlockingHandoffGates(
  agentSummary: JsonObject,
  agentId: string,
): JsonObject[] {
  const gates = Array.isArray(agentSummary.current_agent_handoff_gates)
    ? agentSummary.current_agent_handoff_gates
    : agentSummary.handoff_gates;
  if (!Array.isArray(gates)) return [];
  const selected: JsonObject[] = [];
  const seen = new Set<string>();
  for (const item of gates) {
    if (!isPlainObject(item)) continue;
    const excludedAgents = normalizeTodoExcludedAgents(item.excluded_agents);
    if (!excludedAgents.includes(agentId)) continue;
    if (item.gate_state !== "blocking") continue;
    const identity =
      pythonTruthyString(item.todo_id) ||
      pythonTruthyString(item.index) ||
      pythonTruthyString(item.text);
    if (seen.has(identity)) continue;
    seen.add(identity);
    const compact: JsonObject = {};
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId) compact.todo_id = todoId;
    const claimedBy = normalizeTodoAgent(item.claimed_by);
    if (claimedBy) compact.claimed_by = claimedBy;
    const unblocksTodoId = normalizeTodoId(item.unblocks_todo_id);
    if (unblocksTodoId) compact.unblocks_todo_id = unblocksTodoId;
    if (excludedAgents.length > 0) compact.excluded_agents = excludedAgents;
    if (item.gate_state !== undefined && item.gate_state !== null) {
      compact.gate_state = item.gate_state;
    }
    selected.push(compact);
    if (selected.length >= GOAL_ROUTE_HINT_ITEM_LIMIT) break;
  }
  return selected;
}

function readFrontierAction(payload: JsonObject): string {
  return pythonTruthyString(payload.action) || pythonTruthyString(payload.effective_action);
}

/** Synthesize the peer-agent `goal_route_hint_v0` projection. */
export function buildGoalRouteHint(rawParams: unknown): JsonObject | null {
  const params = requireJsonObject(rawParams, "goal route hint params");
  const agentIdentity = params.agent_identity;
  if (!isPlainObject(agentIdentity)) return null;
  const agentId = normalizeTodoAgent(agentIdentity.agent_id);
  if (!agentId) return null;

  const agentSummary = isPlainObject(params.agent_todo_summary)
    ? params.agent_todo_summary
    : {};
  const currentAction = buildCurrentAction(params.agent_lane_next_action);

  let otherAgentActions = selectTodoItems(
    agentSummary.claimed_advancement_open_items,
    agentId,
    "other",
  );
  if (otherAgentActions.length === 0) {
    otherAgentActions = selectTodoItems(
      agentSummary.claimed_by_others_items,
      agentId,
      "other",
    );
  }

  const executableItems = agentSummary.executable_backlog_items;
  const unclaimedSource = Array.isArray(executableItems)
    ? executableItems
    : agentSummary.unclaimed_priority_open_items;
  const unclaimedActions = selectTodoItems(unclaimedSource, agentId, "unclaimed");
  const blockingHandoffGates = selectBlockingHandoffGates(agentSummary, agentId);

  const currentCount = intCount(agentSummary.current_agent_claimed_advancement_count);
  const unclaimedCount = countAdvancementItems(unclaimedSource, agentId, "unclaimed");
  let otherCount = intCount(agentSummary.claimed_advancement_open_count);
  if (!otherCount) {
    otherCount = countAdvancementItems(
      agentSummary.claimed_advancement_open_items,
      agentId,
      "other",
    );
  } else {
    otherCount = Math.max(0, otherCount - currentCount);
  }
  otherCount = Math.max(otherCount, otherAgentActions.length);

  let routeDecision = "durable_goal_route";
  let reason = "no agent-lane override is needed; preserve durable goal Next Action";
  if (currentAction) {
    if (currentAction.claim_required_before_work === true) {
      routeDecision = "claim_then_run_current_agent";
      reason = "quota selected an unclaimed in-scope todo for this agent lane";
    } else {
      routeDecision = "run_current_agent_lane";
      reason = "quota selected a runnable current-agent lane todo";
    }
  } else if (isPlainObject(params.agent_scope_frontier)) {
    routeDecision = readFrontierAction(params.agent_scope_frontier) || "agent_scope_frontier";
    reason =
      pythonTruthyString(params.agent_scope_frontier.reason) ||
      "agent-scope frontier blocks delivery";
  } else if (blockingHandoffGates.length > 0 || otherAgentActions.length > 0) {
    routeDecision = "wait_or_reassign_other_agent_lane";
    reason = "visible advancement work is owned by another agent lane";
  } else if (unclaimedActions.length > 0) {
    routeDecision = "claim_unowned_in_scope";
    reason = "unclaimed advancement work is available to the current agent lane";
  }

  const activeText = compactText(params.active_state_next_action, 260);
  const selectedText = compactText(params.selected_recommended_action, 260);
  const latestText = compactText(params.latest_run_recommended_action, 260);
  const selectedAligned =
    typeof params.selected_action_aligned === "boolean"
      ? params.selected_action_aligned
      : activeText === selectedText;

  const hint: JsonObject = {
    schema_version: GOAL_ROUTE_HINT_SCHEMA_VERSION,
    kind: "agent_lane_synthesis",
    agent_id: agentId,
    agent_model: "peer_v1",
    route_decision: routeDecision,
    reason,
    preserves_goal_next_action: true,
    goal_next_action_mutation: "none",
    counts: {
      current_agent_claimed_advancement_count: currentCount,
      unclaimed_advancement_count: unclaimedCount,
      other_agent_claimed_advancement_count: otherCount,
      blocking_handoff_gate_count: blockingHandoffGates.length,
    },
    selected_action_differs_from_durable: Boolean(
      activeText && selectedText && !selectedAligned,
    ),
    has_durable_next_action: Boolean(activeText),
    has_latest_run_recommended_action: Boolean(latestText),
  };
  if (currentAction) hint.current_agent_next_action = currentAction;
  if (otherAgentActions.length > 0) hint.other_agent_next_actions = otherAgentActions;
  if (unclaimedActions.length > 0) hint.unclaimed_next_actions = unclaimedActions;
  if (blockingHandoffGates.length > 0) hint.blocking_handoff_gates = blockingHandoffGates;
  if (isPlainObject(params.agent_lane_frontier_hint)) {
    const frontierHint: JsonObject = {};
    for (const key of FRONTIER_HINT_KEYS) {
      const val = params.agent_lane_frontier_hint[key];
      if (val !== undefined && val !== null) {
        frontierHint[key] = val as JsonValue;
      }
    }
    hint.frontier_hint = frontierHint;
  }
  return hint;
}

export function projectGoalRouteHint(value: unknown): JsonObject {
  const request = requireJsonObject(value, "goal route hint request");
  if (request.schema_version !== GOAL_ROUTE_HINT_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError("goal route hint policy schema mismatch");
  }
  if (
    request.selected_action_aligned !== undefined &&
    request.selected_action_aligned !== null &&
    typeof request.selected_action_aligned !== "boolean"
  ) {
    throw new EffectRuntimeRequestError("selected_action_aligned must be a boolean or null");
  }
  return {
    schema_version: GOAL_ROUTE_HINT_POLICY_RESULT_SCHEMA,
    goal_route_hint: buildGoalRouteHint(request),
  };
}
