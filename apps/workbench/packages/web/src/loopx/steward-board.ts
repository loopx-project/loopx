import { useCallback, useEffect, useRef, useState } from 'react';
import type {
  Api,
  StewardConcernRecord,
  StewardFollowupRecord,
  StewardGovernanceTier,
  StewardInlineCard,
  StewardLedgerItem,
  StewardLedgerSnapshot,
  StewardReviewAgeBucket,
  StewardSupervisionAction,
  StewardSurfaceItem,
  StewardSurfaceSnapshot,
  Thread,
} from '../api';
import { t } from '../i18n';
import {
  cleanCardDisplayText,
  cleanReviewingSummary,
  formatQuestionPreview,
  formatScopeFolderTail,
  redactRawPathsInText,
} from './supervision';
import { needsYouGoalIds, type LoopxAttention, type LoopxGoal } from './status';

/** Default 72-hour window separating recent pending reviews from stale historical backlog. */
export const STEWARD_REVIEW_RECENT_WINDOW_MS = 72 * 60 * 60_000;

/** Default visible rows in the In Progress lane before showing "Expand all N". */
export const DEFAULT_VISIBLE_IN_PROGRESS_ITEMS = 5;

/** Default visible rows in the Recent Pending Review section before showing expand-more. */
export const DEFAULT_VISIBLE_RECENT_REVIEWING_ITEMS = 8;

/** Maximum taskIds per single POST /api/steward/tasks/review/batch call. */
export const STEWARD_BATCH_REVIEW_CHUNK_SIZE = 50;

export type StewardBoardLaneId =
  | 'needs_you'
  | 'in_progress'
  | 'pending_review'
  | 'ledger_monitors';

export interface StewardBoardWaitingGoal {
  goalId: string;
  title: string;
  summary: string | null;
  threadId: string | null;
  updatedAt?: string | null;
}

export type StewardNeedsYouEntry =
  | {
      id: string;
      kind: 'waiting_goal';
      priority: number;
      goal: StewardBoardWaitingGoal;
    }
  | {
      id: string;
      kind: 'inline_card';
      priority: number;
      card: StewardInlineCard;
    }
  | {
      id: string;
      kind: 'due_followup';
      priority: number;
      followup: StewardFollowupRecord;
    }
  | {
      id: string;
      kind: 'reported_concern';
      priority: number;
      concern: StewardConcernRecord;
    };

export type StewardInProgressEntry =
  | {
      id: string;
      kind: 'surface_item';
      title: string;
      summary: string | null;
      updatedAt: string;
      item: StewardSurfaceItem;
      taskId: string | null;
      threadId: string | null;
      goalId: string | null;
      cwd: string | null;
    }
  | {
      id: string;
      kind: 'retrying_thread';
      title: string;
      summary: string | null;
      updatedAt: string;
      thread: Thread;
      attempts: number;
      maxAttempts: number;
      threadId: string;
      cwd: string | null;
    }
  | {
      id: string;
      kind: 'active_goal';
      title: string;
      summary: string | null;
      updatedAt: string;
      goal: LoopxGoal;
      goalId: string;
      threadId: string | null;
    }
  | {
      id: string;
      kind: 'open_concern';
      title: string;
      summary: string | null;
      updatedAt: string;
      concern: StewardConcernRecord;
    }
  | {
      id: string;
      kind: 'scheduled_followup';
      title: string;
      summary: string | null;
      updatedAt: string;
      followup: StewardFollowupRecord;
    };

export interface StewardPendingReviewEntry {
  id: string;
  item: StewardSurfaceItem;
  taskId: string | null;
  threadId: string | null;
  title: string;
  summary: string | null;
  ageBucket: StewardReviewAgeBucket;
  awaitingOwnerDecision: boolean;
  reviewSummary: string | null;
  updatedAt: string;
  cwd: string | null;
}

