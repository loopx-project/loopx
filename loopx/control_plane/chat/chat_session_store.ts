import { createHash, randomUUID } from "node:crypto";
import {
  chmod,
  lstat,
  mkdir,
  mkdtemp,
  open,
  readdir,
  rename,
  rm,
} from "node:fs/promises";
import { dirname, isAbsolute, join } from "node:path";

import {
  projectConversationIdentity,
  resolveConversationScope,
  stewardConversationIdentity,
} from "../collaboration/conversation_scope.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import type { JsonObject } from "../effect_program.ts";
import type { SourceNumbers } from "../runtime_decode.ts";
import {
  CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA,
  CHAT_TURN_ACCEPTANCE_REQUEST_SCHEMA,
  planChatTurnAcceptance,
} from "../turn_driver/chat_turn_acceptance.ts";
import {
  coerceContextUsage,
  projectContextUsage,
} from "./chat_context_usage.ts";
import {
  recoverQueuedTurnInputUnlocked,
  settleExpiredQueuedTurnsUnlocked,
  failUnrecoverableQueuedTurnUnlocked,
} from "./chat_ingress_queue_store.ts";
import {
  CHAT_SESSION_MODE_ATTACHED,
  CHAT_SESSION_MODE_MANAGED,
  CHAT_SESSION_SCHEMA_VERSION,
  CHAT_TURN_SCHEMA_VERSION,
  QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
  TERMINAL_TURN_STATES,
  appendEventsUnderLock,
  appendMessageUnderLock,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  chronologyKey,
  cloneObjectWithNumbers,
  collectOutputNumberTokens,
  copySourceNumbersForTree,
  decodeChatJournalLines,
  dirOpaqueId,
  eventPath,
  isRecord,
  jsonDeepEqualWithNumbers,
  listDirEntriesSafe,
  listDirSafe,
  loadSessionFromPath,
  loadSessionParsed,
  loadTurnFromPath,
  messagesPath,
  nodeErrCode,
  opaqueId,
  openRegularNoFollow,
  parseHeldLocks,
  parseInstantMs,
  pathExistsLex,
  readChatJsonParsed,
  readEventRevision,
  readJsonlParsed,
  readStrictTurnState,
  requireMatchingMessageReplay,
  sessionDir,
  sessionPath,
  throwChatAcceptanceReadError,
  throwChatConflictError,
  throwChatFileExistsError,
  throwChatKeyError,
  throwChatOsError,
  throwChatRuntimeError,
  throwChatTurnPreconditionFailedError,
  throwChatTurnReplayConflictError,
  throwChatValueError,
  turnPath,
  utcNowIso,
  withChatLocks,
  type ChatStorePaths,
} from "./chat_store_io.ts";

export const CHAT_STORE_SCHEMA_VERSION = "loopx_chat_store_v1";
const MANAGED_INITIAL_INPUT_SCHEMA = "loopx_managed_initial_input_v0";
const MANAGER_AGENT_GOAL_ID = "loopx-manager";
const PROJECT_CONTEXT_VERSION = 2;
const SLOT_PATTERN = /^[a-z][a-z0-9-]{0,23}$/;
const RESUMABLE_SESSION_STATES = new Set(["ready", "busy", "stale", "resuming"]);
const MODEL_SETTING_STATES = new Set(["ready", "busy", "resuming", "resume_failed"]);
const MANAGED_UNRESTRICTED_OAR_AGENT_IDS = new Set([
  "agy-cli",
  "pi",
  "opencode",
  "claude-code",
]);
const MANAGED_SESSION_EXECUTOR_HOSTS = new Set([
  "codex",
  ...MANAGED_UNRESTRICTED_OAR_AGENT_IDS,
]);
const ATTACHED_CAPABILITY_KEYS = new Set([
  "live_steering",
  "session_queue",
  "claim_wait",
  "reply_readback",
]);
const ALLOWED_SESSION_UPDATE_FIELDS = new Set([
  "status",
  "active_turn_id",
  "last_activity_at",
  "last_error_code",
  "upstream_thread_id",
  "upstream_mode",
  "codex_home",
  "manager_context_version",
  "upstream_context_history",
  "coordination_context_version",
  "external_conversation_binding_id",
  "loopx_mode",
  "loopx_tools",
  "loopx_executor",
  "loopx_deliveries",
  "native_goal",
  "manager_authorization_scope_id",
  "manager_runtime_profile",
  "manager_runtime_configuration_revision",
  "manager_runtime_status",
  "manager_runtime_sandbox",
  "manager_runtime_standing_grant",
  "manager_runtime_tool_classes",
  "manager_executor_allocation",
  "agent_model_id",
  "agent_reasoning_effort",
  "agent_service_tier",
  "requested_agent_model_id",
  "requested_agent_reasoning_effort",
  "goal_id",
  "agent_id",
  "executor_endpoint_id",
  "adapter_kind",
  "manager_quota_block",
  "answer_review",
  "parked_native_working",
  "native_working_checkpoint",
  "continue_goal",
  "continuation_reply_route",
  "continuation_reply_routes",
]);
const MANAGER_ALLOCATION_FIELDS = [
  "schema_version",
  "selection_policy",
  "allocation_reason",
  "executor_endpoint",
  "executor_endpoint_source",
  "executor_endpoint_default_reason",
  "configured_endpoint",
  "eligible_endpoints",
  "configuration_revision",
  "available",
  "model",
  "model_source",
  "reasoning_effort",
] as const;
const MANAGER_ALLOCATION_CONFIGURED_FIELDS = [
  "configured_model",
  "configured_reasoning_effort",
] as const;
const MANAGER_ALLOCATION_REASONS = new Set([
  "user_explicit",
  "pinned_configuration",
  "configured_preference",
  "product_default",
  "service_override",
  "flexible_primary_available",
  "flexible_availability_fallback",
  "flexible_pool_unavailable",
]);
const STEWARD_SELECTION_POLICIES = new Set(["preferred", "pinned", "flexible"]);
const REASONING_EFFORTS = new Set([
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
]);
const CHECKPOINT_KEYS = new Set(["thread_id", "provider", "affinity_sha256"]);
const PARKED_WORKING_KEYS = new Set([
  "thread_id",
  "provider",
  "affinity_sha256",
  "prefix_count",
  "prefix_sha256",
  "review_turn_ids",
]);

// Bounded in-process transcript LRU cache keyed by resolved messages.jsonl path.
const PAGED_HISTORY_MAX_SESSIONS = 4;
const PAGED_HISTORY_MAX_BYTES = 256 * 1024 * 1024;
const PAGED_HISTORY_MAX_ROWS = 65_536;

interface CachedHistoryEntry {
  readonly digestHex: string;
  readonly byteSize: number;
  readonly rows: JsonObject[];
  readonly numbers: SourceNumbers;
}

const pagedHistoryCache = new Map<string, CachedHistoryEntry>();

function touchHistoryCache(key: string, entry: CachedHistoryEntry): void {
  pagedHistoryCache.delete(key);
  pagedHistoryCache.set(key, entry);
  let totalBytes = 0;
  let totalRows = 0;
  for (const item of pagedHistoryCache.values()) {
    totalBytes += item.byteSize;
    totalRows += item.rows.length;
  }
  while (
    pagedHistoryCache.size > PAGED_HISTORY_MAX_SESSIONS ||
    totalBytes > PAGED_HISTORY_MAX_BYTES ||
    totalRows > PAGED_HISTORY_MAX_ROWS
  ) {
    const oldest = pagedHistoryCache.entries().next();
    if (oldest.done) break;
    pagedHistoryCache.delete(oldest.value[0]);
    totalBytes -= oldest.value[1].byteSize;
    totalRows -= oldest.value[1].rows.length;
  }
}

function dropHistoryCacheForSession(paths: ChatStorePaths, sessionId: string): void {
  pagedHistoryCache.delete(messagesPath(paths, sessionId));
}

function sessionChannel(payload: JsonObject): string {
  const channelId = typeof payload.channel_id === "string" ? payload.channel_id.trim() : "";
  return channelId || `goal.${String(payload.goal_id ?? "")}`;
}

function isManagerChannel(value: unknown): boolean {
  return (
    value === "manager" ||
    (typeof value === "string" && value.startsWith("manager.external."))
  );
}

function upstreamId(value: unknown): string {
  const token = String(value ?? "").trim();
  if (!token || token.length > 1024 || [...token].some((c) => c.charCodeAt(0) < 32)) {
    throwChatValueError("upstream_thread_id must be a bounded opaque string");
  }
  return token;
}

function normalizeAgentModelId(value: unknown, field = "agent_model_id"): string {
  const token = String(value ?? "");
  if (!token.trim() || token.length > 160 || [...token].some((c) => c.charCodeAt(0) < 32)) {
    throwChatValueError(`${field} must be a bounded model value`);
  }
  return token;
}

function normalizeAgentReasoningEffort(value: unknown): string {
  if (typeof value !== "string") {
    throwChatValueError("agent_reasoning_effort must be a bounded provider value");
  }
  try {
    return normalizeAgentModelId(value, "agent_reasoning_effort");
  } catch {
    throwChatValueError("agent_reasoning_effort must be a bounded provider value");
  }
}

function normalizeSubscriptionBinding(value: unknown): JsonObject {
  if (!isRecord(value)) {
    throwChatValueError("Invalid managed subscription binding.");
  }
  const keys = Object.keys(value);
  if (keys.length !== 2 || !Object.hasOwn(value, "slot") || !Object.hasOwn(value, "account_ref")) {
    throwChatValueError("Invalid managed subscription binding.");
  }
  const slot = value.slot;
  const accountRef = value.account_ref;
  if (
    typeof slot !== "string" ||
    slot === "openai-api" ||
    !SLOT_PATTERN.test(slot) ||
    typeof accountRef !== "string" ||
    !BARE_SHA256_PATTERN.test(accountRef)
  ) {
    throwChatValueError("Invalid managed subscription binding.");
  }
  return { slot, account_ref: accountRef };
}

function isStrictInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && Number.isSafeInteger(value);
}

function compareUnicodeCodePoints(a: string, b: string): number {
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const ca = a.codePointAt(i)!;
    const cb = b.codePointAt(j)!;
    if (ca !== cb) return ca < cb ? -1 : 1;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  return a.length - b.length;
}

function formatPythonJsonFloat(n: number): string {
  if (!Number.isFinite(n)) throwChatValueError("non-finite JSON number");
  if (Object.is(n, -0)) return "-0.0";
  if (n === 0) return "0.0";
  const sign = n < 0 ? "-" : "";
  const [mantissa, expPart] = Math.abs(n).toExponential().split("e");
  const e = Number(expPart);
  const digits = mantissa.replace(".", "");
  if (e < -4 || e >= 16) {
    const expSign = e < 0 ? "-" : "+";
    return `${sign}${mantissa}e${expSign}${String(Math.abs(e)).padStart(2, "0")}`;
  }
  if (e >= digits.length - 1) {
    return `${sign}${digits}${"0".repeat(e - (digits.length - 1))}.0`;
  }
  if (e >= 0) {
    return `${sign}${digits.slice(0, e + 1)}.${digits.slice(e + 1)}`;
  }
  return `${sign}0.${"0".repeat(-e - 1)}${digits}`;
}

function canonicalJsonWithNumbers(value: unknown, numbers?: SourceNumbers): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throwChatValueError("non-finite JSON number");
    if (Object.is(value, -0) || !Number.isInteger(value)) {
      return formatPythonJsonFloat(value);
    }
    return JSON.stringify(value);
  }
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) {
    const map = numbers?.get(value);
    const parts = value.map((item, idx) => {
      const tok = map?.get(String(idx));
      return tok !== undefined ? tok : canonicalJsonWithNumbers(item, numbers);
    });
    return `[${parts.join(",")}]`;
  }
  if (typeof value === "object") {
    const rec = value as JsonObject;
    const map = numbers?.get(rec);
    const keys = Object.keys(rec)
      .filter((k) => rec[k] !== undefined)
      .sort(compareUnicodeCodePoints);
    const parts = keys.map((k) => {
      const tok = map?.get(k);
      return `${JSON.stringify(k)}:${tok !== undefined ? tok : canonicalJsonWithNumbers(rec[k], numbers)}`;
    });
    return `{${parts.join(",")}}`;
  }
  throwChatValueError("unsupported JSON value");
}

function sha256Digest(raw: string): string {
  return `sha256:${createHash("sha256").update(raw, "utf8").digest("hex")}`;
}

function textDigest(value: unknown): string {
  if (typeof value !== "string") return "invalid";
  return sha256Digest(value);
}

function jsonDigest(value: unknown, numbers?: SourceNumbers): string {
  if (value === null || value === undefined) return sha256Digest("null");
  try {
    return sha256Digest(canonicalJsonWithNumbers(value, numbers));
  } catch {
    return "invalid";
  }
}

function attachmentDigest(
  attachments: unknown,
  uploads: unknown,
  numbers?: SourceNumbers,
): string {
  const hasUploads = Array.isArray(uploads) && uploads.length > 0;
  const normalizedAttachments =
    Array.isArray(attachments) && attachments.length > 0 ? attachments : null;
  if (!hasUploads) {
    return jsonDigest(normalizedAttachments, numbers);
  }
  const wrapper: JsonObject = {
    attachments: normalizedAttachments,
    uploads,
  };
  return jsonDigest(wrapper, numbers);
}

