import { HttpError } from '../../errors.js';
import type { ObservedHostSubagent } from '../../subagent-tool.js';
import type { AgentAdapter, SubagentObservation } from '../types.js';
import type { LoopxBinding } from './binding.js';
import { coreJson, CoreError } from './core.js';

export const MANAGED_SUBAGENT_ID_RE = /^[A-Za-z0-9._:-]{6,128}$/;
export const MAX_MANAGED_SUBAGENT_SESSIONS = 64;
const DEFAULT_CACHE_TTL_MS = 15_000;
const OBSERVATION_TIMEOUT_MS = 2_000;
const STALE_READ_TTL_MS = 15_000;
const MAX_INFLIGHT_READS = 128;

export interface ManagedUpstreamSessionMeta {
  upstreamSessionId: string;
  coreSessionId: string;
  goalId: string | null;
  managedAgentId: string | null;
  executorEndpointId: string | null;
  adapterKind: string | null;
}

export interface ManagedSessionSubagentsMeta {
  goalId: string | null;
  managedAgentId: string | null;
}

export interface ManagedSessionSubagentsResponse {
  bySession: Record<string, ObservedHostSubagent[]>;
  observedSessionIds: string[];
  sessionMeta: Record<string, ManagedSessionSubagentsMeta>;
  complete?: boolean;
}

export interface ManagedSubagentHistoryResponse {
  threadId: string;
  parentTitle: string;
  conversationId: string;
  subagent: ObservedHostSubagent;
  events: unknown[];
  truncated: boolean;
  unavailable?: string;
}

interface AttachedSessionsPayload {
  managed_upstream_sessions?: Array<{
    session_id?: unknown;
    core_session_id?: unknown;
    goal_id?: unknown;
    managed_agent_id?: unknown;
    executor_endpoint_id?: unknown;
    adapter_kind?: unknown;
  }>;
  managed_upstream_complete?: unknown;
}

interface ObservationRead {
  key: string;
  adapter: AgentAdapter;
  upstreamSessionId: string;
  cwd: string;
  result?: SubagentObservation | null;
  finished?: number;
  listeners: Set<() => void>;
}

export function isValidManagedSubagentId(value: unknown): value is string {
  return (
    typeof value === 'string'
    && value.length > 0
    && value !== '.'
    && value !== '..'
    && !value.includes('..')
    && !/[\\/\0]/.test(value)
    && MANAGED_SUBAGENT_ID_RE.test(value)
  );
}

function mapRuntimeToken(value: string | null | undefined): 'agy' | 'codex' | null {
  const normalized = (value ?? '').trim().toLowerCase();
  if (normalized === 'agy' || normalized === 'agy-cli' || normalized === 'antigravity') return 'agy';
  if (normalized === 'codex' || normalized === 'codex-cli') return 'codex';
  return null;
}

function resolveOarHost(meta: { executorEndpointId?: string | null; managedAgentId?: string | null }): 'agy' | 'codex' | null {
  const endpoint = (meta.executorEndpointId ?? '').trim();
  if (endpoint) return mapRuntimeToken(endpoint);
  return mapRuntimeToken(meta.managedAgentId);
}

/** Strictly map Core managed session metadata to a daemon async-subagent adapter ID. */
export function daemonSubagentAdapterId(
  meta: { managedAgentId?: string | null; executorEndpointId?: string | null; adapterKind?: string | null },
): 'agy' | 'codex' | null {
  const adapterKind = (meta.adapterKind ?? '').trim().toLowerCase();
  if (adapterKind) {
    if (adapterKind === 'antigravity_ls' || adapterKind === 'antigravity' || adapterKind === 'agy' || adapterKind === 'agy-cli') {
      return 'agy';
    }
    if (adapterKind === 'codex_app_server' || adapterKind === 'codex' || adapterKind === 'codex-cli') {
      return 'codex';
    }
    if (adapterKind === 'oar_runtime') {
      return resolveOarHost(meta);
    }
    return null;
  }
  return resolveOarHost(meta);
}

function cleanOptionalText(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed || null;
}

function parseUpstreamRows(payload: AttachedSessionsPayload): Map<string, ManagedUpstreamSessionMeta> {
  const out = new Map<string, ManagedUpstreamSessionMeta>();
  const rows = payload.managed_upstream_sessions;
  if (!Array.isArray(rows)) return out;
  for (const row of rows) {
    if (!row || typeof row !== 'object') continue;
    const upstreamSessionId = cleanOptionalText(row.session_id);
    const coreSessionId = cleanOptionalText(row.core_session_id);
    if (!upstreamSessionId || !coreSessionId || !isValidManagedSubagentId(coreSessionId)) continue;
    out.set(coreSessionId, {
      upstreamSessionId,
      coreSessionId,
      goalId: cleanOptionalText(row.goal_id),
      managedAgentId: cleanOptionalText(row.managed_agent_id),
      executorEndpointId: cleanOptionalText(row.executor_endpoint_id),
      adapterKind: cleanOptionalText(row.adapter_kind),
    });
  }
  return out;
}

