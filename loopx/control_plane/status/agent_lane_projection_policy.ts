/**
 * TypeScript single-authority owner for agent membership and status compaction
 * inside the `status` bounded context.
 */
import {jsonObject, requireJsonObject, requireNonEmptyString, type JsonObject} from "../runtime_decode.ts";
import {compactPythonWhitespace, isPythonWhitespaceCode, stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import {readAgent} from "../todos/read_codec.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

const PAYLOAD_COMPACTION_SCHEMA_VERSION = "agent_lane_status_payload_compaction_v0";
const FRONTIER_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_frontier_compaction_v0";
const HISTORY_COMPACTION_SCHEMA_VERSION = "agent_lane_run_history_compaction_v0";
const MANAGEMENT_COMPACTION_SCHEMA_VERSION = "agent_lane_management_compaction_v0";
const GOAL_CHANNEL_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_channel_compaction_v0";

const PROJECT_ASSET_CANONICAL_FIELDS = [
  "active_state_next_action",
  "agent_interaction_summary",
  "agent_lane_frontier_hint",
  "agent_lane_next_action",
  "agent_lane_recommendation",
  "agent_member",
  "agent_reward_memory",
  "autonomous_replan_ack",
  "autonomous_replan_obligation",
  "bounded_research_frontier",
  "completed_todo_archive_warning",
  "control_plane",
  "external_progress_review",
  "goal_frontier_projection",
  "latest_run_recommended_action",
  "latest_run_recommended_action_source",
  "next_action_projection_warning",
  "stale_latest_run_warning",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as JsonObject).length > 0;
  return true;
}

function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") {
    return false;
  }
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i += 1) {
      if (!deepEqual(a[i], b[i])) return false;
    }
    return true;
  }
  const objA = a as JsonObject;
  const objB = b as JsonObject;
  const keysA = Object.keys(objA);
  const keysB = Object.keys(objB);
  if (keysA.length !== keysB.length) return false;
  for (const key of keysA) {
    if (!Object.hasOwn(objB, key) || !deepEqual(objA[key], objB[key])) return false;
  }
  return true;
}

function trimmedStr(value: unknown): string {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return "";
  }
  return stripPythonWhitespace(String(value));
}

function profileLabel(value: unknown, limit: number): string | null {
  const raw = Array.isArray(value)
    ? value.filter((v): v is string => typeof v === "string").map(stripPythonWhitespace).filter(Boolean).join("; ")
    : value;
  if (typeof raw !== "string") return null;
  const text = compactPythonWhitespace(raw);
  if (!text || /[<>]/u.test(text)) return null;
  const chars = Array.from(text);
  return chars.length <= limit ? text : stripPythonWhitespace(chars.slice(0, limit - 1).join("")) + "…";
}

function memberClaims(row: JsonObject, agent: string): string[] {
  const claims = new Set<string>();
  const lane = jsonObject(row.lane) ?? {};
  const selected = trimmedStr(lane.todo_id);
  const laneAgent = readAgent(lane.agent_id);
  const owner = readAgent(lane.claimed_by);
  if (selected && (!lane.agent_id || laneAgent === agent) && lane.claim_required_before_work !== true &&
      (owner === agent || (!lane.claimed_by && lane.selected_by === "current_agent_claimed_todo"))) {
    claims.add(selected);
  }
  for (const group of [row.todos, row.asset_todos]) {
    if (!isRecord(group)) continue;
    const items = Array.isArray(group.items) && group.items.length ? group.items : group.first_open_items;
    if (!Array.isArray(items)) continue;
    for (const item of items) {
      if (!isRecord(item) || pyTruthy(item.done) || readAgent(item.claimed_by) !== agent) continue;
      const id = trimmedStr(item.todo_id);
      if (id) claims.add(id);
    }
  }
  return [...claims];
}

