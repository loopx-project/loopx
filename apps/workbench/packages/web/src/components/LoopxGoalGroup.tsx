import { useEffect, useRef, useState } from 'react';
import {
  activateGoalAutoContinue,
  coreAutoContinueUpgrade,
  fetchGoalBar,
  goalOf,
  LoopxError,
  type GoalAgentCapability,
  type GoalBarRead,
} from '../loopx/launch';
import { goalDisplayTitle, goalStatusInfo, goalTodoProgress, hasMeaningfulGoalProgress, selectGoalSummary } from '../loopx/goal-summary';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import type { Thread } from '../api';
import { t } from '../i18n';
import { sidebarGoalLink } from '../sidebar';
import { Dialog } from './Dialog';
import { GoalLifecycle } from './GoalLifecycle';
import { IconCrab, IconPanelRight } from './icons';

/**
 * The current Goal summary inside the overview panel: clean two-line title, compact semantic
 * status pill, deduplicated next-step hint, hairline todo progress meter, and lightweight
 * manage/open-sidebar controls. Full `<GoalDetails>` opens in the docked right sidebar instead
 * of crowding the 340px overview popover.
 */
export function LoopxGoalGroup({
  token,
  thread,
  goal: currentGoal,
  attention: currentAttention,
  onChanged,
  detailOpen = false,
  onOpenDetail,
  ownerView = false,
  goalCaps,
  onActivateUncertain,
}: {
  token: string | undefined;
  thread: Thread;
  goal?: LoopxGoal;
  attention?: LoopxAttention;
  onChanged: () => void;
  /** Whether the right-side Goal detail sidebar is currently open for this Goal. */
  detailOpen?: boolean;
  /** Opens (or toggles) the right-side Goal detail sidebar. */
  onOpenDetail?: () => void;
  /** True only for a permanent local-owner session. */
  ownerView?: boolean;
  /** Daemon-reported Goal agent capabilities. */
  goalCaps?: readonly GoalAgentCapability[];
  /** Optional hook to surface uncertain managed launch activation in the conversation banner. */
  onActivateUncertain?: (message: string) => void;
}) {
  const info = thread.loopxInfo;
  const { goalMissing, isolated, goalTitle } = sidebarGoalLink(thread);
  const goal = isolated ? undefined : currentGoal;
  const attention = isolated ? undefined : currentAttention;
  const binding = goalOf(thread);
  const bound = Boolean(binding) && !isolated;
  const [read, setRead] = useState<GoalBarRead | null>(null);
  const [revision, setRevision] = useState(0);
  const [activating, setActivating] = useState(false);
  const [confirmReviewed, setConfirmReviewed] = useState<string | null>(null);
  const [activateError, setActivateError] = useState<string | null>(null);
  const [activateNotice, setActivateNotice] = useState<string | null>(null);
  const activatingRef = useRef(false);
  const activeThreadRef = useRef<string | null>(thread.id);

  // The same conversation can lose its verified link while a confirmation is open.
  useEffect(() => {
    activeThreadRef.current = isolated ? null : thread.id;
    activatingRef.current = false;
    setActivating(false);
    setConfirmReviewed(null);
    setActivateError(null);
    setActivateNotice(null);
    return () => { activeThreadRef.current = null; };
  }, [thread.id, isolated]);
  // A scoped effect rejects late reads from a previous conversation or lifecycle refresh.
  useEffect(() => {
    setRead(null);
    if (!info?.goalId || !bound) return;
    let active = true;
    const load = () => {
      void fetchGoalBar(token, thread.id, revision > 0).then(
        (next) => { if (active) setRead(next); },
        () => { if (active) setRead({ binding: goalOf(thread)!, state: null, freshness: 'unavailable', observedAt: '' }); },
      );
    };
    load();
    const timer = setInterval(load, 20000);
    return () => { active = false; clearInterval(timer); };
  }, [thread.id, token, info?.goalId, bound, revision]);
  const wasRunning = useRef({ id: thread.id, running: thread.status === 'running' });
  useEffect(() => {
    if (wasRunning.current.id === thread.id && wasRunning.current.running && thread.status !== 'running' && bound) {
      setRevision((value) => value + 1);
    }
    wasRunning.current = { id: thread.id, running: thread.status === 'running' };
  }, [thread.id, thread.status, bound]);
  if (!info?.goalId) return null;

  const state = isolated ? null : read?.state ?? null;
  const title = isolated
    ? goalTitle ?? info.goalId
    : goal?.title ?? (state && state.title !== info.goalId ? state.title : info.goalTitle);
  const statusBadge = goalStatusInfo({
    missing: goalMissing,
    goal,
    state,
    attention,
    freshness: isolated ? 'unavailable' : read?.freshness ?? null,
  });
  const hint = selectGoalSummary(title, [goal?.latestOutcome, state?.summary, attention?.topTodo?.text, attention?.nextAction]);
  const progress = goalTodoProgress(state, attention);
  const changed = () => { setRevision((value) => value + 1); onChanged(); };
  const upgrade = isolated
    ? null
    : coreAutoContinueUpgrade(binding, thread.agent, goal?.activationState, goalCaps, ownerView);
  const activateBusy = thread.status === 'running' || activating;

  const runActivate = async (unrestrictedExecutor?: string) => {
    if (isolated || activatingRef.current) return;
    const targetThreadId = thread.id;
    activatingRef.current = true;
    setActivating(true);
    setActivateError(null);
    setActivateNotice(null);
    try {
      const done = await activateGoalAutoContinue(
        token,
        targetThreadId,
        unrestrictedExecutor ? { unrestrictedExecutor } : {},
      );
      if (activeThreadRef.current !== targetThreadId) return;
      setConfirmReviewed(null);
      if (done.delivery === 'uncertain') {
        const notice = t('loopx.goal.checkManagedLaunch');
        setActivateNotice(notice);
        onActivateUncertain?.(notice);
      }
      changed();
    } catch (cause) {
      if (activeThreadRef.current !== targetThreadId) return;
      const msg = cause instanceof LoopxError
        ? cause.message
        : unrestrictedExecutor
          ? t('loopx.goal.checkManagedLaunch')
          : cause instanceof Error ? cause.message : String(cause);
      setActivateError(msg);
    } finally {
      if (activeThreadRef.current === targetThreadId) {
        activatingRef.current = false;
        setActivating(false);
      }
    }
  };

  return (
    <section className="overview-group open loopx-group" aria-label={t('loopx.panel.title')}>
      <div className="loopx-card">
        <div className="loopx-card-meta">
          <span className="loopx-card-eyebrow">
            <span className="loopx-card-mark"><IconCrab size={13} /></span>
            <span className="loopx-card-kind">{t('loopx.goal.goal')}</span>
          </span>
          {statusBadge && (
            <span
              className={`loopx-status-pill is-${statusBadge.tone}${statusBadge.live ? ' is-live' : ''}`}
              title={statusBadge.label}
            >
              <span className="loopx-status-dot" aria-hidden="true" />
              <span className="loopx-status-text">{statusBadge.label}</span>
            </span>
          )}
        </div>
        <strong className={`loopx-group-name${goalMissing ? ' gone' : ''}`} title={title}>{title && goalDisplayTitle(title)}</strong>
        {!isolated && (
          <div className="loopx-group-body">
            {hint && <div className="loopx-card-hint" title={hint}>{hint}</div>}
            {hasMeaningfulGoalProgress(progress) && (
              <div
                className="loopx-card-progress"
                aria-label={t('loopx.overview.todoProgress', progress.done, progress.total)}
              >
                <span className="loopx-card-progress-label">{t('loopx.panel.todos')}</span>
                <span className="loopx-card-progress-track" aria-hidden="true">
                  <span
                    className={`loopx-card-progress-fill${progress.percent >= 100 && progress.total > 0 ? ' is-complete' : ''}`}
                    style={{ width: `${progress.percent}%` }}
                  />
                </span>
                <span className="loopx-card-progress-count">{progress.done}/{progress.total}</span>
              </div>
            )}
            {bound && !read && !goal && <p className="loopx-group-note" role="status">{t('loopx.goal.reading')}</p>}
            {read?.freshness === 'unavailable' && <p className="loopx-group-note" role="status">{t('loopx.goal.stateUnavailable')}</p>}
            {activateNotice && <p className="loopx-group-note" role="status">{activateNotice}</p>}
            {activateError && !confirmReviewed && <p className="loopx-group-note goal-failure" role="alert">{activateError}</p>}
            <div className="overview-goal-actions loopx-card-actions">
              {goal && (goal.activationState === 'active' || goal.activationState === 'stopped') && (
                <GoalLifecycle token={token} goal={goal} onChanged={changed} />
              )}
              {upgrade && (
                <button
                  type="button"
                  className="tool-btn loopx-activate-continue"
                  data-testid="goal-activate-auto-continue"
                  disabled={activateBusy}
                  onClick={() => {
                    if (upgrade.kind === 'reviewed') {
                      setActivateError(null);
                      setActivateNotice(null);
                      setConfirmReviewed(upgrade.executorId);
                    } else {
                      void runActivate();
                    }
                  }}
                >
                  <span>{activating ? t('loopx.goal.activatingAutoContinue') : t('loopx.goal.activateAutoContinue')}</span>
                </button>
              )}
              <button
                type="button"
                className={`overview-more loopx-group-open${detailOpen ? ' is-open' : ''}`}
                data-testid="goal-overview-expand"
                aria-expanded={detailOpen}
                onClick={() => onOpenDetail?.()}
              >
                <IconPanelRight size={13} />
                <span>{t(detailOpen ? 'loopx.panel.closeGoal' : 'loopx.panel.openGoal')}</span>
              </button>
            </div>
          </div>
        )}
      </div>
      {!isolated && confirmReviewed && (
        <Dialog
          title={t('loopx.goal.activateAutoContinue')}
          confirmLabel={activating ? t('loopx.goal.activatingAutoContinue') : t('loopx.goal.activateAutoContinue')}
          confirmDisabled={activateBusy}
          cancelDisabled={activating}
          onConfirm={() => void runActivate(confirmReviewed)}
          onCancel={() => { setConfirmReviewed(null); setActivateError(null); }}
        >
          <p className="dialog-message">{t('loopx.goal.activateReviewedWarning', binding?.managedAgentId ?? confirmReviewed)}</p>
          {activateError && <p className="goal-failure" role="alert">{activateError}</p>}
        </Dialog>
      )}
    </section>
  );
}
