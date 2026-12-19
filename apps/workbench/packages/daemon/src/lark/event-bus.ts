import { spawn, type ChildProcess } from 'node:child_process';
import { createInterface } from 'node:readline';
import { larkProcessEnv, larkProfileArgs } from './cli-transport.js';

export type LarkEventIdentity = 'bot' | 'user';
export type LarkConsumerStatus =
  | 'off'
  | 'connecting'
  | 'live'
  | 'busy-elsewhere'
  | 'console-off'
  | 'unavailable'
  | 'error';

export interface LarkAppLeaseInput {
  owner: string;
  profile?: string;
  appId?: string;
  identity: LarkEventIdentity;
  eventKeys: readonly string[];
  /** Only active leases block competing consumers; conflict/inactive entries remain visible in diagnostics. */
  state?: 'active' | 'conflict' | 'inactive';
  conflictWith?: string | null;
}

export interface LarkAppLeaseRecord {
  owner: string;
  profile: string;
  appId: string;
  identity: LarkEventIdentity;
  eventKeys: string[];
  conflictWith: string | null;
}

export interface LarkLeaseConflict {
  owner: string;
  profile: string;
  appId: string;
  identity: LarkEventIdentity;
  eventKeys: string[];
  conflictWith: string;
}

export interface LarkLeaseCheckInput {
  owner: string;
  profile?: string;
  appId?: string;
  identity: LarkEventIdentity;
}

export interface LarkLeaseCheckResult {
  conflict: boolean;
  conflictWith: string | null;
  existingLease: LarkAppLeaseRecord | null;
}

export interface LarkLeaseDiagnostics {
  leases: LarkAppLeaseRecord[];
  conflicts: LarkLeaseConflict[];
}

export type LarkLeaseProvider = () => Promise<readonly LarkAppLeaseInput[]> | readonly LarkAppLeaseInput[];

interface StoredLease {
  owner: string;
  profile: string;
  appId: string;
  identity: LarkEventIdentity;
  eventKeys: string[];
  state: 'active' | 'conflict' | 'inactive';
  conflictWith: string | null;
  /** Per-key state so one owner/identity can own several event consumers. */
  keyStates: Map<string, { state: 'active' | 'conflict' | 'inactive'; conflictWith: string | null }>;
  /** True only for legacy callers that lease an identity without naming event keys. */
  identityWide: boolean;
}

const normalizeProfileKey = (profile?: string): string => {
  const trimmed = (profile ?? '').trim();
  return trimmed === 'default' ? '' : trimmed;
};

const displayProfile = (profile?: string): string => {
  const trimmed = (profile ?? '').trim();
  return trimmed || 'default';
};

/** Recomputes the aggregate view without discarding sibling event keys. */
function refreshLeaseView(lease: StoredLease): void {
  lease.eventKeys = [...lease.keyStates.entries()]
    .filter(([, state]) => state.state !== 'inactive')
    .map(([eventKey]) => eventKey);
  const states = [...lease.keyStates.values()];
  const active = states.some(state => state.state === 'active');
  const conflict = states.find(state => state.state === 'conflict' && state.conflictWith);
  lease.state = active ? 'active' : conflict ? 'conflict' : states.length ? 'inactive' : 'active';
  lease.conflictWith = conflict?.conflictWith ?? null;
  if (!states.length && !lease.identityWide) lease.state = 'inactive';
}

const toSanitizedRecord = (lease: StoredLease, conflictWith: string | null): LarkAppLeaseRecord => ({
  owner: lease.owner,
  profile: displayProfile(lease.profile),
  appId: lease.appId,
  identity: lease.identity,
  eventKeys: [...lease.eventKeys],
  conflictWith,
});

function leasesCollide(
  candidate: { owner: string; profile: string; appId: string; identity: LarkEventIdentity },
  existing: StoredLease,
): boolean {
  if (existing.state !== 'active') return false;
  if (existing.owner === candidate.owner) return false;
  if (existing.identity !== candidate.identity) return false;
  // Feishu enforces a single active bot event-bus WebSocket consumer per App ID.
  if (candidate.identity !== 'bot') return false;
  if (candidate.appId && existing.appId) {
    return candidate.appId === existing.appId;
  }
  // When one side does not yet know its appId (for example an external Core snapshot keyed by profile),
  // fall back to matching on the normalized lark-cli profile name.
  return normalizeProfileKey(candidate.profile) === normalizeProfileKey(existing.profile);
}

