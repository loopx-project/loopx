import { t } from '../i18n';
import { callBridge } from './lark-bridge';
import { applyMachineNamespace } from './manager';

export interface ModelChoice { endpoint: string; model: string; effort: string }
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
export const MANAGER_RUNTIME_SCHEMA_V0 = 'manager_runtime_profile_v0';
export type ManagerRuntimeProfile = 'restricted' | 'trusted_owner';

export interface ManagerRuntimeConfigSnapshot {
  profile: ManagerRuntimeProfile;
  stored: boolean;
  invalid: boolean;
  revision: string;
  hostId: string | null;
  configuredEndpoint: string | null;
}

export interface ManagerCapabilitiesFallback {
  manager?: {
    runtime?: { runtime_profile?: unknown };
    channel_binding?: { configured_endpoint?: unknown; executor_endpoint?: unknown };
  };
}

export interface MachineConfigurationPayload {
  revision?: unknown;
  status?: unknown;
  invalid_namespaces?: unknown;
  machine_configuration?: {
    namespaces?: {
      steward_executor?: StewardDefaults;
      manager_runtime?: { schema_version?: unknown; runtime_profile?: unknown };
    };
  } | null;
  namespace_catalog?: {
    namespaces?: { namespace: string; configuration_template: StewardDefaults }[];
  };
  capability_catalog?: {
    capabilities?: { machine_namespace?: unknown; configuration_editor?: { fields?: { key?: unknown; options?: unknown }[] } }[];
  } | null;
}

export interface StewardModelSource {
  config: StewardDefaults;
  revision: string;
  hostId: string | null;
  stored: boolean;
  catalog: StewardExecutorCatalog;
}

export function readMachineConfiguration(
  token: string | undefined,
  hostId: string | null,
  signal?: AbortSignal,
): Promise<MachineConfigurationPayload> {
  return callBridge<MachineConfigurationPayload>(token, '/api/chat/machine-configuration', { signal }, hostId);
}

export function parseManagerRuntimeProfile(
  data: MachineConfigurationPayload,
  hostId: string | null,
  caps?: ManagerCapabilitiesFallback | null,
): { snapshot: ManagerRuntimeConfigSnapshot; needsCapsFallback: boolean } {
  const revision = typeof data.revision === 'string' ? data.revision : '';
  if (!revision) throw new Error(t('loopx.bridge.modelStale'));
  const invalidNamespaces = Array.isArray(data.invalid_namespaces)
    ? data.invalid_namespaces.filter((ns): ns is string => typeof ns === 'string')
    : [];
  const docInvalid = data.status === 'invalid';
  const stored = data.machine_configuration?.namespaces?.manager_runtime;
  const rawProfile = stored?.runtime_profile;
  const rawEndpoint = data.machine_configuration?.namespaces?.steward_executor?.executor_endpoint;
  let configuredEndpoint = typeof rawEndpoint === 'string' && rawEndpoint.trim() ? rawEndpoint.trim() : null;
  const invalid = (docInvalid && (invalidNamespaces.length === 0 || invalidNamespaces.includes('manager_runtime')))
    || (stored !== undefined && rawProfile !== 'restricted' && rawProfile !== 'trusted_owner');
  const needsCapsFallback = docInvalid && (!configuredEndpoint || (!invalid && stored === undefined));
  let fallbackProfile: ManagerRuntimeProfile | null = null;
  if (needsCapsFallback && caps) {
    const binding = caps.manager?.channel_binding;
    if (!configuredEndpoint) {
      configuredEndpoint = typeof binding?.configured_endpoint === 'string' && binding.configured_endpoint.trim()
        ? binding.configured_endpoint.trim()
        : (typeof binding?.executor_endpoint === 'string' && binding.executor_endpoint.trim()
          ? binding.executor_endpoint.trim()
          : null);
    }
    const rp = caps.manager?.runtime?.runtime_profile;
    if (rp === 'restricted' || rp === 'trusted_owner') fallbackProfile = rp;
  }
  const profile: ManagerRuntimeProfile = invalid
    ? 'restricted'
    : (rawProfile === 'restricted' || rawProfile === 'trusted_owner'
      ? rawProfile
      : (fallbackProfile ?? 'trusted_owner'));
  return {
    snapshot: { profile, stored: stored !== undefined, invalid, revision, hostId, configuredEndpoint },
    needsCapsFallback,
  };
}

export async function readManagerRuntimeProfile(
  token: string | undefined,
  hostId: string | null,
  signal?: AbortSignal,
): Promise<ManagerRuntimeConfigSnapshot> {
  const data = await readMachineConfiguration(token, hostId, signal);
  const parsed = parseManagerRuntimeProfile(data, hostId);
  if (!parsed.needsCapsFallback) return parsed.snapshot;
  try {
    const caps = await callBridge<ManagerCapabilitiesFallback>(token, '/api/chat/capabilities', { signal }, hostId);
    return parseManagerRuntimeProfile(data, hostId, caps).snapshot;
  } catch {
    // Best-effort lookup only; invalid configuration repair must remain accessible.
    return parsed.snapshot;
  }
}

