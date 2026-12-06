/**
 * Unified OAR session backend abstraction (`OarSessionBackend`) and the direct
 * Node-to-Node Core OAR Session Host backend (`CoreOarHostBackend`).
 *
 * Replaces the previous per-session Python subprocess bridge (`workbench_oar.py`)
 * with one shared multiplexed TCP connection directly to `session_host_server.ts`.
 */
import { randomUUID } from 'node:crypto';
import { isAbsolute } from 'node:path';
import type { Event } from '@botiverse/oar/browser';
import { oarImages, oarTurnResult, projectOarEvent } from './oar-events.js';
import { OarHostClient, OarHostError } from './oar-host-client.js';
import { oarSessionObservation } from './oar-status.js';
import type { AgentSession, OarSessionObservation, TurnHooks, TurnInput, TurnResult } from './types.js';

export interface CoreOarHostConfig {
  readonly root: string;
  readonly hostEntry: string;
  readonly env: NodeJS.ProcessEnv;
}

export interface CoreOarSessionTimeouts {
  readonly openMs?: number;
  readonly statusMs?: number;
  readonly cancelMs?: number;
  readonly closeMs?: number;
}

export interface OarOpenSessionRequest {
  readonly runtimeId: string;
  readonly cwd: string;
  readonly permissionMode: 'unrestricted_explicit';
  readonly resume?: string;
  readonly model?: string;
  readonly effort?: string;
  readonly env: Record<string, string | null>;
  readonly launchArgs?: readonly string[];
  readonly retainedBytes?: number;
  readonly executablePath?: string;
  readonly cursorSdkModule?: string;
  readonly scriptedTurns?: readonly Record<string, unknown>[];
}

export interface OarManagedSession extends AgentSession {
  readonly agentSessionId: string;
  readonly images: boolean;
  readonly isClosed?: boolean;
  onClosed?(listener: () => void): () => void;
}

export interface OarSessionBackend {
  readonly owner: 'core' | 'standalone';
  openSession(params: OarOpenSessionRequest): Promise<OarManagedSession>;
}

export function assertOarSessionOpen(session: OarManagedSession): void {
  if (session.isClosed) throw new OarHostError('transport_lost', 'OAR session closed while opening.');
}

const DEFAULT_OPEN_TIMEOUT_MS = 90_000;
const DEFAULT_STATUS_TIMEOUT_MS = 10_000;
const DEFAULT_CANCEL_TIMEOUT_MS = 8_000;
const DEFAULT_CLOSE_TIMEOUT_MS = 5_000;
const ENDED_SESSION_CODES = new Set([
  'oar_session_not_found',
  'session_not_found',
  'session_released',
  'oar_session_archived',
  'runtime_exited',
  'disposed',
  'exited',
  'oar_host_unavailable',
  'transport_lost',
]);

interface ResolvedTimeouts {
  readonly openMs: number;
  readonly statusMs: number;
  readonly cancelMs: number;
  readonly closeMs: number;
}

function resolveTimeouts(overrides?: CoreOarSessionTimeouts): ResolvedTimeouts {
  return {
    openMs: overrides?.openMs ?? DEFAULT_OPEN_TIMEOUT_MS,
    statusMs: overrides?.statusMs ?? DEFAULT_STATUS_TIMEOUT_MS,
    cancelMs: overrides?.cancelMs ?? DEFAULT_CANCEL_TIMEOUT_MS,
    closeMs: overrides?.closeMs ?? DEFAULT_CLOSE_TIMEOUT_MS,
  };
}

