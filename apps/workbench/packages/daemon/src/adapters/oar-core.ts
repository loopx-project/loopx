import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { isAbsolute } from 'node:path';
import { oarSessionObservation } from './oar-status.js';
import type { Event } from '@botiverse/oar/browser';
import { JsonRpcPeer } from './jsonrpc.js';
import { oarImages, oarTurnResult, projectOarEvent } from './oar-events.js';
import { type AgentSession, type OarSessionObservation, type TurnHooks, type TurnInput } from './types.js';

interface BridgeCommand { python: string; entry: string; env: NodeJS.ProcessEnv }

export interface CoreOarSessionTimeouts {
  openMs?: number;
  statusMs?: number;
  cancelMs?: number;
  closeMs?: number;
  sigkillGraceMs?: number;
}

const DEFAULT_OPEN_TIMEOUT_MS = 90_000;
const DEFAULT_STATUS_TIMEOUT_MS = 10_000;
const DEFAULT_CANCEL_TIMEOUT_MS = 8_000;
const DEFAULT_CLOSE_TIMEOUT_MS = 5_000;
const DEFAULT_SIGKILL_GRACE_MS = 1_500;
const POST_SIGKILL_SETTLE_MS = 500;

interface ResolvedTimeouts {
  openMs: number;
  statusMs: number;
  cancelMs: number;
  closeMs: number;
  sigkillGraceMs: number;
}

function resolveTimeouts(overrides?: CoreOarSessionTimeouts): ResolvedTimeouts {
  return {
    openMs: overrides?.openMs ?? DEFAULT_OPEN_TIMEOUT_MS,
    statusMs: overrides?.statusMs ?? DEFAULT_STATUS_TIMEOUT_MS,
    cancelMs: overrides?.cancelMs ?? DEFAULT_CANCEL_TIMEOUT_MS,
    closeMs: overrides?.closeMs ?? DEFAULT_CLOSE_TIMEOUT_MS,
    sigkillGraceMs: overrides?.sigkillGraceMs ?? DEFAULT_SIGKILL_GRACE_MS,
  };
}

/** Supplied by the Core launcher on the execution machine. A partial deployment must fail closed. */
export function coreOarBridge(env: NodeJS.ProcessEnv = process.env): BridgeCommand | undefined {
  const python = env.LOOPX_WORKBENCH_OAR_CORE_PYTHON ?? env.LOOCHAT_OAR_CORE_PYTHON;
  const entry = env.LOOPX_WORKBENCH_OAR_CORE_ENTRY ?? env.LOOCHAT_OAR_CORE_ENTRY;
  const snapshot = env.LOOPX_WORKBENCH_OAR_CORE_ENV ?? env.LOOCHAT_OAR_CORE_ENV;
  if (python === undefined && entry === undefined && snapshot === undefined) return undefined;
  if (!python || !entry || !isAbsolute(python) || !isAbsolute(entry)) {
    throw new Error('The managed OAR bridge requires absolute Core Python and entry paths.');
  }
  const launchEnv: unknown = JSON.parse(snapshot ?? 'null');
  if (!launchEnv || typeof launchEnv !== 'object' || Array.isArray(launchEnv) ||
      Object.values(launchEnv).some(value => typeof value !== 'string')) {
    throw new Error('The managed OAR bridge requires its Core launch environment.');
  }
  return { python, entry, env: launchEnv as NodeJS.ProcessEnv };
}

export function configuredOarSessionOwner(env: NodeJS.ProcessEnv = process.env): 'core' | 'standalone' {
  return coreOarBridge(env) ? 'core' : 'standalone';
}

async function withDeadline<T>(result: Promise<T>, milliseconds: number, label: string): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([result, new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error(`OAR bridge timed out during ${label}.`)), milliseconds);
      timer.unref();
    })]);
  } finally {
    clearTimeout(timer);
  }
}

function childGone(child: ChildProcessWithoutNullStreams, exited: () => boolean): boolean {
  return exited() || child.exitCode !== null || child.signalCode !== null || child.pid === undefined;
}

function terminateBridge(
  peer: JsonRpcPeer,
  child: ChildProcessWithoutNullStreams,
  exited: () => boolean,
  sigkillGraceMs: number,
): Promise<void> {
  try { child.stdin.end(); } catch { /* bridge stdin may already be closed */ }
  peer.close();
  if (childGone(child, exited)) return Promise.resolve();
  return new Promise<void>(resolve => {
    let settled = false;
    let forceKillTimer: NodeJS.Timeout | undefined;
    let postKillTimer: NodeJS.Timeout | undefined;
    const finish = () => {
      if (settled) return;
      settled = true;
      clearTimeout(forceKillTimer);
      clearTimeout(postKillTimer);
      child.off('exit', finish);
      child.off('error', finish);
      resolve();
    };
    child.once('exit', finish);
    child.once('error', finish);
    try { child.kill('SIGTERM'); } catch { /* process may have exited concurrently */ }
    if (childGone(child, exited)) {
      finish();
      return;
    }
    forceKillTimer = setTimeout(() => {
      if (!childGone(child, exited)) {
        try { child.kill('SIGKILL'); } catch { /* process may have exited concurrently */ }
      }
      if (childGone(child, exited)) {
        finish();
        return;
      }
      postKillTimer = setTimeout(finish, POST_SIGKILL_SETTLE_MS);
      postKillTimer.unref();
    }, sigkillGraceMs);
    forceKillTimer.unref();
  });
}

