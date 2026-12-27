import type { Api } from '../api';
import { t } from '../i18n';
import type { LoopDiscoveryCandidate } from './discovery';
import { goalDraftInput, type GoalDraftResult } from './goal-draft';
import { applyGoal, LoopxError, mayHaveLaunched, previewGoal, uploadLaunchFiles, type ApplyInput, type GoalPermission, type LaunchImage, type LaunchInput, type StagedLaunchUploads } from './launch';

export type OneClickRow = Pick<LoopDiscoveryCandidate, 'id' | 'title' | 'objective' | 'completion' | 'boundary' | 'cwd'> & { category?: LoopDiscoveryCandidate['category']; evidence?: string };
export interface OneClickSource {
  /** A starter template id, or a discovery candidate. */
  template?: string;
  row: OneClickRow;
  cwd: string | null;
}
/**
 * A click whose confirmation did not finish. The core has reviewed this proposal, and the daemon confirms a proposal
 * at most once, so the next click confirms the same one instead of reviewing another: a reply the browser lost does
 * not become a second Goal.
 */
export interface OneClickAttempt {
  /** What was reviewed, for a second review of the same content when the daemon no longer knows the proposal. */
  launch: LaunchInput;
  proposalId: string;
  /** The Goal identity returned at review, used to reject a different managed receiver on apply. */
  goalId?: string;
  title: string;
  generatedBy: 'model' | 'rules';
}

/** The click failed. `attempt` is set when the core has reviewed a proposal that was not confirmed: the next click confirms it. */
export class OneClickError extends Error {
  constructor(message: string, readonly attempt?: OneClickAttempt, readonly code?: string) { super(message); }
}

export interface CreatedLoop {
  unconfirmed?: boolean;
  threadId: string;
  goalId: string;
  title: string;
  /** Whether the configured model wrote the texts, or the static draft was used. */
  generatedBy: 'model' | 'rules';
}

const usable = (value: unknown): value is GoalDraftResult => {
  const result = value as Partial<GoalDraftResult> | null;
  return !!result && typeof result === 'object' && typeof result.title === 'string' && typeof result.objective === 'string' && !!result.objective.trim()
    && typeof result.completion === 'string' && typeof result.boundary === 'string';
};

// Keep the proposal (and its upload cache) across continuation changes. The daemon
// can reconcile an applied proposal or reject a change to an unconfirmed preview.
export function needsLaunchReview(
  permission: GoalPermission,
  reviewed: { executorId: string } | undefined,
  selected?: GoalPermission,
  confirmedDefault = false,
) {
  if (permission === 'read_only') return true;
  if (!reviewed) return false;
  if (permission !== 'full_access') return true;
  return selected !== permission && !(selected === undefined && confirmedDefault);
}

function retryFor(attempt: OneClickAttempt | undefined,
  next: Pick<LaunchInput, 'agent' | 'permission' | 'cwd' | 'unrestrictedExecutor' | 'model' | 'effort'>) {
  if (!attempt || attempt.launch.agent !== next.agent || attempt.launch.permission !== next.permission
    || attempt.launch.cwd !== next.cwd || attempt.launch.unrestrictedExecutor !== next.unrestrictedExecutor) return undefined;
  // OAR reviews are bound to the exact model and effort; changing either requires a fresh proposal.
  if (next.unrestrictedExecutor && ((attempt.launch.model ?? null) !== (next.model ?? null)
    || (attempt.launch.effort ?? null) !== (next.effort ?? null))) return undefined;
  return attempt;
}

