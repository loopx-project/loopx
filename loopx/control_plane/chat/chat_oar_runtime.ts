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
import { execFileSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { constants, readFileSync, realpathSync } from "node:fs";
import { lstat, open, readFile } from "node:fs/promises";
import { hostname } from "node:os";
import { dirname, join, resolve } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  acquireFileMutationLock,
  releaseFileMutationLock,
  type FileMutationLock,
} from "../effect_runtime_io.ts";
import type { OarSessionHub, OpenOarSessionParams } from "../oar/session_hub.ts";
import type { ScriptedTurnSpec } from "../oar/scripted_test_runtime.ts";
import {
  mayContinueChatTurn,
  mayRecoverChatTurn,
} from "../turn_driver/chat_turn_acceptance.ts";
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
  assertContainedNonSymlink,
  chatStorePaths,
  dirOpaqueId,
  isRecord,
  jsonDeepEqualWithNumbers,
  nodeErrCode,
  sessionDir,
  throwChatKeyError,
  utcNowIso,
  type ChatStorePaths,
} from "./chat_store_io.ts";
import {
  beginTurnInterrupt,
  finalizeManagedTurnCompletion,
  loadTurn,
  updateTurn,
} from "./chat_turn_store.ts";

export const LOCK_HOLDER_SCHEMA_VERSION = "file_lock_holder_v0";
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

const SAFE_LABEL_RE = /[^A-Za-z0-9._:@-]+/g;
const OAR_TERMINAL_SESSION_REJECTIONS = new Set([
  "oar_session_not_found",
  "oar_session_closed",
  "oar_session_unavailable",
  "session_not_found",
]);
const DEFAULT_EVENT_FLUSH_INTERVAL_MS = 50;
const DEFAULT_METADATA_CHECKPOINT_INTERVAL_MS = 500;
const DEFAULT_INTERRUPT_TIMEOUT_MS = 5000;
const HOLDER_RECORD_FIELDS = new Set([
  "schema_version",
  "lock_id",
  "policy",
  "host",
  "machine_id",
  "pid",
  "agent_id",
  "operation",
  "acquired_at",
  "released_at",
]);

export type ExecutionLockLivenessState =
  | "live"
  | "released"
  | "dead"
  | "foreign_host"
  | "unreadable"
  | "absent";

export interface ExecutionLockLiveness {
  readonly state: ExecutionLockLivenessState;
  readonly record: JsonObject;
}

export interface ExecutionLockHandle {
  readonly lockPath: string;
  readonly holderPath: string;
  release(): Promise<void>;
}

export class TsChatOarRuntimeError extends Error {
  readonly errorCode: string;
  readonly gate: JsonObject | null;

  constructor(message: string, errorCode: string, gate: JsonObject | null = null) {
    super(message);
    this.name = "TsChatOarRuntimeError";
    this.errorCode = errorCode;
    this.gate = gate;
  }
}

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

function safeLabel(value: unknown, fallback: string): string {
  const compact = String(value ?? "")
    .trim()
    .replace(SAFE_LABEL_RE, "_")
    .replace(/^[._-]+|[._-]+$/g, "");
  return compact.slice(0, 128) || fallback;
}

let cachedMachineId: string | null | undefined;

export function lockHolderHostLabel(): string {
  return safeLabel(hostname(), "unknown");
}

