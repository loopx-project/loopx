import type {
  AccountUsageSnapshot,
  AvailableInstallation,
  CommandEntry,
  InstallationSnapshot,
  McpServerEntry,
  Runtime,
  Session,
  SessionOptions,
  SkillEntry,
  UpdateCheck,
  VersionUnsupportedInstallation,
} from '@botiverse/oar/browser';
import { installedSessionCapabilities } from '@botiverse/oar/capabilities';
import type {
  AgentAdapter,
  AgentSession,
  LoginSession,
  LoginState,
  McpServerInfo,
  ModelOption,
  OarSessionObservation,
  PlanQuota,
  QuotaBalance,
  QuotaWindow,
  ReadOnlyInventory,
  ReadOnlySkillInfo,
  SlashCommand,
  StartOptions,
  TurnHooks,
  TurnInput,
  TurnResult,
} from './types.js';
import { EFFORT_LEVELS, sessionEnvironment } from './types.js';
import { agentLoginRequired, type RuntimeDiagnostic, type RuntimeUpdateDiagnostic } from './diagnostics.js';
import { observeNativeOarSession } from './oar-status.js';
import {
  CoreOarHostBackend,
  assertOarSessionOpen,
  coreOarHostConfig,
  sharedCoreOarHostClient,
  type OarManagedSession,
  type OarOpenSessionRequest,
  type OarSessionBackend,
} from './oar-core.js';
import { assertOarAbortConfirmed, OarSessionDriver, type OarPromptResult } from './oar-events.js';
export { projectOarEvent } from './oar-events.js';
export type { OarManagedSession, OarOpenSessionRequest, OarSessionBackend } from './oar-core.js';

const MINIMUM_OAR_NODE_VERSION = [24, 21, 0] as const;
const OAR_NODE_VERSION_PATTERN =
  /^v?([0-9]{1,15})\.([0-9]{1,15})\.([0-9]{1,15})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/;

const OAR_NODE_REQUIREMENT = `Node.js ${MINIMUM_OAR_NODE_VERSION.join('.')}+`;

export function isSupportedOarNodeVersion(version: string): boolean {
  const match = OAR_NODE_VERSION_PATTERN.exec(version.replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, ''));
  if (!match) return false;
  for (let i = 0; i < MINIMUM_OAR_NODE_VERSION.length; i += 1) {
    const delta = Number(match[i + 1]) - MINIMUM_OAR_NODE_VERSION[i]!;
    if (delta !== 0) return delta > 0;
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

export interface OarProbeTimeouts {
  readonly installationMs?: number;
  readonly modelsMs?: number;
  readonly inventoryMs?: number;
  readonly quotaMs?: number;
  readonly checkUpdateMs?: number;
}

const DEFAULT_PROBE_TIMEOUTS = {
  installationMs: 15_000,
  modelsMs: 15_000,
  inventoryMs: 15_000,
  quotaMs: 20_000,
  checkUpdateMs: 10_000,
} as const;

class ProbeTimeoutError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ProbeTimeoutError';
  }
}

function withProbeTimeout<T>(promise: Promise<T>, timeoutMs: number, message: string): Promise<T> {
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) return promise;
  void promise.catch(() => {});
  let timer: NodeJS.Timeout | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new ProbeTimeoutError(message)), timeoutMs);
    timer.unref?.();
  });
  return Promise.race([promise, deadline]).finally(() => {
    if (timer !== undefined) clearTimeout(timer);
  });
}

function commandKind(source?: string): SlashCommand['kind'] | undefined {
  const normalized = source?.trim().toLowerCase();
  if (!normalized) return undefined;
  if (normalized === 'skill') return 'skill';
  if (normalized === 'prompt') return 'prompt';
  if (normalized === 'command' || normalized === 'builtin' || normalized === 'extension') return 'command';
  return undefined;
}

