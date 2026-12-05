export type LoopDiscoverySourceId = 'lark-calendar' | 'loochat-threads' | 'git-activity' | 'lark-messages';
export interface LoopDiscoveryStep { source: LoopDiscoverySourceId; state: 'pending' | 'running' | 'done' | 'skipped' | 'failed'; line?: string; read?: string; reason?: string; }
/** The daemon's `label` is Chinese; the web words the cadence itself from `cron` (`cadenceLabel`). */
export interface LoopSuggestedSchedule { label?: string; cron: string; prompt: string; maxRuns?: number | null; endAt?: string | null; }
export type LoopCandidateCategory = 'meeting' | 'launch' | 'feedback' | 'ui' | 'recurring';
export interface LoopDiscoveryCandidate {
  id: string; category: LoopCandidateCategory; title: string; summary: string; evidence: string;
  source: LoopDiscoverySourceId; objective: string; completion: string; boundary: string;
  cwd?: string | null; suggestedPermission?: 'read_only' | 'workspace_auto'; schedule?: LoopSuggestedSchedule | null;
}
export interface LoopDiscoveryStatus {
  id: string | null; state: 'idle' | 'collecting' | 'judging' | 'ready' | 'failed'; cwd: string | null;
  steps: LoopDiscoveryStep[]; candidates: LoopDiscoveryCandidate[]; model?: 'ok' | 'fallback' | 'rules';
  error?: string; startedAt?: string; finishedAt?: string; cached?: boolean;
}

export function discoveryIsRunning(status: LoopDiscoveryStatus | null): boolean {
  return status?.state === 'collecting' || status?.state === 'judging';
}

export function visibleCandidates(status: LoopDiscoveryStatus | null, dismissed: ReadonlySet<string>): LoopDiscoveryCandidate[] {
  return [...new Map((status?.candidates ?? []).filter(candidate => !dismissed.has(candidate.id)).map(candidate => [candidate.id, candidate])).values()];
}
