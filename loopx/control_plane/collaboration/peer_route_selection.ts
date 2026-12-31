import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { SOURCE_SESSION_PROFILE_ID } from "../goals/source_session_lifetime.ts";
import { requireJsonObject, requireStringLiteral } from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { SESSION_MODES } from "./session_quota_fabric_contract.ts";

const MANAGED_RUNTIME_SURFACE = SESSION_MODES[0];
const CHAT_SESSION_SCHEMA = "loopx_chat_session_state_v1";
const COMPACT_TOKEN_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const PUBLIC_MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,95}$/;
const EFFORT_RE = /^[a-z]{1,16}$/;
const STATUS_TOKEN_RE = /^[a-z][a-z0-9_-]{0,31}$/;
const ISO_STAMP_RE = /^\d{4}-\d{2}-\d{2}T[0-9:.+-Z]{6,40}$/;

type Observation =
  | Readonly<{ state: "idle" | "turn_open" | "archived" }>
  | Readonly<{ state: "unavailable"; reason: string }>;

function observation(value: unknown): Observation {
  const row = requireJsonObject(value, "peer host observation");
  const state = requireStringLiteral(row.state,
    ["idle", "turn_open", "archived", "unavailable"], "peer host observation state");
  return state === "unavailable" ? { state, reason: requireStringLiteral(row.reason,
    ["host_observer_unavailable", "host_observation_failed", "thread_not_found",
      "store_unavailable", "record_unrecognized", "no_turn_marker", "unsupported_host",
      "route_candidate_withheld"], "unavailable peer host reason") } : { state };
}

/** Choose a locator, not an executor or permission grant. Unknown is never retired. */
export function selectObservedPeerHostRoute(params: JsonObject): JsonObject {
  if (!Array.isArray(params.observations) || !params.observations.length
      || params.observations.length > 32) {
    throw new EffectRuntimeRequestError("peer host observations must contain 1..32 candidates");
  }
  const rows = params.observations.map(observation);
  const remaining = rows.flatMap((row, index) => row.state === "archived" ? [] : [index]);
  if (remaining.length > 1) {
    return { status: "ambiguous", reason: "multiple_binding_candidates", selected_index: null };
  }
  if (!remaining.length) {
    return { status: "unavailable", reason: "host_thread_archived", selected_index: null };
  }
  const index = remaining[0];
  const row = rows[index];
  return row.state === "unavailable"
    ? { status: "unavailable", reason: row.reason, selected_index: null }
    : { status: "resolved", reason: null, selected_index: index };
}

function opaqueThreadId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const token = value.trim();
  if (!token || token.length > 128) return null;
  for (let i = 0; i < token.length; i += 1) {
    const code = token.charCodeAt(i);
    const ch = token[i];
    if (code <= 32 || /\s/.test(ch) || ch === "/" || ch === "\\" || ch === "\"" || ch === "'") {
      return null;
    }
  }
  return token;
}