/** Map OAR CommandEntry items into Workbench SlashCommand entries. */
export function mapOarCommands(items: readonly CommandEntry[]): SlashCommand[] {
  const seen = new Set<string>();
  const out: SlashCommand[] = [];
  for (const entry of items) {
    const name = entry.name.trim().replace(/^\/+/, '').trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const hint = entry.argumentHint?.trim();
    const kind = commandKind(entry.source);
    out.push({
      name,
      description: entry.description?.trim() ?? '',
      ...(hint ? { hint } : {}),
      ...(kind ? { kind } : {}),
    });
  }
  return out;
}

/** Map OAR SkillEntry items into Workbench read-only skill inventory records. */
export function mapOarSkills(items: readonly SkillEntry[], observedAt?: string): ReadOnlySkillInfo[] {
  const out: ReadOnlySkillInfo[] = [];
  for (const entry of items) {
    const name = entry.name.trim();
    if (!name) continue;
    out.push({
      name,
      description: entry.description?.trim() ?? '',
      ...(entry.path?.trim() ? { path: entry.path.trim() } : {}),
      ...(entry.source?.trim() ? { source: entry.source.trim() } : {}),
      ...(entry.scope ? { scope: entry.scope } : {}),
      ...(entry.plugin?.trim() ? { plugin: entry.plugin.trim() } : {}),
      ...(entry.enabled !== undefined ? { enabled: entry.enabled } : {}),
      ...(entry.userInvocable !== undefined ? { userInvocable: entry.userInvocable } : {}),
      ...(entry.disableModelInvocation !== undefined ? { disableModelInvocation: entry.disableModelInvocation } : {}),
      ...(observedAt ? { observedAt } : {}),
    });
  }
  return out;
}

/** Map OAR McpServerEntry items into read-only Workbench MCP listings without fabricating writable config files. */
export function mapOarMcpServers(items: readonly McpServerEntry[]): McpServerInfo[] {
  const out: McpServerInfo[] = [];
  for (const entry of items) {
    const name = entry.name?.trim() || entry.id?.trim() || '';
    if (!name) continue;
    const config: Record<string, unknown> = {};
    const id = entry.id?.trim();
    if (id && id !== name) config.id = id;
    if (entry.status !== undefined) config.status = entry.status;
    if (entry.authStatus !== undefined) config.authStatus = entry.authStatus;
    if (entry.enabled !== undefined) config.enabled = entry.enabled;
    if (entry.source !== undefined) config.source = entry.source;
    if (entry.toolCount !== undefined) config.toolCount = entry.toolCount;
    if (entry.error !== undefined) config.error = entry.error;
    out.push({
      name,
      config,
      sourcePath: entry.source?.trim() ?? '',
      readOnly: true,
    });
  }
  return out;
}

function oarWindowLabel(rawLabel: string, scope?: string): string {
  let label = rawLabel.trim();
  if (scope) {
    const prefix = `${scope} `;
    if (label.toLowerCase().startsWith(prefix.toLowerCase()) && label.length > prefix.length) {
      label = label.slice(prefix.length).trim();
    }
  }
  const lower = label.toLowerCase();
  if (lower === 'weekly' || /^7\s*[- ]?(?:d|days?)$/.test(lower)) return '7D';
  if (lower === 'daily' || /^(?:1\s*[- ]?(?:d|day)|24\s*[- ]?(?:h|hr|hrs|hours?))$/.test(lower)) return '1D';
  const span = /^(\d+)\s*[- ]?(h|hr|hrs|hours?|d|days?)$/.exec(lower);
  if (span) return `${span[1]}${span[2].startsWith('h') ? 'H' : 'D'}`;
  return label || rawLabel.trim();
}

function unsupportedQuotaNote(label: string, snapshot: Extract<AccountUsageSnapshot, { kind: 'unsupported' }>): string {
  switch (snapshot.reason) {
    case 'version_unsupported':
      return `${label}${snapshot.installedVersion ? ` ${snapshot.installedVersion}` : ''} does not support plan usage${snapshot.requiredVersion ? ` (requires ${snapshot.requiredVersion}+)` : ''}.`;
    case 'unsupported_auth_mode':
    case 'unsupported_auth_storage':
    case 'auth_configuration_unavailable':
      return `${label} plan usage is not available for the current sign-in method.`;
    case 'quota_unavailable':
      return `${label} has no active subscription quota to report.`;
    default:
      return `${label} does not report plan usage for this account.`;
  }
}