/** Supplied by the Core launcher on the execution machine. Partial or legacy deployments fail closed. */
export function coreOarHostConfig(env: NodeJS.ProcessEnv = process.env): CoreOarHostConfig | undefined {
  const root = env.LOOPX_WORKBENCH_OAR_CORE_ROOT ?? env.LOOCHAT_OAR_CORE_ROOT;
  const hostEntry = env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY ?? env.LOOCHAT_OAR_CORE_HOST_ENTRY;
  const snapshot = env.LOOPX_WORKBENCH_OAR_CORE_ENV ?? env.LOOCHAT_OAR_CORE_ENV;
  const legacyPython = env.LOOPX_WORKBENCH_OAR_CORE_PYTHON ?? env.LOOCHAT_OAR_CORE_PYTHON;
  const legacyEntry = env.LOOPX_WORKBENCH_OAR_CORE_ENTRY ?? env.LOOCHAT_OAR_CORE_ENTRY;
  if (
    root === undefined &&
    hostEntry === undefined &&
    snapshot === undefined &&
    legacyPython === undefined &&
    legacyEntry === undefined
  ) {
    return undefined;
  }
  if (!root || !hostEntry || !isAbsolute(root) || !isAbsolute(hostEntry)) {
    throw new Error('The managed OAR host requires absolute Core root and session host entry paths.');
  }
  const launchEnv: unknown = JSON.parse(snapshot ?? 'null');
  if (
    !launchEnv ||
    typeof launchEnv !== 'object' ||
    Array.isArray(launchEnv) ||
    Object.values(launchEnv).some(value => typeof value !== 'string')
  ) {
    throw new Error('The managed OAR host requires its Core launch environment.');
  }
  return { root, hostEntry, env: launchEnv as NodeJS.ProcessEnv };
}

export function configuredOarSessionOwner(env: NodeJS.ProcessEnv = process.env): 'core' | 'standalone' {
  return coreOarHostConfig(env) ? 'core' : 'standalone';
}

const sharedClients = new Map<string, OarHostClient>();

function configCacheKey(config: CoreOarHostConfig): string {
  const sortedEnv = Object.entries(config.env)
    .filter((entry): entry is [string, string] => typeof entry[1] === 'string')
    .sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0));
  return JSON.stringify([config.root, config.hostEntry, sortedEnv]);
}

export function sharedCoreOarHostClient(config: CoreOarHostConfig): OarHostClient {
  const key = configCacheKey(config);
  let client = sharedClients.get(key);
  if (!client) {
    client = new OarHostClient({
      sourceRoot: config.root,
      hostEntry: config.hostEntry,
      hostEnv: config.env,
    });
    sharedClients.set(key, client);
  }
  return client;
}

export function closeSharedCoreOarHostClients(): void {
  for (const client of sharedClients.values()) {
    client.closeTransport();
  }
  sharedClients.clear();
}

function isEndedSessionTelemetry(telemetry: Record<string, unknown>, sessionKey: string): boolean {
  if (telemetry.session_key !== sessionKey) return false;
  if (telemetry.exited === true) return true;
  const status = telemetry.status;
  if (typeof status === 'string') {
    return status === 'closed' || status === 'released' || status === 'exited';
  }
  if (status && typeof status === 'object' && !Array.isArray(status)) {
    const record = status as Record<string, unknown>;
    return (
      record.released === true ||
      record.kind === 'closed' ||
      record.kind === 'released' ||
      record.kind === 'exited'
    );
  }
  return false;
}

function projectHostTelemetryStatus(
  telemetry: Record<string, unknown>,
  sessionKey: string,
): OarSessionObservation | null {
  if (telemetry.session_key !== sessionKey) {
    throw new Error('OAR session telemetry did not match the bound session.');
  }
  if (isEndedSessionTelemetry(telemetry, sessionKey)) return null;
  const status = telemetry.status;
  if (!status || typeof status !== 'object' || Array.isArray(status)) {
    throw new Error('OAR session status unavailable.');
  }
  const statusRecord = status as Record<string, unknown>;
  const lastOutcome =
    statusRecord.lastTurnOutcome && typeof statusRecord.lastTurnOutcome === 'object'
      ? (statusRecord.lastTurnOutcome as Record<string, unknown>).kind
      : undefined;
  const contextUsage =
    telemetry.context_usage && typeof telemetry.context_usage === 'object'
      ? (telemetry.context_usage as Record<string, unknown>)
      : undefined;
  const persistence =
    telemetry.persistence && typeof telemetry.persistence === 'object'
      ? (telemetry.persistence as Record<string, unknown>)
      : undefined;
  return oarSessionObservation({
    kind: statusRecord.kind,
    phase: statusRecord.kind === 'running' ? statusRecord.phase : undefined,
    last_outcome: statusRecord.kind === 'idle' ? lastOutcome : undefined,
    context_percent: contextUsage?.percent,
    model: telemetry.model,
    effort: telemetry.effort,
    persistence_degraded: persistence?.degraded === true ? true : undefined,
    failed_record_count: persistence?.degraded === true ? persistence.failed_record_count : undefined,
  });
}

