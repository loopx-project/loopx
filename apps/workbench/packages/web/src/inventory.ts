import type { AgentInfo } from './api';
import { t } from './i18n';

/** Show partial results alongside any providers that failed or returned an incomplete scan. */
export function inventoryReadErrors(
  machine: { id: string | null; label: string; agents: AgentInfo[]; error: string | null },
  providers: ReadonlyArray<{ agent: string; partial?: boolean; error?: string }> = [],
) {
  if (machine.error !== null) return [{ key: JSON.stringify([machine.id]), message: t('skills.readFailed', machine.label) }];
  return providers.flatMap(provider => {
    const label = machine.agents.find(agent => agent.id === provider.agent)?.label ?? provider.agent;
    const key = JSON.stringify([machine.id, provider.agent]);
    if (provider.error !== undefined) return [{ key, message: t('inventory.agentReadFailed', machine.label, label, provider.error) }];
    if (provider.partial) return [{ key, message: t('inventory.agentPartial', machine.label, label) }];
    return [];
  });
}
