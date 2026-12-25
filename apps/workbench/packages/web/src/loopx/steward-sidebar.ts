import type {
  StewardInlineCard,
  StewardLedgerItem,
  StewardLedgerSnapshot,
  StewardSourceHealthEntry,
} from '../api';
import { t } from '../i18n';
import { isBridgeListenerLive, type LarkBridgeSnapshot } from './lark-bridge';
import type { LoopxAttention, LoopxGoal } from './status';
import {
  formatFreeTextQuestionTitle,
  type StewardBoardModel,
  type StewardInProgressEntry,
  type StewardNeedsYouEntry,
  type StewardPendingReviewEntry,
} from './steward-board';
import { cleanCardDisplayText, redactRawPathsInText } from './supervision';

/** Maximum Goal Steward rows shown before collapsing the rest behind a disclosure toggle. */
export const DEFAULT_VISIBLE_GOAL_STEWARDS = 3;

export type StewardSidebarDispatchFilter = 'all' | 'running' | 'review';

export type StewardSidebarGoalInput = Pick<
  LoopxGoal,
  | 'goalId'
  | 'title'
  | 'activationState'
  | 'updatedAt'
  | 'hostTurns'
  | 'subagentActivity'
  | 'hostWorkerObservations'
> & {
  status?: string | null;
};

export interface StewardSidebarGoalEntry {
  goalId: string;
  title: string;
  tone: 'waiting' | 'running' | 'idle';
  pendingCount: number;
  updatedAt: string | null;
  active: boolean;
}

export interface StewardSidebarNeedEntry {
  id: string;
  title: string;
  subtitle: string | null;
  goalId: string | null;
  threadId: string | null;
  active: boolean;
  entry: StewardNeedsYouEntry;
}

export interface StewardSidebarDispatchEntry {
  id: string;
  bucket: 'running' | 'review';
  tone: 'running' | 'review' | 'waiting' | 'muted';
  title: string;
  subtitle: string | null;
  timeLabel: string;
  updatedAt: string | null;
  taskId: string | null;
  threadId: string | null;
  goalId: string | null;
  sessionTarget: StewardLedgerItem['jumpTarget'];
  active: boolean;
}

export interface StewardSidebarFooterItem {
  id: string;
  title: string;
  meta: string;
  kind: 'monitor' | 'done';
  jumpTarget: StewardLedgerItem['jumpTarget'];
}

export interface StewardSidebarBridgeState {
  visible: boolean;
  status: 'connected' | 'connecting' | 'disconnected' | 'unknown' | 'hidden';
  label: string;
  title: string;
}

export interface StewardSidebarModel {
  globalPendingCount: number;
  globalActive: boolean;
  showGlobalRow: boolean;
  goalStewards: StewardSidebarGoalEntry[];
  shownGoals: StewardSidebarGoalEntry[];
  hiddenGoalCount: number;
  totalMatchingGoals: number;
  needsYou: StewardSidebarNeedEntry[];
  runningItems: StewardSidebarDispatchEntry[];
  reviewItems: StewardSidebarDispatchEntry[];
  filteredDispatched: StewardSidebarDispatchEntry[];
  runningCount: number | null;
  reviewCount: number | null;
  staleBacklogCount: number;
  dispatchedState: 'loading' | 'error' | 'stale' | 'unknown' | 'ready';
  surfaceError: string | null;
  coreFailure: string | null;
  corePending: boolean;
  ledgerStale: boolean;
  ledgerUnavailable: boolean;
  monitorCount: number | null;
  doneCount: number | null;
  monitorItems: StewardSidebarFooterItem[];
  doneItems: StewardSidebarFooterItem[];
  bridge: StewardSidebarBridgeState;
  hasAnySearchMatch: boolean;
  isSearching: boolean;
}

export interface BuildStewardSidebarInput {
  goals: readonly StewardSidebarGoalInput[];
  boardModel: StewardBoardModel;
  attention?: readonly LoopxAttention[];
  needsYouGoals?: ReadonlySet<string>;
  ledger?: StewardLedgerSnapshot | null;
  bridgeSnap?: LarkBridgeSnapshot | null;
  monitorCount?: number | null;
  surfaceLoading?: boolean;
  surfaceLoaded?: boolean;
  surfaceError?: string | null;
  coreFailure?: string | null;
  corePending?: boolean;
  query?: string;
  dispatchFilter?: StewardSidebarDispatchFilter;
  activeGoalId?: string | null;
  activeNeedId?: string | null;
  activeDispatchId?: string | null;
  goalsExpanded?: boolean;
  nowMs?: number;
}