/** Keep the card's goal and permission boundary if the configured drafter is unavailable. */
export async function createLoopOneClick(input: {
  api: Pick<Api, 'goalDraft'>;
  token: string | undefined;
  /** The draft agent of the composer, with its model and effort; the Goal runs on it. */
  agent: string;
  permission: GoalPermission;
  model?: string | null;
  effort?: string | null;
  /** Available reviewedLaunch OAR executor selected in the composer. */
  unrestrictedExecutor?: string;
  source: OneClickSource;
  continueGoal?: boolean;
  /** The attempt an earlier click left for this card: its proposal is confirmed, nothing is drafted or reviewed again. */
  retry?: OneClickAttempt;
  signal?: AbortSignal;
  /** Lets the caller show "drafting" before "creating". */
  onPhase?: (phase: 'drafting' | 'creating') => void;
}): Promise<CreatedLoop> {
  const { row } = input.source;
  const cwd = row.cwd ?? input.source.cwd;
  if (!cwd) throw new OneClickError(t('loopx.goal.workspaceMissing'));
  const retry = retryFor(input.retry, { agent: input.agent, permission: input.permission, cwd,
    unrestrictedExecutor: input.unrestrictedExecutor, model: input.model, effort: input.effort });
  let reviewed: Pick<OneClickAttempt, 'launch' | 'generatedBy'>;
  if (retry) {
    reviewed = { generatedBy: retry.generatedBy, launch: { ...retry.launch, continueGoal: input.continueGoal } };
  } else {
    const draft = goalDraftInput(row, cwd, input.source.template, { agent: input.agent, model: input.model });
    let generated: GoalDraftResult = {
      title: draft.draft.title ?? row.title,
      objective: draft.draft.objective,
      completion: draft.draft.completion ?? '',
      boundary: draft.draft.boundary ?? '',
      generatedBy: 'rules',
    };
    input.onPhase?.('drafting');
    try {
      const result = await input.api.goalDraft(draft, input.signal);
      if (usable(result)) generated = result;
    } catch { /* the static draft is created as it was */ }
    reviewed = {
      launch: { agent: input.agent, cwd, permission: input.permission,
        objective: generated.objective, title: draft.draft.title, completion: generated.completion, boundary: generated.boundary,
        ...(input.unrestrictedExecutor ? {
          unrestrictedExecutor: input.unrestrictedExecutor, model: input.model ?? null, effort: input.effort ?? null,
        } : {}),
        ...(input.continueGoal === false ? { continueGoal: false } : {}) },
      generatedBy: generated.generatedBy,
    };
  }
  input.onPhase?.('creating');
  const { attempt, done } = await confirmGoal({ token: input.token, ...reviewed,
    apply: {
      agent: input.agent,
      permission: input.permission,
      ...(input.model ? { model: input.model } : {}),
      ...(input.effort ? { effort: input.effort } : {}),
    },
    retry, signal: input.signal });
  return { threadId: done.threadId, goalId: done.goalId, title: attempt.title,
    ...(done.delivery === 'uncertain' ? { unconfirmed: true } : {}),
    generatedBy: attempt.generatedBy };
}

/**
 * Confirms a Goal: the proposal an earlier click left, else a fresh review of `launch`. A proposal is
 * confirmed at most once, so a reply the browser lost does not become a second Goal. A refusal ends the
 * attempt (nothing is left to continue); a confirmation that could not be completed keeps the proposal for
 * the next click.
 */
