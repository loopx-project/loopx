/**
 * Unified persistent LoopX Goal Loop Worker backed by `OarSessionHub`.
 *
 * Drives any OAR runtime (`opencode` v1/v2, `pi`, `pi-durable`, `codex`,
 * `claude`, `dsh`, `kimi`, `qwen`, `devin`, `antigravity`, `codebuddy`,
 * `qoder`, `factory`, `cursor`, `grok`, `bottega`, or test-only `scripted`)
 * through one quota-gated, backoff-aware, lease-fenced persistent loop instead
 * of duplicating host-specific state machines per CLI.
 */
import { execFile as execFileCallback, type ExecFileException } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { promises as fs, realpathSync } from "node:fs";
import { createConnection, type Socket } from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

import type { RawEvent } from "@botiverse/oar";
import { turnEndAfter } from "@botiverse/oar/observe";

import type { JsonObject } from "../effect_program.ts";
import { atomicWriteJson, withFileMutationLock } from "../effect_runtime_io.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import {
  assertSafeRegularTargetSync,
  readRegularTextFileSync,
  UnsafeRegularFileError,
} from "./oar_regular_file_io.ts";
import {
  normalizeOarInputId,
  OarSessionHub,
  type OpenOarSessionParams,
} from "./session_hub.ts";
import { OarSessionSqliteStore } from "./session_sqlite_store.ts";
import { resolveOarRuntimeId } from "./runtime_loader.ts";
import type { LoopxPermissionMode } from "./session_policy.ts";

const execFile = promisify(execFileCallback);
const QUOTA_PROBE_TIMEOUT_MS = 30_000;
const MAX_QUOTA_RESPONSE_BYTES = 4 * 1024 * 1024;
const QUOTA_BRIDGE_HOST_ENV = "LOOPX_OAR_QUOTA_BRIDGE_HOST";
const QUOTA_BRIDGE_PORT_ENV = "LOOPX_OAR_QUOTA_BRIDGE_PORT";
const QUOTA_BRIDGE_TOKEN_ENV = "LOOPX_OAR_QUOTA_BRIDGE_TOKEN";
const ALLOWED_LOOPBACK_HOSTS = new Set(["127.0.0.1", "::1", "localhost"]);

export const OAR_GOAL_WORKER_STATE_SCHEMA = "loopx_oar_goal_worker_v0";
export const TERMINAL_STATE_SCHEMA_VERSION = "goal_terminal_state_v0";
export const SOURCE_COMPLETENESS_SCHEMA_VERSION = "goal_terminal_source_completeness_v0";
export const DEFAULT_RETRY_MINUTES = 3;
export const MAX_RETRY_MINUTES = 30;
export const DEFAULT_TURN_TIMEOUT_MS: number | null = null;
export const DEFAULT_MAX_TURNS = 10_000;
export const DEFAULT_MAX_DURATION_MS: number | null = null;
export const LEASE_STALE_MS = 5 * 60 * 1000;
export const DEFAULT_LEASE_HEARTBEAT_MS = 60 * 1000;
export const DEFAULT_MAX_DISPATCH_REJECTIONS = 3;

export class GoalWorkerLeaseLostError extends Error {
  constructor(message = "goal worker lease ownership lost") {
    super(message);
    this.name = "GoalWorkerLeaseLostError";
  }
}

interface LocalSchedulerHint {
  readonly recheck_after_seconds?: number;
  readonly unchanged_poll_limit?: number;
  readonly recommended_interval_minutes?: number;
  readonly example_progression_minutes?: readonly number[];
}

export interface GoalQuotaDecision {
  readonly ok?: boolean;
  readonly should_run?: boolean;
  readonly effective_action?: string;
  readonly reason?: string;
  readonly scheduler_hint?: {
    readonly action?: string;
    readonly reset_policy?: { readonly reset_token?: string };
    readonly unchanged_poll?: {
      readonly final_quota_replan_check_enabled?: boolean;
      readonly final_quota_replan_check_action?: string | null;
      readonly local_scheduler?: string | Record<string, unknown>;
      readonly limits?: { readonly local_scheduler?: number };
      readonly after_limits?: { readonly local_scheduler?: string };
    };
    readonly cold_path_detail?: {
      readonly frontier_recheck?: { readonly frontier_recheck_after_seconds?: number };
      readonly local_scheduler?: LocalSchedulerHint;
    };
  };
  readonly goal_frontier_projection?: {
    readonly terminal_state?: {
      readonly schema_version?: string;
      readonly kind?: string;
      readonly derived?: boolean;
      readonly source?: string;
    };
    readonly source_completeness?: {
      readonly schema_version?: string;
      readonly user_todos?: string;
      readonly agent_todos?: string;
      readonly goal_acceptance?: string | null;
    };
  };
}

export interface GoalWorkerInFlightDispatch {
  readonly inputId: string;
  readonly isInitialTask: boolean;
  readonly sessionId: string;
  readonly sessionKey?: string;
  readonly dispatchedAt: number;
}

export interface GoalWorkerState {
  schemaVersion: string;
  goalId: string;
  runtimeId: string;
  directory: string;
  agentId: string | null;
  registryPath: string | null;
  availableCapabilities: string[];
  nativeSessionId: string | null;
  startedAt: number;
  turns: number;
  initialTaskDelivered: boolean;
  pendingTaskBody: string | null;
  inFlightDispatch?: GoalWorkerInFlightDispatch | null;
  dispatchRejectionCount?: number;
  schedulerToken: string;
  unchangedPolls: number;
  probeRetryCount: number;
  paused: boolean;
  pausedReason: string | null;
  updatedAt: number;
}

export interface GoalWorkerLock {
  readonly goalId?: string;
  readonly pid: number;
  readonly ownerId?: string;
  readonly acquiredAt: number;
  readonly heartbeatAt: number;
}

export interface GoalWaitPlan {
  readonly stop: boolean;
  readonly finalCheck?: true;
  readonly minutes?: number;
  readonly schedulerToken?: string;
  readonly unchangedPolls?: number;
}

export interface GoalWorkerStateStore {
  read(goalId: string): Promise<GoalWorkerState | null>;
  write(goalId: string, state: GoalWorkerState): Promise<void>;
  acquireLease(goalId: string, ownerId?: string): Promise<{ acquired: boolean; existing?: GoalWorkerLock }>;
  refreshLease(goalId: string, ownerId?: string): Promise<void>;
  releaseLease(goalId: string, ownerId?: string): Promise<void>;
}

export type GoalQuotaProbe = (
  state: GoalWorkerState,
  options: { readonly directory: string; readonly signal?: AbortSignal },
) => Promise<GoalQuotaDecision>;

export interface GoalQuotaBridgeConfig {
  readonly host?: string;
  readonly port: number;
  readonly token: string;
}

export interface GoalQuotaProbeHandle extends GoalQuotaProbe {
  close?(): void;
}

export interface RunOarGoalWorkerOptions {
  readonly goalId: string;
  readonly directory: string;
  readonly runtimeId?: string;
  readonly agentId?: string | null;
  readonly registryPath?: string | null;
  readonly availableCapabilities?: readonly string[];
  readonly sessionId?: string | null;
  readonly taskBody?: string | null;
  readonly model?: string | null;
  readonly effort?: string | null;
  readonly provider?: string | null;
  readonly permissionMode?: LoopxPermissionMode;
  readonly maxTurns?: number;
  readonly maxDurationMs?: number | null;
  readonly turnTimeoutMs?: number | null;
  readonly leaseHeartbeatIntervalMs?: number;
  readonly maxDispatchRejections?: number;
  readonly maxCycles?: number;
  readonly forceResume?: boolean;
  readonly discardUncertainDispatch?: boolean;
  readonly stateDir?: string;
  readonly sessionsDbPath?: string;
  readonly hub?: OarSessionHub;
  readonly stateStore?: GoalWorkerStateStore;
  readonly quotaProbe?: GoalQuotaProbe;
  readonly quotaBridge?: GoalQuotaBridgeConfig | null;
  readonly signal?: AbortSignal;
  readonly sleepImpl?: (ms: number) => Promise<void>;
  readonly now?: () => number;
  readonly onNotice?: (notice: { readonly kind: string; readonly message: string }) => void;
  readonly scriptedTurns?: OpenOarSessionParams["scriptedTurns"];
}

export interface RunOarGoalWorkerResult {
  readonly kind:
    | "completed"
    | "paused"
    | "lease_held"
    | "budget_exhausted"
    | "cycle_limit"
    | "error";
  readonly runtimeId: string;
  readonly goalId: string;
  readonly sessionId: string | null;
  readonly turns: number;
  readonly reason: string | null;
  readonly lastText: string | null;
}

