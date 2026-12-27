import { loopDefault, type LoopSettings } from './launch';
import { t } from '../i18n';
import { callBridge } from './lark-bridge';
import { applyMachineNamespace, managerRuntimeProfile, parseChatAdapters } from './manager';

export interface ModelChoice { endpoint: string; model: string; effort: string }
export const stewardDefaultsChanged = 'loopx:steward-defaults-changed';

export interface StewardDefaultsChangedDetail {
  hostId: string | null;
  choice: ModelChoice;
}

const BRIDGE_MODELS_CACHE_TTL_MS = 5 * 60 * 1000;
const BRIDGE_MODELS_CACHE_MAX_ENTRIES = 32;
const STEWARD_MODEL_CACHE_TTL_MS = 20 * 1000;
const STEWARD_MODEL_CACHE_MAX_ENTRIES = 16;

export interface BridgeModelRow {
  value: string;
  label: string;
  efforts: string[];
}

export interface StewardModelSnapshot {
  config: StewardDefaults;
  revision: string;
  hostId: string | null;
  stored: boolean;
  catalog: StewardExecutorCatalog;
  loop?: ReturnType<typeof loopDefault>;
}

interface CacheEntry<T> {
  storedAt: number;
  value: T;
}

interface InflightEntry<T> {
  controller: AbortController;
  promise: Promise<T>;
  waiters: number;
  generation: number;
  seq: number;
}

let cacheGeneration = 0;
const bridgeModelsCache = new Map<string, CacheEntry<BridgeModelRow[]>>();
const bridgeModelsInflight = new Map<string, InflightEntry<BridgeModelRow[]>>();
const bridgeModelsSeq = new Map<string, number>();

const stewardModelCache = new Map<string, CacheEntry<StewardModelSnapshot>>();
const stewardModelInflight = new Map<string, InflightEntry<StewardModelSnapshot>>();
const stewardModelSeq = new Map<string, number>();

function bridgeModelsKey(token: string | undefined, hostId: string | null, endpoint: string, projectRef: string | undefined): string {
  return JSON.stringify([hostId ?? '', token ?? '', projectRef ?? '', endpoint]);
}

function stewardModelKey(token: string | undefined, hostId: string | null): string {
  return JSON.stringify([hostId ?? '', token ?? '']);
}

function cloneModelRows(rows: BridgeModelRow[]): BridgeModelRow[] {
  return rows.map(row => ({ value: row.value, label: row.label, efforts: [...row.efforts] }));
}

function cloneStewardSnapshot(snapshot: StewardModelSnapshot): StewardModelSnapshot {
  const endpointModels = snapshot.config.endpoint_models
    ? Object.fromEntries(Object.entries(snapshot.config.endpoint_models).map(([k, v]) => [k, { ...v }]))
    : undefined;
  return {
    ...snapshot,
    config: {
      ...snapshot.config,
      ...(snapshot.config.eligible_endpoints ? { eligible_endpoints: [...snapshot.config.eligible_endpoints] } : {}),
      ...(endpointModels ? { endpoint_models: endpointModels } : {}),
    },
    catalog: {
      endpointOptions: [...snapshot.catalog.endpointOptions],
      policyOptions: [...snapshot.catalog.policyOptions],
    },
  };
}

function readBoundedCache<T>(map: Map<string, CacheEntry<T>>, key: string, ttlMs: number): CacheEntry<T> | null {
  const entry = map.get(key);
  if (!entry) return null;
  if (Date.now() - entry.storedAt >= ttlMs) {
    map.delete(key);
    return null;
  }
  map.delete(key);
  map.set(key, entry);
  return entry;
}

function writeBoundedCache<T>(map: Map<string, CacheEntry<T>>, key: string, value: T, maxEntries: number): void {
  map.delete(key);
  map.set(key, { storedAt: Date.now(), value });
  while (map.size > maxEntries) {
    const oldest = map.keys().next().value;
    if (oldest === undefined) break;
    map.delete(oldest);
  }
}

function abortError(reason: unknown): Error {
  if (reason instanceof Error) return reason;
  if (typeof DOMException === 'function') return new DOMException('The operation was aborted.', 'AbortError');
  const error = new Error('The operation was aborted.');
  error.name = 'AbortError';
  return error;
}