function cleanText(raw: string | null | undefined): string {
  if (!raw) return '';
  return redactRawPathsInText(cleanCardDisplayText(raw)).trim();
}

function parseMs(iso: string | null | undefined): number {
  if (!iso) return NaN;
  return Date.parse(iso);
}

/**
 * Formats a compact relative timestamp matching the Workbench sidebar style.
 * Returns an empty string when the timestamp is missing or unparseable.
 */
export function formatCompactRelativeTime(
  iso: string | null | undefined,
  nowMs: number,
): string {
  const ms = parseMs(iso);
  if (!Number.isFinite(ms) || !Number.isFinite(nowMs)) return '';
  const diffSec = Math.max(0, Math.floor((nowMs - ms) / 1000));
  if (diffSec < 60) return t('sidebar.stewardNav.timeJustNow');
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return t('sidebar.stewardNav.timeMinutes', diffMin);
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return t('sidebar.stewardNav.timeHoursAgo', diffHour);
  const diffDay = Math.floor(diffHour / 24);
  return t('sidebar.stewardNav.timeDaysAgo', diffDay);
}

function matchesQuery(queryLower: string, ...values: Array<string | null | undefined>): boolean {
  if (!queryLower) return true;
  return values.some((value) => (value ? value.toLowerCase().includes(queryLower) : false));
}

function inlineCardGoalId(card: StewardInlineCard): string | null {
  if (card.kind === 'escalation_approval') return card.goalId;
  if (card.kind === 'core_action_proposal') return card.goalId;
  return null;
}

function inlineCardThreadId(card: StewardInlineCard): string | null {
  switch (card.kind) {
    case 'escalation_approval':
      return card.parentThreadId;
    case 'thread_approval':
    case 'thread_input':
    case 'free_text_question':
    case 'supervision_alert':
      return card.threadId;
    case 'concern_report':
      return card.targetThreadId;
    case 'followup_due':
    case 'review_escalated':
      return card.threadId;
    case 'plan_approval':
    case 'core_action_proposal':
      return null;
  }
}

function formatNeedEntry(
  entry: StewardNeedsYouEntry,
  activeNeedId: string | null,
): Omit<StewardSidebarNeedEntry, 'entry'> {
  if (entry.kind === 'waiting_goal') {
    return {
      id: entry.id,
      title: cleanText(entry.goal.title) || entry.goal.goalId,
      subtitle: cleanText(entry.goal.summary) || t('loopx.stewardBoard.waitingGoalHint'),
      goalId: entry.goal.goalId,
      threadId: entry.goal.threadId,
      active: activeNeedId === entry.id,
    };
  }
  if (entry.kind === 'due_followup') {
    return {
      id: entry.id,
      title: cleanText(entry.followup.prompt) || entry.id,
      subtitle: t('loopx.stewardCard.followupDue'),
      goalId: null,
      threadId: entry.followup.threadId,
      active: activeNeedId === entry.id,
    };
  }
  if (entry.kind === 'reported_concern') {
    return {
      id: entry.id,
      title: cleanText(entry.concern.title) || entry.id,
      subtitle: cleanText(entry.concern.reportText || entry.concern.conditionSummary) || null,
      goalId: null,
      threadId: entry.concern.targetThreadId,
      active: activeNeedId === entry.id,
    };
  }

  const { card } = entry;
  const goalId = inlineCardGoalId(card);
  const threadId = inlineCardThreadId(card);
  let title = '';
  let subtitle: string | null = null;
  switch (card.kind) {
    case 'escalation_approval':
      title = cleanText(card.title) || card.goalId;
      subtitle = cleanText(card.impactSummary || card.objective) || null;
      break;
    case 'plan_approval':
      title = cleanText(card.title) || entry.id;
      subtitle = t('sidebar.stewardNav.planTaskCount', card.tasks.length);
      break;
    case 'thread_approval':
    case 'thread_input':
      title = cleanText(card.threadTitle || card.title) || entry.id;
      subtitle = cleanText(card.title) || null;
      break;
    case 'free_text_question': {
      const preview = cleanText(formatFreeTextQuestionTitle(card));
      title = cleanText(card.threadTitle) || preview || entry.id;
      subtitle = preview && preview !== title ? preview : null;
      break;
    }
    case 'concern_report':
      title = cleanText(card.title) || entry.id;
      subtitle = cleanText(card.reportText) || null;
      break;
    case 'followup_due':
      title = cleanText(card.prompt) || entry.id;
      subtitle = t('loopx.stewardCard.followupDue');
      break;
    case 'supervision_alert':
      title = cleanText(card.threadTitle || card.summary) || entry.id;
      subtitle = cleanText(card.summary) || null;
      break;
    case 'review_escalated':
      title = cleanText(card.title) || entry.id;
      subtitle = t('sidebar.stewardNav.reworkRounds', card.reworkCount, card.maxReworkRounds);
      break;
    case 'core_action_proposal':
      title = cleanText(card.summary) || card.actionKind;
      subtitle = card.gate ? cleanText(card.gate.summary) || null : null;
      break;
  }
  if (subtitle === title) subtitle = null;
  return {
    id: entry.id,
    title,
    subtitle,
    goalId,
    threadId,
    active: activeNeedId === entry.id,
  };
}

