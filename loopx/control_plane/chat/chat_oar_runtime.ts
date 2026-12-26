/**
 * In-process Node 24 TypeScript Chat OAR Runtime (`TsChatOarRuntime`).
 *
 * Connects ``OarSessionHub`` directly to the TypeScript Chat persistence store
 * (``chat_session_store``, ``chat_turn_store``, ``chat_event_store``,
 * ``chat_ingress_queue_store``, ``chat_context_usage``, and ``chat_activity``)
 * with zero Python hops.
 *
 * Cross-runtime ``.execution`` lock note:
 * Node 24 built-in ``fs`` does not expose POSIX ``flock``. TS uses the
 * repository's atomic ``.ts-effect.lock`` single-flight marker plus the exact
 * Python ``loopx/file_lock.py`` JSON holder format at ``<turn>.execution.lock``
 * (POSIX) or ``<turn>.execution.lock.holder`` (Windows), so dead-PID crash
 * recovery works symmetrically across Python and TypeScript workers.
 */
import { randomUUID } from "node:crypto";
import { join, resolve } from "node:path";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import type { OarSessionHub, OpenOarSessionParams } from "../oar/session_hub.ts";
import type { ScriptedTurnSpec } from "../oar/scripted_test_runtime.ts";
import { mayContinueChatTurn, mayRecoverChatTurn } from "../turn_driver/chat_turn_acceptance.ts";
import {
  OarActivitySteps,
  VisibleResponseStreamFilter,
  buildTurnPrompt,
  parseAgentResponse,
  type ActivityPhasePair,
} from "./chat_activity.ts";
import { contextUsageFromOarResult } from "./chat_context_usage.ts";
import { appendEventsBatch } from "./chat_event_store.ts";
import { completeRecoveredTerminalization } from "./chat_ingress_queue_store.ts";
import {
  acceptManagedTurn,
  appendMessage,
  claimNextQueuedTurn,
  closeSessionIfIdle,
  listSessions,
  loadSession,
  recordContextUsage,
  releaseActiveTurn,
  updateSession,
} from "./chat_session_store.ts";
import {
  CHAT_EVENT_SCHEMA_VERSION,
  QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
  QUEUED_TURN_ATTACHMENTS_INVALID_ERROR,
  TERMINAL_TURN_STATES,
  chatStorePaths,
  isRecord,
  jsonDeepEqualWithNumbers,
  throwChatKeyError,
  utcNowIso,
  type ChatStorePaths,
} from "./chat_store_io.ts";
import { beginTurnInterrupt, finalizeManagedTurnCompletion, loadTurn, updateTurn } from "./chat_turn_store.ts";
import {
  TsChatOarRuntimeError,
  readChatExecutionOwner,
  processIsAlive,
  executionLockPath,
  inspectExecutionLockLiveness,
  tryAcquireExecutionLock,
} from "./chat_execution_lock.ts";
export {
  LOCK_HOLDER_SCHEMA_VERSION,
  type ExecutionLockLivenessState,
  type ExecutionLockLiveness,
  type ExecutionLockHandle,
  TsChatOarRuntimeError,
  lockHolderHostLabel,
  lockHolderMachineId,
  lockHolderMatchesLocalMachine,
  processIsAlive,
  executionLockPath,
  computeLockId,
  inspectExecutionLockLiveness,
  tryAcquireExecutionLock,
} from "./chat_execution_lock.ts";
import {
  DEFAULT_EVENT_FLUSH_INTERVAL_MS,
  DEFAULT_METADATA_CHECKPOINT_INTERVAL_MS,
  TurnEventBuffer,
} from "./chat_turn_buffer.ts";
export { type TurnEventBufferOptions, TurnEventBuffer } from "./chat_turn_buffer.ts";

export const SERVER_RESTARTED_MESSAGE =
  "LoopX Chat restarted before this turn finished. " +
  "Your conversation is saved; this turn was not retried automatically. " +
  "You can continue with a follow-up in this session.";
export const WORKER_EXITED_CODE = "execution_worker_exited";
export const WORKER_EXITED_MESSAGE =
  "The LoopX Chat execution worker exited before this turn finished. " +
  "Your conversation is saved; execution may have occurred. " +
  "This turn was not retried automatically.";
export const BEFORE_DISPATCH_CODE = "execution_worker_exited_before_dispatch";
export const BEFORE_DISPATCH_MESSAGE =
  "The LoopX Chat worker exited before the original request was dispatched.";
const INTERRUPTED_MESSAGE = "已中断。你可以在当前会话继续发送消息。";
const UNCONFIRMED_INTERRUPT_MESSAGE =
  "停止尚未确认；当前会话仍保留执行屏障，请重试停止。";
const OAR_TERMINAL_SESSION_REJECTIONS = new Set([
  "oar_session_not_found",
  "oar_session_closed",
  "oar_session_unavailable",
  "session_not_found",
]);
const DEFAULT_INTERRUPT_TIMEOUT_MS = 5000;

function hostToolGate(summary: string, nextAction: string): JsonObject {
  return {
    kind: "host_tool_gate",
    summary,
    next_action: nextAction,
  };
}

function errorCodeOf(error: unknown): string {
  if (error instanceof TsChatOarRuntimeError) return error.errorCode;
  if (error instanceof EffectRuntimeRequestError) return error.code;
  if (isRecord(error) && typeof error.errorCode === "string") return error.errorCode;
  if (isRecord(error) && typeof error.code === "string") return error.code;
  return "runtime_error";
}

function errorMessageOf(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error ?? "unknown error");
}

export interface BoundOarSession {
  readonly sessionId: string;
  sessionKey: string;
  runtimeId: string;
  displayName: string;
  workDir: string;
  permissionMode: NonNullable<OpenOarSessionParams["permissionMode"]>;
  nativeSessionId: string;
  model: string | null;
  effort: string | null;
  serviceTier: string | null;
  requestedModel: string | null;
  requestedEffort: string | null;
  acceptsImages: boolean;
  acceptsSteer: boolean;
  contextGeneration: string;
  turnPromptPrimed: boolean;
  unhealthy: boolean;
  activeUpstreamTurnId: string | null;
  activeTurnId: string | null;
  unconfirmedTurnId: string | null;
  unconfirmedUpstreamTurnId: string | null;
}

export interface OpenSessionOptions {
  readonly runtimeId: string;
  readonly displayName?: string;
  readonly cwd: string;
  readonly permissionMode?: OpenOarSessionParams["permissionMode"];
  readonly model?: string;
  readonly effort?: string;
  readonly resume?: string;
  readonly executablePath?: string;
  readonly scriptedTurns?: readonly ScriptedTurnSpec[];
  readonly sessionKey?: string;
  readonly env?: Readonly<Record<string, string | null>>;
  readonly launchArgs?: readonly string[];
  readonly provider?: string;
  readonly systemPrompt?: string;
  readonly appendSystemPrompt?: string;
  readonly toolScope?: OpenOarSessionParams["toolScope"];
}

export interface SubmitTurnOptions {
  readonly clientTurnId: string;
  readonly message: string;
  readonly origin?: string;
  readonly displayMessage?: string;
  readonly attachments?: readonly JsonObject[];
  readonly openOptions?: OpenSessionOptions;
  readonly ifSessionUpdatedAt?: string;
  readonly contextSummary?: string;
  readonly rawPrompt?: boolean;
  readonly idleTimeoutMs?: number;
  readonly hardTimeoutMs?: number;
}

export interface SubmitTurnResult {
  readonly turn: JsonObject;
  readonly created: boolean;
  readonly completion: Promise<JsonObject | null>;
}

export interface RunTurnOptions {
  readonly openOptions?: OpenSessionOptions;
  readonly ifSessionUpdatedAt?: string;
  readonly contextSummary?: string;
  readonly rawPrompt?: boolean;
  readonly idleTimeoutMs?: number;
  readonly hardTimeoutMs?: number;
}

export interface SteerTurnOptions {
  readonly input: string;
  readonly inputId?: string;
  readonly expectedTurnId: string;
  readonly requireSteer?: boolean;
}

export interface SteerTurnResult {
  readonly turn_id: string;
  readonly landed: "steered" | "queued";
  readonly delivery_mode: "mid_turn_steer" | "queued_next_turn";
}

