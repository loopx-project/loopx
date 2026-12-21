/** The daemon's read-only goal draft: a starter or candidate made concrete by the configured model, or unchanged. */
import type { LoopCandidateCategory, LoopDiscoveryCandidate } from './discovery';
import type { GoalDraftInput } from '../../../daemon/src/loop-goal-draft';
export type { GoalDraftInput, GoalDraftResult } from '../../../daemon/src/loop-goal-draft';

/** Send only the draft and the evidence shown on its card. */
export function goalDraftInput(row: Pick<LoopDiscoveryCandidate, 'title' | 'objective' | 'completion' | 'boundary' | 'cwd'> & { id: string; category?: LoopCandidateCategory; evidence?: string }, cwd: string | null, template?: string): GoalDraftInput {
  return {
    cwd: row.cwd ?? cwd,
    draft: { title: row.title, objective: row.objective, completion: row.completion, boundary: row.boundary },
    source: template ? { template } : { candidate: { id: row.id, ...(row.category ? { category: row.category } : {}), ...(row.evidence ? { evidence: row.evidence.slice(0, 300) } : {}) } },
  };
}
