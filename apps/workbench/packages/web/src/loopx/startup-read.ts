export interface GoalOverviewStartupScope {
  goalId: string;
  route: string;
}

declare global {
  interface Window {
    getLoopxGoalStartup?: () => GoalOverviewStartupScope | null;
    takeLoopxStartupRead?: (path: string, token?: string, signal?: AbortSignal) => Promise<Response | null>;
  }
}

export function goalOverviewStartupScope(): GoalOverviewStartupScope | null {
  try { return window.getLoopxGoalStartup?.() ?? null; } catch { return null; }
}

/** Bootstrap reads are single-use. Refreshes and Goal switches take the original API path. */
export function takeLoopxStartupRead(path: string, token?: string, signal?: AbortSignal): Promise<Response | null> | null {
  if (typeof window === 'undefined' || !window.takeLoopxStartupRead) return null;
  return window.takeLoopxStartupRead(path, token, signal).then(response => {
    if (signal?.aborted) throw new DOMException('Request aborted', 'AbortError');
    return response;
  });
}
