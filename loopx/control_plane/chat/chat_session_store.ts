import { createHash, randomUUID } from "node:crypto";
import { chmod, lstat, mkdir, mkdtemp, open, readdir, rename, rm } from "node:fs/promises";
import { basename, dirname, isAbsolute, join } from "node:path";
import {
  ASYNC_SUBAGENT_CALLBACK_MUTABLE_KEY_SET,
  ASYNC_SUBAGENT_MAX_SETTLED_TURNS,
  projectPublicAsyncSubagentMeta,
  validateAsyncSubagentMeta,
} from "../collaboration/async_subagent.ts";
import {
  projectConversationIdentity,
  resolveConversationScope,
  stewardConversationIdentity,
} from "../collaboration/conversation_scope.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import type { SourceNumbers } from "../runtime_decode.ts";
import { coerceContextUsage, projectContextUsage } from "./chat_context_usage.ts";
import { settleExpiredQueuedTurnsUnlocked } from "./chat_ingress_queue_store.ts";
import {
  CHAT_SESSION_MODE_ATTACHED,
  CHAT_SESSION_MODE_MANAGED,
  CHAT_SESSION_SCHEMA_VERSION,
  TERMINAL_TURN_STATES,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  chronologyKey,
  cloneObjectWithNumbers,
  collectOutputNumberTokens,
  copySourceNumbersForTree,
  dirOpaqueId,
  isRecord,
  jsonDeepEqualWithNumbers,
  listDirEntriesSafe,
  loadSessionFromPath,
  loadSessionParsed,
  loadTurnFromPath,
  messagesPath,
  nodeErrCode,
  opaqueId,
  parseHeldLocks,
  pathExistsLex,
  readChatJsonParsed,
  readEventRevision,
  sessionDir,
  sessionPath,
  throwChatConflictError,
  throwChatFileExistsError,
  throwChatKeyError,
  throwChatOsError,
  throwChatRuntimeError,
  throwChatValueError,
  turnPath,
  utcNowIso,
  withChatLocks,
  type ChatStorePaths,
} from "./chat_store_io.ts";
import { canonicalJsonWithNumbers } from "./chat_managed_turn_store.ts";
export {
  preparedManagedTurnRequest,
  acceptManagedTurn,
  claimNextQueuedTurn,
} from "./chat_managed_turn_store.ts";
import { BARE_SHA256_PATTERN as BARE_SHA256 } from "../content_digest.ts";
import { readPagedHistoryMessagesUnlocked } from "./chat_session_history.ts";
export {
  appendMessage,
  readMessages,
  readHistoryMessage,
  invalidateSessionCaches,
} from "./chat_session_history.ts";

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
    !BARE_SHA256.test(accountRef)
  ) {
    throwChatValueError("Invalid managed subscription binding.");
  }
  return { slot, account_ref: accountRef };
}

function isStrictInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && Number.isSafeInteger(value);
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
    BARE_SHA256.test(val.affinity_sha256);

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
    !BARE_SHA256.test(parked.prefix_sha256)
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
  const publicSubagent = projectPublicAsyncSubagentMeta(payload.async_subagent);
  if (publicSubagent !== null) {
    out.async_subagent = publicSubagent;
  }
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

function validateAsyncSubagentOrThrow(raw: unknown): JsonObject {
  try {
    return validateAsyncSubagentMeta(raw) as unknown as JsonObject;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) {
      throwChatValueError(error.message);
    }
    throw error;
  }
}

export async function createSession(params: JsonObject): Promise<JsonObject> {
  if (params.async_subagent !== null && params.async_subagent !== undefined) {
    throwChatValueError("async_subagent metadata can only be created via internal async subagent spawn");
  }
  return await createSessionInternal(params, { allowAsyncSubagent: false });
}

export async function createAsyncSubagentSession(params: JsonObject): Promise<JsonObject> {
  if (params.async_subagent === null || params.async_subagent === undefined) {
    throwChatValueError("async_subagent metadata is required");
  }
  return await createSessionInternal(params, { allowAsyncSubagent: true });
}

