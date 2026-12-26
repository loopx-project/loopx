import { randomUUID } from "node:crypto";
import { isAbsolute } from "node:path";
import { PROVIDER_TOKEN_SHAPE_SOURCE } from "../chat/chat_activity.ts";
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
export const ASYNC_SUBAGENT_MAX_WORKSPACE_PATH_LENGTH = 4_096;
export const ASYNC_SUBAGENT_MAX_DELIVERED_AT_LENGTH = 64;
export const ASYNC_SUBAGENT_MAX_SETTLED_TURNS = 64;
export const SUBAGENT_TOKEN_REDACTED = "[REDACTED_SUBAGENT_TOKEN]" as const;
const SUBAGENT_SECRET_REDACTED = "[REDACTED_SECRET]" as const;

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

export const ASYNC_SUBAGENT_META_ALLOWED_KEYS = [
  "schema_version",
  "parent_session_id",
  "parent_turn_id",
  "role",
  "depth",
  "permission_mode",
  "callback_mode",
  "callback_state",
  "callback_reason",
  "callback_turn_id",
  "delivered_at",
  "workspace_path",
  "requested_agent_id",
  "callback_summary",
  "callback_summary_turn_id",
  "callback_revision",
  "settled_callback_turn_ids",
  "settled_callback_watermark",
] as const;

export const ASYNC_SUBAGENT_CALLBACK_MUTABLE_KEYS = [
  "callback_state",
  "callback_reason",
  "callback_turn_id",
  "delivered_at",
  "callback_summary",
  "callback_summary_turn_id",
] as const;

export const ASYNC_SUBAGENT_PUBLIC_META_KEYS = [
  "schema_version",
  "role",
  "depth",
  "callback_mode",
  "callback_state",
  "callback_reason",
  "callback_turn_id",
  "delivered_at",
] as const;

const OPAQUE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/;
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
const SUBAGENT_KEY_ASSIGNMENT_RE =
  /(\b(?:LOOPX_SUBAGENT_TOKEN|X-LoopX-Subagent-Token)(?:\\?["'])?[ \t]*[=:][ \t]*)(?:(\\"|["'`])[^"'`\\\r\n]+(\2|$)|\[REDACTED_SUBAGENT_TOKEN\](?=[\s"'`,;}\]\r\n\\]|$)|(?:bearer[ \t]+)?[^\s"'`,;}\]\r\n\\]+)/gi;
const SUBAGENT_TOKEN_CANDIDATE_RE =
  /(?<![A-Za-z0-9_-])(e[w-z0-9_-][A-Za-z0-9_-]{18,4094})\.([A-Za-z0-9_-]{1,512})(?![A-Za-z0-9_-])/g;
const SUBAGENT_BEARER_RE =
  /\b(authorization[ \t]*:[ \t]*(?:bearer|basic)[ \t]+|bearer[ \t]+)[A-Za-z0-9._~+/=-]{16,}/gi;
const SUBAGENT_PROVIDER_TOKEN_RE = new RegExp(`(?:${PROVIDER_TOKEN_SHAPE_SOURCE})`, "gi");
const SUPPORTED_AGENT_SET = new Set<string>(ASYNC_SUBAGENT_SUPPORTED_AGENTS);
const PERMISSION_MODE_SET = new Set<string>(ASYNC_SUBAGENT_PERMISSION_MODES);
const CALLBACK_MODE_SET = new Set<string>(ASYNC_SUBAGENT_CALLBACK_MODES);
const CALLBACK_STATE_SET = new Set<string>(ASYNC_SUBAGENT_CALLBACK_STATES);
const CALLBACK_SKIP_REASON_SET = new Set<string>(ASYNC_SUBAGENT_CALLBACK_SKIP_REASONS);
const PARENT_STATUS_SET = new Set<string>(ASYNC_SUBAGENT_PARENT_STATUSES);
const META_ALLOWED_KEY_SET = new Set<string>(ASYNC_SUBAGENT_META_ALLOWED_KEYS);
export const ASYNC_SUBAGENT_CALLBACK_MUTABLE_KEY_SET = new Set<string>(
  ASYNC_SUBAGENT_CALLBACK_MUTABLE_KEYS,
);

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

function sliceUtf16Safe(value: string, maxUnits: number): string {
  if (maxUnits <= 0) return "";
  if (value.length <= maxUnits) return value;
  let end = maxUnits;
  const last = value.charCodeAt(end - 1);
  if (last >= 0xd800 && last <= 0xdbff) {
    end -= 1;
  }
  return value.slice(0, end);
}