export interface TsChatOarRuntimeOptions {
  readonly runtimeRoot: string;
  readonly hub: OarSessionHub;
  readonly eventFlushIntervalMs?: number;
  readonly metadataCheckpointIntervalMs?: number;
  readonly defaultIdleTimeoutMs?: number;
  readonly defaultHardTimeoutMs?: number;
  readonly interruptTimeoutMs?: number;
  readonly clock?: () => number;
}

function boundLiveStatus(telemetry: JsonObject, sessionKey: string): JsonObject | null {
  if (telemetry.session_key !== sessionKey || telemetry.exited === true) return null;
  const status = telemetry.status;
  if (!isRecord(status)) return null;
  if ((status.kind === "idle" || status.kind === "running") && status.released !== true) {
    return status;
  }
  return null;
}

function isPrintableStatusText(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 160 &&
    value.trim().length > 0 &&
    !/[\x00-\x1f\x7f-\x9f]/.test(value)
  );
}

export function isOarSessionEndedTelemetry(
  telemetry: JsonObject,
  key: string,
): boolean {
  if (telemetry.session_key !== key) return false;
  if (telemetry.exited === true) return true;
  const status = telemetry.status;
  if (typeof status === "string") {
    return status === "closed" || status === "released" || status === "exited";
  }
  if (isRecord(status)) {
    return (
      status.released === true ||
      status.kind === "closed" ||
      status.kind === "released" ||
      status.kind === "exited"
    );
  }
  return false;
}

/**
 * Project only user-facing OAR session status for the currently bound session.
 * Matches ``loopx/hosts/oar_client.py:public_oar_status_or_none``.
 */
export function publicOarStatusOrNone(
  telemetry: JsonObject,
  key: string,
): JsonObject | null {
  if (isOarSessionEndedTelemetry(telemetry, key)) return null;
  const status = boundLiveStatus(telemetry, key);
  if (status === null) return null;
  const result: JsonObject = { kind: status.kind };
  for (const field of ["model", "effort"] as const) {
    const value = telemetry[field];
    if (isPrintableStatusText(value)) {
      result[field] = value;
    }
  }
  const phase = status.phase;
  if (status.kind === "running") {
    if (
      phase === "waiting_model" ||
      phase === "thinking" ||
      phase === "responding" ||
      phase === "compacting"
    ) {
      result.phase = phase;
    } else if (isRecord(phase) && typeof phase.tool === "string") {
      result.phase = "tool";
    }
  }
  const outcome = status.lastTurnOutcome;
  if (
    status.kind === "idle" &&
    isRecord(outcome) &&
    (outcome.kind === "completed" ||
      outcome.kind === "aborted" ||
      outcome.kind === "failed")
  ) {
    result.last_outcome = outcome.kind;
  }
  const context = telemetry.context_usage;
  const percent = isRecord(context) ? context.percent : null;
  if (
    typeof percent === "number" &&
    Number.isFinite(percent) &&
    percent >= 0 &&
    percent <= 100
  ) {
    result.context_percent = percent;
  }
  const persistence = telemetry.persistence;
  if (isRecord(persistence) && persistence.degraded === true) {
    result.persistence_degraded = true;
    const failedCount = persistence.failed_record_count;
    if (
      typeof failedCount === "number" &&
      Number.isInteger(failedCount) &&
      failedCount > 0
    ) {
      result.failed_record_count = failedCount;
    }
  }
  return result;
}

function isOarRootEvent(event: Record<string, unknown>, nativeSessionId: string): boolean {
  return (
    Boolean(nativeSessionId) &&
    event.sessionId === nativeSessionId &&
    Array.isArray(event.agentPath) &&
    event.agentPath.length === 0
  );
}

function keyOf(sessionId: string, turnId: string): string {
  return `${sessionId}::${turnId}`;
}

/**
 * Native in-process Node 24 Chat runtime backed directly by ``OarSessionHub``
 * and the TypeScript Chat persistence store.
 */
export class TsChatOarRuntime {
  readonly runtimeRoot: string;
  readonly paths: ChatStorePaths;
  readonly hub: OarSessionHub;

  private readonly eventFlushIntervalMs: number;
  private readonly metadataCheckpointIntervalMs: number;
  private readonly defaultIdleTimeoutMs: number | undefined;
  private readonly defaultHardTimeoutMs: number | undefined;
  private readonly interruptTimeoutMs: number;
  private readonly clock: () => number;

  private readonly boundSessions = new Map<string, BoundOarSession>();
  private readonly cancelledTurns = new Set<string>();
  private readonly turnBuffers = new Map<string, TurnEventBuffer>();
  private readonly inflightTurns = new Map<string, Promise<JsonObject | null>>();
  private readonly closeAbortController = new AbortController();
  private closed = false;

  constructor(options: TsChatOarRuntimeOptions) {
    this.runtimeRoot = resolve(options.runtimeRoot);
    this.paths = chatStorePaths(this.runtimeRoot);
    this.hub = options.hub;
    this.eventFlushIntervalMs =
      options.eventFlushIntervalMs ?? DEFAULT_EVENT_FLUSH_INTERVAL_MS;
    this.metadataCheckpointIntervalMs =
      options.metadataCheckpointIntervalMs ?? DEFAULT_METADATA_CHECKPOINT_INTERVAL_MS;
    this.defaultIdleTimeoutMs = options.defaultIdleTimeoutMs;
    this.defaultHardTimeoutMs = options.defaultHardTimeoutMs;
    this.interruptTimeoutMs = options.interruptTimeoutMs ?? DEFAULT_INTERRUPT_TIMEOUT_MS;
    this.clock = options.clock ?? (() => Date.now());
  }

  getBoundSession(sessionId: string): BoundOarSession | undefined {
    return this.boundSessions.get(sessionId);
  }

  hasInflightTurn(sessionId: string, turnId: string): boolean {
    return this.inflightTurns.has(keyOf(sessionId, turnId));
  }

  async openOrResumeSession(
    sessionId: string,
    options: OpenSessionOptions,
  ): Promise<BoundOarSession> {
    const existing = this.boundSessions.get(sessionId);
    if (existing) {
      if (existing.unconfirmedTurnId !== null) {
        const summary = `Cancellation of previous turn '${existing.unconfirmedUpstreamTurnId ?? existing.unconfirmedTurnId}' remains unconfirmed.`;
        throw new TsChatOarRuntimeError(
          summary,
          "oar_abort_unconfirmed",
          hostToolGate(
            summary,
            "Inspect or interrupt the active turn before sending a new prompt.",
          ),
        );
      }
      if (!existing.unhealthy) {
        const live = await this.healthcheckSession(sessionId, {
          expectedModel: options.model,
          expectedEffort: options.effort,
        });
        if (live) return existing;
      }
      await this.hub.closeSession(existing.sessionKey).catch(() => {});
      this.boundSessions.delete(sessionId);
    }

    const permissionMode = options.permissionMode ?? "read_only";
    const openParams: OpenOarSessionParams = {
      ...(options.sessionKey ? { sessionKey: options.sessionKey } : {}),
      runtimeId: options.runtimeId,
      cwd: resolve(options.cwd),
      permissionMode,
      ...(options.model ? { model: options.model } : {}),
      ...(options.effort ? { effort: options.effort } : {}),
      ...(options.resume ? { resume: options.resume } : {}),
      ...(options.executablePath && options.runtimeId !== "scripted"
        ? { executablePath: options.executablePath }
        : {}),
      ...(options.scriptedTurns ? { scriptedTurns: options.scriptedTurns } : {}),
      ...(options.env ? { env: options.env } : {}),
      ...(options.launchArgs ? { launchArgs: options.launchArgs } : {}),
      ...(options.provider ? { provider: options.provider } : {}),
      ...(options.systemPrompt ? { systemPrompt: options.systemPrompt } : {}),
      ...(options.appendSystemPrompt
        ? { appendSystemPrompt: options.appendSystemPrompt }
        : {}),
      ...(options.toolScope ? { toolScope: options.toolScope } : {}),
    };

    let opened: Record<string, unknown>;
    try {
      opened = await this.hub.openSession(openParams);
    } catch (error) {
      const displayName = options.displayName ?? options.runtimeId;
      throw new TsChatOarRuntimeError(
        `${displayName} OAR session could not start: ${errorMessageOf(error)}`,
        errorCodeOf(error),
        hostToolGate(
          `${displayName} OAR session could not start: ${errorMessageOf(error)}`,
          `Check the local ${displayName} installation and authentication, then retry.`,
        ),
      );
    }

    const caps = isRecord(opened.capabilities) ? opened.capabilities : {};
    const bound: BoundOarSession = {
      sessionId,
      sessionKey: String(opened.session_key),
      runtimeId: String(opened.runtime_id ?? options.runtimeId),
      displayName: options.displayName ?? options.runtimeId,
      workDir: resolve(options.cwd),
      permissionMode,
      nativeSessionId: String(opened.native_session_id ?? ""),
      model:
        typeof opened.model === "string" && opened.model.trim()
          ? opened.model.trim()
          : null,
      effort:
        typeof opened.effort === "string" && opened.effort.trim()
          ? opened.effort.trim()
          : null,
      serviceTier:
        typeof opened.service_tier === "string" && opened.service_tier.trim()
          ? opened.service_tier.trim()
          : null,
      requestedModel: options.model ?? null,
      requestedEffort: options.effort ?? null,
      acceptsImages: caps.images === true,
      acceptsSteer: caps.steer === true,
      contextGeneration: randomUUID().replaceAll("-", ""),
      turnPromptPrimed: false,
      unhealthy: false,
      activeUpstreamTurnId: null,
      activeTurnId: null,
      unconfirmedTurnId: null,
      unconfirmedUpstreamTurnId: null,
    };
    this.boundSessions.set(sessionId, bound);
    return bound;
  }