function optionalTrimmed(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function matchedPattern(value: unknown, pattern: RegExp): string | null {
  const text = optionalTrimmed(value);
  return text && pattern.test(text) ? text : null;
}

type GoalScope = Readonly<{
  goalInstanceId: string | null;
  checkRegistered: boolean;
  registeredAgents: ReadonlySet<string>;
}>;

type EvaluatedSession = Readonly<{
  goalId: string;
  agentId: string;
  threadId: string;
  updatedAt: string;
  updatedMicros: bigint | null;
  activeCandidate: boolean;
  activity: JsonObject;
  runtimeDetail: JsonObject;
}>;

function isNewerSession(candidate: EvaluatedSession, incumbent: EvaluatedSession): boolean {
  if (candidate.updatedMicros !== incumbent.updatedMicros) {
    if (candidate.updatedMicros === null) return false;
    if (incumbent.updatedMicros === null) return true;
    return candidate.updatedMicros > incumbent.updatedMicros;
  }
  return candidate.updatedAt.localeCompare(incumbent.updatedAt) > 0;
}

/**
 * Single TypeScript authority classifying Core `managed_runtime` Chat sessions
 * as peer-route candidates, Goal-instance-scoped bindings, and host observations.
 */
export function evaluateManagedRuntimePeerSessions(params: JsonObject): JsonObject {
  if (!Array.isArray(params.goals) || !Array.isArray(params.sessions)) {
    throw new EffectRuntimeRequestError("managed_runtime peer evaluation requires goals and sessions arrays");
  }
  const profileId = optionalTrimmed(params.profile_id);
  const goals = new Map<string, GoalScope>();
  for (const rawGoal of params.goals) {
    const row = requireJsonObject(rawGoal, "managed_runtime goal scope");
    const goalId = optionalTrimmed(row.goal_id);
    if (!goalId) continue;
    const registered = Array.isArray(row.registered_agents)
      ? row.registered_agents.map(optionalTrimmed).filter((item): item is string => item !== null)
      : [];
    goals.set(goalId, {
      goalInstanceId: optionalTrimmed(row.goal_instance_id),
      checkRegistered: row.check_registered !== false,
      registeredAgents: new Set(registered),
    });
  }

  const deduped = new Map<string, EvaluatedSession>();
  for (const rawSession of params.sessions) {
    if (typeof rawSession !== "object" || rawSession === null || Array.isArray(rawSession)) continue;
    const row = rawSession as JsonObject;
    // Only pre-mode records inherit the managed default. Reject explicit unknown modes.
    const { session_mode: mode = MANAGED_RUNTIME_SURFACE } = row;
    if (row.schema_version !== CHAT_SESSION_SCHEMA || mode !== MANAGED_RUNTIME_SURFACE) {
      continue;
    }
    const threadId = opaqueThreadId(row.session_id);
    const goalId = optionalTrimmed(row.goal_id);
    const agentId = matchedPattern(row.managed_agent_id, /^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$/);
    if (!threadId || !goalId || !agentId) continue;

    const goal = goals.get(goalId);
    if (!goal) continue;
    if (goal.checkRegistered && !goal.registeredAgents.has(agentId)) continue;

    const sessionInstanceId = optionalTrimmed(row.goal_instance_id);
    if (sessionInstanceId !== null && sessionInstanceId !== goal.goalInstanceId) continue;
    if (sessionInstanceId === null && goal.goalInstanceId !== null && profileId === SOURCE_SESSION_PROFILE_ID) {
      continue;
    }

    const rawStatus = optionalTrimmed(row.status) ?? "";
    const activeTurnOpen = optionalTrimmed(row.active_turn_id) !== null;
    const lastEventAt = matchedPattern(row.last_activity_at, ISO_STAMP_RE)
      ?? matchedPattern(row.updated_at, ISO_STAMP_RE);

    let activeCandidate = true;
    let activity: JsonObject;
    if (rawStatus === "closed") {
      activeCandidate = false;
      activity = lastEventAt ? { state: "archived", last_event_at: lastEventAt } : { state: "archived" };
    } else if (rawStatus === "busy" || activeTurnOpen) {
      activity = lastEventAt ? { state: "turn_open", last_event_at: lastEventAt } : { state: "turn_open" };
    } else if (rawStatus === "ready" || rawStatus === "stale" || rawStatus === "resuming") {
      activity = lastEventAt ? { state: "idle", last_event_at: lastEventAt } : { state: "idle" };
    } else {
      activity = lastEventAt
        ? { state: "unknown", reason: "record_unrecognized", last_event_at: lastEventAt }
        : { state: "unknown", reason: "record_unrecognized" };
    }

    const runtimeDetail: JsonObject = {
      session_status: matchedPattern(rawStatus, STATUS_TOKEN_RE) ?? "unknown",
      continue_goal: typeof row.continue_goal === "boolean" ? row.continue_goal : null,
      active_turn_open: rawStatus === "busy" || activeTurnOpen,
      adapter_kind: matchedPattern(row.adapter_kind, COMPACT_TOKEN_RE),
      executor_endpoint_id: matchedPattern(row.executor_endpoint_id, COMPACT_TOKEN_RE),
      model: matchedPattern(row.agent_model_id, PUBLIC_MODEL_RE),
      reasoning_effort: matchedPattern(row.agent_reasoning_effort, EFFORT_RE),
    };

    const updatedAt = optionalTrimmed(row.updated_at) ?? "";
    const evaluated: EvaluatedSession = {
      goalId,
      agentId,
      threadId,
      updatedAt,
      updatedMicros: updatedAt ? parseTodoTimestampMicros(updatedAt) : null,
      activeCandidate,
      activity,
      runtimeDetail,
    };
    const key = `${goalId}\0${agentId}\0${threadId}`;
    const existing = deduped.get(key);
    if (!existing || isNewerSession(evaluated, existing)) {
      deduped.set(key, evaluated);
    }
  }

  const ordered = [...deduped.values()].sort((left, right) =>
    left.goalId.localeCompare(right.goalId)
    || left.agentId.localeCompare(right.agentId)
    || left.threadId.localeCompare(right.threadId),
  );
  const activeBindings: JsonObject[] = [];
  const archivedBindings: JsonObject[] = [];
  const sessions: JsonObject[] = [];
  for (const entry of ordered) {
    const binding: JsonObject = {
      goal_id: entry.goalId,
      agent_id: entry.agentId,
      host_surface: MANAGED_RUNTIME_SURFACE,
      thread_id: entry.threadId,
    };
    if (entry.activeCandidate) {
      activeBindings.push(binding);
    } else {
      archivedBindings.push(binding);
    }
    sessions.push({
      ...binding,
      active_candidate: entry.activeCandidate,
      activity: entry.activity,
      runtime_detail: entry.runtimeDetail,
    });
  }
  return {
    active_bindings: activeBindings,
    archived_bindings: archivedBindings,
    sessions,
  };
}