export interface StewardBoardCounts {
  needsYouCount: number;
  inProgressCount: number;
  pendingReviewRecentCount: number;
  pendingReviewBacklogCount: number;
  pendingReviewTotalCount: number;
  ledgerCount: number;
  monitorCount: number;
}

export interface StewardQuietPill {
  lane: 'needs_you' | 'in_progress' | 'pending_review';
  count: number;
  tone: 'attention' | 'live' | 'neutral';
  labelKey:
    | 'loopx.stewardBoard.laneNeedsYou'
    | 'loopx.stewardBoard.laneInProgress'
    | 'loopx.stewardBoard.lanePendingReview';
}

export interface StewardBoardTopbarBadge {
  lane: StewardBoardLaneId;
  count: number;
  tone: 'attention' | 'live' | 'neutral' | 'muted';
}

export interface StewardBoardModel {
  counts: StewardBoardCounts;
  needsYou: StewardNeedsYouEntry[];
  inProgress: StewardInProgressEntry[];
  pendingReview: {
    recent: StewardPendingReviewEntry[];
    staleBacklog: StewardPendingReviewEntry[];
  };
  /** Lane IDs that currently have visible content (empty lanes are omitted). */
  visibleLanes: StewardBoardLaneId[];
  /** At most 2 quiet pills rendered above the Steward composer (empty when all counts are 0). */
  quietPills: StewardQuietPill[];
  /** Single authoritative topbar badge consistent with quietPills and board headers. */
  topbarBadge: StewardBoardTopbarBadge | null;
  hasLedgerContent: boolean;
  generatedAt: string | null;
}

export interface BuildStewardBoardInput {
  surface: StewardSurfaceSnapshot | null;
  waitingGoals?: readonly StewardBoardWaitingGoal[];
  goals?: readonly LoopxGoal[];
  attention?: readonly LoopxAttention[];
  threads?: readonly Thread[];
  ledger?: StewardLedgerSnapshot | null;
  stewardMonitorCount?: number;
  hasBridge?: boolean;
  hasWorkerReview?: boolean;
  hasCoreFailure?: boolean;
  /** Reference clock in ms for 72h fallback bucketing; defaults to surface.generatedAt or Date.now(). */
  nowMs?: number;
}

function parseMs(iso: string | null | undefined): number {
  if (!iso) return NaN;
  return Date.parse(iso);
}

/**
 * Classifies a pending-review item as `recent` or `stale_backlog`.
 * Prefers the backend-provided `item.reviewAgeBucket` (Slice 2 contract) and falls back
 * gracefully to a 72-hour window against `referenceNowMs` for older daemons.
 */
export function classifyReviewAgeBucket(
  item: Pick<StewardSurfaceItem, 'reviewAgeBucket' | 'updatedAt'>,
  referenceNowMs: number,
): StewardReviewAgeBucket {
  if (item.reviewAgeBucket === 'recent' || item.reviewAgeBucket === 'stale_backlog') {
    return item.reviewAgeBucket;
  }
  const updatedMs = parseMs(item.updatedAt);
  if (!Number.isFinite(updatedMs) || !Number.isFinite(referenceNowMs)) {
    return 'recent';
  }
  return referenceNowMs - updatedMs > STEWARD_REVIEW_RECENT_WINDOW_MS ? 'stale_backlog' : 'recent';
}

/**
 * Picks the headline for a `free_text_question` card: prefers Slice 2 optional `headline`
 * (sanitized against raw paths / inline markdown), falling back to Slice 1 `formatQuestionPreview`.
 */
export function formatFreeTextQuestionTitle(
  card: Pick<Extract<StewardInlineCard, { kind: 'free_text_question' }>, 'question' | 'headline'>,
): string {
  const headline = typeof card.headline === 'string' ? card.headline.trim() : '';
  if (headline) {
    const cleaned = redactRawPathsInText(cleanCardDisplayText(headline)).trim();
    if (cleaned) return cleaned;
  }
  return formatQuestionPreview(card.question) || redactRawPathsInText(cleanCardDisplayText(card.question));
}

