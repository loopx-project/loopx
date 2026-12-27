import { compactGoalText, GOAL_SUMMARY_PREFIX } from '../../../daemon/src/adapters/loopx/goal-title';
import type { GoalSurfaceProgress } from '../../../daemon/src/adapters/loopx/goal-progress';
import type { GateCandidateScopeSummary } from './acceptance';
import { t } from '../i18n';
import { statusWord, type GoalState } from './launch';
import { countHostTurnStates, type LoopxAttention, type LoopxGoal } from './status';

export function passedCandidateLabel(scope: GateCandidateScopeSummary): string {
  if (scope.missingCandidateCount || !scope.candidateRefs.length) return t('loopx.progress.dim.unknownCandidate');
  if (scope.candidateRefs.length > 1) return t('loopx.progress.dim.multiCandidate');
  return t('loopx.progress.dim.candidateScope', scope.candidateRefs[0].slice(0, 12));
}

export type GoalStatusTone = 'running' | 'pending' | 'attention' | 'paused' | 'deleted' | 'issue' | 'neutral';

export interface GoalStatusBadge {
  label: string;
  tone: GoalStatusTone;
  /** True only when an observed host turn is actively running. */
  live: boolean;
}

export interface GoalTodoProgress {
  done: number;
  total: number;
  percent: number;
}

export { compactGoalText };

export function goalDisplayTitle(raw: string, objective?: string | null): string {
  const title = compactGoalText(raw.trim().replace(/\s+/g, ' '));
  if (objective && /(?:…|\.\.\.)$/.test(title)) {
    const full = goalDisplayTitle(objective);
    if (full.startsWith(title.replace(/(?:…|\.\.\.)$/, '').trimEnd())) return full;
  }
  return title;
}

/** The daemon's goalCreateRequest persists the first task in the creation language. */
const GOAL_COMPLETION_PREFIXES = ['[P1] 推进目标直到满足：', '[P1] Advance the goal until it is met: '];

export function repeatsCompletion(text: string, completion: string | undefined): boolean {
  return !!completion && GOAL_COMPLETION_PREFIXES.some(prefix => text === prefix + completion);
}

/** System-generated bootstrap / domain-adapter boilerplate that adds zero real Goal context. */
const PLACEHOLDER_GOAL_TEXT = [
  /^initial\s+routing\s+is\s+owned\s+by\s+the\s+connected\s+domain\s+adapter\.?$/i,
  /^improve\s+this\s+project\s+through\s+bounded,\s*verified\s+goal\s+segments\.?$/i,
  /^(?:-\s*)?no\s+explicit\s+goal\s+document\s+was\s+provided\s+during\s+bootstrap\.?$/i,
];

/** Returns true when `raw` is a default bootstrap or routing placeholder rather than real Goal progress. */
export function isPlaceholderGoalText(raw: string | null | undefined): boolean {
  const trimmed = typeof raw === 'string' ? raw.trim() : '';
  if (!trimmed) return true;
  return PLACEHOLDER_GOAL_TEXT.some((pattern) => pattern.test(trimmed));
}

/** Returns true only when todos reflect real decomposition or completion (hides default 0/1 placeholder). */
export function hasMeaningfulGoalProgress(progress: GoalTodoProgress | null | undefined): progress is GoalTodoProgress {
  return Boolean(progress && (progress.total >= 2 || progress.done > 0));
}

/**
 * Normalize a Goal title or candidate summary to detect mechanical boilerplate repetition
 * (e.g. `[P1] Advance goal: <same title>` or truncated prefixes of the Goal title).
 */
function normalizeGoalComparisonText(raw: string): string {
  let text = raw.trim();
  // Strip leading priority markers like "[P1]", "(P0)", "P1:", "P2 -".
  text = text.replace(/^(?:[[(（【]\s*P[0-4]\s*[\])）】]|P[0-4]\s*[:：\-–—])\s*/i, '');
  // Strip mechanical advancement prefixes before comparing against the title.
  text = text.replace(GOAL_SUMMARY_PREFIX, '');
  return text
    .replace(/\s+/g, ' ')
    .replace(/(?:\.\.\.|…)+$/g, '')
    .replace(/[。．.!！?？;；:：,，\s]+$/g, '')
    .trim()
    .toLocaleLowerCase();
}