function sanitizeLineText(value: string, maxLen: number): string {
  const cleaned = value.replace(/[\x00-\x1f\x7f]+/g, " ").replace(/\s+/g, " ").trim();
  if (cleaned.length <= maxLen) return cleaned;
  return `${sliceUtf16Safe(cleaned, Math.max(0, maxLen - 1)).trimEnd()}…`;
}

function sanitizeBoundedText(value: string, maxLen: number): string {
  const cleaned = value.replace(/\x00/g, "").replace(/\r\n/g, "\n").trim();
  if (cleaned.length <= maxLen) return cleaned;
  return `${sliceUtf16Safe(cleaned, Math.max(0, maxLen - 14)).trimEnd()}\n…[truncated]`;
}

function normalizeRedactedTokens(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const unique = new Set<string>();
  for (const entry of raw) {
    if (typeof entry !== "string") continue;
    const trimmed = entry.trim();
    if (trimmed.length >= 8) unique.add(trimmed);
  }
  return [...unique].sort((a, b) => b.length - a.length);
}

function isLoopxSubagentCapabilityPayload(payloadB64: string): boolean {
  if (payloadB64.length % 4 === 1) return false;
  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(payloadB64, "base64url").toString("utf8"));
  } catch {
    return false;
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return false;
  }
  const obj = parsed as Record<string, unknown>;
  return (
    obj.v === 1 &&
    (obj.scope === "session" || obj.scope === "owner") &&
    typeof obj.sid === "string" &&
    OPAQUE_ID_RE.test(obj.sid)
  );
}

/** Redact LoopX subagent capability tokens and high-confidence credentials before truncation or persistence. */
export function redactSubagentSecrets(value: string, extraTokens?: readonly string[]): string {
  let result = value.replace(/\x00/g, "");
  if (extraTokens && extraTokens.length > 0) {
    for (const token of extraTokens) {
      if (token.length >= 8 && result.includes(token)) {
        result = result.replaceAll(token, SUBAGENT_TOKEN_REDACTED);
      }
    }
  }
  result = result.replace(
    SUBAGENT_KEY_ASSIGNMENT_RE,
    (_match, prefix: string, openQuote?: string, closeQuote?: string) =>
      `${prefix}${openQuote ?? ""}${SUBAGENT_TOKEN_REDACTED}${openQuote ? closeQuote ?? "" : ""}`,
  );
  result = result.replace(
    SUBAGENT_TOKEN_CANDIDATE_RE,
    (match, payloadB64: string) =>
      isLoopxSubagentCapabilityPayload(payloadB64) ? SUBAGENT_TOKEN_REDACTED : match,
  );
  result = result.replace(
    SUBAGENT_BEARER_RE,
    (_match, prefix: string) => `${prefix}${SUBAGENT_SECRET_REDACTED}`,
  );
  result = result.replace(SUBAGENT_PROVIDER_TOKEN_RE, SUBAGENT_SECRET_REDACTED);
  return result;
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
  callback_reason: AsyncSubagentCallbackSkipReason | null;
  callback_turn_id: string | null;
  delivered_at: string | null;
  workspace_path?: string;
  requested_agent_id?: AsyncSubagentSupportedAgent;
  callback_summary?: string;
  callback_summary_turn_id?: string | null;
  callback_revision?: number;
  settled_callback_turn_ids?: string[];
  settled_callback_watermark?: string | null;
}