function joinInflight<T>(
  entry: InflightEntry<T>,
  signal: AbortSignal | undefined,
  clone: (value: T) => T,
  onLastAbort: () => void,
): Promise<T> {
  if (signal?.aborted) return Promise.reject(abortError(signal.reason));
  entry.waiters += 1;
  let settled = false;
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => {
      if (settled) return;
      settled = true;
      entry.waiters -= 1;
      if (entry.waiters <= 0) {
        onLastAbort();
        entry.controller.abort(signal?.reason);
      }
      reject(abortError(signal?.reason));
    };
    signal?.addEventListener('abort', onAbort, { once: true });
    entry.promise.then(
      value => {
        if (settled) return;
        settled = true;
        signal?.removeEventListener('abort', onAbort);
        entry.waiters -= 1;
        resolve(clone(value));
      },
      err => {
        if (settled) return;
        settled = true;
        signal?.removeEventListener('abort', onAbort);
        entry.waiters -= 1;
        reject(err);
      },
    );
  });
}

/** Invalidate cached steward machine defaults for one host (or all hosts when omitted). */
export function invalidateStewardModelCache(hostId?: string | null): void {
  if (hostId === undefined) {
    stewardModelCache.clear();
    stewardModelInflight.clear();
    stewardModelSeq.clear();
    return;
  }
  const normalized = hostId ?? '';
  for (const key of [...stewardModelCache.keys()]) {
    try {
      const parsed = JSON.parse(key) as [string, string];
      if (parsed[0] === normalized) stewardModelCache.delete(key);
    } catch { stewardModelCache.delete(key); }
  }
  for (const key of [...stewardModelInflight.keys()]) {
    try {
      const parsed = JSON.parse(key) as [string, string];
      if (parsed[0] === normalized) stewardModelInflight.delete(key);
    } catch { stewardModelInflight.delete(key); }
  }
  for (const key of [...stewardModelSeq.keys()]) {
    try {
      const parsed = JSON.parse(key) as [string, string];
      if (parsed[0] === normalized) stewardModelSeq.set(key, (stewardModelSeq.get(key) ?? 0) + 1);
    } catch { stewardModelSeq.delete(key); }
  }
}

/** Clear all module-level executor and model-catalog caches (used by tests). */
export function clearExecutorModelCaches(): void {
  cacheGeneration += 1;
  bridgeModelsCache.clear();
  bridgeModelsInflight.clear();
  bridgeModelsSeq.clear();
  stewardModelCache.clear();
  stewardModelInflight.clear();
  stewardModelSeq.clear();
}

export function peekStewardModel(token: string | undefined, hostId: string | null): {
  snapshot: StewardModelSnapshot;
  storedAt: number;
} | null {
  const entry = readBoundedCache(stewardModelCache, stewardModelKey(token, hostId), STEWARD_MODEL_CACHE_TTL_MS);
  return entry ? { snapshot: cloneStewardSnapshot(entry.value), storedAt: entry.storedAt } : null;
}

export function peekBridgeModels(
  token: string | undefined,
  hostId: string | null,
  endpoint: string,
  projectRef: string | undefined,
): BridgeModelRow[] | null {
  const entry = readBoundedCache(bridgeModelsCache, bridgeModelsKey(token, hostId, endpoint, projectRef), BRIDGE_MODELS_CACHE_TTL_MS);
  return entry ? cloneModelRows(entry.value) : null;
}

export function notifyStewardDefaultsChanged(hostId: string | null, choice: ModelChoice): void {
  invalidateStewardModelCache(hostId);
  if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
  const detail: StewardDefaultsChangedDetail = { hostId, choice };
  const event = typeof CustomEvent === 'function'
    ? new CustomEvent<StewardDefaultsChangedDetail>(stewardDefaultsChanged, { detail })
    : Object.assign(new Event(stewardDefaultsChanged), { detail });
  window.dispatchEvent(event);
  // Cross-tab invalidation only; never store credentials or sensitive config.
  try {
    window.localStorage?.setItem(stewardDefaultsChanged, JSON.stringify({ ...detail, at: Date.now() }));
  } catch { /* recheck on open */ }
}