async function createSessionInternal(
  params: JsonObject,
  { allowAsyncSubagent }: { allowAsyncSubagent: boolean },
): Promise<JsonObject> {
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
  let asyncSubagent: JsonObject | null = null;
  if (allowAsyncSubagent) {
    const validated = validateAsyncSubagentOrThrow(params.async_subagent);
    asyncSubagent = {
      ...validated,
      callback_revision:
        typeof validated.callback_revision === "number" ? validated.callback_revision : 0,
      settled_callback_turn_ids: Array.isArray(validated.settled_callback_turn_ids)
        ? [...validated.settled_callback_turn_ids]
        : [],
    };
    if (normalizedMode !== CHAT_SESSION_MODE_MANAGED) {
      throwChatValueError("async subagent sessions require managed_runtime mode");
    }
    if (params.channel_id !== `subagent.${token}`) {
      throwChatValueError("async subagent sessions require channel_id matching subagent.<session_id>");
    }
  }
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
  if (normalizedGoalId === null && projectContext === null && asyncSubagent === null) {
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
    ...(asyncSubagent !== null ? { async_subagent: asyncSubagent } : {}),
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

export async function updateAsyncSubagentCallback(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const sPath = sessionPath(paths, sessionId);
  const rawChanges = params.changes ?? {};
  if (!isRecord(rawChanges)) {
    throwChatValueError("changes must be an object");
  }
  const disallowed = Object.keys(rawChanges)
    .filter((k) => !ASYNC_SUBAGENT_CALLBACK_MUTABLE_KEY_SET.has(k))
    .sort();
  if (disallowed.length > 0) {
    throwChatValueError(`unsupported async_subagent callback fields: [${disallowed.join(", ")}]`);
  }
  const expectedStateRaw = params.expected_callback_state;
  let expectedStates: Set<string> | null = null;
  if (expectedStateRaw !== undefined && expectedStateRaw !== null) {
    if (typeof expectedStateRaw === "string") {
      expectedStates = new Set([expectedStateRaw]);
    } else if (Array.isArray(expectedStateRaw) && expectedStateRaw.every((v) => typeof v === "string")) {
      expectedStates = new Set(expectedStateRaw as string[]);
    } else {
      throwChatValueError("expected_callback_state must be a string or list of strings");
    }
  }
  const expectedRevision =
    params.expected_callback_revision === undefined || params.expected_callback_revision === null
      ? null
      : params.expected_callback_revision;
  if (
    expectedRevision !== null &&
    (typeof expectedRevision !== "number" || !Number.isSafeInteger(expectedRevision) || expectedRevision < 0)
  ) {
    throwChatValueError("expected_callback_revision must be a non-negative integer");
  }
  const addSettledTurnId =
    params.add_settled_turn_id === undefined || params.add_settled_turn_id === null
      ? null
      : opaqueId(params.add_settled_turn_id, "add_settled_turn_id");

  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(
    paths,
    [sPath],
    async () => {
      const parsed = await loadSessionParsed(sPath, paths);
      if (parsed === null) throwChatKeyError("chat session was not found");
      const payload = parsed.value;
      if (!isRecord(payload.async_subagent)) {
        throwChatValueError("session is not an async subagent session");
      }
      const currentMeta = payload.async_subagent;
      const currentState =
        typeof currentMeta.callback_state === "string" ? currentMeta.callback_state : "pending";
      const currentRevision =
        typeof currentMeta.callback_revision === "number" &&
        Number.isSafeInteger(currentMeta.callback_revision) &&
        currentMeta.callback_revision >= 0
          ? currentMeta.callback_revision
          : 0;
      if (expectedStates !== null && !expectedStates.has(currentState)) {
        throwChatConflictError(`async_subagent callback_state changed (${currentState})`);
      }
      if (expectedRevision !== null && currentRevision !== expectedRevision) {
        throwChatConflictError(`async_subagent callback_revision changed (${currentRevision})`);
      }
      const nextState =
        typeof rawChanges.callback_state === "string" ? rawChanges.callback_state : currentState;
      if (
        (currentState === "delivered" || currentState === "skipped") &&
        nextState !== currentState
      ) {
        throwChatConflictError(
          `async_subagent callback_state cannot transition from ${currentState} to ${nextState}`,
        );
      }
      const existingSettled = Array.isArray(currentMeta.settled_callback_turn_ids)
        ? currentMeta.settled_callback_turn_ids.filter((v): v is string => typeof v === "string")
        : [];
      const nextSettled = [...existingSettled];
      if (addSettledTurnId !== null && !nextSettled.includes(addSettledTurnId)) {
        nextSettled.push(addSettledTurnId);
      }
      let nextWatermark: string | null =
        typeof currentMeta.settled_callback_watermark === "string"
          ? currentMeta.settled_callback_watermark
          : null;
      if (nextSettled.length > ASYNC_SUBAGENT_MAX_SETTLED_TURNS) {
        const nonEmpty = (value: unknown): string => (typeof value === "string" ? value.trim() : "");
        const turnTs = (turn: JsonObject): string =>
          nonEmpty(turn.completed_at) || nonEmpty(turn.last_activity_at) || nonEmpty(turn.created_at);
        const cmpKey = (aTs: string, aId: string, bTs: string, bId: string): number => {
          const ka = chronologyKey(aTs);
          const kb = chronologyKey(bTs);
          if (ka[0] !== kb[0]) return ka[0] - kb[0];
          if (ka[1] !== kb[1]) return ka[1] < kb[1] ? -1 : 1;
          if (ka[2] !== kb[2]) return ka[2] < kb[2] ? -1 : 1;
          return aId < bId ? -1 : aId > bId ? 1 : 0;
        };
        const parseWm = (wm: string | null): readonly [string, string] | null => {
          if (wm === null) return null;
          const sepIdx = wm.lastIndexOf("|");
          if (sepIdx < 0) return null;
          const wmTs = wm.slice(0, sepIdx).trim();
          const wmId = wm.slice(sepIdx + 1);
          if (!wmTs || chronologyKey(wmTs)[0] !== 1) return null;
          return [wmTs, wmId];
        };
        const initialWm = parseWm(nextWatermark);
        const overflow = nextSettled.splice(0, nextSettled.length - ASYNC_SUBAGENT_MAX_SETTLED_TURNS);
        const trackedSet = new Set<string>([...nextSettled, ...overflow]);
        const turnsDir = dirname(turnPath(paths, sessionId, overflow[0]));
        const unsettledTerminal: Array<{ ts: string; id: string }> = [];
        for (const entry of await listDirEntriesSafe(turnsDir)) {
          if (!entry.isFile() || !entry.name.endsWith(".json")) continue;
          const tid = entry.name.slice(0, -5);
          if (trackedSet.has(tid)) continue;
          const tParsed = await loadTurnFromPath(join(turnsDir, entry.name), paths);
          if (tParsed === null) continue;
          const status = typeof tParsed.value.status === "string" ? tParsed.value.status : "";
          if (!TERMINAL_TURN_STATES.has(status)) continue;
          const ts = turnTs(tParsed.value);
          if (!ts || chronologyKey(ts)[0] !== 1) continue;
          if (initialWm !== null && cmpKey(ts, tid, initialWm[0], initialWm[1]) <= 0) continue;
          unsettledTerminal.push({ ts, id: tid });
        }
        for (const evictedId of overflow) {
          const evictedParsed = await loadTurnFromPath(turnPath(paths, sessionId, evictedId), paths);
          if (evictedParsed === null) continue;
          const evictedTs = turnTs(evictedParsed.value);
          if (!evictedTs || chronologyKey(evictedTs)[0] !== 1) continue;
          // Do not jump the watermark past an earlier unsettled terminal turn still on disk.
          if (unsettledTerminal.some((u) => cmpKey(u.ts, u.id, evictedTs, evictedId) < 0)) {
            continue;
          }
          const curWm = parseWm(nextWatermark);
          if (curWm === null || cmpKey(evictedTs, evictedId, curWm[0], curWm[1]) > 0) {
            nextWatermark = `${evictedTs}|${evictedId}`;
          }
        }
      }
      const merged: JsonObject = {
        ...currentMeta,
        ...rawChanges,
        callback_revision: currentRevision + 1,
        settled_callback_turn_ids: nextSettled,
        ...(nextWatermark !== null ? { settled_callback_watermark: nextWatermark } : {}),
      };
      const validated = validateAsyncSubagentOrThrow(merged);
      payload.async_subagent = validated;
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
    },
    { heldLocks },
  );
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
    const sibling = restored && typeof row?.managed_worktree === "string"
      && typeof row.managed_workspace_path === "string" && source !== null
      && row.managed_worktree_source === source && /^[a-f0-9]{64}$/.test(source)
      && typeof row.managed_worktree_registration === "string" && registration !== row.managed_worktree_registration
      && /^[a-f0-9]{64}$/.test(registration) && basename(dirname(row.managed_worktree)) === "loopx-" + sid
      && basename(row.managed_worktree) === basename(row.managed_workspace_path)
      && target === row.managed_worktree + ".recovered";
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
      (restored && (row.continue_goal !== true || (row.managed_worktree !== target && !sibling)))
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