export function lockHolderMachineId(): string | null {
  if (cachedMachineId !== undefined) return cachedMachineId;
  let raw = "";
  if (process.platform === "darwin") {
    try {
      const stdout = execFileSync("ioreg", ["-rd1", "-c", "IOPlatformExpertDevice"], {
        encoding: "utf8",
        timeout: 2000,
        stdio: ["ignore", "pipe", "ignore"],
      });
      const match = /"IOPlatformUUID"\s*=\s*"([^"]+)"/.exec(stdout);
      if (match && match[1]) raw = match[1].trim();
    } catch {
      raw = "";
    }
  } else if (process.platform === "win32") {
    try {
      const stdout = execFileSync(
        "reg",
        ["query", "HKLM\\SOFTWARE\\Microsoft\\Cryptography", "/v", "MachineGuid"],
        { encoding: "utf8", timeout: 2000, stdio: ["ignore", "pipe", "ignore"] },
      );
      const match = /MachineGuid\s+REG_SZ\s+(\S+)/i.exec(stdout);
      if (match && match[1]) raw = match[1].trim();
    } catch {
      raw = "";
    }
  } else {
    for (const candidate of ["/etc/machine-id", "/var/lib/dbus/machine-id"]) {
      try {
        const text = readFileSync(candidate, "utf8").trim();
        if (text) {
          raw = text;
          break;
        }
      } catch {
        continue;
      }
    }
  }
  cachedMachineId = raw
    ? createHash("sha256")
        .update(`loopx-lock-machine-v1:${raw}`, "utf8")
        .digest("hex")
        .slice(0, 24)
    : null;
  return cachedMachineId;
}

export function lockHolderMatchesLocalMachine(record: JsonObject): boolean {
  const recordMid = record.machine_id;
  if (typeof recordMid === "string" && recordMid) {
    const localMid = lockHolderMachineId();
    return Boolean(localMid && recordMid === localMid);
  }
  return record.host === lockHolderHostLabel();
}

export function processIsAlive(pid: unknown): boolean {
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 0 || pid > 0xffffffff) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    const code = nodeErrCode(error);
    if (code === "EPERM") return true;
    return false;
  }
}

export function executionLockPath(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
): string {
  return join(
    sessionDir(paths, sessionId),
    "turns",
    `${dirOpaqueId(turnId, "turn_id")}.execution`,
  );
}

function executionHolderPath(targetPath: string): string {
  const baseLock = `${targetPath}.lock`;
  return process.platform === "win32" ? `${baseLock}.holder` : baseLock;
}

function resolveStrictFalse(targetPath: string): string {
  const full = resolve(targetPath);
  const missing: string[] = [];
  let cursor = full;
  while (true) {
    try {
      const real = realpathSync(cursor);
      return missing.length > 0 ? join(real, ...missing.reverse()) : real;
    } catch {
      const parent = dirname(cursor);
      if (parent === cursor) return full;
      missing.push(cursor.slice(parent.length + (parent.endsWith("/") || parent.endsWith("\\") ? 0 : 1)));
      cursor = parent;
    }
  }
}

export function computeLockId(targetPath: string): string {
  let address = resolveStrictFalse(targetPath);
  if (process.platform === "win32") {
    if (address.startsWith("\\\\?\\UNC\\")) {
      address = `\\\\${address.slice(8)}`;
    } else if (address.startsWith("\\\\?\\")) {
      address = address.slice(4);
    }
  }
  return createHash("sha256").update(address, "utf8").digest("hex").slice(0, 16);
}

async function writeHolderRecordInPlace(
  holderPath: string,
  record: JsonObject,
  paths?: ChatStorePaths,
): Promise<void> {
  if (paths) {
    await assertContainedNonSymlink(paths, holderPath);
  }
  const flags =
    constants.O_CREAT |
    constants.O_RDWR |
    (constants.O_NOFOLLOW ?? 0);
  const handle = await open(holderPath, flags, 0o600);
  try {
    const info = await handle.stat();
    if (!info.isFile()) {
      throw new TsChatOarRuntimeError(
        "Execution lock holder path must be a regular file",
        "lock_holder_invalid",
      );
    }
    const encoded = Buffer.from(`${JSON.stringify(record)}\n`, "utf8");
    await handle.truncate(0);
    let offset = 0;
    while (offset < encoded.length) {
      const { bytesWritten } = await handle.write(
        encoded,
        offset,
        encoded.length - offset,
        offset,
      );
      if (bytesWritten <= 0) {
        throw new Error("short write updating execution lock holder");
      }
      offset += bytesWritten;
    }
    await handle.sync();
  } finally {
    await handle.close();
  }
}

function filterHolderRecord(payload: unknown): JsonObject {
  if (!isRecord(payload)) return {};
  const filtered: JsonObject = {};
  for (const key of HOLDER_RECORD_FIELDS) {
    if (Object.hasOwn(payload, key)) {
      filtered[key] = payload[key];
    }
  }
  return filtered;
}

