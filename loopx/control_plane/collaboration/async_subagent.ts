import { randomUUID } from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  optionalNonEmptyString,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";

export const ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION = "loopx_async_subagent_spawn_plan_v0" as const;
export const ASYNC_SUBAGENT_META_SCHEMA_VERSION = "loopx_async_subagent_meta_v0" as const;
export const ASYNC_SUBAGENT_LIST_SCHEMA_VERSION = "loopx_async_subagent_list_v0" as const;

export const ASYNC_SUBAGENT_MAX_DEPTH = 2;
export const ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN = 8;
export const ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN = 16;
export const ASYNC_SUBAGENT_MAX_ROLE_LENGTH = 120;
export const ASYNC_SUBAGENT_MAX_PROMPT_LENGTH = 16_000;
export const ASYNC_SUBAGENT_MAX_MODEL_LENGTH = 120;
export const ASYNC_SUBAGENT_MAX_EFFORT_LENGTH = 40;
export const ASYNC_SUBAGENT_MAX_MESSAGE_CHARS = 4_000;
export const ASYNC_SUBAGENT_MAX_LIST_ITEMS = 32;

export const ASYNC_SUBAGENT_SUPPORTED_AGENTS = [
  "agy-cli",
  "antigravity",
  "codex",
  "claude",
  "claude-code",
] as const;
export type AsyncSubagentSupportedAgent = (typeof ASYNC_SUBAGENT_SUPPORTED_AGENTS)[number];

export const ASYNC_SUBAGENT_PERMISSION_MODES = [
  "unrestricted_explicit",
  "workspace_write",
  "read_only",
] as const;
export type AsyncSubagentPermissionMode = (typeof ASYNC_SUBAGENT_PERMISSION_MODES)[number];

export const ASYNC_SUBAGENT_CALLBACK_MODES = ["auto_wake", "passive"] as const;
export type AsyncSubagentCallbackMode = (typeof ASYNC_SUBAGENT_CALLBACK_MODES)[number];

export const ASYNC_SUBAGENT_CALLBACK_STATES = ["pending", "delivered", "skipped"] as const;
export type AsyncSubagentCallbackState = (typeof ASYNC_SUBAGENT_CALLBACK_STATES)[number];

export const ASYNC_SUBAGENT_CHILD_TERMINAL_STATUSES = [
  "completed",
  "failed",
  "cancelled",
  "timed_out",
] as const;
export type AsyncSubagentChildTerminalStatus =
  (typeof ASYNC_SUBAGENT_CHILD_TERMINAL_STATUSES)[number];

export const ASYNC_SUBAGENT_DISPLAY_STATUSES = [
  "queued",
  "running",
  "completed",
  "failed",
  "cancelled",
  "timed_out",
] as const;
export type AsyncSubagentDisplayStatus = (typeof ASYNC_SUBAGENT_DISPLAY_STATUSES)[number];

export const ASYNC_SUBAGENT_PARENT_STATUSES = ["idle", "busy", "closed", "missing"] as const;
export type AsyncSubagentParentStatus = (typeof ASYNC_SUBAGENT_PARENT_STATUSES)[number];

export const ASYNC_SUBAGENT_CALLBACK_SKIP_REASONS = [
  "passive_mode",
  "parent_unavailable",
] as const;
export type AsyncSubagentCallbackSkipReason =
  (typeof ASYNC_SUBAGENT_CALLBACK_SKIP_REASONS)[number];

const OPAQUE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/;
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
const SUPPORTED_AGENT_SET = new Set<string>(ASYNC_SUBAGENT_SUPPORTED_AGENTS);
const PERMISSION_MODE_SET = new Set<string>(ASYNC_SUBAGENT_PERMISSION_MODES);
const CALLBACK_MODE_SET = new Set<string>(ASYNC_SUBAGENT_CALLBACK_MODES);
const CALLBACK_STATE_SET = new Set<string>(ASYNC_SUBAGENT_CALLBACK_STATES);
const PARENT_STATUS_SET = new Set<string>(ASYNC_SUBAGENT_PARENT_STATUSES);