const RAW_INTERNAL_ENUM_RE =
  /^(?:retry|continue|review|rework|answer_choice|pending_verification|queued_workspace|user_intervened|awaiting_approval|stale_backlog|idle_open|done_recent|needs_user)$/i;

/**
 * Enforces the Persona compact-row metadata badge budget:
 * - When a row already carries both a readable summary and a primary action, extra badges are suppressed (0).
 * - Otherwise keeps at most `maxWhenSparse` (default 2, or 1 when summary OR action is present),
 *   redacting raw paths and dropping raw internal enum tokens.
 */
export function computeRowMetaBadges(input: {
  hasSummary: boolean;
  hasAction: boolean;
  candidates: readonly (string | null | undefined)[];
  maxWhenSparse?: number;
}): string[] {
  if (input.hasSummary && input.hasAction) return [];
  const cap = input.hasSummary || input.hasAction ? 1 : (input.maxWhenSparse ?? 2);
  if (cap <= 0) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of input.candidates) {
    if (!raw) continue;
    const cleaned = redactRawPathsInText(cleanCardDisplayText(raw)).trim();
    if (!cleaned || RAW_INTERNAL_ENUM_RE.test(cleaned)) continue;
    const key = cleaned.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
    if (out.length >= cap) break;
  }
  return out;
}

/** Localizes a single StewardSupervisionAction into human-readable copy (never raw English enums). */
export function supervisionActionLabel(action: StewardSupervisionAction): string {
  switch (action) {
    case 'retry':
      return t('loopx.stewardSupervision.action.retry');
    case 'continue':
      return t('loopx.stewardSupervision.action.continue');
    case 'review':
      return t('loopx.stewardSupervision.action.review');
    case 'rework':
      return t('loopx.stewardSupervision.action.rework');
    case 'answer_choice':
      return t('loopx.stewardSupervision.action.answer_choice');
  }
}

/** Formats a list of supervision actions using locale labels and separator. */
export function formatSupervisionActionsLocalized(actions: readonly StewardSupervisionAction[]): string {
  return actions.map((action) => supervisionActionLabel(action)).join(t('loopx.stewardSupervision.actionSep'));
}

function inlineCardPriority(card: StewardInlineCard): number {
  switch (card.kind) {
    case 'escalation_approval':
    case 'plan_approval':
    case 'thread_approval':
      return 0;
    case 'thread_input':
    case 'free_text_question':
      return 1;
    case 'review_escalated':
    case 'supervision_alert':
      return 2;
    case 'followup_due':
    case 'concern_report':
      return 4;
    case 'core_action_proposal':
      return 5;
  }
}

function ledgerItemTier(item: StewardLedgerItem): StewardGovernanceTier {
  if (item.governanceTier) return item.governanceTier;
  if (item.kind === 'core_goal' || item.goalId || item.promotedGoalId || item.linkedGoalId) return 'goal';
  if (item.task || item.taskId) return 'supervised';
  return 'observed';
}