/** One read-only batch per status report. A claim never proves lease ownership. */
export function projectAgentLaneMembers(params: JsonObject): JsonObject {
  const agent = requireNonEmptyString(params.agent_id, "agent_id");
  if (!Array.isArray(params.rows)) throw new EffectRuntimeRequestError("member rows must be an array");
  return {members: params.rows.map(value => {
    const row = requireJsonObject(value, "member row");
    const registered = jsonObject(row.profile);
    const candidate = pyTruthy(registered) ? registered : jsonObject(row.identity_profile);
    const profile = candidate && (!candidate.agent_id || readAgent(candidate.agent_id) === agent) ? candidate : {};
    const role = profileLabel(profile.profile_role, 80);
    const scope = ["scope_summary", "default_scope", "scope", "scope_summaries", "default_scopes", "scopes"]
      .map(key => profileLabel(profile[key], 180)).find(Boolean);
    const vision = profileLabel(profile.vision_requirement, 16);
    const claims = memberClaims(row, agent);
    const hard = row.handoff_mode === "hard_lease";
    const soft = row.handoff_mode === "soft_claim";
    return {
      schema_version: "agent_member_v1", agent_id: agent, agent_model: "peer_v1",
      profile_source: pyTruthy(registered) ? "registry.coordination.agent_profiles" : "quota.agent_identity",
      authority_source: "registry+quota_should_run+todo_projection",
      ...(role ? {profile_role: role, profile_role_is_advisory: true} : {}),
      ...(scope ? {scope_summary: scope} : {}),
      ...(vision ? {vision_requirement: vision} : {}),
      current_claims: claims.slice(0, 10), current_claim_count: claims.length,
      handoff_assignment_status: "task_policy_selected",
      lease_projection: {
        schema_version: "agent_lease_projection_v0", source: soft ? "todo.claimed_by" : "handoff_mode",
        soft_claim_default: hard || soft ? soft : null, hard_lease_available: true,
        hard_lease_mode: hard ? "hard_lease" : soft ? "explicit_cli_opt_in" : null,
        hard_lease_enforced_by_quota: hard || soft ? hard : null,
        ...(hard ? {guidance: "Check task-lease inspect before handoff. A claim alone grants no execution."} : {}),
      },
    };
  })};
}

function truncateCodePoints(value: string, maxCodePoints: number): string {
  const codePoints = Array.from(value);
  if (codePoints.length <= maxCodePoints) {
    return value;
  }
  let end = Math.max(0, maxCodePoints - 3);
  while (end > 0) {
    const code = codePoints[end - 1]?.codePointAt(0);
    if (code === undefined || !isPythonWhitespaceCode(code)) {
      break;
    }
    end -= 1;
  }
  return `${codePoints.slice(0, end).join("")}...`;
}

function pickNonNull(source: JsonObject, keys: readonly string[]): JsonObject {
  const out: JsonObject = {};
  for (const key of keys) {
    if (source[key] !== null && source[key] !== undefined) {
      out[key] = source[key]!;
    }
  }
  return out;
}

function compactRun(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const compact = pickNonNull(value, [
    "goal_id",
    "agent_id",
    "classification",
    "generated_at",
    "lifecycle_phase",
    "lifecycle_flags",
  ]);
  const recommendation = trimmedStr(value.recommended_action);
  if (recommendation) {
    compact.recommended_action = truncateCodePoints(recommendation, 240);
  }
  return Object.keys(compact).length > 0 ? compact : null;
}

function agentSemanticGoal(value: unknown, agentId: string): JsonObject | null {
  if (!isRecord(value)) return null;
  const semanticHistory = value.semantic_history;
  if (!isRecord(semanticHistory)) return null;
  const contexts = semanticHistory.agents;
  let currentContext: JsonObject | null = null;
  if (Array.isArray(contexts)) {
    for (const ctx of contexts) {
      if (isRecord(ctx) && trimmedStr(ctx.agent_id) === agentId) {
        currentContext = ctx;
        break;
      }
    }
  }
  const ownerCorrection = semanticHistory.latest_owner_correction_run;
  const hasOwnerCorrection = isRecord(ownerCorrection);
  if (currentContext === null && !hasOwnerCorrection) return null;
  const compactHistory: JsonObject = {
    schema_version: semanticHistory.schema_version ?? null,
    agents: currentContext !== null ? [currentContext] : [],
  };
  if (hasOwnerCorrection) {
    compactHistory.latest_owner_correction_run = ownerCorrection;
  }
  return {
    id: value.id ?? null,
    semantic_history: compactHistory,
  };
}