function requireOpaqueId(value: unknown, label: string): string {
  const text = requireNonEmptyString(value, label);
  if (!OPAQUE_ID_RE.test(text)) {
    throw new EffectRuntimeRequestError(`${label} must be an opaque identifier`, "invalid_id");
  }
  return text;
}

function optionalOpaqueId(value: unknown, label: string): string | null {
  const text = optionalNonEmptyString(value, label);
  if (text === null) return null;
  if (!OPAQUE_ID_RE.test(text)) {
    throw new EffectRuntimeRequestError(`${label} must be an opaque identifier`, "invalid_id");
  }
  return text;
}

function requireNonNegativeInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new EffectRuntimeRequestError(`${label} must be a non-negative integer`, "invalid_request");
  }
  return value;
}

function sanitizeLineText(value: string, maxLen: number): string {
  const cleaned = value.replace(/[\x00-\x1f\x7f]+/g, " ").replace(/\s+/g, " ").trim();
  if (cleaned.length <= maxLen) return cleaned;
  return `${cleaned.slice(0, Math.max(0, maxLen - 1)).trimEnd()}…`;
}

function sanitizeBoundedText(value: string, maxLen: number): string {
  const cleaned = value.replace(/\x00/g, "").replace(/\r\n/g, "\n").trim();
  if (cleaned.length <= maxLen) return cleaned;
  return `${cleaned.slice(0, Math.max(0, maxLen - 14)).trimEnd()}\n…[truncated]`;
}

function normalizeCallbackMode(value: unknown): AsyncSubagentCallbackMode {
  if (value === undefined || value === null || value === "") return "auto_wake";
  if (typeof value !== "string" || !CALLBACK_MODE_SET.has(value)) {
    throw new EffectRuntimeRequestError(
      "callback_mode must be auto_wake or passive",
      "invalid_callback_mode",
    );
  }
  return value as AsyncSubagentCallbackMode;
}

function normalizeTerminalStatus(value: unknown): AsyncSubagentChildTerminalStatus {
  if (value === "interrupted" || value === "cancelled") return "cancelled";
  if (value === "completed" || value === "failed" || value === "timed_out") return value;
  throw new EffectRuntimeRequestError(
    "child_status must be completed, failed, cancelled, or timed_out",
    "invalid_child_status",
  );
}

function deriveDisplayStatus(
  sessionStatus: string | undefined,
  activeTurnId: string | null,
  turnStatus: string | undefined,
  turnErrorCode: string | null,
): AsyncSubagentDisplayStatus {
  if (turnStatus === "queued") return "queued";
  if (turnStatus === "starting" || turnStatus === "running" || turnStatus === "completing" || turnStatus === "interrupting") {
    return "running";
  }
  if (turnStatus === "completed") return "completed";
  if (turnStatus === "interrupted" || turnStatus === "cancelled") return "cancelled";
  if (turnStatus === "timed_out") return "timed_out";
  if (turnStatus === "failed") {
    return turnErrorCode === "timed_out" ? "timed_out" : "failed";
  }
  if (activeTurnId) return "running";
  if (sessionStatus === "closed") return "cancelled";
  if (sessionStatus === "stale" || sessionStatus === "error") return "failed";
  return "completed";
}

function isActiveDisplayStatus(status: AsyncSubagentDisplayStatus): boolean {
  return status === "running" || status === "queued";
}

function parseTimestampMs(value: unknown): number {
  if (typeof value !== "string" || !value.trim()) return 0;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : 0;
}

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export interface AsyncSubagentMeta {
  schema_version: typeof ASYNC_SUBAGENT_META_SCHEMA_VERSION;
  parent_session_id: string;
  parent_turn_id: string | null;
  role: string;
  depth: number;
  permission_mode: AsyncSubagentPermissionMode;
  callback_mode: AsyncSubagentCallbackMode;
  callback_state: AsyncSubagentCallbackState;
  callback_reason: string | null;
  callback_turn_id: string | null;
  delivered_at: string | null;
}

export interface AsyncSubagentSpawnPlan {
  schema_version: typeof ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION;
  child_id: string;
  child_channel_id: string;
  depth: number;
  role: string;
  prompt: string;
  agent_id: AsyncSubagentSupportedAgent;
  permission_mode: AsyncSubagentPermissionMode;
  model: string | null;
  reasoning_effort: string | null;
  workspace_path: string | null;
  callback_mode: AsyncSubagentCallbackMode;
  async_subagent_meta: AsyncSubagentMeta;
}