async function readHolderRecord(targetPath: string): Promise<{
  record: JsonObject;
  unreadable: boolean;
}> {
  const candidates =
    process.platform === "win32"
      ? [executionHolderPath(targetPath), `${targetPath}.lock.holder.json`]
      : [executionHolderPath(targetPath)];
  const records: JsonObject[] = [];
  let unreadable = false;
  for (const candidate of candidates) {
    let text: string;
    try {
      const info = await lstat(candidate);
      if (info.isSymbolicLink() || !info.isFile()) {
        unreadable = true;
        continue;
      }
      text = await readFile(candidate, "utf8");
    } catch (error) {
      if (nodeErrCode(error) === "ENOENT") continue;
      unreadable = true;
      continue;
    }
    try {
      const parsed = filterHolderRecord(JSON.parse(text));
      if (Object.keys(parsed).length > 0) {
        records.push(parsed);
      } else {
        unreadable = true;
      }
    } catch {
      unreadable = true;
    }
  }
  if (records.length === 0) return { record: {}, unreadable };
  records.sort((a, b) => String(a.acquired_at ?? "").localeCompare(String(b.acquired_at ?? "")));
  return { record: records[records.length - 1]!, unreadable };
}

/**
 * Classify the last holder of one ``.execution`` lock without mutating it.
 */
export async function inspectExecutionLockLiveness(
  targetPath: string,
): Promise<ExecutionLockLiveness> {
  const { record, unreadable } = await readHolderRecord(targetPath);
  if (Object.keys(record).length === 0) {
    return { state: unreadable ? "unreadable" : "absent", record: {} };
  }
  if (
    typeof record.pid !== "number" ||
    !Number.isInteger(record.pid) ||
    record.pid <= 0
  ) {
    return { state: "unreadable", record };
  }
  if (typeof record.released_at === "string" && record.released_at) {
    return { state: "released", record };
  }
  if (!lockHolderMatchesLocalMachine(record)) {
    return { state: "foreign_host", record };
  }
  return {
    state: processIsAlive(record.pid) ? "live" : "dead",
    record,
  };
}

/**
 * Acquire a single-flight cross-runtime execution lock.
 *
 * Returns ``null`` when another live TS/Python holder owns the lock, or when
 * the holder record is unreadable or belongs to a foreign host. Writes the
 * holder JSON in-place (never ``rename()``) to preserve POSIX ``flock`` inodes.
 */
export async function tryAcquireExecutionLock(
  targetPath: string,
  options: {
    agentId?: string;
    operation?: string;
    preserveHolder?: boolean;
    paths?: ChatStorePaths;
  } = {},
): Promise<ExecutionLockHandle | null> {
  const holderPath = executionHolderPath(targetPath);
  if (options.paths) {
    try {
      await assertContainedNonSymlink(options.paths, holderPath);
    } catch {
      return null;
    }
  }
  let mutationLock: FileMutationLock;
  try {
    mutationLock = await acquireFileMutationLock(targetPath, process.pid, 0);
  } catch {
    return null;
  }
  const preserveHolder = options.preserveHolder === true;
  let released = false;
  let record: JsonObject | null = null;
  try {
    const existing = await inspectExecutionLockLiveness(targetPath);
    if (
      !preserveHolder &&
      (existing.state === "live" ||
        existing.state === "foreign_host" ||
        existing.state === "unreadable")
    ) {
      await releaseFileMutationLock(targetPath, mutationLock.token, null, true).catch(() => {});
      return null;
    }
    if (!preserveHolder) {
      const machineId = lockHolderMachineId();
      record = {
        schema_version: LOCK_HOLDER_SCHEMA_VERSION,
        lock_id: computeLockId(targetPath),
        policy: "single_flight",
        host: lockHolderHostLabel(),
        ...(machineId ? { machine_id: machineId } : {}),
        pid: process.pid,
        agent_id: safeLabel(options.agentId ?? "loopx-chat", "unknown"),
        operation: safeLabel(options.operation ?? "execute_chat_turn", "single_flight"),
        acquired_at: utcNowIso(),
      };
      await writeHolderRecordInPlace(holderPath, record, options.paths);
    }
  } catch {
    await releaseFileMutationLock(targetPath, mutationLock.token, null, true).catch(() => {});
    return null;
  }

  return {
    lockPath: mutationLock.lockPath,
    holderPath,
    async release(): Promise<void> {
      if (released) return;
      released = true;
      try {
        if (!preserveHolder && record !== null) {
          await writeHolderRecordInPlace(
            holderPath,
            { ...record, released_at: utcNowIso() },
            options.paths,
          ).catch(() => {});
        }
      } finally {
        await releaseFileMutationLock(targetPath, mutationLock.token, null, true).catch(() => {});
      }
    },
  };
}

