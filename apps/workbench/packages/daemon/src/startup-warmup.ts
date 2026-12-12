import type { AgentAdapter } from './adapters/types.js';

export interface PostListenWarmupTargets {
  startLocalSessions: () => void;
  startAutoJoin: () => void;
  startMachineUsage?: () => void;
  adapters: Iterable<Pick<AgentAdapter, 'id' | 'available' | 'models'>>;
  onModelError?: (id: string, err: unknown) => void;
  delaysMs?: {
    localSessions?: number;
    models?: number;
    autoJoin?: number;
    machineUsage?: number;
  };
  modelConcurrency?: number;
}

export interface PostListenWarmupHandle {
  dispose(): void;
}

/**
 * Schedules heavy background discovery and model prewarming AFTER the HTTP server is listening so
 * static assets, `/api/health`, `/api/threads`, and `/api/agents` answer immediately on cold start.
 */
export function schedulePostListenWarmup(targets: PostListenWarmupTargets): PostListenWarmupHandle {
  const delays = {
    localSessions: targets.delaysMs?.localSessions ?? 150,
    models: targets.delaysMs?.models ?? 350,
    autoJoin: targets.delaysMs?.autoJoin ?? 1000,
    machineUsage: targets.delaysMs?.machineUsage ?? 1500,
  };
  const concurrency = Math.max(1, targets.modelConcurrency ?? 2);
  let disposed = false;
  const timers: Array<ReturnType<typeof setTimeout>> = [];

  const schedule = (ms: number, fn: () => void) => {
    const timer = setTimeout(() => {
      if (disposed) return;
      fn();
    }, Math.max(0, ms));
    timer.unref?.();
    timers.push(timer);
  };

  schedule(delays.localSessions, () => targets.startLocalSessions());

  schedule(delays.models, () => {
    const queue = [...targets.adapters];
    const worker = async () => {
      while (!disposed && queue.length > 0) {
        const adapter = queue.shift();
        if (!adapter) return;
        try {
          const ok = await adapter.available();
          if (disposed || !ok) continue;
          await adapter.models();
        } catch (err) {
          targets.onModelError?.(adapter.id, err);
        }
      }
    };
    const count = Math.min(concurrency, queue.length);
    for (let i = 0; i < count; i++) void worker();
  });

  schedule(delays.autoJoin, () => targets.startAutoJoin());

  if (targets.startMachineUsage) {
    const startUsage = targets.startMachineUsage;
    schedule(delays.machineUsage, () => startUsage());
  }

  return {
    dispose() {
      disposed = true;
      for (const timer of timers) clearTimeout(timer);
      timers.length = 0;
    },
  };
}