function compactRunHistory(
  history: unknown,
  agentId: string,
): {compacted: JsonObject; changed: true} | {changed: false} {
  if (!isRecord(history)) return {changed: false};
  const visibleRuns = Array.isArray(history.recent_runs) ? history.recent_runs : [];
  const agentRuns = visibleRuns.filter(
    (run): run is JsonObject => isRecord(run) && trimmedStr(run.agent_id) === agentId,
  );
  const goals = Array.isArray(history.goals) ? history.goals : [];
  const semanticGoals: JsonObject[] = [];
  for (const goal of goals) {
    const cg = agentSemanticGoal(goal, agentId);
    if (cg !== null) semanticGoals.push(cg);
  }
  const compact = pickNonNull(history, ["available", "run_count", "goal_count"]);
  const latestAgentRun = agentRuns.length > 0 ? compactRun(agentRuns[0]) : null;
  if (latestAgentRun !== null) {
    compact.latest_agent_run = latestAgentRun;
  }
  if (semanticGoals.length > 0) {
    compact.goals = semanticGoals;
  }
  compact.payload_compaction = {
    schema_version: HISTORY_COMPACTION_SCHEMA_VERSION,
    agent_id: agentId,
    visible_agent_run_count: agentRuns.length,
    omitted_visible_run_count: Math.max(0, visibleRuns.length - (latestAgentRun !== null ? 1 : 0)),
    visible_semantic_goal_count: semanticGoals.length,
    full_detail_cold_path: "status without --agent-id or history",
  };
  return {compacted: compact, changed: true};
}

function compactAgentManagement(
  projection: unknown,
  agentId: string,
): {compacted: JsonObject; changed: true} | {changed: false} {
  if (!isRecord(projection)) return {changed: false};
  const visibleAgents = Array.isArray(projection.agents) ? projection.agents : [];
  const currentAgents = visibleAgents.filter(
    (agent): agent is JsonObject => isRecord(agent) && trimmedStr(agent.agent_id) === agentId,
  );
  const compact = pickNonNull(projection, [
    "schema_version",
    "generated_at",
    "goal_id",
    "mode",
    "source_summary",
    "truth_contract",
  ]);
  compact.agents = currentAgents.slice(0, 1);
  compact.payload_compaction = {
    schema_version: MANAGEMENT_COMPACTION_SCHEMA_VERSION,
    agent_id: agentId,
    visible_agent_count: visibleAgents.length,
    omitted_other_agent_count: Math.max(0, visibleAgents.length - currentAgents.length),
    full_detail_cold_path: "status without --agent-id",
  };
  return {compacted: compact, changed: true};
}

function compactVisionAudit(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const compact = pickNonNull(value, [
    "schema_version",
    "agent_id",
    "required",
    "decision",
    "trigger_count",
    "trigger_kinds",
    "selected_todo_is_goal_completion",
    "closeout_allowed_without_evidence",
    "recommended_action",
    "outcome_checkpoint_diagnostics",
  ]);
  if (isRecord(value.vision_gap_judge)) {
    compact.vision_gap_judge = pickNonNull(value.vision_gap_judge, [
      "schema_version",
      "goal_id",
      "agent_id",
      "done",
      "decision",
      "reason",
    ]);
  }
  for (const key of [
    "acceptance_requirements",
    "authoritative_evidence_kinds",
    "required_before_closeout",
  ] as const) {
      if (Array.isArray(value[key])) {
      compact[`${key}_count`] = (value[key] as unknown[]).length;
    }
  }
  return compact;
}

function compactGoalFrontier(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const compact = pickNonNull(value, [
    "schema_version",
    "goal_id",
    "agent_id",
    "source",
    "replan_required",
    "remaining_advancement_frontier",
    "deferred_successors",
    "monitor_only_lanes",
    "normalized_progress",
    "vision_wait_state",
    "autonomy_blockers",
  ]);
  if (Array.isArray(value.acceptance_gaps)) {
    compact.acceptance_gap_count = value.acceptance_gaps.length;
    compact.acceptance_gaps = value.acceptance_gaps
      .slice(0, 1)
      .filter((gap): gap is JsonObject => isRecord(gap))
      .map((gap) =>
        pickNonNull(gap, [
          "kind",
          "state",
          "source",
          "agent_id",
          "replan_trigger_source",
          "reason_code",
          "component_checks",
          "resolution_hint",
        ]),
      );
  }
  const visionAudit = compactVisionAudit(value.vision_continuation_audit);
  if (visionAudit !== null && Object.keys(visionAudit).length > 0) {
    compact.vision_continuation_audit = visionAudit;
  }
  compact.payload_compaction = {
    schema_version: FRONTIER_COMPACTION_SCHEMA_VERSION,
    full_detail_cold_path: "status without --agent-id or quota should-run",
  };
  return compact;
}