export async function saveManagerRuntimeProfile(
  token: string | undefined,
  source: ManagerRuntimeConfigSnapshot,
  profile: ManagerRuntimeProfile,
): Promise<ManagerRuntimeConfigSnapshot> {
  if (!source.invalid && source.stored && source.profile === profile) {
    const after = await readManagerRuntimeProfile(token, source.hostId);
    if (after.invalid || after.profile !== profile) {
      throw new Error(t('loopx.bridge.modelStale'));
    }
    return after;
  }
  const transaction = await applyMachineNamespace(
    token,
    'manager_runtime',
    { schema_version: MANAGER_RUNTIME_SCHEMA_V0, runtime_profile: profile },
    undefined,
    { revision: source.revision, hostId: source.hostId },
  );
  if (!transaction) throw new Error(t('loopx.bridge.modelStale'));
  const after = await readManagerRuntimeProfile(token, source.hostId);
  if (after.invalid || !after.stored || after.profile !== profile) {
    throw new Error(t('loopx.bridge.modelStale'));
  }
  return after;
}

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

interface AdapterRow {
  agent_id?: unknown; display_name?: unknown; available?: unknown; unavailable_reason?: unknown;
  executable?: unknown; environment_variable?: unknown; source?: unknown;
}

/** Every endpoint Core reports, with its live readiness verdict; nothing is filtered out here. */
export async function bridgeExecutorOptions(token: string | undefined, hostId: string | null, signal: AbortSignal): Promise<ExecutorOption[]> {
  const caps = await callBridge<{ adapters: AdapterRow[] }>(token, '/api/chat/capabilities', { signal }, hostId);
  return (caps.adapters ?? []).map(row => {
    const available = row.available === true;
    const reason = typeof row.unavailable_reason === 'string' && row.unavailable_reason ? row.unavailable_reason : null;
    return {
      value: typeof row.agent_id === 'string' ? row.agent_id : '',
      label: typeof row.display_name === 'string' && row.display_name ? row.display_name : String(row.agent_id ?? ''),
      status: executorStatus({ available, unavailable_reason: reason }),
      available,
      unavailableReason: reason,
      executable: typeof row.executable === 'string' ? row.executable : null,
      environmentVariable: typeof row.environment_variable === 'string' ? row.environment_variable : null,
      managedGoalOnly: row.source === 'builtin_oar',
    };
  }).filter(row => row.value);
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

export function parseStewardModel(
  data: MachineConfigurationPayload,
  hostId: string | null,
): StewardModelSource {
  const revision = typeof data.revision === 'string' ? data.revision : '';
  const stored = data.machine_configuration?.namespaces?.steward_executor;
  const config = stored ?? data.namespace_catalog?.namespaces?.find(row => row.namespace === 'steward_executor')?.configuration_template;
  if (!revision || data.status === 'invalid' || !config?.executor_endpoint) throw new Error(t('loopx.bridge.modelStale'));
  return { config, revision, hostId, stored: !!stored, catalog: stewardExecutorCatalog(data) };
}

export async function readStewardModel(token: string | undefined, hostId: string | null, signal?: AbortSignal): Promise<StewardModelSource> {
  const data = await readMachineConfiguration(token, hostId, signal);
  return parseStewardModel(data, hostId);
}

export async function saveStewardModel(
  token: string | undefined,
  source: StewardModelSource,
  choice: ModelChoice,
  policy?: { selection_policy?: string; eligible_endpoints?: string[] },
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
  const transaction = await applyMachineNamespace(token, 'steward_executor', next, undefined, source);
  if (!transaction) throw new Error(t('loopx.bridge.modelStale'));
  const after = await readStewardModel(token, hostId);
  if (!after.stored || after.config.executor_endpoint !== endpoint || after.config.executor_model !== model
      || after.config.executor_reasoning_effort !== effort) throw new Error(t('loopx.bridge.modelStale'));
  // Verify the policy and pool too: a write that landed between apply and this
  // readback must surface as stale, not as a silently reverted selection.
  if (requestedPolicy && (after.config.selection_policy !== requestedPolicy.selection_policy
      || JSON.stringify(after.config.eligible_endpoints ?? []) !== JSON.stringify(requestedPolicy.eligible_endpoints)))
    throw new Error(t('loopx.bridge.modelStale'));
  return after;
}

export async function bridgeModels(token: string | undefined, hostId: string | null, endpoint: string, projectRef: string | undefined, signal: AbortSignal) {
  const data = await callBridge<{ agent_id: string; supported: boolean; model?: {
    options?: { value: string; label: string; reasoning_efforts?: string[] }[] } }>(
    token, '/api/chat/agent-model-options', {
      method: 'POST', body: JSON.stringify({ agent_id: endpoint, project_ref: projectRef }), signal,
    }, hostId);
  if (data.agent_id !== endpoint || !data.supported) return [];
  // Intersect provider discovery with the Core binding and machine-setting contract.
  const supported = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];
  return (data.model?.options ?? []).map(row => ({
    value: row.value, label: row.label || row.value,
    efforts: row.reasoning_efforts?.filter(level => supported.includes(level)) ?? [],
  })).filter(row => row.value && row.efforts.length);
}
