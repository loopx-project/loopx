import type { Thread } from '../api';
import { t } from '../i18n';
import { gateCounts } from './acceptance';
import { goalConversation, type GoalSection } from './goal-navigation';
import { executionSummary, goalDisplayTitle, goalStatusInfo, goalTodoProgress, hasMeaningfulGoalProgress, isPlaceholderGoalText, selectGoalSummary, type GoalStatusBadge, type GoalTodoProgress } from './goal-summary';
import { countHostTurnStates, needsYouGoalIds, sortGoalTree, type LoopxAttention, type LoopxGoal } from './status';

/** Local UI filter category for the dedicated Goals directory page. */
const buckets = ['needs_you', 'running', 'idle', 'done'] as const;
type GoalBucket = typeof buckets[number];
export type GoalsPageFilter = 'all' | GoalBucket;

export interface GoalsDirectoryItem {
  goal: LoopxGoal;
  title: string;
  bucket: GoalBucket;
  attention: LoopxAttention | null;
  boundThread: Thread | null;
  status: GoalStatusBadge | null;
  progress: GoalTodoProgress | null;
  progressBasis: 'acceptance' | 'todos' | 'dispatch' | null;
  summary: string | null;
  localDispatchSummary: string | null;
  needsYou: boolean;
  isPaused: boolean;
  registeredAgents: readonly string[];
  updatedAt: string | null;
}

export type GoalsFilterCounts = Record<GoalsPageFilter, number>;

/** Reload-safe hash address for a Goal opened inside the dedicated Goals reader. */
export function goalReaderHash(goalId: string, section: GoalSection = 'overview'): string {
  return `#/goals/${encodeURIComponent(goalId)}/${section}`;
}

/** Synchronize an active Goals reader request's section without cross-Goal bleed or no-op updates. */
export function syncGoalReaderSection<T extends { goalId: string | null; section?: GoalSection | null }>(
  current: T | null,
  goalId: string,
  section: GoalSection,
): T | null {
  if (!current || current.goalId !== goalId || current.section === section) return current;
  return { ...current, section };
}

export function visibleGoalFilterIds(counts: GoalsFilterCounts): GoalsPageFilter[] {
  return ['all', ...buckets.filter(id => counts[id] > 0)];
}

/** Safely falls back to `all` if the selected conditional filter drops to zero. */
export function resolveActiveGoalFilter(filter: GoalsPageFilter, counts: GoalsFilterCounts): GoalsPageFilter {
  return visibleGoalFilterIds(counts).includes(filter) ? filter : 'all';
}

/** Shared typed paused predicate so sidebar badges and GoalsPage buckets never diverge. */
export function isGoalPaused(goal: Pick<LoopxGoal, 'activationState'> & { status?: string | null }): boolean {
  return goal.activationState === 'stopped' || goal.status === 'stopped';
}

// Use the inventory projection only. Opening the directory never fetches a tree per Goal.
function directoryTree(goal: LoopxGoal) {
  const observation = goal.acceptance;
  if (!observation || observation.goalId !== goal.goalId || observation.coverage === 'unavailable' || observation.truncated) return null;
  return observation.contract?.acceptanceTree ?? null;
}

function isFinished(goal: LoopxGoal): boolean {
  return [goal.status, goal.activationState, goal.lifecyclePhase].some(value =>
    value === 'completed' || value === 'done' || value === 'archived');
}

/** Shared typed attention predicate combining attention rows and Goal status tone. */
export function isGoalNeedsYou(
  goal: LoopxGoal,
  attention: LoopxAttention | null,
  needsIds?: ReadonlySet<string>,
  status: GoalStatusBadge | null = goalStatusInfo({ goal, attention }),
  boundThread?: Thread | null,
): boolean {
  if (isGoalPaused(goal) || isFinished(goal)) return false;
  const inAttention = needsIds
    ? needsIds.has(goal.goalId)
    : Boolean(attention && (attention.userTodos.open > 0 || attention.waitingOn === 'user' || attention.waitingOn === 'owner'));
  return !!boundThread?.waiting || inAttention || status?.tone === 'attention'
    || Boolean(directoryTree(goal)?.pendingOwnerGate)
    || [goal.status, attention?.status].some(value =>
      value === 'blocked' || value === 'awaiting_approval' || value === 'pending_approval'
      || value === 'active_state_user_gate' || value === 'active_state_user_todo');
}