export function evaluateAsyncSubagentSpawnPlan(params: JsonObject): AsyncSubagentSpawnPlan {
  const input = requireJsonObject(params, "async_subagent.spawn.plan params");
  const parentSessionId = requireOpaqueId(input.parent_session_id, "parent_session_id");
  const parentTurnId = optionalOpaqueId(input.parent_turn_id, "parent_turn_id");
  optionalOpaqueId(input.goal_id, "goal_id");

  const parentDepth = requireNonNegativeInt(input.parent_depth ?? 0, "parent_depth");
  if (parentDepth >= ASYNC_SUBAGENT_MAX_DEPTH) {
    throw new EffectRuntimeRequestError(
      `Async subagent max depth (${ASYNC_SUBAGENT_MAX_DEPTH}) exceeded`,
      "max_depth_exceeded",
    );
  }

  const activeChildCount = requireNonNegativeInt(
    input.active_child_count ?? 0,
    "active_child_count",
  );
  if (activeChildCount >= ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN) {
    throw new EffectRuntimeRequestError(
      `Async subagent max concurrent children (${ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN}) exceeded`,
      "max_active_children_exceeded",
    );
  }

  const globalActiveChildCount = requireNonNegativeInt(
    input.global_active_child_count ?? 0,
    "global_active_child_count",
  );
  if (globalActiveChildCount >= ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN) {
    throw new EffectRuntimeRequestError(
      `Async subagent global active limit (${ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN}) exceeded`,
      "max_global_active_children_exceeded",
    );
  }

  const rawParentPermission = optionalNonEmptyString(
    input.parent_permission_mode,
    "parent_permission_mode",
  );
  let permissionMode: AsyncSubagentPermissionMode = "read_only";
  if (rawParentPermission !== null) {
    if (!PERMISSION_MODE_SET.has(rawParentPermission)) {
      throw new EffectRuntimeRequestError(
        `Unsupported parent_permission_mode: ${rawParentPermission}`,
        "invalid_permission_mode",
      );
    }
    permissionMode = rawParentPermission as AsyncSubagentPermissionMode;
  }

  const rawRole = requireNonEmptyString(input.role, "role").trim();
  if (rawRole.length > ASYNC_SUBAGENT_MAX_ROLE_LENGTH || CONTROL_CHAR_RE.test(rawRole)) {
    throw new EffectRuntimeRequestError(
      `role must be 1..${ASYNC_SUBAGENT_MAX_ROLE_LENGTH} printable characters`,
      "invalid_role",
    );
  }

  const rawPrompt = typeof input.prompt === "string" ? input.prompt.trim() : "";
  if (!rawPrompt || rawPrompt.length > ASYNC_SUBAGENT_MAX_PROMPT_LENGTH || rawPrompt.includes("\x00")) {
    throw new EffectRuntimeRequestError(
      `prompt must be 1..${ASYNC_SUBAGENT_MAX_PROMPT_LENGTH} characters without NUL bytes`,
      "invalid_prompt",
    );
  }

  const requestedAgent = optionalNonEmptyString(input.agent_id, "agent_id");
  const parentAgent = optionalNonEmptyString(input.parent_agent_id, "parent_agent_id");
  const agentId = (requestedAgent ?? parentAgent ?? "").trim();
  if (!SUPPORTED_AGENT_SET.has(agentId)) {
    throw new EffectRuntimeRequestError(
      `Unsupported async subagent agent_id: ${agentId || "<empty>"}`,
      "unsupported_agent",
    );
  }

  const rawModel = optionalNonEmptyString(input.model, "model");
  if (rawModel !== null && (rawModel.length > ASYNC_SUBAGENT_MAX_MODEL_LENGTH || CONTROL_CHAR_RE.test(rawModel))) {
    throw new EffectRuntimeRequestError(
      `model must be 1..${ASYNC_SUBAGENT_MAX_MODEL_LENGTH} printable characters`,
      "invalid_model",
    );
  }

  const rawEffort = optionalNonEmptyString(input.reasoning_effort, "reasoning_effort");
  if (rawEffort !== null && (rawEffort.length > ASYNC_SUBAGENT_MAX_EFFORT_LENGTH || CONTROL_CHAR_RE.test(rawEffort))) {
    throw new EffectRuntimeRequestError(
      `reasoning_effort must be 1..${ASYNC_SUBAGENT_MAX_EFFORT_LENGTH} printable characters`,
      "invalid_reasoning_effort",
    );
  }

  const rawWorkspace = optionalNonEmptyString(input.workspace_path, "workspace_path");
  if (rawWorkspace !== null && rawWorkspace.includes("\x00")) {
    throw new EffectRuntimeRequestError("workspace_path contains invalid bytes", "invalid_workspace_path");
  }

  const callbackMode = normalizeCallbackMode(input.callback_mode);
  const childId = optionalOpaqueId(input.child_id, "child_id") ?? randomUUID().replace(/-/g, "");
  const depth = parentDepth + 1;

  return {
    schema_version: ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION,
    child_id: childId,
    child_channel_id: `subagent.${childId}`,
    depth,
    role: rawRole,
    prompt: rawPrompt,
    agent_id: agentId as AsyncSubagentSupportedAgent,
    permission_mode: permissionMode,
    model: rawModel ?? null,
    reasoning_effort: rawEffort ?? null,
    workspace_path: rawWorkspace ?? null,
    callback_mode: callbackMode,
    async_subagent_meta: {
      schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
      parent_session_id: parentSessionId,
      parent_turn_id: parentTurnId,
      role: rawRole,
      depth,
      permission_mode: permissionMode,
      callback_mode: callbackMode,
      callback_state: "pending",
      callback_reason: null,
      callback_turn_id: null,
      delivered_at: null,
    },
  };
}

