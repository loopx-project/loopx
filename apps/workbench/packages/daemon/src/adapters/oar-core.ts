/**
 * Unified OAR session backend abstraction (`OarSessionBackend`) and the direct
 * Node-to-Node Core OAR Session Host backend (`CoreOarHostBackend`).
 *
 * Replaces the previous per-session Python subprocess bridge (`workbench_oar.py`)
 * with one shared multiplexed TCP connection directly to `session_host_server.ts`.
 */
import { randomUUID } from 'node:crypto';
import { isAbsolute } from 'node:path';
import type { SessionOptions } from '@botiverse/oar/browser';
import { assertOarAbortConfirmed, OarSessionDriver, type OarPromptResult } from './oar-events.js';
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
  readonly fork?: SessionOptions['fork'];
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

export class CoreOarSession implements OarManagedSession {
  private activeTurnId?: string;
  private readonly driver: OarSessionDriver;
  private readonly unsubscribeDisconnect: () => void;

  constructor(
    private readonly client: OarHostClient,
    private readonly connectionToken: symbol,
    private readonly sessionKey: string,
    readonly agentSessionId: string,
    readonly images: boolean,
    private readonly timeouts: ResolvedTimeouts,
  ) {
    this.driver = new OarSessionDriver(agentSessionId, () => client.activeConnectionToken !== connectionToken);
    this.unsubscribeDisconnect = client.onConnectionLost(connectionToken, () => this.driver.markClosed());
  }

  get isClosed(): boolean {
    return this.driver.isClosed;
  }

  onClosed(listener: () => void): () => void {
    return this.driver.onClosed(listener);
  }

  prompt(input: TurnInput, hooks: TurnHooks): Promise<TurnResult> {
    return this.driver.runTurn(input, hooks, async (images, projector, beforeSend) => {
      const turnId = `oar-turn-${randomUUID().replaceAll('-', '').slice(0, 12)}`;
      this.activeTurnId = turnId;
      try {
        const { result } = await this.client.request(
          'oar.prompt_stream',
          { sessionKey: this.sessionKey, input: input.text, images, turn_id: turnId },
          {
            existingHostOnly: true,
            expectedConnection: this.connectionToken,
            beforeSend,
            onEvent: value => projector.project(value),
          },
        );
        if (result.native_session_id !== this.agentSessionId) {
          throw new Error('OAR prompt returned a different native session.');
        }
        return result as unknown as OarPromptResult;
      } finally {
        this.activeTurnId = undefined;
      }
    });
  }

  async oarStatus(): Promise<OarSessionObservation | null> {
    if (this.isClosed || this.driver.isClosing) return null;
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
    const turnId = this.activeTurnId;
    if (!turnId || this.driver.cancelBeforeDispatch() || this.isClosed) return;
    const { result } = await this.client.request(
      'oar.abort',
      { session_key: this.sessionKey, expected_turn_id: turnId },
      {
        timeoutMs: this.timeouts.cancelMs,
        existingHostOnly: true,
        expectedConnection: this.connectionToken,
      },
    );
    assertOarAbortConfirmed(result.outcome);
  }

  close(): Promise<void> {
    return this.driver.closeOnce(async () => {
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
        this.unsubscribeDisconnect();
      }
    });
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

  private closeLeakedSession(sessionKey: string, connectionToken: symbol): Promise<void> {
    return this.client
      .request(
        'oar.close_session',
        { session_key: sessionKey },
        {
          timeoutMs: this.timeouts.closeMs,
          existingHostOnly: true,
          expectedConnection: connectionToken,
        },
      )
      .then(() => undefined, () => undefined);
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
        const leakedKey = typeof lateResult.session_key === 'string' ? lateResult.session_key.trim() : '';
        if (!leakedKey) return;
        void this.closeLeakedSession(leakedKey, lateToken);
      },
    });
    const rawSessionKey = typeof result.session_key === 'string' ? result.session_key : '';
    const sessionKey = rawSessionKey.trim();
    const nativeSessionId = typeof result.native_session_id === 'string' ? result.native_session_id.trim() : '';
    const capabilities =
      result.capabilities && typeof result.capabilities === 'object'
        ? (result.capabilities as Record<string, unknown>)
        : {};
    const expectedResume = params.resume?.trim();
    const unexpectedIdentity = expectedResume
      && (params.fork ? nativeSessionId === expectedResume : nativeSessionId !== expectedResume);
    if (!sessionKey || !nativeSessionId || unexpectedIdentity) {
      if (rawSessionKey) await this.closeLeakedSession(rawSessionKey, connectionToken);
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
