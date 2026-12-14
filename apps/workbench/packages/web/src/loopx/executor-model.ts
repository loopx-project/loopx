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

export async function readStewardModel(token: string | undefined, hostId: string | null, signal?: AbortSignal) {
  const data = await callBridge<{
    revision: string;
    machine_configuration?: { namespaces?: { steward_executor?: StewardDefaults } };
    namespace_catalog?: { namespaces?: { namespace: string; configuration_template: StewardDefaults }[] };
    status?: string;
  }>(token, '/api/chat/machine-configuration', { signal }, hostId);
  const stored = data.machine_configuration?.namespaces?.steward_executor;
  const config = stored ?? data.namespace_catalog?.namespaces?.find(row => row.namespace === 'steward_executor')?.configuration_template;
  if (!data.revision || data.status === 'invalid' || !config?.executor_endpoint) throw new Error(t('loopx.bridge.modelStale'));
  return { config, revision: data.revision, hostId, stored: !!stored };
}

export async function saveStewardModel(token: string | undefined, source: Awaited<ReturnType<typeof readStewardModel>>, choice: ModelChoice) {
  const { config, hostId } = source;
  const { endpoint, model, effort } = choice;
  const next = { ...config, executor_endpoint: endpoint, executor_model: model, executor_reasoning_effort: effort };
  if (config.schema_version === 'steward_executor_machine_defaults_v1') {
    next.endpoint_models = { ...config.endpoint_models, [endpoint]: { model, reasoning_effort: effort } };
  }
  const transaction = await applyMachineNamespace(token, 'steward_executor', next, undefined, source);
  if (!transaction) throw new Error(t('loopx.bridge.modelStale'));
  const after = await readStewardModel(token, hostId);
  if (!after.stored || after.config.executor_endpoint !== endpoint || after.config.executor_model !== model
      || after.config.executor_reasoning_effort !== effort) throw new Error(t('loopx.bridge.modelStale'));
  return after;
}

export async function bridgeExecutors(token: string | undefined, hostId: string | null, signal: AbortSignal) {
  const caps = await callBridge<{ adapters: { agent_id: string; display_name: string; available: boolean }[] }>(
    token, '/api/chat/capabilities', { signal }, hostId);
  return caps.adapters.filter(a => a.available === true).map(a => ({ value: a.agent_id, label: a.display_name }));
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
