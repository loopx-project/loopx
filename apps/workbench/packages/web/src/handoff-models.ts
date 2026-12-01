import type { ModelOption } from './api';

/**
 * Guards async model-catalog loads against stale or out-of-order responses when switching
 * agents, triggering on-open refreshes, changing targets, or unmounting.
 */
export interface ModelCatalogLoader {
  mount(): void;
  setActiveAgent(agent: string): void;
  load(targetAgent: string, refresh?: boolean): Promise<boolean>;
  dispose(): void;
}

export function createModelCatalogLoader(opts: {
  initialAgent: string;
  fetchModels: (agent: string, refresh: boolean) => Promise<ModelOption[]>;
  onCommit: (agent: string, list: ModelOption[]) => void;
}): ModelCatalogLoader {
  let mounted = true;
  let activeAgent = opts.initialAgent;
  let seq = 0;

  return {
    mount() {
      mounted = true;
      seq += 1;
    },
    setActiveAgent(agent: string) {
      activeAgent = agent;
      seq += 1;
    },
    async load(targetAgent: string, refresh = false) {
      if (!mounted || !targetAgent || targetAgent !== activeAgent) return false;
      const reqSeq = ++seq;
      try {
        const list = await opts.fetchModels(targetAgent, refresh);
        if (!mounted || activeAgent !== targetAgent || seq !== reqSeq) return false;
        opts.onCommit(targetAgent, list);
        return true;
      } catch {
        return false;
      }
    },
    dispose() {
      mounted = false;
      seq += 1;
    },
  };
}