interface PendingBufferedEvent {
  readonly event: JsonObject;
  readonly appendId: string;
}

export interface TurnEventBufferOptions {
  readonly runtimeRoot: string;
  readonly sessionId: string;
  readonly turnId: string;
  readonly eventFlushIntervalMs?: number;
  readonly metadataCheckpointIntervalMs?: number;
  readonly clock?: () => number;
}

/**
 * Buffer live Turn events in memory and flush them in ordered batches.
 *
 * Matches ``loopx/chat/runtime.py:_TurnEventBuffer``:
 * - Serializes flushes per ``(sessionId, turnId)`` and preserves unsent rows on error.
 * - Checkpoints ``last_activity_at``, ``first_event_at``, ``delta_count``, ``status``,
 *   and ``upstream_turn_id`` on the configured cadence, forcing on ``turn.started`` and ``close()``.
 * - On ``ENOSPC`` during non-forced checkpoints, flushes the primary event journal
 *   and keeps ``metadataDirty`` set rather than abandoning a live turn.
 */
export class TurnEventBuffer {
  private readonly runtimeRoot: string;
  private readonly sessionId: string;
  private readonly turnId: string;
  private readonly eventFlushIntervalMs: number;
  private readonly metadataCheckpointIntervalMs: number;
  private readonly clock: () => number;

  private pending: PendingBufferedEvent[] = [];
  private flushChain: Promise<void> = Promise.resolve();
  private timer: ReturnType<typeof setInterval> | null = null;
  private closed = false;
  private closePromise: Promise<void> | null = null;
  private metadataDirty = false;
  private lastCheckpointAtMs: number;
  private progress: JsonObject;

  private constructor(options: TurnEventBufferOptions, initialTurn: JsonObject | null) {
    this.runtimeRoot = options.runtimeRoot;
    this.sessionId = options.sessionId;
    this.turnId = options.turnId;
    this.eventFlushIntervalMs =
      options.eventFlushIntervalMs ?? DEFAULT_EVENT_FLUSH_INTERVAL_MS;
    this.metadataCheckpointIntervalMs =
      options.metadataCheckpointIntervalMs ?? DEFAULT_METADATA_CHECKPOINT_INTERVAL_MS;
    this.clock = options.clock ?? (() => Date.now());
    this.lastCheckpointAtMs = this.clock();
    this.progress = {
      last_activity_at:
        typeof initialTurn?.last_activity_at === "string"
          ? initialTurn.last_activity_at
          : utcNowIso(),
      first_event_at:
        typeof initialTurn?.first_event_at === "string"
          ? initialTurn.first_event_at
          : null,
      delta_count:
        typeof initialTurn?.delta_count === "number" &&
        Number.isInteger(initialTurn.delta_count)
          ? initialTurn.delta_count
          : 0,
    };
    this.timer = setInterval(() => {
      void this.flush().catch(() => {});
    }, this.eventFlushIntervalMs);
    this.timer.unref?.();
  }

  static async create(options: TurnEventBufferOptions): Promise<TurnEventBuffer> {
    const loaded = await loadTurn({
      runtime_root: options.runtimeRoot,
      session_id: options.sessionId,
      turn_id: options.turnId,
    }).catch(() => ({ turn: null }));
    const turn = isRecord(loaded.turn) ? loaded.turn : null;
    return new TurnEventBuffer(options, turn);
  }