function sessionModelSettingsSupported(session: JsonObject): boolean {
  const agentId = session.agent_id;
  const executorId = session.executor_endpoint_id;
  const managedAgentId = session.managed_agent_id;
  const managedSupported =
    session.session_mode === CHAT_SESSION_MODE_MANAGED &&
    typeof managedAgentId === "string" &&
    managedAgentId.trim().length > 0 &&
    typeof session.status === "string" &&
    MODEL_SETTING_STATES.has(session.status) &&
    !isManagerChannel(session.channel_id) &&
    session.steward_context == null &&
    session.project_context == null &&
    session.goal_id != null &&
    session.coordination_context_version === PROJECT_CONTEXT_VERSION &&
    typeof agentId === "string" &&
    MANAGED_SESSION_EXECUTOR_HOSTS.has(agentId) &&
    (executorId == null || executorId === agentId) &&
    session.upstream_mode !== "chat_native_goal" &&
    (agentId === "codex"
      ? session.upstream_mode === "chat" &&
        (session.adapter_kind == null || session.adapter_kind === "codex_app_server")
      : MANAGED_UNRESTRICTED_OAR_AGENT_IDS.has(agentId) &&
        session.adapter_kind === "oar_runtime");
  if (managedSupported) return true;
  const projectCtx = isRecord(session.project_context) ? session.project_context : {};
  return Boolean(
    agentId === "codex" &&
      session.session_mode === CHAT_SESSION_MODE_MANAGED &&
      session.upstream_mode === "chat" &&
      typeof session.status === "string" &&
      MODEL_SETTING_STATES.has(session.status) &&
      session.managed_agent_id == null &&
      !isManagerChannel(session.channel_id) &&
      session.steward_context == null &&
      projectCtx.audience !== "bound_owner" &&
      projectCtx.audience !== "bound_group" &&
      (session.goal_id == null ||
        session.coordination_context_version === PROJECT_CONTEXT_VERSION),
  );
}

function normalizeManagerExecutorAllocation(raw: JsonObject): JsonObject {
  const allowed = new Set<string>([
    ...MANAGER_ALLOCATION_FIELDS,
    ...MANAGER_ALLOCATION_CONFIGURED_FIELDS,
  ]);
  const unknown = Object.keys(raw).filter((k) => !allowed.has(k)).sort();
  if (unknown.length > 0) {
    throwChatValueError(`unsupported manager executor allocation fields: ${unknown.join(", ")}`);
  }
  const missing = MANAGER_ALLOCATION_FIELDS.filter((k) => !Object.hasOwn(raw, k)).sort();
  if (missing.length > 0) {
    throwChatValueError(`missing manager executor allocation fields: ${missing.join(", ")}`);
  }
  if (raw.schema_version !== "manager_executor_allocation_v0") {
    throwChatValueError("manager_executor_allocation must use manager_executor_allocation_v0");
  }
  const normalized: JsonObject = { ...raw };
  const configuredPresent = MANAGER_ALLOCATION_CONFIGURED_FIELDS.filter((k) =>
    Object.hasOwn(raw, k),
  );
  if (
    configuredPresent.length > 0 &&
    configuredPresent.length !== MANAGER_ALLOCATION_CONFIGURED_FIELDS.length
  ) {
    throwChatValueError("manager_executor_allocation must capture both configured model fields");
  }
  for (const field of configuredPresent) {
    const val = raw[field];
    if (val !== null && (typeof val !== "string" || !val.trim())) {
      throwChatValueError(`manager_executor_allocation.${field} must be null or non-empty`);
    }
    normalized[field] = typeof val === "string" ? val.trim() : null;
  }
  if (
    typeof normalized.configured_reasoning_effort === "string" &&
    !REASONING_EFFORTS.has(normalized.configured_reasoning_effort)
  ) {
    throwChatValueError("manager_executor_allocation.configured_reasoning_effort is unsupported");
  }
  for (const field of [
    "allocation_reason",
    "executor_endpoint",
    "executor_endpoint_source",
    "model",
    "model_source",
    "reasoning_effort",
  ] as const) {
    const val = raw[field];
    if (typeof val !== "string" || !val.trim()) {
      throwChatValueError(`manager_executor_allocation.${field} must be non-empty`);
    }
    normalized[field] = val.trim();
  }
  for (const field of ["executor_endpoint_default_reason", "configuration_revision"] as const) {
    const val = raw[field];
    if (typeof val !== "string") {
      throwChatValueError(`manager_executor_allocation.${field} must be text`);
    }
    normalized[field] = val.trim();
  }
  if (
    raw.configured_endpoint !== null &&
    (typeof raw.configured_endpoint !== "string" || !raw.configured_endpoint.trim())
  ) {
    throwChatValueError("manager_executor_allocation.configured_endpoint must be null or non-empty");
  }
  normalized.configured_endpoint =
    typeof raw.configured_endpoint === "string" ? raw.configured_endpoint.trim() : null;
  const policy = String(raw.selection_policy ?? "");
  if (!STEWARD_SELECTION_POLICIES.has(policy)) {
    throwChatValueError(
      "manager_executor_allocation.selection_policy must be preferred, pinned, or flexible",
    );
  }
  if (!MANAGER_ALLOCATION_REASONS.has(String(raw.allocation_reason ?? ""))) {
    throwChatValueError("manager_executor_allocation.allocation_reason is unsupported");
  }
  if (!REASONING_EFFORTS.has(String(raw.reasoning_effort ?? ""))) {
    throwChatValueError("manager_executor_allocation.reasoning_effort is unsupported");
  }
  if (
    !Array.isArray(raw.eligible_endpoints) ||
    raw.eligible_endpoints.some((item) => typeof item !== "string" || !item.trim())
  ) {
    throwChatValueError("manager_executor_allocation.eligible_endpoints must be a text list");
  }
  const eligible = raw.eligible_endpoints.map((item) => String(item).trim());
  if (new Set(eligible).size !== eligible.length) {
    throwChatValueError("manager_executor_allocation.eligible_endpoints must not contain duplicates");
  }
  if (policy === "flexible") {
    if (!eligible.includes(String(normalized.executor_endpoint))) {
      throwChatValueError(
        "manager_executor_allocation.executor_endpoint must belong to the flexible pool",
      );
    }
  } else if (eligible.length > 0) {
    throwChatValueError(
      "manager_executor_allocation.eligible_endpoints is only valid for flexible selection",
    );
  }
  normalized.eligible_endpoints = eligible;
  if (raw.available !== null && typeof raw.available !== "boolean") {
    throwChatValueError("manager_executor_allocation.available must be boolean or null");
  }
  return normalized;
}

function validateNativeWorkingUpdate(
  payload: JsonObject,
  changes: JsonObject,
  expectedThread: string | null,
  active: JsonObject | null,
  payloadNumbers?: SourceNumbers,
  changeNumbers?: SourceNumbers,
): void {
  const validAffinity = (val: JsonObject): boolean =>
    typeof val.provider === "string" &&
    val.provider.length >= 1 &&
    val.provider.length <= 128 &&
    typeof val.affinity_sha256 === "string" &&
    BARE_SHA256_PATTERN.test(val.affinity_sha256);

  if (Object.hasOwn(changes, "native_working_checkpoint")) {
    const cp = changes.native_working_checkpoint;
    const isCodexSteward =
      payload.steward_context != null &&
      payload.agent_id === "codex" &&
      payload.answer_review !== true;
    if (
      !isRecord(cp) ||
      Object.keys(cp).length !== CHECKPOINT_KEYS.size ||
      Object.keys(cp).some((k) => !CHECKPOINT_KEYS.has(k)) ||
      !isCodexSteward ||
      payload.session_mode !== CHAT_SESSION_MODE_MANAGED ||
      (Object.hasOwn(changes, "agent_id") ? changes.agent_id : "codex") !== "codex" ||
      (Object.hasOwn(changes, "upstream_mode") ? changes.upstream_mode : "chat") !== "chat" ||
      expectedThread === null ||
      cp.thread_id !== expectedThread ||
      (Object.hasOwn(changes, "upstream_thread_id")
        ? changes.upstream_thread_id
        : expectedThread) !== expectedThread ||
      changes.answer_review === true ||
      !validAffinity(cp)
    ) {
      throwChatValueError("working checkpoint requires the same bound native Codex thread");
    }
  }
  if (!Object.hasOwn(changes, "parked_native_working")) return;
  if (
    expectedThread === null ||
    !Object.hasOwn(changes, "answer_review") ||
    payload.steward_context == null ||
    payload.agent_id !== "codex"
  ) {
    throwChatValueError("working native history must be bound to a steward review transition");
  }
  const parked = changes.parked_native_working;
  if (parked === null) return;
  if (
    !isRecord(parked) ||
    Object.keys(parked).length !== PARKED_WORKING_KEYS.size ||
    Object.keys(parked).some((k) => !PARKED_WORKING_KEYS.has(k))
  ) {
    throwChatValueError("invalid parked working history");
  }
  const reviewIds = parked.review_turn_ids;
  if (
    changes.answer_review !== true ||
    !active ||
    active.status !== "queued" ||
    Boolean(active.upstream_turn_id) ||
    changes.upstream_thread_id == null ||
    changes.upstream_thread_id === expectedThread ||
    !Array.isArray(reviewIds) ||
    reviewIds.length < 1 ||
    reviewIds.length > 32 ||
    reviewIds.some((tid) => typeof tid !== "string") ||
    new Set(reviewIds).size !== reviewIds.length ||
    reviewIds[reviewIds.length - 1] !== active.turn_id ||
    !validAffinity(parked) ||
    !isStrictInt(parked.prefix_count) ||
    parked.prefix_count < 0 ||
    typeof parked.prefix_sha256 !== "string" ||
    !BARE_SHA256_PATTERN.test(parked.prefix_sha256)
  ) {
    throwChatValueError("invalid parked working history or review Turn");
  }
  if (payload.answer_review === true) {
    const prior = payload.parked_native_working;
    const prefixCheck = { ...parked, review_turn_ids: reviewIds.slice(0, -1) };
    if (
      !isRecord(prior) ||
      !jsonDeepEqualWithNumbers(prefixCheck, changeNumbers, prior, payloadNumbers)
    ) {
      throwChatValueError("a later review cannot replace the original working history");
    }
  } else if (
    parked.thread_id !== expectedThread ||
    reviewIds.length !== 1 ||
    reviewIds[0] !== active.turn_id
  ) {
    throwChatValueError("parked history must name the original working thread");
  }
}

function publicChatTurn(turn: JsonObject | null): JsonObject | null {
  if (turn === null) return null;
  const req = turn.loopx_request;
  const resp = turn.response;
  const reserved =
    turn.status === "completing" &&
    isRecord(req) &&
    req.work_kind === "scheduled_task" &&
    isRecord(resp) &&
    isRecord(resp.native_loopx) &&
    resp.native_loopx.status === "committed";
  const out: JsonObject = {};
  for (const [k, v] of Object.entries(turn)) {
    if (
      k === "_acceptance" ||
      k === "_automatic_continuation" ||
      k === "_managed_wake_id" ||
      (k === "response" && reserved)
    ) {
      continue;
    }
    out[k] = v;
  }
  return out;
}

function compareRecency(a: JsonObject, b: JsonObject): number {
  const ka = chronologyKey(a.updated_at);
  const kb = chronologyKey(b.updated_at);
  if (ka[0] !== kb[0]) return ka[0] - kb[0];
  if (ka[1] !== kb[1]) return ka[1] < kb[1] ? -1 : 1;
  const ta = ka[0] ? "" : ka[2];
  const tb = kb[0] ? "" : kb[2];
  return ta < tb ? -1 : ta > tb ? 1 : 0;
}