/**
 * Checks whether a Goal has observed live execution activity.
 * Stored activationState or registration alone is never treated as running.
 */
export function hasObservedGoalLiveness(
  goal: StewardSidebarGoalInput,
  liveGoalIds?: ReadonlySet<string>,
): boolean {
  if (goal.hostTurns?.threads.some((row) => row.state === 'turn_open')) return true;
  if ((goal.subagentActivity?.activeCount ?? 0) > 0) return true;
  if (liveGoalIds?.has(goal.goalId)) return true;
  return false;
}

function sourceIsStale(entry: StewardSourceHealthEntry | undefined): boolean {
  return entry?.status === 'stale';
}

function sourceIsUnavailable(entry: StewardSourceHealthEntry | undefined): boolean {
  return entry?.status === 'unavailable' && entry.reason !== 'local_scan_disabled' && entry.reason !== 'core_not_configured';
}

/**
 * Derives truthful Feishu/Lark bridge status for the compact sidebar footer.
 * Returns `visible: false` when diagnostics have not loaded or no bridge exists.
 */
export function resolveStewardBridgeState(
  snap: LarkBridgeSnapshot | null | undefined,
): StewardSidebarBridgeState {
  if (!snap) {
    return { visible: false, status: 'hidden', label: '', title: '' };
  }
  const allStatuses = [
    ...snap.connections.map((conn) => conn.listenerStatus),
    ...snap.goalConnections.map((conn) => conn.listenerStatus),
  ];
  if (allStatuses.length === 0) {
    return { visible: false, status: 'hidden', label: '', title: '' };
  }
  if (allStatuses.some((st) => isBridgeListenerLive(st))) {
    return {
      visible: true,
      status: 'connected',
      label: t('sidebar.stewardNav.bridgeLabel'),
      title: t('sidebar.stewardNav.bridgeConnected'),
    };
  }
  if (allStatuses.some((st) => st === 'starting' || st === 'retrying')) {
    return {
      visible: true,
      status: 'connecting',
      label: t('sidebar.stewardNav.bridgeLabel'),
      title: t('sidebar.stewardNav.bridgeConnecting'),
    };
  }
  if (allStatuses.every((st) => st === 'unknown')) {
    return {
      visible: true,
      status: 'unknown',
      label: t('sidebar.stewardNav.bridgeLabel'),
      title: t('sidebar.stewardNav.bridgeUnknown'),
    };
  }
  return {
    visible: true,
    status: 'disconnected',
    label: t('sidebar.stewardNav.bridgeLabel'),
    title: t('sidebar.stewardNav.bridgeDisconnected'),
  };
}

function isActiveDispatchSelected(
  activeDispatchId: string | null,
  refs: { id: string; taskId?: string | null; threadId?: string | null; sessionId?: string | null },
): boolean {
  if (!activeDispatchId) return false;
  return (
    activeDispatchId === refs.id ||
    (Boolean(refs.taskId) && activeDispatchId === refs.taskId) ||
    (Boolean(refs.threadId) && activeDispatchId === refs.threadId) ||
    (Boolean(refs.sessionId) && activeDispatchId === refs.sessionId)
  );
}

function isStoppedGoal(goal: StewardSidebarGoalInput): boolean {
  return goal.activationState === 'stopped' || goal.status === 'stopped';
}