export function continuationPrompt(directory?: string): string {
  const anchor = directory
    ? `\nWorking directory: ${directory}\nStay inside this project; do not touch other goals or repositories, and never run loopx install/update/rollback/slash-commands operations or modify the host loopx installation.`
    : "";
  return [
    "LoopX quota granted the next automatic turn.",
    "Continue the goal work and report progress.",
    "Do not self-declare completion; LoopX validates closure.",
    anchor,
  ]
    .filter(Boolean)
    .join(" ");
}

export function sanitizedStateName(value: string): string {
  const raw = String(value || "");
  if (!raw.trim()) throw new Error("goal id is required");
  const prefix = raw.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 120);
  const digest = createHash("sha256").update(raw, "utf8").digest("hex").slice(0, 16);
  return `${prefix}__${digest}`;
}

export function defaultGoalWorkerStateRoot(): string {
  if (process.env.LOOPX_OAR_GOAL_WORKER_STATE_DIR) {
    return path.resolve(process.env.LOOPX_OAR_GOAL_WORKER_STATE_DIR);
  }
  const xdgState = process.env.XDG_STATE_HOME || path.join(os.homedir(), ".local", "state");
  return path.join(xdgState, "loopx", "oar-goal-worker");
}

export function defaultGoalWorkerSessionsDbPath(stateDir?: string): string {
  const root = stateDir ? path.resolve(stateDir) : defaultGoalWorkerStateRoot();
  return path.join(root, "oar-sessions", "sessions.sqlite");
}

export function pidIsAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException)?.code === "EPERM";
  }
}

export function leaseIsLive(
  lock: GoalWorkerLock | null | undefined,
  options: { readonly staleMs?: number; readonly now?: () => number } = {},
): boolean {
  if (!lock || !Number.isInteger(lock.pid)) return false;
  const staleMs = options.staleMs ?? LEASE_STALE_MS;
  const now = options.now ?? (() => Date.now());
  const heartbeat = Number(lock.heartbeatAt || lock.acquiredAt || 0);
  if (!Number.isFinite(heartbeat) || now() - heartbeat > staleMs) return false;
  return pidIsAlive(lock.pid);
}

export function isGoalTerminalNoFollowup(decision: GoalQuotaDecision | null | undefined): boolean {
  const frontier = decision?.goal_frontier_projection;
  const terminal = frontier?.terminal_state;
  const completeness = frontier?.source_completeness;
  return Boolean(
    decision?.ok !== false &&
      decision?.should_run === false &&
      decision?.effective_action === EffectiveAction.TERMINAL_NO_FOLLOWUP &&
      terminal?.schema_version === TERMINAL_STATE_SCHEMA_VERSION &&
      terminal?.kind === "no_followup" &&
      terminal?.derived === true &&
      terminal?.source === "validated_goal_closure" &&
      completeness?.schema_version === SOURCE_COMPLETENESS_SCHEMA_VERSION &&
      completeness?.user_todos === "valid" &&
      completeness?.agent_todos === "valid" &&
      (completeness.goal_acceptance === undefined || completeness.goal_acceptance === "accepted"),
  );
}

export function shouldGoalRunNow(decision: GoalQuotaDecision | null | undefined): boolean {
  return (
    decision?.ok !== false &&
    decision?.should_run === true &&
    decision?.scheduler_hint?.action === "run_now"
  );
}

export function computeGoalWaitPlan(
  decision: GoalQuotaDecision | null | undefined,
  state: Pick<GoalWorkerState, "schedulerToken" | "unchangedPolls">,
): GoalWaitPlan {
  const hint = decision?.scheduler_hint ?? {};
  const unchanged = hint.unchanged_poll ?? {};
  const legacyLocal =
    typeof unchanged.local_scheduler === "object" && unchanged.local_scheduler !== null
      ? (unchanged.local_scheduler as LocalSchedulerHint)
      : null;
  const local = hint.cold_path_detail?.local_scheduler ?? legacyLocal;
  if (
    !local ||
    unchanged.local_scheduler === "stop" ||
    unchanged.local_scheduler === "stop_until_context_repaired"
  ) {
    return { stop: true };
  }
  const token = hint.reset_policy?.reset_token ?? "";
  const sameIdentity = Boolean(token) && token === state.schedulerToken;
  const unchangedPolls = sameIdentity ? Number(state.unchangedPolls || 0) : 0;
  if (Number.isInteger(unchanged.limits?.local_scheduler)) {
    const limit = Number(unchanged.limits?.local_scheduler);
    const afterLimit = String(unchanged.after_limits?.local_scheduler ?? "");
    if (unchangedPolls + 1 >= limit && afterLimit === "stop_tick_loop") {
      if (limit > 0 && decision?.ok !== false && decision?.should_run === false &&
          unchanged.final_quota_replan_check_enabled === true &&
          unchanged.final_quota_replan_check_action === "rerun_quota_should_run_once") {
        return { stop: true, finalCheck: true };
      }
      return { stop: true };
    }
  } else if (Number.isInteger(local.unchanged_poll_limit)) {
    if (unchangedPolls >= Number(local.unchanged_poll_limit)) {
      return { stop: true };
    }
  }
  const progression = Array.isArray(local.example_progression_minutes)
    ? local.example_progression_minutes.filter((value) => Number(value) > 0)
    : [];
  const fallback = Number(local.recommended_interval_minutes ?? DEFAULT_RETRY_MINUTES);
  const interval = progression.length
    ? Number(progression[Math.min(unchangedPolls, progression.length - 1)])
    : fallback;
  // Cap coarse backoff at the earliest recheck, retaining the local one-minute floor.
  let minutes = Number.isFinite(interval) && interval > 0 ? interval : DEFAULT_RETRY_MINUTES;
  for (const seconds of [local.recheck_after_seconds, hint.cold_path_detail?.frontier_recheck?.frontier_recheck_after_seconds]) {
    if (typeof seconds === "number" && Number.isSafeInteger(seconds) && seconds > 0) {
      minutes = Math.min(minutes, Math.max(1, seconds / 60));
    }
  }
  return {
    stop: false,
    minutes,
    schedulerToken: token,
    unchangedPolls: unchangedPolls + 1,
  };
}

function retryMinutes(priorFailures: number): number {
  return Math.min(DEFAULT_RETRY_MINUTES * 2 ** Math.min(priorFailures, 4), MAX_RETRY_MINUTES);
}

export function computeGoalRetryPlan(
  state: Pick<GoalWorkerState, "probeRetryCount">,
): { readonly minutes: number; readonly probeRetryCount: number } {
  const count = Number(state.probeRetryCount || 0);
  return { minutes: retryMinutes(count), probeRetryCount: count + 1 };
}

export function buildGoalQuotaArgs(
  state: Pick<GoalWorkerState, "goalId" | "agentId" | "registryPath" | "availableCapabilities">,
): string[] {
  const args: string[] = [];
  if (state.registryPath) args.push("--registry", state.registryPath);
  args.push(
    "--format",
    "json",
    "quota",
    "should-run",
    "--goal-id",
    state.goalId,
    "--runtime-profile",
    "generic_cli",
    "--include-detail",
    "scheduler",
    "--record-host-poll",
  );
  if (state.agentId) args.push("--agent-id", state.agentId);
  for (const capability of state.availableCapabilities) {
    args.push("--available-capability", capability);
  }
  return args;
}

const MAX_GOAL_WORKER_STATE_BYTES = 4 * 1024 * 1024;
const MAX_GOAL_WORKER_LOCK_BYTES = 256 * 1024;

