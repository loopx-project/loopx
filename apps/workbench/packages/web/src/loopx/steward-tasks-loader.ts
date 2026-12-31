export interface StewardTasksClient<T> {
  stewardTasks(opts: { limit: number }, signal?: AbortSignal): Promise<{ tasks: T[] }>;
}

/**
 * Coalesce rapid startup/hydration updates before requesting the large
 * stewardTasks list, skip when there are no threads to link against, and
 * abort any superseded in-flight request on cleanup.
 */
export function scheduleStewardTasksRead<T>(opts: {
  api: StewardTasksClient<T> | null | undefined;
  token: string | undefined;
  threadCount: number;
  delayMs?: number;
  onTasks: (tasks: T[]) => void;
  onClear: () => void;
}): () => void {
  const { api, token, threadCount, delayMs = 250, onTasks, onClear } = opts;
  if (!api || !token || threadCount <= 0) {
    onClear();
    return () => {};
  }
  const controller = new AbortController();
  const timer = setTimeout(() => {
    if (controller.signal.aborted) return;
    void api.stewardTasks({ limit: 200 }, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) onTasks(res.tasks);
      })
      .catch(() => undefined);
  }, delayMs);
  return () => {
    clearTimeout(timer);
    controller.abort();
  };
}
