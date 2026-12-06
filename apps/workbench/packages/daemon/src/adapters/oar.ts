import type { AvailableInstallation, Runtime, Session, SessionOptions } from '@botiverse/oar/browser';
import { installedSessionCapabilities } from '@botiverse/oar/capabilities';
import type { AgentAdapter, AgentSession, LoginSession, LoginState, ModelOption, OarSessionObservation, StartOptions, TurnHooks, TurnInput, TurnResult } from './types.js';
import { EFFORT_LEVELS, sessionEnvironment } from './types.js';
import { agentLoginRequired } from './diagnostics.js';
import { oarSessionObservation } from './oar-status.js';
import {
  CoreOarHostBackend,
  assertOarSessionOpen,
  coreOarHostConfig,
  sharedCoreOarHostClient,
  type OarManagedSession,
  type OarOpenSessionRequest,
  type OarSessionBackend,
} from './oar-core.js';
import { oarImages, oarTurnResult, projectOarEvent } from './oar-events.js';
export { projectOarEvent } from './oar-events.js';
export type { OarManagedSession, OarOpenSessionRequest, OarSessionBackend } from './oar-core.js';

const MINIMUM_OAR_NODE_VERSION = [24, 21, 0] as const;

const OAR_NODE_REQUIREMENT = `Node.js ${MINIMUM_OAR_NODE_VERSION.join('.')}+`;

export function isSupportedOarNodeVersion(version: string): boolean {
  const match = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/u.exec(version);
  if (!match) return false;
  const parts = match.slice(1, 4).map(Number);
  for (let i = 0; i < MINIMUM_OAR_NODE_VERSION.length; i += 1) {
    if (parts[i]! > MINIMUM_OAR_NODE_VERSION[i]!) return true;
    if (parts[i]! < MINIMUM_OAR_NODE_VERSION[i]!) return false;
  }
  return match[4] === undefined;
}

function enforceIsolatedPlacement(runtime: Runtime): Runtime {
  return runtime.execution === 'process' && typeof runtime.withPlacement === 'function'
    ? runtime.withPlacement('isolated')
    : runtime;
}