export function validateAsyncSubagentMeta(raw: unknown): AsyncSubagentMeta {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    throw new EffectRuntimeRequestError("async_subagent must be an object", "invalid_request");
  }
  const obj = raw as Record<string, unknown>;
  const unknownKeys = Object.keys(obj)
    .filter((key) => !META_ALLOWED_KEY_SET.has(key))
    .sort();
  if (unknownKeys.length > 0) {
    throw new EffectRuntimeRequestError(
      `unsupported async_subagent fields: [${unknownKeys.join(", ")}]`,
      "invalid_request",
    );
  }
  if (obj.schema_version !== ASYNC_SUBAGENT_META_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      `async_subagent.schema_version must be ${ASYNC_SUBAGENT_META_SCHEMA_VERSION}`,
      "invalid_request",
    );
  }
  const parentSessionId = requireOpaqueId(obj.parent_session_id, "async_subagent.parent_session_id");
  const parentTurnId =
    obj.parent_turn_id === undefined || obj.parent_turn_id === null
      ? null
      : requireOpaqueId(obj.parent_turn_id, "async_subagent.parent_turn_id");
  const roleRaw = requireNonEmptyString(obj.role, "async_subagent.role").trim();
  if (roleRaw.length > ASYNC_SUBAGENT_MAX_ROLE_LENGTH || CONTROL_CHAR_RE.test(roleRaw)) {
    throw new EffectRuntimeRequestError(
      `async_subagent.role must be 1..${ASYNC_SUBAGENT_MAX_ROLE_LENGTH} printable characters`,
      "invalid_role",
    );
  }
  if (
    typeof obj.depth !== "number" ||
    !Number.isInteger(obj.depth) ||
    obj.depth < 1 ||
    obj.depth > ASYNC_SUBAGENT_MAX_DEPTH
  ) {
    throw new EffectRuntimeRequestError(
      `async_subagent.depth must be an integer between 1 and ${ASYNC_SUBAGENT_MAX_DEPTH}`,
      "invalid_request",
    );
  }
  let permissionMode: AsyncSubagentPermissionMode = "read_only";
  if (obj.permission_mode !== undefined) {
    if (typeof obj.permission_mode !== "string" || !PERMISSION_MODE_SET.has(obj.permission_mode)) {
      throw new EffectRuntimeRequestError(
        "async_subagent.permission_mode is invalid",
        "invalid_permission_mode",
      );
    }
    permissionMode = obj.permission_mode as AsyncSubagentPermissionMode;
  }
  if (typeof obj.callback_mode !== "string" || !CALLBACK_MODE_SET.has(obj.callback_mode)) {
    throw new EffectRuntimeRequestError(
      "async_subagent.callback_mode must be auto_wake or passive",
      "invalid_callback_mode",
    );
  }
  if (typeof obj.callback_state !== "string" || !CALLBACK_STATE_SET.has(obj.callback_state)) {
    throw new EffectRuntimeRequestError(
      "async_subagent.callback_state must be pending, delivered, or skipped",
      "invalid_callback_state",
    );
  }
  let callbackReason: AsyncSubagentCallbackSkipReason | null = null;
  if (obj.callback_reason !== undefined && obj.callback_reason !== null) {
    if (typeof obj.callback_reason !== "string" || !CALLBACK_SKIP_REASON_SET.has(obj.callback_reason)) {
      throw new EffectRuntimeRequestError(
        "async_subagent.callback_reason is invalid",
        "invalid_request",
      );
    }
    callbackReason = obj.callback_reason as AsyncSubagentCallbackSkipReason;
  }
  const callbackTurnId =
    obj.callback_turn_id === undefined || obj.callback_turn_id === null
      ? null
      : requireOpaqueId(obj.callback_turn_id, "async_subagent.callback_turn_id");
  let deliveredAt: string | null = null;
  if (obj.delivered_at !== undefined && obj.delivered_at !== null) {
    if (
      typeof obj.delivered_at !== "string" ||
      !obj.delivered_at.trim() ||
      obj.delivered_at.length > ASYNC_SUBAGENT_MAX_DELIVERED_AT_LENGTH ||
      CONTROL_CHAR_RE.test(obj.delivered_at)
    ) {
      throw new EffectRuntimeRequestError(
        "async_subagent.delivered_at must be a bounded printable string or null",
        "invalid_request",
      );
    }
    deliveredAt = obj.delivered_at.trim();
  }
  const out: AsyncSubagentMeta = {
    schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
    parent_session_id: parentSessionId,
    parent_turn_id: parentTurnId,
    role: roleRaw,
    depth: obj.depth,
    permission_mode: permissionMode,
    callback_mode: obj.callback_mode as AsyncSubagentCallbackMode,
    callback_state: obj.callback_state as AsyncSubagentCallbackState,
    callback_reason: callbackReason,
    callback_turn_id: callbackTurnId,
    delivered_at: deliveredAt,
  };
  if (obj.workspace_path !== undefined) {
    if (
      typeof obj.workspace_path !== "string" ||
      !obj.workspace_path.trim() ||
      obj.workspace_path.length > ASYNC_SUBAGENT_MAX_WORKSPACE_PATH_LENGTH ||
      obj.workspace_path.includes("\x00") ||
      !isAbsolute(obj.workspace_path.trim())
    ) {
      throw new EffectRuntimeRequestError(
        "async_subagent.workspace_path must be a bounded absolute path",
        "invalid_workspace_path",
      );
    }
    out.workspace_path = obj.workspace_path.trim();
  }
  if (obj.requested_agent_id !== undefined) {
    if (typeof obj.requested_agent_id !== "string" || !SUPPORTED_AGENT_SET.has(obj.requested_agent_id)) {
      throw new EffectRuntimeRequestError(
        "async_subagent.requested_agent_id is unsupported",
        "unsupported_agent",
      );
    }
    out.requested_agent_id = obj.requested_agent_id as AsyncSubagentSupportedAgent;
  }
  if (obj.callback_summary !== undefined) {
    if (
      typeof obj.callback_summary !== "string" ||
      obj.callback_summary.includes("\x00") ||
      obj.callback_summary.length > ASYNC_SUBAGENT_MAX_MESSAGE_CHARS
    ) {
      throw new EffectRuntimeRequestError(
        "async_subagent.callback_summary must be a bounded string without NUL bytes",
        "invalid_request",
      );
    }
    out.callback_summary = obj.callback_summary;
  }
  if (obj.callback_summary_turn_id !== undefined) {
    out.callback_summary_turn_id =
      obj.callback_summary_turn_id === null
        ? null
        : requireOpaqueId(obj.callback_summary_turn_id, "async_subagent.callback_summary_turn_id");
  }
  if (obj.callback_revision !== undefined) {
    if (typeof obj.callback_revision !== "number" || !Number.isSafeInteger(obj.callback_revision) || obj.callback_revision < 0) {
      throw new EffectRuntimeRequestError(
        "async_subagent.callback_revision must be a non-negative integer",
        "invalid_request",
      );
    }
    out.callback_revision = obj.callback_revision;
  }
  if (obj.settled_callback_turn_ids !== undefined) {
    if (
      !Array.isArray(obj.settled_callback_turn_ids) ||
      obj.settled_callback_turn_ids.length > ASYNC_SUBAGENT_MAX_SETTLED_TURNS
    ) {
      throw new EffectRuntimeRequestError(
        `async_subagent.settled_callback_turn_ids must be an array of at most ${ASYNC_SUBAGENT_MAX_SETTLED_TURNS} IDs`,
        "invalid_request",
      );
    }
    const seen = new Set<string>();
    const settled: string[] = [];
    for (const entry of obj.settled_callback_turn_ids) {
      const id = requireOpaqueId(entry, "async_subagent.settled_callback_turn_ids[]");
      if (!seen.has(id)) {
        seen.add(id);
        settled.push(id);
      }
    }
    out.settled_callback_turn_ids = settled;
  }
  if (obj.settled_callback_watermark !== undefined) {
    if (obj.settled_callback_watermark === null) {
      out.settled_callback_watermark = null;
    } else if (
      typeof obj.settled_callback_watermark === "string" &&
      obj.settled_callback_watermark.length <= 256 &&
      !CONTROL_CHAR_RE.test(obj.settled_callback_watermark) &&
      obj.settled_callback_watermark.includes("|")
    ) {
      const sepIdx = obj.settled_callback_watermark.lastIndexOf("|");
      const wmTurnId = obj.settled_callback_watermark.slice(sepIdx + 1);
      if (!OPAQUE_ID_RE.test(wmTurnId)) {
        throw new EffectRuntimeRequestError(
          "async_subagent.settled_callback_watermark has an invalid turn id",
          "invalid_request",
        );
      }
      out.settled_callback_watermark = obj.settled_callback_watermark;
    } else {
      throw new EffectRuntimeRequestError(
        "async_subagent.settled_callback_watermark must be '<timestamp>|<turn_id>' or null",
        "invalid_request",
      );
    }
  }
  return out;
}

