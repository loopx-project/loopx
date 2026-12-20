import type { Api } from '../api';
import { t } from '../i18n';
import type { LoopDiscoveryCandidate, LoopSuggestedSchedule } from './discovery';
import { goalDraftInput, type GoalDraftResult } from './goal-draft';
import { createConfirmedGoal } from './goal-creation';
import { canContinueLaunch, LoopxError, previewGoal, type ApplyInput, type GoalAgentCapability, type GoalPermission, type LaunchImage, type LaunchInput } from './launch';
import { boundedSchedule, cadenceLabel } from './starter-templates';

export type OneClickRow = Pick<LoopDiscoveryCandidate, 'id' | 'title' | 'objective' | 'completion' | 'boundary' | 'schedule' | 'cwd'> & { category?: LoopDiscoveryCandidate['category']; evidence?: string };
export interface OneClickSource {
  /** A starter template id, or a discovery candidate. */
  template?: string;
  row: OneClickRow;
  cwd: string | null;
}
/**
 * A click whose confirmation did not finish. The core has reviewed this proposal, and the daemon confirms a proposal
 * at most once, so the next click confirms the same one instead of reviewing another: a reply the browser lost does
 * not become a second Goal. It carries the texts and the cadence of that click, which are what then gets created.
 */
export interface OneClickAttempt {
  /** What was reviewed, for a second review of the same content when the daemon no longer knows the proposal. */
  launch: LaunchInput;
  proposalId: string;
  title: string;
  schedule: LoopSuggestedSchedule | null;
  generatedBy: 'model' | 'rules';
}

/** The click failed. `attempt` is set when the core has reviewed a proposal that was not confirmed: the next click confirms it. */
export class OneClickError extends Error {
  constructor(message: string, readonly attempt?: OneClickAttempt) { super(message); }
}

export interface CreatedLoop {
  unconfirmed?: boolean;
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
  launchLimits?: GoalAgentCapability['managedLaunch'];
  reviewedLimits?: GoalAgentCapability['reviewedLaunch'];
  /** The attempt an earlier click left for this card: its proposal is confirmed, nothing is drafted or reviewed again. */
  retry?: OneClickAttempt;
  signal?: AbortSignal;
  /** Lets the caller show "drafting" before "creating". */
  onPhase?: (phase: 'drafting' | 'creating') => void;
}): Promise<CreatedLoop> {
  const { row } = input.source;
  const cwd = row.cwd ?? input.source.cwd;
  if (!cwd) throw new OneClickError(t('loopx.goal.workspaceMissing'));
  // The attempt belongs to the agent, permission, executor and workspace it was reviewed for; when the composer or the workspace has changed since, the click starts anew.
  const wantReviewed = !row.schedule
    && !canContinueLaunch(input.launchLimits, input.permission, false, row.objective, row.completion ?? '', row.boundary ?? '')
    && canContinueLaunch(input.reviewedLimits, input.permission, false, row.objective, row.completion ?? '', row.boundary ?? '')
    ? input.reviewedLimits!.executorId
    : undefined;
  const retry = input.retry?.launch.agent === input.agent && input.retry.launch.permission === input.permission
    && input.retry.launch.cwd === cwd
    && input.retry.launch.unrestrictedExecutor === wantReviewed
    && (wantReviewed ? (input.retry.launch.model ?? null) === (input.model ?? null) && (input.retry.launch.effort ?? null) === (input.effort ?? null) : true)
    ? input.retry : undefined;
  let reviewed: Pick<OneClickAttempt, 'launch' | 'schedule' | 'generatedBy'>;
  if (retry) {
    reviewed = retry;
    input.onPhase?.('creating');
  } else if (!row.schedule) {
    // An unscheduled discovery is already a complete task. The cadence generator needs an actual schedule.
    const { title, objective, completion, boundary } = row;
    input.onPhase?.('creating');
    reviewed = { launch: { agent: input.agent, cwd, permission: input.permission, title, objective, completion, boundary },
      schedule: null, generatedBy: 'rules' };
  } else {
    const draft = goalDraftInput(row, cwd, input.source.template);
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
    reviewed = {
      launch: { agent: input.agent, cwd, permission: input.permission,
        objective: generated.objective, title: generated.title, completion: generated.completion, boundary: generated.boundary },
      schedule: generated.schedule, generatedBy: generated.generatedBy,
    };
  }
  if (!retry && !reviewed.schedule) {
    if (canContinueLaunch(input.launchLimits, input.permission, false,
        reviewed.launch.objective, reviewed.launch.completion ?? '', reviewed.launch.boundary ?? '')) {
      reviewed.launch.executionOwner = 'core_turn';
    } else if (canContinueLaunch(input.reviewedLimits, input.permission, false,
        reviewed.launch.objective, reviewed.launch.completion ?? '', reviewed.launch.boundary ?? '')) {
      reviewed.launch.executionOwner = 'core_turn';
      reviewed.launch.unrestrictedExecutor = input.reviewedLimits!.executorId;
      reviewed.launch.model = input.model ?? null;
      reviewed.launch.effort = input.effort ?? null;
    }
  }
  const { attempt, done } = await confirmGoal({ api: input.api, token: input.token, ...reviewed,
    apply: { agent: input.agent, permission: input.permission, ...(input.model ? { model: input.model } : {}), ...(input.effort ? { effort: input.effort } : {}) },
    retry, signal: input.signal });
  return { threadId: done.threadId, goalId: done.goalId, title: attempt.title,
    ...(attempt.launch.executionOwner && done.delivery === 'uncertain' ? { unconfirmed: true } : {}),
    cadence: done.schedule ? cadenceLabel(done.schedule) : attempt.schedule ? cadenceLabel(attempt.schedule) : null,
    generatedBy: attempt.generatedBy, scheduleId: done.schedule?.id, scheduleError: done.scheduleError };
}