export function createGoalWorkerStateStore(options: {
  readonly root?: string;
  readonly now?: () => number;
  readonly staleMs?: number;
} = {}): GoalWorkerStateStore {
  const root = options.root ?? defaultGoalWorkerStateRoot();
  const now = options.now ?? (() => Date.now());
  const staleMs = options.staleMs ?? LEASE_STALE_MS;
  const statePath = (goalId: string) => path.join(root, `${sanitizedStateName(goalId)}.json`);
  const lockPath = (goalId: string) => path.join(root, `${sanitizedStateName(goalId)}.lock.json`);

  return {
    async read(goalId: string): Promise<GoalWorkerState | null> {
      try {
        const raw = readRegularTextFileSync(statePath(goalId), {
          maxBytes: MAX_GOAL_WORKER_STATE_BYTES,
          requireSingleLink: true,
        });
        const parsed = JSON.parse(raw) as GoalWorkerState;
        if (!parsed || typeof parsed !== "object") return null;
        if (parsed.goalId !== goalId) {
          throw new Error(
            `goal worker state identity mismatch: expected '${goalId}', found '${String(parsed.goalId ?? "")}'`,
          );
        }
        return parsed;
      } catch (error) {
        if ((error as NodeJS.ErrnoException)?.code === "ENOENT") return null;
        throw error;
      }
    },
    async write(goalId: string, state: GoalWorkerState): Promise<void> {
      if (state.goalId !== goalId) {
        throw new Error(
          `goal worker state write mismatch: key '${goalId}' does not match state.goalId '${state.goalId}'`,
        );
      }
      const target = statePath(goalId);
      assertSafeRegularTargetSync(target, { allowMissing: true, requireSingleLink: true });
      await atomicWriteJson(target, { ...state, updatedAt: now() } as unknown as JsonObject);
    },
    async acquireLease(
      goalId: string,
      ownerId?: string,
    ): Promise<{ acquired: boolean; existing?: GoalWorkerLock }> {
      const target = lockPath(goalId);
      return withFileMutationLock(target, async () => {
        try {
          const raw = readRegularTextFileSync(target, {
            maxBytes: MAX_GOAL_WORKER_LOCK_BYTES,
            requireSingleLink: true,
          });
          const existing = JSON.parse(raw) as GoalWorkerLock;
          if (existing.goalId !== undefined && existing.goalId !== goalId) {
            throw new Error(
              `goal worker lease identity mismatch: expected '${goalId}', found '${existing.goalId}'`,
            );
          }
          const ownedByOther =
            existing.ownerId !== undefined && ownerId !== undefined
              ? existing.ownerId !== ownerId
              : existing.pid !== process.pid;
          if (ownedByOther && leaseIsLive(existing, { staleMs, now })) {
            return { acquired: false, existing };
          }
        } catch (error) {
          if (
            error instanceof UnsafeRegularFileError ||
            (error instanceof Error && error.message.startsWith("goal worker lease identity mismatch"))
          ) {
            throw error;
          }
          if ((error as NodeJS.ErrnoException)?.code !== "ENOENT") {
            // Malformed or unreadable lock is treated as stale and reclaimed.
          }
        }
        assertSafeRegularTargetSync(target, { allowMissing: true, requireSingleLink: true });
        const ts = now();
        await atomicWriteJson(target, {
          goalId,
          pid: process.pid,
          ...(ownerId !== undefined ? { ownerId } : {}),
          acquiredAt: ts,
          heartbeatAt: ts,
        } as unknown as JsonObject);
        return { acquired: true };
      });
    },
    async refreshLease(goalId: string, ownerId?: string): Promise<void> {
      const target = lockPath(goalId);
      await withFileMutationLock(target, async () => {
        let existing: GoalWorkerLock;
        try {
          const raw = readRegularTextFileSync(target, {
            maxBytes: MAX_GOAL_WORKER_LOCK_BYTES,
            requireSingleLink: true,
          });
          existing = JSON.parse(raw) as GoalWorkerLock;
        } catch (error) {
          throw new GoalWorkerLeaseLostError(
            `goal worker lease lock is missing or unreadable: ${error instanceof Error ? error.message : String(error)}`,
          );
        }
        if (existing.goalId !== undefined && existing.goalId !== goalId) {
          throw new GoalWorkerLeaseLostError(
            `goal worker lease identity mismatch: expected '${goalId}', found '${existing.goalId}'`,
          );
        }
        const ownedByOther =
          existing.ownerId !== undefined && ownerId !== undefined
            ? existing.ownerId !== ownerId
            : existing.pid !== process.pid;
        if (ownedByOther) {
          throw new GoalWorkerLeaseLostError(
            `goal worker lease taken over by pid ${String(existing.pid)}`,
          );
        }
        assertSafeRegularTargetSync(target, { allowMissing: false, requireSingleLink: true });
        const ts = now();
        await atomicWriteJson(target, {
          goalId,
          pid: process.pid,
          ...(ownerId !== undefined
            ? { ownerId }
            : existing.ownerId !== undefined
              ? { ownerId: existing.ownerId }
              : {}),
          acquiredAt: existing.acquiredAt || ts,
          heartbeatAt: ts,
        } as unknown as JsonObject);
      });
    },
    async releaseLease(goalId: string, ownerId?: string): Promise<void> {
      const target = lockPath(goalId);
      await withFileMutationLock(target, async () => {
        try {
          if (!assertSafeRegularTargetSync(target, { allowMissing: true, requireSingleLink: true })) {
            return;
          }
          if (ownerId !== undefined) {
            const raw = readRegularTextFileSync(target, {
              maxBytes: MAX_GOAL_WORKER_LOCK_BYTES,
              requireSingleLink: true,
            });
            const existing = JSON.parse(raw) as GoalWorkerLock;
            const ownedByOther =
              existing.ownerId !== undefined
                ? existing.ownerId !== ownerId
                : existing.pid !== process.pid;
            if (ownedByOther) {
              return;
            }
          }
          await fs.unlink(target);
        } catch (error) {
          if ((error as NodeJS.ErrnoException)?.code !== "ENOENT") throw error;
        }
      });
    },
  };
}

export function consumeGoalQuotaBridgeFromEnv(
  env: NodeJS.ProcessEnv = process.env,
): GoalQuotaBridgeConfig | null {
  const rawHost = env[QUOTA_BRIDGE_HOST_ENV];
  const rawPort = env[QUOTA_BRIDGE_PORT_ENV];
  const rawToken = env[QUOTA_BRIDGE_TOKEN_ENV];
  delete env[QUOTA_BRIDGE_HOST_ENV];
  delete env[QUOTA_BRIDGE_PORT_ENV];
  delete env[QUOTA_BRIDGE_TOKEN_ENV];
  if (rawHost === undefined && rawPort === undefined && rawToken === undefined) {
    return null;
  }
  const host = (rawHost ?? "127.0.0.1").trim();
  if (!ALLOWED_LOOPBACK_HOSTS.has(host)) {
    throw new Error("LOOPX_OAR_QUOTA_BRIDGE_HOST must be a loopback address");
  }
  const port = Number(rawPort);
  if (!rawPort || !/^[0-9]+$/.test(rawPort.trim()) || !Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error("LOOPX_OAR_QUOTA_BRIDGE_PORT must be a valid TCP port");
  }
  const token = (rawToken ?? "").trim();
  if (!token) {
    throw new Error("LOOPX_OAR_QUOTA_BRIDGE_TOKEN must be non-empty");
  }
  return { host, port, token };
}