class PreDispatchCancelledError extends Error {
  constructor() {
    super('OAR turn cancelled before host dispatch.');
    this.name = 'PreDispatchCancelledError';
  }
}

interface ActiveTurnState {
  readonly turnId: string;
  readonly hooks: TurnHooks;
  readonly toolText: Map<string, string>;
  dispatched: boolean;
  cancelledBeforeDispatch: boolean;
}

export class CoreOarSession implements OarManagedSession {
  private activeTurn?: ActiveTurnState;
  private closing?: Promise<void>;
  private closed = false;
  private readonly closeListeners = new Set<() => void>();
  private unsubscribeDisconnect: () => void = () => {};

  constructor(
    private readonly client: OarHostClient,
    private readonly connectionToken: symbol,
    private readonly sessionKey: string,
    readonly agentSessionId: string,
    readonly images: boolean,
    private readonly timeouts: ResolvedTimeouts,
  ) {
    this.unsubscribeDisconnect = client.onConnectionLost(connectionToken, () => {
      this.markClosed();
    });
  }

  get isClosed(): boolean {
    return this.closed || this.client.activeConnectionToken !== this.connectionToken;
  }

  onClosed(listener: () => void): () => void {
    if (this.isClosed) {
      this.markClosed();
      try { listener(); } catch { /* listener failure must not break cleanup */ }
      return () => {};
    }
    this.closeListeners.add(listener);
    return () => { this.closeListeners.delete(listener); };
  }

  private markClosed(): void {
    if (this.closed) return;
    this.closed = true;
    this.unsubscribeDisconnect();
    const listeners = [...this.closeListeners];
    this.closeListeners.clear();
    for (const listener of listeners) {
      try { listener(); } catch { /* listener failure must not break cleanup */ }
    }
  }

  async prompt(input: TurnInput, hooks: TurnHooks): Promise<TurnResult> {
    if (this.isClosed || this.closing || this.activeTurn) {
      throw new Error('OAR session is closed, closing, or already has an active turn.');
    }
    const images = oarImages(input);
    const turnId = `oar-turn-${randomUUID().replaceAll('-', '').slice(0, 12)}`;
    const turn: ActiveTurnState = {
      turnId,
      hooks,
      toolText: new Map(),
      dispatched: false,
      cancelledBeforeDispatch: false,
    };
    this.activeTurn = turn;
    try {
      const { result } = await this.client.request(
        'oar.prompt_stream',
        {
          sessionKey: this.sessionKey,
          input: input.text,
          images,
          turn_id: turnId,
        },
        {
          existingHostOnly: true,
          expectedConnection: this.connectionToken,
          beforeSend: () => {
            if (turn.cancelledBeforeDispatch) {
              throw new PreDispatchCancelledError();
            }
            turn.dispatched = true;
          },
          onEvent: (value) => {
            if (!value || typeof value !== 'object' || !('kind' in value)) return;
            projectOarEvent(value as unknown as Event, turn.hooks, this.agentSessionId, turn.toolText);
          },
        },
      );
      if (result.native_session_id !== this.agentSessionId) {
        throw new Error('OAR prompt returned a different native session.');
      }
      return oarTurnResult(result as unknown as Parameters<typeof oarTurnResult>[0]);
    } catch (error) {
      if (error instanceof PreDispatchCancelledError) {
        return { stopReason: 'cancelled' };
      }
      throw error;
    } finally {
      if (this.activeTurn === turn) this.activeTurn = undefined;
    }
  }

  async oarStatus(): Promise<OarSessionObservation | null> {
    if (this.isClosed || this.closing) return null;
    try {
      const { result } = await this.client.request(
        'oar.session_telemetry',
        { session_key: this.sessionKey, status_only: true },
        {
          timeoutMs: this.timeouts.statusMs,
          existingHostOnly: true,
          expectedConnection: this.connectionToken,
        },
      );
      return projectHostTelemetryStatus(result, this.sessionKey);
    } catch (error) {
      if (error instanceof OarHostError && ENDED_SESSION_CODES.has(error.code)) {
        return null;
      }
      throw error;
    }
  }