function buildDispatchFromSurface(
  entry: StewardInProgressEntry,
  nowMs: number,
  activeDispatchId: string | null,
): StewardSidebarDispatchEntry | null {
  if (entry.kind === 'surface_item') {
    const target: StewardLedgerItem['jumpTarget'] = entry.threadId
      ? { kind: 'thread', threadId: entry.threadId }
      : null;
    return {
      id: entry.id,
      bucket: 'running',
      tone: 'running',
      title: cleanText(entry.title) || entry.id,
      subtitle: cleanText(entry.summary) || null,
      timeLabel: formatCompactRelativeTime(entry.updatedAt, nowMs),
      updatedAt: entry.updatedAt || null,
      taskId: entry.taskId,
      threadId: entry.threadId,
      goalId: entry.goalId,
      sessionTarget: target,
      active: isActiveDispatchSelected(activeDispatchId, {
        id: entry.id,
        taskId: entry.taskId,
        threadId: entry.threadId,
      }),
    };
  }
  if (entry.kind === 'retrying_thread') {
    return {
      id: entry.id,
      bucket: 'running',
      tone: 'running',
      title: cleanText(entry.title) || entry.threadId,
      subtitle: cleanText(entry.summary) || null,
      timeLabel: formatCompactRelativeTime(entry.updatedAt, nowMs),
      updatedAt: entry.updatedAt || null,
      taskId: null,
      threadId: entry.threadId,
      goalId: null,
      sessionTarget: { kind: 'thread', threadId: entry.threadId },
      active: isActiveDispatchSelected(activeDispatchId, {
        id: entry.id,
        threadId: entry.threadId,
      }),
    };
  }
  return null;
}

function buildDispatchFromReview(
  entry: StewardPendingReviewEntry,
  nowMs: number,
  activeDispatchId: string | null,
): StewardSidebarDispatchEntry {
  return {
    id: `review:${entry.id}`,
    bucket: 'review',
    tone: 'review',
    title: cleanText(entry.title) || entry.id,
    subtitle: cleanText(entry.summary || entry.reviewSummary) || null,
    timeLabel: formatCompactRelativeTime(entry.updatedAt, nowMs),
    updatedAt: entry.updatedAt || null,
    taskId: entry.taskId,
    threadId: entry.threadId,
    goalId: null,
    sessionTarget: entry.threadId ? { kind: 'thread', threadId: entry.threadId } : null,
    active: isActiveDispatchSelected(activeDispatchId, {
      id: `review:${entry.id}`,
      taskId: entry.taskId,
      threadId: entry.threadId,
    }),
  };
}

function buildDispatchFromLedger(
  item: StewardLedgerItem,
  nowMs: number,
  activeDispatchId: string | null,
): StewardSidebarDispatchEntry {
  const sessionId = item.jumpTarget?.kind === 'local_session' ? item.jumpTarget.sessionId : null;
  const threadId = item.jumpTarget?.kind === 'thread'
    ? item.jumpTarget.threadId
    : item.jumpTarget?.kind === 'goal'
      ? item.jumpTarget.threadId ?? null
      : null;
  const tone = item.phase === 'needs_user'
    ? 'waiting'
    : item.phase === 'running'
      ? 'running'
      : 'muted';
  return {
    id: `ledger:${item.id}`,
    bucket: 'running',
    tone,
    title: cleanText(item.title) || item.id,
    subtitle: cleanText(item.summary) || null,
    timeLabel: formatCompactRelativeTime(item.updatedAt, nowMs),
    updatedAt: item.updatedAt,
    taskId: item.taskId ?? item.task?.taskId ?? null,
    threadId,
    goalId: item.goalId ?? item.linkedGoalId ?? null,
    sessionTarget: item.jumpTarget,
    active: isActiveDispatchSelected(activeDispatchId, {
      id: `ledger:${item.id}`,
      taskId: item.taskId ?? item.task?.taskId ?? null,
      threadId,
      sessionId,
    }),
  };
}

/**
 * Pure TypeScript view-model for Scheme C (dual-zone compact Steward sidebar):
 * - Upper zone: pinned Global Steward + active Goal Stewards (top 3 + expandable remainder)
 * - Middle zone: Needs Your Decision (hidden completely when 0 items)
 * - Lower zone: Running & Pending Review dispatched work with All / Running / Review micro-filter
 * - Footer: compact collapsible Monitors & Completed count + truthful Lark bridge indicator
 */