function compactGoalChannel(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const omittedFields = [
    "agent_todos",
    "user_todos",
    "recent_events",
    "active_leases",
    "source_warnings",
  ] as const;
  const omittedSet = new Set<string>(omittedFields);
  const compact: JsonObject = {};
  for (const [k, v] of Object.entries(value)) {
    if (!omittedSet.has(k)) compact[k] = v;
  }
  const payloadCompaction: JsonObject = {
    schema_version: GOAL_CHANNEL_COMPACTION_SCHEMA_VERSION,
  };
  for (const key of omittedFields) {
    const raw = value[key];
    const count = Array.isArray(raw)
      ? raw.length
      : isRecord(raw)
        ? Object.keys(raw).length
        : typeof raw === "string"
          ? Array.from(raw).length
          : 0;
    const singular = key.endsWith("s") ? key.slice(0, -1) : key;
    payloadCompaction[`omitted_${singular}_count`] = count;
  }
  payloadCompaction.canonical_todo_path = "attention_queue.items[].{agent_todos,user_todos}";
  payloadCompaction.full_detail_cold_path = "status without --agent-id";
  compact.payload_compaction = payloadCompaction;
  return compact;
}

function compactAttentionItem(rawItem: JsonObject): {
  item: JsonObject;
  removedDuplicates: number;
  channelCompacted: boolean;
} {
  const item: JsonObject = {...rawItem};
  const rawAsset = item.project_asset;
  let removedDuplicates = 0;
  if (isRecord(rawAsset) && Object.keys(rawAsset).length > 0) {
    const projectAsset: JsonObject = {...rawAsset};
    const itemFrontier = item.goal_frontier_projection;
    const assetFrontier = projectAsset.goal_frontier_projection;
    if (itemFrontier !== null && itemFrontier !== undefined && deepEqual(itemFrontier, assetFrontier)) {
      delete item.goal_frontier_projection;
      removedDuplicates += 1;
    }
    const frontier = compactGoalFrontier(pyTruthy(assetFrontier) ? assetFrontier : itemFrontier);
    if (frontier !== null) {
      projectAsset.goal_frontier_projection = frontier;
    }
    const nextAction = projectAsset.next_action;
    for (const key of ["active_state_next_action", "latest_run_recommended_action"] as const) {
      if (pyTruthy(nextAction) && deepEqual(projectAsset[key], nextAction)) {
        if (deepEqual(item[key], nextAction)) {
          delete item[key];
          removedDuplicates += 1;
        }
        delete projectAsset[key];
      }
    }
    for (const key of PROJECT_ASSET_CANONICAL_FIELDS) {
      if (
        Object.hasOwn(item, key) &&
        Object.hasOwn(projectAsset, key) &&
        deepEqual(item[key], projectAsset[key])
      ) {
        delete item[key];
        removedDuplicates += 1;
      }
    }
    item.project_asset = projectAsset;
  }
  const goalChannel = compactGoalChannel(item.goal_channel_projection);
  if (goalChannel !== null) {
    item.goal_channel_projection = goalChannel;
  }
  return {
    item,
    removedDuplicates,
    channelCompacted: goalChannel !== null,
  };
}

export function compactAgentLaneStatusPayload(params: JsonObject): JsonObject {
  const safeAgentId = trimmedStr(params.agent_id);
  if (!safeAgentId) return {applied: false};
  const updates: JsonObject = {};
  let compactedItems = 0;
  let removedDuplicates = 0;
  let compactedGoalChannels = 0;

  const queue = params.attention_queue;
  if (isRecord(queue) && Array.isArray(queue.items)) {
    const nextItems: unknown[] = [];
    for (const entry of queue.items) {
      if (!isRecord(entry)) {
        nextItems.push(entry);
        continue;
      }
      const res = compactAttentionItem(entry);
      nextItems.push(res.item);
      removedDuplicates += res.removedDuplicates;
      if (res.channelCompacted) compactedGoalChannels += 1;
      compactedItems += 1;
    }
    updates.attention_queue_items = nextItems;
  }

  const historyRes = compactRunHistory(params.run_history, safeAgentId);
  if (historyRes.changed) {
    updates.run_history = historyRes.compacted;
  }

  const managementRes = compactAgentManagement(params.agent_management_projection, safeAgentId);
  if (managementRes.changed) {
    updates.agent_management_projection = managementRes.compacted;
  }

  if (compactedItems > 0 || historyRes.changed || managementRes.changed) {
    updates.agent_lane_status_payload_compaction = {
      schema_version: PAYLOAD_COMPACTION_SCHEMA_VERSION,
      agent_id: safeAgentId,
      compacted_attention_item_count: compactedItems,
      removed_project_asset_duplicate_count: removedDuplicates,
      compacted_goal_channel_count: compactedGoalChannels,
      run_history_compacted: historyRes.changed,
      agent_management_compacted: managementRes.changed,
      reason:
        "status --agent-id keeps current-agent control semantics hot " +
        "and moves whole-goal diagnostics to explicit cold paths",
    };
  }
  return {applied: true, updates};
}