  async cancel(): Promise<void> {
    const turn = this.activeTurn;
    if (!turn) return;
    if (!turn.dispatched) {
      turn.cancelledBeforeDispatch = true;
      return;
    }
    if (this.isClosed) return;
    const { result } = await this.client.request(
      'oar.abort',
      { session_key: this.sessionKey, expected_turn_id: turn.turnId },
      {
        timeoutMs: this.timeouts.cancelMs,
        existingHostOnly: true,
        expectedConnection: this.connectionToken,
      },
    );
    const outcome = result.outcome as { kind?: unknown; code?: unknown; reason?: unknown } | undefined;
    if (outcome?.kind === 'rejected' && outcome.code === 'no_active_turn') return;
    if (outcome?.kind !== 'accepted') {
      throw new Error(typeof outcome?.reason === 'string' ? outcome.reason : 'OAR could not confirm cancellation.');
    }
  }

  close(): Promise<void> {
    return (this.closing ??= (async () => {
      try {
        if (!this.isClosed) {
          await this.client.request(
            'oar.close_session',
            { session_key: this.sessionKey },
            {
              timeoutMs: this.timeouts.closeMs,
              existingHostOnly: true,
              expectedConnection: this.connectionToken,
            },
          );
        }
      } catch {
        // Host or socket may already be gone; never restart the host during close.
      } finally {
        this.markClosed();
      }
    })());
  }
}

export class CoreOarHostBackend implements OarSessionBackend {
  readonly owner = 'core' as const;
  private readonly timeouts: ResolvedTimeouts;

  constructor(
    private readonly client: OarHostClient,
    timeouts?: CoreOarSessionTimeouts,
  ) {
    this.timeouts = resolveTimeouts(timeouts);
  }

  async openSession(params: OarOpenSessionRequest): Promise<CoreOarSession> {
    const rawParams = params as unknown as Record<string, unknown>;
    if ('sessionKey' in rawParams || 'session_key' in rawParams) {
      throw new Error('Workbench cannot bind a foreign OAR session handle.');
    }
    const wireParams: Record<string, unknown> = {
      ...rawParams,
      workbenchEnvironment: true,
    };
    const { result, connectionToken } = await this.client.request('oar.open_session', wireParams, {
      timeoutMs: this.timeouts.openMs,
      onLateResult: (lateResult, lateToken) => {
        const leakedKey = typeof lateResult.session_key === 'string' ? lateResult.session_key : '';
        if (!leakedKey) return;
        void this.client
          .request(
            'oar.close_session',
            { session_key: leakedKey },
            {
              timeoutMs: this.timeouts.closeMs,
              existingHostOnly: true,
              expectedConnection: lateToken,
            },
          )
          .catch(() => {});
      },
    });
    const sessionKey = typeof result.session_key === 'string' ? result.session_key : '';
    const nativeSessionId = typeof result.native_session_id === 'string' ? result.native_session_id : '';
    const capabilities =
      result.capabilities && typeof result.capabilities === 'object'
        ? (result.capabilities as Record<string, unknown>)
        : {};
    if (!sessionKey || !nativeSessionId || (params.resume && params.resume !== nativeSessionId)) {
      if (sessionKey) {
        await this.client
          .request(
            'oar.close_session',
            { session_key: sessionKey },
            {
              timeoutMs: this.timeouts.closeMs,
              existingHostOnly: true,
              expectedConnection: connectionToken,
            },
          )
          .catch(() => {});
      }
      throw new Error('OAR did not confirm the expected native session.');
    }
    const session = new CoreOarSession(
      this.client,
      connectionToken,
      sessionKey,
      nativeSessionId,
      capabilities.images === true,
      this.timeouts,
    );
    assertOarSessionOpen(session);
    return session;
  }
}

export async function openCoreOarSession(
  config: CoreOarHostConfig,
  params: OarOpenSessionRequest,
  timeouts?: CoreOarSessionTimeouts,
): Promise<CoreOarSession> {
  const backend = new CoreOarHostBackend(sharedCoreOarHostClient(config), timeouts);
  return backend.openSession(params);
}
