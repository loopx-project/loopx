import { useEffect, useRef, useState } from 'react';
import type {
  Api,
  StewardBatchReviewAction,
  StewardLedgerItem,
  StewardLedgerSnapshot,
  Thread,
  Todo,
} from '../api';
import { ApiError } from '../api';
import { t } from '../i18n';
import type { GoalRequest, GoalSection } from '../loopx/goal-navigation';
import type { LarkBridgeSnapshot } from '../loopx/lark-bridge';
import type { LoopxAttention, LoopxGoal, LoopxStatusFailure } from '../loopx/status';
import {
  computeRowMetaBadges,
  DEFAULT_VISIBLE_IN_PROGRESS_ITEMS,
  DEFAULT_VISIBLE_RECENT_REVIEWING_ITEMS,
  STEWARD_BATCH_REVIEW_CHUNK_SIZE,
  type StewardBoardLaneId,
  type StewardBoardModel,
  type StewardInProgressEntry,
  type StewardNeedsYouEntry,
  type StewardPendingReviewEntry,
} from '../loopx/steward-board';
import type { EntityTarget } from './EntityMarkdown';
import {
  EscalationReceiptBar,
  StewardInlineCards,
  type EscalationResolvedReceipt,
} from './StewardInlineCards';
import { StewardOverview } from './StewardOverview';
import { IconBack, IconChevronRight, IconClose, IconRefresh } from './icons';

const DEFAULT_VISIBLE_BACKLOG_ITEMS = 12;

export interface StewardBoardProps {
  mode: 'dock' | 'sheet';
  model: StewardBoardModel;
  initialLane?: StewardBoardLaneId | null;
  laneSignal?: number;
  coveredByDrawer?: boolean;
  api?: Api;
  token: string | undefined;
  goals: LoopxGoal[];
  attention: LoopxAttention[];
  failure: LoopxStatusFailure | null;
  loading: boolean;
  threads: Thread[];
  defaultAgent: string;
  pickDirectory?: () => Promise<string | null>;
  onBrowseFiles?: (threadId: string) => void;
  onOpenAll?: () => void;
  focusedGoal?: GoalRequest;
  ledger?: StewardLedgerSnapshot | null;
  bridgeSnap?: LarkBridgeSnapshot | null;
  stewardMonitorGoal?: LoopxGoal | null;
  activeGoalDetailId?: string | null;
  readOnlySession?: boolean;
  onOpenGoalDetail?: (goal: LoopxGoal, opts?: { section?: GoalSection | null; reportId?: string | null }) => void;
  onOpenLarkBridge?: () => void;
  onOpenStewardNotify?: () => void;
  workerReview?: { api: Api; matters: Todo[]; retry?: () => void };
  onClose: () => void;
  onLaneChange?: (lane: 'all' | StewardBoardLaneId) => void;
  onRefresh: () => void;
  onChanged: () => void;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread: (threadId: string) => void;
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
}

type BoardFilter = 'all' | StewardBoardLaneId;

function isBatchUnsupportedError(err: unknown): boolean {
  if (err instanceof ApiError) {
    return err.status === 404 || err.status === 405 || err.status === 501;
  }
  const msg = err instanceof Error ? err.message : String(err);
  return /\b(404|405|501|not\s+found|not\s+implemented|unsupported)\b/i.test(msg);
}

/**
 * Unified Persona-style 4-lane Steward Board:
 * - Desktop (`mode="dock"`): right-docked pane beside the Steward conversation.
 * - Mobile (`mode="sheet"`): full-width, full-height accessible slide-over dialog.
 */