export function createLoopbackQuotaProbe(
  bridge: GoalQuotaBridgeConfig,
  options: { readonly timeoutMs?: number } = {},
): GoalQuotaProbeHandle {
  const host = (bridge.host ?? "127.0.0.1").trim();
  if (!ALLOWED_LOOPBACK_HOSTS.has(host)) {
    throw new Error("Goal quota bridge host must be a loopback address");
  }
  const timeoutMs = options.timeoutMs ?? QUOTA_PROBE_TIMEOUT_MS;
  let persistentSocket: Socket | null = null;
  let socketBuffer = "";
  let socketBufferBytes = 0;

  const resetSocket = (): void => {
    const current = persistentSocket;
    persistentSocket = null;
    socketBuffer = "";
    socketBufferBytes = 0;
    if (current && !current.destroyed) {
      current.destroy();
    }
  };

  const openSocket = (signal?: AbortSignal): Promise<Socket> => {
    if (persistentSocket && !persistentSocket.destroyed && !persistentSocket.readableEnded && persistentSocket.writable) {
      return Promise.resolve(persistentSocket);
    }
    resetSocket();
    return new Promise<Socket>((resolve, reject) => {
      signal?.throwIfAborted();
      let settled = false;
      const conn = createConnection({ host, port: bridge.port });
      const onAbort = (): void => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        conn.destroy();
        reject(signal?.reason ?? new Error("Goal quota probe aborted"));
      };
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        signal?.removeEventListener("abort", onAbort);
        conn.destroy();
        reject(new Error("Timed out connecting to parent goal quota bridge"));
      }, timeoutMs);
      timer.unref();
      signal?.addEventListener("abort", onAbort, { once: true });
      conn.once("connect", () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        conn.setNoDelay(true);
        conn.setEncoding("utf8");
        persistentSocket = conn;
        socketBuffer = "";
        socketBufferBytes = 0;
        conn.once("close", () => {
          if (persistentSocket === conn) {
            persistentSocket = null;
            socketBuffer = "";
            socketBufferBytes = 0;
          }
        });
        resolve(conn);
      });
      conn.once("error", (error) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        conn.destroy();
        reject(error);
      });
    });
  };

  const probe: GoalQuotaProbeHandle = async (state, { directory, signal }) => {
    signal?.throwIfAborted();
    const conn = await openSocket(signal);
    signal?.throwIfAborted();
    // A host poll records a receipt. Once sent, its outcome may be unknown
    // even when the connection drops; only the worker owns the next poll.
    const requestId = randomUUID();
    const wire = `${JSON.stringify({
      request_id: requestId,
      token: bridge.token,
      goal_id: state.goalId,
      directory: state.directory || directory,
      agent_id: state.agentId,
      registry_path: state.registryPath,
      available_capabilities: state.availableCapabilities,
      keep_alive: true,
    })}\n`;

    return new Promise<GoalQuotaDecision>((resolve, reject) => {
      let settled = false;
      const cleanup = (): void => {
        clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        conn.off("data", onData);
        conn.off("error", onError);
        conn.off("end", onEnd);
        conn.off("close", onClose);
      };
      const finishError = (error: unknown, dropSocket = true): void => {
        if (settled) return;
        settled = true;
        cleanup();
        if (dropSocket) resetSocket();
        reject(error);
      };
      const finishSuccess = (decision: GoalQuotaDecision): void => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(decision);
      };
      const onAbort = (): void => finishError(signal?.reason ?? new Error("Goal quota probe aborted"), true);
      const onError = (error: Error): void => finishError(error, true);
      const onEnd = (): void => finishError(new Error("Parent goal quota bridge closed connection"), true);
      const onClose = (): void => finishError(new Error("Parent goal quota bridge socket closed"), true);
      const onData = (chunk: string): void => {
        socketBuffer += chunk;
        socketBufferBytes += Buffer.byteLength(chunk, "utf8");
        if (socketBufferBytes > MAX_QUOTA_RESPONSE_BYTES) {
          finishError(new Error("Parent goal quota bridge response exceeded byte limit"), true);
          return;
        }
        const nl = socketBuffer.indexOf("\n");
        if (nl < 0) return;
        const line = socketBuffer.slice(0, nl);
        socketBuffer = socketBuffer.slice(nl + 1);
        socketBufferBytes = Math.max(0, socketBufferBytes - Buffer.byteLength(line, "utf8") - 1);
        let frame: unknown;
        try {
          frame = JSON.parse(line);
        } catch (error) {
          finishError(error, true);
          return;
        }
        if (!frame || typeof frame !== "object" || Array.isArray(frame)) {
          finishError(new Error("Parent goal quota bridge returned non-object frame"), true);
          return;
        }
        const record = frame as Record<string, unknown>;
        if (record.request_id !== requestId) {
          finishError(new Error("Parent goal quota bridge request_id mismatch"), true);
          return;
        }
        if (record.ok !== true) {
          const err = record.error && typeof record.error === "object"
            ? (record.error as Record<string, unknown>)
            : {};
          finishError(new Error(String(err.message ?? "Parent goal quota bridge request failed")), false);
          return;
        }
        const decision = record.decision;
        if (!decision || typeof decision !== "object" || Array.isArray(decision)) {
          finishError(new Error("Parent goal quota bridge returned non-object decision"), false);
          return;
        }
        finishSuccess(decision as GoalQuotaDecision);
      };

      const timer = setTimeout(() => {
        finishError(new Error("Parent goal quota bridge timed out"), true);
      }, timeoutMs);
      timer.unref();
      signal?.addEventListener("abort", onAbort, { once: true });
      conn.on("data", onData);
      conn.once("error", onError);
      conn.once("end", onEnd);
      conn.once("close", onClose);
      try {
        conn.write(wire);
      } catch (error) {
        finishError(error, true);
      }
    });
  };

  probe.close = resetSocket;
  return probe;
}

export function createGoalQuotaProbe(options: {
  readonly bin?: string;
  readonly bridge?: GoalQuotaBridgeConfig | null;
  readonly timeoutMs?: number;
} = {}): GoalQuotaProbeHandle {
  if (options.bridge) {
    return createLoopbackQuotaProbe(options.bridge, { timeoutMs: options.timeoutMs });
  }
  const explicitBin = options.bin?.trim() || undefined;
  const envBin = process.env.LOOPX_BIN?.trim() || undefined;
  if (options.bridge !== null && explicitBin === undefined && envBin === undefined) {
    const envBridge = consumeGoalQuotaBridgeFromEnv();
    if (envBridge) {
      return createLoopbackQuotaProbe(envBridge, { timeoutMs: options.timeoutMs });
    }
  }
  const bin = explicitBin ?? envBin ?? "loopx";
  return async (state, { directory, signal }) => {
    signal?.throwIfAborted();
    const execution = execFile(bin, buildGoalQuotaArgs(state), {
      cwd: state.directory || directory,
      timeout: options.timeoutMs ?? QUOTA_PROBE_TIMEOUT_MS,
      killSignal: "SIGKILL",
      maxBuffer: MAX_QUOTA_RESPONSE_BYTES,
    });
    // execFile forwards AbortSignal to spawn without its configured killSignal.
    const stopProbe = () => { execution.child.kill("SIGKILL"); };
    signal?.addEventListener("abort", stopProbe, { once: true });
    let stdout: string;
    let failure: ExecFileException | undefined;
    try {
      stdout = (await execution).stdout;
    } catch (error) {
      signal?.throwIfAborted();
      // Only a normal CLI exit with status 1 can carry a structured failure.
      // A killed or truncated probe may already have written plausible JSON.
      const err = error as ExecFileException & { stdout?: unknown };
      if (err.code !== 1 || err.killed || err.signal || typeof err.stdout !== "string" || !err.stdout.trim()) {
        throw error;
      }
      failure = err;
      stdout = err.stdout;
    } finally {
      signal?.removeEventListener("abort", stopProbe);
    }
    signal?.throwIfAborted();
    const decision = JSON.parse(stdout) as GoalQuotaDecision;
    if (!decision || typeof decision !== "object" || Array.isArray(decision)) {
      throw new Error("loopx quota should-run returned a non-object payload");
    }
    if (failure && decision.ok !== false) throw failure;
    return decision;
  };
}

type InFlightReconciliation = "completed" | "handled" | "not_executed" | "uncertain";

function reconcileInFlightDispatchFromStream(
  hub: OarSessionHub,
  sessionKey: string,
  inFlight: GoalWorkerInFlightDispatch,
): InFlightReconciliation {
  const records: RawEvent[] = [];
  let afterSeq = -1;
  let persistenceDegraded = false;
  try {
    while (true) {
      // Reconciliation runs in this process and can inspect native events larger than an RPC frame.
      const page = hub.readRecords({ sessionKey, afterSeq, limit: 2_000 }, Infinity);
      if (page.native_session_id !== inFlight.sessionId) return "uncertain";
      const persistence = (page as { readonly persistence?: { readonly degraded?: boolean | null } }).persistence;
      if (persistence?.degraded === true) persistenceDegraded = true;
      records.push(...page.records);
      const lastRead = page.records.at(-1)?.seq;
      if (lastRead === undefined || lastRead >= page.last_seq) break;
      if (lastRead <= afterSeq) return "uncertain";
      afterSeq = lastRead;
    }
  } catch {
    return "uncertain";
  }
  if (persistenceDegraded) return "uncertain";
  const normalizedInputId = normalizeOarInputId(inFlight.inputId) ?? inFlight.inputId;
  const root = records.filter((record) => record.sessionId === inFlight.sessionId && record.agentPath.length === 0);
  const request = root.find(
    (record) =>
      record.kind === "request" &&
      record.direction === "toRuntime" &&
      record.body.kind === "prompt" &&
      (record.body.inputId === inFlight.inputId || record.body.inputId === normalizedInputId),
  );
  if (request?.kind !== "request") return "uncertain";
  if (root.some((record) => record.kind === "response" && record.requestId === request.id
    && record.body.kind === "rejected")) return "not_executed";

  // Use the same input, queue and turn-end correlation as the live prompt.
  const matchedInputId = request.body.kind === "prompt" ? request.body.inputId : inFlight.inputId;
  const outcome = turnEndAfter(root, request.seq, inFlight.sessionId, matchedInputId);
  if (outcome?.kind === "handled") return "handled";
  return outcome?.kind === "completed" ? "completed" : "uncertain";
}