/**
 * Tracks active Lark event-bus leases across Workbench consumers and optional external
 * providers (such as FeishuChat and Core `/api/chat/lark/connections`) so same-App bot
 * conflicts are caught BEFORE spawning a competing `lark-cli event consume` process.
 */
export class LarkAppLeaseRegistry {
  private readonly localLeases = new Map<string, StoredLease>();
  private readonly providers = new Map<string, LarkLeaseProvider>();
  private readonly externalSnapshots = new Map<string, StoredLease[]>();

  constructor(options: { initialExternalLeases?: readonly LarkAppLeaseInput[] } = {}) {
    if (options.initialExternalLeases?.length) {
      this.setExternalSnapshot('injected', options.initialExternalLeases);
    }
  }

  private static localKey(owner: string, identity: LarkEventIdentity): string {
    return `${owner}\0${identity}`;
  }

  private static normalizeLease(input: LarkAppLeaseInput): StoredLease {
    const eventKeys = [...new Set(input.eventKeys.filter(Boolean))];
    const state = input.state ?? 'active';
    const conflictWith = input.conflictWith ?? null;
    const lease: StoredLease = {
      owner: input.owner,
      profile: (input.profile ?? '').trim(),
      appId: (input.appId ?? '').trim(),
      identity: input.identity,
      eventKeys: [],
      state,
      conflictWith,
      keyStates: new Map(eventKeys.map(eventKey => [eventKey, { state, conflictWith }])),
      identityWide: eventKeys.length === 0,
    };
    refreshLeaseView(lease);
    return lease;
  }

  upsertLease(input: LarkAppLeaseInput): void {
    const normalized = LarkAppLeaseRegistry.normalizeLease(input);
    const mapKey = LarkAppLeaseRegistry.localKey(normalized.owner, normalized.identity);
    const existing = this.localLeases.get(mapKey);
    if (!existing) {
      this.localLeases.set(mapKey, normalized);
      if (!normalized.identityWide && normalized.state === 'inactive') this.localLeases.delete(mapKey);
      return;
    }
    // Multiple event consumers in one LarkEvents instance share an owner/identity.
    existing.profile = normalized.profile || existing.profile;
    existing.appId = normalized.appId || existing.appId;
    existing.identityWide = existing.identityWide || normalized.identityWide;
    for (const [eventKey, state] of normalized.keyStates) {
      if (state.state === 'inactive') existing.keyStates.delete(eventKey);
      else existing.keyStates.set(eventKey, state);
    }
    if (normalized.identityWide) {
      existing.state = normalized.state;
      existing.conflictWith = normalized.conflictWith;
    }
    refreshLeaseView(existing);
    if (!existing.identityWide && existing.keyStates.size === 0) this.localLeases.delete(mapKey);
  }

  releaseLease(owner: string, identity?: LarkEventIdentity, eventKey?: string | readonly string[]): void {
    const keys = eventKey === undefined ? undefined : new Set(typeof eventKey === 'string' ? [eventKey] : eventKey);
    const releaseAt = (mapKey: string, lease: StoredLease) => {
      if (!keys) {
        this.localLeases.delete(mapKey);
        return;
      }
      for (const key of keys) lease.keyStates.delete(key);
      refreshLeaseView(lease);
      if (!lease.identityWide && lease.keyStates.size === 0) this.localLeases.delete(mapKey);
    };

    if (identity) {
      const mapKey = LarkAppLeaseRegistry.localKey(owner, identity);
      const lease = this.localLeases.get(mapKey);
      if (lease) releaseAt(mapKey, lease);
      return;
    }
    for (const [mapKey, lease] of [...this.localLeases.entries()]) {
      if (mapKey.startsWith(`${owner}\0`)) releaseAt(mapKey, lease);
    }
  }

  /** Replaces a named external snapshot synchronously (useful for tests or push-style probes). */
  setExternalSnapshot(providerName: string, leases: readonly LarkAppLeaseInput[]): void {
    this.externalSnapshots.set(
      providerName,
      leases.map((lease) => LarkAppLeaseRegistry.normalizeLease(lease)),
    );
  }

