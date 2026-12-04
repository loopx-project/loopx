/**
 * Persistent TypeScript OAR Session Hub (`OarSessionHub`).
 *
 * Co-located with LoopX's TypeScript control plane (Node 24+), this hub owns
 * long-lived OAR `Session` handles, per-turn capability grant fences, bounded
 * `RawEvent` observation streams, and `reduceSessionView` / `reduceConversation`
 * projections across all OAR runtimes.
 */
import { createHash, randomUUID } from "node:crypto";
import type {
  AvailableInstallation,
  Runtime,
} from "@botiverse/oar/capabilities";
import {
  failureAdvice,
  initialConversation,
  initialSessionView,
  promptAndWait,
  reduceConversation,
  reduceSessionView,
  type ConversationState,
  type PromptRun,
  type SessionView,
} from "@botiverse/oar/observe";
import type {
  ControlOutcome,
  McpServer,
  RawEvent,
  Session,
  SessionFork,
  TurnOutcome,
  UserQuestionAnswer,
} from "@botiverse/oar";

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireNonEmptyString } from "../runtime_decode.ts";
import {
  LoopxControlPlaneMcpBridge,
  type TurnCapabilityGrantInput,
} from "./control_plane_mcp.ts";
import {
  canAttachHttpMcp,
  loadOarRuntime,
  loadedOarRuntimeIds,
  probeOarRuntime,
  resolveOarRuntimeId,
  type OarBuiltinRuntimeId,
} from "./runtime_loader.ts";
import {
  buildLoopxSessionOptions,
  type LoopxPermissionMode,
} from "./session_policy.ts";

export interface OpenOarSessionParams {
  readonly sessionKey?: string;
  readonly runtimeId: string;
  readonly cwd: string;
  readonly permissionMode?: LoopxPermissionMode;
  readonly model?: string;
  readonly effort?: string;
  readonly serviceTier?: string;
  readonly resume?: string;
  readonly fork?: SessionFork;
  readonly name?: string;
  readonly systemPrompt?: string;
  readonly appendSystemPrompt?: string;
  readonly outputSchema?: Readonly<Record<string, unknown>>;
  readonly additionalDirectories?: readonly string[];
  readonly disallowedTools?: readonly string[];
  readonly env?: Readonly<Record<string, string | null>>;
  readonly launchArgs?: readonly string[];
  readonly mcpServers?: readonly McpServer[];
  readonly attachControlPlaneMcp?: boolean;
  readonly retainedBytes?: number;
  readonly goals?: boolean;
  readonly userQuestions?: "host";
  readonly endTurnProcessesOnAbort?: boolean;
}

export interface SendPromptParams {
  readonly sessionKey: string;
  readonly input: string;
  readonly inputId?: string;
  readonly timeoutMs?: number;
  readonly grant?: TurnCapabilityGrantInput;
}

export interface SteerOrQueueParams {
  readonly sessionKey: string;
  readonly input: string;
  readonly inputId?: string;
}

export interface ReadRecordsParams {
  readonly sessionKey: string;
  readonly afterSeq?: number;
  readonly limit?: number;
  readonly includeView?: boolean;
}

export interface SyncGoalParams {
  readonly sessionKey: string;
  readonly objective: string;
  readonly status?: string;
  readonly tokenBudget?: number;
}

export interface AnswerQuestionParams {
  readonly sessionKey: string;
  readonly requestId: string;
  readonly answer: UserQuestionAnswer;
}

interface ManagedSessionEntry {
  readonly sessionKey: string;
  readonly runtimeId: string;
  readonly session: Session;
  readonly mcpBridge: LoopxControlPlaneMcpBridge | null;
  readonly mcpAttached: boolean;
  readonly unsubscribe: () => void;
  readonly records: RawEvent[];
  readonly maxBufferedRecords: number;
  view: SessionView;
  conversation: ConversationState;
  readonly openedAtMs: number;
  lastActivityMs: number;
  activeTurnAbort: AbortController | null;
}

export type RuntimeResolver = (runtimeId: string) => Promise<Runtime>;