export function parseStewardDefaultsChangedDetail(raw: unknown): StewardDefaultsChangedDetail | null {
  if (!raw || typeof raw !== 'object') return null;
  const row = raw as Record<string, unknown>;
  const hostId = row.hostId === null || row.hostId === undefined
    ? null
    : typeof row.hostId === 'string' && row.hostId.trim() ? row.hostId : undefined;
  if (hostId === undefined || !row.choice || typeof row.choice !== 'object') return null;
  const choice = row.choice as Record<string, unknown>;
  const endpoint = typeof choice.endpoint === 'string' ? choice.endpoint.trim() : '';
  const model = typeof choice.model === 'string' ? choice.model.trim() : '';
  const effort = typeof choice.effort === 'string' ? choice.effort.trim() : '';
  if (!endpoint) return null;
  return { hostId, choice: { endpoint, model, effort } };
}

export function parseStewardDefaultsChangedStorage(raw: string | null): StewardDefaultsChangedDetail | null {
  if (!raw) return null;
  try { return parseStewardDefaultsChangedDetail(JSON.parse(raw)); }
  catch { return null; }
}
interface StewardDefaults {
  schema_version: string;
  executor_endpoint: string;
  executor_model?: string | null;
  executor_reasoning_effort?: string | null;
  selection_policy?: string;
  eligible_endpoints?: string[];
  endpoint_models?: Record<string, { model: string; reasoning_effort: string }>;
}

export const STEWARD_EXECUTOR_SCHEMA_V1 = 'steward_executor_machine_defaults_v1';

/** The editor and the writer must agree on when the selection policy can be read or written. */
export function stewardPolicyEditable(config: { schema_version?: string } | undefined | null): boolean {
  return config?.schema_version === STEWARD_EXECUTOR_SCHEMA_V1;
}

export type ExecutorStatus = 'available' | 'restricted' | 'uninstalled' | 'unconfigured' | 'unavailable';

export interface ExecutorOption {
  value: string;
  label: string;
  status: ExecutorStatus;
  available: boolean;
  unavailableReason: string | null;
  executable: string | null;
  environmentVariable: string | null;
  /** OAR runtimes: installed, but ordinary Chat stays fail-closed; managed Goal sessions only. */
  managedGoalOnly: boolean;
}

/** Classify one capabilities row from its readiness fields, never from agent names. */
export function executorStatus(row: { available?: boolean; unavailable_reason?: string | null }): ExecutorStatus {
  if (row.available === true) return 'available';
  if (row.unavailable_reason === 'oar_read_only_unavailable') return 'restricted';
  if (row.unavailable_reason === 'executable_not_found') return 'uninstalled';
  if (row.unavailable_reason === 'api_key_not_set') return 'unconfigured';
  return 'unavailable';
}

/** Mirror the core steward_executor namespace contract for client-side save gating. */
export function validateStewardPool(pool: string[], endpoint: string, policy: string): string | null {
  if (policy !== 'flexible') return null;
  if (!pool.length) return 'poolEmpty';
  if (!pool.includes(endpoint)) return 'poolMissingPrimary';
  return null;
}

export interface StewardExecutorCatalog {
  endpointOptions: string[];
  policyOptions: string[];
}

/** Extract the executor vocabulary and selection policies Core publishes for the steward namespace. */
export function stewardExecutorCatalog(data: {
  capability_catalog?: { capabilities?: { machine_namespace?: unknown; configuration_editor?: { fields?: { key?: unknown; options?: unknown }[] } }[] } | null;
}): StewardExecutorCatalog {
  const cap = (data.capability_catalog?.capabilities ?? []).find(row => row?.machine_namespace === 'steward_executor');
  const options = (key: string) => {
    const field = (cap?.configuration_editor?.fields ?? []).find(f => f?.key === key);
    return Array.isArray(field?.options) ? field.options.filter((x): x is string => typeof x === 'string') : [];
  };
  return { endpointOptions: options('executor_endpoint'), policyOptions: options('selection_policy') };
}

export async function bridgeExecutorOptions(
  token: string | undefined, hostId: string | null, signal: AbortSignal, steward = false,
): Promise<ExecutorOption[]> {
  const caps = await callBridge<{ adapters: unknown; manager?: unknown }>(token, '/api/chat/capabilities', { signal }, hostId);
  return parseChatAdapters(caps.adapters, steward ? managerRuntimeProfile(caps.manager) : null).map(row => ({
    value: row.agentId,
    label: row.displayName,
    status: executorStatus({ available: row.available, unavailable_reason: row.unavailableReason }),
    available: row.available,
    unavailableReason: row.unavailableReason,
    executable: row.executable,
    environmentVariable: row.environmentVariable ?? null,
    managedGoalOnly: !!row.managedGoalOnly,
  }));
}