function computeLedgerTotalCount(
  goals: readonly LoopxGoal[],
  ledger: StewardLedgerSnapshot | null | undefined,
): number {
  const ledgerItems = ledger?.ledgerCapture === false ? [] : (ledger?.items ?? []);
  const coreGoalIds = new Set(goals.map((g) => g.goalId));
  const ledgerCoreGoals = ledgerItems.filter(
    (item) => item.kind === 'core_goal' && (!item.goalId || !coreGoalIds.has(item.goalId)),
  );
  const knownGoalIds = new Set<string>([
    ...coreGoalIds,
    ...ledgerCoreGoals.map((i) => i.goalId).filter((id): id is string => Boolean(id)),
  ]);
  const unmergedPromotedGoalIds = new Set<string>();
  let unmergedPromotedNoIdCount = 0;
  let unpromotedSupervisedCount = 0;
  let observedCount = 0;

  for (const item of ledgerItems) {
    if (item.kind === 'core_goal' || item.phase === 'done_recent') continue;
    const tier = ledgerItemTier(item);
    const isSupervised = tier === 'supervised' || Boolean(item.promotedGoalId || item.supervisionFenced);
    if (isSupervised) {
      if (item.promotedGoalId || item.supervisionFenced) {
        const targetGoalId = item.promotedGoalId || item.linkedGoalId || null;
        if (targetGoalId) {
          if (!knownGoalIds.has(targetGoalId)) unmergedPromotedGoalIds.add(targetGoalId);
        } else {
          unmergedPromotedNoIdCount += 1;
        }
      } else {
        unpromotedSupervisedCount += 1;
      }
      continue;
    }
    if (tier === 'observed' && !item.goalId && !item.promotedGoalId && !item.linkedGoalId) {
      observedCount += 1;
    }
  }

  const goalCount = goals.length + ledgerCoreGoals.length + unmergedPromotedGoalIds.size + unmergedPromotedNoIdCount;
  return goalCount + unpromotedSupervisedCount + observedCount;
}

function sortByNewestUpdatedAt<T extends { updatedAt: string }>(items: T[]): T[] {
  return [...items].sort((a, b) => {
    const aMs = parseMs(a.updatedAt);
    const bMs = parseMs(b.updatedAt);
    if (Number.isFinite(aMs) && Number.isFinite(bMs) && aMs !== bMs) {
      return bMs - aMs;
    }
    return b.updatedAt.localeCompare(a.updatedAt);
  });
}

/**
 * Pure TypeScript projection for the unified 4-lane Steward Board.
 * Produces one authoritative count set shared across the topbar badge, quiet composer pills,
 * and board lane headers so counts never diverge or jump when opening/closing the board.
 */