const DEFAULT_MAX_BUFFERED_RECORDS = 4_096;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const VALID_PERMISSION_MODES = new Set<string>(["read_only", "workspace_write", "full_access"]);

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function optionalStringField(raw: Record<string, unknown>, snake: string, camel?: string): string | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${snake} must be a string`, "invalid_request");
  }
  return value;
}

function optionalBooleanField(raw: Record<string, unknown>, snake: string, camel?: string): boolean | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${snake} must be a boolean`, "invalid_request");
  }
  return value;
}

function optionalNumberField(raw: Record<string, unknown>, snake: string, camel?: string): number | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new EffectRuntimeRequestError(`${snake} must be a finite number`, "invalid_request");
  }
  return value;
}

function optionalStringArrayField(
  raw: Record<string, unknown>,
  snake: string,
  camel?: string,
): readonly string[] | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) {
    throw new EffectRuntimeRequestError(`${snake} must be an array of strings`, "invalid_request");
  }
  return value as readonly string[];
}

export function decodeOpenSessionParams(raw: Record<string, unknown>): OpenOarSessionParams {
  const runtimeId = requireNonEmptyString(
    raw.runtime_id !== undefined ? raw.runtime_id : raw.runtimeId,
    "runtime_id",
  );
  const cwd = requireNonEmptyString(raw.cwd, "cwd");
  const sessionKey = optionalStringField(raw, "session_key", "sessionKey");
  const rawPermissionMode = optionalStringField(raw, "permission_mode", "permissionMode");
  if (rawPermissionMode !== undefined && !VALID_PERMISSION_MODES.has(rawPermissionMode)) {
    throw new EffectRuntimeRequestError(
      `Unsupported permission_mode '${rawPermissionMode}'`,
      "invalid_request",
    );
  }
  const rawUserQuestions = optionalStringField(raw, "user_questions", "userQuestions");
  if (rawUserQuestions !== undefined && rawUserQuestions !== "host") {
    throw new EffectRuntimeRequestError(
      `Unsupported user_questions mode '${rawUserQuestions}'`,
      "invalid_request",
    );
  }
  const rawOutputSchema = raw.output_schema !== undefined ? raw.output_schema : raw.outputSchema;
  if (rawOutputSchema !== undefined && rawOutputSchema !== null && !isPlainRecord(rawOutputSchema)) {
    throw new EffectRuntimeRequestError("output_schema must be an object", "invalid_request");
  }
  const rawEnv = raw.env;
  let env: Record<string, string | null> | undefined;
  if (rawEnv !== undefined && rawEnv !== null) {
    if (!isPlainRecord(rawEnv)) {
      throw new EffectRuntimeRequestError("env must be an object", "invalid_request");
    }
    env = {};
    for (const [k, v] of Object.entries(rawEnv)) {
      if (v !== null && typeof v !== "string") {
        throw new EffectRuntimeRequestError(`env.${k} must be a string or null`, "invalid_request");
      }
      env[k] = v;
    }
  }
  const rawMcpServers = raw.mcp_servers !== undefined ? raw.mcp_servers : raw.mcpServers;
  if (rawMcpServers !== undefined && rawMcpServers !== null && !Array.isArray(rawMcpServers)) {
    throw new EffectRuntimeRequestError("mcp_servers must be an array", "invalid_request");
  }
  const rawFork = raw.fork;
  if (rawFork !== undefined && rawFork !== null && !isPlainRecord(rawFork)) {
    throw new EffectRuntimeRequestError("fork must be an object", "invalid_request");
  }

  return {
    ...(sessionKey !== undefined ? { sessionKey } : {}),
    runtimeId,
    cwd,
    ...(rawPermissionMode !== undefined ? { permissionMode: rawPermissionMode as LoopxPermissionMode } : {}),
    ...(optionalStringField(raw, "model") !== undefined ? { model: optionalStringField(raw, "model") } : {}),
    ...(optionalStringField(raw, "effort") !== undefined ? { effort: optionalStringField(raw, "effort") } : {}),
    ...(optionalStringField(raw, "service_tier", "serviceTier") !== undefined
      ? { serviceTier: optionalStringField(raw, "service_tier", "serviceTier") }
      : {}),
    ...(optionalStringField(raw, "resume") !== undefined ? { resume: optionalStringField(raw, "resume") } : {}),
    ...(rawFork ? { fork: rawFork as unknown as SessionFork } : {}),
    ...(optionalStringField(raw, "name") !== undefined ? { name: optionalStringField(raw, "name") } : {}),
    ...(optionalStringField(raw, "system_prompt", "systemPrompt") !== undefined
      ? { systemPrompt: optionalStringField(raw, "system_prompt", "systemPrompt") }
      : {}),
    ...(optionalStringField(raw, "append_system_prompt", "appendSystemPrompt") !== undefined
      ? { appendSystemPrompt: optionalStringField(raw, "append_system_prompt", "appendSystemPrompt") }
      : {}),
    ...(rawOutputSchema ? { outputSchema: rawOutputSchema } : {}),
    ...(optionalStringArrayField(raw, "additional_directories", "additionalDirectories") !== undefined
      ? { additionalDirectories: optionalStringArrayField(raw, "additional_directories", "additionalDirectories") }
      : {}),
    ...(optionalStringArrayField(raw, "disallowed_tools", "disallowedTools") !== undefined
      ? { disallowedTools: optionalStringArrayField(raw, "disallowed_tools", "disallowedTools") }
      : {}),
    ...(env !== undefined ? { env } : {}),
    ...(optionalStringArrayField(raw, "launch_args", "launchArgs") !== undefined
      ? { launchArgs: optionalStringArrayField(raw, "launch_args", "launchArgs") }
      : {}),
    ...(Array.isArray(rawMcpServers) ? { mcpServers: rawMcpServers as readonly McpServer[] } : {}),
    ...(optionalBooleanField(raw, "attach_control_plane_mcp", "attachControlPlaneMcp") !== undefined
      ? { attachControlPlaneMcp: optionalBooleanField(raw, "attach_control_plane_mcp", "attachControlPlaneMcp") }
      : {}),
    ...(optionalNumberField(raw, "retained_bytes", "retainedBytes") !== undefined
      ? { retainedBytes: optionalNumberField(raw, "retained_bytes", "retainedBytes") }
      : {}),
    ...(optionalBooleanField(raw, "goals") !== undefined ? { goals: optionalBooleanField(raw, "goals") } : {}),
    ...(rawUserQuestions === "host" ? { userQuestions: "host" as const } : {}),
    ...(optionalBooleanField(raw, "end_turn_processes_on_abort", "endTurnProcessesOnAbort") !== undefined
      ? { endTurnProcessesOnAbort: optionalBooleanField(raw, "end_turn_processes_on_abort", "endTurnProcessesOnAbort") }
      : {}),
  };
}