  async getSessionOarStatus(sessionId: string): Promise<JsonObject | null> {
    const bound = this.boundSessions.get(sessionId);
    if (!bound) return null;
    const capturedKey = bound.sessionKey;
    let telemetry: Record<string, unknown>;
    try {
      telemetry = await this.hub.sessionTelemetry(capturedKey, true);
    } catch {
      return null;
    }
    const current = this.boundSessions.get(sessionId);
    if (current !== bound || current.sessionKey !== capturedKey) {
      return null;
    }
    return publicOarStatusOrNone(telemetry as JsonObject, capturedKey);
  }

  async healthcheckSession(
    sessionId: string,
    options: { expectedModel?: string; expectedEffort?: string } = {},
  ): Promise<boolean> {
    const bound = this.boundSessions.get(sessionId);
    if (!bound || bound.unhealthy) return false;
    const capturedKey = bound.sessionKey;
    let telemetry: Record<string, unknown>;
    try {
      telemetry = await this.hub.sessionTelemetry(capturedKey, true);
    } catch {
      return false;
    }
    const current = this.boundSessions.get(sessionId);
    if (current !== bound || current.unhealthy || current.sessionKey !== capturedKey) {
      return false;
    }
    const live = boundLiveStatus(telemetry as JsonObject, capturedKey);
    if (!live) return false;
    if (live.kind === "running") return true;
    const expectedModel = options.expectedModel;
    const expectedEffort = options.expectedEffort;
    return (
      (expectedModel === undefined || telemetry.model === expectedModel) &&
      (expectedEffort === undefined || telemetry.effort === expectedEffort)
    );
  }

  async closeSession(sessionId: string): Promise<boolean> {
    const result = await closeSessionIfIdle({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      expected_mode: "managed_runtime",
      mode_error: "chat session mode mismatch",
      active_error: "chat session already has an active turn",
      queue_error: "chat session has pending queued turns",
    });
    if (result.closed === true) {
      const bound = this.boundSessions.get(sessionId);
      if (bound) {
        this.boundSessions.delete(sessionId);
        await this.hub.closeSession(bound.sessionKey).catch(() => {});
      }
      return true;
    }
    return false;
  }