/** Returns true when `candidate` merely repeats `title` or emits default system boilerplate. */
export function isRedundantGoalSummary(title: string | null | undefined, candidate: string | null | undefined): boolean {
  if (isPlaceholderGoalText(candidate)) return true;
  const normCandidate = candidate ? normalizeGoalComparisonText(candidate) : '';
  if (!normCandidate) return true;
  const normTitle = title ? normalizeGoalComparisonText(title) : '';
  if (!normTitle) return false;
  if (normCandidate === normTitle) return true;
  // Treat truncated prefixes of the title (or tiny punctuation/suffix echoes) as redundant.
  if (normCandidate.length >= 8 && normTitle.startsWith(normCandidate)) return true;
  if (normTitle.length >= 8 && normCandidate.startsWith(normTitle)) {
    return normCandidate.length <= normTitle.length + 4 || /(?:…|\.\.\.)$/.test(title?.trim() ?? '');
  }
  return false;
}

/** Pick the first candidate summary that carries genuinely distinct next-step context beyond `title`. */
export function selectGoalSummary(
  title: string | null | undefined,
  candidates: ReadonlyArray<string | null | undefined>,
): string | null {
  for (const raw of candidates) {
    const trimmed = typeof raw === 'string' ? raw.trim() : '';
    if (trimmed && !isRedundantGoalSummary(title, trimmed)) {
      // Only drop the launcher's fixed completion lead-in for display. Keep the Todo untouched.
      const prefix = GOAL_SUMMARY_PREFIX.exec(trimmed);
      return prefix?.[1] ? trimmed.slice(prefix[0].length) : trimmed;
    }
  }
  return null;
}

export const STALE_EXECUTION_FAILURE_MS = 72 * 60 * 60 * 1000;
const SUPERSEDED_FAILURE_AGE_MS = 24 * 60 * 60 * 1000;

function taskTimestamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function executionTime(item: { updatedAt?: string | null; settledAt?: string | null }) {
  return taskTimestamp(item.updatedAt) ?? taskTimestamp(item.settledAt);
}

/**
 * A failed execution record is stale when it is older than 72h (relative to `now` or the latest
 * task activity), or older than 24h while strictly newer active/completed execution work exists.
 * Missing timestamps never force a fresh failure to look stale.
 */
export function isStaleExecutionFailure(
  item: { status: string; updatedAt?: string | null; settledAt?: string | null },
  tasks: GoalSurfaceProgress['executionTasks'],
  now = Date.now(),
): boolean {
  if (item.status !== 'failed') return false;
  const itemAt = executionTime(item);
  if (itemAt === null) return false;
  const referenceNow = Math.max(now, taskTimestamp(tasks?.updatedAt) ?? 0);
  if (referenceNow - itemAt >= STALE_EXECUTION_FAILURE_MS) return true;
  const hasNewerNonFailed = (tasks?.items ?? []).some(row => {
    if (row.status === 'failed') return false;
    if (row.status !== 'running' && !row.awaitingReview && row.status !== 'completed') return false;
    const rowAt = executionTime(row);
    return rowAt !== null && rowAt > itemAt;
  });
  return hasNewerNonFailed && (referenceNow - itemAt >= SUPERSEDED_FAILURE_AGE_MS);
}

export function executionNext(tasks: GoalSurfaceProgress['executionTasks'], now = Date.now()) {
  if (!tasks) return null;
  const { focus, items } = tasks;
  // A refreshed list does not make an undated failure current.
  const current = (row: typeof items[number]) => row.status !== 'failed'
    || (executionTime(row) !== null && !isStaleExecutionFailure(row, tasks, now));
  const item = (focus && current(focus) ? focus : null)
    ?? items.find(row => row.status === 'failed' && current(row))
    ?? items.find(row => row.awaitingReview && row.status !== 'failed')
    ?? items.find(row => row.status === 'running')
    ?? focus ?? items.find(row => row.status === 'failed');
  if (!item) return null;
  const stale = isStaleExecutionFailure(item, tasks, now);
  const undated = item.status === 'failed' && executionTime(item) === null;
  const action = item.status === 'failed' ? 'fix' : item.awaitingReview ? 'verify' : 'follow';
  const title = undated ? t('loopx.home.undatedFailureTitle', item.title)
    : stale ? t('loopx.home.staleFailureTitle', item.title) : t(`loopx.delivery.${action}`, item.title);
  return { item, title, stale, secondary: stale || undated };
}