function decodeTurnGrantInput(raw: unknown): TurnCapabilityGrantInput {
  if (!isPlainRecord(raw)) {
    throw new EffectRuntimeRequestError("grant must be an object", "invalid_request");
  }
  const goalId = requireNonEmptyString(raw.goal_id !== undefined ? raw.goal_id : raw.goalId, "grant.goal_id");
  const turnId = requireNonEmptyString(raw.turn_id !== undefined ? raw.turn_id : raw.turnId, "grant.turn_id");
  const actorId = requireNonEmptyString(raw.actor_id !== undefined ? raw.actor_id : raw.actorId, "grant.actor_id");
  const allowWrite = optionalBooleanField(raw, "allow_write", "allowWrite");
  if (allowWrite === undefined) {
    throw new EffectRuntimeRequestError("grant.allow_write must be a boolean", "invalid_request");
  }
  const goalInstanceId = optionalStringField(raw, "goal_instance_id", "goalInstanceId");
  const leaseEpoch = optionalNumberField(raw, "lease_epoch", "leaseEpoch");
  const sqliteAuthorityDir = optionalStringField(raw, "sqlite_authority_dir", "sqliteAuthorityDir");
  return {
    goalId,
    ...(goalInstanceId !== undefined ? { goalInstanceId } : {}),
    turnId,
    actorId,
    ...(leaseEpoch !== undefined ? { leaseEpoch } : {}),
    allowWrite,
    ...(sqliteAuthorityDir !== undefined ? { sqliteAuthorityDir } : {}),
  };
}