async function confirmGoal(input: {
  token: string | undefined;
  launch: LaunchInput;
  apply: Omit<ApplyInput, 'proposalId'>;
  videos?: readonly File[];
  /** What wrote the texts, for the notice after a starter's creation; rules when left out. */
  generatedBy?: OneClickAttempt['generatedBy'];
  /** The attempt an earlier click left: its proposal is confirmed, nothing is reviewed again. */
  retry?: OneClickAttempt;
  signal?: AbortSignal;
  /** The proposal as soon as the core reviewed it, so a failure that follows leaves it for the next click. */
  onAttempt?: (attempt: OneClickAttempt) => void;
}): Promise<{ attempt: OneClickAttempt; done: Awaited<ReturnType<typeof applyGoal>> }> {
  let attempt = input.retry;
  if (!attempt) {
    const preview = await previewGoal(input.token, input.launch, input.signal);
    attempt = { launch: input.launch, proposalId: preview.proposalId, goalId: preview.goalId,
      title: preview.title, generatedBy: input.generatedBy ?? 'rules' };
  }
  input.onAttempt?.(attempt);
  const stagedUploads = input.apply.stagedUploads
    ?? (input.videos?.length ? await uploadLaunchFiles(input.token, input.videos, input.signal, attempt) : undefined);
  for (let reviewed = 0; ; reviewed++) {
    try {
      const done = await applyGoal(input.token, {
        ...input.apply,
        ...(input.launch.unrestrictedExecutor ? { unrestrictedExecutor: input.launch.unrestrictedExecutor } : {}),
        ...(stagedUploads ? { stagedUploads } : {}),
        ...(input.launch.continueGoal === false ? { continueGoal: false } : {}),
        proposalId: attempt.proposalId,
      });
      if (input.launch.unrestrictedExecutor && attempt.goalId && done.goalId !== attempt.goalId) {
        throw new LoopxError(t('loopx.goal.checkManagedLaunch'), 409, 'managed_launch_unconfirmed');
      }
      return { attempt, done };
    } catch (error) {
      // The daemon no longer knows the proposal (it restarted, or this is another daemon): the same content is reviewed once more, and that confirmed.
      if (reviewed > 0 || !(error instanceof LoopxError) || error.code !== 'preview_expired') throw unconfirmed(error, attempt);
      try {
        const preview = await previewGoal(input.token, input.launch, input.signal);
        attempt = { ...attempt, launch: input.launch, proposalId: preview.proposalId, goalId: preview.goalId, title: preview.title };
        input.onAttempt?.(attempt);
      } catch (error) { throw unconfirmed(error); }
    }
  }
}

/**
 * A Goal from what the person wrote in the composer, created at once with the agent, permission and
 * directory chosen there, without another question. The pictures attached go with its first message.
 * Editing the objective, agent, permission or workspace starts a new proposal.
 */
export async function createGoalFromComposer(input: {
  token: string | undefined;
  launch: LaunchInput;
  model?: string | null;
  effort?: string | null;
  /** Pictures attached in the composer, for the Goal's first message. */
  images?: LaunchImage[];
  /** Videos or files attached in the composer, streamed into staging and adopted into the managed session. */
  videos?: readonly File[];
  stagedUploads?: StagedLaunchUploads;
  retry?: OneClickAttempt;
  signal?: AbortSignal;
  onAttempt?: (attempt: OneClickAttempt) => void;
}): Promise<{ attempt: OneClickAttempt; done: Awaited<ReturnType<typeof applyGoal>> }> {
  const launch: LaunchInput = input.launch.unrestrictedExecutor ? {
    ...input.launch,
    // OAR preview binds the reviewed proposal to the exact model and effort, including an explicit null.
    model: input.launch.model ?? input.model ?? null,
    effort: input.launch.effort ?? input.effort ?? null,
  } : input.launch;
  const retry = input.retry?.launch.objective === launch.objective ? retryFor(input.retry, launch) : undefined;
  const applyModel = launch.unrestrictedExecutor ? launch.model : input.model;
  const applyEffort = launch.unrestrictedExecutor ? launch.effort : input.effort;
  return confirmGoal({
    videos: input.videos,
    token: input.token,
    launch,
    retry,
    signal: input.signal,
    onAttempt: input.onAttempt,
    apply: {
      agent: launch.agent,
      permission: launch.permission,
      ...(applyModel ? { model: applyModel } : {}),
      ...(applyEffort ? { effort: applyEffort } : {}),
      ...(input.images?.length ? { images: input.images } : {}),
      ...(input.stagedUploads ? { stagedUploads: input.stagedUploads } : {}),
    },
  });
}

/**
 * The failure of a click, with the attempt the next click continues. A refusal ends the attempt (the next click reviews
 * anew); a confirmation that could not be completed, a reply lost or an unreachable core, keeps the proposal for it.
 */
const unconfirmed = (error: unknown, attempt?: OneClickAttempt): OneClickError =>
  new OneClickError(error instanceof Error ? error.message : String(error),
    mayHaveLaunched(error) ? attempt : undefined,
    error instanceof LoopxError ? error.code : undefined);