/**
 * Confirms a Goal: the proposal an earlier click left, else a fresh review of `launch`. A proposal is
 * confirmed at most once, so a reply the browser lost does not become a second Goal. A refusal ends the
 * attempt (nothing is left to continue); a confirmation that could not be completed keeps the proposal for
 * the next click.
 */
export async function confirmGoal(input: {
  api: Pick<Api, 'thread' | 'createSchedule' | 'updateSchedule'>;
  token: string | undefined;
  launch: LaunchInput;
  apply: Omit<ApplyInput, 'proposalId'>;
  schedule: LoopSuggestedSchedule | null;
  /** What wrote the texts, for the notice after a starter's creation; rules when left out. */
  generatedBy?: OneClickAttempt['generatedBy'];
  /** The attempt an earlier click left: its proposal is confirmed, nothing is reviewed again. */
  retry?: OneClickAttempt;
  signal?: AbortSignal;
  /** The proposal as soon as the core reviewed it, so a failure that follows leaves it for the next click. */
  onAttempt?: (attempt: OneClickAttempt) => void;
}): Promise<{ attempt: OneClickAttempt; done: Awaited<ReturnType<typeof createConfirmedGoal>> }> {
  let attempt = input.retry;
  if (!attempt) {
    const preview = await previewGoal(input.token, input.launch, input.signal);
    attempt = { launch: input.launch, proposalId: preview.proposalId, title: preview.title, schedule: input.schedule, generatedBy: input.generatedBy ?? 'rules' };
  }
  input.onAttempt?.(attempt);
  for (let reviewed = 0; ; reviewed++) {
    try {
      return { attempt, done: await createConfirmedGoal({ api: input.api, token: input.token, title: attempt.title,
        apply: { ...input.apply, executionOwner: attempt.launch.executionOwner,
          ...(attempt.launch.unrestrictedExecutor ? { unrestrictedExecutor: attempt.launch.unrestrictedExecutor } : {}),
          proposalId: attempt.proposalId }, schedule: attempt.schedule }) };
    } catch (error) {
      // The daemon no longer knows the proposal (it restarted, or this is another daemon): the same content is reviewed once more, and that confirmed.
      if (reviewed > 0 || !(error instanceof LoopxError) || error.code !== 'preview_expired') throw unconfirmed(error, attempt);
      try {
        const preview = await previewGoal(input.token, input.launch, input.signal);
        attempt = { ...attempt, proposalId: preview.proposalId, title: preview.title };
        input.onAttempt?.(attempt);
      } catch (error) { throw unconfirmed(error); }
    }
  }
}

/**
 * A Goal from what the person wrote in the composer, created at once with the agent, permission and
 * directory chosen there, without another question. The pictures attached go with its first message.
 * A failed send's proposal is continued only for the same words and settings; an edit starts anew.
 */
export async function createGoalFromComposer(input: {
  api: Pick<Api, 'thread' | 'createSchedule' | 'updateSchedule'>;
  token: string | undefined;
  launch: LaunchInput;
  model?: string | null;
  effort?: string | null;
  /** Pictures attached in the composer, for the Goal's first message. */
  images?: LaunchImage[];
  retry?: OneClickAttempt;
  signal?: AbortSignal;
  onAttempt?: (attempt: OneClickAttempt) => void;
}): Promise<{ attempt: OneClickAttempt; done: Awaited<ReturnType<typeof createConfirmedGoal>> }> {
  const { launch } = input;
  const retry = input.retry?.launch.agent === launch.agent && input.retry.launch.permission === launch.permission
    && input.retry.launch.executionOwner === launch.executionOwner
    && input.retry.launch.unrestrictedExecutor === launch.unrestrictedExecutor
    && (input.retry.launch.model ?? null) === (launch.model ?? null)
    && (input.retry.launch.effort ?? null) === (launch.effort ?? null)
    && input.retry.launch.cwd === launch.cwd && input.retry.launch.objective === launch.objective ? input.retry : undefined;
  return confirmGoal({ api: input.api, token: input.token, launch, schedule: null, retry, signal: input.signal, onAttempt: input.onAttempt,
    apply: { agent: launch.agent, permission: launch.permission, ...(input.model ? { model: input.model } : {}), ...(input.effort ? { effort: input.effort } : {}),
      ...(input.images?.length ? { images: input.images } : {}) } });
}

/**
 * The failure of a click, with the attempt the next click continues. A refusal ends the attempt (the next click reviews
 * anew); a confirmation that could not be completed, a reply lost or an unreachable core, keeps the proposal for it.
 */
const unconfirmed = (error: unknown, attempt?: OneClickAttempt): OneClickError =>
  new OneClickError(error instanceof Error ? error.message : String(error),
    attempt && !(error instanceof LoopxError && error.status < 500) ? attempt : undefined);