/** Strict allowlist projection for public session responses (no internal paths, summaries, parent/agent/permission internals). */
export function projectPublicAsyncSubagentMeta(raw: unknown): JsonObject | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  const role =
    typeof obj.role === "string" && obj.role.trim()
      ? sanitizeLineText(obj.role, ASYNC_SUBAGENT_MAX_ROLE_LENGTH)
      : "Subagent";
  const depth =
    typeof obj.depth === "number" && Number.isInteger(obj.depth) && obj.depth >= 1
      ? Math.min(obj.depth, ASYNC_SUBAGENT_MAX_DEPTH)
      : 1;
  const callbackMode: AsyncSubagentCallbackMode =
    obj.callback_mode === "passive" ? "passive" : "auto_wake";
  const callbackState: AsyncSubagentCallbackState =
    obj.callback_state === "delivered" || obj.callback_state === "skipped"
      ? obj.callback_state
      : "pending";
  const callbackReason: AsyncSubagentCallbackSkipReason | null =
    typeof obj.callback_reason === "string" && CALLBACK_SKIP_REASON_SET.has(obj.callback_reason)
      ? (obj.callback_reason as AsyncSubagentCallbackSkipReason)
      : null;
  const callbackTurnId =
    typeof obj.callback_turn_id === "string" && OPAQUE_ID_RE.test(obj.callback_turn_id.trim())
      ? obj.callback_turn_id.trim()
      : null;
  const deliveredAt =
    typeof obj.delivered_at === "string" &&
    obj.delivered_at.trim() &&
    obj.delivered_at.length <= ASYNC_SUBAGENT_MAX_DELIVERED_AT_LENGTH &&
    !CONTROL_CHAR_RE.test(obj.delivered_at)
      ? obj.delivered_at.trim()
      : null;
  return {
    schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
    role,
    depth,
    callback_mode: callbackMode,
    callback_state: callbackState,
    callback_reason: callbackReason,
    callback_turn_id: callbackTurnId,
    delivered_at: deliveredAt,
  };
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
      callback_revision: 0,
      settled_callback_turn_ids: [],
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
      callback_summary: string;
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
  const hasPerTurnFlag = typeof input.turn_already_settled === "boolean";
  if (hasPerTurnFlag) {
    if (input.turn_already_settled === true) {
      return {
        action: "noop_already_settled",
        callback_state: existingStateRaw === "skipped" ? "skipped" : "delivered",
      };
    }
  } else if (existingStateRaw === "delivered" || existingStateRaw === "skipped") {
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
  const redactedTokens = normalizeRedactedTokens(input.redacted_tokens);
  const role = sanitizeLineText(
    redactSubagentSecrets(
      typeof input.role === "string" && input.role.trim() ? input.role : "Subagent",
      redactedTokens,
    ),
    ASYNC_SUBAGENT_MAX_ROLE_LENGTH,
  );
  const agentId = sanitizeLineText(
    redactSubagentSecrets(
      typeof input.agent_id === "string" && input.agent_id.trim() ? input.agent_id : "unknown",
      redactedTokens,
    ),
    80,
  );
  const model = typeof input.model === "string" && input.model.trim()
    ? sanitizeLineText(redactSubagentSecrets(input.model, redactedTokens), ASYNC_SUBAGENT_MAX_MODEL_LENGTH)
    : null;
  const errorCode = typeof input.error_code === "string" && input.error_code.trim()
    ? sanitizeLineText(redactSubagentSecrets(input.error_code, redactedTokens), 80)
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
    ? sanitizeBoundedText(redactSubagentSecrets(rawSummary, redactedTokens), summaryBudget)
    : childStatus === "completed"
      ? "(completed with no text summary)"
      : childStatus === "cancelled"
        ? "(cancelled before producing a summary)"
        : childStatus === "timed_out"
          ? "(timed out before producing a summary)"
          : "(failed before producing a summary)";

  const message = sliceUtf16Safe(`${header}\n${summary}`, ASYNC_SUBAGENT_MAX_MESSAGE_CHARS);
  const callbackId = `subagent_cb_${childSessionId}_${childTurnId}`;
  return {
    action: "deliver",
    callback_id: callbackId,
    client_ingress_id: callbackId,
    delivery_mode: parentStatus === "busy" ? "enqueue" : "start_immediately",
    callback_summary: summary,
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

/** Redact capability tokens/secrets from raw child transcript text. */
export function redactAsyncSubagentText(params: JsonObject): { texts: string[] } {
  const input = requireJsonObject(params, "async_subagent.redact_text params");
  const rawTexts = Array.isArray(input.texts) ? input.texts : [];
  const redactedTokens = normalizeRedactedTokens(input.redacted_tokens);
  const texts = rawTexts
    .filter((value): value is string => typeof value === "string")
    .map(value => redactSubagentSecrets(value, redactedTokens));
  return { texts };
}

export function projectAsyncSubagentList(params: JsonObject): ProjectedAsyncSubagentList {
  const input = requireJsonObject(params, "async_subagent.list.project params");
  const parentSessionId = requireOpaqueId(input.parent_session_id, "parent_session_id");
  const rawItems = Array.isArray(input.items) ? input.items : [];
  const redactedTokens = normalizeRedactedTokens(input.redacted_tokens);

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
        redactSubagentSecrets(
          typeof meta.role === "string" && meta.role.trim() ? meta.role : "Subagent",
          redactedTokens,
        ),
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
      summary_preview: rawSummary
        ? sanitizeBoundedText(redactSubagentSecrets(rawSummary, redactedTokens), 240)
        : null,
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