  /** Registers an async or sync provider (e.g. FeishuChat or Core bridge probe). Returns unregister fn. */
  registerProvider(providerName: string, provider: LarkLeaseProvider): () => void {
    this.providers.set(providerName, provider);
    return () => {
      if (this.providers.get(providerName) === provider) {
        this.providers.delete(providerName);
        this.externalSnapshots.delete(providerName);
      }
    };
  }

  /** Refreshes all registered external providers, isolating any provider error cleanly. */
  async refreshExternal(): Promise<void> {
    const entries = [...this.providers.entries()];
    await Promise.all(
      entries.map(async ([name, provider]) => {
        try {
          const raw = await provider();
          this.setExternalSnapshot(name, raw);
        } catch {
          // A down Core server or unconfigured profile must never break local consumers.
          this.externalSnapshots.set(name, []);
        }
      }),
    );
  }

  private allLeases(): StoredLease[] {
    const all: StoredLease[] = [];
    for (const list of this.externalSnapshots.values()) {
      for (const lease of list) {
        if (lease.state !== 'inactive') all.push(lease);
      }
    }
    for (const lease of this.localLeases.values()) {
      if (lease.state !== 'inactive') all.push(lease);
    }
    return all;
  }

  /** Synchronous conflict check against all currently known local and external leases. */
  checkConflict(input: LarkLeaseCheckInput): LarkLeaseCheckResult {
    const candidate = {
      owner: input.owner,
      profile: (input.profile ?? '').trim(),
      appId: (input.appId ?? '').trim(),
      identity: input.identity,
    };
    for (const lease of this.allLeases()) {
      if (leasesCollide(candidate, lease)) {
        return {
          conflict: true,
          conflictWith: lease.owner,
          existingLease: toSanitizedRecord(lease, lease.conflictWith),
        };
      }
    }
    return { conflict: false, conflictWith: null, existingLease: null };
  }

  /** Refreshes external providers first, then runs `checkConflict`. */
  async resolveConflict(input: LarkLeaseCheckInput): Promise<LarkLeaseCheckResult> {
    await this.refreshExternal();
    return this.checkConflict(input);
  }

  /** Returns sanitized `{ leases, conflicts }` with zero secrets. */
  diagnosticsSync(): LarkLeaseDiagnostics {
    const all = this.allLeases();
    const leases: LarkAppLeaseRecord[] = [];
    const conflicts: LarkLeaseConflict[] = [];

    for (const lease of all) {
      let conflictWith = lease.conflictWith;
      if (!conflictWith) {
        const other = all.find((candidate) => leasesCollide(lease, candidate));
        if (other) conflictWith = other.owner;
      }
      const record = toSanitizedRecord(lease, conflictWith);
      leases.push(record);
      if (conflictWith) {
        conflicts.push({
          owner: record.owner,
          profile: record.profile,
          appId: record.appId,
          identity: record.identity,
          eventKeys: [...record.eventKeys],
          conflictWith,
        });
      }
    }

    return { leases, conflicts };
  }

  async diagnostics(): Promise<LarkLeaseDiagnostics> {
    await this.refreshExternal();
    return this.diagnosticsSync();
  }
}

export interface CoreLarkLeaseProviderOptions {
  coreUrl: () => URL | string;
  fetchImpl?: typeof fetch;
  resolveProfileAppId?: (profile: string) => Promise<string>;
  timeoutMs?: number;
}

/**
 * Probes LoopX Core's `/api/chat/lark/connections` endpoint and translates enabled
 * bot connections into external `core-lark-bridge` leases for cross-stack conflict detection.
 */
