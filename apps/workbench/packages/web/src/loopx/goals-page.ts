import type { Thread } from '../api';
import { t } from '../i18n';
import { gateCounts } from './acceptance';
import { goalConversation, type GoalSection } from './goal-navigation';
import { goalStatusInfo, goalTodoProgress, isPlaceholderGoalText, selectGoalSummary, type GoalStatusBadge, type GoalTodoProgress } from './goal-summary';
import { needsYouGoalIds, sortGoalTree, type LoopxAttention, type LoopxGoal } from './status';

/** Local UI filter category for the dedicated Goals directory page. */
export type GoalsPageFilter = 'all' | 'needs_you' | 'active' | 'paused';

export interface GoalsDirectoryItem {
  goal: LoopxGoal;
  title: string;
  attention: LoopxAttention | null;
  boundThread: Thread | null;
  status: GoalStatusBadge | null;
  progress: GoalTodoProgress | null;
  summary: string | null;
  needsYou: boolean;
  isPaused: boolean;
  registeredAgents: readonly string[];
  updatedAt: string | null;
}

export interface GoalsFilterCounts {
  all: number;
  needs_you: number;
  active: number;
  paused: number;
}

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

/** Visible filter tabs: always keep `all` and `active`; show `needs_you` and `paused` only when non-empty. */
export function visibleGoalFilterIds(counts: GoalsFilterCounts): GoalsPageFilter[] {
  const ids: GoalsPageFilter[] = ['all'];
  if (counts.needs_you > 0) ids.push('needs_you');
  ids.push('active');
  if (counts.paused > 0) ids.push('paused');
  return ids;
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

/** Shared typed attention predicate combining attention rows and Goal status tone. */
export function isGoalNeedsYou(
  goal: LoopxGoal,
  attention: LoopxAttention | null,
  needsIds?: ReadonlySet<string>,
  status: GoalStatusBadge | null = goalStatusInfo({ goal, attention }),
): boolean {
  if (isGoalPaused(goal)) return false;
  const inAttention = needsIds
    ? needsIds.has(goal.goalId)
    : Boolean(attention && (attention.userTodos.open > 0 || attention.waitingOn === 'user' || attention.waitingOn === 'owner'));
  return inAttention || status?.tone === 'attention' || Boolean(directoryTree(goal)?.pendingOwnerGate);
}

/** One set for the directory count and the corresponding Goal headings. */
export function directoryNeedsYouIds(goals: readonly LoopxGoal[], attention: readonly LoopxAttention[]): Set<string> {
  const attentionById = new Map(attention.map((item) => [item.goalId, item]));
  const needsIds = needsYouGoalIds([...attention]);
  const ids = new Set<string>();
  for (const goal of goals) {
    if (isGoalNeedsYou(goal, attentionById.get(goal.goalId) ?? null, needsIds)) ids.add(goal.goalId);
  }
  return ids;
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

function itemPriorityRank(item: GoalsDirectoryItem): number {
  if (item.needsYou) return 0;
  if (!item.isPaused && item.status?.live) return 1;
  if (!item.isPaused) return 2;
  return 3;
}

/**
 * Project Core Goals, attention rows, and live local Loop thread bindings into a unified,
 * owner-readable list sorted by urgency (needs you -> live active -> active -> paused).
 */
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
    const title = goal.title.trim() || goal.goalId;
    const isPaused = isGoalPaused(goal);
    const needsYou = isGoalNeedsYou(goal, att, needsIds, status);
    const tree = directoryTree(goal);
    const gates = tree?.gates.length ? gateCounts(tree) : null;
    const summary = !isPaused && tree?.pendingOwnerGate
      ? t('loopx.distance.headline.awaitingOwner')
      : gates && !needsYou
        ? t('loopx.accept.tree.gatesSummary', gates.passed, gates.total)
        : selectGoalSummary(title, [att?.topTodo?.text, att?.nextAction, goal.objective]);
    // Do not put a competing Todo fraction beside acceptance progress.
    const progress = gates ? null : goalTodoProgress(null, att);
    const registeredAgents = goal.registeredAgents ?? [];
    const updatedAt = newestTimestamp([att?.lastActivityAt, boundThread?.updatedAt, goal.updatedAt]);

    return {
      goal,
      title,
      attention: att,
      boundThread,
      status,
      progress,
      summary,
      needsYou,
      isPaused,
      registeredAgents,
      updatedAt,
    };
  });

  // Stable priority sort: needs_you first, then active (live first), then paused; ties keep newest activity / tree order.
  return items
    .map((item, index) => ({ item, index }))
    .sort((a, b) => {
      const rankDiff = itemPriorityRank(a.item) - itemPriorityRank(b.item);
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

/** Count Goals per filter bucket for segmented filter tab badges. */
export function countGoalsByFilter(items: readonly GoalsDirectoryItem[]): GoalsFilterCounts {
  let needs_you = 0;
  let active = 0;
  let paused = 0;
  for (const item of items) {
    if (item.needsYou) needs_you += 1;
    if (item.isPaused) paused += 1;
    else active += 1;
  }
  return { all: items.length, needs_you, active, paused };
}

/** Filter projected Goals by status bucket and case-insensitive search query. */
export function filterGoalsDirectory(
  items: readonly GoalsDirectoryItem[],
  filter: GoalsPageFilter,
  query: string,
): GoalsDirectoryItem[] {
  const q = query.trim().toLocaleLowerCase();
  return items.filter((item) => {
    if (filter === 'needs_you' && !item.needsYou) return false;
    if (filter === 'active' && item.isPaused) return false;
    if (filter === 'paused' && !item.isPaused) return false;
    if (!q) return true;
    const objective = item.goal.objective && !isPlaceholderGoalText(item.goal.objective)
      ? item.goal.objective
      : '';
    const haystack = [
      item.title,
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