/** These are additional providers; existing adapters keep their native contracts. */
export const OAR_AGENTS = [
  { adapter: 'cursor', label: 'Cursor', binary: null, installGuide: `${OAR_NODE_REQUIREMENT}; Cursor SDK is included. Sign in from the agent row.` },
  { adapter: 'codebuddy', label: 'CodeBuddy Code', binary: 'codebuddy', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/codebuddy.md' },
  { adapter: 'devin', label: 'Devin', binary: 'devin', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/devin.md' },
  { adapter: 'factory', label: 'Factory Droid', binary: 'droid', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/factory.md' },
  { adapter: 'grok', label: 'Grok Build', binary: 'grok', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/grok.md' },
  { adapter: 'kimi', label: 'Kimi Code', binary: 'kimi', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/kimi.md' },
  { adapter: 'opencode', label: 'OpenCode', binary: 'opencode', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/opencode.md' },
  { adapter: 'qoder', label: 'Qoder', binary: 'qodercli', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/qoder.md' },
  { adapter: 'qwen', label: 'Qwen Code', binary: 'qwen', installGuide: OAR_NODE_REQUIREMENT, installUrl: 'https://github.com/botiverse/oar/blob/main/docs/runtimes/qwen.md' },
] as const;
const loginUrl = (value: string): string => {
  const url = new URL(value);
  if (!['https:', 'http:'].includes(url.protocol)) throw new Error('Unsupported login URL');
  return url.href;
};

export type OarAgentId = typeof OAR_AGENTS[number]['adapter'];
export const isOarAgent = (id: string): id is OarAgentId => OAR_AGENTS.some(agent => agent.adapter === id);

/** Import one runtime on demand. In particular, do not load OAR's unused Pi SDK. */
async function loadRuntime(id: OarAgentId): Promise<Runtime> {
  switch (id) {
    case 'cursor': return (await import('@botiverse/oar/runtimes/cursor')).createCursorRuntime({ execution: 'subprocess', sdkModule: import.meta.resolve('@cursor/sdk'), envBase: 'clean' });
    case 'codebuddy': return (await import('@botiverse/oar/runtimes/codebuddy')).codebuddyRuntime;
    case 'devin': return (await import('@botiverse/oar/runtimes/devin')).devinRuntime;
    case 'factory': return (await import('@botiverse/oar/runtimes/factory')).factoryRuntime;
    case 'grok': return (await import('@botiverse/oar/runtimes/grok')).grokRuntime;
    case 'kimi': return (await import('@botiverse/oar/runtimes/kimi')).kimiRuntime;
    case 'opencode': return (await import('@botiverse/oar/runtimes/opencode')).opencodeRuntime;
    case 'qoder': return (await import('@botiverse/oar/runtimes/qoder')).qoderRuntime;
    case 'qwen': return (await import('@botiverse/oar/runtimes/qwen')).qwenRuntime;
  }
}

/** OAR removes environment keys with null, whereas native spawn adapters use undefined. */
export function oarEnvironment(env: Record<string, string>, context?: Record<string, string>): NonNullable<SessionOptions['env']> {
  return Object.fromEntries(Object.entries(sessionEnvironment(env, context)).map(([key, value]) => [key, value ?? null]));
}

export class OarAdapter implements AgentAdapter {
  readonly label: string;
  readonly installGuide: string;
  unavailableReason?: string;
  readonly capabilities: AgentAdapter['capabilities'] = {
    resume: true, approvals: false, permissionModes: ['full_access'], defaultPermissionMode: 'full_access',
    effortLevels: [], images: false, deleteSession: false, history: false, quota: false,
    fork: false, forkAt: false, forkInto: false, multiAccount: false, modelSwitch: true, coordination: true, oarSessionStatus: true,
  };
  private runtime?: Promise<Runtime>;
  private probe?: { at: number; value: Promise<AvailableInstallation | null> };

  constructor(
    readonly id: OarAgentId,
    private readonly command: string[] = [],
    private readonly env: Record<string, string> = {},
    private readonly runtimeLoader: (id: OarAgentId) => Promise<Runtime> = loadRuntime,
    private readonly customBackend?: OarSessionBackend,
  ) {
    const meta = OAR_AGENTS.find(agent => agent.adapter === id)!;
    this.label = meta.label;
    this.installGuide = meta.installGuide;
  }

  private resolveSessionBackend(installed: AvailableInstallation): OarSessionBackend {
    if (this.customBackend) return this.customBackend;
    if (this.runtimeLoader === loadRuntime) {
      const config = coreOarHostConfig();
      if (config) {
        return new CoreOarHostBackend(sharedCoreOarHostClient(config));
      }
    }
    return new LocalOarBackend(() => this.engine(), installed);
  }

  private engine(): Promise<Runtime> {
    if (!isSupportedOarNodeVersion(process.versions.node)) {
      throw new Error(`OAR requires ${OAR_NODE_REQUIREMENT}.`);
    }
    return this.runtime ??= this.runtimeLoader(this.id)
      .then(enforceIsolatedPlacement)
      .catch(error => { this.runtime = undefined; throw error; });
  }

  private environment(context?: Record<string, string>): NonNullable<SessionOptions['env']> {
    const env = oarEnvironment(this.env, context);
    if (this.command.length && this.id !== 'cursor') return { ...env, [`OAR_${this.id.toUpperCase()}_BIN`]: this.command[0] };
    if (this.command.length) throw new Error('Cursor uses its SDK; a CLI command override is not supported.');
    return env;
  }

  private installation(refresh = false): Promise<AvailableInstallation | null> {
    if (!refresh && this.probe && Date.now() - this.probe.at < 30_000) return this.probe.value;
    const value = (async () => {
      try {
        const runtime = await this.engine();
        const result = await runtime.installation?.({ env: this.environment() });
        if (result?.kind !== 'available') {
          this.unavailableReason = result?.kind === 'unsupported' ? result.reason : undefined;
          return null;
        }
        this.unavailableReason = undefined;
        this.capabilities.images = installedSessionCapabilities(runtime, result).images === true;
        return result;
      } catch (error) {
        this.unavailableReason = error instanceof Error ? error.message : 'OAR runtime unavailable';
        return null;
      }
    })();
    this.probe = { at: Date.now(), value };
    return value;
  }

  async available(): Promise<boolean> { return !!await this.installation(); }

  async discoverInstallation(): Promise<{ command?: string } | null> {
    const installed = await this.installation();
    return installed ? installed.via === 'executable' ? { command: installed.command } : {} : null;
  }

  async models(refresh = false): Promise<ModelOption[]> {
    const installed = await this.installation(refresh);
    if (!installed) return [];
    const runtime = await this.engine();
    const result = await runtime.listModels?.(installed, { env: this.environment(), timeoutMs: 15000 });
    if (result?.kind === 'unauthenticated') throw agentLoginRequired(this.label);
    if (result?.kind === 'unsupported') throw new Error(result.reason);
    return result?.models.filter(model => !model.disabled).map(model => ({
      id: model.id, label: model.displayName ?? model.id,
      efforts: (model.effortLevels ?? []).filter((value): value is typeof EFFORT_LEVELS[number] => EFFORT_LEVELS.some(level => level === value)),
      ...(model.default ? { isDefault: true } : {}),
    })) ?? [];
  }

  async commands() { return []; }
  resumeCommand() { return ''; } // OAR resume is through the existing workbench conversation.

  startLogin(onSuccess: (account?: string) => Promise<void>): LoginSession {
    let state: LoginState = { status: 'starting', input: 'none' };
    const controller = new AbortController();
    let answer: ((value: string) => void) | undefined;
    void (async () => {
      const installed = await this.installation(true);
      if (controller.signal.aborted) return;
      if (!installed) { state = { status: 'error', error: 'unavailable' }; return; }
      const runtime = await this.engine();
      if (!runtime.login) { state = { status: 'error', error: 'unavailable' }; return; }
      const result = await runtime.login(installed, {
        signal: controller.signal,
        onEvent(event) {
          if (controller.signal.aborted) return;
          if (event.kind === 'auth_url') state = { status: 'waiting', url: loginUrl(event.url), input: 'none' };
          if (event.kind === 'device_code') state = { status: 'waiting', url: loginUrl(event.verificationUri), input: 'none', userCode: event.userCode };
        },
        prompt(prompt) {
          if (controller.signal.aborted || prompt.signal?.aborted) return Promise.reject(new Error('Login cancelled'));
          if (prompt.kind === 'select' || prompt.kind === 'secret' || !state.url) { state = { status: 'error', error: 'unavailable' }; return Promise.reject(new Error('Finish this credential setup in the native client.')); }
          state = { ...state, status: 'waiting', input: 'code-or-url' };
          return new Promise<string>((resolve, reject) => {
            answer = resolve;
            const cancel = () => { answer = undefined; reject(new Error('Login cancelled')); };
            controller.signal.addEventListener('abort', cancel, { once: true });
            prompt.signal?.addEventListener('abort', cancel, { once: true });
          });
        },
      }, { env: this.environment() });
      if (controller.signal.aborted) return;
      if (result.kind === 'logged_in') { await onSuccess(result.account?.email); if (!controller.signal.aborted) state = { status: 'success' }; }
      else state = { status: result.kind === 'cancelled' ? 'cancelled' : 'error', error: 'failed' };
    })().catch(() => { if (!controller.signal.aborted && state.error !== 'unavailable') state = { status: 'error', error: 'failed' }; });
    return {
      state: () => state,
      submit(value) { if (!answer) throw new Error('This login is waiting for browser approval.'); const resolve = answer; answer = undefined; state = { ...state, status: 'submitting' }; resolve(value); },
      cancel() { controller.abort(); state = { status: 'cancelled' }; },
    };
  }

  async start(opts: StartOptions): Promise<AgentSession> {
    if (opts.permissionMode !== 'full_access') throw new Error('OAR agents require an explicit full_access permission mode.');
    if (opts.workMode && opts.workMode !== 'execute') throw new Error('OAR does not expose workbench plan mode.');
    if (opts.speed) throw new Error('OAR service tiers are not exposed by this adapter.');
    const installed = await this.installation();
    if (!installed) throw new Error(this.unavailableReason ?? `${this.label} is not installed.`);
    const request: OarOpenSessionRequest = {
      runtimeId: this.id,
      cwd: opts.cwd,
      permissionMode: 'unrestricted_explicit',
      resume: opts.resumeId,
      model: opts.model,
      effort: opts.effort,
      env: this.environment(opts.coordinationEnv),
      ...(this.command.length > 1 ? { launchArgs: this.command.slice(1) } : {}),
      retainedBytes: 8 * 1024 * 1024,
      ...(installed.via === 'executable' ? { executablePath: installed.command } : {}),
      ...(this.id === 'cursor' ? { cursorSdkModule: import.meta.resolve('@cursor/sdk') } : {}),
    };
    const backend = this.resolveSessionBackend(installed);
    const session = await backend.openSession(request);
    try {
      assertOarSessionOpen(session);
      this.capabilities.images = session.images;
      opts.onSessionId?.(session.agentSessionId);
      return session;
    } catch (error) {
      // Failed opens and thread-store writes leave no manager entry to release the session.
      await session.close().catch(() => {});
      throw error;
    }
  }
}

export class LocalOarBackend implements OarSessionBackend {
  readonly owner = 'standalone' as const;

  constructor(
    private readonly loadEngine: () => Promise<Runtime>,
    private readonly installed: AvailableInstallation,
  ) {}

  async openSession(params: OarOpenSessionRequest): Promise<OarManagedSession> {
    const runtime = await this.loadEngine();
    const native = await runtime.session(this.installed, {
      cwd: params.cwd,
      resume: params.resume,
      model: params.model,
      effort: params.effort,
      env: params.env,
      ...(params.launchArgs?.length ? { launchArgs: [...params.launchArgs] } : {}),
      retainedBytes: params.retainedBytes,
    });
    return new OarSession(native);
  }
}

class OarSession implements OarManagedSession {
  constructor(private readonly session: Session) {}
  get agentSessionId() { return this.session.id; }
  get images() { return this.session.capabilities.images; }

  oarStatus(): OarSessionObservation | null {
    const status = this.session.status().value;
    if (status.kind === 'idle' && status.released) return null;
    return oarSessionObservation({
      kind: status.kind,
      phase: status.kind === 'running' ? status.phase : undefined,
      last_outcome: status.kind === 'idle' ? status.lastTurnOutcome?.kind : undefined,
      context_percent: this.session.contextUsage().value?.percent,
      model: this.session.model().value,
      effort: this.session.effort().value,
    });
  }

  async prompt(input: TurnInput, hooks: TurnHooks): Promise<TurnResult> {
    const { promptAndWait } = await import('@botiverse/oar/observe');
    const images = oarImages(input);
    const toolText = new Map<string, string>();
    const unsubscribe = this.session.events(event => projectOarEvent(event, hooks, this.session.id, toolText), { cursor: { sessionId: this.session.id, afterSeq: this.session.records().at(-1)?.seq ?? -1 } });
    try {
      const run = await promptAndWait(this.session, input.text, { images });
      return oarTurnResult(run);
    } finally { unsubscribe(); }
  }
  async cancel() {
    const result = await this.session.abort();
    if (result.kind === 'rejected' && result.code !== 'no_active_turn') throw new Error(result.reason);
  }
  async close() { await this.session.dispose(); }
}