export function createCoreLarkLeaseProvider(options: CoreLarkLeaseProviderOptions): LarkLeaseProvider {
  const fetchImpl = options.fetchImpl ?? fetch;
  const timeoutMs = options.timeoutMs ?? 2_000;

  return async () => {
    const base = typeof options.coreUrl === 'function' ? options.coreUrl() : options.coreUrl;
    const target = new URL('/api/chat/lark/connections', base);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    timer.unref();
    try {
      const response = await fetchImpl(target, {
        method: 'GET',
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!response.ok) return [];
      const payload = await response.json() as { connections?: unknown; data?: { connections?: unknown } };
      const rows = Array.isArray(payload?.connections)
        ? payload.connections
        : Array.isArray(payload?.data?.connections)
          ? payload.data.connections
          : [];
      const byKey = new Map<string, { profile: string; appId: string }>();

      for (const raw of rows) {
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
        const row = raw as Record<string, unknown>;
        if (row.enabled !== true) continue;
        const listenerStatus = typeof row.listener_status === 'string' ? row.listener_status.toLowerCase() : '';
        if (listenerStatus === 'disabled' || listenerStatus === 'stopped') continue;
        const rawRef = typeof row.app_ref === 'string' ? row.app_ref.trim() : '';
        const profile = rawRef === 'default' ? '' : rawRef;
        const rawAppId = typeof row.bot_app_id === 'string'
          ? row.bot_app_id.trim()
          : typeof row.app_id === 'string'
            ? row.app_id.trim()
            : '';
        let appId = rawAppId;
        if (!appId && options.resolveProfileAppId) {
          try {
            appId = (await options.resolveProfileAppId(profile)).trim();
          } catch {
            appId = '';
          }
        }
        const key = `${appId}\0${profile}`;
        if (!byKey.has(key)) {
          byKey.set(key, { profile, appId });
        }
      }

      const leases: LarkAppLeaseInput[] = [];
      for (const { profile, appId } of byKey.values()) {
        leases.push({
          owner: 'core-lark-bridge',
          profile,
          appId,
          identity: 'bot',
          eventKeys: ['im.message.receive_v1'],
          state: 'active',
        });
      }
      return leases;
    } catch {
      return [];
    } finally {
      clearTimeout(timer);
    }
  };
}

export interface LarkEventConsumerOptions {
  eventKey: string;
  identity: LarkEventIdentity;
  profile?: string;
  executable?: string;
  env?: NodeJS.ProcessEnv;
  /** Optional readiness/identity hook executed before preflight. */
  prepare?: () => Promise<{ ready: boolean; appId?: string }>;
  /** App ID known before preparation, enabling a same-App guard before any auth probe. */
  appId?: string;
  /** Optional shared lease registry for pre-spawn same-App conflict protection. */
  leaseRegistry?: LarkAppLeaseRegistry;
  /** Owner identifier registered in `leaseRegistry`. */
  owner?: string;
  /** Called whenever status or conflict metadata changes. */
  onStatus?: (status: LarkConsumerStatus, conflictWith: string | null) => void;
  /**
   * Handles one parsed NDJSON payload from stdout.
   * Return `true` if at least one domain event was recognized; return `false` to allow
   * structured error diagnostics on unrecognized error envelopes.
   */
  onEvent: (payload: Record<string, unknown>) => Promise<boolean> | boolean;
  preflightTimeoutMs?: number;
  killGraceMs?: number;
  /** Injectable timer scheduler for deterministic retry/backoff testing. */
  schedule?: (callback: () => void, delayMs: number) => () => void;
}

const asObject = (v: unknown): Record<string, any> => (v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {});

/**
 * Reusable supervisor for `lark-cli [--profile <p>] event consume <key> --as <bot|user> [--dry-run]`
 * with pre-spawn lease conflict guard, preflight validation, ready detection, typed failure
 * classification, exponential backoff, and SIGTERM -> SIGKILL teardown.
 */
export class LarkEventConsumer {
  private statusValue: LarkConsumerStatus = 'off';
  private conflictOwner: string | null = null;
  private child?: ChildProcess;
  private cancelRetry?: () => void;
  private attempts = 0;
  private stopped = false;
  private started = false;
  private closed?: Promise<void>;
  private processing: Promise<unknown> = Promise.resolve();
  private readonly retiring = new Set<Promise<void>>();
  private resolvedAppId = '';

  constructor(private readonly options: LarkEventConsumerOptions) {
    this.resolvedAppId = options.appId?.trim() ?? '';
  }

  get eventKey(): string {
    return this.options.eventKey;
  }

  get identity(): LarkEventIdentity {
    return this.options.identity;
  }

  get status(): LarkConsumerStatus {
    return this.statusValue;
  }

  get conflictWith(): string | null {
    return this.conflictOwner;
  }

  start(): void {
    if (this.started || this.stopped) return;
    this.started = true;
    try {
      larkProfileArgs(this.options.profile);
    } catch {
      this.set('error', null);
      return;
    }
    void this.connect();
  }

  private set(status: LarkConsumerStatus, conflictWith: string | null = this.conflictOwner): void {
    if (this.stopped) return;
    const nextConflict = status === 'busy-elsewhere' ? conflictWith : null;
    this.statusValue = status;
    this.conflictOwner = nextConflict;
    this.options.onStatus?.(status, nextConflict);
  }

  private updateLease(state: 'active' | 'conflict' | 'inactive', conflictWith: string | null = null): void {
    const registry = this.options.leaseRegistry;
    const owner = this.options.owner;
    if (!registry || !owner) return;
    if (state === 'inactive') {
      registry.releaseLease(owner, this.options.identity, this.options.eventKey);
      return;
    }
    registry.upsertLease({
      owner,
      profile: this.options.profile,
      appId: this.resolvedAppId,
      identity: this.options.identity,
      eventKeys: [this.options.eventKey],
      state,
      conflictWith,
    });
  }

  private retry(): void {
    if (this.stopped || this.cancelRetry) return;
    const delay = this.statusValue === 'busy-elsewhere' || this.statusValue === 'console-off'
      ? 600_000
      : this.statusValue === 'unavailable'
        ? 300_000
        : Math.min(300_000, 5000 * 2 ** Math.min(this.attempts++, 6));
    const schedule = this.options.schedule ?? ((callback, ms) => {
      const timer = setTimeout(callback, ms);
      timer.unref();
      return () => clearTimeout(timer);
    });
    this.cancelRetry = schedule(() => {
      this.cancelRetry = undefined;
      void this.connect();
    }, delay);
  }

  private async guardLease(): Promise<boolean> {
    if (!this.options.leaseRegistry || !this.options.owner || this.options.identity !== 'bot') return false;
    const check = await this.options.leaseRegistry.resolveConflict({
      owner: this.options.owner,
      profile: this.options.profile,
      appId: this.resolvedAppId,
      identity: this.options.identity,
    });
    if (this.stopped) return false;
    if (check.conflict) {
      this.updateLease('conflict', check.conflictWith);
      this.set('busy-elsewhere', check.conflictWith);
      this.retry();
      return true;
    }
    return false;
  }

  private async connect(): Promise<void> {
    if (this.stopped) return;
    this.set('connecting', null);

    // Profile-only matching works before auth; this also avoids any event spawn when a conflict is already known.
    if (await this.guardLease() || this.stopped) return;
    const checkedAppId = this.resolvedAppId;

    if (this.options.prepare) {
      let prep: { ready: boolean; appId?: string };
      try { prep = await this.options.prepare(); }
      catch {
        if (this.stopped) return;
        this.set('error', null);
        this.retry();
        return;
      }
      if (this.stopped) return;
      if (!prep.ready) {
        this.set('unavailable', null);
        this.retry();
        return;
      }
      this.resolvedAppId = (prep.appId ?? '').trim();
    }

    // If auth revealed an App ID, repeat the check because same-App matching is stronger than profile fallback.
    if (this.resolvedAppId !== checkedAppId && await this.guardLease()) return;

    if (!this.stopped) {
      this.launch(true);
    }
  }

  private launch(preflight: boolean): void {
    // Two owners can both pass the asynchronous preflight. Recheck synchronously after it so the
    // first live child to register is visible before the second one is spawned. No await here:
    // check -> upsert -> spawn is one atomic turn on the Node event loop.
    if (!preflight && this.options.identity === 'bot' && this.options.leaseRegistry && this.options.owner) {
      const check = this.options.leaseRegistry.checkConflict({
        owner: this.options.owner,
        profile: this.options.profile,
        appId: this.resolvedAppId,
        identity: this.options.identity,
      });
      if (check.conflict) {
        this.updateLease('conflict', check.conflictWith);
        this.set('busy-elsewhere', check.conflictWith);
        this.retry();
        return;
      }
    }
    const { executable, env } = larkProcessEnv({
      executable: this.options.executable,
      env: this.options.env,
    });
    const profileArgs = larkProfileArgs(this.options.profile);
    const args = [
      ...profileArgs,
      'event',
      'consume',
      this.options.eventKey,
      '--as',
      this.options.identity,
      ...(preflight ? ['--dry-run'] : []),
    ];
    if (!preflight) {
      this.updateLease('active', null);
    }
    const child = spawn(executable, args, {
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
      ...(preflight ? { timeout: this.options.preflightTimeoutMs ?? 20_000 } : {}),
    });
    this.child = child;
    let output = '';
    let diagnostics = '';
    let malformed = false;
    let finish!: () => void;
    this.closed = new Promise<void>((resolve) => {
      finish = resolve;
    });

    const diagnose = (text: string) => {
      if (/another event bus is already connected/i.test(text)) {
        this.set('busy-elsewhere', this.conflictOwner ?? 'external-event-bus');
        this.updateLease('conflict', this.conflictOwner ?? 'external-event-bus');
        child.kill('SIGTERM');
      } else if (/console_event_published[^\n]*(?:blocked|missing|not.ok)|event types not subscribed|subscribe.*event.*console/i.test(text)) {
        this.set('console-off', null);
      } else if (/not logged in|credentials.*(?:missing|unavailable)|login required/i.test(text)) {
        this.set('unavailable', null);
      } else if (!preflight && /\bready\b/i.test(text) && this.statusValue === 'connecting') {
        this.set('live', null);
      }
    };

    child.stderr!.on('data', (chunk) => {
      diagnostics = (diagnostics + String(chunk)).slice(-16_000);
      diagnose(diagnostics);
    });

    if (preflight) {
      child.stdout!.on('data', (chunk) => {
        output = (output + String(chunk)).slice(-128_000);
        diagnose(output);
      });
    } else {
      const lines = createInterface({ input: child.stdout!, crlfDelay: Infinity });
      lines.on('line', (line) => {
        if (this.stopped) return;
        if (!line.trimStart().startsWith('{')) {
          diagnose(line);
          return;
        }
        let parsed: Record<string, unknown>;
        try {
          const value = JSON.parse(line) as unknown;
          if (!value || typeof value !== 'object' || Array.isArray(value)) {
            malformed = true;
            this.set('error', null);
            return;
          }
          parsed = value as Record<string, unknown>;
        } catch {
          malformed = true;
          this.set('error', null);
          return;
        }
        this.processing = this.processing.catch(() => undefined).then(async () => {
          if (this.stopped) return;
          const handled = await this.options.onEvent(parsed);
          if (this.stopped) return;
          if (handled) {
            this.set('live', null);
            this.attempts = 0;
          } else if (parsed.error) {
            diagnose(JSON.stringify(parsed.error));
          }
        }).catch(() => {
          this.set('error', null);
        });
      });
    }

    child.on('error', (error) => {
      this.set((error as NodeJS.ErrnoException).code === 'ENOENT' ? 'unavailable' : 'error', null);
    });

    child.on('close', (code) => {
      this.child = undefined;
      finish();
      if (this.stopped) return;
      if (preflight && output.trimStart().startsWith('{')) {
        try {
          const decision = asObject(asObject(JSON.parse(output).data).decision);
          const conditions = Array.isArray(decision.preconditions) ? decision.preconditions : [];
          if (conditions.some((c: Record<string, unknown>) => c.name === 'console_event_published' && c.status !== 'ok')) {
            this.set('console-off', null);
          } else if (conditions.some((c: Record<string, unknown>) => c.name === 'credentials_available' && c.status !== 'ok')) {
            this.set('unavailable', null);
          } else if (code === 0 && decision.status === 'ready') {
            this.launch(false);
            return;
          } else {
            this.set('error', null);
          }
        } catch {
          this.set('error', null);
        }
      } else if (!['busy-elsewhere', 'console-off', 'unavailable'].includes(this.statusValue)) {
        this.set('error', null);
      }
      if (malformed && this.statusValue === 'live') {
        this.set('error', null);
      }
      if (!preflight && this.statusValue !== 'busy-elsewhere') {
        this.updateLease('inactive');
      }
      this.retry();
    });
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.cancelRetry?.();
    this.cancelRetry = undefined;
    this.updateLease('inactive');
    if (this.child) {
      const child = this.child;
      child.kill('SIGTERM');
      const timer = setTimeout(() => child.kill('SIGKILL'), this.options.killGraceMs ?? 2_000);
      timer.unref();
      const closed = (this.closed ?? Promise.resolve()).finally(() => {
        clearTimeout(timer);
        this.retiring.delete(closed);
      });
      this.retiring.add(closed);
    }
    this.statusValue = 'off';
    this.conflictOwner = null;
    await Promise.all([...this.retiring]);
    await this.processing;
  }
}