export interface ManagedSubagentsOptions {
  core: URL;
  adapters: Map<string, AgentAdapter>;
  bindings?: () => Array<[string, LoopxBinding]>;
  cacheTtlMs?: number;
  observationTimeoutMs?: number;
  fallbackCwd?: () => string;
}

/**
 * Read-only bridge exposing daemon-observed native host subagents (e.g. Antigravity)
 * for Core-owned `managed_runtime` sessions without duplicating transcript parsing.
 */
export class ManagedSessionSubagents {
  private readonly cacheTtlMs: number;
  private readonly observationTimeoutMs: number;
  private readonly fallbackCwd: () => string;
  private cache: {
    fetchedAt: number;
    sessions: Map<string, ManagedUpstreamSessionMeta>;
  } | null = null;
  private readonly checkedMissing = new Map<string, number>();
  private inFlightMeta: Promise<{ sessions: Map<string, ManagedUpstreamSessionMeta>; complete: boolean }> | null = null;
  private readonly reads = new Map<string, ObservationRead>();

  constructor(private readonly opts: ManagedSubagentsOptions) {
    this.cacheTtlMs = opts.cacheTtlMs ?? DEFAULT_CACHE_TTL_MS;
    this.observationTimeoutMs = opts.observationTimeoutMs ?? OBSERVATION_TIMEOUT_MS;
    this.fallbackCwd = opts.fallbackCwd ?? (() => process.cwd());
  }

  private mapCoreError(err: unknown): HttpError {
    const status = err instanceof CoreError && err.status === 503 ? 503 : 502;
    const message = err instanceof Error && err.message ? err.message : 'LoopX Core unavailable';
    return new HttpError(status, message, { code: 'loopx_core_unavailable' });
  }

  private pruneCheckedMissing(now = Date.now()): void {
    for (const [id, expiresAt] of this.checkedMissing) {
      if (expiresAt <= now) this.checkedMissing.delete(id);
    }
  }

  private isCheckedMissing(id: string, now = Date.now()): boolean {
    const expiresAt = this.checkedMissing.get(id);
    if (expiresAt === undefined) return false;
    if (expiresAt <= now) {
      this.checkedMissing.delete(id);
      return false;
    }
    return true;
  }

  private async fetchMetadata(
    force = false,
  ): Promise<{ sessions: Map<string, ManagedUpstreamSessionMeta>; complete: boolean; fromCache: boolean }> {
    const now = Date.now();
    if (!force && this.cache && now - this.cache.fetchedAt < this.cacheTtlMs) {
      return { sessions: this.cache.sessions, complete: true, fromCache: true };
    }
    if (!this.inFlightMeta) {
      this.inFlightMeta = coreJson<AttachedSessionsPayload>('/api/attached-sessions', {}, this.opts.core)
        .then((payload) => {
          const parsed = parseUpstreamRows(payload ?? {});
          const complete = payload?.managed_upstream_complete !== false && Array.isArray(payload?.managed_upstream_sessions);
          // Never cache incomplete scans as authoritative.
          if (complete) {
            const completedAt = Date.now();
            this.cache = { fetchedAt: completedAt, sessions: parsed };
            for (const id of parsed.keys()) this.checkedMissing.delete(id);
            this.pruneCheckedMissing(completedAt);
          }
          return { sessions: parsed, complete };
        })
        .finally(() => {
          this.inFlightMeta = null;
        });
    }
    const result = await this.inFlightMeta;
    return { ...result, fromCache: false };
  }

  private recordCheckedMissing(
    fetched: { sessions: Map<string, ManagedUpstreamSessionMeta>; complete: boolean; fromCache: boolean },
    ids: readonly string[] | undefined,
  ): void {
    if (fetched.fromCache || !fetched.complete || !ids) return;
    const now = Date.now();
    this.pruneCheckedMissing(now);
    const expiresAt = now + this.cacheTtlMs;
    for (const id of ids) {
      if (fetched.sessions.has(id)) {
        this.checkedMissing.delete(id);
        continue;
      }
      if (!this.checkedMissing.has(id) && this.checkedMissing.size >= 1024) continue;
      this.checkedMissing.set(id, expiresAt);
    }
  }