export function progressSegments(done: number, total: number, limit: number) {
  const count = Math.min(total, limit);
  return Array.from({ length: count }, (_, i) => (i + 1) * total <= done * count);
}

export function executionSummary(tasks: LoopxGoal['executionTasks'], withRatio = false) {
  if (!tasks?.total) return null;
  const other = tasks.total - tasks.running - tasks.completed - tasks.awaitingReview - tasks.failed;
  return [
    tasks.failed && t('loopx.delivery.failed', tasks.failed),
    tasks.awaitingReview && t('loopx.delivery.review', tasks.awaitingReview),
    tasks.running && t('loopx.delivery.running', tasks.running),
    (!withRatio || tasks.completed === tasks.total) && tasks.completed && t('loopx.delivery.done', tasks.completed),
    other > 0 && t('loopx.delivery.other', other),
  ].filter(Boolean).join(' · ');
}

/** Resolve truthful status label, semantic tone, and observed-liveness cue for a Goal. */
export function goalStatusInfo(opts: {
  missing?: boolean;
  goal?: LoopxGoal | null;
  state?: GoalState | null;
  attention?: LoopxAttention | null;
  freshness?: 'fresh' | 'unavailable' | null;
}): GoalStatusBadge | null {
  if (opts.missing) {
    return { label: t('sidebar.loopxDeleted'), tone: 'deleted', live: false };
  }
  const activation = opts.goal?.activationState ?? opts.state?.activation ?? null;
  const rawStatus = opts.state?.status ?? opts.goal?.status ?? opts.attention?.status ?? null;
  if (activation === 'stopped' || rawStatus === 'stopped') {
    return { label: t('loopx.stoppedShort'), tone: 'paused', live: false };
  }
  if (!rawStatus) {
    if (opts.freshness === 'unavailable') {
      return { label: t('loopx.goal.status.unknown'), tone: 'issue', live: false };
    }
    return null;
  }

  const label = statusWord(rawStatus);
  const observedLive = countHostTurnStates(opts.goal?.hostTurns).live > 0;
  const waitingOnUser =
    rawStatus === 'active_state_user_gate'
    || rawStatus === 'active_state_user_todo'
    || opts.attention?.waitingOn === 'user'
    || opts.attention?.waitingOn === 'owner';

  if (waitingOnUser) {
    return { label, tone: 'attention', live: observedLive };
  }
  if (
    rawStatus === 'state_incomplete'
    || rawStatus === 'state_projection_gap'
    || rawStatus === 'run_artifact_missing'
  ) {
    return { label, tone: 'issue', live: false };
  }
  if (rawStatus === 'active' || observedLive) {
    return { label, tone: 'running', live: observedLive };
  }
  if (
    rawStatus === 'connected_without_run'
    || rawStatus === 'active_state_agent_todo'
    || rawStatus === 'state_refreshed'
  ) {
    return { label, tone: 'pending', live: false };
  }
  return { label, tone: 'neutral', live: false };
}

/** Compute bounded todo completion counts and percentage from live Goal bar state or cached attention. */
export function goalTodoProgress(
  state: GoalState | null | undefined,
  attention: LoopxAttention | null | undefined,
): GoalTodoProgress | null {
  const total = state
    ? state.agentTodos.total + state.userTodos.total
    : attention
      ? attention.agentTodos.total + attention.userTodos.total
      : null;
  const done = state
    ? state.agentTodos.total + state.userTodos.total - state.agentTodos.open - state.userTodos.open
    : attention
      ? attention.agentTodos.done + attention.userTodos.done
      : null;
  if (total === null || done === null) return null;
  const safeTotal = Math.max(0, total);
  const safeDone = Math.max(0, Math.min(safeTotal, done));
  const percent = safeTotal > 0 ? Math.min(100, Math.round((safeDone / safeTotal) * 100)) : 0;
  return { done: safeDone, total: safeTotal, percent };
}
