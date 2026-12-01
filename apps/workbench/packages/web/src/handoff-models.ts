import type { ModelOption } from './api';

/**
 * Guards async model-catalog loads against stale or out-of-order responses across agent
 * switches, target changes, on-open refreshes, and unmount/remount lifecycles.
 *
 * - `generation` increments on every scope change (mount, dispose, agent/target switch);
 *   responses from an earlier generation are always discarded.
 * - `committedSeq` advances only when a request in the current generation succeeds, so a
 *   failed newer refresh never suppresses an earlier in-flight initial load for the same
 *   agent, while a slower older response still cannot overwrite a newer successful result.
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
  let generation = 0;
  let nextReqSeq = 0;
  let committedSeq = 0;

  return {
    mount() {
      mounted = true;
      generation += 1;
      committedSeq = 0;
    },
    setActiveAgent(agent: string) {
      activeAgent = agent;
      generation += 1;
      committedSeq = 0;
    },
    async load(targetAgent: string, refresh = false) {
      if (!mounted || !targetAgent || targetAgent !== activeAgent) return false;
      const reqGeneration = generation;
      const reqSeq = ++nextReqSeq;
      try {
        const list = await opts.fetchModels(targetAgent, refresh);
        if (!mounted || generation !== reqGeneration || activeAgent !== targetAgent) return false;
        if (reqSeq <= committedSeq) return false;
        committedSeq = reqSeq;
        opts.onCommit(targetAgent, list);
        return true;
      } catch {
        return false;
      }
    },
    dispose() {
      mounted = false;
      generation += 1;
      committedSeq = 0;
    },
  };
}
