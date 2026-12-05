/** The daemon's read-only goal draft: a starter or candidate made concrete by the configured model, or unchanged. */
import type { LoopCandidateCategory, LoopDiscoveryCandidate } from './discovery';
import { boundedSchedule } from './starter-templates';

export interface GoalDraftSchedule { cron: string; prompt: string; maxRuns: number | null; endAt: string | null }
export interface GoalDraftResult {
  title: string; objective: string; completion: string; boundary: string;
  schedule: GoalDraftSchedule;
  /** `model`: the configured agent wrote the texts; `rules`: the static draft came back as sent. */
  generatedBy: 'model' | 'rules';
}
export interface GoalDraftInput {
  cwd?: string | null;
  draft: { title: string; objective: string; completion: string; boundary: string };
  schedule: GoalDraftSchedule;
  source: { template?: string; candidate?: { id: string; category?: string; evidence?: string } };
}

/** What one click sends: the static draft, its cadence and where it came from. No raw signal bodies, only the one evidence line shown on the card. */
export function goalDraftInput(row: Pick<LoopDiscoveryCandidate, 'title' | 'objective' | 'completion' | 'boundary' | 'schedule' | 'cwd'> & { id: string; category?: LoopCandidateCategory; evidence?: string }, cwd: string | null, template?: string): GoalDraftInput {
  // The card shows the cadence already bounded (a weekly one that arrived without a stop gets 8 runs). The request carries
  // that stop condition, so the daemon's static fallback never swaps the cap the page showed for its own default.
  const schedule = boundedSchedule(row.schedule)!;
  return {
    cwd: row.cwd ?? cwd,
    draft: { title: row.title, objective: row.objective, completion: row.completion, boundary: row.boundary },
    schedule: { cron: schedule.cron, prompt: schedule.prompt, maxRuns: schedule.maxRuns ?? null, endAt: schedule.endAt ?? null },
    source: template ? { template } : { candidate: { id: row.id, ...(row.category ? { category: row.category } : {}), ...(row.evidence ? { evidence: row.evidence.slice(0, 300) } : {}) } },
  };
}
