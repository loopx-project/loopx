import type {
  StewardInlineCard,
  StewardLedgerItem,
  StewardLedgerSnapshot,
  StewardSourceHealthEntry,
} from '../api';
import { t } from '../i18n';
import { isGoalPaused } from './goals-page';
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

export type StewardSidebarDispatchFilter = 'all' | 'running' | 'review' | 'blocked';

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
  bucket: 'running' | 'review' | 'blocked';
  tone: 'running' | 'review' | 'muted';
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
  filteredDispatched: StewardSidebarDispatchEntry[];
  runningCount: number | null;
  reviewCount: number | null;
  blockedCount: number;
  staleBacklogCount: number;
  dispatchedState: 'loading' | 'error' | 'stale' | 'unknown' | 'ready';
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
  ledger?: StewardLedgerSnapshot | null;
  bridgeSnap?: LarkBridgeSnapshot | null;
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

function jumpTargetThreadId(target: StewardLedgerItem['jumpTarget']): string | null {
  if (target?.kind === 'thread') return target.threadId;
  if (target?.kind === 'goal') return target.threadId ?? null;
  return null;
}

/**
 * Formats a compact relative timestamp for both past and future timestamps.
 * Returns an empty string when the timestamp is missing or unparseable.
 */
export function formatCompactRelativeTime(
  iso: string | null | undefined,
  nowMs: number,
): string {
  const ms = parseMs(iso);
  if (!Number.isFinite(ms) || !Number.isFinite(nowMs)) return '';
  const deltaSec = Math.floor((nowMs - ms) / 1000);
  if (deltaSec < 0) {
    const futureSec = Math.abs(deltaSec);
    if (futureSec < 60) return t('sidebar.stewardNav.timeSoon');
    const futureMin = Math.floor(futureSec / 60);
    if (futureMin < 60) return t('sidebar.stewardNav.timeInMinutes', futureMin);
    const futureHour = Math.floor(futureMin / 60);
    if (futureHour < 24) return t('sidebar.stewardNav.timeInHours', futureHour);
    return t('sidebar.stewardNav.timeInDays', Math.floor(futureHour / 24));
  }
  if (deltaSec < 60) return t('sidebar.stewardNav.timeJustNow');
  const diffMin = Math.floor(deltaSec / 60);
  if (diffMin < 60) return t('sidebar.stewardNav.timeMinutes', diffMin);
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return t('sidebar.stewardNav.timeHoursAgo', diffHour);
  return t('sidebar.stewardNav.timeDaysAgo', Math.floor(diffHour / 24));
}

function matchesQuery(queryLower: string, ...values: Array<string | null | undefined>): boolean {
  if (!queryLower) return true;
  return values.some((value) => (value ? value.toLowerCase().includes(queryLower) : false));
}

function inlineCardGoalId(card: StewardInlineCard): string | null {
  return card.kind === 'escalation_approval' || card.kind === 'core_action_proposal' ? card.goalId : null;
}