export function buildStewardSidebarModel(input: BuildStewardSidebarInput): StewardSidebarModel {
  const {
    goals,
    boardModel,
    attention = [],
    needsYouGoals,
    ledger = null,
    bridgeSnap = null,
    surfaceLoading = false,
    surfaceLoaded = false,
    surfaceError = null,
    coreFailure = null,
    corePending = false,
    dispatchFilter = 'all',
    activeGoalId = null,
    activeNeedId = null,
    activeDispatchId = null,
    goalsExpanded = false,
  } = input;

  const nowMs =
    typeof input.nowMs === 'number' && Number.isFinite(input.nowMs) ? input.nowMs : Date.now();
  const rawQuery = (input.query ?? '').trim();
  const queryLower = rawQuery.toLowerCase();
  const isSearching = queryLower.length > 0;

  // Partition needs-you ownership without double-counting: every entry belongs either to
  // one known Goal Steward or to Global Steward.
  const knownActiveGoals = goals.filter((goal) => !isStoppedGoal(goal) || goal.goalId === activeGoalId);
  const knownGoalIds = new Set(knownActiveGoals.map((goal) => goal.goalId));

  const pendingByGoal = new Map<string, number>();
  let globalPendingCount = 0;

  const formattedNeeds: StewardSidebarNeedEntry[] = boardModel.needsYou.map((entry) => {
    const formatted = formatNeedEntry(entry, activeNeedId);
    if (formatted.goalId && knownGoalIds.has(formatted.goalId)) {
      pendingByGoal.set(formatted.goalId, (pendingByGoal.get(formatted.goalId) ?? 0) + 1);
    } else {
      globalPendingCount += 1;
    }
    return { ...formatted, entry };
  });

  // Fallback for goals flagged waiting by Core status when not already represented in waitingGoals.
  if (needsYouGoals) {
    for (const goalId of needsYouGoals) {
      if (knownGoalIds.has(goalId) && !pendingByGoal.has(goalId)) {
        pendingByGoal.set(goalId, 1);
      }
    }
  }

  // Track which goals have observed live dispatched work.
  const liveGoalIds = new Set<string>();
  for (const entry of boardModel.inProgress) {
    if (entry.kind === 'surface_item' && entry.goalId) {
      liveGoalIds.add(entry.goalId);
    }
  }
  if (ledger?.ledgerCapture !== false) {
    for (const item of ledger?.items ?? []) {
      if (item.phase === 'running' && (item.goalId || item.linkedGoalId)) {
        liveGoalIds.add((item.goalId ?? item.linkedGoalId)!);
      }
    }
  }

  const goalStewards: StewardSidebarGoalEntry[] = knownActiveGoals
    .map((goal) => {
      const pendingCount = pendingByGoal.get(goal.goalId) ?? 0;
      const live = hasObservedGoalLiveness(goal, liveGoalIds);
      const tone: StewardSidebarGoalEntry['tone'] =
        pendingCount > 0 ? 'waiting' : live ? 'running' : 'idle';
      return {
        goalId: goal.goalId,
        title: cleanText(goal.title) || goal.goalId,
        tone,
        pendingCount,
        updatedAt: goal.updatedAt ?? null,
        active: activeGoalId === goal.goalId,
      };
    })
    .sort((a, b) => {
      const aRank = a.pendingCount > 0 ? 0 : a.tone === 'running' ? 1 : 2;
      const bRank = b.pendingCount > 0 ? 0 : b.tone === 'running' ? 1 : 2;
      if (aRank !== bRank) return aRank - bRank;
      if (b.pendingCount !== a.pendingCount) return b.pendingCount - a.pendingCount;
      const aMs = parseMs(a.updatedAt);
      const bMs = parseMs(b.updatedAt);
      if (Number.isFinite(aMs) && Number.isFinite(bMs) && aMs !== bMs) return bMs - aMs;
      return a.title.localeCompare(b.title);
    });

  const matchingGoals = goalStewards.filter((goal) =>
    matchesQuery(queryLower, goal.title, goal.goalId),
  );
  let shownGoals =
    goalsExpanded || isSearching
      ? matchingGoals
      : matchingGoals.slice(0, DEFAULT_VISIBLE_GOAL_STEWARDS);
  if (!goalsExpanded && !isSearching && activeGoalId) {
    const selectedGoal = matchingGoals.find((goal) => goal.goalId === activeGoalId);
    if (selectedGoal && !shownGoals.some((goal) => goal.goalId === activeGoalId)) {
      shownGoals = [...shownGoals, selectedGoal];
    }
  }
  const hiddenGoalCount = Math.max(0, matchingGoals.length - shownGoals.length);

  const needsYou = formattedNeeds.filter((item) =>
    matchesQuery(queryLower, item.title, item.subtitle, item.goalId),
  );

  // Deduplicate dispatched items across surface and ledger.
  const seenTaskIds = new Set<string>();
  const seenThreadIds = new Set<string>();
  const seenSessionIds = new Set<string>();

  const allRunning: StewardSidebarDispatchEntry[] = [];
  const monitorItems: StewardSidebarFooterItem[] = [];

  for (const entry of boardModel.inProgress) {
    if (entry.kind === 'open_concern') {
      monitorItems.push({
        id: entry.id,
        title: cleanText(entry.title) || entry.id,
        meta: t('loopx.stewardBoard.openConcernHint'),
        kind: 'monitor',
        jumpTarget: null,
      });
      continue;
    }
    if (entry.kind === 'scheduled_followup') {
      monitorItems.push({
        id: entry.id,
        title: cleanText(entry.title) || entry.id,
        meta: entry.summary ? formatCompactRelativeTime(entry.summary, nowMs) || t('loopx.stewardBoard.scheduledFollowupHint') : t('loopx.stewardBoard.scheduledFollowupHint'),
        kind: 'monitor',
        jumpTarget: null,
      });
      continue;
    }
    const built = buildDispatchFromSurface(entry, nowMs, activeDispatchId);
    if (!built) continue;
    if (built.taskId) seenTaskIds.add(built.taskId);
    if (built.threadId) seenThreadIds.add(built.threadId);
    allRunning.push(built);
  }

  const allReviews: StewardSidebarDispatchEntry[] = boardModel.pendingReview.recent.map((entry) => {
    const built = buildDispatchFromReview(entry, nowMs, activeDispatchId);
    if (built.taskId) seenTaskIds.add(built.taskId);
    if (built.threadId) seenThreadIds.add(built.threadId);
    return built;
  });

  if (ledger?.ledgerCapture !== false) {
    for (const item of ledger?.items ?? []) {
      if (item.kind === 'core_goal' || item.phase === 'done_recent' || item.phase === 'idle_open' || item.phase === 'needs_user') continue;
      const taskId = item.taskId ?? item.task?.taskId ?? null;
      const threadId = item.jumpTarget?.kind === 'thread'
        ? item.jumpTarget.threadId
        : item.jumpTarget?.kind === 'goal'
          ? item.jumpTarget.threadId ?? null
          : null;
      const sessionId = item.jumpTarget?.kind === 'local_session' ? item.jumpTarget.sessionId : null;
      if (taskId && seenTaskIds.has(taskId)) continue;
      if (threadId && seenThreadIds.has(threadId)) continue;
      if (sessionId && seenSessionIds.has(sessionId)) continue;
      if (taskId) seenTaskIds.add(taskId);
      if (threadId) seenThreadIds.add(threadId);
      if (sessionId) seenSessionIds.add(sessionId);
      allRunning.push(buildDispatchFromLedger(item, nowMs, activeDispatchId));
    }
  }

  const runningItems = allRunning.filter((item) =>
    matchesQuery(queryLower, item.title, item.subtitle, item.goalId, item.taskId),
  );
  const reviewItems = allReviews.filter((item) =>
    matchesQuery(queryLower, item.title, item.subtitle, item.goalId, item.taskId),
  );

  const filteredDispatched =
    dispatchFilter === 'running'
      ? runningItems
      : dispatchFilter === 'review'
        ? reviewItems
        : [...runningItems, ...reviewItems];

  // Add Core attention monitor summaries to footer monitor list when present.
  let attentionMonitorSum = 0;
  let hasAttentionMonitorCount = false;
  for (const att of attention) {
    const count = att.monitorSummary?.count;
    if (typeof count === 'number' && Number.isFinite(count) && count > 0) {
      attentionMonitorSum += count;
      hasAttentionMonitorCount = true;
      const goalTitle = cleanText(goals.find((g) => g.goalId === att.goalId)?.title) || att.goalId;
      monitorItems.push({
        id: `att-monitor:${att.goalId}`,
        title: goalTitle,
        meta: att.monitorSummary?.cadence ? cleanText(att.monitorSummary.cadence) : `${count}`,
        kind: 'monitor',
        jumpTarget: { kind: 'goal', goalId: att.goalId, threadId: null },
      });
    }
  }

  const doneItems: StewardSidebarFooterItem[] =
    ledger && ledger.ledgerCapture !== false
      ? ledger.items
          .filter((item) => item.phase === 'done_recent' && item.kind !== 'core_goal')
          .slice(0, 12)
          .map((item) => ({
            id: `done:${item.id}`,
            title: cleanText(item.title) || item.id,
            meta: formatCompactRelativeTime(item.updatedAt, nowMs),
            kind: 'done',
            jumpTarget: item.jumpTarget,
          }))
      : [];

  const doneCount: number | null =
    ledger &&
    ledger.ledgerCapture !== false &&
    !sourceIsUnavailable(ledger.sourceHealth.workbenchThreads)
      ? Math.max(ledger.counts.done_recent ?? 0, doneItems.length)
      : null;

  const explicitMonitorCount =
    typeof input.monitorCount === 'number' && Number.isFinite(input.monitorCount)
      ? Math.max(0, input.monitorCount)
      : null;
  const monitorCount: number | null =
    explicitMonitorCount !== null
      ? explicitMonitorCount
      : hasAttentionMonitorCount
        ? attentionMonitorSum
        : surfaceLoaded
          ? monitorItems.length
          : null;

  const ledgerStale = Boolean(
    ledger &&
      (sourceIsStale(ledger.sourceHealth.workbenchThreads) ||
        sourceIsStale(ledger.sourceHealth.localSessions) ||
        sourceIsStale(ledger.sourceHealth.coreGoals)),
  );
  const ledgerUnavailable = Boolean(
    ledger &&
      ledger.ledgerCapture !== false &&
      (sourceIsUnavailable(ledger.sourceHealth.workbenchThreads) ||
        sourceIsUnavailable(ledger.sourceHealth.localSessions) ||
        sourceIsUnavailable(ledger.sourceHealth.coreGoals)),
  );

  const hasDispatchedRows = allRunning.length > 0 || allReviews.length > 0;
  const dispatchedState: StewardSidebarModel['dispatchedState'] =
    surfaceError && !hasDispatchedRows
      ? 'error'
      : surfaceLoading && !surfaceLoaded && !hasDispatchedRows
        ? 'loading'
        : surfaceError || ledgerStale
          ? 'stale'
          : !surfaceLoaded && !ledger && !hasDispatchedRows
            ? 'unknown'
            : 'ready';

  const runningCount: number | null =
    dispatchedState === 'error' || dispatchedState === 'unknown' || dispatchedState === 'loading'
      ? hasDispatchedRows
        ? runningItems.length
        : null
      : runningItems.length;
  const reviewCount: number | null =
    dispatchedState === 'error' || dispatchedState === 'unknown' || dispatchedState === 'loading'
      ? hasDispatchedRows
        ? reviewItems.length
        : null
      : reviewItems.length;

  const globalMatches = matchesQuery(queryLower, t('sidebar.stewardNav.global'));
  const showGlobalRow = !isSearching || globalMatches;
  const hasAnySearchMatch =
    !isSearching ||
    globalMatches ||
    matchingGoals.length > 0 ||
    needsYou.length > 0 ||
    runningItems.length > 0 ||
    reviewItems.length > 0;

  return {
    globalPendingCount,
    globalActive: activeGoalId === null && activeNeedId === null,
    showGlobalRow,
    goalStewards,
    shownGoals,
    hiddenGoalCount,
    totalMatchingGoals: matchingGoals.length,
    needsYou,
    runningItems,
    reviewItems,
    filteredDispatched,
    runningCount,
    reviewCount,
    staleBacklogCount: boardModel.counts.pendingReviewBacklogCount,
    dispatchedState,
    surfaceError: surfaceError || null,
    coreFailure: coreFailure || null,
    corePending,
    ledgerStale,
    ledgerUnavailable,
    monitorCount,
    doneCount,
    monitorItems,
    doneItems,
    bridge: resolveStewardBridgeState(bridgeSnap),
    hasAnySearchMatch,
    isSearching,
  };
}