/** One set for the directory count and the corresponding Goal headings. */
export function directoryNeedsYouIds(goals: readonly LoopxGoal[], attention: readonly LoopxAttention[], threads: readonly Thread[] = []): Set<string> {
  const attentionById = new Map(attention.map((item) => [item.goalId, item]));
  const needsIds = needsYouGoalIds([...attention]);
  const liveThreads = [...threads];
  const ids = new Set<string>();
  for (const goal of goals) {
    if (isGoalNeedsYou(goal, attentionById.get(goal.goalId) ?? null, needsIds, undefined, goalConversation(goal.goalId, liveThreads))) {
      ids.add(goal.goalId);
    }
  }
  return ids;
}

/** Count non-paused Goals waiting on the owner, shared between Sidebar entry and GoalsPage. */
export function countNeedsYouGoals(goals: readonly LoopxGoal[], attention: readonly LoopxAttention[], threads: readonly Thread[] = []): number {
  return directoryNeedsYouIds(goals, attention, threads).size;
}

/** Fallback count when only slim sidebar Goal rows and precomputed needsYou IDs are available. */
export function countSidebarNeedsYou(
  goals: readonly (Pick<LoopxGoal, 'goalId' | 'activationState'> & { status?: string | null })[],
  needsYouIds: ReadonlySet<string>,
): number {
  let count = 0;
  for (const goal of goals) {
    if (!isGoalPaused(goal) && needsYouIds.has(goal.goalId)) count += 1;
  }
  return count;
}

function newestTimestamp(values: ReadonlyArray<string | null | undefined>): string | null {
  let bestMs = -Infinity;
  let bestRaw: string | null = null;
  for (const raw of values) {
    if (!raw) continue;
    const ms = Date.parse(raw);
    if (Number.isFinite(ms) && ms > bestMs) {
      bestMs = ms;
      bestRaw = raw;
    }
  }
  return bestRaw;
}

export function buildGoalsDirectory(
  goals: readonly LoopxGoal[],
  attention: readonly LoopxAttention[],
  threads: readonly Thread[],
): GoalsDirectoryItem[] {
  const ordered = sortGoalTree([...goals]);
  const attentionById = new Map(attention.map((item) => [item.goalId, item]));
  const needsIds = needsYouGoalIds([...attention]);
  const liveThreads = [...threads];

  const items: GoalsDirectoryItem[] = ordered.map((goal) => {
    const att = attentionById.get(goal.goalId) ?? null;
    const boundThread = goalConversation(goal.goalId, liveThreads);
    const status = goalStatusInfo({ goal, attention: att });
    const tasks = goal.executionTasks;
    const title = goalDisplayTitle(goal.title, goal.objective) || goal.goalId;
    const isPaused = isGoalPaused(goal);
    const finished = isFinished(goal);
    const needsYou = isGoalNeedsYou(goal, att, needsIds, status, boundThread);
    const live = !isPaused && (tasks?.running || goal.activeRun || countHostTurnStates(goal.hostTurns).live > 0 || boundThread?.status === 'running');
    const bucket = finished ? 'done' : needsYou ? 'needs_you' : live ? 'running' : 'idle';
    const tree = directoryTree(goal);
    const gates = tree?.gates.length ? gateCounts(tree) : null;
    const dispatchSummary = executionSummary(tasks, true);
    const localDispatchSummary = tasks?.total ? executionSummary(tasks, false) : null;
    const summary = !isPaused && tree?.pendingOwnerGate
      ? t('loopx.distance.headline.awaitingOwner')
      : gates ? t('loopx.accept.tree.gatesSummary', gates.passed, gates.total)
      : dispatchSummary ?? selectGoalSummary(title, [
          goal.latestProgress,
          needsYou ? att?.topTodo?.text : null, goal.latestOutcome, att?.nextAction, att?.topTodo?.text, goal.objective,
        ].map(value => value && goalDisplayTitle(value)));
    const todoProgress = goalTodoProgress(null, att);
    let progress: GoalTodoProgress | null;
    let progressBasis: GoalsDirectoryItem['progressBasis'];
    let secondaryDispatch: string | null;
    if (gates && gates.total > 0) {
      progress = { done: gates.passed, total: gates.total, percent: Math.round(100 * gates.passed / gates.total) };
      progressBasis = 'acceptance';
      secondaryDispatch = localDispatchSummary;
    } else if (hasMeaningfulGoalProgress(todoProgress)) {
      progress = todoProgress;
      progressBasis = 'todos';
      secondaryDispatch = localDispatchSummary;
    } else if (tasks?.total) {
      progress = { done: tasks.completed, total: tasks.total, percent: Math.round(100 * tasks.completed / tasks.total) };
      progressBasis = 'dispatch';
      secondaryDispatch = null;
    } else {
      progress = todoProgress;
      progressBasis = todoProgress ? 'todos' : null;
      secondaryDispatch = null;
    }
    const registeredAgents = goal.registeredAgents ?? [];
    const updatedAt = newestTimestamp([tasks?.updatedAt, goal.progressAt, att?.lastActivityAt, boundThread?.updatedAt, goal.updatedAt]);

    return {
      goal,
      title,
      bucket,
      attention: att,
      boundThread,
      status,
      progress,
      progressBasis,
      summary,
      localDispatchSummary: secondaryDispatch,
      needsYou,
      isPaused,
      registeredAgents,
      updatedAt,
    };
  });

  // Keep the newest activity first within each group, then preserve tree order.
  return items
    .map((item, index) => ({ item, index }))
    .sort((a, b) => {
      const rankDiff = buckets.indexOf(a.item.bucket) - buckets.indexOf(b.item.bucket) || Number(a.item.isPaused) - Number(b.item.isPaused);
      if (rankDiff !== 0) return rankDiff;
      const aMs = a.item.updatedAt ? Date.parse(a.item.updatedAt) : NaN;
      const bMs = b.item.updatedAt ? Date.parse(b.item.updatedAt) : NaN;
      if (Number.isFinite(aMs) && Number.isFinite(bMs) && aMs !== bMs) return bMs - aMs;
      if (Number.isFinite(aMs) && !Number.isFinite(bMs)) return -1;
      if (!Number.isFinite(aMs) && Number.isFinite(bMs)) return 1;
      return a.index - b.index;
    })
    .map((entry) => entry.item);
}

