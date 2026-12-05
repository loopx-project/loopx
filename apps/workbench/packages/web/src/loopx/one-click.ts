import type { Api } from '../api';
import { t } from '../i18n';
import type { LoopDiscoveryCandidate, LoopSuggestedSchedule } from './discovery';
import { goalDraftInput, type GoalDraftResult } from './goal-draft';
import { createConfirmedGoal } from './goal-creation';
import { applyGoal, previewGoal, type ApplyInput, type GoalPermission } from './launch';
import { boundedSchedule, cadenceLabel } from './starter-templates';

export type OneClickRow = Pick<LoopDiscoveryCandidate, 'id' | 'title' | 'objective' | 'completion' | 'boundary' | 'schedule' | 'cwd'> & { category?: LoopDiscoveryCandidate['category']; evidence?: string };
export interface OneClickSource {
  /** A starter template id, or a discovery candidate. */
  template?: string;
  row: OneClickRow;
  cwd: string | null;
}
export interface CreatedLoop {
  threadId: string;
  goalId: string;
  title: string;
  /** The cadence as it was created, in words; null when the Goal has no schedule. */
  cadence: string | null;
  /** Whether the configured model wrote the texts, or the static draft was used. */
  generatedBy: 'model' | 'rules';
  scheduleId?: string;
  /** The Goal exists but its schedule could not be confirmed: the caller explains and offers a remedy. */
  scheduleError?: string;
}

const usable = (value: unknown): value is GoalDraftResult => {
  const result = value as Partial<GoalDraftResult> | null;
  return !!result && typeof result === 'object' && typeof result.title === 'string' && typeof result.objective === 'string' && !!result.objective.trim()
    && typeof result.completion === 'string' && typeof result.boundary === 'string'
    && !!result.schedule && typeof result.schedule.cron === 'string' && typeof result.schedule.prompt === 'string';
};

/**
 * One click from a starter or a candidate: the configured model makes the static draft concrete
 * (POST /api/loopx/goal-draft), then the Goal and its bounded schedule are created without
 * another question. The model is help, not a gate: when it is unavailable, fails or answers
 * unusably, the static draft is created as it was.
 */
export async function createLoopOneClick(input: {
  api: Pick<Api, 'goalDraft' | 'thread' | 'createSchedule' | 'updateSchedule'>;
  token: string | undefined;
  /** The draft agent of the composer, with its model and effort; the Goal runs on it. */
  agent: string;
  permission: GoalPermission;
  model?: string | null;
  effort?: string | null;
  source: OneClickSource;
  signal?: AbortSignal;
  /** Lets the caller show "drafting" before "creating". */
  onPhase?: (phase: 'drafting' | 'creating') => void;
}): Promise<CreatedLoop> {
  const draft = goalDraftInput(input.source.row, input.source.cwd, input.source.template);
  if (!draft.cwd) throw new Error(t('loopx.goal.workspaceMissing'));
  // The static draft is the floor: it is created as it was whenever the model cannot help, and it is bounded here too.
  const concrete = (schedule: Pick<LoopSuggestedSchedule, 'cron' | 'prompt' | 'maxRuns' | 'endAt'>) => {
    const bounded = boundedSchedule({ ...schedule, maxRuns: schedule.maxRuns ?? null, endAt: schedule.endAt ?? null })!;
    return { cron: bounded.cron, prompt: bounded.prompt, maxRuns: bounded.maxRuns ?? null, endAt: bounded.endAt ?? null };
  };
  let generated: GoalDraftResult = { ...draft.draft, schedule: concrete(draft.schedule), generatedBy: 'rules' };
  input.onPhase?.('drafting');
  try {
    const result = await input.api.goalDraft(draft, input.signal);
    if (usable(result)) generated = { ...result, schedule: concrete(result.schedule) };
  } catch { /* the static draft is created as it was */ }
  input.onPhase?.('creating');
  const preview = await previewGoal(input.token, { agent: input.agent, cwd: draft.cwd, permission: input.permission,
    objective: generated.objective, title: generated.title, completion: generated.completion, boundary: generated.boundary }, input.signal);
  const apply: ApplyInput = { proposalId: preview.proposalId, agent: input.agent, permission: input.permission,
    ...(input.model ? { model: input.model } : {}), ...(input.effort ? { effort: input.effort } : {}) };
  const schedule: LoopSuggestedSchedule | null = input.source.row.schedule ? generated.schedule : null;
  const done = await createConfirmedGoal({ api: input.api, token: input.token, title: preview.title, apply, schedule });
  return { threadId: done.threadId, goalId: done.goalId, title: preview.title, cadence: done.schedule ? cadenceLabel(done.schedule) : schedule ? cadenceLabel(schedule) : null,
    generatedBy: generated.generatedBy, scheduleId: done.schedule?.id, scheduleError: done.scheduleError };
}