function buildPublicSessionSync(
  payload: JsonObject,
  revision: readonly [bigint, bigint, bigint] | null,
): JsonObject {
  const mode = String(payload.session_mode || CHAT_SESSION_MODE_MANAGED);
  const contextUsage = projectContextUsage(payload.latest_context_usage);
  const channel = sessionChannel(payload);
  const transcriptRevision =
    revision !== null
      ? createHash("sha256")
          .update(`(${revision[0]}, ${revision[1]}, ${revision[2]})`, "ascii")
          .digest("hex")
      : null;
  const out: JsonObject = {};
  for (const key of [
    "session_id",
    "goal_id",
    "agent_id",
    "adapter_kind",
    "status",
    "agent_model_id",
    "agent_reasoning_effort",
    "agent_service_tier",
    "requested_agent_model_id",
    "requested_agent_reasoning_effort",
    "active_turn_id",
    "last_error_code",
    "created_at",
    "updated_at",
    "last_activity_at",
  ] as const) {
    out[key] = Object.hasOwn(payload, key) ? payload[key] : null;
  }
  if (
    payload.managed_agent_id &&
    payload.agent_id === "codex" &&
    payload.adapter_kind === "codex_app_server"
  ) {
    out.managed_permission = {
      required_mode: payload.managed_permission_mode ?? "workspace_write",
      adapter_mode: null,
    };
  }
  if (Object.hasOwn(payload, "managed_subscription")) {
    out.subscription_slot = normalizeSubscriptionBinding(payload.managed_subscription).slot;
  }
  if (payload.managed_agent_id !== null && payload.managed_agent_id !== undefined) {
    out.managed_agent_id = payload.managed_agent_id;
    out.goal_instance_id = Object.hasOwn(payload, "goal_instance_id")
      ? payload.goal_instance_id
      : null;
    if (payload.continue_goal === true) {
      out.continue_goal = true;
    }
  }
  if (
    typeof payload.continuation_reply_route === "string" &&
    payload.continuation_reply_route.length > 0
  ) {
    out.continuation_reply_route = payload.continuation_reply_route;
  }
  if (Array.isArray(payload.continuation_reply_routes)) {
    out.continuation_reply_routes = payload.continuation_reply_routes.filter(
      (r): r is string => typeof r === "string" && r.length > 0,
    );
  }
  out.transcript_revision = transcriptRevision;
  if (contextUsage !== null) {
    out.context_usage = contextUsage;
  }
  out.session_mode = mode;
  out.model_settings_supported = sessionModelSettingsSupported(payload);
  out.executor_endpoint_id = String(payload.executor_endpoint_id || payload.agent_id || "");
  out.host_surface = Object.hasOwn(payload, "host_surface") ? payload.host_surface : null;
  out.attached_capabilities =
    mode === CHAT_SESSION_MODE_ATTACHED && isRecord(payload.attached_capabilities)
      ? { ...payload.attached_capabilities }
      : {};
  out.channel_id = channel;
  out.project_ref = isRecord(payload.project_context)
    ? (payload.project_context.project_ref ?? null)
    : null;
  out.manager_runtime =
    channel.startsWith("manager") && payload.manager_runtime_profile
      ? {
          schema_version: "manager_runtime_session_readback_v0",
          runtime_profile: payload.manager_runtime_profile ?? null,
          configuration_revision: payload.manager_runtime_configuration_revision ?? null,
          status: payload.manager_runtime_status ?? null,
          sandbox: payload.manager_runtime_sandbox ?? null,
          standing_grant: payload.manager_runtime_standing_grant ?? null,
          tool_classes: Array.isArray(payload.manager_runtime_tool_classes)
            ? [...payload.manager_runtime_tool_classes]
            : [],
        }
      : null;
  out.manager_executor_allocation =
    channel.startsWith("manager") && isRecord(payload.manager_executor_allocation)
      ? { ...payload.manager_executor_allocation }
      : null;
  out.resumable =
    Boolean(payload.upstream_thread_id) &&
    typeof payload.status === "string" &&
    RESUMABLE_SESSION_STATES.has(payload.status);
  return out;
}

async function buildPublicSession(
  paths: ChatStorePaths,
  payload: JsonObject,
): Promise<JsonObject> {
  const sid = String(payload.session_id ?? "");
  const rev = sid ? await readEventRevision(messagesPath(paths, sid)) : null;
  return buildPublicSessionSync(payload, rev);
}

async function readPagedHistoryMessagesUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  strict: boolean,
): Promise<{ rows: JsonObject[]; numbers: SourceNumbers; digestHex: string | null }> {
  const mPath = messagesPath(paths, sessionId);
  await assertContainedNonSymlink(paths, mPath);
  let buf: Buffer;
  try {
    const handle = await openRegularNoFollow(mPath);
    try {
      buf = await handle.readFile();
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") {
      buf = Buffer.alloc(0);
    } else if (!strict) {
      return { rows: [], numbers: new WeakMap(), digestHex: null };
    } else {
      throwChatOsError("Chat messages journal is unreadable", [mPath]);
    }
  }
  const size = buf.length;
  const digestHex =
    size <= PAGED_HISTORY_MAX_BYTES
      ? createHash("sha256").update(buf).digest("hex")
      : null;
  if (digestHex !== null) {
    const cached = pagedHistoryCache.get(mPath);
    if (cached && cached.digestHex === digestHex) {
      touchHistoryCache(mPath, cached);
      const cloned = cached.rows.map((row) =>
        cloneObjectWithNumbers(row, cached.numbers),
      );
      const numbers: SourceNumbers = new WeakMap();
      const rows = cloned.map((item) => {
        copySourceNumbersForTree(item.value, item.numbers, numbers);
        return item.value;
      });
      return { rows, numbers, digestHex };
    }
    if (cached) pagedHistoryCache.delete(mPath);
  }
  let decoded;
  try {
    decoded = decodeChatJournalLines(buf, true);
  } catch (error) {
    if (strict) throw error;
    return {
      ...decodeChatJournalLines(buf, false),
      digestHex: null,
    };
  }
  if (digestHex !== null && decoded.rows.length <= PAGED_HISTORY_MAX_ROWS) {
    const clonedRows: JsonObject[] = [];
    const savedNumbers: SourceNumbers = new WeakMap();
    for (const row of decoded.rows) {
      const cloned = cloneObjectWithNumbers(row, decoded.numbers);
      copySourceNumbersForTree(cloned.value, cloned.numbers, savedNumbers);
      clonedRows.push(cloned.value);
    }
    touchHistoryCache(mPath, {
      digestHex,
      byteSize: size,
      rows: clonedRows,
      numbers: savedNumbers,
    });
  }
  return { rows: decoded.rows, numbers: decoded.numbers, digestHex };
}

async function ensureChatDirs(paths: ChatStorePaths): Promise<void> {
  await mkdir(paths.sessionsRoot, { recursive: true, mode: 0o700 });
  await chmod(paths.chatRoot, 0o700);
  await chmod(paths.sessionsRoot, 0o700);
}

async function fsyncDirectory(dirPath: string): Promise<void> {
  if (process.platform === "win32") return;
  const handle = await open(dirPath, "r");
  try {
    await handle.sync();
  } finally {
    await handle.close();
  }
}

export async function createSession(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const inputNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  await ensureChatDirs(paths);
  const now = utcNowIso();
  const rawSessionId = params.session_id ?? randomUUID().replaceAll("-", "");
  const token = dirOpaqueId(rawSessionId, "session_id");
  const normalizedMode = opaqueId(params.session_mode ?? CHAT_SESSION_MODE_MANAGED, "session_mode");
  if (normalizedMode !== CHAT_SESSION_MODE_MANAGED && normalizedMode !== CHAT_SESSION_MODE_ATTACHED) {
    throwChatValueError("session_mode must be managed_runtime or attached_host");
  }
  const codexHome = params.codex_home ?? null;
  if (
    codexHome !== null &&
    (typeof codexHome !== "string" ||
      !isAbsolute(codexHome) ||
      params.agent_id !== "codex" ||
      normalizedMode !== CHAT_SESSION_MODE_MANAGED)
  ) {
    throwChatValueError("codex_home must be an absolute managed Codex home");
  }
  const normalizedHostSurface = params.host_surface
    ? opaqueId(params.host_surface, "host_surface")
    : null;
  if (normalizedMode === CHAT_SESSION_MODE_ATTACHED && !normalizedHostSurface) {
    throwChatValueError("attached_host sessions require host_surface");
  }
  const capabilities: JsonObject = {};
  if (isRecord(params.attached_capabilities)) {
    for (const [k, v] of Object.entries(params.attached_capabilities)) {
      if (ATTACHED_CAPABILITY_KEYS.has(k)) capabilities[k] = Boolean(v);
    }
  }
  let projectContext: JsonObject | null = isRecord(params.project_context)
    ? params.project_context
    : null;
  let stewardContext: JsonObject | null = isRecord(params.steward_context)
    ? params.steward_context
    : null;
  const rawGoalId = params.goal_id ?? null;
  const rawGoalInstanceId = params.goal_instance_id ?? null;
  const rawChannelId = params.channel_id ?? null;
  if (projectContext !== null) {
    let selected: Record<string, unknown>;
    try {
      selected = projectConversationIdentity({ context: projectContext });
    } catch (error) {
      throwChatValueError(error instanceof Error ? error.message : "invalid project context");
    }
    if (
      rawGoalId !== null ||
      rawGoalInstanceId !== null ||
      rawChannelId !== selected.channel_id ||
      normalizedMode !== CHAT_SESSION_MODE_MANAGED
    ) {
      throwChatValueError("ordinary project Sessions require their exact channel and no Goal");
    }
    projectContext = selected.context as JsonObject;
  }
  if (stewardContext !== null) {
    let selected: Record<string, unknown>;
    try {
      selected = stewardConversationIdentity({ context: stewardContext });
    } catch (error) {
      throwChatValueError(error instanceof Error ? error.message : "invalid steward context");
    }
    if (
      projectContext !== null ||
      rawGoalId !== MANAGER_AGENT_GOAL_ID ||
      rawGoalInstanceId !== null ||
      rawChannelId !== selected.channel_id ||
      normalizedMode !== CHAT_SESSION_MODE_MANAGED
    ) {
      throwChatValueError("bound steward Sessions require their exact role and audience");
    }
    stewardContext = selected.context as JsonObject;
  }
  const normalizedGoalId =
    rawGoalId !== null ? opaqueId(rawGoalId, "goal_id") : null;
  if (normalizedGoalId === null && projectContext === null) {
    throwChatValueError("goal_id is required outside ordinary project Sessions");
  }
  const normalizedAgentId = opaqueId(params.agent_id, "agent_id");
  const normalizedExecutorId = opaqueId(
    params.executor_endpoint_id || params.agent_id,
    "executor_endpoint_id",
  );
  const normalizedAdapterKind = opaqueId(params.adapter_kind, "adapter_kind");
  const normalizedUpstreamThreadId = upstreamId(params.upstream_thread_id);
  const normalizedUpstreamMode = opaqueId(params.upstream_mode ?? "default", "upstream_mode");
  const normalizedChannelId = opaqueId(
    rawChannelId || `goal.${String(rawGoalId ?? "")}`,
    "channel_id",
  );
  const managedAgentId =
    params.managed_agent_id === null || params.managed_agent_id === undefined
      ? null
      : String(params.managed_agent_id);
  const managedWorkspacePath =
    params.managed_workspace_path === null || params.managed_workspace_path === undefined
      ? null
      : String(params.managed_workspace_path);
  if (managedAgentId !== null) {
    const scope = resolveConversationScope({
      goal_id: normalizedGoalId,
      managed_agent_id: managedAgentId,
      channel_id: normalizedChannelId,
      session_mode: normalizedMode,
      project_context: projectContext,
      steward_context: stewardContext,
    });
    if (!managedWorkspacePath || !isAbsolute(managedWorkspacePath) || scope.kind !== "owner_goal") {
      throwChatValueError("managed Agent identity requires its exact local Core channel");
    }
  } else if (managedWorkspacePath !== null) {
    throwChatValueError("a managed workspace requires its registered Agent identity");
  }
  let managedSubscription: JsonObject | null = null;
  if (params.managed_subscription !== null && params.managed_subscription !== undefined) {
    if (
      !managedAgentId ||
      normalizedAgentId !== "codex" ||
      !codexHome ||
      normalizedMode !== CHAT_SESSION_MODE_MANAGED ||
      (params.executor_endpoint_id != null && params.executor_endpoint_id !== "codex")
    ) {
      throwChatValueError("A subscription requires a managed Codex Agent.");
    }
    managedSubscription = normalizeSubscriptionBinding(params.managed_subscription);
  }
  const initialInput = isRecord(params.initial_input) ? params.initial_input : null;
  if (initialInput !== null && (!managedAgentId || normalizedMode !== CHAT_SESSION_MODE_MANAGED)) {
    throwChatValueError("initial_input requires a managed Agent");
  }
  const modelFields = isRecord(params.model_settings) ? params.model_settings : {};
  const payload: JsonObject = {
    schema_version: CHAT_SESSION_SCHEMA_VERSION,
    session_id: token,
    goal_id: normalizedGoalId,
    ...(managedAgentId !== null
      ? { managed_agent_id: managedAgentId, managed_workspace_path: managedWorkspacePath }
      : {}),
    ...(typeof params.managed_permission_mode === "string" && params.managed_permission_mode
      ? { managed_permission_mode: params.managed_permission_mode }
      : {}),
    ...(managedSubscription !== null ? { managed_subscription: managedSubscription } : {}),
    ...(projectContext !== null ? { project_context: projectContext } : {}),
    ...(stewardContext !== null ? { steward_context: stewardContext } : {}),
    ...(rawGoalInstanceId !== null
      ? { goal_instance_id: opaqueId(rawGoalInstanceId, "goal_instance_id") }
      : {}),
    agent_id: normalizedAgentId,
    ...modelFields,
    ...(isRecord(params.codex_chat_configuration)
      ? { codex_chat_configuration: params.codex_chat_configuration }
      : {}),
    executor_endpoint_id: normalizedExecutorId,
    adapter_kind: normalizedAdapterKind,
    upstream_thread_id: normalizedUpstreamThreadId,
    upstream_mode: normalizedUpstreamMode,
    codex_home: codexHome,
    session_mode: normalizedMode,
    host_surface: normalizedHostSurface,
    attached_capabilities: capabilities,
    channel_id: normalizedChannelId,
    status: "ready",
    active_turn_id: null,
    last_error_code: null,
    created_at: now,
    updated_at: now,
    last_activity_at: now,
    ...(isRecord(params.initial_worktree_fields) ? params.initial_worktree_fields : {}),
  };
  const targetDir = sessionDir(paths, token);
  await assertContainedNonSymlink(paths, targetDir);
  if (initialInput !== null) {
    const tempRoot = await mkdtemp(join(paths.chatRoot, ".create-"));
    try {
      const staged = join(tempRoot, token);
      await mkdir(staged, { mode: 0o700 });
      await mkdir(join(staged, "turns"), { mode: 0o700 });
      await atomicWriteChatJson(
        join(staged, "initial_input.json"),
        {
          schema_version: MANAGED_INITIAL_INPUT_SCHEMA,
          text: String(initialInput.text ?? ""),
          attachments: Array.isArray(initialInput.attachments)
            ? initialInput.attachments
            : [],
          consumed_turn_id: null,
          created_at: now,
        },
        { numbers: inputNumbers, paths },
      );
      await atomicWriteChatJson(join(staged, "session.json"), payload, {
        numbers: inputNumbers,
        paths,
      });
      if (await pathExistsLex(targetDir)) {
        throwChatFileExistsError(targetDir);
      }
      try {
        await rename(staged, targetDir);
      } catch (error) {
        const code = nodeErrCode(error);
        if (code === "EEXIST" || code === "ENOTEMPTY" || code === "ENOTDIR") {
          throwChatFileExistsError(targetDir);
        }
        throw error;
      }
      await fsyncDirectory(dirname(targetDir));
    } finally {
      await rm(tempRoot, { recursive: true, force: true }).catch(() => {});
    }
  } else {
    try {
      await mkdir(targetDir, { mode: 0o700 });
    } catch (error) {
      const code = nodeErrCode(error);
      if (code === "EEXIST" || code === "ENOTEMPTY" || code === "ENOTDIR") {
        throwChatFileExistsError(targetDir);
      }
      throw error;
    }
    await mkdir(join(targetDir, "turns"), { mode: 0o700 });
    await atomicWriteChatJson(join(targetDir, "session.json"), payload, {
      numbers: inputNumbers,
      paths,
    });
    await fsyncDirectory(targetDir);
  }
  const out: JsonObject = { session: payload };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, inputNumbers),
  };
}

