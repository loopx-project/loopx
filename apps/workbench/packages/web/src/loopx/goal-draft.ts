/** The daemon's read-only goal draft: a starter or candidate made concrete by the configured model, or unchanged. */
import type { LoopCandidateCategory, LoopDiscoveryCandidate } from './discovery';
import type { GoalDraftInput } from '../../../daemon/src/loop-goal-draft';
export type { GoalDraftFallbackReason, GoalDraftInput, GoalDraftResult } from '../../../daemon/src/loop-goal-draft';

/** Send only the draft and the evidence shown on its card, plus the active composer agent/model when known. */
export function goalDraftInput(
  row: Pick<LoopDiscoveryCandidate, 'title' | 'objective' | 'completion' | 'boundary' | 'cwd'> & { id: string; category?: LoopCandidateCategory; evidence?: string },
  cwd: string | null,
  template?: string,
  identity?: { agent?: string | null; model?: string | null },
): GoalDraftInput {
  const agent = identity?.agent?.trim();
  const model = identity?.model?.trim();
  return {
    cwd: row.cwd ?? cwd,
    ...(agent ? { agent } : {}),
    ...(model ? { model } : {}),
    draft: { title: row.title, objective: row.objective, completion: row.completion, boundary: row.boundary },
    source: template ? { template } : { candidate: { id: row.id, ...(row.category ? { category: row.category } : {}), ...(row.evidence ? { evidence: row.evidence.slice(0, 300) } : {}) } },
  };
}