/** The machine-default vocabulary Core accepts for the steward namespace; empty when unpublished. */
export async function readStewardExecutorCatalog(token: string | undefined, hostId: string | null, signal?: AbortSignal): Promise<StewardExecutorCatalog> {
  try {
    const data = await callBridge<{
      capability_catalog?: { capabilities?: { machine_namespace?: unknown; configuration_editor?: { fields?: { key?: unknown; options?: unknown }[] } }[] };
    }>(token, '/api/chat/machine-configuration', { signal }, hostId);
    return stewardExecutorCatalog(data);
  } catch {
    return { endpointOptions: [], policyOptions: [] };
  }
}

export async function readStewardModel(
  token: string | undefined,
  hostId: string | null,
  signal?: AbortSignal,
  options?: { forceRefresh?: boolean },
): Promise<StewardModelSnapshot> {
  const forceRefresh = options?.forceRefresh === true;
  const key = stewardModelKey(token, hostId);
  if (!forceRefresh) {
    const cached = readBoundedCache(stewardModelCache, key, STEWARD_MODEL_CACHE_TTL_MS);
    if (cached) return cloneStewardSnapshot(cached.value);
    const existing = stewardModelInflight.get(key);
    if (existing) {
      return joinInflight(existing, signal, cloneStewardSnapshot, () => {
        if (stewardModelInflight.get(key) === existing) stewardModelInflight.delete(key);
      });
    }
  }
  const controller = new AbortController();
  const generation = cacheGeneration;
  const seq = (stewardModelSeq.get(key) ?? 0) + 1;
  stewardModelSeq.set(key, seq);
  const promise = (async (): Promise<StewardModelSnapshot> => {
    const data = await callBridge<{
      revision: string;
      machine_configuration?: { namespaces?: { steward_executor?: StewardDefaults } };
      namespace_catalog?: { namespaces?: { namespace: string; configuration_template: StewardDefaults }[] };
      status?: string;
      capability_catalog?: { capabilities?: { machine_namespace?: unknown; configuration_editor?: { fields?: { key?: unknown; options?: unknown }[] } }[] };
    } & LoopSettings>(token, '/api/chat/machine-configuration', { signal: controller.signal }, hostId);
    const stored = data.machine_configuration?.namespaces?.steward_executor;
    const config = stored ?? data.namespace_catalog?.namespaces?.find(row => row.namespace === 'steward_executor')?.configuration_template;
    if (!data.revision || data.status === 'invalid' || !config?.executor_endpoint) throw new Error(t('loopx.bridge.modelStale'));
    const snapshot: StewardModelSnapshot = {
      config,
      revision: data.revision,
      hostId,
      stored: !!stored,
      catalog: stewardExecutorCatalog(data),
      ...(hostId ? {} : { loop: loopDefault(data) }),
    };
    if (cacheGeneration === generation && stewardModelSeq.get(key) === seq) {
      writeBoundedCache(stewardModelCache, key, cloneStewardSnapshot(snapshot), STEWARD_MODEL_CACHE_MAX_ENTRIES);
    }
    return snapshot;
  })();
  const entry: InflightEntry<StewardModelSnapshot> = { controller, promise, waiters: 0, generation, seq };
  stewardModelInflight.set(key, entry);
  promise.finally(() => {
    if (stewardModelInflight.get(key) === entry) stewardModelInflight.delete(key);
  }).catch(() => undefined);
  return joinInflight(entry, signal, cloneStewardSnapshot, () => {
    if (stewardModelInflight.get(key) === entry) stewardModelInflight.delete(key);
  });
}