export function StewardBoard({
  mode,
  model,
  initialLane = null,
  laneSignal = 0,
  coveredByDrawer = false,
  api,
  token,
  goals,
  attention,
  failure,
  loading,
  threads,
  defaultAgent,
  pickDirectory,
  onBrowseFiles,
  onOpenAll,
  focusedGoal,
  ledger,
  bridgeSnap,
  stewardMonitorGoal,
  activeGoalDetailId,
  readOnlySession = false,
  onOpenGoalDetail,
  onOpenLarkBridge,
  onOpenStewardNotify,
  workerReview,
  onClose,
  onLaneChange,
  onRefresh,
  onChanged,
  onOpenEntity,
  onOpenGoal,
  onOpenThread,
  onPeekSession,
}: StewardBoardProps) {
  const [activeFilter, setActiveFilter] = useState<BoardFilter>(() =>
    initialLane === 'ledger_monitors' || focusedGoal || workerReview
      ? 'ledger_monitors'
      : initialLane ?? 'all',
  );
  const [inProgressExpanded, setInProgressExpanded] = useState(false);
  const [recentReviewExpanded, setRecentReviewExpanded] = useState(false);
  const [backlogOpen, setBacklogOpen] = useState(false);
  const [backlogListExpanded, setBacklogListExpanded] = useState(false);
  const [ledgerInlineOpen, setLedgerInlineOpen] = useState(false);

  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [rowError, setRowError] = useState<Record<string, string>>({});
  const [batchBusy, setBatchBusy] = useState<StewardBatchReviewAction | null>(null);
  const [batchNotice, setBatchNotice] = useState<string | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [escalationReceipts, setEscalationReceipts] = useState<EscalationResolvedReceipt[]>([]);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const savedScrollTopRef = useRef(0);
  const wasCoveredRef = useRef(false);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // Sync lane filter when opened from topbar badge, quiet status pills, or deep-linked goal/review.
  useEffect(() => {
    if (focusedGoal || workerReview || initialLane === 'ledger_monitors') {
      setActiveFilter('ledger_monitors');
    } else {
      setActiveFilter(initialLane ?? 'all');
    }
    bodyRef.current?.scrollTo?.({ top: 0, behavior: 'auto' });
  }, [initialLane, laneSignal, focusedGoal, workerReview]);

  // Preserve and restore scroll position when EntityDetailDrawer opens over the board and returns.
  useEffect(() => {
    if (coveredByDrawer) {
      if (bodyRef.current) savedScrollTopRef.current = bodyRef.current.scrollTop;
      wasCoveredRef.current = true;
    } else if (wasCoveredRef.current) {
      wasCoveredRef.current = false;
      if (bodyRef.current) bodyRef.current.scrollTop = savedScrollTopRef.current;
    }
  }, [coveredByDrawer]);

  // Mobile sheet focus entry and Escape dismissal (yielding to nested dialogs / EntityDetailDrawer).
  useEffect(() => {
    if (mode !== 'sheet' || coveredByDrawer) return;
    closeBtnRef.current?.focus({ preventScroll: true });
    if (typeof document === 'undefined') return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return;
      if (document.querySelector('[data-testid="entity-detail-drawer"], .pop-panel, .dialog-scrim')) return;
      event.preventDefault();
      event.stopPropagation();
      onCloseRef.current();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [mode, coveredByDrawer]);

  const selectFilter = (target: BoardFilter) => {
    setActiveFilter(target);
    onLaneChange?.(target);
    bodyRef.current?.scrollTo?.({ top: 0, behavior: 'auto' });
  };

  const runRowAction = async (key: string, fn: () => Promise<unknown>) => {
    setBusyKey(key);
    setRowError((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    try {
      await fn();
      onChanged();
    } catch (err) {
      setRowError((prev) => ({
        ...prev,
        [key]: err instanceof Error ? err.message : String(err),
      }));
    } finally {
      setBusyKey((cur) => (cur === key ? null : cur));
    }
  };

  const runBatchBacklogReview = async (action: StewardBatchReviewAction) => {
    const turns = new Map(model.pendingReview.staleBacklog.map(entry => [entry.taskId, entry.item.turnId]));
    const taskIds = model.pendingReview.staleBacklog
      .map((entry) => entry.taskId)
      .filter((id): id is string => Boolean(id));
    if (taskIds.length === 0) {
      setBatchError(t('loopx.stewardBoard.batchEmpty'));
      setBatchNotice(null);
      return;
    }
    if (!api || typeof api.stewardBatchReviewTasks !== 'function') {
      setBatchError(t('loopx.stewardBoard.batchUnsupported'));
      setBatchNotice(null);
      return;
    }
    setBatchBusy(action);
    setBatchError(null);
    setBatchNotice(null);
    try {
      let updatedCount = 0;
      let skippedCount = 0;
      let failedCount = 0;
      for (let i = 0; i < taskIds.length; i += STEWARD_BATCH_REVIEW_CHUNK_SIZE) {
        const chunk = taskIds.slice(i, i + STEWARD_BATCH_REVIEW_CHUNK_SIZE);
        const res = await api.stewardBatchReviewTasks(
          chunk,
          action,
          action === 'dismiss' ? 'stale_backlog_batch_dismiss' : 'stale_backlog_batch_accept',
          chunk.every(id => turns.get(id) === undefined) ? undefined
            : Object.fromEntries(chunk.map(id => [id, turns.get(id) ?? null])),
        );
        updatedCount += res.updated.length;
        skippedCount += res.skipped.length;
        failedCount += res.failed.length;
      }
      setBatchNotice(t('loopx.stewardBoard.batchSummary', updatedCount, skippedCount, failedCount));
      onChanged();
    } catch (err) {
      setBatchError(
        isBatchUnsupportedError(err)
          ? t('loopx.stewardBoard.batchUnsupported')
          : err instanceof Error
            ? err.message
            : String(err),
      );
    } finally {
      setBatchBusy(null);
    }
  };

  const openThreadOrPeek = (threadId: string, title?: string) => {
    if (onPeekSession) onPeekSession({ kind: 'thread', threadId }, title);
    else onOpenThread(threadId);
  };

  const openTaskDetail = (taskId: string | null, threadId: string | null, title: string) => {
    if (taskId && onOpenEntity) {
      onOpenEntity({ kind: 'task', id: taskId });
      return;
    }
    if (threadId) openThreadOrPeek(threadId, title);
  };

  const { counts } = model;
  const hasLaneContent = (lane: StewardBoardLaneId): boolean => {
    if (lane === 'needs_you') return counts.needsYouCount > 0;
    if (lane === 'in_progress') return counts.inProgressCount > 0;
    if (lane === 'pending_review') return counts.pendingReviewTotalCount > 0;
    return Boolean(model.hasLedgerContent || focusedGoal || workerReview);
  };
  const effectiveFilter: BoardFilter =
    activeFilter === 'all' || hasLaneContent(activeFilter) ? activeFilter : 'all';

  useEffect(() => {
    if (effectiveFilter !== activeFilter) {
      setActiveFilter(effectiveFilter);
    }
  }, [effectiveFilter, activeFilter]);
  const pendingReviewBadgeCount =
    counts.pendingReviewRecentCount > 0
      ? counts.pendingReviewRecentCount
      : counts.pendingReviewBacklogCount;

  const visibleInProgress = inProgressExpanded
    ? model.inProgress
    : model.inProgress.slice(0, DEFAULT_VISIBLE_IN_PROGRESS_ITEMS);
  const hiddenInProgressCount = Math.max(0, model.inProgress.length - visibleInProgress.length);

  const visibleRecentReviews = recentReviewExpanded
    ? model.pendingReview.recent
    : model.pendingReview.recent.slice(0, DEFAULT_VISIBLE_RECENT_REVIEWING_ITEMS);
  const hiddenRecentReviewCount = Math.max(
    0,
    model.pendingReview.recent.length - visibleRecentReviews.length,
  );

  const visibleBacklogReviews = backlogListExpanded
    ? model.pendingReview.staleBacklog
    : model.pendingReview.staleBacklog.slice(0, DEFAULT_VISIBLE_BACKLOG_ITEMS);
  const hiddenBacklogCount = Math.max(
    0,
    model.pendingReview.staleBacklog.length - visibleBacklogReviews.length,
  );

  const renderNeedsYouEntry = (entry: StewardNeedsYouEntry) => {
    if (entry.kind === 'inline_card') {
      return (
        <div key={entry.id} className="steward-board-card-wrap" data-needs-kind={entry.card.kind}>
          <StewardInlineCards
            cards={[entry.card]}
            api={api}
            token={token}
            compact
            onChanged={onChanged}
            onOpenGoal={onOpenGoal}
            onOpenThread={(threadId) => openThreadOrPeek(threadId)}
            onEscalationResolved={(receipt) => {
              if (receipt.decision !== 'approve') return;
              setEscalationReceipts((prev) => [
                receipt,
                ...prev.filter((item) => item.proposalId !== receipt.proposalId),
              ]);
            }}
          />
        </div>
      );
    }

    if (entry.kind === 'waiting_goal') {
      const { goal } = entry;
      const summary = goal.summary;
      const badges = computeRowMetaBadges({
        hasSummary: Boolean(summary),
        hasAction: true,
        candidates: [t('loopx.stewardBoard.waitingGoalHint')],
      });
      return (
        <div key={entry.id} className="steward-board-row" data-needs-kind="waiting_goal">
          <button
            type="button"
            className="steward-board-row-main"
            onClick={() => {
              if (goal.threadId) openThreadOrPeek(goal.threadId, goal.title);
              else onOpenGoal?.(goal.goalId);
            }}
          >
            <span className="steward-board-row-top">
              <span className="steward-board-dot is-attention" aria-hidden="true" />
              <span className="steward-board-row-title">{goal.title}</span>
            </span>
            {(summary || badges.length > 0) && (
              <span className="steward-board-row-sub">
                {summary ? <span className="steward-board-row-summary">{summary}</span> : null}
                {badges.map((badge) => (
                  <span key={badge} className="steward-board-meta-badge">
                    {badge}
                  </span>
                ))}
              </span>
            )}
          </button>
          <button
            type="button"
            className="steward-board-row-action"
            onClick={() => {
              if (goal.threadId) openThreadOrPeek(goal.threadId, goal.title);
              else onOpenGoal?.(goal.goalId);
            }}
          >
            {t('loopx.stewardBoard.openItem')}
          </button>
        </div>
      );
    }

    if (entry.kind === 'due_followup') {
      const { followup } = entry;
      const err = rowError[entry.id];
      const isBusy = busyKey === entry.id;
      return (
        <div key={entry.id} className="steward-board-row is-stackable" data-needs-kind="due_followup">
          <div className="steward-board-row-main is-static">
            <span className="steward-board-row-top">
              <span className="steward-board-dot is-attention" aria-hidden="true" />
              <span className="steward-board-row-title">{followup.prompt}</span>
            </span>
            <span className="steward-board-row-sub">
              <span className="steward-board-row-summary">{t('loopx.stewardCard.followupDue')}</span>
            </span>
          </div>
          {api?.stewardAckFollowup && (
            <button
              type="button"
              className="steward-board-row-action is-primary"
              disabled={isBusy}
              onClick={() =>
                void runRowAction(entry.id, () => api.stewardAckFollowup(followup.id, followup.dueAt))
              }
            >
              {isBusy ? t('common.loading') : t('loopx.stewardCard.ack')}
            </button>
          )}
          {err && (
            <p className="steward-board-row-err" role="alert">
              {err}
            </p>
          )}
        </div>
      );
    }

    const { concern } = entry;
    const err = rowError[entry.id];
    const isBusy = busyKey === entry.id;
    return (
      <div key={entry.id} className="steward-board-row is-stackable" data-needs-kind="reported_concern">
        <div className="steward-board-row-main is-static">
          <span className="steward-board-row-top">
            <span className="steward-board-dot is-attention" aria-hidden="true" />
            <span className="steward-board-row-title">{concern.title}</span>
          </span>
          {(concern.reportText || concern.conditionSummary) && (
            <span className="steward-board-row-sub">
              <span className="steward-board-row-summary">
                {concern.reportText || concern.conditionSummary}
              </span>
            </span>
          )}
        </div>
        {api?.stewardAckConcern && (
          <button
            type="button"
            className="steward-board-row-action is-primary"
            disabled={isBusy}
            onClick={() => void runRowAction(entry.id, () => api.stewardAckConcern(concern.id))}
          >
            {isBusy ? t('common.loading') : t('loopx.stewardCard.ack')}
          </button>
        )}
        {err && (
          <p className="steward-board-row-err" role="alert">
            {err}
          </p>
        )}
      </div>
    );
  };

  const renderInProgressRow = (entry: StewardInProgressEntry) => {
    const err = rowError[entry.id];
    const isBusy = busyKey === entry.id;

    if (entry.kind === 'surface_item') {
      const hasStop = Boolean(entry.threadId && api?.stewardInterruptAgent);
      const badges = computeRowMetaBadges({
        hasSummary: Boolean(entry.summary),
        hasAction: hasStop,
        candidates: [entry.cwd],
      });
      return (
        <div
          key={entry.id}
          className="steward-board-row is-stackable"
          data-inprogress-kind="surface_item"
          data-task-id={entry.taskId ?? undefined}
        >
          <button
            type="button"
            className="steward-board-row-main"
            onClick={() => openTaskDetail(entry.taskId, entry.threadId, entry.title)}
          >
            <span className="steward-board-row-top">
              <span className="steward-board-dot is-live" aria-hidden="true" />
              <span className="steward-board-row-title">{entry.title}</span>
            </span>
            {(entry.summary || badges.length > 0) && (
              <span className="steward-board-row-sub">
                {entry.summary ? (
                  <span className="steward-board-row-summary">{entry.summary}</span>
                ) : null}
                {badges.map((badge) => (
                  <span key={badge} className="steward-board-meta-badge">
                    {badge}
                  </span>
                ))}
              </span>
            )}
          </button>
          {hasStop && (
            <button
              type="button"
              className="steward-board-row-action"
              disabled={isBusy}
              onClick={() =>
                void runRowAction(entry.id, () => api!.stewardInterruptAgent(entry.threadId!))
              }
            >
              {isBusy ? t('common.loading') : t('loopx.stewardCard.stop')}
            </button>
          )}
          {err && (
            <p className="steward-board-row-err" role="alert">
              {err}
            </p>
          )}
        </div>
      );
    }

    if (entry.kind === 'retrying_thread') {
      const badges = computeRowMetaBadges({
        hasSummary: Boolean(entry.summary),
        hasAction: true,
        candidates: [entry.cwd],
      });
      return (
        <div key={entry.id} className="steward-board-row" data-inprogress-kind="retrying_thread">
          <button
            type="button"
            className="steward-board-row-main"
            onClick={() => openThreadOrPeek(entry.threadId, entry.title)}
          >
            <span className="steward-board-row-top">
              <span className="steward-board-dot is-live" aria-hidden="true" />
              <span className="steward-board-row-title">{entry.title}</span>
            </span>
            {(entry.summary || badges.length > 0) && (
              <span className="steward-board-row-sub">
                {entry.summary ? (
                  <span className="steward-board-row-summary">{entry.summary}</span>
                ) : null}
                {badges.map((badge) => (
                  <span key={badge} className="steward-board-meta-badge">
                    {badge}
                  </span>
                ))}
              </span>
            )}
          </button>
          <button
            type="button"
            className="steward-board-row-action"
            onClick={() => openThreadOrPeek(entry.threadId, entry.title)}
          >
            {t('loopx.stewardBoard.openItem')}
          </button>
        </div>
      );
    }

    if (entry.kind === 'active_goal') {
      const badges = computeRowMetaBadges({
        hasSummary: Boolean(entry.summary),
        hasAction: true,
        candidates: [t('loopx.stewardBoard.activeGoalHint')],
      });
      return (
        <div key={entry.id} className="steward-board-row" data-inprogress-kind="active_goal">
          <button
            type="button"
            className="steward-board-row-main"
            onClick={() => {
              if (entry.threadId) openThreadOrPeek(entry.threadId, entry.title);
              else onOpenGoal?.(entry.goalId);
            }}
          >
            <span className="steward-board-row-top">
              <span className="steward-board-dot is-live" aria-hidden="true" />
              <span className="steward-board-row-title">{entry.title}</span>
            </span>
            {(entry.summary || badges.length > 0) && (
              <span className="steward-board-row-sub">
                {entry.summary ? (
                  <span className="steward-board-row-summary">{entry.summary}</span>
                ) : null}
                {badges.map((badge) => (
                  <span key={badge} className="steward-board-meta-badge">
                    {badge}
                  </span>
                ))}
              </span>
            )}
          </button>
          <button
            type="button"
            className="steward-board-row-action"
            onClick={() => {
              if (entry.threadId) openThreadOrPeek(entry.threadId, entry.title);
              else onOpenGoal?.(entry.goalId);
            }}
          >
            {t('loopx.stewardBoard.openItem')}
          </button>
        </div>
      );
    }

    const canCancel =
      entry.kind === 'open_concern'
        ? Boolean(api?.stewardCancelConcern)
        : Boolean(api?.stewardCancelFollowup);
    const hint =
      entry.kind === 'open_concern'
        ? t('loopx.stewardBoard.openConcernHint')
        : t('loopx.stewardBoard.scheduledFollowupHint');
    const badges = computeRowMetaBadges({
      hasSummary: Boolean(entry.summary),
      hasAction: canCancel,
      candidates: [hint],
    });
    return (
      <div key={entry.id} className="steward-board-row is-stackable" data-inprogress-kind={entry.kind}>
        <div className="steward-board-row-main is-static">
          <span className="steward-board-row-top">
            <span className="steward-board-dot is-muted" aria-hidden="true" />
            <span className="steward-board-row-title">{entry.title}</span>
          </span>
          {(entry.summary || badges.length > 0) && (
            <span className="steward-board-row-sub">
              {entry.summary ? (
                <span className="steward-board-row-summary">{entry.summary}</span>
              ) : null}
              {badges.map((badge) => (
                <span key={badge} className="steward-board-meta-badge">
                  {badge}
                </span>
              ))}
            </span>
          )}
        </div>
        {canCancel && (
          <button
            type="button"
            className="steward-board-row-action"
            disabled={isBusy}
            onClick={() =>
              void runRowAction(entry.id, () =>
                entry.kind === 'open_concern'
                  ? api!.stewardCancelConcern(entry.concern.id)
                  : api!.stewardCancelFollowup(entry.followup.id),
              )
            }
          >
            {isBusy ? t('common.loading') : t('loopx.stewardCard.cancel')}
          </button>
        )}
        {err && (
          <p className="steward-board-row-err" role="alert">
            {err}
          </p>
        )}
      </div>
    );
  };

  const renderPendingReviewRow = (entry: StewardPendingReviewEntry) => {
    const err = rowError[entry.id];
    const isBusy = busyKey === entry.id;
    const summary = entry.summary || entry.reviewSummary;
    const canQuickAccept = Boolean(
      entry.awaitingOwnerDecision && entry.taskId && api?.stewardReviewTask,
    );
    const hasAction = Boolean(canQuickAccept || entry.taskId || entry.threadId);
    const badges = computeRowMetaBadges({
      hasSummary: Boolean(summary),
      hasAction,
      candidates: [entry.cwd],
    });

    return (
      <div
        key={entry.id}
        className="steward-board-row is-stackable"
        data-review-row-id={entry.taskId ?? entry.id}
        data-review-age-bucket={entry.ageBucket}
      >
        <button
          type="button"
          className="steward-board-row-main"
          onClick={() => openTaskDetail(entry.taskId, entry.threadId, entry.title)}
        >
          <span className="steward-board-row-top">
            <span
              className={`steward-board-dot ${entry.ageBucket === 'stale_backlog' ? 'is-muted' : 'is-review'}`}
              aria-hidden="true"
            />
            <span className="steward-board-row-title">{entry.title}</span>
          </span>
          {(summary || badges.length > 0) && (
            <span className="steward-board-row-sub">
              {summary ? <span className="steward-board-row-summary">{summary}</span> : null}
              {badges.map((badge) => (
                <span key={badge} className="steward-board-meta-badge">
                  {badge}
                </span>
              ))}
            </span>
          )}
        </button>
        {canQuickAccept ? (
          <button
            type="button"
            className="steward-board-row-action is-primary"
            data-board-review-action="accept"
            disabled={isBusy}
            onClick={() =>
              void runRowAction(entry.id, () =>
                api!.stewardReviewTask(entry.taskId!, { expectedLastTurnId: entry.item.turnId, action: 'accept' }),
              )
            }
          >
            {isBusy ? t('common.loading') : t('loopx.stewardCard.confirmAccept')}
          </button>
        ) : hasAction ? (
          <button
            type="button"
            className="steward-board-row-action"
            data-board-review-action="inspect"
            onClick={() => openTaskDetail(entry.taskId, entry.threadId, entry.title)}
          >
            {t('loopx.stewardBoard.inspectReview')}
          </button>
        ) : null}
        {err && (
          <p className="steward-board-row-err" role="alert">
            {err}
          </p>
        )}
      </div>
    );
  };

  const overviewNode = (
    <StewardOverview
      workerReview={workerReview}
      token={token}
      api={api}
      goals={goals}
      attention={attention}
      failure={failure}
      loading={loading}
      onChanged={onChanged}
      onRetry={onRefresh}
      threads={threads}
      onOpenThread={onOpenThread}
      defaultAgent={defaultAgent}
      pickDirectory={pickDirectory}
      onOpenAll={onOpenAll}
      onBrowseFiles={onBrowseFiles}
      focusedGoal={focusedGoal}
      ledger={ledger}
      bridgeSnap={bridgeSnap}
      stewardMonitorGoal={stewardMonitorGoal}
      activeGoalDetailId={activeGoalDetailId}
      readOnlySession={readOnlySession}
      onOpenGoalDetail={onOpenGoalDetail}
      onPeekSession={onPeekSession}
      onOpenLarkBridge={onOpenLarkBridge}
      onOpenStewardNotify={onOpenStewardNotify}
    />
  );

  const navItems: Array<{
    id: 'all' | StewardBoardLaneId;
    label: string;
    count?: number;
    visible: boolean;
  }> = [
    { id: 'all', label: t('loopx.stewardBoard.jumpAll'), visible: true },
    {
      id: 'needs_you',
      label: t('loopx.stewardBoard.jumpNeedsYou'),
      count: counts.needsYouCount,
      visible: counts.needsYouCount > 0,
    },
    {
      id: 'in_progress',
      label: t('loopx.stewardBoard.jumpInProgress'),
      count: counts.inProgressCount,
      visible: counts.inProgressCount > 0,
    },
    {
      id: 'pending_review',
      label: t('loopx.stewardBoard.jumpPendingReview'),
      count: pendingReviewBadgeCount,
      visible: counts.pendingReviewTotalCount > 0,
    },
    {
      id: 'ledger_monitors',
      label: t('loopx.stewardBoard.jumpLedger'),
      count: counts.ledgerCount > 0 ? counts.ledgerCount : undefined,
      visible: hasLaneContent('ledger_monitors'),
    },
  ];

  const isSheet = mode === 'sheet';
  const showNeedsYou =
    (effectiveFilter === 'all' || effectiveFilter === 'needs_you') && counts.needsYouCount > 0;
  const showInProgress =
    (effectiveFilter === 'all' || effectiveFilter === 'in_progress') && counts.inProgressCount > 0;
  const showPendingReview =
    (effectiveFilter === 'all' || effectiveFilter === 'pending_review') &&
    counts.pendingReviewTotalCount > 0;
  const showLedgerInline = effectiveFilter === 'all' && model.hasLedgerContent;
  const activeNeedsEscalationIds = new Set(
    model.needsYou
      .filter(
        (entry): entry is Extract<StewardNeedsYouEntry, { kind: 'inline_card' }> =>
          entry.kind === 'inline_card' && entry.card.kind === 'escalation_approval',
      )
      .map((entry) => (entry.card as Extract<typeof entry.card, { kind: 'escalation_approval' }>).proposalId),
  );
  const retainedEscalationReceipts = escalationReceipts.filter(
    (r) => r.decision === 'approve' && !activeNeedsEscalationIds.has(r.proposalId),
  );

  return (
    <div
      ref={containerRef}
      className={`steward-board ${isSheet ? 'is-sheet' : 'is-dock'}${coveredByDrawer ? ' is-covered' : ''}`}
      data-testid="steward-board"
      data-board-mode={mode}
      data-board-active-filter={effectiveFilter}
      role={isSheet ? 'dialog' : 'complementary'}
      aria-modal={isSheet ? true : undefined}
      aria-label={t('loopx.stewardBoard.title')}
      aria-hidden={coveredByDrawer || undefined}
    >
      <header className="steward-board-head">
        {isSheet ? (
          <button
            ref={closeBtnRef}
            type="button"
            className="steward-board-back"
            data-testid="steward-board-back"
            onClick={onClose}
          >
            <IconBack size={16} />
            <span>{t('loopx.stewardBoard.back')}</span>
          </button>
        ) : null}
        <h2 className="steward-board-title">{t('loopx.stewardBoard.title')}</h2>
        <div className="steward-board-head-actions">
          <button
            type="button"
            className="icon-btn steward-board-icon-btn"
            aria-label={t('overview.refresh')}
            aria-busy={loading}
            disabled={loading}
            onClick={onRefresh}
          >
            <IconRefresh size={15} />
          </button>
          {!isSheet && (
            <button
              ref={closeBtnRef}
              type="button"
              className="icon-btn steward-board-icon-btn"
              data-testid="steward-board-close"
              aria-label={t('common.close')}
              title={t('common.close')}
              onClick={onClose}
            >
              <IconClose size={15} />
            </button>
          )}
        </div>
      </header>

      <nav className="steward-board-nav" aria-label={t('loopx.stewardBoard.tabLanes')}>
        {navItems
          .filter((item) => item.visible)
          .map((item) => {
            const active = effectiveFilter === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={`steward-board-nav-btn${active ? ' is-active' : ''}`}
                data-board-jump={item.id}
                aria-pressed={active}
                onClick={() => selectFilter(item.id)}
              >
                <span>{item.label}</span>
                {typeof item.count === 'number' && item.count > 0 && (
                  <span className="steward-board-nav-count">{item.count}</span>
                )}
              </button>
            );
          })}
      </nav>

      <div className="steward-board-body" ref={bodyRef}>
        {retainedEscalationReceipts.length > 0 && effectiveFilter !== 'ledger_monitors' && (
          <div className="steward-board-retained-receipts">
            {retainedEscalationReceipts.map((receipt) => (
              <EscalationReceiptBar
                key={receipt.proposalId}
                receipt={receipt}
                onOpenThread={(threadId) => openThreadOrPeek(threadId)}
                onDismiss={(proposalId) =>
                  setEscalationReceipts((prev) => prev.filter((item) => item.proposalId !== proposalId))
                }
              />
            ))}
          </div>
        )}
        {effectiveFilter === 'ledger_monitors' ? (
          <div className="steward-board-ledger-pane" data-board-lane="ledger_monitors">
            {overviewNode}
          </div>
        ) : model.visibleLanes.length === 0 ? (
          retainedEscalationReceipts.length > 0 ? null : (
            <p className="steward-board-empty" role="status">
              {loading ? t('common.loading') : t('loopx.stewardBoard.empty')}
            </p>
          )
        ) : (
          <div className="steward-board-lanes">
            {showNeedsYou && (
              <section
                className="steward-board-lane is-needs-you"
                data-board-lane="needs_you"
                data-lane-count={counts.needsYouCount}
                aria-label={t('loopx.stewardBoard.laneNeedsYou')}
              >
                <header className="steward-board-lane-head">
                  <span className="steward-board-lane-dot is-attention" aria-hidden="true" />
                  <h3 className="steward-board-lane-title">
                    {t('loopx.stewardBoard.laneNeedsYou')}
                  </h3>
                  <span className="steward-board-lane-count" data-lane-header-count="needs_you">
                    {counts.needsYouCount}
                  </span>
                </header>
                <div className="steward-board-lane-list">
                  {model.needsYou.map(renderNeedsYouEntry)}
                </div>
              </section>
            )}

            {showInProgress && (
              <section
                className="steward-board-lane is-in-progress"
                data-board-lane="in_progress"
                data-lane-count={counts.inProgressCount}
                aria-label={t('loopx.stewardBoard.laneInProgress')}
              >
                <header className="steward-board-lane-head">
                  <span className="steward-board-lane-dot is-live" aria-hidden="true" />
                  <h3 className="steward-board-lane-title">
                    {t('loopx.stewardBoard.laneInProgress')}
                  </h3>
                  <span className="steward-board-lane-count" data-lane-header-count="in_progress">
                    {counts.inProgressCount}
                  </span>
                </header>
                <div className="steward-board-lane-list">
                  {visibleInProgress.map(renderInProgressRow)}
                </div>
                {hiddenInProgressCount > 0 ? (
                  <button
                    type="button"
                    className="steward-board-more"
                    data-inprogress-expand="true"
                    onClick={() => setInProgressExpanded(true)}
                  >
                    <span>{t('loopx.stewardBoard.expandAllInProgress', counts.inProgressCount)}</span>
                    <IconChevronRight size={13} />
                  </button>
                ) : inProgressExpanded && model.inProgress.length > DEFAULT_VISIBLE_IN_PROGRESS_ITEMS ? (
                  <button
                    type="button"
                    className="steward-board-more"
                    data-inprogress-collapse="true"
                    onClick={() => setInProgressExpanded(false)}
                  >
                    <span>{t('loopx.stewardBoard.collapseInProgress')}</span>
                  </button>
                ) : null}
              </section>
            )}

            {showPendingReview && (
              <section
                className="steward-board-lane is-pending-review"
                data-board-lane="pending_review"
                data-lane-count={pendingReviewBadgeCount}
                data-pending-review-recent={counts.pendingReviewRecentCount}
                data-pending-review-backlog={counts.pendingReviewBacklogCount}
                data-pending-review-total={counts.pendingReviewTotalCount}
                aria-label={t('loopx.stewardBoard.lanePendingReview')}
              >
                <header className="steward-board-lane-head">
                  <span className="steward-board-lane-dot is-review" aria-hidden="true" />
                  <h3 className="steward-board-lane-title">
                    {t('loopx.stewardBoard.lanePendingReview')}
                  </h3>
                  <span className="steward-board-lane-count" data-lane-header-count="pending_review">
                    {pendingReviewBadgeCount}
                  </span>
                </header>
                <p className="steward-board-section-note" data-reviewing-section-note="true">
                  {t('loopx.stewardReviewing.sectionNotice')}
                </p>

                {counts.pendingReviewRecentCount > 0 && (
                  <>
                    <div className="steward-board-lane-list" data-review-section="recent">
                      {visibleRecentReviews.map(renderPendingReviewRow)}
                    </div>
                    {hiddenRecentReviewCount > 0 ? (
                      <button
                        type="button"
                        className="steward-board-more"
                        data-reviewing-expand="true"
                        onClick={() => setRecentReviewExpanded(true)}
                      >
                        <span>{t('loopx.stewardReviewing.expandMore', hiddenRecentReviewCount)}</span>
                        <IconChevronRight size={13} />
                      </button>
                    ) : recentReviewExpanded &&
                      model.pendingReview.recent.length > DEFAULT_VISIBLE_RECENT_REVIEWING_ITEMS ? (
                      <button
                        type="button"
                        className="steward-board-more"
                        data-reviewing-collapse="true"
                        onClick={() => setRecentReviewExpanded(false)}
                      >
                        <span>{t('loopx.stewardReviewing.collapseMore')}</span>
                      </button>
                    ) : null}
                  </>
                )}

                {counts.pendingReviewBacklogCount > 0 && (
                  <div className="steward-board-backlog" data-review-section="stale_backlog">
                    <button
                      type="button"
                      className={`steward-board-disclosure-btn${backlogOpen ? ' is-open' : ''}`}
                      data-backlog-toggle="true"
                      aria-expanded={backlogOpen}
                      onClick={() => setBacklogOpen((open) => !open)}
                    >
                      <span className="steward-board-disclosure-chevron" aria-hidden="true">
                        <IconChevronRight size={13} />
                      </span>
                      <span>
                        {t('loopx.stewardBoard.backlogToggle', counts.pendingReviewBacklogCount)}
                      </span>
                    </button>

                    {backlogOpen && (
                      <div className="steward-board-backlog-body" data-testid="steward-backlog-body">
                        <div className="steward-board-batch-bar" data-testid="steward-backlog-batch-bar">
                          <button
                            type="button"
                            className="steward-board-batch-btn"
                            data-batch-review-action="dismiss"
                            disabled={batchBusy !== null}
                            onClick={() => void runBatchBacklogReview('dismiss')}
                          >
                            {batchBusy === 'dismiss'
                              ? t('common.loading')
                              : t('loopx.stewardBoard.batchDismiss')}
                          </button>
                          <button
                            type="button"
                            className="steward-board-batch-btn is-primary"
                            data-batch-review-action="accept"
                            disabled={batchBusy !== null}
                            onClick={() => void runBatchBacklogReview('accept')}
                          >
                            {batchBusy === 'accept'
                              ? t('common.loading')
                              : t('loopx.stewardBoard.batchAccept')}
                          </button>
                        </div>
                        {batchNotice && (
                          <p className="steward-board-batch-notice" role="status">
                            {batchNotice}
                          </p>
                        )}
                        {batchError && (
                          <p className="steward-board-batch-err" role="alert">
                            {batchError}
                          </p>
                        )}
                        <div className="steward-board-lane-list">
                          {visibleBacklogReviews.map(renderPendingReviewRow)}
                        </div>
                        {hiddenBacklogCount > 0 ? (
                          <button
                            type="button"
                            className="steward-board-more"
                            data-backlog-expand="true"
                            onClick={() => setBacklogListExpanded(true)}
                          >
                            <span>
                              {t('loopx.stewardBoard.expandAllInProgress', counts.pendingReviewBacklogCount)}
                            </span>
                            <IconChevronRight size={13} />
                          </button>
                        ) : null}
                      </div>
                    )}
                  </div>
                )}
              </section>
            )}

            {showLedgerInline && (
              <section
                className="steward-board-lane is-ledger"
                data-board-lane="ledger_monitors"
                data-lane-count={counts.ledgerCount}
                aria-label={t('loopx.stewardBoard.laneLedgerMonitors')}
              >
                <button
                  type="button"
                  className={`steward-board-disclosure-btn${ledgerInlineOpen ? ' is-open' : ''}`}
                  data-ledger-disclosure="true"
                  aria-expanded={ledgerInlineOpen}
                  onClick={() => setLedgerInlineOpen((open) => !open)}
                >
                  <span className="steward-board-disclosure-chevron" aria-hidden="true">
                    <IconChevronRight size={13} />
                  </span>
                  <span className="steward-board-lane-title">
                    {t('loopx.stewardBoard.laneLedgerMonitors')}
                  </span>
                  {counts.ledgerCount > 0 && (
                    <span className="steward-board-lane-count" data-lane-header-count="ledger_monitors">
                      {counts.ledgerCount}
                    </span>
                  )}
                </button>
                {ledgerInlineOpen && (
                  <div className="steward-board-ledger-inline">{overviewNode}</div>
                )}
              </section>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