/** Map an OAR AccountUsageSnapshot onto Workbench's PlanQuota shape. */
export function mapOarAccountUsage(
  snapshot: AccountUsageSnapshot,
  label: string,
  checkedAt = new Date().toISOString(),
): PlanQuota {
  const validCheckedAt = typeof checkedAt === 'string' && checkedAt.trim() && !Number.isNaN(Date.parse(checkedAt))
    ? checkedAt
    : new Date().toISOString();
  if (snapshot.kind === 'reauth_required') throw agentLoginRequired(label);
  if (snapshot.kind === 'unavailable') {
    return {
      windows: [],
      checkedAt: validCheckedAt,
      note: snapshot.reason === 'access_token_expired'
        ? `${label} access token expired; sign in again to refresh usage.`
        : `${label} plan usage is currently unavailable.`,
    };
  }
  if (snapshot.kind === 'unsupported') {
    return { windows: [], checkedAt: validCheckedAt, note: unsupportedQuotaNote(label, snapshot) };
  }

  const windows: QuotaWindow[] = [];
  for (const w of snapshot.windows ?? []) {
    if (typeof w.usedRatio !== 'number' || !Number.isFinite(w.usedRatio)) continue;
    const scope = w.scope?.kind === 'model' || w.scope?.kind === 'models' ? w.scope.name?.trim() || undefined : undefined;
    const windowLabel = typeof w.label === 'string' ? oarWindowLabel(w.label, scope) : '';
    if (!windowLabel) continue;
    const usedPercent = Math.round(Math.max(0, Math.min(1, w.usedRatio)) * 1000) / 10;
    const resetsAt = typeof w.resetsAt === 'string' && w.resetsAt.trim() && !Number.isNaN(Date.parse(w.resetsAt))
      ? w.resetsAt.trim()
      : undefined;
    windows.push({
      label: windowLabel,
      ...(scope ? { scope } : {}),
      usedPercent,
      ...(resetsAt ? { resetsAt } : {}),
    });
  }

  const balances: QuotaBalance[] = [];
  const creditBalance = snapshot.credits?.available ? snapshot.credits.balance?.trim() : '';
  if (creditBalance) balances.push({ scope: 'Extra usage', amount: creditBalance });

  const planName = snapshot.plan?.trim();
  const plan = planName ? { id: planName, label: planName } : undefined;

  const notes: string[] = [];
  if (snapshot.credits?.available && snapshot.credits.unlimited) notes.push('Unlimited extra credits');
  if (snapshot.rateLimited && !windows.some(w => w.usedPercent >= 100)) notes.push('Account is currently rate limited');
  if (!windows.length && !balances.length && !notes.length) notes.push('No active quota windows reported');

  return {
    windows,
    ...(balances.length ? { balances } : {}),
    ...(plan ? { plan } : {}),
    ...(notes.length ? { note: notes.join(' · ') } : {}),
    checkedAt: validCheckedAt,
  };
}