export function buildStewardBoardModel(input: BuildStewardBoardInput): StewardBoardModel {
  const {
    surface,
    waitingGoals = [],
    goals = [],
    attention = [],
    threads = [],
    ledger = null,
    stewardMonitorCount = 0,
    hasBridge = false,
    hasWorkerReview = false,
    hasCoreFailure = false,
  } = input;

  const surfaceGeneratedMs = parseMs(surface?.generatedAt);
  const referenceNowMs =
    typeof input.nowMs === 'number' && Number.isFinite(input.nowMs)
      ? input.nowMs
      : Number.isFinite(surfaceGeneratedMs)
        ? surfaceGeneratedMs
        : Date.now();

  // ---- Lane 1: Needs You ----
  const needsYou: StewardNeedsYouEntry[] = [];
  const seenNeedsIds = new Set<string>();
  const coveredFollowupIds = new Set<string>();
  const coveredConcernIds = new Set<string>();

  for (const card of surface?.inlineCards ?? []) {
    if (seenNeedsIds.has(card.id)) continue;
    seenNeedsIds.add(card.id);
    if (card.kind === 'followup_due') coveredFollowupIds.add(card.followupId);
    if (card.kind === 'concern_report') coveredConcernIds.add(card.concernId);
    needsYou.push({
      id: `card:${card.id}`,
      kind: 'inline_card',
      priority: inlineCardPriority(card),
      card,
    });
  }

  const waitingGoalIdSet = new Set<string>();
  for (const goal of waitingGoals) {
    if (waitingGoalIdSet.has(goal.goalId)) continue;
    waitingGoalIdSet.add(goal.goalId);
    needsYou.push({
      id: `goal:${goal.goalId}`,
      kind: 'waiting_goal',
      priority: 3,
      goal: {
        ...goal,
        title: redactRawPathsInText(cleanCardDisplayText(goal.title)) || goal.goalId,
        summary: goal.summary ? redactRawPathsInText(cleanCardDisplayText(goal.summary)) : null,
      },
    });
  }

  // Also include due followups and unacked reported concerns not already emitted as inline cards.
  for (const followup of surface?.followups ?? []) {
    if (followup.status !== 'due' || coveredFollowupIds.has(followup.id)) continue;
    needsYou.push({
      id: `followup:${followup.id}`,
      kind: 'due_followup',
      priority: 4,
      followup,
    });
  }
  for (const concern of surface?.concerns ?? []) {
    if (concern.status !== 'reported' || concern.acknowledgedAt || coveredConcernIds.has(concern.id)) continue;
    needsYou.push({
      id: `concern:${concern.id}`,
      kind: 'reported_concern',
      priority: 4,
      concern,
    });
  }

  // Stable priority sort (lower priority number = more urgent; floats to top).
  needsYou.sort((a, b) => a.priority - b.priority);

  // ---- Lane 2: In Progress ----
  const inProgressSurface: StewardInProgressEntry[] = [];
  const seenInProgressThreads = new Set<string>();
  const seenInProgressTasks = new Set<string>();
  const seenInProgressGoals = new Set<string>();

  for (const item of sortByNewestUpdatedAt(surface?.inProgress ?? [])) {
    if (item.taskId) {
      if (seenInProgressTasks.has(item.taskId)) continue;
      seenInProgressTasks.add(item.taskId);
    }
    if (item.threadId) {
      if (seenInProgressThreads.has(item.threadId)) continue;
      seenInProgressThreads.add(item.threadId);
    }
    const cleanedTitle = redactRawPathsInText(cleanCardDisplayText(item.title)) || item.title;
    const cleanedSummary = item.summary ? redactRawPathsInText(cleanCardDisplayText(item.summary)) : null;
    inProgressSurface.push({
      id: `inprog:${item.id}`,
      kind: 'surface_item',
      title: cleanedTitle,
      summary: cleanedSummary,
      updatedAt: item.updatedAt,
      item,
      taskId: item.taskId,
      threadId: item.threadId,
      goalId: null,
      cwd: item.cwd ? formatScopeFolderTail(item.cwd) || null : null,
    });
  }

  const retryingEntries: StewardInProgressEntry[] = [];
  for (const thread of threads) {
    if (thread.archivedAt || !thread.autoRetry) continue;
    if (seenInProgressThreads.has(thread.id)) continue;
    seenInProgressThreads.add(thread.id);
    retryingEntries.push({
      id: `retry:${thread.id}`,
      kind: 'retrying_thread',
      title: redactRawPathsInText(cleanCardDisplayText(thread.title)) || thread.id,
      summary: t('loopx.stewardBoard.retryPending', thread.autoRetry.attempts, thread.autoRetry.max),
      updatedAt: thread.updatedAt,
      thread,
      attempts: thread.autoRetry.attempts,
      maxAttempts: thread.autoRetry.max,
      threadId: thread.id,
      cwd: thread.cwd ? formatScopeFolderTail(thread.cwd) || null : null,
    });
  }

  const attentionWaitingIds = needsYouGoalIds([...attention]);
  const activeGoalEntries: StewardInProgressEntry[] = [];
  for (const goal of goals) {
    if (goal.activationState !== 'active') continue;
    if (waitingGoalIdSet.has(goal.goalId) || attentionWaitingIds.has(goal.goalId)) continue;
    if (seenInProgressGoals.has(goal.goalId)) continue;
    seenInProgressGoals.add(goal.goalId);
    const boundThread = threads.find(
      (th) => !th.archivedAt && (th.loopx?.goalId === goal.goalId || th.loopxInfo?.goalId === goal.goalId),
    );
    if (boundThread && seenInProgressThreads.has(boundThread.id)) continue;
    const objectiveText = goal.objective ? redactRawPathsInText(cleanCardDisplayText(goal.objective)) : null;
    activeGoalEntries.push({
      id: `active-goal:${goal.goalId}`,
      kind: 'active_goal',
      title: redactRawPathsInText(cleanCardDisplayText(goal.title)) || goal.goalId,
      summary: objectiveText && objectiveText !== goal.title ? objectiveText : null,
      updatedAt: goal.updatedAt ?? '',
      goal,
      goalId: goal.goalId,
      threadId: boundThread?.id ?? null,
    });
  }

  const watchEntries: StewardInProgressEntry[] = [];
  for (const concern of surface?.concerns ?? []) {
    if (concern.status !== 'open') continue;
    watchEntries.push({
      id: `open-concern:${concern.id}`,
      kind: 'open_concern',
      title: redactRawPathsInText(cleanCardDisplayText(concern.title)) || concern.title,
      summary: concern.conditionSummary
        ? redactRawPathsInText(cleanCardDisplayText(concern.conditionSummary))
        : null,
      updatedAt: concern.updatedAt,
      concern,
    });
  }
  for (const followup of surface?.followups ?? []) {
    if (followup.status !== 'scheduled') continue;
    watchEntries.push({
      id: `sched-followup:${followup.id}`,
      kind: 'scheduled_followup',
      title: redactRawPathsInText(cleanCardDisplayText(followup.prompt)) || followup.prompt,
      summary: followup.dueAt,
      updatedAt: followup.updatedAt,
      followup,
    });
  }

  const inProgress: StewardInProgressEntry[] = [
    ...inProgressSurface,
    ...retryingEntries,
    ...activeGoalEntries,
    ...watchEntries,
  ];

  // ---- Lane 3: Pending Review (recent vs stale_backlog) ----
  const recent: StewardPendingReviewEntry[] = [];
  const staleBacklog: StewardPendingReviewEntry[] = [];
  const seenReviewIds = new Set<string>();

  for (const item of sortByNewestUpdatedAt(surface?.stewardReviewing ?? [])) {
    const dedupeKey = item.taskId || item.id;
    if (seenReviewIds.has(dedupeKey)) continue;
    seenReviewIds.add(dedupeKey);
    const ageBucket = classifyReviewAgeBucket(item, referenceNowMs);
    const entry: StewardPendingReviewEntry = {
      id: item.id,
      item,
      taskId: item.taskId,
      threadId: item.threadId,
      title: redactRawPathsInText(cleanCardDisplayText(item.title)) || item.title,
      summary: cleanReviewingSummary(item.summary),
      ageBucket,
      awaitingOwnerDecision: item.reviewStatus === 'pending_verification',
      reviewSummary: item.reviewSummary ? redactRawPathsInText(cleanCardDisplayText(item.reviewSummary)) : null,
      updatedAt: item.updatedAt,
      cwd: item.cwd ? formatScopeFolderTail(item.cwd) || null : null,
    };
    if (ageBucket === 'stale_backlog') staleBacklog.push(entry);
    else recent.push(entry);
  }

  // ---- Lane 4: Ledger & Monitors ----
  const ledgerCount = computeLedgerTotalCount(goals, ledger);
  const monitorCount = Math.max(0, stewardMonitorCount);
  const hasLedgerContent = Boolean(
    ledgerCount > 0 || monitorCount > 0 || hasBridge || hasWorkerReview || hasCoreFailure,
  );

  const counts: StewardBoardCounts = {
    needsYouCount: needsYou.length,
    inProgressCount: inProgress.length,
    pendingReviewRecentCount: recent.length,
    pendingReviewBacklogCount: staleBacklog.length,
    pendingReviewTotalCount: recent.length + staleBacklog.length,
    ledgerCount,
    monitorCount,
  };

  const visibleLanes: StewardBoardLaneId[] = [];
  if (counts.needsYouCount > 0) visibleLanes.push('needs_you');
  if (counts.inProgressCount > 0) visibleLanes.push('in_progress');
  if (counts.pendingReviewTotalCount > 0) visibleLanes.push('pending_review');
  if (hasLedgerContent) visibleLanes.push('ledger_monitors');

  // Quiet bottom pills: at most 2 pills (0 when nothing urgent/active/recent-review).
  const quietPills: StewardQuietPill[] = [];
  if (counts.needsYouCount > 0) {
    quietPills.push({
      lane: 'needs_you',
      count: counts.needsYouCount,
      tone: 'attention',
      labelKey: 'loopx.stewardBoard.laneNeedsYou',
    });
  }
  if (counts.inProgressCount > 0) {
    quietPills.push({
      lane: 'in_progress',
      count: counts.inProgressCount,
      tone: 'live',
      labelKey: 'loopx.stewardBoard.laneInProgress',
    });
  } else if (counts.pendingReviewRecentCount > 0) {
    quietPills.push({
      lane: 'pending_review',
      count: counts.pendingReviewRecentCount,
      tone: 'neutral',
      labelKey: 'loopx.stewardBoard.lanePendingReview',
    });
  }

  // Single authoritative topbar badge matching the leading quiet pill & board lane header.
  let topbarBadge: StewardBoardTopbarBadge | null = null;
  if (counts.needsYouCount > 0) {
    topbarBadge = { lane: 'needs_you', count: counts.needsYouCount, tone: 'attention' };
  } else if (counts.inProgressCount > 0) {
    topbarBadge = { lane: 'in_progress', count: counts.inProgressCount, tone: 'live' };
  } else if (counts.pendingReviewRecentCount > 0) {
    topbarBadge = { lane: 'pending_review', count: counts.pendingReviewRecentCount, tone: 'neutral' };
  } else if (counts.pendingReviewBacklogCount > 0) {
    topbarBadge = { lane: 'pending_review', count: counts.pendingReviewBacklogCount, tone: 'muted' };
  }

  return {
    counts,
    needsYou,
    inProgress,
    pendingReview: { recent, staleBacklog },
    visibleLanes,
    quietPills,
    topbarBadge,
    hasLedgerContent,
    generatedAt: surface?.generatedAt ?? null,
  };
}