  async submitTurn(
    sessionId: string,
    options: SubmitTurnOptions,
  ): Promise<SubmitTurnResult> {
    if (this.closed) {
      throw new TsChatOarRuntimeError("Chat OAR runtime is closed", "runtime_closed");
    }
    const bound = this.boundSessions.get(sessionId);
    if (bound && bound.unconfirmedTurnId !== null) {
      const summary = `Cancellation of previous turn '${bound.unconfirmedUpstreamTurnId ?? bound.unconfirmedTurnId}' remains unconfirmed.`;
      throw new TsChatOarRuntimeError(
        summary,
        "oar_abort_unconfirmed",
        hostToolGate(
          summary,
          "Inspect or interrupt the active turn before sending a new prompt.",
        ),
      );
    }
    await this.recoverExitedTurn(sessionId);
    const accepted = await acceptManagedTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      client_turn_id: options.clientTurnId,
      message: options.message,
      origin: options.origin ?? "web",
      display_message: options.displayMessage ?? options.message,
      ...(options.ifSessionUpdatedAt
        ? { expected_updated_at: options.ifSessionUpdatedAt }
        : {}),
      ...(options.attachments ? { attachments: [...options.attachments] } : {}),
    });
    const turn = isRecord(accepted.turn) ? accepted.turn : {};
    const created = accepted.created === true;
    const turnId = String(turn.turn_id ?? "");
    const status = String(turn.status ?? "");
    const completion =
      turnId && (status === "queued" || created) && !TERMINAL_TURN_STATES.has(status)
        ? this.runAcceptedTurn(sessionId, turnId, {
            openOptions: options.openOptions,
            contextSummary: options.contextSummary,
            rawPrompt: options.rawPrompt,
            idleTimeoutMs: options.idleTimeoutMs,
            hardTimeoutMs: options.hardTimeoutMs,
          })
        : Promise.resolve(turn);
    return { turn, created, completion };
  }

  async runAcceptedTurn(
    sessionId: string,
    turnId: string,
    options: RunTurnOptions = {},
  ): Promise<JsonObject | null> {
    const turnKey = keyOf(sessionId, turnId);
    const existingFlight = this.inflightTurns.get(turnKey);
    if (existingFlight) return await existingFlight;

    const promise = this.executeAcceptedTurn(sessionId, turnId, options).finally(() => {
      this.inflightTurns.delete(turnKey);
    });
    this.inflightTurns.set(turnKey, promise);
    return await promise;
  }

  private async executeAcceptedTurn(
    sessionId: string,
    turnId: string,
    options: RunTurnOptions,
  ): Promise<JsonObject | null> {
    const lockPath = executionLockPath(this.paths, sessionId, turnId);
    const lock = await tryAcquireExecutionLock(lockPath, {
      agentId: "loopx-chat",
      operation: "execute_chat_turn",
      paths: this.paths,
    });
    if (!lock) return null;

    const turnKey = keyOf(sessionId, turnId);
    let buffer: TurnEventBuffer | null = null;
    try {
      const startedRes = await updateTurn({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
        expected_statuses: ["queued"],
        changes: {
          status: "starting",
          started_at: utcNowIso(),
        },
      });
      if (!isRecord(startedRes.turn)) {
        this.cancelledTurns.delete(turnKey);
        return null;
      }

      buffer = await TurnEventBuffer.create({
        runtimeRoot: this.runtimeRoot,
        sessionId,
        turnId,
        eventFlushIntervalMs: this.eventFlushIntervalMs,
        metadataCheckpointIntervalMs: this.metadataCheckpointIntervalMs,
        clock: this.clock,
      });
      this.turnBuffers.set(turnKey, buffer);

      const executionEnded = async (): Promise<boolean> => {
        if (this.cancelledTurns.has(turnKey)) {
          return true;
        }
        const { session: s, turn: t } = await this.loadExecutionState(
          sessionId,
          turnId,
        );
        if (this.cancelledTurns.has(turnKey)) {
          return true;
        }
        if (!s || !t) return true;
        const decision = mayContinueChatTurn({
          session: {
            status: s.status ?? null,
            active_turn_id: s.active_turn_id ?? null,
          },
          turn: {
            turn_id: t.turn_id ?? null,
            status: t.status ?? null,
          },
        });
        return !decision.allowed;
      };

      if (await executionEnded()) {
        await buffer.close();
        return await this.loadTurnRecord(sessionId, turnId);
      }

      const session = await this.loadSessionRecord(sessionId);
      const currentTurn = await this.loadTurnRecord(sessionId, turnId);
      if (!session || !currentTurn) {
        throwChatKeyError("chat session or turn was not found");
      }

      // Open or reuse bound OAR session (fails closed if an earlier turn holds oar_abort_unconfirmed).
      let bound = this.boundSessions.get(sessionId);
      if (bound && bound.unconfirmedTurnId !== null && bound.unconfirmedTurnId !== turnId) {
        const summary = `Cancellation of previous turn '${bound.unconfirmedUpstreamTurnId ?? bound.unconfirmedTurnId}' remains unconfirmed.`;
        throw new TsChatOarRuntimeError(
          summary,
          "oar_previous_abort_unconfirmed",
          hostToolGate(
            summary,
            "Inspect or interrupt the active turn before sending a new prompt.",
          ),
        );
      }
      if (!bound || bound.unhealthy) {
        if (!options.openOptions) {
          throw new TsChatOarRuntimeError(
            "No OAR session is bound and no openOptions were provided.",
            "oar_session_unavailable",
          );
        }
        bound = await this.openOrResumeSession(sessionId, options.openOptions);
      }

      // Re-check cancellation/claim immediately after session open before dispatching upstream.
      if (await executionEnded()) {
        await buffer.close();
        return await this.loadTurnRecord(sessionId, turnId);
      }

      // Bind upstream_thread_id before advertising activeUpstreamTurnId so steering
      // receipts pre-written during Turn 1 match both session and adapter state.
      const openThreadId = String(session.upstream_thread_id ?? "");
      if (bound.nativeSessionId && bound.nativeSessionId !== openThreadId) {
        await updateSession({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          changes: { upstream_thread_id: bound.nativeSessionId },
        });
      }

      const upstreamTurnId = randomUUID().replaceAll("-", "");
      bound.activeTurnId = turnId;
      bound.activeUpstreamTurnId = upstreamTurnId;

      // Record upstream_turn_id even if interrupt won the race (never revives interrupting).
      await this.persistUpstreamTurnId(sessionId, turnId, upstreamTurnId);

      // Re-check cancellation/claim after updateTurn before emitting or dispatching upstream.
      if (await executionEnded()) {
        if (bound.activeTurnId === turnId && bound.unconfirmedTurnId === null) {
          bound.activeTurnId = null;
          bound.activeUpstreamTurnId = null;
        }
        await buffer.close();
        return await this.loadTurnRecord(sessionId, turnId);
      }

      const activeBuffer = buffer;
      let emitChain: Promise<void> = Promise.resolve();
      const enqueueEmit = (kind: string, payload: JsonObject): void => {
        if (this.cancelledTurns.has(turnKey)) return;
        emitChain = emitChain
          .then(() => activeBuffer.emit(kind, payload))
          .catch(() => {});
      };

      enqueueEmit("turn.started", { upstream_turn_id: upstreamTurnId });
      enqueueEmit("agent.phase", { label: `正在连接 ${bound.displayName}` });

      const parts: string[] = [];
      const streamErrors: string[] = [];
      const displayFilter = new VisibleResponseStreamFilter({
        protectedPaths: [bound.workDir],
      });
      const activitySteps = new OarActivitySteps({
        protectedPaths: [bound.workDir],
        clock: this.clock,
      });
      let visibleDeltaCount = 0;

      const emitActivity = (items: readonly ActivityPhasePair[]): void => {
        for (const [phaseKind, step] of items) {
          const label =
            phaseKind === "reasoning"
              ? `${bound!.displayName} 正在思考`
              : `${bound!.displayName} 正在调用工具`;
          enqueueEmit("agent.phase", { label, step });
        }
      };

      const idleTimeoutMs = options.idleTimeoutMs ?? this.defaultIdleTimeoutMs;
      const hardTimeoutMs = options.hardTimeoutMs ?? this.defaultHardTimeoutMs;
      let idleTimedOut = false;
      let sendPromptSettled = false;
      let idleTimer: ReturnType<typeof setTimeout> | null = null;
      const clearIdleTimer = (): void => {
        if (idleTimer !== null) {
          clearTimeout(idleTimer);
          idleTimer = null;
        }
      };
      const armIdleTimer = (): void => {
        if (idleTimedOut || sendPromptSettled || idleTimeoutMs === undefined || idleTimeoutMs <= 0) {
          return;
        }
        clearIdleTimer();
        idleTimer = setTimeout(() => {
          idleTimer = null;
          if (sendPromptSettled || idleTimedOut) return;
          idleTimedOut = true;
          void this.hub.abortTurn(bound!.sessionKey, upstreamTurnId).catch(() => {});
        }, idleTimeoutMs);
        idleTimer.unref?.();
      };

      const onStreamEvent = (event: Record<string, unknown>): void => {
        armIdleTimer();
        const kind = String(event.kind ?? "");
        if (
          kind === "error" ||
          kind === "stream_error" ||
          kind === "turn_error" ||
          kind === "runtime_error"
        ) {
          const errText = String(
            event.error ?? event.message ?? event.reason ?? "",
          ).trim();
          if (errText) streamErrors.push(errText);
        }
        if (
          kind === "tool_call_started" ||
          kind === "tool_call_input" ||
          kind === "tool_call_progress" ||
          kind === "tool_call_ended" ||
          kind === "reasoning"
        ) {
          const steps = activitySteps.consume(event);
          if (steps.length > 0) {
            emitActivity(steps);
          } else if (kind === "tool_call_started") {
            enqueueEmit("agent.phase", {
              label: `${bound!.displayName} 正在调用工具`,
            });
          } else if (kind === "reasoning") {
            enqueueEmit("agent.phase", {
              label: `${bound!.displayName} 正在思考`,
            });
          }
        } else if (
          kind === "context_compaction" ||
          kind === "contextCompaction" ||
          kind === "compacted"
        ) {
          bound!.contextGeneration = randomUUID().replaceAll("-", "");
        } else if (
          kind === "text_delta" &&
          isOarRootEvent(event, bound!.nativeSessionId)
        ) {
          emitActivity(activitySteps.consume(event));
          const chunk = String(event.text ?? "");
          parts.push(chunk);
          const visible = displayFilter.feed(chunk);
          if (visible) {
            visibleDeltaCount += 1;
            enqueueEmit("answer.delta", { text: visible });
          }
        }
      };

      const userMessage = String(currentTurn.message ?? "");
      const runtimeProfile =
        bound.permissionMode === "unrestricted_explicit"
          ? "trusted_owner"
          : "restricted";
      const promptText = options.rawPrompt
        ? userMessage
        : buildTurnPrompt(userMessage, {
            contextSummary: options.contextSummary,
            runtimeProfile,
            sessionPrimed: bound.turnPromptPrimed,
          });

      if (this.cancelledTurns.has(turnKey)) {
        await buffer.close();
        return await this.loadTurnRecord(sessionId, turnId);
      }

      let promptResult: Record<string, unknown>;
      armIdleTimer();
      try {
        promptResult = await this.hub.sendPrompt(
          {
            sessionKey: bound.sessionKey,
            input: promptText,
            turnId: upstreamTurnId,
            ...(hardTimeoutMs !== undefined && hardTimeoutMs > 0
              ? { timeoutMs: hardTimeoutMs }
              : {}),
          },
          onStreamEvent,
        );
      } catch (error) {
        clearIdleTimer();
        await emitChain;
        const code = errorCodeOf(error);
        if (code === "oar_abort_unconfirmed") {
          bound.unhealthy = true;
          bound.unconfirmedTurnId = turnId;
          bound.unconfirmedUpstreamTurnId = upstreamTurnId;
          throw this.unconfirmedTimeoutError(bound.displayName, upstreamTurnId);
        }
        if (
          idleTimedOut ||
          code === "oar_prompt_timeout" ||
          code === "oar_idle_timeout" ||
          code === "executor_timeout"
        ) {
          const stopped = await this.confirmSessionTurnStopped(bound.sessionKey);
          if (!stopped) {
            bound.unhealthy = true;
            bound.unconfirmedTurnId = turnId;
            bound.unconfirmedUpstreamTurnId = upstreamTurnId;
            throw this.unconfirmedTimeoutError(bound.displayName, upstreamTurnId);
          }
          throw new TsChatOarRuntimeError(
            idleTimedOut
              ? `${bound.displayName} turn stopped producing activity.`
              : `${bound.displayName} turn reached its hard time limit.`,
            idleTimedOut ? "idle_timeout" : "hard_timeout",
            hostToolGate(
              idleTimedOut
                ? `${bound.displayName} turn stopped producing activity.`
                : `${bound.displayName} turn reached its hard time limit.`,
              "Interrupt the turn or retry in the same session.",
            ),
          );
        }
        bound.unhealthy = true;
        throw new TsChatOarRuntimeError(
          `${bound.displayName} turn failed: ${errorMessageOf(error)}`,
          code,
          hostToolGate(
            `${bound.displayName} turn failed: ${errorMessageOf(error)}`,
            `Check the local ${bound.displayName} installation and retry.`,
          ),
        );
      } finally {
        sendPromptSettled = true;
        clearIdleTimer();
        if (bound.activeTurnId === turnId && bound.unconfirmedTurnId === null) {
          bound.activeTurnId = null;
          bound.activeUpstreamTurnId = null;
        }
      }

      await emitChain;

      const nativeId = String(promptResult.native_session_id ?? "");
      if (nativeId) {
        if (nativeId !== bound.nativeSessionId) {
          bound.contextGeneration = randomUUID().replaceAll("-", "");
        }
        bound.nativeSessionId = nativeId;
      }

      const runKind = String(promptResult.kind ?? "");
      const outcome = isRecord(promptResult.outcome) ? promptResult.outcome : {};
      const outcomeKind = String(outcome.kind ?? "");

      if (idleTimedOut || promptResult.interrupted_by === "timeout") {
        const stopped = await this.confirmSessionTurnStopped(bound.sessionKey);
        if (!stopped) {
          bound.unhealthy = true;
          bound.unconfirmedTurnId = turnId;
          bound.unconfirmedUpstreamTurnId = upstreamTurnId;
          throw this.unconfirmedTimeoutError(bound.displayName, upstreamTurnId);
        }
        const timeoutCode = idleTimedOut ? "idle_timeout" : "hard_timeout";
        const timeoutSummary = idleTimedOut
          ? `${bound.displayName} turn stopped producing activity.`
          : `${bound.displayName} turn reached its hard time limit.`;
        await buffer.close();
        await this.failTurn(sessionId, turnId, timeoutCode, timeoutSummary, "timed_out");
        return await this.loadTurnRecord(sessionId, turnId);
      }

      if (runKind === "rejected") {
        const code = String(promptResult.code ?? "");
        if (OAR_TERMINAL_SESSION_REJECTIONS.has(code)) {
          bound.unhealthy = true;
        }
        if (promptResult.failure === "input_too_large") {
          throw new TsChatOarRuntimeError(
            `${bound.displayName} rejected the input before starting the turn.`,
            "input_too_large",
            hostToolGate(
              `${bound.displayName} rejected the input before starting the turn.`,
              "Reduce the initial context and retry.",
            ),
          );
        }
        const reason = String(promptResult.reason ?? (code || "prompt rejected"));
        throw new TsChatOarRuntimeError(
          `${bound.displayName} rejected prompt: ${reason}`,
          "protocol_error",
          hostToolGate(
            `${bound.displayName} rejected prompt: ${reason}`,
            `Check the local ${bound.displayName} session and retry.`,
          ),
        );
      }

      if (runKind === "interrupted" || outcomeKind === "aborted" || outcomeKind === "interrupted") {
        emitActivity(activitySteps.finishTurn(false));
        await emitChain;
        if (await executionEnded()) {
          await buffer.close();
          return await this.loadTurnRecord(sessionId, turnId);
        }
        throw new TsChatOarRuntimeError(
          `${bound.displayName} turn was interrupted.`,
          "interrupted",
          hostToolGate(
            `${bound.displayName} turn was interrupted.`,
            "Send a new message to continue in this session.",
          ),
        );
      }

      if (outcomeKind === "failed") {
        emitActivity(activitySteps.finishTurn(false));
        await emitChain;
        const loopxFailure = isRecord(promptResult.loopx_failure)
          ? promptResult.loopx_failure
          : null;
        const failureKind = String(loopxFailure?.failure_kind ?? "runtime_error");
        if (outcome.failure === "runtime_exited") {
          bound.unhealthy = true;
        }
        throw new TsChatOarRuntimeError(
          String(
            outcome.reason ??
              `${bound.displayName} reported a terminal turn failure.`,
          ),
          failureKind,
          hostToolGate(
            String(
              outcome.reason ??
                `${bound.displayName} reported a terminal turn failure.`,
            ),
            `Check the local ${bound.displayName} runtime and retry.`,
          ),
        );
      }

      if (runKind !== "ended" || outcomeKind !== "completed") {
        emitActivity(activitySteps.finishTurn(false));
        await emitChain;
        throw new TsChatOarRuntimeError(
          `${bound.displayName} turn did not complete.`,
          "protocol_error",
          hostToolGate(
            `${bound.displayName} turn did not complete.`,
            `Check the local ${bound.displayName} runtime and retry.`,
          ),
        );
      }

      emitActivity(activitySteps.finishTurn(true));

      // Persist context usage reading (without bumping updated_at).
      let turnContextUsage: JsonObject | null = null;
      const extractedUsage = contextUsageFromOarResult(promptResult);
      if (extractedUsage !== null) {
        try {
          await recordContextUsage({
            runtime_root: this.runtimeRoot,
            session_id: sessionId,
            value: extractedUsage,
          });
          turnContextUsage = extractedUsage;
        } catch {
          // Telemetry write must not fail turn completion.
        }
      }

      const resultText = String(promptResult.text ?? "");
      const streamedResponse = parts.join("");
      const rawResponse = streamedResponse.trim() ? streamedResponse : resultText;
      if (
        streamErrors.length > 0 &&
        (!rawResponse.trim() || (options.rawPrompt && !rawResponse.includes("{")))
      ) {
        bound.unhealthy = true;
        throw new TsChatOarRuntimeError(
          `${bound.displayName} encountered upstream stream errors without a verifiable result: ${streamErrors[streamErrors.length - 1]}`,
          "upstream_stream_timeout",
        );
      }
      if (!rawResponse.trim()) {
        throw new TsChatOarRuntimeError(
          `${bound.displayName} completed without returning an answer.`,
          "provider_empty_response",
        );
      }
      if (!options.rawPrompt) {
        bound.turnPromptPrimed = true;
      }
      if (parts.length === 0 && resultText) {
        const visible = displayFilter.feed(resultText);
        if (visible) {
          visibleDeltaCount += 1;
          enqueueEmit("answer.delta", { text: visible });
        }
      }
      const tail = displayFilter.finish();
      if (tail) {
        visibleDeltaCount += 1;
        enqueueEmit("answer.delta", { text: tail });
      }
      const response = parseAgentResponse(rawResponse, {
        protectedPaths: [bound.workDir],
      });
      enqueueEmit("agent.phase", { label: "正在整理回答" });
      if (visibleDeltaCount === 0) {
        enqueueEmit("answer.delta", { text: String(response.message ?? "") });
      }
      enqueueEmit("answer.final", { response });
      await emitChain;
      await buffer.close();

      if (await executionEnded()) {
        return await this.loadTurnRecord(sessionId, turnId);
      }

      const completedAt = utcNowIso();
      const completingRes = await updateTurn({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
        expected_statuses: ["starting", "running"],
        changes: {
          status: "completing",
          response,
          completed_at: completedAt,
          last_activity_at: completedAt,
        },
      });
      if (!isRecord(completingRes.turn)) {
        return await this.loadTurnRecord(sessionId, turnId);
      }

      // If upstream_thread_id bound on Turn 1, restore Turn 1's usage reading.
      const currentSession = await this.loadSessionRecord(sessionId);
      const prevThreadId = String(currentSession?.upstream_thread_id ?? "");
      if (bound.nativeSessionId && bound.nativeSessionId !== prevThreadId) {
        await updateSession({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          changes: { upstream_thread_id: bound.nativeSessionId },
        });
        if (turnContextUsage !== null) {
          await recordContextUsage({
            runtime_root: this.runtimeRoot,
            session_id: sessionId,
            value: turnContextUsage,
          }).catch(() => {});
        }
      }

      const finalized = await finalizeManagedTurnCompletion({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
      });
      return isRecord(finalized.turn) ? finalized.turn : null;
    } catch (error) {
      if (buffer) {
        await buffer.close().catch(() => {});
      }
      const code = errorCodeOf(error);
      const message = errorMessageOf(error);
      const gate = error instanceof TsChatOarRuntimeError ? error.gate : null;
      if (
        code === "oar_abort_unconfirmed" &&
        (() => {
          const b = this.boundSessions.get(sessionId);
          return !b || b.unconfirmedTurnId === null || b.unconfirmedTurnId === turnId;
        })()
      ) {
        await this.holdUnconfirmedAbortTurn(sessionId, turnId, message, gate);
        return await this.loadTurnRecord(sessionId, turnId);
      }
      if (code === "idle_timeout" || code === "hard_timeout") {
        await this.failTurn(sessionId, turnId, code, message, "timed_out", gate);
        return await this.loadTurnRecord(sessionId, turnId);
      }
      await this.failTurn(sessionId, turnId, code, message, "failed", gate);
      if (code === "oar_previous_abort_unconfirmed") {
        return await this.loadTurnRecord(sessionId, turnId);
      }
      const bound = this.boundSessions.get(sessionId);
      if (bound && bound.unhealthy) {
        this.boundSessions.delete(sessionId);
        await this.hub.closeSession(bound.sessionKey).catch(() => {});
        await updateSession({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          changes: {
            status: "stale",
            last_error_code: "transport_disconnected",
          },
        }).catch(() => {});
      }
      return await this.loadTurnRecord(sessionId, turnId);
    } finally {
      const bound = this.boundSessions.get(sessionId);
      if (bound && bound.activeTurnId === turnId && bound.unconfirmedTurnId === null) {
        bound.activeTurnId = null;
        bound.activeUpstreamTurnId = null;
      }
      this.turnBuffers.delete(turnKey);
      if (buffer) {
        await buffer.close().catch(() => {});
      }
      await lock.release();
    }
  }

  async steerActiveTurn(
    sessionId: string,
    options: SteerTurnOptions,
  ): Promise<SteerTurnResult> {
    const text = options.input.trim();
    const expectedTurnId = options.expectedTurnId.trim();
    if (!text || !expectedTurnId) {
      throw new TsChatOarRuntimeError(
        "steering requires input and expectedTurnId",
        "invalid_request",
      );
    }
    const bound = this.boundSessions.get(sessionId);
    if (bound && bound.unconfirmedTurnId !== null) {
      const summary = "Previous cancellation remains unconfirmed; steering blocked.";
      throw new TsChatOarRuntimeError(
        summary,
        "oar_abort_unconfirmed",
        hostToolGate(
          summary,
          "Inspect or interrupt the active turn before steering.",
        ),
      );
    }
    if (!bound || bound.unhealthy) {
      throw new TsChatOarRuntimeError(
        "OAR session is unavailable for steering.",
        "steer_session_unavailable",
      );
    }
    if (bound.activeTurnId !== expectedTurnId || !bound.activeUpstreamTurnId) {
      throw new TsChatOarRuntimeError(
        `Steering target '${expectedTurnId}' is not the active turn.`,
        "steer_turn_mismatch",
      );
    }
    let response: Record<string, unknown>;
    try {
      response = await this.hub.steerOrQueue({
        sessionKey: bound.sessionKey,
        input: text,
        ...(options.inputId ? { inputId: options.inputId } : {}),
        expectedTurnId: bound.activeUpstreamTurnId,
        requireSteer: options.requireSteer === true,
      });
    } catch (error) {
      const code = errorCodeOf(error);
      if (code === "oar_turn_mismatch") {
        throw new TsChatOarRuntimeError(
          `${bound.displayName} steering target did not match the active turn: ${errorMessageOf(error)}`,
          "live_steering_turn_mismatch",
        );
      }
      if (OAR_TERMINAL_SESSION_REJECTIONS.has(code)) {
        throw new TsChatOarRuntimeError(
          `${bound.displayName} session is no longer attached for steering: ${errorMessageOf(error)}`,
          "live_steering_session_not_attached",
        );
      }
      if (code === "oar_no_active_turn") {
        throw new TsChatOarRuntimeError(
          `${bound.displayName} has no active turn to steer: ${errorMessageOf(error)}`,
          "live_steering_requires_active_turn",
        );
      }
      throw new TsChatOarRuntimeError(
        `${bound.displayName} steering delivery could not be confirmed: ${errorMessageOf(error)}`,
        "live_steering_delivery_unresolved",
      );
    }
    const rawResult = isRecord(response.result) ? response.result : {};
    const landed = String(rawResult.landed ?? "").trim();
    const confirmedUpstreamTurnId = String(response.turn_id ?? "").trim();
    if (landed === "rejected") {
      const reason = String(rawResult.reason ?? rawResult.code ?? "steering rejected");
      throw new TsChatOarRuntimeError(
        `${bound.displayName} rejected steering input: ${reason}`,
        "steer_rejected",
        hostToolGate(
          `${bound.displayName} rejected steering input: ${reason}`,
          "Send a new message or retry once the active turn settles.",
        ),
      );
    }
    if (
      (landed !== "steered" && landed !== "queued") ||
      confirmedUpstreamTurnId !== bound.activeUpstreamTurnId
    ) {
      throw new TsChatOarRuntimeError(
        `${bound.displayName} steering delivery could not be confirmed on the expected active turn.`,
        "live_steering_delivery_unresolved",
      );
    }
    return {
      turn_id: expectedTurnId,
      landed,
      delivery_mode: landed === "steered" ? "mid_turn_steer" : "queued_next_turn",
    };
  }

  async interruptTurn(
    sessionId: string,
    turnId: string,
    options: { timeoutMs?: number } = {},
  ): Promise<JsonObject> {
    const turn = await this.loadTurnRecord(sessionId, turnId);
    if (!turn) {
      throwChatKeyError("chat turn was not found");
    }
    if (typeof turn.status === "string" && TERMINAL_TURN_STATES.has(turn.status)) {
      return turn;
    }
    const interruptRes = await beginTurnInterrupt({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      expected_statuses: ["queued", "starting", "running", "interrupting"],
    });
    if (!isRecord(interruptRes.turn)) {
      const current = await this.loadTurnRecord(sessionId, turnId);
      if (!current) throwChatKeyError("chat turn was not found");
      if (current.status === "completing") {
        const finalized = await finalizeManagedTurnCompletion({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          turn_id: turnId,
        });
        return isRecord(finalized.turn) ? finalized.turn : current;
      }
      return current;
    }

    const turnKey = keyOf(sessionId, turnId);
    this.cancelledTurns.add(turnKey);

    const session = await this.loadSessionRecord(sessionId);
    const targetIsActive = Boolean(session && session.active_turn_id === turnId);

    const bound = this.boundSessions.get(sessionId);
    const inflight = this.inflightTurns.get(turnKey);
    const buffer = this.turnBuffers.get(turnKey);
    const timeoutMs = options.timeoutMs ?? this.interruptTimeoutMs;
    const isRetainedUnconfirmed = Boolean(bound && bound.unconfirmedTurnId === turnId);
    const expectedUpstreamId = bound
      ? bound.unconfirmedUpstreamTurnId ??
        bound.activeUpstreamTurnId ??
        (typeof turn.upstream_turn_id === "string" && turn.upstream_turn_id
          ? turn.upstream_turn_id
          : undefined)
      : undefined;

    try {
      if (targetIsActive && bound) {
        if (isRetainedUnconfirmed || inflight || expectedUpstreamId) {
          let abortReply: Record<string, unknown> | null = null;
          let confirmedAlreadyStopped = false;
          try {
            abortReply = await this.hub.abortTurn(bound.sessionKey, expectedUpstreamId);
          } catch (error) {
            const code = errorCodeOf(error);
            if (isRetainedUnconfirmed && OAR_TERMINAL_SESSION_REJECTIONS.has(code)) {
              confirmedAlreadyStopped = true;
            } else if (isRetainedUnconfirmed && code === "oar_turn_mismatch") {
              if (await this.confirmSessionTurnStopped(bound.sessionKey)) {
                confirmedAlreadyStopped = true;
              } else {
                throw new TsChatOarRuntimeError(
                  `OAR did not confirm cancellation of turn '${turnId}' (oar_turn_mismatch)`,
                  "oar_abort_unconfirmed",
                );
              }
            } else {
              throw new TsChatOarRuntimeError(
                `OAR did not confirm cancellation of turn '${turnId}' (${code}: ${errorMessageOf(error)})`,
                "oar_abort_unconfirmed",
              );
            }
          }
          if (!confirmedAlreadyStopped && abortReply !== null) {
            const outcome = isRecord(abortReply.outcome) ? abortReply.outcome : null;
            const accepted = outcome?.kind === "accepted";
            const noActive = outcome?.code === "no_active_turn";
            const idleConfirmed =
              noActive && (await this.confirmSessionTurnStopped(bound.sessionKey));
            if (!accepted && !idleConfirmed) {
              const reason = String(outcome?.code ?? outcome?.kind ?? "invalid response");
              throw new TsChatOarRuntimeError(
                `OAR did not confirm cancellation of turn '${turnId}' (${reason})`,
                "oar_abort_unconfirmed",
              );
            }
          }
        }
      } else if (
        targetIsActive &&
        !bound &&
        (turn.upstream_turn_id ||
          turn.status === "running" ||
          (turn.status === "interrupting" && turn.started_at))
      ) {
        throw new Error("active Turn transport is unavailable");
      }

      if (inflight) {
        let timer: ReturnType<typeof setTimeout> | undefined;
        const settled = await Promise.race([
          inflight.then(() => true),
          new Promise<boolean>((resolvePromise) => {
            timer = setTimeout(() => resolvePromise(false), timeoutMs);
            timer.unref?.();
          }),
        ]).finally(() => {
          if (timer !== undefined) clearTimeout(timer);
        });
        if (!settled) {
          throw new TsChatOarRuntimeError(
            "Turn worker has not acknowledged stop",
            "oar_abort_unconfirmed",
          );
        }
      }
      if (targetIsActive && bound && isRetainedUnconfirmed) {
        bound.unconfirmedTurnId = null;
        bound.unconfirmedUpstreamTurnId = null;
        bound.activeTurnId = null;
        bound.activeUpstreamTurnId = null;
        bound.unhealthy = false;
      }
    } catch (error) {
      const latestTurn = (await this.loadTurnRecord(sessionId, turnId)) ?? turn;
      const errCode =
        latestTurn.error_code === "oar_abort_unconfirmed" ||
        errorCodeOf(error) === "oar_abort_unconfirmed"
          ? "oar_abort_unconfirmed"
          : "runtime_error";
      if (errCode === "oar_abort_unconfirmed" && targetIsActive && bound) {
        bound.unconfirmedTurnId = turnId;
        bound.unconfirmedUpstreamTurnId = expectedUpstreamId ?? null;
        bound.unhealthy = true;
      }
      const diagnostic = errorMessageOf(error);
      await updateTurn({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
        expected_statuses: ["interrupting"],
        changes: {
          error_code: errCode,
          error: UNCONFIRMED_INTERRUPT_MESSAGE,
        },
      });
      await appendEventsBatch({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
        events: [
          {
            schema_version: CHAT_EVENT_SCHEMA_VERSION,
            kind: "agent.phase",
            created_at: utcNowIso(),
            payload: {
              phase: "interrupting",
              error_code: errCode,
              label: UNCONFIRMED_INTERRUPT_MESSAGE,
              diagnostic,
            },
          },
        ],
      });
      await appendMessage({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        role: "error",
        text: UNCONFIRMED_INTERRUPT_MESSAGE,
        turn_id: turnId,
      });
      throw new TsChatOarRuntimeError(
        UNCONFIRMED_INTERRUPT_MESSAGE,
        errCode,
        errCode === "oar_abort_unconfirmed"
          ? hostToolGate(
              UNCONFIRMED_INTERRUPT_MESSAGE,
              "Retry interrupting the active turn before sending a new prompt.",
            )
          : null,
      );
    }

    if (buffer) {
      await buffer.close().catch(() => {});
    }
    const completedAt = utcNowIso();
    const updatedRes = await updateTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      expected_statuses: ["interrupting"],
      changes: {
        status: "interrupted",
        error_code: null,
        error: null,
        completed_at: completedAt,
        last_activity_at: completedAt,
      },
    });
    this.cancelledTurns.delete(turnKey);
    const updated = isRecord(updatedRes.turn) ? updatedRes.turn : null;
    if (!updated) {
      const current = await this.loadTurnRecord(sessionId, turnId);
      if (!current) throwChatKeyError("chat turn was not found");
      return current;
    }
    await appendEventsBatch({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      events: [
        {
          schema_version: CHAT_EVENT_SCHEMA_VERSION,
          kind: "turn.interrupted",
          created_at: completedAt,
          payload: {},
        },
      ],
    });
    await appendMessage({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      role: "agent",
      text: INTERRUPTED_MESSAGE,
      turn_id: turnId,
    });
    if (targetIsActive) {
      await releaseActiveTurn({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
        set_last_activity_at: true,
        last_activity_at: completedAt,
        set_last_error_code: true,
        last_error_code: null,
      });
    }
    return updated;
  }

  async recoverExitedTurn(sessionId: string, turnId?: string | null): Promise<void> {
    let targetTurnId = typeof turnId === "string" && turnId ? turnId : "";
    if (!targetTurnId) {
      const initialSession = await this.loadSessionRecord(sessionId);
      if (!initialSession) return;
      targetTurnId =
        typeof initialSession.active_turn_id === "string"
          ? initialSession.active_turn_id
          : "";
      if (!targetTurnId) return;
    }
    if (this.inflightTurns.has(keyOf(sessionId, targetTurnId))) {
      return;
    }
    const lockPath = executionLockPath(this.paths, sessionId, targetTurnId);
    const observed = await readChatExecutionOwner(lockPath);
    if (!observed) {
      const session = await this.loadSessionRecord(sessionId);
      const turn = await this.loadTurnRecord(sessionId, targetTurnId);
      if (
        session &&
        turn &&
        turn.status === "failed" &&
        turn.error_code === QUEUED_TURN_ATTACHMENTS_INVALID_CODE
      ) {
        await completeRecoveredTerminalization({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          turn_id: targetTurnId,
          session,
          turn,
          recovery_messages: {
            [QUEUED_TURN_ATTACHMENTS_INVALID_CODE]: QUEUED_TURN_ATTACHMENTS_INVALID_ERROR,
          },
        });
      }
      return;
    }
    const lock = await tryAcquireExecutionLock(lockPath, {
      preserveHolder: true,
      paths: this.paths,
    });
    if (!lock) return;
    try {
      const owner = await readChatExecutionOwner(lockPath);
      if (!owner || !jsonDeepEqualWithNumbers(owner.record, undefined, observed.record, undefined)) return;
      const {state: currentState, record: current} = owner;
      const session = await this.loadSessionRecord(sessionId);
      const turn = await this.loadTurnRecord(sessionId, targetTurnId);
      if (!session || !turn) return;
      if (turn.status === "interrupting" && processIsAlive(current.pid)) {
        return;
      }
      const managed = session.session_mode === "managed_runtime";
      if (managed && turn.status === "completing" && !turn.completion_id) {
        await finalizeManagedTurnCompletion({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          turn_id: targetTurnId,
        });
        return;
      }
      const recovery = mayRecoverChatTurn({
        session: {
          status: session.status ?? null,
          active_turn_id: session.active_turn_id ?? null,
        },
        turn: {
          turn_id: turn.turn_id ?? null,
          status: turn.status ?? null,
        },
        managed,
        owner_dead: true,
      });
      if (recovery.allowed) {
        let code = currentState === "dead" ? "server_restarted" : WORKER_EXITED_CODE;
        let message =
          currentState === "dead" ? SERVER_RESTARTED_MESSAGE : WORKER_EXITED_MESSAGE;
        let expectedStatuses = ["starting", "running", "interrupting"];
        if (
          session.steward_context &&
          turn.status === "starting" &&
          turn.execution_dispatch === "pending"
        ) {
          code = BEFORE_DISPATCH_CODE;
          message = BEFORE_DISPATCH_MESSAGE;
          expectedStatuses = ["starting"];
        }
        await this.failTurn(
          sessionId,
          targetTurnId,
          code,
          message,
          "failed",
          null,
          expectedStatuses,
        );
      } else {
        await completeRecoveredTerminalization({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          turn_id: targetTurnId,
          session,
          turn,
          recovery_messages: {
            server_restarted: SERVER_RESTARTED_MESSAGE,
            [WORKER_EXITED_CODE]: WORKER_EXITED_MESSAGE,
            [BEFORE_DISPATCH_CODE]: BEFORE_DISPATCH_MESSAGE,
            runtime_error: WORKER_EXITED_MESSAGE,
          },
        });
      }
    } finally {
      await lock.release();
    }
  }

  async recoverDeadExecutionTurns(): Promise<number> {
    let sessions: JsonObject[];
    try {
      const res = await listSessions({ runtime_root: this.runtimeRoot });
      sessions = Array.isArray(res.sessions)
        ? res.sessions.filter((s): s is JsonObject => isRecord(s))
        : [];
    } catch {
      return 0;
    }
    let recovered = 0;
    for (const session of sessions) {
      if (session.status === "closed") continue;
      const sessionId = typeof session.session_id === "string" ? session.session_id : "";
      const activeTurnId =
        typeof session.active_turn_id === "string" ? session.active_turn_id : "";
      if (!sessionId || !activeTurnId) continue;
      try {
        const lockPath = executionLockPath(this.paths, sessionId, activeTurnId);
        const { state } = await inspectExecutionLockLiveness(lockPath);
        if (state !== "dead") continue;
        await this.recoverExitedTurn(sessionId, activeTurnId);
        const refreshed = await this.loadSessionRecord(sessionId);
        if (refreshed && !refreshed.active_turn_id) {
          recovered += 1;
        }
      } catch {
        continue;
      }
    }
    return recovered;
  }

  async drainSessionQueue(
    sessionId: string,
    options: RunTurnOptions = {},
  ): Promise<number> {
    let executed = 0;
    while (!this.closed) {
      const bound = this.boundSessions.get(sessionId);
      if (bound && bound.unconfirmedTurnId !== null) break;
      await this.recoverExitedTurn(sessionId);
      const claimRes = await claimNextQueuedTurn({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
      });
      if (claimRes.status === "closed") break;
      const nextTurn = isRecord(claimRes.turn) ? claimRes.turn : null;
      if (!nextTurn || typeof nextTurn.turn_id !== "string") break;
      await this.runAcceptedTurn(sessionId, nextTurn.turn_id, options);
      executed += 1;
    }
    return executed;
  }

  async waitForTurn(
    sessionId: string,
    turnId: string,
    timeoutMs: number | null = null,
  ): Promise<JsonObject> {
    const turnKey = keyOf(sessionId, turnId);
    const inflight = this.inflightTurns.get(turnKey);
    if (inflight) {
      const closeSignal = this.closeAbortController.signal;
      let timer: ReturnType<typeof setTimeout> | undefined;
      let onClose: (() => void) | undefined;
      const waiters: Promise<unknown>[] = [
        inflight,
        new Promise<void>((_resolve, reject) => {
          if (closeSignal.aborted) {
            reject(new TsChatOarRuntimeError("Chat OAR runtime is closed", "runtime_closed"));
            return;
          }
          onClose = () => {
            reject(new TsChatOarRuntimeError("Chat OAR runtime is closed", "runtime_closed"));
          };
          closeSignal.addEventListener("abort", onClose, { once: true });
        }),
      ];
      if (timeoutMs !== null) {
        waiters.push(
          new Promise<void>((_resolve, reject) => {
            timer = setTimeout(
              () => reject(new Error("chat turn wait timed out")),
              timeoutMs,
            );
            timer.unref?.();
          }),
        );
      }
      await Promise.race(waiters).finally(() => {
        if (timer !== undefined) clearTimeout(timer);
        if (onClose !== undefined) closeSignal.removeEventListener("abort", onClose);
      });
    }
    const turn = await this.loadTurnRecord(sessionId, turnId);
    if (!turn) throwChatKeyError("chat turn was not found");
    return turn;
  }

  async close(): Promise<void> {
    this.closed = true;
    if (!this.closeAbortController.signal.aborted) {
      this.closeAbortController.abort();
    }
    const inflight = [...this.inflightTurns.values()];
    if (inflight.length > 0) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      await Promise.race([
        Promise.allSettled(inflight),
        new Promise<void>((resolveWait) => {
          timer = setTimeout(resolveWait, 2000);
          timer.unref?.();
        }),
      ]).finally(() => {
        if (timer !== undefined) clearTimeout(timer);
      });
    }
    const buffers = [...this.turnBuffers.values()];
    this.turnBuffers.clear();
    await Promise.all(buffers.map((b) => b.close().catch(() => {})));
    const sessions = [...this.boundSessions.entries()];
    this.boundSessions.clear();
    await Promise.all(
      sessions.map(([, b]) => this.hub.closeSession(b.sessionKey).catch(() => {})),
    );
  }

  private async confirmSessionTurnStopped(sessionKey: string): Promise<boolean> {
    try {
      const telemetry = await this.hub.sessionTelemetry(sessionKey, true);
      const live = boundLiveStatus(telemetry as JsonObject, sessionKey);
      return (live !== null && live.kind === "idle") || telemetry.exited === true;
    } catch (error) {
      return OAR_TERMINAL_SESSION_REJECTIONS.has(errorCodeOf(error));
    }
  }

  private unconfirmedTimeoutError(
    displayName: string,
    turnId: string,
  ): TsChatOarRuntimeError {
    const summary = `${displayName} turn timed out and cancellation of turn '${turnId}' remains unconfirmed.`;
    return new TsChatOarRuntimeError(
      summary,
      "oar_abort_unconfirmed",
      hostToolGate(
        summary,
        "Inspect or interrupt the active turn before sending a new prompt; do not retry in this session until it stops.",
      ),
    );
  }

  private async holdUnconfirmedAbortTurn(
    sessionId: string,
    turnId: string,
    message: string,
    gate: JsonObject | null,
  ): Promise<void> {
    const heldRes = await beginTurnInterrupt({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      expected_statuses: ["starting", "running", "interrupting"],
    });
    if (!isRecord(heldRes.turn)) return;
    const now = utcNowIso();
    await updateTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      expected_statuses: ["interrupting"],
      changes: {
        error_code: "oar_abort_unconfirmed",
        error: message,
        last_activity_at: now,
      },
    });
    const payload: JsonObject = {
      phase: "interrupting",
      error_code: "oar_abort_unconfirmed",
      label: message,
    };
    if (gate) payload.gate = gate;
    await appendEventsBatch({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      events: [
        {
          schema_version: CHAT_EVENT_SCHEMA_VERSION,
          kind: "agent.phase",
          created_at: now,
          payload,
        },
      ],
    });
    await appendMessage({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      role: "error",
      text: message,
      turn_id: turnId,
    });
  }

  private async failTurn(
    sessionId: string,
    turnId: string,
    errorCode: string,
    message: string,
    status: "failed" | "timed_out",
    gate: JsonObject | null = null,
    expectedStatuses: readonly string[] = ["starting", "running"],
  ): Promise<void> {
    const completedAt = utcNowIso();
    const failedRes = await updateTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      expected_statuses: [...expectedStatuses],
      changes: {
        status,
        error_code: errorCode,
        error: message,
        completed_at: completedAt,
        last_activity_at: completedAt,
      },
    });
    if (!isRecord(failedRes.turn)) return;
    const payload: JsonObject = { error_code: errorCode, message };
    if (gate) payload.gate = gate;
    await appendEventsBatch({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      events: [
        {
          schema_version: CHAT_EVENT_SCHEMA_VERSION,
          kind: "turn.failed",
          created_at: completedAt,
          payload,
        },
      ],
    });
    await appendMessage({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      role: "error",
      text: message,
      turn_id: turnId,
    });
    await releaseActiveTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      set_last_activity_at: true,
      last_activity_at: completedAt,
      set_last_error_code: true,
      last_error_code: errorCode,
    });
  }

  private async loadSessionRecord(sessionId: string): Promise<JsonObject | null> {
    const res = await loadSession({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
    });
    return isRecord(res.session) ? res.session : null;
  }

  private async loadTurnRecord(
    sessionId: string,
    turnId: string,
  ): Promise<JsonObject | null> {
    const res = await loadTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
    });
    return isRecord(res.turn) ? res.turn : null;
  }

  private async loadExecutionState(
    sessionId: string,
    turnId: string,
  ): Promise<{ session: JsonObject | null; turn: JsonObject | null }> {
    const [sessionRes, turnRes] = await Promise.all([
      loadSession({ runtime_root: this.runtimeRoot, session_id: sessionId }),
      loadTurn({
        runtime_root: this.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
      }),
    ]);
    return {
      session: isRecord(sessionRes.session) ? sessionRes.session : null,
      turn: isRecord(turnRes.turn) ? turnRes.turn : null,
    };
  }

  private async persistUpstreamTurnId(
    sessionId: string,
    turnId: string,
    upstreamTurnId: string,
  ): Promise<void> {
    await updateTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
      expected_statuses: ["starting", "running", "interrupting"],
      changes: { upstream_turn_id: upstreamTurnId },
    });
  }
}