function reconcileInFlightDispatchFromRecords(
  hub: OarSessionHub,
  openSessionKey: string | null,
  inFlight: GoalWorkerInFlightDispatch,
): InFlightReconciliation {
  const streamKeys: string[] = [];
  if (typeof inFlight.sessionKey === "string" && inFlight.sessionKey.trim()) {
    streamKeys.push(inFlight.sessionKey.trim());
  }
  if (openSessionKey && !streamKeys.includes(openSessionKey)) {
    streamKeys.push(openSessionKey);
  }
  for (const key of streamKeys) {
    const reconciled = reconcileInFlightDispatchFromStream(hub, key, inFlight);
    if (reconciled !== "uncertain") return reconciled;
  }
  return "uncertain";
}

function goalWorkerRuntime(id: string) {
  const runtime = id === "scripted" ? id : resolveOarRuntimeId(id);
  if (!runtime) throw new Error(`Unsupported OAR runtime '${id}' for goal worker`);
  return runtime;
}

export async function runOarGoalWorker(
  options: RunOarGoalWorkerOptions,
): Promise<RunOarGoalWorkerResult> {
  const now = options.now ?? (() => Date.now());
  let resolvedRuntime = goalWorkerRuntime(options.runtimeId ?? "codex");
  const store =
    options.stateStore ??
    createGoalWorkerStateStore({ root: options.stateDir, now });
  const ownedQuotaProbe = options.quotaProbe
    ? null
    : createGoalQuotaProbe({ bridge: options.quotaBridge });
  const quotaProbe = options.quotaProbe ?? ownedQuotaProbe!;
  const maxTurns = options.maxTurns ?? DEFAULT_MAX_TURNS;
  const maxDurationMs = options.maxDurationMs ?? DEFAULT_MAX_DURATION_MS;
  const turnTimeoutMs = options.turnTimeoutMs ?? DEFAULT_TURN_TIMEOUT_MS;
  const leaseHeartbeatMs = Math.max(
    10,
    options.leaseHeartbeatIntervalMs ?? DEFAULT_LEASE_HEARTBEAT_MS,
  );
  const maxDispatchRejections = Math.max(
    1,
    options.maxDispatchRejections ?? DEFAULT_MAX_DISPATCH_REJECTIONS,
  );
  const ownsHub = !options.hub;
  const ownedSessionStore = ownsHub
    ? new OarSessionSqliteStore(
        options.sessionsDbPath ?? defaultGoalWorkerSessionsDbPath(options.stateDir),
      )
    : null;
  const hub = options.hub ?? new OarSessionHub({ sessionStore: ownedSessionStore });
  const ownerId = `${process.pid}:${randomUUID()}`;

  const lease = await store.acquireLease(options.goalId, ownerId);
  if (!lease.acquired) {
    const saved = await store.read(options.goalId);
    return {
      kind: "lease_held",
      runtimeId: saved?.runtimeId ?? resolvedRuntime,
      goalId: options.goalId,
      sessionId: null,
      turns: 0,
      reason: `active worker lease held by pid ${lease.existing?.pid ?? "unknown"}`,
      lastText: null,
    };
  }

  let openSessionKey: string | null = null;
  let lastText: string | null = null;
  let leaseLost = false;
  let terminatedBySignal = false;
  let activeProbe: AbortController | undefined;
  let leaseLostReason: string | null = null;
  let resolveLeaseLost!: () => void;
  const leaseLostPromise = new Promise<void>((resolve) => {
    resolveLeaseLost = resolve;
  });
  let resolveTerminated!: () => void;
  const terminatedPromise = new Promise<void>((resolve) => {
    resolveTerminated = resolve;
  });
  const onExternalAbort = (): void => {
    if (terminatedBySignal) return;
    terminatedBySignal = true;
    resolveTerminated();
    activeProbe?.abort(options.signal?.reason ?? new Error("Goal worker terminated"));
    if (openSessionKey !== null && typeof hub.abortTurn === "function") {
      void hub.abortTurn(openSessionKey).catch(() => {});
    }
  };
  if (options.signal) {
    if (options.signal.aborted) {
      onExternalAbort();
    } else {
      options.signal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }
  let activeRefreshPromise: Promise<boolean> | null = null;
  let heartbeatTimer: ReturnType<typeof setInterval> | null = null;

  const markLeaseLost = (error: unknown): void => {
    if (leaseLost) return;
    leaseLost = true;
    leaseLostReason = error instanceof Error ? error.message : String(error);
    if (heartbeatTimer !== null) {
      clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
    resolveLeaseLost();
    activeProbe?.abort();
    if (openSessionKey !== null && typeof hub.abortTurn === "function") {
      void hub.abortTurn(openSessionKey).catch(() => {});
    }
  };

  const refreshLeaseChecked = (): Promise<boolean> => {
    if (leaseLost) return Promise.resolve(false);
    if (activeRefreshPromise !== null) return activeRefreshPromise;
    activeRefreshPromise = (async () => {
      try {
        await store.refreshLease(options.goalId, ownerId);
        return !leaseLost;
      } catch (error) {
        markLeaseLost(error);
        return false;
      } finally {
        activeRefreshPromise = null;
      }
    })();
    return activeRefreshPromise;
  };

  heartbeatTimer = setInterval(() => {
    if (leaseLost || activeRefreshPromise !== null) return;
    void refreshLeaseChecked();
  }, leaseHeartbeatMs);
  heartbeatTimer.unref?.();

  const leaseLostResult = (state: GoalWorkerState): RunOarGoalWorkerResult => {
    options.onNotice?.({
      kind: "lease_lost",
      message: `LoopX stopped this goal worker because lease ownership was lost (${leaseLostReason ?? "lease_lost"}).`,
    });
    return {
      kind: "lease_held",
      runtimeId: resolvedRuntime,
      goalId: state.goalId,
      sessionId: state.nativeSessionId,
      turns: state.turns,
      reason: "worker_lease_lost",
      lastText,
    };
  };

  const terminatedResult = (state: GoalWorkerState): RunOarGoalWorkerResult => ({
    kind: "paused",
    runtimeId: resolvedRuntime,
    goalId: state.goalId,
    sessionId: state.nativeSessionId,
    turns: state.turns,
    reason: "worker_terminated",
    lastText,
  });

  try {
    const existing = await store.read(options.goalId);
    // A native session ID belongs to the runtime that issued it, including
    // checkpoints written before Codex became the default for new workers.
    if (existing?.nativeSessionId || existing?.inFlightDispatch) {
      const boundRuntime = goalWorkerRuntime(existing.runtimeId);
      if (options.runtimeId && resolvedRuntime !== boundRuntime) {
        throw new Error(`The saved Goal session belongs to '${boundRuntime}'; resume it with that runtime.`);
      }
      resolvedRuntime = boundRuntime;
    } else if (options.sessionId && !options.runtimeId) {
      throw new Error("--runtime is required to attach a native --session-id without a saved runtime binding");
    }
    const canUnpause =
      Boolean(options.forceResume) ||
      (Boolean(options.discardUncertainDispatch) &&
        existing?.pausedReason === "inflight_dispatch_reconciliation_required");
    let allowDiscardExistingUncertain = Boolean(options.discardUncertainDispatch);
    const state: GoalWorkerState = existing
      ? {
          ...existing,
          runtimeId: resolvedRuntime,
          directory: path.resolve(options.directory || existing.directory),
          agentId: options.agentId ?? existing.agentId,
          registryPath: options.registryPath ?? existing.registryPath,
          availableCapabilities:
            options.availableCapabilities && options.availableCapabilities.length > 0
              ? [...options.availableCapabilities]
              : existing.availableCapabilities,
          nativeSessionId: options.sessionId ?? existing.nativeSessionId,
          pendingTaskBody: existing.initialTaskDelivered
            ? null
            : (existing.pendingTaskBody ?? options.taskBody ?? null),
          // Retain the original inputId and archive stream identity across --force-resume
          // so recovery always verifies durable session records before any re-dispatch.
          inFlightDispatch: existing.inFlightDispatch ?? null,
          dispatchRejectionCount: existing.dispatchRejectionCount ?? 0,
          paused: canUnpause ? false : existing.paused,
          pausedReason: canUnpause ? null : existing.pausedReason,
        }
      : {
          schemaVersion: OAR_GOAL_WORKER_STATE_SCHEMA,
          goalId: options.goalId,
          runtimeId: resolvedRuntime,
          directory: path.resolve(options.directory),
          agentId: options.agentId ?? null,
          registryPath: options.registryPath ?? null,
          availableCapabilities: [...(options.availableCapabilities ?? [])],
          nativeSessionId: options.sessionId ?? null,
          startedAt: now(),
          turns: 0,
          initialTaskDelivered: false,
          pendingTaskBody: options.taskBody ?? null,
          inFlightDispatch: null,
          dispatchRejectionCount: 0,
          schedulerToken: "",
          unchangedPolls: 0,
          probeRetryCount: 0,
          paused: false,
          pausedReason: null,
          updatedAt: now(),
        };

    if (state.paused) {
      return {
        kind: "paused",
        runtimeId: resolvedRuntime,
        goalId: state.goalId,
        sessionId: state.nativeSessionId,
        turns: state.turns,
        reason: state.pausedReason ?? "paused_state",
        lastText: null,
      };
    }

    if (terminatedBySignal) {
      return terminatedResult(state);
    }
    if (!(await refreshLeaseChecked())) {
      return leaseLostResult(state);
    }
    if (terminatedBySignal) {
      return terminatedResult(state);
    }
    await store.write(state.goalId, state);

    const sleepWithLeaseWatch = async (requestedMs: number): Promise<boolean> => {
      if (leaseLost || terminatedBySignal) return false;
      const delayMs =
        maxDurationMs !== null && maxDurationMs > 0
          ? Math.min(requestedMs, maxDurationMs - (now() - state.startedAt))
          : requestedMs;
      if (delayMs <= 0) return true;
      let timer: ReturnType<typeof setTimeout> | undefined;
      const wait = options.sleepImpl ? options.sleepImpl(delayMs) : new Promise<void>((resolve) => {
        timer = setTimeout(resolve, delayMs);
      });
      try {
        await Promise.race([wait, leaseLostPromise, terminatedPromise]);
        return !leaseLost && !terminatedBySignal;
      } finally {
        clearTimeout(timer);
      }
    };

    const pauseAtDurationLimit = async (): Promise<RunOarGoalWorkerResult> => {
      state.paused = true;
      state.pausedReason = "duration_budget_exhausted";
      await store.write(state.goalId, state);
      options.onNotice?.({
        kind: "budget_exhausted",
        message: "LoopX stopped this goal after the duration budget was exhausted.",
      });
      return {
        kind: "budget_exhausted",
        runtimeId: resolvedRuntime,
        goalId: state.goalId,
        sessionId: state.nativeSessionId,
        turns: state.turns,
        reason: state.pausedReason,
        lastText,
      };
    };

    const durationExceeded = new Error("Goal duration budget exhausted");
    const probeWithDeadline = async (remainingMs: number | null): Promise<GoalQuotaDecision> => {
      if (leaseLost || terminatedBySignal) {
        throw options.signal?.reason ?? new Error("Goal worker terminated");
      }
      const controller = new AbortController();
      activeProbe = controller;
      const timeoutMs =
        remainingMs !== null ? Math.min(QUOTA_PROBE_TIMEOUT_MS, remainingMs) : QUOTA_PROBE_TIMEOUT_MS;
      const timer = setTimeout(
        () =>
          controller.abort(
            remainingMs !== null && remainingMs <= QUOTA_PROBE_TIMEOUT_MS ? durationExceeded : undefined,
          ),
        Math.ceil(timeoutMs),
      );
      const aborted = new Promise<never>((_, reject) => {
        controller.signal.onabort = () => reject(controller.signal.reason);
      });
      try {
        return await Promise.race([aborted, quotaProbe(state, { directory: state.directory, signal: controller.signal })]);
      } catch (error) {
        controller.signal.throwIfAborted();
        throw error;
      } finally {
        clearTimeout(timer);
        activeProbe = undefined;
      }
    };

    const pauseAfterNativeHandling = async (): Promise<RunOarGoalWorkerResult> => {
      // A native handler took ownership. Replaying this input may repeat its side effects.
      if (state.inFlightDispatch?.isInitialTask) {
        state.initialTaskDelivered = true;
        state.pendingTaskBody = null;
      }
      state.inFlightDispatch = null;
      state.paused = true;
      state.pausedReason = "prompt_handled_without_turn";
      await store.write(state.goalId, state);
      return {
        kind: "paused", runtimeId: resolvedRuntime, goalId: state.goalId,
        sessionId: state.nativeSessionId, turns: state.turns, reason: state.pausedReason, lastText,
      };
    };

    const reconcileSaved = async (dispatch: GoalWorkerInFlightDispatch): Promise<InFlightReconciliation> => {
      const receipt = reconcileInFlightDispatchFromRecords(hub, openSessionKey, dispatch);
      if (receipt !== "completed" && receipt !== "not_executed") return receipt;

      if (receipt === "completed") {
        state.turns += 1;
        if (dispatch.isInitialTask) {
          state.initialTaskDelivered = true;
          state.pendingTaskBody = null;
        }
        state.dispatchRejectionCount = 0;
        state.unchangedPolls = 0;
        state.schedulerToken = "";
      }
      state.inFlightDispatch = null;
      allowDiscardExistingUncertain = false;
      await store.write(state.goalId, state);
      if (receipt === "completed") {
        options.onNotice?.({
          kind: "dispatch_reconciled",
          message: "Reconciled previously in-flight goal turn from durable native session records.",
        });
      }
      return receipt;
    };

    const pauseUncertain = async (): Promise<RunOarGoalWorkerResult> => {
      state.paused = true;
      state.pausedReason = "inflight_dispatch_reconciliation_required";
      await store.write(state.goalId, state);
      options.onNotice?.({
        kind: "paused",
        message: "Goal paused with an unresolved dispatch. Inspect the durable native session records before resuming.",
      });
      return {
        kind: "paused", runtimeId: resolvedRuntime, goalId: state.goalId,
        sessionId: state.nativeSessionId, turns: state.turns, reason: state.pausedReason, lastText,
      };
    };

    let cycles = 0;
    while (true) {
      if (leaseLost) {
        return leaseLostResult(state);
      }
      if (terminatedBySignal) {
        return terminatedResult(state);
      }
      if (options.maxCycles !== undefined && cycles >= options.maxCycles) {
        return {
          kind: "cycle_limit",
          runtimeId: resolvedRuntime,
          goalId: state.goalId,
          sessionId: state.nativeSessionId,
          turns: state.turns,
          reason: "cycle_limit_reached",
          lastText,
        };
      }
      cycles += 1;
      if (!(await refreshLeaseChecked())) {
        return leaseLostResult(state);
      }
      if (terminatedBySignal) {
        return terminatedResult(state);
      }

      // The old stream can settle work even if quota has closed the Goal or the
      // provider is offline. Older checkpoints can still reconcile after native resume.
      let recoveredTurn = false;
      const pending = state.inFlightDispatch;
      if (cycles === 1 && pending?.sessionKey) {
        const receipt = await reconcileSaved(pending);
        if (receipt === "handled") return await pauseAfterNativeHandling();
        recoveredTurn = receipt === "completed";
      }

      if (state.turns >= maxTurns) {
        state.paused = true;
        state.pausedReason = "turn_budget_exhausted";
        await store.write(state.goalId, state);
        options.onNotice?.({
          kind: "budget_exhausted",
          message: "LoopX stopped this goal after the turn budget was exhausted.",
        });
        return {
          kind: "budget_exhausted",
          runtimeId: resolvedRuntime,
          goalId: state.goalId,
          sessionId: state.nativeSessionId,
          turns: state.turns,
          reason: state.pausedReason,
          lastText,
        };
      }

      if (leaseLost) return leaseLostResult(state);
      if (terminatedBySignal) return terminatedResult(state);
      const hasDurationLimit = maxDurationMs !== null && maxDurationMs > 0;
      const remainingProbeMs = hasDurationLimit ? maxDurationMs - (now() - state.startedAt) : null;
      if (remainingProbeMs !== null && remainingProbeMs <= 0) return await pauseAtDurationLimit();

      let decision: GoalQuotaDecision;
      let wait: GoalWaitPlan | undefined;
      try {
        decision = await probeWithDeadline(remainingProbeMs);
        if (!isGoalTerminalNoFollowup(decision) && !shouldGoalRunNow(decision)) {
          wait = computeGoalWaitPlan(decision, state);
        }
        // At the unchanged-poll limit Core can request one last observation.
        // Process its result normally, without recursively extending the check.
        if (wait?.finalCheck) {
          const remaining = hasDurationLimit ? maxDurationMs - (now() - state.startedAt) : null;
          if (remaining !== null && remaining <= 0) return await pauseAtDurationLimit();
          decision = await probeWithDeadline(remaining);
          wait = undefined;
        }
      } catch (error) {
        if (leaseLost) return leaseLostResult(state);
        if (terminatedBySignal) return terminatedResult(state);
        if (error === durationExceeded || (hasDurationLimit && now() - state.startedAt >= maxDurationMs)) {
          return await pauseAtDurationLimit();
        }
        const retry = computeGoalRetryPlan(state);
        state.probeRetryCount = retry.probeRetryCount;
        await store.write(state.goalId, state);
        if (!(await sleepWithLeaseWatch(retry.minutes * 60_000))) {
          return leaseLost ? leaseLostResult(state) : terminatedResult(state);
        }
        continue;
      }

      if (leaseLost) return leaseLostResult(state);
      if (terminatedBySignal) return terminatedResult(state);
      if (hasDurationLimit && now() - state.startedAt >= maxDurationMs) return await pauseAtDurationLimit();
      state.probeRetryCount = 0;

      if (shouldGoalRunNow(decision)) {
        // Recovery already accounted for this cycle's turn. Re-poll for any new work.
        if (recoveredTurn) continue;
        if (openSessionKey === null) {
          const opened = await hub.openSession({
            runtimeId: resolvedRuntime,
            cwd: state.directory,
            permissionMode: options.permissionMode ?? "workspace_write",
            ...(options.provider ? { provider: options.provider } : {}),
            ...(options.model ? { model: options.model } : {}),
            ...(options.effort ? { effort: options.effort } : {}),
            ...(state.nativeSessionId ? { resume: state.nativeSessionId } : {}),
            ...(options.scriptedTurns ? { scriptedTurns: options.scriptedTurns } : {}),
          });
          openSessionKey = String(opened.session_key);
          const openedNativeId = String(opened.native_session_id ?? state.nativeSessionId ?? "").trim();
          state.nativeSessionId = openedNativeId || null;
          if (leaseLost) return leaseLostResult(state);
          if (terminatedBySignal) return terminatedResult(state);
          // Persist native session identity BEFORE any prompt dispatch so crash or
          // transport loss resumes the original thread rather than opening a second one.
          await store.write(state.goalId, state);
        }

        if (state.inFlightDispatch) {
          const reconciled = await reconcileSaved(state.inFlightDispatch);
          if (reconciled === "handled") return await pauseAfterNativeHandling();
          if (reconciled === "completed") continue;
          if (reconciled === "uncertain") {
            if (!allowDiscardExistingUncertain) return await pauseUncertain();
            const discardedInputId = state.inFlightDispatch.inputId;
            state.inFlightDispatch = null;
            allowDiscardExistingUncertain = false;
            await store.write(state.goalId, state);
            options.onNotice?.({
              kind: "uncertain_dispatch_discarded",
              message: `Explicitly discarded uncertain in-flight dispatch '${discardedInputId}' after durable records could not confirm its outcome.`,
            });
          }
        }

        const remainingDurationMs =
          maxDurationMs !== null && maxDurationMs > 0 ? maxDurationMs - (now() - state.startedAt) : null;
        if (remainingDurationMs !== null && remainingDurationMs <= 0) return await pauseAtDurationLimit();
        const hasTurnTimeout = turnTimeoutMs !== null && turnTimeoutMs > 0;
        const effectiveTurnTimeoutMs =
          hasTurnTimeout && remainingDurationMs !== null
            ? Math.max(1, Math.min(turnTimeoutMs, remainingDurationMs))
            : hasTurnTimeout
              ? Math.max(1, turnTimeoutMs)
              : remainingDurationMs !== null
                ? Math.max(1, remainingDurationMs)
                : undefined;

        const isInitialTask = !state.initialTaskDelivered && Boolean(state.pendingTaskBody);
        const promptText = isInitialTask
          ? state.pendingTaskBody!
          : continuationPrompt(state.directory);
        const inputId = randomUUID();

        if (!(await refreshLeaseChecked())) {
          return leaseLostResult(state);
        }
        if (terminatedBySignal) {
          return terminatedResult(state);
        }
        state.inFlightDispatch = {
          inputId,
          isInitialTask,
          sessionId: state.nativeSessionId ?? openSessionKey,
          sessionKey: openSessionKey,
          dispatchedAt: now(),
        };
        await store.write(state.goalId, state);
        if (leaseLost) return leaseLostResult(state);
        if (terminatedBySignal) {
          state.inFlightDispatch = null;
          await store.write(state.goalId, state).catch(() => {});
          return terminatedResult(state);
        }

        const promptPromise = hub.sendPrompt({
          sessionKey: openSessionKey,
          input: promptText,
          inputId,
          ...(effectiveTurnTimeoutMs !== undefined ? { timeoutMs: effectiveTurnTimeoutMs } : {}),
        });
        const settled = await Promise.race([
          promptPromise.then((runResult) => ({ kind: "settled" as const, runResult })),
          leaseLostPromise.then(() => ({ kind: "lease_lost" as const })),
        ]);
        if (settled.kind === "lease_lost" || leaseLost) {
          void promptPromise.catch(() => {});
          return leaseLostResult(state);
        }
        const runResult = settled.runResult;
        const resultKind = String(runResult.kind ?? "ended");
        const rawOutcome =
          runResult.outcome && typeof runResult.outcome === "object"
            ? (runResult.outcome as Record<string, unknown>)
            : null;
        const outcomeKind = String(rawOutcome?.kind ?? "");

        const rejected = resultKind === "rejected";
        // Native completion wins over an outer interrupt. A rejected prompt was never accepted.
        let completed = !rejected && outcomeKind === "completed";
        if (!completed && resultKind === "handled") return await pauseAfterNativeHandling();
        if (!rejected && !completed && outcomeKind !== "failed") {
          const receipt = state.inFlightDispatch
            ? reconcileInFlightDispatchFromRecords(hub, openSessionKey, state.inFlightDispatch)
            : "uncertain";
          if (receipt === "handled") return await pauseAfterNativeHandling();
          if (receipt !== "completed" && receipt !== "not_executed") return await pauseUncertain();
          completed = receipt === "completed";
          if (!completed && terminatedBySignal) {
            state.inFlightDispatch = null;
            await store.write(state.goalId, state).catch(() => {});
            return terminatedResult(state);
          }
        }

        state.inFlightDispatch = null;
        if (completed) {
          lastText = typeof runResult.text === "string" ? runResult.text : lastText;
          state.turns += 1;
          state.initialTaskDelivered = true;
          state.pendingTaskBody = null;
          state.dispatchRejectionCount = 0;
          state.unchangedPolls = 0;
          state.schedulerToken = "";
          await store.write(state.goalId, state);
          continue;
        }

        // A successful quota probe says nothing about dispatch progress. Only a
        // completed turn resets this streak, including after a worker restart.
        const priorFailures = state.dispatchRejectionCount ?? 0;
        state.dispatchRejectionCount = priorFailures + 1;
        const code = rejected ? String(runResult.code ?? "rejected") : String(rawOutcome?.failure ?? resultKind);
        options.onNotice?.(rejected ? {
          kind: "dispatch_rejected",
          message: `OAR host rejected goal turn (${code}): ${runResult.reason ?? "prompt rejected"}`,
        } : {
          kind: "turn_failed",
          message: `Goal turn did not complete (${code}): ${rawOutcome?.reason ?? code}`,
        });
        if (
          code === "runtime_exited" ||
          (rejected && ["session_released", "session_not_found", "disposed", "exited"].includes(code))
        ) {
          await hub.closeSession(openSessionKey).catch(() => {});
          openSessionKey = null;
        }
        if ((rejected && code === "unsupported") || state.dispatchRejectionCount >= maxDispatchRejections) {
          state.paused = true;
          state.pausedReason = `${rejected ? "prompt_rejected" : "turn_failed"}:${code}`;
          await store.write(state.goalId, state);
          return {
            kind: "error", runtimeId: resolvedRuntime, goalId: state.goalId,
            sessionId: state.nativeSessionId, turns: state.turns, reason: state.pausedReason, lastText,
          };
        }
        await store.write(state.goalId, state);
        if (!(await sleepWithLeaseWatch(retryMinutes(priorFailures) * 60_000))) {
          return leaseLost ? leaseLostResult(state) : terminatedResult(state);
        }
        continue;
      }

      const terminal = isGoalTerminalNoFollowup(decision);
      wait ??= computeGoalWaitPlan(decision, state);
      if (terminal || wait.stop) {
        // Quota cannot attest to native execution. A receipt may have arrived
        // during backoff or the final probe. Never reopen or replay on stop.
        if (state.inFlightDispatch) {
          const receipt = await reconcileSaved(state.inFlightDispatch);
          if (leaseLost) return leaseLostResult(state);
          if (terminatedBySignal) return terminatedResult(state);
          if (receipt === "uncertain") return await pauseUncertain();
          if (receipt === "handled") return await pauseAfterNativeHandling();
          if (hasDurationLimit && now() - state.startedAt >= maxDurationMs) return await pauseAtDurationLimit();
        }
        const kind = terminal ? "completed" : "paused";
        state.paused = true;
        state.pausedReason = decision.effective_action === EffectiveAction.TERMINAL_NO_FOLLOWUP
          ? (terminal ? "validated_terminal_no_followup" : "quota_stop")
          : String(decision.effective_action || decision.reason || "quota_stop");
        await store.write(state.goalId, state);
        options.onNotice?.({
          kind,
          message: terminal
            ? "LoopX validated goal completion with no follow-up work."
            : `LoopX stopped this goal (${state.pausedReason}).`,
        });
        return {
          kind, runtimeId: resolvedRuntime, goalId: state.goalId,
          sessionId: state.nativeSessionId, turns: state.turns, reason: state.pausedReason, lastText,
        };
      }

      state.schedulerToken = wait.schedulerToken ?? "";
      state.unchangedPolls = wait.unchangedPolls ?? state.unchangedPolls + 1;
      await store.write(state.goalId, state);
      if (!(await sleepWithLeaseWatch((wait.minutes ?? DEFAULT_RETRY_MINUTES) * 60_000))) {
        return leaseLost ? leaseLostResult(state) : terminatedResult(state);
      }
    }
  } finally {
    options.signal?.removeEventListener("abort", onExternalAbort);
    if (heartbeatTimer !== null) {
      clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
    if (openSessionKey !== null) {
      await hub.closeSession(openSessionKey).catch(() => {});
    }
    if (ownsHub) {
      await hub.disposeAll().catch(() => {});
      ownedSessionStore?.close();
    }
    ownedQuotaProbe?.close?.();
    if (!leaseLost) {
      await store.releaseLease(options.goalId, ownerId).catch(() => {});
    }
  }
}

export function parseOarGoalWorkerArgs(argv: readonly string[]): {
  readonly goalId?: string;
  readonly directory?: string;
  readonly runtimeId?: string;
  readonly agentId?: string;
  readonly registryPath?: string;
  readonly sessionId?: string;
  readonly taskBody?: string;
  readonly model?: string;
  readonly effort?: string;
  readonly provider?: string;
  readonly availableCapabilities: string[];
  readonly maxTurns?: number;
  readonly maxDurationMs?: number;
  readonly forceResume: boolean;
  readonly discardUncertainDispatch: boolean;
  readonly stateDir?: string;
  readonly sessionsDbPath?: string;
  readonly operation: string;
  readonly help: boolean;
} {
  const availableCapabilities: string[] = [];
  let goalId: string | undefined;
  let directory: string | undefined;
  let runtimeId: string | undefined;
  let agentId: string | undefined;
  let registryPath: string | undefined;
  let sessionId: string | undefined;
  let taskBody: string | undefined;
  let model: string | undefined;
  let effort: string | undefined;
  let provider: string | undefined;
  let maxTurns: number | undefined;
  let maxDurationMs: number | undefined;
  let forceResume = false;
  let discardUncertainDispatch = false;
  let stateDir: string | undefined;
  let sessionsDbPath: string | undefined;
  let operation = "opencode2_goal_worker";
  let help = false;

  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i]!;
    const next = (): string => {
      const value = argv[i + 1];
      if (value === undefined || value === "") {
        throw new Error(`${token} requires a value`);
      }
      i += 1;
      return value;
    };
    switch (token) {
      case "--goal-id":
        goalId = next();
        break;
      case "--directory":
        directory = next();
        break;
      case "--runtime":
        runtimeId = next();
        break;
      case "--agent-id":
        agentId = next();
        break;
      case "--registry":
        registryPath = next();
        break;
      case "--session-id":
        sessionId = next();
        break;
      case "--task-body":
        taskBody = next();
        break;
      case "--model":
        model = next();
        break;
      case "--reasoning-effort":
        effort = next();
        break;
      case "--provider":
        provider = next();
        break;
      case "--capability":
        availableCapabilities.push(next());
        break;
      case "--max-turns": {
        const parsed = Number(next());
        if (!Number.isInteger(parsed) || parsed < 1) {
          throw new Error("--max-turns must be a positive integer");
        }
        maxTurns = parsed;
        break;
      }
      case "--max-duration-minutes": {
        const parsed = Number(next());
        if (!Number.isFinite(parsed) || parsed < 1) {
          throw new Error("--max-duration-minutes must be a positive number");
        }
        maxDurationMs = Math.round(parsed * 60 * 1000);
        break;
      }
      case "--force-resume":
        forceResume = true;
        break;
      case "--discard-uncertain-dispatch":
        discardUncertainDispatch = true;
        break;
      case "--state-dir":
        stateDir = next();
        break;
      case "--sessions-db":
        sessionsDbPath = next();
        break;
      case "--operation":
        operation = next();
        break;
      case "--help":
        help = true;
        break;
      default:
        throw new Error(`unknown argument: ${token}`);
    }
  }

  return {
    goalId,
    directory,
    runtimeId,
    agentId,
    registryPath,
    sessionId,
    taskBody,
    model,
    effort,
    provider,
    availableCapabilities,
    maxTurns,
    maxDurationMs,
    forceResume,
    discardUncertainDispatch,
    stateDir,
    sessionsDbPath,
    operation,
    help,
  };
}

function isMainModule(): boolean {
  if (!process.argv[1]) return false;
  const argvPath = path.resolve(process.argv[1]);
  const modulePath = fileURLToPath(import.meta.url);
  try {
    return realpathSync(argvPath) === realpathSync(modulePath);
  } catch {
    return argvPath === modulePath;
  }
}

async function main(): Promise<void> {
  // Capture and immediately scrub parent quota bridge credentials from process.env
  // before any OAR runtime process can be spawned. Honor an explicit LOOPX_BIN override
  // over stale inherited bridge credentials so CLI overrides behave consistently.
  const quotaBridge = consumeGoalQuotaBridgeFromEnv();
  const effectiveQuotaBridge = process.env.LOOPX_BIN?.trim() ? null : quotaBridge;
  const args = parseOarGoalWorkerArgs(process.argv.slice(2));
  if (args.help || !args.goalId || !args.directory) {
    process.stdout.write(
      "usage: goal_worker.ts --goal-id <id> --directory <dir> [--runtime <id>] [--force-resume] [--discard-uncertain-dispatch] [--sessions-db <path>] (new OAR workers default to codex with workspace-write)\n",
    );
    return;
  }
  const termination = new AbortController();
  const handleSignal = (sig: NodeJS.Signals): void => {
    termination.abort(new Error(`Received ${sig}`));
  };
  process.on("SIGTERM", handleSignal);
  process.on("SIGINT", handleSignal);
  try {
    const result = await runOarGoalWorker({
      goalId: args.goalId,
      directory: args.directory,
      runtimeId: args.runtimeId,
      agentId: args.agentId,
      registryPath: args.registryPath,
      sessionId: args.sessionId,
      taskBody: args.taskBody,
      model: args.model,
      effort: args.effort,
      provider: args.provider,
      availableCapabilities: args.availableCapabilities,
      maxTurns: args.maxTurns,
      maxDurationMs: args.maxDurationMs,
      forceResume: args.forceResume,
      discardUncertainDispatch: args.discardUncertainDispatch,
      stateDir: args.stateDir,
      sessionsDbPath: args.sessionsDbPath,
      quotaBridge: effectiveQuotaBridge,
      signal: termination.signal,
    });
    process.stdout.write(
      `${JSON.stringify({ version: 1, operation: args.operation, ok: result.kind !== "error", result }, null, 2)}\n`,
    );
  } finally {
    process.off("SIGTERM", handleSignal);
    process.off("SIGINT", handleSignal);
  }
}

if (isMainModule()) {
  main().catch((error: unknown) => {
    const message = error instanceof Error ? error.message : String(error);
    process.stdout.write(
      `${JSON.stringify({ version: 1, operation: "opencode2_goal_worker", ok: false, error: message }, null, 2)}\n`,
    );
    process.exitCode = 1;
  });
}