export function decodeSendPromptParams(raw: Record<string, unknown>): SendPromptParams {
  const sessionKey = requireNonEmptyString(
    raw.session_key !== undefined ? raw.session_key : raw.sessionKey,
    "session_key",
  );
  const input = requireNonEmptyString(raw.input, "input");
  const inputId = optionalStringField(raw, "input_id", "inputId");
  const timeoutMs = optionalNumberField(raw, "timeout_ms", "timeoutMs");
  if (timeoutMs !== undefined && timeoutMs <= 0) {
    throw new EffectRuntimeRequestError("timeout_ms must be a positive number", "invalid_request");
  }
  const grant = raw.grant !== undefined && raw.grant !== null ? decodeTurnGrantInput(raw.grant) : undefined;
  return {
    sessionKey,
    input,
    ...(inputId !== undefined ? { inputId } : {}),
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    ...(grant !== undefined ? { grant } : {}),
  };
}

export function decodeAnswerQuestionParams(raw: Record<string, unknown>): AnswerQuestionParams {
  const sessionKey = requireNonEmptyString(
    raw.session_key !== undefined ? raw.session_key : raw.sessionKey,
    "session_key",
  );
  const requestId = requireNonEmptyString(
    raw.request_id !== undefined ? raw.request_id : raw.requestId,
    "request_id",
  );
  const rawAnswer = raw.answer;
  if (!isPlainRecord(rawAnswer)) {
    throw new EffectRuntimeRequestError("answer must be an object", "invalid_request");
  }
  const kind = rawAnswer.kind;
  if (kind === "declined") {
    const reason = optionalStringField(rawAnswer, "reason");
    return {
      sessionKey,
      requestId,
      answer: { kind: "declined", ...(reason !== undefined ? { reason } : {}) },
    };
  }
  if (kind === "answered") {
    const rawAnswers = rawAnswer.answers;
    if (!isPlainRecord(rawAnswers)) {
      throw new EffectRuntimeRequestError("answer.answers must be an object", "invalid_request");
    }
    const answers: Record<string, { readonly selected?: readonly string[]; readonly text?: string }> = {};
    for (const [questionId, value] of Object.entries(rawAnswers)) {
      if (!isPlainRecord(value)) {
        throw new EffectRuntimeRequestError(
          `answer.answers.${questionId} must be an object`,
          "invalid_request",
        );
      }
      const selected = optionalStringArrayField(value, "selected");
      const text = optionalStringField(value, "text");
      answers[questionId] = {
        ...(selected !== undefined ? { selected } : {}),
        ...(text !== undefined ? { text } : {}),
      };
    }
    return {
      sessionKey,
      requestId,
      answer: { kind: "answered", answers },
    };
  }
  throw new EffectRuntimeRequestError(
    "answer.kind must be 'answered' or 'declined'",
    "invalid_request",
  );
}

/**
 * OAR requires every `inputId` to be a valid UUID. Pass valid UUIDs through
 * unchanged, and deterministically derive a stable RFC-4122 v5-shaped UUID
 * from opaque LoopX `client_ingress_id` strings so retries/dedup preserve exact identity.
 */