  private resolveWorkspaceCwd(meta: ManagedUpstreamSessionMeta): string {
    const entries = this.opts.bindings?.() ?? [];
    for (const [, binding] of entries) {
      const boundSession = binding.managedLaunch?.sessionId ?? binding.handoff?.sessionId;
      if (boundSession === meta.coreSessionId && binding.workspace) return binding.workspace;
    }
    if (meta.goalId) {
      for (const [, binding] of entries) {
        if (binding.goalId === meta.goalId && binding.workspace) return binding.workspace;
      }
    }
    return this.fallbackCwd();
  }

  private observeOne(meta: ManagedUpstreamSessionMeta, adapter: AgentAdapter, cwd: string): ObservationRead | null {
    if (!adapter.observeSubagents) return null;
    const key = meta.coreSessionId;
    const current = this.reads.get(key);
    if (
      current
      && current.adapter === adapter
      && current.upstreamSessionId === meta.upstreamSessionId
      && current.cwd === cwd
    ) {
      return current;
    }
    if (this.reads.size >= MAX_INFLIGHT_READS && !current) return null;
    const read: ObservationRead = {
      key,
      adapter,
      upstreamSessionId: meta.upstreamSessionId,
      cwd,
      listeners: new Set(),
    };
    this.reads.set(key, read);
    const finish = (result: SubagentObservation | null) => {
      read.result = result;
      read.finished = Date.now();
      for (const notify of read.listeners) notify();
      read.listeners.clear();
    };
    const observe = adapter.observeSubagents.bind(adapter);
    void Promise.resolve()
      .then(() => observe(meta.upstreamSessionId, cwd))
      .then(finish, () => finish(null));
    return read;
  }

  async list(rawSessionIds?: readonly string[]): Promise<ManagedSessionSubagentsResponse> {
    const empty: ManagedSessionSubagentsResponse = { bySession: {}, observedSessionIds: [], sessionMeta: {}, complete: true };
    let requestedIds: string[] | undefined;
    if (rawSessionIds !== undefined) {
      const seen = new Set<string>();
      requestedIds = [];
      for (const id of rawSessionIds) {
        const trimmed = id.trim();
        if (!trimmed) continue;
        if (!isValidManagedSubagentId(trimmed)) {
          throw new HttpError(400, 'invalid managed session id');
        }
        if (seen.has(trimmed)) continue;
        seen.add(trimmed);
        requestedIds.push(trimmed);
        if (requestedIds.length >= MAX_MANAGED_SUBAGENT_SESSIONS) break;
      }
      if (requestedIds.length === 0) return empty;
    }

    let fetched: { sessions: Map<string, ManagedUpstreamSessionMeta>; complete: boolean; fromCache: boolean };
    try {
      fetched = await this.fetchMetadata(false);
      // Force one refresh on uncached misses so newly attached sessions show up immediately,
      // while genuinely nonexistent IDs recorded in checkedMissing stay negative-cached within TTL.
      const missingFromCache = fetched.fromCache
        && requestedIds !== undefined
        && requestedIds.some(id => !fetched.sessions.has(id) && !this.isCheckedMissing(id));
      if (missingFromCache) {
        fetched = await this.fetchMetadata(true);
      }
      this.recordCheckedMissing(fetched, requestedIds);
    } catch (err) {
      // Never mask upstream failures with an expired cache marked complete or a 200 empty payload.
      throw this.mapCoreError(err);
    }
    const sessions = fetched.sessions;
    if (!fetched.complete && (requestedIds === undefined || requestedIds.some(id => !sessions.has(id)))) {
      throw new HttpError(503, 'LoopX Core session scan incomplete');
    }

    const selected = requestedIds
      ? requestedIds.map(id => sessions.get(id)).filter((row): row is ManagedUpstreamSessionMeta => Boolean(row))
      : [...sessions.values()].slice(0, MAX_MANAGED_SUBAGENT_SESSIONS);

    const cutoff = Date.now() - STALE_READ_TTL_MS;
    for (const [key, read] of this.reads) {
      if (read.finished !== undefined && read.finished < cutoff) this.reads.delete(key);
    }

    const sessionMeta: Record<string, ManagedSessionSubagentsMeta> = {};
    const reads: Array<{ meta: ManagedUpstreamSessionMeta; read: ObservationRead }> = [];
    let observationComplete = true;
    for (const meta of selected) {
      sessionMeta[meta.coreSessionId] = { goalId: meta.goalId, managedAgentId: meta.managedAgentId };
      if (!isValidManagedSubagentId(meta.upstreamSessionId)) continue;
      const adapterId = daemonSubagentAdapterId(meta);
      const adapter = adapterId ? this.opts.adapters.get(adapterId) : undefined;
      if (!adapter?.observeSubagents) continue;
      const cwd = this.resolveWorkspaceCwd(meta);
      const read = this.observeOne(meta, adapter, cwd);
      if (read) reads.push({ meta, read });
      else observationComplete = false;
    }

    const pending = reads.filter(item => item.read.result === undefined);
    if (pending.length > 0) {
      await new Promise<void>(resolve => {
        let remaining = pending.length;
        const finish = () => {
          clearTimeout(timer);
          for (const item of pending) item.read.listeners.delete(done);
          resolve();
        };
        const done = () => {
          if (--remaining === 0) finish();
        };
        const timer = setTimeout(finish, this.observationTimeoutMs);
        for (const item of pending) item.read.listeners.add(done);
      });
    }

    const bySession: Record<string, ObservedHostSubagent[]> = {};
    const observedSessionIds: string[] = [];
    for (const { meta, read } of reads) {
      if (read.result === undefined) {
        observationComplete = false;
        continue;
      }
      if (this.reads.get(read.key) === read) this.reads.delete(read.key);
      if (!read.result) {
        observationComplete = false;
        continue;
      }
      if (read.result.complete || read.result.rows.length > 0) {
        bySession[meta.coreSessionId] = read.result.rows;
      }
      if (read.result.complete) {
        observedSessionIds.push(meta.coreSessionId);
      } else {
        observationComplete = false;
      }
    }
    return {
      bySession,
      observedSessionIds,
      sessionMeta,
      complete: fetched.complete && observationComplete,
    };
  }