export type AsyncSubagentCallbackPlan =
  | {
      action: "noop_already_settled";
      callback_state: "delivered" | "skipped";
    }
  | {
      action: "skip";
      reason: AsyncSubagentCallbackSkipReason;
    }
  | {
      action: "deliver";
      callback_id: string;
      client_ingress_id: string;
      delivery_mode: "enqueue" | "start_immediately";
      message: string;
    };

export function evaluateAsyncSubagentCallbackPlan(params: JsonObject): AsyncSubagentCallbackPlan {
  const input = requireJsonObject(params, "async_subagent.callback.plan params");
  const childSessionId = requireOpaqueId(input.child_session_id, "child_session_id");
  const childTurnId = requireOpaqueId(input.child_turn_id, "child_turn_id");
  requireOpaqueId(input.parent_session_id, "parent_session_id");

  const existingStateRaw = optionalNonEmptyString(
    input.existing_callback_state,
    "existing_callback_state",
  );
  if (existingStateRaw !== null && !CALLBACK_STATE_SET.has(existingStateRaw)) {
    throw new EffectRuntimeRequestError(
      `Unsupported existing_callback_state: ${existingStateRaw}`,
      "invalid_callback_state",
    );
  }
  if (existingStateRaw === "delivered" || existingStateRaw === "skipped") {
    return { action: "noop_already_settled", callback_state: existingStateRaw };
  }

  const callbackMode = normalizeCallbackMode(input.callback_mode);
  if (callbackMode === "passive") {
    return { action: "skip", reason: "passive_mode" };
  }

  const parentStatusRaw = requireNonEmptyString(input.parent_status, "parent_status");
  if (!PARENT_STATUS_SET.has(parentStatusRaw)) {
    throw new EffectRuntimeRequestError(
      `Unsupported parent_status: ${parentStatusRaw}`,
      "invalid_parent_status",
    );
  }
  const parentStatus = parentStatusRaw as AsyncSubagentParentStatus;
  if (parentStatus === "closed" || parentStatus === "missing") {
    return { action: "skip", reason: "parent_unavailable" };
  }

  const childStatus = normalizeTerminalStatus(input.child_status);
  const role = sanitizeLineText(
    typeof input.role === "string" && input.role.trim() ? input.role : "Subagent",
    ASYNC_SUBAGENT_MAX_ROLE_LENGTH,
  );
  const agentId = sanitizeLineText(
    typeof input.agent_id === "string" && input.agent_id.trim() ? input.agent_id : "unknown",
    80,
  );
  const model = typeof input.model === "string" && input.model.trim()
    ? sanitizeLineText(input.model, ASYNC_SUBAGENT_MAX_MODEL_LENGTH)
    : null;
  const errorCode = typeof input.error_code === "string" && input.error_code.trim()
    ? sanitizeLineText(input.error_code, 80)
    : null;

  const headerLines = [
    "[LoopX Subagent Result]",
    `Role: ${role}`,
    `Session: ${childSessionId}`,
    `Agent: ${model ? `${agentId} (${model})` : agentId}`,
    `Status: ${childStatus}`,
    ...(errorCode ? [`Error: ${errorCode}`] : []),
    "Summary:",
  ];
  const header = headerLines.join("\n");
  const summaryBudget = Math.max(120, ASYNC_SUBAGENT_MAX_MESSAGE_CHARS - header.length - 1);
  const rawSummary = typeof input.child_summary === "string" ? input.child_summary : "";
  const summary = rawSummary.trim()
    ? sanitizeBoundedText(rawSummary, summaryBudget)
    : childStatus === "completed"
      ? "(completed with no text summary)"
      : childStatus === "cancelled"
        ? "(cancelled before producing a summary)"
        : childStatus === "timed_out"
          ? "(timed out before producing a summary)"
          : "(failed before producing a summary)";

  const message = `${header}\n${summary}`.slice(0, ASYNC_SUBAGENT_MAX_MESSAGE_CHARS);
  const callbackId = `subagent_cb_${childSessionId}_${childTurnId}`;
  return {
    action: "deliver",
    callback_id: callbackId,
    client_ingress_id: callbackId,
    delivery_mode: parentStatus === "busy" ? "enqueue" : "start_immediately",
    message,
  };
}