export interface StewardSurfaceState {
  surface: StewardSurfaceSnapshot | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

/**
 * Lifted single-source hook for `GET /api/steward/surface` shared across the Steward topbar,
 * StewardConversation quiet pills, StewardBoard 4 lanes, and EntityDetailDrawer.
 */
export function useStewardSurface(
  api: Api | null,
  active: boolean,
  refreshTick: number,
  pollIntervalMs = 4000,
): StewardSurfaceState {
  const [reading, setReading] = useState<{
    api: Api;
    surface: StewardSurfaceSnapshot | null;
    error: string | null;
  }>();
  const [loading, setLoading] = useState(false);
  const request = useRef<() => void>();
  const reload = useCallback(() => request.current?.(), []);
  useEffect(() => { setReading(undefined); }, [api]);

  useEffect(() => {
    if (!active || !api || api.demo || typeof api.stewardSurface !== 'function') {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let again = false;

    // Poll after settlement. A user action or a burst of Todo changes during
    // a slow read needs one fresh snapshot, without restarting the read.
    const read = async (foreground: boolean) => {
      if (pending) { again = true; return; }
      pending = true;
      clearTimeout(timer);
      if (foreground) setLoading(true);
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(60_000)]);
        const surface = await api.stewardSurface(signal);
        signal.throwIfAborted();
        setReading({ api, surface, error: null });
      } catch (err) {
        if (controller.signal.aborted) return;
        const error = err instanceof Error ? err.message : String(err);
        setReading(prev => ({ api, surface: prev?.api === api ? prev.surface : null, error }));
      }
      pending = false;
      setLoading(false);
      if (again) {
        again = false;
        void read(false);
      } else if (pollIntervalMs > 0) {
        timer = setTimeout(() => void read(false), pollIntervalMs);
      }
    };
    request.current = () => { void read(true); };
    return () => {
      request.current = undefined;
      clearTimeout(timer);
      controller.abort();
    };
  }, [api, active, pollIntervalMs]);
  useEffect(reload, [api, active, pollIntervalMs, refreshTick, reload]);

  const current = reading?.api === api ? reading : undefined;
  return { surface: current?.surface ?? null, loading, error: current?.error ?? null, reload };
}
