import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { isAbsolute } from 'node:path';
import { oarSessionObservation } from './oar-status.js';
import type { Event } from '@botiverse/oar/browser';
import { JsonRpcPeer } from './jsonrpc.js';
import { oarImages, oarTurnResult, projectOarEvent } from './oar-events.js';
import { type AgentSession, type OarSessionObservation, type TurnHooks, type TurnInput } from './types.js';

interface BridgeCommand { python: string; entry: string; env: NodeJS.ProcessEnv }

/** Supplied by the Core launcher on the execution machine. A partial deployment must fail closed. */
export function coreOarBridge(env: NodeJS.ProcessEnv = process.env): BridgeCommand | undefined {
  const python = env.LOOCHAT_OAR_CORE_PYTHON;
  const entry = env.LOOCHAT_OAR_CORE_ENTRY;
  const snapshot = env.LOOCHAT_OAR_CORE_ENV;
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

/** This pipe carries one session's requests. Core alone owns the native session and its grant. */
class CoreOarSession implements AgentSession {
  private active?: { hooks: TurnHooks; toolText: Map<string, string> };
  private closing?: Promise<void>;
  constructor(readonly agentSessionId: string, readonly images: boolean, private readonly peer: JsonRpcPeer,
    private readonly child: ChildProcessWithoutNullStreams) {}

  event(value: unknown) {
    if (!this.active || !value || typeof value !== 'object' || !('kind' in value)) return;
    projectOarEvent(value as Event, this.active.hooks, this.agentSessionId, this.active.toolText);
  }

  async prompt(input: TurnInput, hooks: TurnHooks) {
    if (this.closing || this.active) throw new Error('OAR session is closing or already has an active turn.');
    const images = oarImages(input);
    this.active = { hooks, toolText: new Map() };
    try {
      const run = await this.peer.request('prompt', { input: input.text, images });
      if (run?.native_session_id !== this.agentSessionId) throw new Error('OAR prompt returned a different native session.');
      return oarTurnResult(run);
    } finally { this.active = undefined; }
  }

  async oarStatus(): Promise<OarSessionObservation | null> {
    if (this.closing || this.peer.isClosed) return null;
    const value = await withDeadline(this.peer.request('status', {}), 10_000, 'status');
    if (value === null) return null;
    return oarSessionObservation(value);
  }

  async cancel(): Promise<void> {
    const result = await withDeadline(this.peer.request('abort', {}), 35_000, 'abort');
    const outcome = result?.outcome;
    if (outcome?.kind === 'rejected' && outcome.code === 'no_active_turn') return;
    if (outcome?.kind !== 'accepted') throw new Error(outcome?.reason ?? 'OAR could not confirm cancellation.');
  }

  close(): Promise<void> {
    return this.closing ??= (async () => {
      try {
        if (!this.peer.isClosed) await withDeadline(this.peer.request('close', {}), 35_000, 'close');
      } finally { this.child.stdin.end(); }
    })();
  }
}

export async function openCoreOarSession(command: BridgeCommand, params: { resume?: string } & Record<string, unknown>) {
  const child = spawn(command.python, ['-I', command.entry], { stdio: 'pipe', env: command.env });
  let session: CoreOarSession | undefined;
  const peer = new JsonRpcPeer(child, {
    onNotification(method, value) { if (method === 'event') session?.event(value); },
    onRequest() { return undefined; },
  }, 'Workbench OAR bridge');
  try {
    const opened = await withDeadline(peer.request('open', params), 90_000, 'open');
    const id = opened?.native_session_id;
    if (typeof id !== 'string' || !id || (params.resume && params.resume !== id)) {
      throw new Error('OAR did not confirm the expected native session.');
    }
    session = new CoreOarSession(id, opened.capabilities?.images === true, peer, child);
    return session;
  } catch (error) {
    // EOF also releases an opened session whose acknowledgement timed out or was invalid.
    child.stdin.end();
    throw error;
  }
}