export function normalizeOarInputId(raw: string | undefined): string | undefined {
  if (raw === undefined) return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  if (UUID_PATTERN.test(trimmed)) return trimmed.toLowerCase();
  const bytes = createHash("sha256").update(`loopx_oar_input_id_v0:${trimmed}`).digest();
  bytes[6] = (bytes[6]! & 0x0f) | 0x50;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = bytes.subarray(0, 16).toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

function failureAdviceSummary(outcome: TurnOutcome): unknown {
  if (outcome.kind === "failed" && "failure" in outcome && outcome.failure) {
    return failureAdvice(outcome.failure);
  }
  return null;
}

function serializePromptRun(run: PromptRun, session: Session): Record<string, unknown> {
  const usage = session.usage();
  const status = session.status();
  const base = {
    kind: run.kind,
    seq: usage.seq,
    status: status.value,
    usage: usage.value,
    model: session.model().value,
    effort: session.effort().value,
  };
  if (run.kind === "rejected") {
    return {
      ...base,
      code: run.code,
      reason: run.reason,
    };
  }
  if (run.kind === "handled") {
    return {
      ...base,
      disposition: run.disposition,
    };
  }
  return {
    ...base,
    ...(run.kind === "interrupted" ? { interrupted_by: run.by } : {}),
    text: run.text,
    outcome: run.outcome,
    failure_advice: failureAdviceSummary(run.outcome),
  };
}

export class OarSessionHub {
  private readonly sessions = new Map<string, ManagedSessionEntry>();
  private readonly pendingSessionKeys = new Set<string>();
  private readonly resolveRuntime: RuntimeResolver;
  private readonly maxBufferedRecords: number;
  private readonly startedAtMs = Date.now();

  constructor(options: {
    readonly runtimeResolver?: RuntimeResolver;
    readonly maxBufferedRecords?: number;
  } = {}) {
    this.resolveRuntime = options.runtimeResolver ?? (async (rawId: string): Promise<Runtime> => {
      const id: OarBuiltinRuntimeId | null = resolveOarRuntimeId(rawId);
      if (!id) {
        throw new EffectRuntimeRequestError(
          `Unknown OAR runtime '${rawId}'`,
          "oar_unknown_runtime",
        );
      }
      return loadOarRuntime(id);
    });
    this.maxBufferedRecords = Math.max(64, options.maxBufferedRecords ?? DEFAULT_MAX_BUFFERED_RECORDS);
  }

  get activeSessionCount(): number {
    return this.sessions.size;
  }

  private requireEntry(sessionKey: string): ManagedSessionEntry {
    const entry = this.sessions.get(sessionKey);
    if (!entry) {
      throw new EffectRuntimeRequestError(
        `OAR session '${sessionKey}' is not open`,
        "oar_session_not_found",
      );
    }
    return entry;
  }

  health(): Record<string, unknown> {
    const mem = process.memoryUsage();
    return {
      schema_version: "loopx_oar_session_host_health_v0",
      ok: true,
      pid: process.pid,
      node_version: process.version,
      uptime_ms: Date.now() - this.startedAtMs,
      active_sessions: this.sessions.size,
      loaded_runtimes: loadedOarRuntimeIds(),
      rss_bytes: mem.rss,
      heap_used_bytes: mem.heapUsed,
    };
  }

  async probeRuntime(
    runtimeId: string,
    options: { readonly cwd?: string; readonly includeModels?: boolean } = {},
  ): Promise<Record<string, unknown>> {
    const runtime = await this.resolveRuntime(runtimeId);
    const result = await probeOarRuntime(runtime, options);
    return {
      ...result.probe,
      ...(result.models !== undefined ? { models: result.models } : {}),
    };
  }

  async openSession(params: OpenOarSessionParams): Promise<Record<string, unknown>> {
    const sessionKey = (params.sessionKey ?? `oar_${randomUUID().replaceAll("-", "")}`).trim();
    if (!sessionKey) {
      throw new EffectRuntimeRequestError("sessionKey must be non-empty", "invalid_request");
    }
    if (this.sessions.has(sessionKey) || this.pendingSessionKeys.has(sessionKey)) {
      throw new EffectRuntimeRequestError(
        `OAR session '${sessionKey}' is already open`,
        "oar_session_exists",
      );
    }
    this.pendingSessionKeys.add(sessionKey);

    let mcpBridge: LoopxControlPlaneMcpBridge | null = null;
    let openedSession: Session | null = null;
    try {
      const runtime = await this.resolveRuntime(params.runtimeId);
      const installation = runtime.installation
        ? await runtime.installation()
        : ({ kind: "available", via: "bundled" } as AvailableInstallation);
      if (installation.kind !== "available") {
        throw new EffectRuntimeRequestError(
          `OAR runtime '${runtime.id}' is not available (${installation.kind})`,
          "oar_runtime_unavailable",
        );
      }

      let mcpAttached = false;
      const mcpServers: McpServer[] = [...(params.mcpServers ?? [])];

      if (params.attachControlPlaneMcp === true) {
        if (canAttachHttpMcp(runtime, installation)) {
          mcpBridge = new LoopxControlPlaneMcpBridge();
          const served = await mcpBridge.start();
          mcpServers.push(served.server);
          mcpAttached = true;
        }
      }

      const built = buildLoopxSessionOptions(
        runtime,
        {
          cwd: params.cwd,
          permissionMode: params.permissionMode ?? "workspace_write",
          model: params.model,
          effort: params.effort,
          serviceTier: params.serviceTier,
          resume: params.resume,
          fork: params.fork,
          name: params.name,
          systemPrompt: params.systemPrompt,
          appendSystemPrompt: params.appendSystemPrompt,
          outputSchema: params.outputSchema,
          additionalDirectories: params.additionalDirectories,
          disallowedTools: params.disallowedTools,
          env: params.env,
          launchArgs: params.launchArgs,
          mcpServers: mcpServers.length > 0 ? mcpServers : undefined,
          retainedBytes: params.retainedBytes,
          goals: params.goals,
          userQuestions: params.userQuestions,
          endTurnProcessesOnAbort: params.endTurnProcessesOnAbort,
        },
        installation,
      );

      const session = await runtime.session(installation, built.sessionOptions);
      openedSession = session;
      const records: RawEvent[] = [];
      const entry: ManagedSessionEntry = {
        sessionKey,
        runtimeId: runtime.id,
        session,
        mcpBridge,
        mcpAttached,
        unsubscribe: () => {},
        records,
        maxBufferedRecords: this.maxBufferedRecords,
        view: initialSessionView(session.id),
        conversation: initialConversation(),
        openedAtMs: Date.now(),
        lastActivityMs: Date.now(),
        activeTurnAbort: null,
      };

      const unsub = session.rawEvents(
        (record: RawEvent) => {
          entry.lastActivityMs = Date.now();
          entry.records.push(record);
          if (entry.records.length > entry.maxBufferedRecords) {
            entry.records.splice(0, entry.records.length - entry.maxBufferedRecords);
          }
          entry.view = reduceSessionView(entry.view, record, session.id);
          entry.conversation = reduceConversation(entry.conversation, record, session.id);
        },
        { sessionId: session.id, afterSeq: -1 },
      );
      (entry as { unsubscribe: () => void }).unsubscribe = unsub;
      this.sessions.set(sessionKey, entry);
      openedSession = null;

      return {
        schema_version: "loopx_oar_session_opened_v0",
        session_key: sessionKey,
        runtime_id: runtime.id,
        native_session_id: session.id,
        placement: session.placement,
        capabilities: session.capabilities,
        mcp_attached: mcpAttached,
        security_boundary: built.securityBoundary,
      };
    } catch (error) {
      if (openedSession) {
        await openedSession.dispose().catch(() => {});
      }
      if (mcpBridge) {
        await mcpBridge.close().catch(() => {});
      }
      throw error;
    } finally {
      this.pendingSessionKeys.delete(sessionKey);
    }
  }

  async sendPrompt(params: SendPromptParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    if (entry.activeTurnAbort !== null) {
      throw new EffectRuntimeRequestError(
        `OAR session '${entry.sessionKey}' already has an active prompt in flight`,
        "oar_session_busy",
      );
    }
    entry.lastActivityMs = Date.now();
    const turnAbort = new AbortController();
    entry.activeTurnAbort = turnAbort;
    let grant: ReturnType<LoopxControlPlaneMcpBridge["issueTurnGrant"]> | null = null;
    try {
      grant = params.grant && entry.mcpBridge
        ? entry.mcpBridge.issueTurnGrant(params.grant)
        : null;
      const normalizedInputId = normalizeOarInputId(params.inputId);
      const run = await promptAndWait(entry.session, params.input, {
        ...(normalizedInputId !== undefined ? { inputId: normalizedInputId } : {}),
        ...(params.timeoutMs !== undefined ? { timeoutMs: params.timeoutMs } : {}),
        signal: turnAbort.signal,
      });
      return {
        schema_version: "loopx_oar_prompt_result_v0",
        session_key: entry.sessionKey,
        native_session_id: entry.session.id,
        grant_id: grant?.grantId ?? null,
        ...serializePromptRun(run, entry.session),
      };
    } finally {
      if (grant && entry.mcpBridge) {
        entry.mcpBridge.revokeGrantIfMatching(grant.grantId, "turn_completed");
      }
      if (entry.activeTurnAbort === turnAbort) {
        entry.activeTurnAbort = null;
      }
      entry.lastActivityMs = Date.now();
    }
  }

  async steerOrQueue(params: SteerOrQueueParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    const normalizedInputId = normalizeOarInputId(params.inputId);
    const result = await entry.session.steerOrQueue(
      params.input,
      normalizedInputId !== undefined ? { inputId: normalizedInputId } : undefined,
    );
    return {
      schema_version: "loopx_oar_steer_result_v0",
      session_key: entry.sessionKey,
      result,
    };
  }

  async abortTurn(sessionKey: string): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(sessionKey);
    entry.lastActivityMs = Date.now();
    // Revoke turn write capability BEFORE signalling native abort so no late
    // tool call can commit while cancellation propagates.
    const grantRevoked = entry.mcpBridge?.revokeActiveGrant("turn_aborted") ?? false;
    entry.activeTurnAbort?.abort(new Error("turn_aborted"));
    const outcome: ControlOutcome = await entry.session.abort();
    return {
      schema_version: "loopx_oar_abort_result_v0",
      session_key: entry.sessionKey,
      grant_revoked: grantRevoked,
      outcome,
    };
  }

  async answerQuestion(params: AnswerQuestionParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    if (typeof entry.session.answerQuestion !== "function") {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' was not opened with userQuestions: "host"`,
        "oar_user_questions_unavailable",
      );
    }
    const outcome = await entry.session.answerQuestion(params.requestId, params.answer);
    return {
      schema_version: "loopx_oar_answer_question_result_v0",
      session_key: entry.sessionKey,
      outcome,
    };
  }

  async syncGoal(params: SyncGoalParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    if (!entry.session.goal) {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' does not expose native goal control`,
        "oar_goal_control_unavailable",
      );
    }
    const outcome = await entry.session.goal.set({
      objective: params.objective,
      ...(params.status !== undefined ? { status: params.status } : {}),
      ...(params.tokenBudget !== undefined ? { tokenBudget: params.tokenBudget } : {}),
    });
    return {
      schema_version: "loopx_oar_goal_sync_result_v0",
      session_key: entry.sessionKey,
      outcome,
    };
  }

  readRecords(params: ReadRecordsParams): Record<string, unknown> {
    const entry = this.requireEntry(params.sessionKey);
    const afterSeq = params.afterSeq ?? -1;
    const limit = Math.max(1, Math.min(2_000, params.limit ?? 500));
    const filtered = entry.records.filter((r) => r.seq > afterSeq);
    const slice = filtered.slice(0, limit);
    const lastSeq = entry.records.length > 0 ? entry.records[entry.records.length - 1]!.seq : -1;
    return {
      schema_version: "loopx_oar_records_v0",
      session_key: entry.sessionKey,
      native_session_id: entry.session.id,
      last_seq: lastSeq,
      has_more: filtered.length > slice.length,
      status: entry.session.status().value,
      usage: entry.session.usage().value,
      records: slice,
      ...(params.includeView === true ? { view: entry.view, conversation: entry.conversation } : {}),
    };
  }

  async closeSession(sessionKey: string): Promise<Record<string, unknown>> {
    const entry = this.sessions.get(sessionKey);
    if (!entry) {
      return {
        schema_version: "loopx_oar_session_closed_v0",
        session_key: sessionKey,
        closed: false,
      };
    }
    this.sessions.delete(sessionKey);
    entry.mcpBridge?.revokeActiveGrant("session_closed");
    entry.activeTurnAbort?.abort(new Error("session_closed"));
    try {
      entry.unsubscribe();
    } catch {
      // ignore
    }
    try {
      await entry.session.dispose();
    } finally {
      if (entry.mcpBridge) {
        await entry.mcpBridge.close();
      }
    }
    return {
      schema_version: "loopx_oar_session_closed_v0",
      session_key: sessionKey,
      closed: true,
    };
  }

  async disposeAll(): Promise<number> {
    const keys = [...this.sessions.keys()];
    for (const key of keys) {
      try {
        await this.closeSession(key);
      } catch {
        // continue cleaning remaining sessions
      }
    }
    return keys.length;
  }
}