/** Map an OAR read-only UpdateCheck into Workbench's RuntimeUpdateDiagnostic. */
export function mapOarUpdateCheck(check: UpdateCheck): RuntimeUpdateDiagnostic {
  if (check.kind === 'ok') {
    return {
      status: check.updateAvailable ? 'available' : 'current',
      installed: check.installed,
      latest: check.latest,
      ...(check.channel ? { channel: check.channel } : {}),
      source: check.source,
    };
  }
  return {
    status: 'unavailable',
    reason: check.reason,
    ...(check.source ? { source: check.source } : {}),
  };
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
  private probe?: { at: number; pending: boolean; value: Promise<AvailableInstallation | null> };
  private modelsCache?: {
    probe: NonNullable<OarAdapter['probe']> | undefined;
    at: number;
    pending: boolean;
    value: Promise<ModelOption[]>;
  };
  private lastSnapshot: InstallationSnapshot | null = null;
  private readonly probeTimeouts: Required<OarProbeTimeouts>;

  constructor(
    readonly id: OarAgentId,
    private readonly command: string[] = [],
    private readonly env: Record<string, string> = {},
    private readonly runtimeLoader: (id: OarAgentId) => Promise<Runtime> = loadRuntime,
    private readonly customBackend?: OarSessionBackend,
    probeTimeouts?: OarProbeTimeouts,
  ) {
    const meta = OAR_AGENTS.find(agent => agent.adapter === id)!;
    this.label = meta.label;
    this.installGuide = meta.installGuide;
    this.probeTimeouts = {
      installationMs: probeTimeouts?.installationMs ?? DEFAULT_PROBE_TIMEOUTS.installationMs,
      modelsMs: probeTimeouts?.modelsMs ?? DEFAULT_PROBE_TIMEOUTS.modelsMs,
      inventoryMs: probeTimeouts?.inventoryMs ?? DEFAULT_PROBE_TIMEOUTS.inventoryMs,
      quotaMs: probeTimeouts?.quotaMs ?? DEFAULT_PROBE_TIMEOUTS.quotaMs,
      checkUpdateMs: probeTimeouts?.checkUpdateMs ?? DEFAULT_PROBE_TIMEOUTS.checkUpdateMs,
    };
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

  private syncCapabilities(runtime: Runtime | null, installed: AvailableInstallation | null): void {
    if (!runtime || !installed) {
      this.capabilities.images = false;
      this.capabilities.quota = false;
      this.capabilities.fork = false;
      this.capabilities.forkAt = false;
      this.capabilities.forkInto = false;
      return;
    }
    const sessionCaps = installedSessionCapabilities(runtime, installed);
    this.capabilities.images = sessionCaps.images === true;
    this.capabilities.quota = typeof runtime.accountUsage === 'function';
    this.capabilities.fork = !sessionCaps.refusedSessionOptions?.fork;
    // Never advertise anchored fork without native history providing turn anchors.
    this.capabilities.forkAt = false;
    this.capabilities.forkInto = false;
  }

  private installation(refresh = false): Promise<AvailableInstallation | null> {
    if (this.probe && (this.probe.pending || (!refresh && Date.now() - this.probe.at < 30_000))) return this.probe.value;
    let clearCache = false;
    const value = (async () => {
      try {
        const runtime = await this.engine();
        const result = runtime.installation
          ? await withProbeTimeout(
              runtime.installation({ env: this.environment() }),
              this.probeTimeouts.installationMs,
              `${this.label} installation probe timed out.`,
            )
          : undefined;
        this.lastSnapshot = result ?? null;
        if (result?.kind !== 'available') {
          this.unavailableReason = result?.kind === 'unsupported' ? result.reason : undefined;
          this.syncCapabilities(runtime, null);
          return null;
        }
        this.unavailableReason = undefined;
        this.syncCapabilities(runtime, result);
        return result;
      } catch (error) {
        if (error instanceof ProbeTimeoutError) clearCache = true;
        this.lastSnapshot = null;
        this.unavailableReason = error instanceof Error ? error.message : 'OAR runtime unavailable';
        this.syncCapabilities(null, null);
        return null;
      }
    })();
    const probe = { at: Date.now(), pending: true, value };
    probe.value = value.finally(() => {
      probe.at = Date.now();
      probe.pending = false;
      if (clearCache && this.probe === probe) {
        this.probe = undefined;
        if (this.modelsCache?.probe === probe) this.modelsCache = undefined;
      }
    });
    this.probe = probe;
    if (this.modelsCache && this.modelsCache.probe !== probe) {
      this.modelsCache = undefined;
    }
    return probe.value;
  }

  async available(refresh = false): Promise<boolean> { return !!await this.installation(refresh); }

  async discoverInstallation(): Promise<{ command?: string } | null> {
    const installed = await this.installation();
    return installed ? installed.via === 'executable' ? { command: installed.command } : {} : null;
  }

  async models(refresh = false, options?: { reuseInstallation?: boolean }): Promise<ModelOption[]> {
    const now = Date.now();
    const activeProbe = this.probe;
    const probeUsable = Boolean(
      activeProbe &&
        (activeProbe.pending || options?.reuseInstallation || now - activeProbe.at < 30_000),
    );
    if (
      !refresh &&
      probeUsable &&
      this.modelsCache &&
      this.modelsCache.probe === activeProbe &&
      (this.modelsCache.pending || now - this.modelsCache.at < 30_000)
    ) {
      return this.modelsCache.value;
    }
    const installPromise =
      options?.reuseInstallation && this.probe ? this.probe.value : this.installation(refresh);
    const boundProbe = this.probe;
    const entry = {
      probe: boundProbe,
      at: now,
      pending: true,
      value: null as unknown as Promise<ModelOption[]>,
    };
    const value = (async (): Promise<ModelOption[]> => {
      const installed = await installPromise;
      if (!installed) return [];
      const runtime = await this.engine();
      const result = runtime.listModels
        ? await withProbeTimeout(
            runtime.listModels(installed, { env: this.environment(), timeoutMs: this.probeTimeouts.modelsMs }),
            this.probeTimeouts.modelsMs,
            `${this.label} model catalog timed out.`,
          )
        : undefined;
      if (result?.kind === 'unauthenticated') throw agentLoginRequired(this.label);
      if (result?.kind === 'unsupported') {
        throw Object.assign(new Error(result.reason), { details: { code: 'agent_unsupported' } });
      }
      return result?.models.filter(model => !model.disabled).map(model => ({
        id: model.id, label: model.displayName ?? model.id,
        efforts: (model.effortLevels ?? []).filter((value): value is typeof EFFORT_LEVELS[number] => EFFORT_LEVELS.some(level => level === value)),
        ...(model.default ? { isDefault: true } : {}),
      })) ?? [];
    })().then(
      (models) => {
        entry.pending = false;
        entry.at = Date.now();
        return models;
      },
      (err) => {
        if (this.modelsCache === entry) this.modelsCache = undefined;
        throw err;
      },
    );
    entry.value = value;
    this.modelsCache = entry;
    return value;
  }

  async commands(cwd?: string): Promise<SlashCommand[]> {
    const installed = await this.installation();
    if (!installed) return [];
    try {
      const runtime = await this.engine();
      if (typeof runtime.commands !== 'function') return [];
      const result = await withProbeTimeout(
        runtime.commands(installed, {
          ...(cwd ? { cwd } : {}),
          env: this.environment(),
          timeoutMs: this.probeTimeouts.inventoryMs,
        }),
        this.probeTimeouts.inventoryMs,
        `${this.label} commands probe timed out.`,
      );
      if (result.kind !== 'ok') return [];
      return mapOarCommands(result.items);
    } catch {
      return [];
    }
  }

  private async probeInventory<TRaw extends { kind: string; items?: unknown[]; observedAt?: string; partial?: boolean; reason?: string }, TItem>(
    method: 'skills' | 'mcpServers',
    label: string,
    map: (items: never[], observedAt?: string) => TItem[],
    cwd?: string,
  ): Promise<ReadOnlyInventory<TItem> | null> {
    const installed = await this.installation();
    if (!installed) return null;
    const runtime = await this.engine();
    const fn = runtime[method] as unknown as ((inst: AvailableInstallation, opts: Record<string, unknown>) => Promise<TRaw>) | undefined;
    if (typeof fn !== 'function') return null;
    const result = await withProbeTimeout(
      fn.call(runtime, installed, {
        ...(cwd ? { cwd } : {}),
        env: this.environment(),
        timeoutMs: this.probeTimeouts.inventoryMs,
      }),
      this.probeTimeouts.inventoryMs,
      `${this.label} ${label} probe timed out.`,
    );
    if (result.kind === 'unsupported') return null;
    if (result.kind === 'unavailable') throw new Error(result.reason);
    return { items: map((result.items ?? []) as never[], result.observedAt), partial: Boolean(result.partial) };
  }

  listSkills(cwd?: string): Promise<ReadOnlyInventory<ReadOnlySkillInfo> | null> {
    return this.probeInventory('skills', 'skills', mapOarSkills, cwd);
  }

  listMcpServers(cwd?: string): Promise<ReadOnlyInventory<McpServerInfo> | null> {
    return this.probeInventory('mcpServers', 'MCP', (items) => mapOarMcpServers(items), cwd);
  }

  async fetchQuota(): Promise<PlanQuota> {
    const installed = await this.installation();
    if (!installed) throw new Error(this.unavailableReason ?? `${this.label} is not installed.`);
    const runtime = await this.engine();
    if (typeof runtime.accountUsage !== 'function') throw new Error(`${this.label} does not report plan usage.`);
    const snapshot = await withProbeTimeout(
      runtime.accountUsage(installed, {
        env: this.environment(),
        timeoutMs: this.probeTimeouts.quotaMs,
        limitResetDetails: false,
      }),
      this.probeTimeouts.quotaMs,
      `${this.label} plan usage probe timed out.`,
    );
    return mapOarAccountUsage(snapshot, this.label);
  }

  async forkSession(agentSessionId: string, cwd: string, forkRef?: string, intoCwd?: string): Promise<string> {
    if (intoCwd && intoCwd !== cwd) throw new Error(`${this.label} does not support forking into another directory.`);
    if (forkRef !== undefined) throw new Error(`${this.label} can only fork a whole conversation.`);
    const sourceId = agentSessionId.trim();
    if (!sourceId) throw new Error('A native session id is required to fork.');
    const installed = await this.installation();
    if (!installed) throw new Error(this.unavailableReason ?? `${this.label} is not installed.`);
    const runtime = await this.engine();
    const refused = installedSessionCapabilities(runtime, installed).refusedSessionOptions?.fork;
    if (refused) throw new Error(refused);
    const copy = await this.openSession(installed, {
      cwd, resume: sourceId, fork: {}, env: this.environment(),
    });
    let primaryError: unknown;
    try {
      const forkedId = copy.agentSessionId?.trim() ?? '';
      if (!forkedId || forkedId === sourceId) {
        throw new Error(`${this.label} did not return a new session id for the fork.`);
      }
      return forkedId;
    } catch (error) {
      primaryError = error;
      throw error;
    } finally {
      if (primaryError !== undefined) {
        await copy.close().catch(() => {});
      } else {
        await copy.close();
      }
    }
  }

  get unsupportedVersion(): VersionUnsupportedInstallation | undefined {
    const snapshot = this.lastSnapshot;
    return snapshot?.kind === 'unsupported' && snapshot.code === 'version_unsupported' ? snapshot : undefined;
  }

  async diagnose(): Promise<RuntimeDiagnostic> {
    const installed = await this.installation();
    const target = installed ?? this.unsupportedVersion;
    const protocol = installed?.via === 'bundled' ? 'OAR (SDK)' : 'OAR';
    let version: string | null = installed?.via === 'executable'
      ? installed.version ?? null
      : target?.kind === 'unsupported'
        ? target.installedVersion ?? null
        : null;
    let update: RuntimeUpdateDiagnostic | undefined;
    if (target) {
      try {
        const runtime = await this.engine();
        if (typeof runtime.checkUpdate === 'function') {
          try {
            const check = await withProbeTimeout(
              runtime.checkUpdate(target, { timeoutMs: this.probeTimeouts.checkUpdateMs }),
              this.probeTimeouts.checkUpdateMs,
              `${this.label} update check timed out.`,
            );
            if (check) {
              update = mapOarUpdateCheck(check);
              if (check.kind === 'ok' && !version) version = check.installed;
            }
          } catch (error) {
            update = { status: 'unavailable', reason: error instanceof ProbeTimeoutError ? 'timeout' : 'lookup_failed' };
          }
        }
      } catch {
        // Read-only diagnostic must not fail when runtime metadata cannot be loaded.
      }
    }
    return { protocol, version, ...(update ? { update } : {}) };
  }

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
      else if (result.kind === 'cancelled') state = { status: 'cancelled' };
      else state = { status: 'error', error: 'failed' };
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
    const session = await this.openSession(installed, {
      cwd: opts.cwd, resume: opts.resumeId, model: opts.model, effort: opts.effort,
      env: this.environment(opts.coordinationEnv), retainedBytes: 8 * 1024 * 1024,
    });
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

  private openSession(
    installed: AvailableInstallation,
    options: Pick<OarOpenSessionRequest, 'cwd' | 'resume' | 'fork' | 'model' | 'effort' | 'env' | 'retainedBytes'>,
  ): Promise<OarManagedSession> {
    return this.resolveSessionBackend(installed).openSession({
      ...options, runtimeId: this.id, permissionMode: 'unrestricted_explicit',
      ...(this.command.length > 1 ? { launchArgs: this.command.slice(1) } : {}),
      ...(installed.via === 'executable' ? { executablePath: installed.command } : {}),
      ...(this.id === 'cursor' ? { cursorSdkModule: import.meta.resolve('@cursor/sdk') } : {}),
    });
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
      fork: params.fork,
      model: params.model,
      effort: params.effort,
      env: params.env,
      ...(params.launchArgs?.length ? { launchArgs: [...params.launchArgs] } : {}),
      retainedBytes: params.retainedBytes,
    });
    try {
      return new OarSession(native);
    } catch (error) {
      await native.dispose().catch(() => {});
      throw error;
    }
  }
}