  async emit(kind: string, payload: JsonObject): Promise<void> {
    if (this.closed) return;
    const nowIso = utcNowIso();
    this.progress.last_activity_at = nowIso;
    if (!this.progress.first_event_at) {
      this.progress.first_event_at = nowIso;
    }
    if (kind === "answer.delta" || kind === "assistant.delta") {
      this.progress.delta_count = Number(this.progress.delta_count ?? 0) + 1;
    }
    if (kind === "turn.started") {
      this.progress.status = "running";
      this.progress.upstream_turn_id = payload.upstream_turn_id ?? null;
    }
    this.metadataDirty = true;
    const event: JsonObject = {
      schema_version: CHAT_EVENT_SCHEMA_VERSION,
      kind,
      created_at: nowIso,
      payload,
    };
    this.pending.push({ event, appendId: randomUUID().replaceAll("-", "") });
    await this.checkpoint(kind === "turn.started" || kind === "native_goal.status");
  }

  flush(): Promise<number> {
    let flushedCount = 0;
    const next = this.flushChain.then(async () => {
      while (this.pending.length > 0) {
        const batch = this.pending.splice(0, this.pending.length);
        const wire = batch.map(({ event, appendId }) => ({
          ...event,
          _append_id: appendId,
        }));
        try {
          const res = await appendEventsBatch({
            runtime_root: this.runtimeRoot,
            session_id: this.sessionId,
            turn_id: this.turnId,
            events: wire,
          });
          const committed = Array.isArray(res.events) ? res.events : [];
          const byId = new Map<string, JsonObject>();
          for (const row of committed) {
            if (isRecord(row) && typeof row._append_id === "string") {
              byId.set(row._append_id, row);
            }
          }
          for (const item of batch) {
            const committedRow = byId.get(item.appendId);
            if (committedRow) {
              item.event.event_id = committedRow.event_id;
              item.event.sequence = committedRow.sequence;
            }
          }
          flushedCount +=
            typeof res.appended_count === "number" ? res.appended_count : batch.length;
        } catch (error) {
          this.pending = [...batch, ...this.pending];
          throw error;
        }
      }
    });
    this.flushChain = next.catch(() => {});
    return next.then(() => flushedCount);
  }

  async checkpoint(force = false): Promise<void> {
    if (!this.metadataDirty) return;
    const now = this.clock();
    if (!force && now - this.lastCheckpointAtMs < this.metadataCheckpointIntervalMs) {
      return;
    }
    const changes: JsonObject = { ...this.progress };
    if (!changes.first_event_at) {
      delete changes.first_event_at;
    }
    const expectedStatuses = Object.hasOwn(changes, "status")
      ? ["starting", "running"]
      : undefined;
    try {
      await updateTurn({
        runtime_root: this.runtimeRoot,
        session_id: this.sessionId,
        turn_id: this.turnId,
        ...(expectedStatuses ? { expected_statuses: expectedStatuses } : {}),
        changes,
      });
      await updateSession({
        runtime_root: this.runtimeRoot,
        session_id: this.sessionId,
        changes: { last_activity_at: String(changes.last_activity_at) },
      });
    } catch (error) {
      if (force || nodeErrCode(error) !== "ENOSPC") {
        throw error;
      }
      await this.flush();
      this.lastCheckpointAtMs = now;
      return;
    }
    this.metadataDirty = false;
    this.lastCheckpointAtMs = now;
  }