function inlineCardThreadId(card: StewardInlineCard): string | null {
  switch (card.kind) {
    case 'escalation_approval':
      return card.parentThreadId;
    case 'concern_report':
      return card.targetThreadId;
    case 'thread_approval':
    case 'thread_input':
    case 'free_text_question':
    case 'supervision_alert':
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
    goalId: inlineCardGoalId(card),
    threadId: inlineCardThreadId(card),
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
  return Boolean(liveGoalIds?.has(goal.goalId));
}

function sourceIsStale(entry: StewardSourceHealthEntry | undefined): boolean {
  return entry?.status === 'stale';
}

function sourceIsUnavailable(entry: StewardSourceHealthEntry | undefined): boolean {
  return (
    entry?.status === 'unavailable' &&
    entry.reason !== 'local_scan_disabled' &&
    entry.reason !== 'core_not_configured'
  );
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
  const label = t('sidebar.stewardNav.bridgeLabel');
  if (allStatuses.some((st) => isBridgeListenerLive(st))) {
    return { visible: true, status: 'connected', label, title: t('sidebar.stewardNav.bridgeConnected') };
  }
  if (allStatuses.some((st) => st === 'starting' || st === 'retrying')) {
    return { visible: true, status: 'connecting', label, title: t('sidebar.stewardNav.bridgeConnecting') };
  }
  if (allStatuses.every((st) => st === 'unknown')) {
    return { visible: true, status: 'unknown', label, title: t('sidebar.stewardNav.bridgeUnknown') };
  }
  return { visible: true, status: 'disconnected', label, title: t('sidebar.stewardNav.bridgeDisconnected') };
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

function buildDispatchFromSurface(
  entry: StewardInProgressEntry,
  nowMs: number,
  activeDispatchId: string | null,
): StewardSidebarDispatchEntry | null {
  if (entry.kind === 'surface_item') {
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
      sessionTarget: entry.threadId ? { kind: 'thread', threadId: entry.threadId } : null,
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
      active: isActiveDispatchSelected(activeDispatchId, { id: entry.id, threadId: entry.threadId }),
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
  const threadId = jumpTargetThreadId(item.jumpTarget);
  const taskId = item.taskId ?? item.task?.taskId ?? null;
  const isBlocked = item.phase === 'blocked';
  const relTime = formatCompactRelativeTime(item.updatedAt, nowMs);
  return {
    id: `ledger:${item.id}`,
    bucket: isBlocked ? 'blocked' : 'running',
    tone: isBlocked ? 'muted' : 'running',
    title: cleanText(item.title) || item.id,
    subtitle: cleanText(item.summary) || null,
    timeLabel: isBlocked ? (relTime ? `${t('sidebar.stewardNav.blockedTag')} · ${relTime}` : t('sidebar.stewardNav.blockedTag')) : relTime,
    updatedAt: item.updatedAt,
    taskId,
    threadId,
    goalId: item.goalId ?? item.linkedGoalId ?? null,
    sessionTarget: item.jumpTarget,
    active: isActiveDispatchSelected(activeDispatchId, { id: `ledger:${item.id}`, taskId, threadId, sessionId }),
  };
}

/**
 * Pure TypeScript view-model for Scheme C (dual-zone compact Steward sidebar):
 * - Upper zone: pinned Global Steward + active Goal Stewards (top 3 + expandable remainder)
 * - Middle zone: Needs Your Decision (hidden completely when 0 items)
 * - Lower zone: Running / Review (plus blocked ledger items without inflating Running)
 * - Footer: compact collapsible Monitors & Completed count + truthful Lark bridge indicator
 */
export function buildStewardSidebarModel(input: BuildStewardSidebarInput): StewardSidebarModel {
  const {
    goals,
    boardModel,
    attention = [],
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

  const nowMs = typeof input.nowMs === 'number' && Number.isFinite(input.nowMs) ? input.nowMs : Date.now();
  const queryLower = (input.query ?? '').trim().toLowerCase();
  const isSearching = queryLower.length > 0;

  // Partition needs-you ownership strictly from boardModel.needsYou so counts always conserve
  // with rendered rows: globalPendingCount + sum(goal.pendingCount) === boardModel.counts.needsYouCount.
  const knownActiveGoals = goals.filter((goal) => !isGoalPaused(goal) || goal.goalId === activeGoalId);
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

  // Track which goals have observed live dispatched work via ledger rows.
  const liveGoalIds = new Set<string>();
  if (ledger?.ledgerCapture !== false) {
    for (const item of ledger?.items ?? []) {
      const targetGoalId = item.goalId ?? item.linkedGoalId;
      if (item.phase === 'running' && targetGoalId) liveGoalIds.add(targetGoalId);
    }
  }

  const goalStewards: StewardSidebarGoalEntry[] = knownActiveGoals
    .map((goal) => {
      const pendingCount = pendingByGoal.get(goal.goalId) ?? 0;
      const live = hasObservedGoalLiveness(goal, liveGoalIds);
      return {
        goalId: goal.goalId,
        title: cleanText(goal.title) || goal.goalId,
        tone: (pendingCount > 0 ? 'waiting' : live ? 'running' : 'idle') as StewardSidebarGoalEntry['tone'],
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

  const matchingGoals = goalStewards.filter((goal) => matchesQuery(queryLower, goal.title, goal.goalId));
  let shownGoals =
    goalsExpanded || isSearching ? matchingGoals : matchingGoals.slice(0, DEFAULT_VISIBLE_GOAL_STEWARDS);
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
  const allBlocked: StewardSidebarDispatchEntry[] = [];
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
        meta: entry.summary
          ? formatCompactRelativeTime(entry.summary, nowMs) || t('loopx.stewardBoard.scheduledFollowupHint')
          : t('loopx.stewardBoard.scheduledFollowupHint'),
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
      if (item.kind === 'core_goal' || (item.phase !== 'running' && item.phase !== 'blocked')) continue;
      const taskId = item.taskId ?? item.task?.taskId ?? null;
      const threadId = jumpTargetThreadId(item.jumpTarget);
      const sessionId = item.jumpTarget?.kind === 'local_session' ? item.jumpTarget.sessionId : null;
      if (taskId && seenTaskIds.has(taskId)) continue;
      if (threadId && seenThreadIds.has(threadId)) continue;
      if (sessionId && seenSessionIds.has(sessionId)) continue;
      if (taskId) seenTaskIds.add(taskId);
      if (threadId) seenThreadIds.add(threadId);
      if (sessionId) seenSessionIds.add(sessionId);
      const built = buildDispatchFromLedger(item, nowMs, activeDispatchId);
      if (built.bucket === 'blocked') allBlocked.push(built);
      else allRunning.push(built);
    }
  }

  const matchDispatch = (item: StewardSidebarDispatchEntry) =>
    matchesQuery(queryLower, item.title, item.subtitle, item.goalId, item.taskId);
  const runningItems = allRunning.filter(matchDispatch);
  const reviewItems = allReviews.filter(matchDispatch);
  const blockedItems = allBlocked.filter(matchDispatch);

  const effectiveDispatchFilter: StewardSidebarDispatchFilter =
    dispatchFilter === 'blocked' && blockedItems.length === 0 ? 'all' : dispatchFilter;
  const filteredDispatched =
    effectiveDispatchFilter === 'running'
      ? runningItems
      : effectiveDispatchFilter === 'review'
        ? reviewItems
        : effectiveDispatchFilter === 'blocked'
          ? blockedItems
          : [...runningItems, ...reviewItems, ...blockedItems];

  // Add Core attention monitor summaries to footer monitor list so monitorCount strictly equals rendered rows.
  let hasAttentionMonitor = false;
  for (const att of attention) {
    const count = att.monitorSummary?.count;
    if (typeof count === 'number' && Number.isFinite(count) && count > 0) {
      hasAttentionMonitor = true;
      const goalTitle = cleanText(goals.find((g) => g.goalId === att.goalId)?.title) || att.goalId;
      const cadence = att.monitorSummary?.cadence ? cleanText(att.monitorSummary.cadence) : '';
      const meta = cadence ? (count > 1 ? `${cadence} · ${count}` : cadence) : `${count}`;
      monitorItems.push({
        id: `att-monitor:${att.goalId}`,
        title: goalTitle,
        meta,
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

  const workbenchBad = Boolean(
    ledger && (sourceIsUnavailable(ledger.sourceHealth.workbenchThreads) || sourceIsStale(ledger.sourceHealth.workbenchThreads)),
  );
  const localSessionsBad = Boolean(
    ledger && (sourceIsUnavailable(ledger.sourceHealth.localSessions) || sourceIsStale(ledger.sourceHealth.localSessions)),
  );
  const ledgerStale = Boolean(
    ledger && (workbenchBad || localSessionsBad || sourceIsStale(ledger.sourceHealth.coreGoals)),
  );
  const ledgerUnavailable = Boolean(
    ledger &&
      ledger.ledgerCapture !== false &&
      (sourceIsUnavailable(ledger.sourceHealth.workbenchThreads) ||
        sourceIsUnavailable(ledger.sourceHealth.localSessions) ||
        sourceIsUnavailable(ledger.sourceHealth.coreGoals)),
  );

  // Completed count is trustworthy only when both workbench and local session sources are complete and fresh.
  const doneCount: number | null =
    ledger && ledger.ledgerCapture !== false && !workbenchBad && !localSessionsBad
      ? Math.max(ledger.counts.done_recent ?? 0, doneItems.length)
      : null;

  // Strictly conserve footer monitorCount with the exact rows rendered in monitorItems.
  const monitorCount: number | null = surfaceLoaded || hasAttentionMonitor ? monitorItems.length : null;

  const hasDispatchedRows = allRunning.length > 0 || allReviews.length > 0 || allBlocked.length > 0;
  const dispatchedState: StewardSidebarModel['dispatchedState'] =
    surfaceError && !hasDispatchedRows
      ? 'error'
      : surfaceLoading && !surfaceLoaded && !hasDispatchedRows
        ? 'loading'
        : surfaceError || ledgerStale || ledgerUnavailable
          ? 'stale'
          : !surfaceLoaded && !ledger && !hasDispatchedRows
            ? 'unknown'
            : 'ready';

  const surfaceMissing = Boolean(surfaceError || !surfaceLoaded);
  const runningCount: number | null =
    (surfaceMissing && allRunning.length === 0) || (ledgerUnavailable && allRunning.length === 0)
      ? null
      : runningItems.length;
  const reviewCount: number | null =
    surfaceMissing && allReviews.length === 0 ? null : reviewItems.length;

  const globalMatches = matchesQuery(queryLower, t('sidebar.stewardNav.global'));
  const showGlobalRow = !isSearching || globalMatches;
  const hasAnySearchMatch =
    !isSearching ||
    globalMatches ||
    matchingGoals.length > 0 ||
    needsYou.length > 0 ||
    runningItems.length > 0 ||
    reviewItems.length > 0 ||
    blockedItems.length > 0;

  return {
    globalPendingCount,
    globalActive: activeGoalId === null && activeNeedId === null,
    showGlobalRow,
    goalStewards,
    shownGoals,
    hiddenGoalCount,
    totalMatchingGoals: matchingGoals.length,
    needsYou,
    filteredDispatched,
    runningCount,
    reviewCount,
    blockedCount: blockedItems.length,
    staleBacklogCount: boardModel.counts.pendingReviewBacklogCount,
    dispatchedState,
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