/** This pipe carries one session's requests. Core alone owns the native session and its grant. */
class CoreOarSession implements AgentSession {
  private active?: { hooks: TurnHooks; toolText: Map<string, string> };
  private closing?: Promise<void>;
  private closed = false;
  private readonly closeListeners = new Set<() => void>();
  constructor(
    readonly agentSessionId: string,
    readonly images: boolean,
    private readonly peer: JsonRpcPeer,
    private readonly child: ChildProcessWithoutNullStreams,
    private readonly exited: () => boolean,
    private readonly timeouts: ResolvedTimeouts,
  ) {}

  get isClosed(): boolean {
    return this.closed || this.peer.isClosed || childGone(this.child, this.exited);
  }

  onClosed(listener: () => void): () => void {
    if (this.isClosed) {
      this.handleBridgeClosed();
      try { listener(); } catch { /* listener failure must not break cleanup */ }
      return () => {};
    }
    this.closeListeners.add(listener);
    return () => { this.closeListeners.delete(listener); };
  }

  handleBridgeClosed(): void {
    if (this.closed) return;
    this.closed = true;
    const listeners = [...this.closeListeners];
    this.closeListeners.clear();
    for (const listener of listeners) {
      try { listener(); } catch { /* listener failure must not break cleanup */ }
    }
  }

  event(value: unknown) {
    if (!this.active || !value || typeof value !== 'object' || !('kind' in value)) return;
    projectOarEvent(value as Event, this.active.hooks, this.agentSessionId, this.active.toolText);
  }

  async prompt(input: TurnInput, hooks: TurnHooks) {
    if (this.isClosed || this.closing || this.active) {
      throw new Error('OAR session is closed, closing, or already has an active turn.');
    }
    const images = oarImages(input);
    this.active = { hooks, toolText: new Map() };
    try {
      const run = await this.peer.request('prompt', { input: input.text, images });
      if (run?.native_session_id !== this.agentSessionId) throw new Error('OAR prompt returned a different native session.');
      return oarTurnResult(run);
    } finally { this.active = undefined; }
  }

  async oarStatus(): Promise<OarSessionObservation | null> {
    if (this.isClosed || this.closing) return null;
    const value = await withDeadline(this.peer.request('status', {}), this.timeouts.statusMs, 'status');
    if (value === null) return null;
    return oarSessionObservation(value);
  }

  async cancel(): Promise<void> {
    const result = await withDeadline(this.peer.request('abort', {}), this.timeouts.cancelMs, 'abort');
    const outcome = result?.outcome;
    if (outcome?.kind === 'rejected' && outcome.code === 'no_active_turn') return;
    if (outcome?.kind !== 'accepted') throw new Error(outcome?.reason ?? 'OAR could not confirm cancellation.');
  }

  close(): Promise<void> {
    return this.closing ??= (async () => {
      try {
        if (!this.isClosed) {
          await withDeadline(this.peer.request('close', {}), this.timeouts.closeMs, 'close');
        }
      } catch {
        // The bridge may have already exited or stalled; forced termination below cleans it up.
      } finally {
        await terminateBridge(this.peer, this.child, this.exited, this.timeouts.sigkillGraceMs);
        this.handleBridgeClosed();
      }
    })();
  }
}

export async function openCoreOarSession(
  command: BridgeCommand,
  params: { resume?: string } & Record<string, unknown>,
  timeouts?: CoreOarSessionTimeouts,
) {
  const resolvedTimeouts = resolveTimeouts(timeouts);
  const child = spawn(command.python, ['-I', command.entry], { stdio: 'pipe', env: command.env });
  let childExited = false;
  let bridgeClosed = false;
  let session: CoreOarSession | undefined;
  const markBridgeClosed = () => {
    bridgeClosed = true;
    session?.handleBridgeClosed();
  };
  child.once('exit', () => {
    childExited = true;
    markBridgeClosed();
  });
  child.once('error', () => {
    childExited = true;
    markBridgeClosed();
  });
  const peer = new JsonRpcPeer(child, {
    onNotification(method, value) { if (method === 'event') session?.event(value); },
    onRequest() { return undefined; },
    onClosed() { markBridgeClosed(); },
  }, 'Workbench OAR bridge');
  try {
    const opened = await withDeadline(peer.request('open', params), resolvedTimeouts.openMs, 'open');
    const id = opened?.native_session_id;
    if (typeof id !== 'string' || !id || (params.resume && params.resume !== id)) {
      throw new Error('OAR did not confirm the expected native session.');
    }
    session = new CoreOarSession(id, opened.capabilities?.images === true, peer, child, () => childExited, resolvedTimeouts);
    if (bridgeClosed || peer.isClosed || childGone(child, () => childExited)) {
      session.handleBridgeClosed();
    }
    return session;
  } catch (error) {
    // End stdin, close the JSON-RPC peer, and SIGTERM/SIGKILL the bridge so failed or timed-out opens never leak.
    await terminateBridge(peer, child, () => childExited, resolvedTimeouts.sigkillGraceMs);
    throw error;
  }
}