export interface ProjectedAsyncSubagentItem {
  child_session_id: string;
  parent_session_id: string;
  parent_turn_id: string | null;
  role: string;
  depth: number;
  agent_id: string;
  model: string | null;
  reasoning_effort: string | null;
  status: AsyncSubagentDisplayStatus;
  child_turn_id: string | null;
  error_code: string | null;
  callback_mode: AsyncSubagentCallbackMode;
  callback_state: AsyncSubagentCallbackState;
  callback_reason: string | null;
  callback_turn_id: string | null;
  delivered_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  last_activity_at: string | null;
  summary_preview: string | null;
}

export interface ProjectedAsyncSubagentList {
  ok: true;
  schema_version: typeof ASYNC_SUBAGENT_LIST_SCHEMA_VERSION;
  parent_session_id: string;
  subagents: ProjectedAsyncSubagentItem[];
  total_count: number;
  active_count: number;
  truncated: boolean;
}

export function projectAsyncSubagentList(params: JsonObject): ProjectedAsyncSubagentList {
  const input = requireJsonObject(params, "async_subagent.list.project params");
  const parentSessionId = requireOpaqueId(input.parent_session_id, "parent_session_id");
  const rawItems = Array.isArray(input.items) ? input.items : [];

  const projected: ProjectedAsyncSubagentItem[] = [];
  for (const rawEntry of rawItems) {
    const row = asRecord(rawEntry);
    const meta = asRecord(row.async_subagent);
    if (meta.parent_session_id !== parentSessionId) continue;
    const childSessionId = typeof row.session_id === "string" ? row.session_id.trim() : "";
    if (!OPAQUE_ID_RE.test(childSessionId)) continue;

    const latestTurn = asRecord(row.latest_turn);
    const activeTurnId = typeof row.active_turn_id === "string" && row.active_turn_id.trim()
      ? row.active_turn_id.trim()
      : null;
    const turnId = typeof latestTurn.turn_id === "string" && latestTurn.turn_id.trim()
      ? latestTurn.turn_id.trim()
      : activeTurnId;
    const turnStatus = typeof latestTurn.status === "string" ? latestTurn.status : undefined;
    const turnErrorCode = typeof latestTurn.error_code === "string" && latestTurn.error_code.trim()
      ? latestTurn.error_code.trim()
      : typeof row.last_error_code === "string" && row.last_error_code.trim()
        ? row.last_error_code.trim()
        : null;

    const status = deriveDisplayStatus(
      typeof row.status === "string" ? row.status : undefined,
      activeTurnId,
      turnStatus,
      turnErrorCode,
    );

    const callbackMode: AsyncSubagentCallbackMode =
      meta.callback_mode === "passive" ? "passive" : "auto_wake";
    const callbackState: AsyncSubagentCallbackState =
      meta.callback_state === "delivered" || meta.callback_state === "skipped"
        ? meta.callback_state
        : "pending";
    const rawModel =
      (typeof row.agent_model_id === "string" && row.agent_model_id.trim()) ||
      (typeof row.requested_agent_model_id === "string" && row.requested_agent_model_id.trim()) ||
      "";
    const rawEffort =
      (typeof row.agent_reasoning_effort === "string" && row.agent_reasoning_effort.trim()) ||
      (typeof row.requested_agent_reasoning_effort === "string" &&
        row.requested_agent_reasoning_effort.trim()) ||
      "";
    const rawSummary = typeof row.summary_preview === "string" ? row.summary_preview.trim() : "";

    projected.push({
      child_session_id: childSessionId,
      parent_session_id: parentSessionId,
      parent_turn_id: typeof meta.parent_turn_id === "string" ? meta.parent_turn_id : null,
      role: sanitizeLineText(
        typeof meta.role === "string" && meta.role.trim() ? meta.role : "Subagent",
        ASYNC_SUBAGENT_MAX_ROLE_LENGTH,
      ),
      depth: typeof meta.depth === "number" && Number.isInteger(meta.depth) && meta.depth >= 1
        ? meta.depth
        : 1,
      agent_id: sanitizeLineText(
        typeof row.agent_id === "string" && row.agent_id.trim() ? row.agent_id : "unknown",
        80,
      ),
      model: rawModel ? sanitizeLineText(rawModel, ASYNC_SUBAGENT_MAX_MODEL_LENGTH) : null,
      reasoning_effort: rawEffort ? sanitizeLineText(rawEffort, ASYNC_SUBAGENT_MAX_EFFORT_LENGTH) : null,
      status,
      child_turn_id: turnId,
      error_code: status === "failed" || status === "timed_out" ? turnErrorCode : null,
      callback_mode: callbackMode,
      callback_state: callbackState,
      callback_reason: typeof meta.callback_reason === "string" ? meta.callback_reason : null,
      callback_turn_id: typeof meta.callback_turn_id === "string" ? meta.callback_turn_id : null,
      delivered_at: typeof meta.delivered_at === "string" ? meta.delivered_at : null,
      created_at: typeof row.created_at === "string" ? row.created_at : null,
      updated_at: typeof row.updated_at === "string" ? row.updated_at : null,
      last_activity_at: typeof row.last_activity_at === "string" ? row.last_activity_at : null,
      summary_preview: rawSummary ? sanitizeBoundedText(rawSummary, 240) : null,
    });
  }

  projected.sort((a, b) => {
    const aActive = isActiveDisplayStatus(a.status) ? 0 : 1;
    const bActive = isActiveDisplayStatus(b.status) ? 0 : 1;
    if (aActive !== bActive) return aActive - bActive;
    const timeDiff =
      parseTimestampMs(b.last_activity_at ?? b.updated_at ?? b.created_at) -
      parseTimestampMs(a.last_activity_at ?? a.updated_at ?? a.created_at);
    if (timeDiff !== 0) return timeDiff;
    return b.child_session_id.localeCompare(a.child_session_id);
  });

  const activeCount = projected.filter((item) => isActiveDisplayStatus(item.status)).length;
  const totalCount = projected.length;
  const items = projected.slice(0, ASYNC_SUBAGENT_MAX_LIST_ITEMS);
  return {
    ok: true,
    schema_version: ASYNC_SUBAGENT_LIST_SCHEMA_VERSION,
    parent_session_id: parentSessionId,
    subagents: items,
    total_count: totalCount,
    active_count: activeCount,
    truncated: totalCount > items.length,
  };
}