export async function saveStewardModel(
  token: string | undefined,
  source: StewardModelSnapshot,
  choice: ModelChoice,
  policy?: { selection_policy?: string; eligible_endpoints?: string[] },
  signal?: AbortSignal,
) {
  const { config, hostId } = source;
  const { endpoint, model, effort } = choice;
  const next = { ...config, executor_endpoint: endpoint, executor_model: model, executor_reasoning_effort: effort };
  // Same gate as the editor: a v0 record cannot carry the policy fields, so a
  // requested policy is dropped here instead of silently losing it on save.
  const requestedPolicy = stewardPolicyEditable(config) && policy ? {
    selection_policy: policy.selection_policy ?? config.selection_policy ?? 'preferred',
    eligible_endpoints: policy.eligible_endpoints ?? [],
  } : null;
  if (stewardPolicyEditable(config)) {
    next.endpoint_models = { ...config.endpoint_models, [endpoint]: { model, reasoning_effort: effort } };
    if (requestedPolicy) {
      next.selection_policy = requestedPolicy.selection_policy;
      next.eligible_endpoints = [...requestedPolicy.eligible_endpoints];
    }
  }
  const transaction = await applyMachineNamespace(token, 'steward_executor', next, signal, source);
  invalidateStewardModelCache(hostId);
  if (!transaction) throw new Error(t('loopx.bridge.modelStale'));
  signal?.throwIfAborted();
  const after = await readStewardModel(token, hostId, signal, { forceRefresh: true });
  if (!after.stored || after.config.executor_endpoint !== endpoint || after.config.executor_model !== model
      || after.config.executor_reasoning_effort !== effort) throw new Error(t('loopx.bridge.modelStale'));
  // Verify the policy and pool too: a write that landed between apply and this
  // readback must surface as stale, not as a silently reverted selection.
  if (requestedPolicy && (after.config.selection_policy !== requestedPolicy.selection_policy
      || JSON.stringify(after.config.eligible_endpoints ?? []) !== JSON.stringify(requestedPolicy.eligible_endpoints)))
    throw new Error(t('loopx.bridge.modelStale'));
  return after;
}

export async function bridgeModels(
  token: string | undefined,
  hostId: string | null,
  endpoint: string,
  projectRef: string | undefined,
  signal: AbortSignal,
  options?: { forceRefresh?: boolean },
): Promise<BridgeModelRow[]> {
  const forceRefresh = options?.forceRefresh === true;
  const key = bridgeModelsKey(token, hostId, endpoint, projectRef);
  if (!forceRefresh) {
    const cached = readBoundedCache(bridgeModelsCache, key, BRIDGE_MODELS_CACHE_TTL_MS);
    if (cached) return cloneModelRows(cached.value);
    const existing = bridgeModelsInflight.get(key);
    if (existing) {
      return joinInflight(existing, signal, cloneModelRows, () => {
        if (bridgeModelsInflight.get(key) === existing) bridgeModelsInflight.delete(key);
      });
    }
  }
  const controller = new AbortController();
  const generation = cacheGeneration;
  const seq = (bridgeModelsSeq.get(key) ?? 0) + 1;
  bridgeModelsSeq.set(key, seq);
  const body: Record<string, unknown> = { agent_id: endpoint, project_ref: projectRef };
  if (forceRefresh) body.force_refresh = true;
  const promise = (async (): Promise<BridgeModelRow[]> => {
    const data = await callBridge<{ agent_id: string; supported: boolean; model?: {
      options?: { value: string; label: string; reasoning_efforts?: string[] }[] } }>(
      token, '/api/chat/agent-model-options', {
        method: 'POST', body: JSON.stringify(body), signal: controller.signal,
      }, hostId);
    if (data.agent_id !== endpoint || !data.supported) return [];
    // Intersect provider discovery with the Core binding and machine-setting contract.
    const supported = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];
    const rows = (data.model?.options ?? []).map(row => ({
      value: row.value, label: row.label || row.value,
      efforts: row.reasoning_efforts?.filter(level => supported.includes(level)) ?? [],
    })).filter(row => row.value && row.efforts.length);
    if (rows.length && cacheGeneration === generation && bridgeModelsSeq.get(key) === seq) {
      writeBoundedCache(bridgeModelsCache, key, cloneModelRows(rows), BRIDGE_MODELS_CACHE_MAX_ENTRIES);
    }
    return rows;
  })();
  const entry: InflightEntry<BridgeModelRow[]> = { controller, promise, waiters: 0, generation, seq };
  bridgeModelsInflight.set(key, entry);
  promise.finally(() => {
    if (bridgeModelsInflight.get(key) === entry) bridgeModelsInflight.delete(key);
  }).catch(() => undefined);
  return joinInflight(entry, signal, cloneModelRows, () => {
    if (bridgeModelsInflight.get(key) === entry) bridgeModelsInflight.delete(key);
  });
}