  close(): Promise<void> {
    if (this.closePromise !== null) return this.closePromise;
    this.closed = true;
    if (this.timer !== null) {
      clearInterval(this.timer);
      this.timer = null;
    }
    this.closePromise = (async () => {
      await this.flush();
      await this.checkpoint(true);
    })();
    return this.closePromise;
  }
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
    return telemetry as JsonObject;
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
    const bound = this.boundSessions.get(sessionId);
    if (bound) {
      this.boundSessions.delete(sessionId);
      await this.hub.closeSession(bound.sessionKey).catch(() => {});
    }
    const result = await closeSessionIfIdle({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      expected_mode: "managed_runtime",
      mode_error: "chat session mode mismatch",
      active_error: "chat session already has an active turn",
      queue_error: "chat session has pending queued turns",
    });
    return result.closed === true;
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
    const accepted = await acceptManagedTurn({
      runtime_root: this.runtimeRoot,
      session_id: sessionId,
      client_turn_id: options.clientTurnId,
      message: options.message,
      origin: options.origin ?? "web",
      display_message: options.displayMessage ?? options.message,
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
      throw new TsChatOarRuntimeError(
        "Previous cancellation remains unconfirmed; steering blocked.",
        "oar_abort_unconfirmed",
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
      throw new TsChatOarRuntimeError(
        `${bound.displayName} steering was not delivered: ${errorMessageOf(error)}`,
        code === "oar_turn_mismatch" ? "steer_turn_mismatch" : "steer_rejected",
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
      );
    }
    if (
      (landed !== "steered" && landed !== "queued") ||
      confirmedUpstreamTurnId !== bound.activeUpstreamTurnId
    ) {
      throw new TsChatOarRuntimeError(
        `${bound.displayName} steering did not land on the expected active turn.`,
        "steer_turn_mismatch",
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
      throw new TsChatOarRuntimeError(UNCONFIRMED_INTERRUPT_MESSAGE, errCode);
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

  async recoverExitedTurn(sessionId: string, turnId: string): Promise<void> {
    const lockPath = executionLockPath(this.paths, sessionId, turnId);
    const { state: observedState, record: observed } =
      await inspectExecutionLockLiveness(lockPath);
    if (
      (observedState !== "dead" &&
        observedState !== "live" &&
        observedState !== "released") ||
      !lockHolderMatchesLocalMachine(observed) ||
      typeof observed.pid !== "number" ||
      !Number.isInteger(observed.pid) ||
      observed.pid <= 0 ||
      observed.lock_id !== computeLockId(lockPath) ||
      observed.agent_id !== "loopx-chat" ||
      observed.operation !== "execute_chat_turn" ||
      observed.policy !== "single_flight"
    ) {
      const session = await this.loadSessionRecord(sessionId);
      const turn = await this.loadTurnRecord(sessionId, turnId);
      if (
        session &&
        turn &&
        turn.status === "failed" &&
        turn.error_code === QUEUED_TURN_ATTACHMENTS_INVALID_CODE
      ) {
        await completeRecoveredTerminalization({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          turn_id: turnId,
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
      const { state: currentState, record: current } =
        await inspectExecutionLockLiveness(lockPath);
      if (
        (currentState !== "dead" && currentState !== "released" && currentState !== "live") ||
        !lockHolderMatchesLocalMachine(current) ||
        !jsonDeepEqualWithNumbers(current, undefined, observed, undefined)
      ) {
        return;
      }
      const session = await this.loadSessionRecord(sessionId);
      const turn = await this.loadTurnRecord(sessionId, turnId);
      if (!session || !turn) return;
      if (turn.status === "interrupting" && processIsAlive(current.pid)) {
        return;
      }
      const managed = session.session_mode === "managed_runtime";
      if (managed && turn.status === "completing" && !turn.completion_id) {
        await finalizeManagedTurnCompletion({
          runtime_root: this.runtimeRoot,
          session_id: sessionId,
          turn_id: turnId,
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
          turnId,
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
          turn_id: turnId,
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
        const { state, record } = await inspectExecutionLockLiveness(lockPath);
        if (state !== "dead" || !lockHolderMatchesLocalMachine(record)) continue;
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
    timeoutMs = 10_000,
  ): Promise<JsonObject> {
    const turnKey = keyOf(sessionId, turnId);
    const inflight = this.inflightTurns.get(turnKey);
    if (inflight) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      await Promise.race([
        inflight,
        new Promise<void>((_resolve, reject) => {
          timer = setTimeout(
            () => reject(new Error("chat turn wait timed out")),
            timeoutMs,
          );
          timer.unref?.();
        }),
      ]).finally(() => {
        if (timer !== undefined) clearTimeout(timer);
      });
    }
    const turn = await this.loadTurnRecord(sessionId, turnId);
    if (!turn) throwChatKeyError("chat turn was not found");
    return turn;
  }

  async close(): Promise<void> {
    this.closed = true;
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