export async function loadSession(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const parsed = await loadSessionParsed(sessionPath(paths, sessionId), paths);
  if (!parsed) return { session: null };
  const out: JsonObject = { session: parsed.value };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
  };
}

export async function reserveLoopxOutcomeRequest(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const turnId = opaqueId(params.turn_id, "turn_id");
  const operationId = String(params.operation_id ?? "");
  const request = isRecord(params.request) ? params.request : {};
  const requestNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  const session = await loadSessionFromPath(sessionPath(paths, sessionId), paths);
  if (session === null) throwChatKeyError("chat session was not found");
  const requestDigest = createHash("sha256")
    .update(canonicalJsonWithNumbers(request, requestNumbers), "utf8")
    .digest("hex");
  const operationKey = createHash("sha256").update(operationId, "utf8").digest("hex");
  const outPath = join(sessionDir(paths, sessionId), "outcome-requests", `${operationKey}.json`);
  return await withChatLocks(paths, [outPath], async () => {
    if (await pathExistsLex(outPath)) {
      const existingParsed = await readChatJsonParsed(outPath, paths);
      const existing = existingParsed.value;
      if (
        existing.session_id !== sessionId ||
        existing.operation_id !== operationId ||
        existing.request_sha256 !== requestDigest ||
        typeof existing.source_ref !== "string" ||
        !existing.source_ref
      ) {
        throwChatValueError("outcome refinement operation identity conflict");
      }
      const out: JsonObject = { reservation: existing };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, existingParsed.numbers),
      };
    }
    const pyJsonString = (value: string): string =>
      JSON.stringify(value).replace(
        /[^\x00-\x7e]/g,
        (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`,
      );
    const scope = createHash("sha256")
      .update(`[${pyJsonString(sessionId)}, ${pyJsonString(operationId)}]`, "utf8")
      .digest("hex")
      .slice(0, 16);
    const payload: JsonObject = {
      session_id: sessionId,
      operation_id: operationId,
      request_sha256: requestDigest,
      request,
      source_ref: `turn:${turnId}:${scope}`,
    };
    await atomicWriteChatJson(outPath, payload, { numbers: requestNumbers, paths });
    const out: JsonObject = { reservation: payload };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, requestNumbers),
    };
  });
}

export async function updateSession(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  const changes: JsonObject = isRecord(params.changes) ? { ...params.changes } : {};
  const changeNumbers = applySourceNumberTokens(changes, params.source_number_tokens);
  const expectedStatuses = Array.isArray(params.expected_statuses)
    ? new Set(params.expected_statuses.map((s) => String(s)))
    : null;
  const expectedUpstreamThreadId =
    typeof params.expected_upstream_thread_id === "string"
      ? params.expected_upstream_thread_id
      : null;
  const expectedUpdatedAt =
    typeof params.expected_updated_at === "string" ? params.expected_updated_at : null;
  const expectedAgentId =
    typeof params.expected_agent_id === "string" ? params.expected_agent_id : null;
  const metadataReview = params.metadata_review === true;
  const quotaRecovery = params.quota_recovery === true;
  const answerReviewAdmission = params.answer_review_admission === true;
  const prepRecoveryAttempt =
    isStrictInt(params.preparation_recovery_attempt)
      ? params.preparation_recovery_attempt
      : null;

  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    if (parsed === null) throwChatKeyError("chat session was not found");
    const payload = parsed.value;
    if (expectedUpdatedAt !== null && payload.updated_at !== expectedUpdatedAt) {
      throwChatConflictError("chat session changed before update");
    }
    if (expectedAgentId !== null && payload.agent_id !== expectedAgentId) {
      throwChatConflictError("chat session executor changed before update");
    }
    if (expectedStatuses !== null && !expectedStatuses.has(String(payload.status ?? ""))) {
      throwChatKeyError("chat session is no longer open");
    }
    if (
      expectedUpstreamThreadId !== null &&
      payload.upstream_thread_id !== expectedUpstreamThreadId
    ) {
      throwChatValueError("native executor binding changed");
    }
    if (
      Object.hasOwn(payload, "managed_subscription") &&
      (["agent_id", "executor_endpoint_id", "adapter_kind"] as const).some(
        (k) => Object.hasOwn(changes, k) && changes[k] !== payload[k],
      )
    ) {
      throwChatValueError("A subscription cannot move to another executor.");
    }
    if (
      payload.managed_agent_id != null &&
      Object.hasOwn(changes, "goal_id") &&
      changes.goal_id !== payload.goal_id
    ) {
      throwChatValueError("a registered Agent Session cannot change its original Goal");
    }
    const unknown = Object.keys(changes)
      .filter((k) => !ALLOWED_SESSION_UPDATE_FIELDS.has(k))
      .sort();
    if (unknown.length > 0) {
      const formatted = unknown.map((k) => `'${k}'`).join(", ");
      throwChatValueError(`unsupported chat session fields: [${formatted}]`);
    }
    if (
      Object.hasOwn(changes, "continue_goal") &&
      (typeof changes.continue_goal !== "boolean" ||
        !payload.managed_agent_id ||
        payload.session_mode !== CHAT_SESSION_MODE_MANAGED)
    ) {
      throwChatValueError("Goal continuation requires an original registered managed Session");
    }
    if (
      Object.hasOwn(changes, "answer_review") &&
      (typeof changes.answer_review !== "boolean" ||
        (changes.answer_review && payload.steward_context == null))
    ) {
      throwChatValueError("answer review requires a bound steward and a boolean adapter marker");
    }
    const activeId =
      typeof payload.active_turn_id === "string" ? payload.active_turn_id : null;
    const loadActive = async (): Promise<JsonObject | null> =>
      activeId ? (await loadTurnFromPath(turnPath(paths, sessionId, activeId), paths))?.value ?? null : null;

    if (
      Object.hasOwn(changes, "native_working_checkpoint") ||
      Object.hasOwn(changes, "parked_native_working")
    ) {
      const active = changes.parked_native_working != null ? await loadActive() : null;
      validateNativeWorkingUpdate(
        payload,
        changes,
        expectedUpstreamThreadId,
        active,
        parsed.numbers,
        changeNumbers,
      );
    }
    if (Object.hasOwn(changes, "manager_quota_block") && !Object.hasOwn(changes, "agent_id")) {
      throwChatValueError("quota observation belongs to an executor transition");
    }
    if (
      Object.hasOwn(changes, "agent_id") ||
      Object.hasOwn(changes, "executor_endpoint_id") ||
      Object.hasOwn(changes, "adapter_kind")
    ) {
      const allocation = normalizeManagerExecutorAllocation(
        isRecord(changes.manager_executor_allocation) ? changes.manager_executor_allocation : {},
      );
      const active = await loadActive();
      const endpoint = changes.agent_id;
      const history = Array.isArray(changes.upstream_context_history)
        ? changes.upstream_context_history
        : [];
      const activeClientId = String(active?.client_turn_id ?? "");
      const preparationRoute =
        prepRecoveryAttempt !== null &&
        prepRecoveryAttempt >= 1 &&
        prepRecoveryAttempt <= 3 &&
        payload.steward_context != null &&
        active !== null &&
        activeClientId.endsWith(`-preparation-${prepRecoveryAttempt}`);
      const recoverySuffixOk =
        !activeClientId.includes("-recovery-") ||
        preparationRoute ||
        ((metadataReview || quotaRecovery || answerReviewAdmission) &&
          payload.steward_context != null &&
          endpoint === "codex" &&
          (metadataReview
            ? activeClientId.endsWith("-metadata-1")
            : answerReviewAdmission
              ? activeClientId.endsWith("-review-1")
              : activeClientId.endsWith("-quota-1") || activeClientId.endsWith("-quota-2")));
      const eligible = Array.isArray(allocation.eligible_endpoints)
        ? new Set(allocation.eligible_endpoints)
        : new Set<string>();
      const expectedHistoryLast: JsonObject = {
        thread_id: payload.upstream_thread_id,
        manager_context_version: payload.manager_context_version ?? null,
        agent_id: payload.agent_id,
        agent_model_id: payload.agent_model_id ?? null,
      };
      if (
        expectedUpstreamThreadId === null ||
        !sessionChannel(payload).startsWith("manager") ||
        payload.session_mode !== CHAT_SESSION_MODE_MANAGED ||
        payload.managed_agent_id ||
        (payload.upstream_mode !== "default" && payload.upstream_mode !== "chat") ||
        !active ||
        active.status !== "queued" ||
        Boolean(active.upstream_turn_id) ||
        active.origin === "native_loopx" ||
        (answerReviewAdmission && changes.answer_review !== true) ||
        !recoverySuffixOk ||
        allocation.selection_policy !== "flexible" ||
        (allocation.configured_endpoint !== "antigravity" &&
          allocation.configured_endpoint !== "codex") ||
        eligible.size !== 2 ||
        !eligible.has("antigravity") ||
        !eligible.has("codex") ||
        (endpoint !== "antigravity" && endpoint !== "codex") ||
        endpoint === payload.agent_id ||
        changes.executor_endpoint_id !== endpoint ||
        allocation.executor_endpoint !== endpoint ||
        changes.adapter_kind !==
          (endpoint === "codex" ? "codex_app_server" : "antigravity_ls") ||
        changes.upstream_mode !== (endpoint === "codex" ? "chat" : "default") ||
        history.length === 0 ||
        !jsonDeepEqualWithNumbers(
          history[history.length - 1],
          undefined,
          expectedHistoryLast,
          undefined,
        ) ||
        changes.upstream_thread_id == null ||
        changes.upstream_thread_id === payload.upstream_thread_id
      ) {
        throwChatValueError(
          "executor transition requires one unstarted steward Turn and preserved native provenance",
        );
      }
    }
    if (Object.hasOwn(changes, "upstream_context_history")) {
      const history = changes.upstream_context_history;
      const previous = Array.isArray(payload.upstream_context_history)
        ? payload.upstream_context_history
        : [];
      if (
        !Array.isArray(history) ||
        history.length < previous.length ||
        !jsonDeepEqualWithNumbers(
          history.slice(0, previous.length),
          changeNumbers,
          previous,
          parsed.numbers,
        )
      ) {
        throwChatValueError("native context provenance must preserve its prior prefix");
      }
      for (const item of history.slice(previous.length)) {
        if (!isRecord(item)) throwChatValueError("invalid native context provenance");
        const keys = Object.keys(item).sort();
        const k2 = JSON.stringify(keys);
        const shapeOk =
          k2 === JSON.stringify(["manager_context_version", "thread_id"]) ||
          k2 ===
            JSON.stringify([
              "agent_id",
              "agent_model_id",
              "manager_context_version",
              "thread_id",
            ]);
        const ver = item.manager_context_version;
        if (!shapeOk || (ver !== null && (!isStrictInt(ver) || ver < 0))) {
          throwChatValueError("invalid native context provenance");
        }
        opaqueId(item.thread_id, "upstream_thread_id");
        if (
          Object.hasOwn(item, "agent_id") &&
          (typeof item.agent_model_id !== "string" ||
            (item.agent_id !== "codex" && item.agent_id !== "antigravity"))
        ) {
          throwChatValueError("invalid historical executor provenance");
        }
      }
    }
    if (Object.hasOwn(changes, "external_conversation_binding_id")) {
      const identity = opaqueId(
        changes.external_conversation_binding_id,
        "external_conversation_binding_id",
      );
      if (
        payload.session_mode !== CHAT_SESSION_MODE_ATTACHED ||
        (payload.external_conversation_binding_id != null &&
          payload.external_conversation_binding_id !== identity)
      ) {
        throwChatValueError("an attached Session cannot change its external audience");
      }
      changes.external_conversation_binding_id = identity;
    }
    if (Object.hasOwn(changes, "coordination_context_version")) {
      const ver = changes.coordination_context_version;
      if (!isStrictInt(ver) || ver < 1) {
        throwChatValueError("coordination context version must be a positive integer");
      }
    }
    if (Object.hasOwn(changes, "goal_id")) {
      if (sessionChannel(payload) !== "manager" || changes.goal_id !== MANAGER_AGENT_GOAL_ID) {
        throwChatValueError("only the owner manager may migrate to global identity");
      }
    }
    if (Object.hasOwn(changes, "upstream_thread_id")) {
      changes.upstream_thread_id = upstreamId(changes.upstream_thread_id);
    }
    if (Object.hasOwn(changes, "agent_model_id")) {
      changes.agent_model_id =
        changes.agent_model_id === null ? null : normalizeAgentModelId(changes.agent_model_id);
    }
    if (Object.hasOwn(changes, "requested_agent_model_id")) {
      changes.requested_agent_model_id =
        changes.requested_agent_model_id === null
          ? null
          : normalizeAgentModelId(changes.requested_agent_model_id, "requested_agent_model_id");
    }
    if (Object.hasOwn(changes, "agent_reasoning_effort")) {
      changes.agent_reasoning_effort =
        changes.agent_reasoning_effort === null
          ? null
          : normalizeAgentReasoningEffort(changes.agent_reasoning_effort);
    }
    if (Object.hasOwn(changes, "requested_agent_reasoning_effort")) {
      changes.requested_agent_reasoning_effort =
        changes.requested_agent_reasoning_effort === null
          ? null
          : normalizeAgentReasoningEffort(changes.requested_agent_reasoning_effort);
    }
    if (Object.hasOwn(changes, "agent_service_tier")) {
      changes.agent_service_tier =
        changes.agent_service_tier === null
          ? null
          : normalizeAgentModelId(changes.agent_service_tier, "agent_service_tier");
    }
    for (const field of [
      "upstream_mode",
      "manager_authorization_scope_id",
      "manager_runtime_profile",
      "manager_runtime_status",
      "manager_runtime_sandbox",
      "manager_runtime_standing_grant",
    ] as const) {
      if (Object.hasOwn(changes, field)) {
        changes[field] = opaqueId(changes[field], field);
      }
    }
    if (Object.hasOwn(changes, "manager_runtime_configuration_revision")) {
      const rev = String(changes.manager_runtime_configuration_revision ?? "").trim();
      if (!rev || rev.length > 160 || [...rev].some((c) => c.charCodeAt(0) < 32)) {
        throwChatValueError("manager_runtime_configuration_revision is invalid");
      }
      changes.manager_runtime_configuration_revision = rev;
    }
    if (Object.hasOwn(changes, "manager_runtime_tool_classes")) {
      if (!Array.isArray(changes.manager_runtime_tool_classes)) {
        throwChatValueError("manager_runtime_tool_classes must be a list");
      }
      changes.manager_runtime_tool_classes = changes.manager_runtime_tool_classes.map((item) =>
        opaqueId(item, "manager_runtime_tool_class"),
      );
    }
    if (Object.hasOwn(changes, "manager_executor_allocation")) {
      if (!isRecord(changes.manager_executor_allocation)) {
        throwChatValueError("manager_executor_allocation must be an object");
      }
      changes.manager_executor_allocation = normalizeManagerExecutorAllocation(
        changes.manager_executor_allocation,
      );
    }
    if (Object.hasOwn(changes, "codex_home")) {
      const home = changes.codex_home;
      const effectiveAgent = Object.hasOwn(changes, "agent_id")
        ? changes.agent_id
        : payload.agent_id;
      if (
        typeof home !== "string" ||
        !isAbsolute(home) ||
        effectiveAgent !== "codex" ||
        payload.session_mode !== CHAT_SESSION_MODE_MANAGED
      ) {
        throwChatValueError("codex_home must be an absolute managed Codex home");
      }
      if (payload.codex_home != null && payload.codex_home !== home) {
        throwChatValueError("cannot rebind a managed Codex home");
      }
    }
    if (
      (["upstream_thread_id", "agent_model_id", "agent_id"] as const).some(
        (k) => Object.hasOwn(changes, k) && changes[k] !== payload[k],
      )
    ) {
      delete payload.latest_context_usage;
      parsed.numbers.get(payload)?.delete("latest_context_usage");
    }
    Object.assign(payload, changes);
    copySourceNumbersForTree(changes, changeNumbers, parsed.numbers);
    const targetTokens = parsed.numbers.get(payload);
    if (targetTokens) {
      for (const k of Object.keys(changes)) {
        targetTokens.delete(k);
      }
      targetTokens.delete("updated_at");
    }
    const topChangeTokens = changeNumbers.get(changes);
    if (topChangeTokens) {
      const nextTokens = targetTokens ?? new Map<string, string>();
      for (const [k, tok] of topChangeTokens.entries()) {
        if (Object.hasOwn(changes, k)) nextTokens.set(k, tok);
      }
      if (nextTokens.size > 0) {
        parsed.numbers.set(payload, nextTokens);
      } else {
        parsed.numbers.delete(payload);
      }
    } else if (targetTokens && targetTokens.size === 0) {
      parsed.numbers.delete(payload);
    }
    payload.updated_at = utcNowIso();
    await atomicWriteChatJson(sPath, payload, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    const out: JsonObject = { session: payload };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
    };
  }, { heldLocks });
}

export async function bindManagedWorktree(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const expected = isRecord(params.expected) ? params.expected : {};
  const expectedNumbers = applySourceNumberTokens(expected, params.source_number_tokens);
  const sid = String(expected.session_id ?? "");
  const target = String(params.target ?? "");
  const registration = String(params.registration ?? "");
  const source = typeof params.source === "string" ? params.source : null;
  const restored = params.restored === true;
  const sPath = sessionPath(paths, sid);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    const row = parsed?.value;
    if (
      !row ||
      !jsonDeepEqualWithNumbers(row, parsed.numbers, expected, expectedNumbers) ||
      !row.managed_agent_id ||
      row.session_mode !== CHAT_SESSION_MODE_MANAGED ||
      row.status === "closed" ||
      Boolean(row.active_turn_id) ||
      !isAbsolute(target) ||
      (source === null && !restored) ||
      Object.hasOwn(row, "managed_worktree") !== restored ||
      (restored && (row.managed_worktree !== target || row.continue_goal !== true))
    ) {
      throwChatValueError("the original managed Session changed during workspace preparation");
    }
    row.managed_worktree = target;
    row.managed_worktree_registration = registration;
    if (source !== null) row.managed_worktree_source = source;
    await atomicWriteChatJson(sPath, row, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    return { ok: true };
  }, { heldLocks });
}

export async function prepareManagedSessionResume(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const preserveActiveTurn = params.preserve_active_turn === true;
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    if (!parsed || parsed.value.status === "closed") {
      throwChatKeyError("chat session was not found");
    }
    const payload = parsed.value;
    const activeTurnId = String(payload.active_turn_id ?? "");
    const activeTurn = activeTurnId
      ? (await loadTurnFromPath(turnPath(paths, sessionId, activeTurnId), paths))?.value ?? null
      : null;
    if (
      preserveActiveTurn &&
      activeTurn !== null &&
      typeof activeTurn.status === "string" &&
      !TERMINAL_TURN_STATES.has(activeTurn.status)
    ) {
      const out: JsonObject = { session: payload, preserved: true };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
      };
    }
    const snapshot = cloneObjectWithNumbers(payload, parsed.numbers);
    const now = utcNowIso();
    payload.status = "stale";
    payload.active_turn_id = null;
    payload.last_error_code = null;
    payload.updated_at = now;
    await atomicWriteChatJson(sPath, payload, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    const out: JsonObject = { session: snapshot.value, preserved: false };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, snapshot.numbers),
    };
  }, { heldLocks });
}

export async function restoreManagedSessionIfIdle(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  const nextThreadId =
    params.upstream_thread_id != null ? upstreamId(params.upstream_thread_id) : null;
  const nextMode =
    params.upstream_mode != null ? opaqueId(params.upstream_mode, "upstream_mode") : null;
  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    if (!parsed) throwChatKeyError("chat session was not found");
    const payload = parsed.value;
    if (payload.session_mode === CHAT_SESSION_MODE_ATTACHED) {
      throwChatValueError("the selected Session is an attached host session");
    }
    if (payload.status === "closed") {
      throwChatKeyError("chat session was not found");
    }
    const identityChanges: JsonObject = {};
    if (nextThreadId !== null) identityChanges.upstream_thread_id = nextThreadId;
    if (nextMode !== null) identityChanges.upstream_mode = nextMode;
    if (nextThreadId !== null && nextThreadId !== payload.upstream_thread_id) {
      delete payload.latest_context_usage;
    }
    if (payload.active_turn_id) {
      if (Object.keys(identityChanges).length > 0) {
        Object.assign(payload, identityChanges);
        payload.updated_at = utcNowIso();
        await atomicWriteChatJson(sPath, payload, {
          preserveMode: true,
          numbers: parsed.numbers,
          paths,
        });
      }
      const out: JsonObject = { session: payload };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
      };
    }
    const now = utcNowIso();
    Object.assign(payload, {
      status: "ready",
      last_error_code: null,
      last_activity_at: now,
      ...identityChanges,
      updated_at: now,
    });
    await atomicWriteChatJson(sPath, payload, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    const out: JsonObject = { session: payload };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
    };
  }, { heldLocks });
}

export async function recordContextUsage(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const inputNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  const normalized = coerceContextUsage(params.value, inputNumbers);
  if (normalized === null) {
    throwChatValueError("unsupported chat session context usage");
  }
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(
    paths,
    [sPath],
    async () => {
      const parsed = await loadSessionParsed(sPath, paths);
      if (parsed === null) throwChatKeyError("chat session was not found");
      const payload = parsed.value;
      if (jsonDeepEqualWithNumbers(payload.latest_context_usage, parsed.numbers, normalized, undefined)) {
        const out: JsonObject = { session: payload };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
        };
      }
      payload.latest_context_usage = normalized;
      parsed.numbers.get(payload)?.delete("latest_context_usage");
      await atomicWriteChatJson(sPath, payload, {
        preserveMode: true,
        numbers: parsed.numbers,
        paths,
      });
      const out: JsonObject = { session: payload };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
      };
    },
    { heldLocks },
  );
}

export async function releaseActiveTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const turnId = String(params.turn_id);
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    if (!parsed) throwChatKeyError("chat session was not found");
    const payload = parsed.value;
    if (payload.active_turn_id !== turnId) {
      return { released: false };
    }
    payload.status = "ready";
    payload.active_turn_id = null;
    payload.updated_at = utcNowIso();
    if (params.set_last_activity_at === true) {
      payload.last_activity_at = params.last_activity_at ?? null;
    }
    if (params.set_last_error_code === true) {
      payload.last_error_code = params.last_error_code ?? null;
    }
    await atomicWriteChatJson(sPath, payload, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    return { released: true };
  }, { heldLocks });
}

export async function iterSessionMetadata(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const goalId = typeof params.goal_id === "string" && params.goal_id ? params.goal_id : null;
  const agentId = typeof params.agent_id === "string" && params.agent_id ? params.agent_id : null;
  const channelId =
    typeof params.channel_id === "string" && params.channel_id ? params.channel_id : null;
  const entries: JsonObject[] = [];
  const errors: JsonObject[] = [];
  const numbers: SourceNumbers = new WeakMap();
  try {
    await assertContainedNonSymlink(paths, paths.sessionsRoot);
  } catch (error) {
    errors.push({
      path: paths.sessionsRoot,
      kind: "os",
      message: error instanceof Error ? error.message : String(error),
    });
    return { entries, errors };
  }
  let dirEntries;
  try {
    dirEntries = await readdir(paths.sessionsRoot, { withFileTypes: true });
  } catch (error) {
    errors.push({
      path: paths.sessionsRoot,
      kind: "os",
      message: error instanceof Error ? error.message : String(error),
    });
    return { entries, errors };
  }
  for (const entry of dirEntries) {
    if (!entry.isDirectory()) continue;
    const sPath = join(paths.sessionsRoot, entry.name, "session.json");
    try {
      await assertContainedNonSymlink(paths, sPath);
      let info;
      try {
        info = await lstat(sPath);
      } catch (error) {
        if (nodeErrCode(error) === "ENOENT") {
          errors.push({ path: sPath, kind: "value", message: "unreadable or empty session metadata" });
          continue;
        }
        throw error;
      }
      if (info.isSymbolicLink() || !info.isFile()) {
        throwChatOsError("session metadata must be a regular file", [sPath]);
      }
      const parsed = await readChatJsonParsed(sPath, paths);
      const payload = parsed.value;
      if (Object.keys(payload).length === 0) {
        errors.push({ path: sPath, kind: "value", message: "unreadable or empty session metadata" });
        continue;
      }
      if (payload.schema_version !== CHAT_SESSION_SCHEMA_VERSION) {
        errors.push({ path: sPath, kind: "value", message: "unrecognized session metadata" });
        continue;
      }
      if (
        (goalId !== null && payload.goal_id !== goalId) ||
        (agentId !== null && payload.agent_id !== agentId) ||
        (channelId !== null && sessionChannel(payload) !== channelId)
      ) {
        continue;
      }
      copySourceNumbersForTree(payload, parsed.numbers, numbers);
      entries.push({ path: sPath, session: payload });
    } catch (error) {
      errors.push({
        path: sPath,
        kind: "os",
        message: error instanceof Error ? error.message : String(error),
      });
    }
  }
  const out: JsonObject = { entries, errors };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}

export async function sessionCandidates(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const goalId = typeof params.goal_id === "string" ? params.goal_id : null;
  const agentId = String(params.agent_id ?? "");
  const channelId = typeof params.channel_id === "string" ? params.channel_id : null;
  if (goalId === null && channelId === null) {
    throwChatValueError("channel_id is required when goal_id is omitted");
  }
  const selectedChannel = channelId || `goal.${String(goalId ?? "")}`;
  await assertContainedNonSymlink(paths, paths.sessionsRoot);
  const dirEntries = await listDirEntriesSafe(paths.sessionsRoot);
  const candidates: JsonObject[] = [];
  const numbers: SourceNumbers = new WeakMap();
  for (const entry of dirEntries) {
    if (!entry.isDirectory()) continue;
    const sPath = join(paths.sessionsRoot, entry.name, "session.json");
    const parsed = await readChatJsonParsed(sPath, paths);
    const payload = parsed.value;
    if (
      payload.schema_version === CHAT_SESSION_SCHEMA_VERSION &&
      (goalId === null || payload.goal_id === goalId) &&
      payload.agent_id === agentId &&
      sessionChannel(payload) === selectedChannel
    ) {
      copySourceNumbersForTree(payload, parsed.numbers, numbers);
      candidates.push(payload);
    }
  }
  const out: JsonObject = { candidates };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}

export async function listSessions(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const meta = await iterSessionMetadata(params);
  const entries = Array.isArray(meta.entries) ? (meta.entries as JsonObject[]) : [];
  const metaNumbers: SourceNumbers = new WeakMap();
  applySourceNumberTokens(meta, meta.source_number_tokens, metaNumbers);
  const rows: JsonObject[] = [];
  const rowNumbers: SourceNumbers = new WeakMap();
  for (const entry of entries) {
    if (!isRecord(entry.session)) continue;
    const pub = await buildPublicSession(paths, entry.session);
    copySourceNumbersForTree(pub, metaNumbers, rowNumbers);
    rows.push(pub);
  }
  rows.sort((a, b) => compareRecency(b, a));
  const out: JsonObject = { sessions: rows };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, rowNumbers),
  };
}

export async function publicSession(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const payload = isRecord(params.session) ? params.session : {};
  const numbers = applySourceNumberTokens(payload, params.source_number_tokens);
  const out: JsonObject = { session: await buildPublicSession(paths, payload) };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}

export async function sessionSnapshot(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const strictMessages = params.strict_messages === true;
  const parsed = await loadSessionParsed(sessionPath(paths, sessionId), paths);
  if (!parsed) throwChatKeyError("chat session was not found");
  const payload = parsed.value;
  const activeTurnId =
    typeof payload.active_turn_id === "string" ? payload.active_turn_id : "";
  const activeParsed = activeTurnId
    ? await loadTurnFromPath(turnPath(paths, sessionId, activeTurnId), paths)
    : null;
  const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, strictMessages);
  const pubSession = await buildPublicSession(paths, payload);
  const pubActive = publicChatTurn(activeParsed?.value ?? null);
  const numbers: SourceNumbers = new WeakMap();
  copySourceNumbersForTree(pubSession, parsed.numbers, numbers);
  if (pubActive && activeParsed) {
    copySourceNumbersForTree(pubActive, activeParsed.numbers, numbers);
  }
  for (const row of history.rows) {
    copySourceNumbersForTree(row, history.numbers, numbers);
  }
  const out: JsonObject = {
    ok: true,
    schema_version: CHAT_STORE_SCHEMA_VERSION,
    session: pubSession,
    messages: history.rows,
    active_turn: pubActive,
    ...(history.digestHex !== null ? { journal_sha256: history.digestHex } : {}),
  };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}

export async function appendMessage(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const mPath = messagesPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  const explicitMessageId =
    typeof params.message_id === "string" && params.message_id ? params.message_id : null;
  const origin = typeof params.origin === "string" && params.origin ? params.origin : null;
  const returnSourceMessageId =
    typeof params.return_source_message_id === "string"
      ? params.return_source_message_id
      : null;
  const archiveChecked = params.archive_checked === true;
  const inputNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  const attachments = Array.isArray(params.attachments)
    ? (params.attachments as JsonObject[])
    : null;
  const uploads = Array.isArray(params.uploads) ? (params.uploads as JsonObject[]) : null;
  const goalDraft = isRecord(params.goal_draft) ? params.goal_draft : null;
  const gitChanges =
    isRecord(params.git_changes) && Object.keys(params.git_changes).length > 0
      ? params.git_changes
      : null;
  const role = String(params.role ?? "");
  const turnId = typeof params.turn_id === "string" && params.turn_id ? params.turn_id : null;
  const returnDispatchProvider =
    typeof params.return_dispatch_provider === "string" && params.return_dispatch_provider
      ? params.return_dispatch_provider
      : null;

  return await withChatLocks(paths, [mPath], async () => {
    const candidateId = opaqueId(
      explicitMessageId || randomUUID().replaceAll("-", ""),
      "message_id",
    );
    const candidateTurnId = turnId ? opaqueId(turnId, "turn_id") : null;
    if (explicitMessageId) {
      const checkAnchor = origin === "manager_followup" && returnSourceMessageId !== null;
      const parsed = await readJsonlParsed(mPath, {
        strict: checkAnchor,
        raiseOnError: checkAnchor,
        paths,
      });
      const candidate: JsonObject = {
        schema_version: "loopx_chat_message_v1",
        message_id: candidateId,
        turn_id: candidateTurnId,
        role,
        text: String(params.text ?? ""),
        ...(origin ? { origin: opaqueId(origin, "origin") } : {}),
        ...(attachments && attachments.length > 0 ? { attachments } : {}),
        ...(uploads && uploads.length > 0 ? { uploads } : {}),
        ...(goalDraft && role === "agent" ? { goal_draft: goalDraft } : {}),
        ...(gitChanges && role === "agent" ? { git_changes: gitChanges } : {}),
        ...(returnDispatchProvider && origin === "manager_followup" && role === "agent"
          ? { return_dispatch_provider: opaqueId(returnDispatchProvider, "return_dispatch_provider") }
          : {}),
      };
      for (const existing of parsed.rows) {
        if (existing.message_id === candidateId) {
          requireMatchingMessageReplay(existing, candidate, parsed.numbers, inputNumbers);
          const out: JsonObject = { message: existing };
          return {
            ...out,
            source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
          };
        }
      }
      const sourceStillLive =
        checkAnchor &&
        parsed.rows.some(
          (row) =>
            row.message_id === returnSourceMessageId &&
            row.schema_version === "loopx_chat_message_v1" &&
            row.role === "user" &&
            row.turn_id === candidateTurnId,
        );
      if (origin === "manager_followup" && !sourceStillLive && !archiveChecked) {
        const cand: JsonObject = { ...candidate, created_at: utcNowIso() };
        const outNumbers: SourceNumbers = new WeakMap();
        copySourceNumbersForTree(candidate, inputNumbers, outNumbers);
        const topTokens = inputNumbers.get(candidate);
        if (topTokens) outNumbers.set(cand, new Map(topTokens));
        const out: JsonObject = {
          needs_archive_check: true,
          candidate: cand,
        };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, outNumbers),
        };
      }
    }
    const appended = await appendMessageUnderLock(
      paths,
      sessionId,
      {
        role,
        text: String(params.text ?? ""),
        turnId: candidateTurnId,
        attachments,
        uploads,
        origin,
        messageId: explicitMessageId,
        goalDraft,
        gitChanges,
        returnDispatchProvider,
      },
      inputNumbers,
    );
    dropHistoryCacheForSession(paths, sessionId);
    const out: JsonObject = { message: appended.row };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, appended.numbers),
    };
  }, { heldLocks });
}

export async function readMessages(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const strict = params.strict === true;
  const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, strict);
  const out: JsonObject = {
    messages: history.rows,
    ...(history.digestHex !== null ? { journal_sha256: history.digestHex } : {}),
  };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, history.numbers),
  };
}

export async function readHistoryMessage(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const messageId = String(params.message_id);
  const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, true);
  const matches = history.rows.filter((row) => row.message_id === messageId);
  if (matches.length === 1) {
    const out: JsonObject = { message: matches[0] };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, history.numbers),
    };
  }
  if (matches.length > 1) {
    throwChatKeyError("message unavailable");
  }
  return { message: null };
}

export async function invalidateSessionCaches(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  dropHistoryCacheForSession(paths, sessionId);
  return { ok: true };
}

export async function preparedManagedTurnRequest(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const turnToken =
    params.turn_id !== null && params.turn_id !== undefined
      ? opaqueId(params.turn_id, "turn_id")
      : null;
  const includeAcceptedQueued = params.include_accepted_queued === true;
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const session = await loadSessionFromPath(sPath, paths);
    const activeId = session?.active_turn_id ?? null;
    const turnsDir = join(sessionDir(paths, sessionId), "turns");
    await assertContainedNonSymlink(paths, turnsDir);
    const names = await listDirSafe(turnsDir);
    const prepared: { value: JsonObject; numbers: SourceNumbers }[] = [];
    for (const name of names) {
      if (!name.endsWith(".json") || name.endsWith(".events.json")) continue;
      const parsed = await readChatJsonParsed(join(turnsDir, name), paths);
      const payload = parsed.value;
      if (payload.schema_version !== CHAT_TURN_SCHEMA_VERSION) continue;
      const hasPrepared =
        Object.hasOwn(payload, "_acceptance") ||
        (includeAcceptedQueued &&
          payload.turn_id === activeId &&
          payload.status === "queued");
      if (!hasPrepared) continue;
      const matched =
        turnToken !== null
          ? payload.turn_id === turnToken
          : typeof payload.status === "string" && !TERMINAL_TURN_STATES.has(payload.status);
      if (matched) prepared.push(parsed);
    }
    if (prepared.length === 0) return { request: null };
    if (prepared.length !== 1) {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    const turn = prepared[0].value;
    const numbers: SourceNumbers = new WeakMap();
    copySourceNumbersForTree(turn, prepared[0].numbers, numbers);
    const acceptance = turn._acceptance;
    let attachments: unknown;
    let displayMessage: unknown;
    if (acceptance === null || acceptance === undefined) {
      const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, false);
      const matchingMsgs = history.rows.filter(
        (m) => m.turn_id === turn.turn_id && m.role === "user",
      );
      if (matchingMsgs.length !== 1) {
        throwChatValueError("chat turn acceptance state is inconsistent");
      }
      copySourceNumbersForTree(matchingMsgs[0], history.numbers, numbers);
      attachments = matchingMsgs[0].attachments ?? null;
      displayMessage = matchingMsgs[0].text;
    } else {
      if (
        !isRecord(acceptance) ||
        acceptance.schema_version !== CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA ||
        acceptance.phase !== "prepared"
      ) {
        throwChatValueError("chat turn acceptance state is inconsistent");
      }
      attachments = acceptance.attachments ?? null;
      displayMessage = acceptance.display_message;
    }
    if (typeof turn.message !== "string" || typeof displayMessage !== "string") {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    if (
      attachments !== null &&
      attachments !== undefined &&
      (!Array.isArray(attachments) || attachments.some((item) => !isRecord(item)))
    ) {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    const loopxExecution = Object.hasOwn(turn, "loopx_execution")
      ? turn.loopx_execution
      : false;
    const loopxRequest = Object.hasOwn(turn, "loopx_request")
      ? turn.loopx_request
      : null;
    if (
      typeof loopxExecution !== "boolean" ||
      (loopxRequest !== null && !isRecord(loopxRequest))
    ) {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    const out: JsonObject = {
      request: {
        client_turn_id: opaqueId(turn.client_turn_id, "client_turn_id"),
        message: turn.message,
        attachments: attachments ?? null,
        origin: opaqueId(turn.origin, "origin"),
        display_message: displayMessage,
        loopx_execution: loopxExecution,
        loopx_request: loopxRequest,
      },
    };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, numbers),
    };
  }, { heldLocks });
}

function buildAcceptanceFacts(input: {
  sessionId: string;
  clientTurnId: string;
  message: string;
  displayMessage: string;
  attachments: JsonObject[] | null;
  uploads: JsonObject[] | null;
  origin: string;
  loopxExecution: boolean;
  loopxRequest: JsonObject | null;
  inputNumbers: SourceNumbers;
  candidateTurnId: string;
  candidateMessageId: string;
  acceptedAt: string;
  session: JsonObject | null;
  activeTurn: JsonObject | null;
  matchingTurn: JsonObject | null;
  matchingNumbers: SourceNumbers | undefined;
  turns: JsonObject[];
  messages: JsonObject[];
  messageNumbers: SourceNumbers;
  queuedEvents: JsonObject[];
  eventNumbers: SourceNumbers;
  queuedResume: JsonObject | null;
}): JsonObject {
  const turnFacts = (turn: JsonObject | null, nums?: SourceNumbers): JsonObject | null => {
    if (!turn) return null;
    const rawAcc = turn._acceptance;
    let acceptance: JsonObject | null = null;
    if (rawAcc !== null && rawAcc !== undefined) {
      acceptance = !isRecord(rawAcc)
        ? { schema_version: null }
        : {
            schema_version: rawAcc.schema_version ?? null,
            phase: rawAcc.phase ?? null,
            request_sha256: rawAcc.request_sha256 ?? null,
            message_id: rawAcc.message_id ?? null,
            display_message_sha256: textDigest(rawAcc.display_message),
            attachments_sha256: attachmentDigest(rawAcc.attachments, turn.uploads, nums),
          };
    }
    return {
      turn_id: turn.turn_id ?? null,
      client_turn_id: turn.client_turn_id ?? null,
      status: turn.status ?? null,
      execution_message_sha256: textDigest(turn.message),
      origin: turn.origin ?? null,
      loopx_execution: Boolean(turn.loopx_execution ?? false),
      loopx_request_sha256: jsonDigest(turn.loopx_request ?? null, nums),
      acceptance,
    };
  };
  const matchTid = input.matchingTurn ? String(input.matchingTurn.turn_id ?? "") : null;
  let transcriptCount = 0;
  let firstMsg: JsonObject | null = null;
  if (matchTid !== null) {
    for (const msg of input.messages) {
      if (msg.role === "user" && msg.turn_id === matchTid) {
        transcriptCount += 1;
        if (transcriptCount === 1) firstMsg = msg;
      }
    }
  }
  const transcript: JsonObject =
    transcriptCount === 1 && firstMsg
      ? {
          count: 1,
          message_id: firstMsg.message_id ?? null,
          display_message_sha256: textDigest(firstMsg.text),
          attachments_sha256: attachmentDigest(
            firstMsg.attachments,
            firstMsg.uploads,
            input.messageNumbers,
          ),
          origin: firstMsg.origin ?? null,
        }
      : { count: transcriptCount };

  let queuedEvCount = 0;
  let firstEv: JsonObject | null = null;
  for (const ev of input.queuedEvents) {
    if (ev.kind === "turn.queued") {
      queuedEvCount += 1;
      if (queuedEvCount === 1) firstEv = ev;
    }
  }
  const queuedEvent: JsonObject =
    queuedEvCount === 1 && firstEv
      ? { count: 1, payload_sha256: jsonDigest(firstEv.payload ?? null, input.eventNumbers) }
      : { count: queuedEvCount };

  let preparedCount = 0;
  let firstPrep: JsonObject | null = null;
  for (const t of input.turns) {
    if (
      Object.hasOwn(t, "_acceptance") &&
      (typeof t.status !== "string" || !TERMINAL_TURN_STATES.has(t.status))
    ) {
      preparedCount += 1;
      if (preparedCount === 1) firstPrep = t;
    }
  }
  const preparedTurn: JsonObject =
    preparedCount === 1 && firstPrep
      ? {
          count: 1,
          turn_id: firstPrep.turn_id ?? null,
          client_turn_id: firstPrep.client_turn_id ?? null,
        }
      : { count: preparedCount };

  return {
    schema_version: CHAT_TURN_ACCEPTANCE_REQUEST_SCHEMA,
    ...(input.queuedResume !== null ? { queued_resume: input.queuedResume } : {}),
    request: {
      session_id: input.sessionId,
      client_turn_id: input.clientTurnId,
      execution_message_sha256: textDigest(input.message),
      display_message_sha256: textDigest(input.displayMessage),
      attachments_sha256: attachmentDigest(
        input.attachments,
        input.uploads,
        input.inputNumbers,
      ),
      origin: input.origin,
      loopx_execution: input.loopxExecution,
      loopx_request_sha256: jsonDigest(input.loopxRequest, input.inputNumbers),
    },
    candidate: {
      turn_id: input.candidateTurnId,
      message_id: input.candidateMessageId,
      accepted_at: input.acceptedAt,
    },
    session: input.session
      ? {
          status: input.session.status ?? null,
          active_turn_id: input.session.active_turn_id ?? null,
        }
      : null,
    active_turn: input.activeTurn
      ? {
          turn_id: input.activeTurn.turn_id ?? null,
          status: input.activeTurn.status ?? null,
        }
      : null,
    matching_turn: turnFacts(input.matchingTurn, input.matchingNumbers),
    transcript,
    queued_event: queuedEvent,
    prepared_turn: preparedTurn,
  };
}

export async function acceptManagedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const clientId = opaqueId(params.client_turn_id, "client_turn_id");
  const origin = opaqueId(params.origin ?? "web", "origin");
  const executionMessage = String(params.message ?? "");
  const visibleMessage =
    params.display_message === null || params.display_message === undefined
      ? executionMessage
      : String(params.display_message);
  const inputNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  const rawAttachments = Array.isArray(params.attachments)
    ? (params.attachments as JsonObject[])
    : null;
  const normalizedAttachments =
    rawAttachments && rawAttachments.length > 0 ? rawAttachments : null;
  const rawUploads = Array.isArray(params.uploads) ? (params.uploads as JsonObject[]) : null;
  const normalizedUploads = rawUploads && rawUploads.length > 0 ? rawUploads : null;
  const loopxExecution = params.loopx_execution === true;
  const loopxRequest = isRecord(params.loopx_request) ? params.loopx_request : null;
  const automaticContinuation =
    typeof params.automatic_continuation === "boolean"
      ? params.automatic_continuation
      : null;
  const managedWakeId =
    typeof params.managed_wake_id === "string" && params.managed_wake_id
      ? params.managed_wake_id
      : null;
  const expectedUpdatedAt =
    typeof params.expected_updated_at === "string" ? params.expected_updated_at : null;
  const resumeQueuedTurnId =
    typeof params.resume_queued_turn_id === "string"
      ? params.resume_queued_turn_id
      : null;
  const candidateTurnId = randomUUID().replaceAll("-", "");
  const candidateMessageId = randomUUID().replaceAll("-", "");
  const acceptedAt = utcNowIso();
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(paths, [paths.runtimeActivationPath, sPath], async () => {
    const turnsDir = join(sessionDir(paths, sessionId), "turns");
    await assertContainedNonSymlink(paths, turnsDir);
    const names = await listDirSafe(turnsDir);
    const hintTurnId =
      typeof params.hint_turn_id === "string" && params.hint_turn_id
        ? params.hint_turn_id
        : null;
    const turns: JsonObject[] = [];
    let existing: JsonObject | null = null;
    let existingNumbers: SourceNumbers | undefined;
    if (hintTurnId !== null && resumeQueuedTurnId === null) {
      const hintPath = turnPath(paths, sessionId, hintTurnId);
      try {
        const hintParsed = await readStrictTurnState(hintPath, sessionId, hintTurnId, paths);
        const h = hintParsed.value;
        if (
          h.schema_version === CHAT_TURN_SCHEMA_VERSION &&
          h.session_id === sessionId &&
          h.turn_id === hintTurnId &&
          h.client_turn_id === clientId &&
          typeof h.status === "string" &&
          TERMINAL_TURN_STATES.has(h.status) &&
          !Object.hasOwn(h, "_acceptance")
        ) {
          existing = h;
          existingNumbers = hintParsed.numbers;
          turns.push(h);
        }
      } catch {
        // Fall through to strict directory scan when hint is stale or unreadable.
      }
    }
    if (existing === null) {
      for (const name of names) {
      if (!name.endsWith(".json") || name.endsWith(".events.json")) continue;
      const stem = name.slice(0, -".json".length);
      const tFile = join(turnsDir, name);
      let parsed;
      try {
        parsed = await readStrictTurnState(tFile, sessionId, stem, paths);
      } catch {
        throwChatAcceptanceReadError(
          "Existing Chat Turn state could not be verified; retry the same client_turn_id.",
        );
      }
      const turn = parsed.value;
      if (existing === null && turn.client_turn_id === clientId) {
        if (
          turn.schema_version !== CHAT_TURN_SCHEMA_VERSION ||
          turn.session_id !== sessionId ||
          turn.turn_id !== stem ||
          turn.client_turn_id !== clientId
        ) {
          throwChatAcceptanceReadError(
            "Matched Chat Turn is unavailable; retry the same client_turn_id.",
          );
        }
        existing = turn;
        existingNumbers = parsed.numbers;
        if (
          typeof turn.status === "string" &&
          TERMINAL_TURN_STATES.has(turn.status) &&
          !Object.hasOwn(turn, "_acceptance")
        ) {
          turns.push(turn);
          break;
        }
      }
        turns.push(turn);
      }
    }
    const sessionParsed = await loadSessionParsed(sPath, paths);
    const session = sessionParsed?.value ?? null;
    const activeTurnId =
      session && typeof session.active_turn_id === "string" ? session.active_turn_id : "";
    const activeParsed = activeTurnId
      ? await loadTurnFromPath(turnPath(paths, sessionId, activeTurnId), paths)
      : null;
    const existingTurnId =
      existing && typeof existing.turn_id === "string" ? existing.turn_id : null;
    const msgResult = await readPagedHistoryMessagesUnlocked(
      paths,
      sessionId,
      resumeQueuedTurnId !== null,
    );
    let evResult: { rows: JsonObject[]; numbers: SourceNumbers } = {
      rows: [],
      numbers: new WeakMap<object, Map<string, string>>(),
    };
    if (existingTurnId !== null) {
      const ePath = eventPath(paths, sessionId, existingTurnId);
      await assertContainedNonSymlink(paths, ePath);
      evResult = await readJsonlParsed(ePath, {
        strict: resumeQueuedTurnId !== null,
        raiseOnError: resumeQueuedTurnId !== null,
        paths,
      });
    }

    let queuedResume: JsonObject | null = null;
    if (resumeQueuedTurnId !== null) {
      if (
        !session ||
        !expectedUpdatedAt ||
        session.updated_at !== expectedUpdatedAt
      ) {
        throwChatTurnPreconditionFailedError("chat session changed before recovery");
      }
      const turn = existing ?? {};
      queuedResume = {
        turn_id: resumeQueuedTurnId,
        session_mode: session.session_mode ?? null,
        adapter_kind: session.adapter_kind ?? null,
        managed_member: Boolean(session.managed_agent_id),
        last_error_code: session.last_error_code ?? null,
        continue_goal: session.continue_goal ?? null,
        queued_count: turns.filter((t) => t.status === "queued").length,
        client_count: turns.filter((t) => t.client_turn_id === clientId).length,
        event_count: evResult.rows.length,
        message_count: msgResult.rows.filter((m) => m.turn_id === turn.turn_id).length,
        has_files: Boolean(turn.attachments || turn.uploads),
        execution: {
          started_at: turn.started_at != null,
          first_event_at: turn.first_event_at != null,
          completed_at: turn.completed_at != null,
          upstream_turn_id: turn.upstream_turn_id != null,
          response: turn.response != null,
          error_code: turn.error_code != null,
          error: turn.error != null,
        },
        delta_count: turn.delta_count ?? null,
      };
    }

    const facts = buildAcceptanceFacts({
      sessionId,
      clientTurnId: clientId,
      message: executionMessage,
      displayMessage: visibleMessage,
      attachments: normalizedAttachments,
      uploads: normalizedUploads,
      origin,
      loopxExecution,
      loopxRequest,
      inputNumbers,
      candidateTurnId,
      candidateMessageId,
      acceptedAt,
      session,
      activeTurn: activeParsed?.value ?? null,
      matchingTurn: existing,
      matchingNumbers: existingNumbers,
      turns,
      messages: msgResult.rows,
      messageNumbers: msgResult.numbers,
      queuedEvents: evResult.rows,
      eventNumbers: evResult.numbers,
      queuedResume,
    });
    const plan = planChatTurnAcceptance(facts);
    if (plan.kind === "rejected") {
      if (plan.code === "session_not_found" || plan.code === "session_closed") {
        throwChatKeyError("chat session was not found");
      }
      if (plan.code === "request_conflict") {
        throwChatTurnReplayConflictError("client_turn_id already belongs to a different request");
      }
      if (plan.code === "active_turn_conflict") {
        throwChatRuntimeError(plan.active_turn_id || "chat session already has an active turn");
      }
      if (plan.code === "original_request_unavailable") {
        throwChatValueError("client_turn_id original request is unavailable");
      }
      throwChatTurnReplayConflictError("chat turn acceptance state is inconsistent");
    }

    const dispatchRequired = plan.dispatch.kind === "required";
    const dispatchReason =
      plan.dispatch.kind === "not_required" ? plan.dispatch.reason : null;
    if (resumeQueuedTurnId !== null) {
      if (
        plan.resumed_turn_id !== resumeQueuedTurnId ||
        plan.turn_id !== resumeQueuedTurnId ||
        plan.disposition !== "replayed" ||
        !dispatchRequired
      ) {
        throwChatTurnPreconditionFailedError("the original queued Turn could not be verified");
      }
    } else if (
      expectedUpdatedAt !== null &&
      dispatchRequired &&
      (!session ||
        session.updated_at !== expectedUpdatedAt ||
        turns.some((t) => t.status === "queued"))
    ) {
      throwChatTurnPreconditionFailedError("chat session changed before launch");
    }

    let turnPayload: JsonObject;
    let turnNumbers: SourceNumbers;
    const droppedKeys: [string, string][] = [];
    if (plan.writes.prepare_turn) {
      if (plan.turn_id !== candidateTurnId) {
        throwChatValueError("chat turn acceptance selected an invalid candidate");
      }
      turnPayload = {
        schema_version: CHAT_TURN_SCHEMA_VERSION,
        turn_id: candidateTurnId,
        session_id: sessionId,
        client_turn_id: clientId,
        status: "queued",
        message: executionMessage,
        origin,
        ...(normalizedUploads ? { uploads: normalizedUploads } : {}),
        upstream_turn_id: null,
        response: null,
        error_code: null,
        error: null,
        created_at: acceptedAt,
        started_at: null,
        first_event_at: null,
        completed_at: null,
        last_activity_at: acceptedAt,
        delta_count: 0,
        sse_reconnect_count: 0,
        ...(loopxExecution ? { loopx_execution: true, loopx_request: loopxRequest } : {}),
        ...(loopxExecution && managedWakeId ? { _managed_wake_id: managedWakeId } : {}),
        ...(loopxExecution && automaticContinuation !== null
          ? { _automatic_continuation: automaticContinuation }
          : {}),
        _acceptance: {
          schema_version: CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA,
          phase: "prepared",
          request_sha256: plan.request_sha256,
          message_id: plan.message_id,
          display_message: visibleMessage,
          attachments: normalizedAttachments,
        },
      };
      turnNumbers = inputNumbers;
      await atomicWriteChatJson(turnPath(paths, sessionId, candidateTurnId), turnPayload, {
        numbers: turnNumbers,
        paths,
      });
    } else {
      if (!existing || plan.turn_id !== existingTurnId) {
        throwChatValueError("chat turn acceptance selected an invalid replay");
      }
      turnPayload = existing;
      turnNumbers = existingNumbers ?? new WeakMap();
    }

    if (plan.writes.activate_session) {
      if (!session || !sessionParsed) {
        throwChatKeyError("chat session was not found");
      }
      session.status = "busy";
      session.active_turn_id = plan.turn_id;
      session.last_activity_at = acceptedAt;
      session.updated_at = utcNowIso();
      await atomicWriteChatJson(sPath, session, {
        preserveMode: true,
        numbers: sessionParsed.numbers,
        paths,
      });
    }
    if (plan.writes.append_message) {
      const mPath = messagesPath(paths, sessionId);
      await withChatLocks(paths, [mPath], () =>
        appendMessageUnderLock(
          paths,
          sessionId,
          {
            role: "user",
            text: visibleMessage,
            turnId: plan.turn_id,
            attachments: normalizedAttachments,
            uploads: normalizedUploads,
            origin,
            messageId: plan.message_id,
          },
          inputNumbers,
        ),
      );
      dropHistoryCacheForSession(paths, sessionId);
    }
    if (plan.writes.append_queued_event) {
      const ePath = eventPath(paths, sessionId, plan.turn_id);
      await withChatLocks(paths, [ePath], () =>
        appendEventsUnderLock(ePath, [{ kind: "turn.queued", payload: {} }], undefined, paths),
      );
      droppedKeys.push([sessionId, plan.turn_id]);
    }
    const targetTurnPath = turnPath(paths, sessionId, plan.turn_id);
    if (plan.writes.settle_turn) {
      const settled = await withChatLocks(paths, [targetTurnPath], async () => {
        const cur = await loadTurnFromPath(targetTurnPath, paths);
        if (!cur) throwChatValueError("chat turn acceptance state is inconsistent");
        delete cur.value._acceptance;
        await atomicWriteChatJson(targetTurnPath, cur.value, {
          preserveMode: true,
          numbers: cur.numbers,
          paths,
        });
        return cur;
      });
      turnPayload = settled.value;
      turnNumbers = settled.numbers;
    } else {
      const reread = await loadTurnFromPath(targetTurnPath, paths);
      if (reread) {
        turnPayload = reread.value;
        turnNumbers = reread.numbers;
      }
    }
    const out: JsonObject = {
      turn: turnPayload,
      created: plan.created,
      dispatch_required: dispatchRequired,
      dispatch_reason: dispatchReason,
      turn_path: targetTurnPath,
      dropped_keys: droppedKeys,
    };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, turnNumbers),
    };
  }, { heldLocks });
}

export async function claimNextQueuedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const hostClaimId =
    typeof params.host_claim_id === "string" && params.host_claim_id
      ? params.host_claim_id
      : null;
  const admittedGoalInstanceId =
    typeof params.admitted_goal_instance_id === "string" && params.admitted_goal_instance_id
      ? params.admitted_goal_instance_id
      : null;
  const onlyTurnId =
    typeof params.turn_id === "string" && params.turn_id ? params.turn_id : null;
  const precheckActive = params.precheck_active === true;
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(paths, [sPath], async () => {
    const sessionParsed = await loadSessionParsed(sPath, paths);
    if (!sessionParsed) throwChatKeyError("chat session was not found");
    const session = sessionParsed.value;
    if (session.status === "closed") return { turn: null, status: "closed" };
    const activeTurnId = String(session.active_turn_id ?? "");
    if (activeTurnId) {
      const activeParsed = await loadTurnFromPath(
        turnPath(paths, sessionId, activeTurnId),
        paths,
      );
      const active = activeParsed?.value;
      if (
        active &&
        hostClaimId &&
        active.host_claim_id === hostClaimId &&
        (active.status === "starting" || active.status === "running")
      ) {
        if (
          admittedGoalInstanceId !== null &&
          (active.goal_instance_id !== admittedGoalInstanceId ||
            active.admitted_goal_instance_id !== admittedGoalInstanceId)
        ) {
          throwChatValueError("active Turn Goal instance admission is invalid");
        }
        const out: JsonObject = { turn: active, status: "active_replay" };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, activeParsed.numbers),
        };
      }
      return { turn: null, status: "active_busy" };
    }
    if (precheckActive) {
      return { turn: null, status: "idle" };
    }
    const settled = await settleExpiredQueuedTurnsUnlocked(paths, sessionId, Date.now());
    const droppedKeys = [...settled.droppedKeys];
    const candidates =
      onlyTurnId !== null
        ? settled.turns.filter((t) => String(t.turn_id ?? "") === onlyTurnId)
        : settled.turns;
    for (const turn of candidates) {
      const turnId = String(turn.turn_id);
      if (
        admittedGoalInstanceId !== null &&
        turn.goal_instance_id !== admittedGoalInstanceId
      ) {
        throwChatValueError("queued Turn Goal instance does not match its Session");
      }
      try {
        const mPath = messagesPath(paths, sessionId);
        const ePath = eventPath(paths, sessionId, turnId);
        await withChatLocks(paths, [mPath, ePath], () =>
          recoverQueuedTurnInputUnlocked(paths, sessionId, turn, settled.numbers),
        );
      } catch (error) {
        if (
          typeof error === "object" &&
          error !== null &&
          "code" in error &&
          (error as { code?: unknown }).code === "chat_attachment_recovery_error"
        ) {
          await failUnrecoverableQueuedTurnUnlocked(
            paths,
            sessionId,
            turnId,
            QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
            error instanceof Error ? error.message : "queued Turn attachments invalid",
          );
          droppedKeys.push([sessionId, turnId]);
          if (onlyTurnId !== null) {
            return { turn: null, status: "quarantined", dropped_keys: droppedKeys };
          }
          continue;
        }
        throw error;
      }
      let claimedTurn = turn;
      let claimedNumbers = settled.numbers;
      if (hostClaimId) {
        const nowText = utcNowIso();
        const tPath = turnPath(paths, sessionId, turnId);
        const ePath = eventPath(paths, sessionId, turnId);
        const claimRes = await withChatLocks(paths, [tPath, ePath], async () => {
          const curParsed = await loadTurnFromPath(tPath, paths);
          const cur = curParsed?.value;
          if (!cur || cur.status !== "queued") return null;
          cur.status = "running";
          cur.host_claim_id = opaqueId(hostClaimId, "host_claim_id");
          if (admittedGoalInstanceId !== null) {
            cur.admitted_goal_instance_id = opaqueId(
              admittedGoalInstanceId,
              "admitted_goal_instance_id",
            );
          }
          cur.started_at = cur.started_at || nowText;
          cur.last_activity_at = nowText;
          await atomicWriteChatJson(tPath, cur, {
            preserveMode: true,
            numbers: curParsed.numbers,
            paths,
          });
          await appendEventsUnderLock(
            ePath,
            [{ kind: "turn.claimed_by_attached_host", payload: { host_claim_id: hostClaimId } }],
            undefined,
            paths,
          );
          return curParsed;
        });
        if (!claimRes) {
          return { turn: null, dropped_keys: droppedKeys };
        }
        claimedTurn = claimRes.value;
        claimedNumbers = claimRes.numbers;
        droppedKeys.push([sessionId, turnId]);
      }
      const now = utcNowIso();
      session.status = "busy";
      session.active_turn_id = turnId;
      session.last_activity_at = now;
      session.updated_at = now;
      await atomicWriteChatJson(sPath, session, {
        preserveMode: true,
        numbers: sessionParsed.numbers,
        paths,
      });
      const out: JsonObject = { turn: claimedTurn, dropped_keys: droppedKeys };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, claimedNumbers),
      };
    }
    return { turn: null, dropped_keys: droppedKeys };
  }, { heldLocks });
}

export async function closeSessionIfIdle(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const expectedMode = String(params.expected_mode ?? "");
  const modeError = String(params.mode_error ?? "session mode mismatch");
  const activeError = String(params.active_error ?? "session_turn_active");
  const queueError = String(params.queue_error ?? "session_queue_pending");
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    if (!parsed) return { closed: false };
    const session = parsed.value;
    if (session.session_mode !== expectedMode) {
      throwChatValueError(modeError);
    }
    if (session.status === "closed") {
      return { closed: true };
    }
    const activeTurnId = String(session.active_turn_id ?? "");
    if (activeTurnId) {
      const active = (await loadTurnFromPath(turnPath(paths, sessionId, activeTurnId), paths))
        ?.value;
      if (!active || typeof active.status !== "string" || !TERMINAL_TURN_STATES.has(active.status)) {
        throwChatRuntimeError(activeError);
      }
    }
    const settled = await settleExpiredQueuedTurnsUnlocked(paths, sessionId, Date.now());
    if (settled.turns.length > 0) {
      throwChatRuntimeError(queueError);
    }
    const now = utcNowIso();
    session.status = "closed";
    session.active_turn_id = null;
    session.last_activity_at = now;
    session.updated_at = now;
    await atomicWriteChatJson(sPath, session, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    return { closed: true, dropped_keys: settled.droppedKeys };
  }, { heldLocks });
}

export async function handoffCheck(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const expected = isRecord(params.expected) ? params.expected : {};
  const expectedNumbers = applySourceNumberTokens(expected, params.source_number_tokens);
  const sid = String(expected.session_id ?? "");
  const sPath = sessionPath(paths, sid);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const parsed = await loadSessionParsed(sPath, paths);
    const row = parsed?.value;
    const settled = await settleExpiredQueuedTurnsUnlocked(paths, sid, Date.now());
    if (
      !row ||
      !jsonDeepEqualWithNumbers(row, parsed.numbers, expected, expectedNumbers) ||
      row.status !== "ready" ||
      row.active_turn_id !== null ||
      settled.turns.length > 0
    ) {
      throwChatRuntimeError("managed_session_changed");
    }
    const out: JsonObject = { session: row, dropped_keys: settled.droppedKeys };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
    };
  }, { heldLocks });
}

export async function handoffCommit(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const updated = isRecord(params.updated) ? params.updated : {};
  const numbers = applySourceNumberTokens(updated, params.source_number_tokens);
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    await atomicWriteChatJson(sPath, updated, { preserveMode: true, numbers, paths });
    const out: JsonObject = { session: updated };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, numbers),
    };
  }, { heldLocks });
}

export async function loadUnconsumedInitialInput(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const target = join(sessionDir(paths, sessionId), "initial_input.json");
  await assertContainedNonSymlink(paths, target);
  let info;
  try {
    info = await lstat(target);
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return { initial_input: null };
    throwChatOsError("initial_input.json is unreadable", [target]);
  }
  if (info.isSymbolicLink() || !info.isFile()) {
    throwChatOsError("initial_input.json must be a regular file", [target]);
  }
  const parsed = await readChatJsonParsed(target, paths);
  const payload = parsed.value;
  if (
    payload.schema_version !== MANAGED_INITIAL_INPUT_SCHEMA ||
    (typeof payload.consumed_turn_id === "string" && payload.consumed_turn_id.trim().length > 0)
  ) {
    return { initial_input: null };
  }
  const text = String(payload.text ?? "").trim();
  const attachments = Array.isArray(payload.attachments)
    ? payload.attachments.filter((row) => isRecord(row))
    : [];
  if (!text && attachments.length === 0) return { initial_input: null };
  const out: JsonObject = { initial_input: { text, attachments } };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
  };
}

export async function markInitialInputConsumed(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const turnId = opaqueId(params.turn_id, "turn_id");
  const target = join(sessionDir(paths, sessionId), "initial_input.json");
  await assertContainedNonSymlink(paths, target);
  let info;
  try {
    info = await lstat(target);
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return { ok: true };
    throwChatOsError("initial_input.json is unreadable", [target]);
  }
  if (info.isSymbolicLink() || !info.isFile()) {
    throwChatOsError("initial_input.json must be a regular file", [target]);
  }
  const parsed = await readChatJsonParsed(target, paths);
  const payload = parsed.value;
  if (
    Object.keys(payload).length === 0 ||
    (typeof payload.consumed_turn_id === "string" && payload.consumed_turn_id.trim().length > 0)
  ) {
    return { ok: true };
  }
  delete payload.text;
  delete payload.attachments;
  payload.consumed_turn_id = turnId;
  payload.consumed_at = utcNowIso();
  await atomicWriteChatJson(target, payload, {
    preserveMode: true,
    numbers: parsed.numbers,
    paths,
  });
  return { ok: true };
}