class OarSession implements OarManagedSession {
  private readonly driver: OarSessionDriver;
  private unwatchLifecycle?: () => void;
  private exited = false;

  constructor(private readonly session: Session) {
    this.driver = new OarSessionDriver(session.id, () => {
      if (this.exited) return true;
      const status = this.session.status().value;
      return status.kind === 'idle' && Boolean(status.released);
    });
    if (typeof this.session.events === 'function') {
      const afterSeq = typeof this.session.records === 'function' ? (this.session.records().at(-1)?.seq ?? -1) : -1;
      this.unwatchLifecycle = this.session.events(event => {
        if (event.kind === 'exited') {
          this.exited = true;
          this.detachLifecycle();
          this.driver.notifyClosed();
        }
      }, { cursor: { sessionId: this.session.id, afterSeq } });
    }
  }

  private detachLifecycle(): void {
    const unsub = this.unwatchLifecycle;
    this.unwatchLifecycle = undefined;
    unsub?.();
  }

  get agentSessionId() { return this.session.id; }
  get images() { return this.session.capabilities.images; }
  get isClosed() { return this.driver.isClosed; }

  onClosed(listener: () => void): () => void {
    return this.driver.onClosed(listener);
  }

  oarStatus(): OarSessionObservation | null {
    if (this.driver.isClosed || this.driver.isClosing) return null;
    return observeNativeOarSession(this.session);
  }

  prompt(input: TurnInput, hooks: TurnHooks): Promise<TurnResult> {
    return this.driver.runTurn(input, hooks, async (images, projector, beforeSend) => {
      const { promptAndWait } = await import('@botiverse/oar/observe');
      const unsubscribe = this.session.events(
        event => projector.project(event),
        { cursor: { sessionId: this.session.id, afterSeq: this.session.records().at(-1)?.seq ?? -1 } },
      );
      try {
        beforeSend();
        return await promptAndWait(this.session, input.text, { images }) as OarPromptResult;
      } finally {
        unsubscribe();
      }
    }, { allowWhenExternallyClosed: true });
  }

  async cancel() {
    if (this.driver.cancelBeforeDispatch() || this.isClosed || !this.driver.hasActiveTurn) return;
    assertOarAbortConfirmed(await this.session.abort());
  }

  close(): Promise<void> {
    return this.driver.closeOnce(async () => {
      this.detachLifecycle();
      await this.session.dispose();
    });
  }
}