// A live worker can coexist with a blocked sibling. Keep the attention badge and both filters.
function alsoRunning(item: GoalsDirectoryItem) {
  return item.bucket === 'needs_you' && !!item.goal.executionTasks?.running;
}

/** Count Goals per filter bucket for segmented filter tab badges. */
export function countGoalsByFilter(items: readonly GoalsDirectoryItem[]): GoalsFilterCounts {
  const counts = { all: items.length, needs_you: 0, running: 0, idle: 0, done: 0 };
  for (const item of items) {
    counts[item.bucket]++;
    if (alsoRunning(item)) counts.running++;
  }
  return counts;
}

/** Filter projected Goals by status bucket and case-insensitive search query. */
export function filterGoalsDirectory(
  items: readonly GoalsDirectoryItem[],
  filter: GoalsPageFilter,
  query: string,
): GoalsDirectoryItem[] {
  const q = query.trim().toLocaleLowerCase();
  return items.filter((item) => {
    if (filter !== 'all' && item.bucket !== filter && !(filter === 'running' && alsoRunning(item))) return false;
    if (!q) return true;
    const objective = item.goal.objective && !isPlaceholderGoalText(item.goal.objective)
      ? item.goal.objective
      : '';
    const haystack = [
      item.title,
      item.goal.title,
      item.goal.goalId,
      item.summary ?? '',
      item.attention?.topTodo?.text ?? '',
      item.attention?.nextAction ?? '',
      objective,
      item.boundThread?.cwd ?? '',
      ...item.registeredAgents,
    ]
      .join(' ')
      .toLocaleLowerCase();
    return haystack.includes(q);
  });
}

/** Compact disambiguator shown only when two visible rows share the exact same title. */
export function duplicateGoalDisambiguators(items: readonly GoalsDirectoryItem[]): Map<string, string> {
  const groups = new Map<string, GoalsDirectoryItem[]>();
  for (const item of items) {
    const key = item.title.trim().toLocaleLowerCase();
    const list = groups.get(key);
    if (list) list.push(item);
    else groups.set(key, [item]);
  }
  const suffixes = new Map<string, string>();
  for (const group of groups.values()) {
    if (group.length < 2) continue;
    const agentLabels = group.map((item) => item.registeredAgents.join(', '));
    const uniqueAgents = new Set(agentLabels.filter(Boolean));
    const canUseAgents = agentLabels.every(Boolean) && uniqueAgents.size === group.length;
    for (let i = 0; i < group.length; i += 1) {
      const item = group[i]!;
      const fallback = item.goal.goalId.length > 8 ? item.goal.goalId.slice(0, 6) : item.goal.goalId;
      suffixes.set(item.goal.goalId, canUseAgents ? agentLabels[i]! : fallback);
    }
  }
  return suffixes;
}