  async history(coreSessionId: string, conversationId: string): Promise<ManagedSubagentHistoryResponse> {
    if (!isValidManagedSubagentId(coreSessionId)) {
      throw new HttpError(400, 'invalid managed session id');
    }
    if (!isValidManagedSubagentId(conversationId)) {
      throw new HttpError(400, 'invalid subagent conversation id');
    }

    let fetched: { sessions: Map<string, ManagedUpstreamSessionMeta>; complete: boolean; fromCache: boolean };
    try {
      fetched = await this.fetchMetadata(false);
    } catch (err) {
      throw this.mapCoreError(err);
    }

    let meta = fetched.sessions.get(coreSessionId);
    if (!meta && (fetched.fromCache || !fetched.complete)) {
      try {
        fetched = await this.fetchMetadata(true);
      } catch (err) {
        throw this.mapCoreError(err);
      }
      meta = fetched.sessions.get(coreSessionId);
    }
    this.recordCheckedMissing(fetched, [coreSessionId]);
    if (!meta) {
      if (!fetched.complete) {
        throw new HttpError(503, 'LoopX Core session scan incomplete');
      }
      throw new HttpError(404, 'managed session not found');
    }
    if (!isValidManagedSubagentId(meta.upstreamSessionId)) {
      throw new HttpError(404, 'invalid upstream session for managed session');
    }

    const adapterId = daemonSubagentAdapterId(meta);
    const adapter = adapterId ? this.opts.adapters.get(adapterId) : undefined;
    if (!adapter?.observeSubagents) {
      throw new HttpError(404, 'subagent host not supported for managed session');
    }

    const cwd = this.resolveWorkspaceCwd(meta);
    let subagent: ObservedHostSubagent | null = null;
    if (adapter.findSubagent) {
      subagent = await adapter.findSubagent(meta.upstreamSessionId, cwd, conversationId);
    } else {
      const observed = await adapter.observeSubagents(meta.upstreamSessionId, cwd);
      subagent = observed.rows.find(row => row.conversationId === conversationId) ?? null;
    }
    if (!subagent) {
      throw new HttpError(404, 'subagent not found for managed session');
    }

    if (!adapter.readSubagentHistory) {
      return {
        threadId: coreSessionId,
        parentTitle: meta.managedAgentId ?? coreSessionId,
        conversationId,
        subagent,
        events: [],
        truncated: false,
        unavailable: 'unsupported_host',
      };
    }

    const result = await adapter.readSubagentHistory(conversationId, cwd, {
      threadId: coreSessionId,
      running: subagent.status === 'running',
      parentSessionId: meta.upstreamSessionId,
    });
    return {
      threadId: coreSessionId,
      parentTitle: meta.managedAgentId ?? coreSessionId,
      conversationId,
      subagent,
      events: result.events,
      truncated: result.truncated,
      ...(result.unavailable ? { unavailable: result.unavailable } : {}),
    };
  }
}
