import { t } from '../i18n';

export type LoopDiscoverySourceId = 'lark-calendar' | 'loochat-threads' | 'git-activity' | 'lark-messages';
export interface LoopDiscoveryStep {
  source: LoopDiscoverySourceId; state: 'pending' | 'running' | 'done' | 'skipped' | 'failed';
  /** How many candidates the source found, worded here rather than by the daemon. */
  count?: number;
  /** A code from `STEP_REASONS`, or one from a newer daemon. */
  reason?: string;
}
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

const STEP_REASONS = ['cli_missing', 'lark_not_logged_in', 'no_allowed_project', 'source_timeout', 'source_unavailable'] as const;
const SCAN_ERRORS = ['discovery_unavailable'] as const;

/** Why a source was skipped or read partially, in the language on screen. A code this page does not know is still named, never hidden. */
export function stepReasonText(reason: string): string {
  const known = STEP_REASONS.find(item => item === reason);
  return known ? t(`loopDiscovery.reason.${known}`) : t('loopDiscovery.reason.unknown', reason);
}

/** Why a whole scan failed, in the language on screen; a code this page does not know passes through. */
export function discoveryErrorText(code: string): string {
  const known = SCAN_ERRORS.find(item => item === code);
  return known ? t(`loopDiscovery.error.${known}`) : code;
}

export function visibleCandidates(status: LoopDiscoveryStatus | null, dismissed: ReadonlySet<string>): LoopDiscoveryCandidate[] {
  return [...new Map((status?.candidates ?? []).filter(candidate => !dismissed.has(candidate.id)).map(candidate => [candidate.id, candidate])).values()];
}
