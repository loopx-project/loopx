import { useEffect, useRef, useState } from 'react';
import { fetchGoalBar, goalOf, type GoalBarRead } from '../loopx/launch';
import { goalDisplayTitle, goalStatusInfo, goalTodoProgress, hasMeaningfulGoalProgress, selectGoalSummary } from '../loopx/goal-summary';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import type { Thread } from '../api';
import { t } from '../i18n';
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
  goal,
  attention,
  onChanged,
  detailOpen = false,
  onOpenDetail,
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
}) {
  const info = thread.loopxInfo;
  const bound = Boolean(goalOf(thread));
  const [read, setRead] = useState<GoalBarRead | null>(null);
  const [revision, setRevision] = useState(0);
  // A scoped effect rejects late reads from a previous conversation or lifecycle refresh.
  useEffect(() => {
    setRead(null);
    if (!info || info.missing || !bound) return;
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
  }, [thread.id, token, info?.goalId, info?.missing, bound, revision]);
  const wasRunning = useRef({ id: thread.id, running: thread.status === 'running' });
  useEffect(() => {
    if (wasRunning.current.id === thread.id && wasRunning.current.running && thread.status !== 'running' && bound && !info?.missing) {
      setRevision((value) => value + 1);
    }
    wasRunning.current = { id: thread.id, running: thread.status === 'running' };
  }, [thread.id, thread.status, bound, info?.missing]);
  if (!info?.goalId) return null;

  const state = read?.state ?? null;
  const title = goal?.title ?? (state && state.title !== info.goalId ? state.title : info.goalTitle);
  const statusBadge = goalStatusInfo({
    missing: info.missing,
    goal,
    state,
    attention,
    freshness: read?.freshness ?? null,
  });
  const hint = selectGoalSummary(title, [goal?.latestOutcome, state?.summary, attention?.topTodo?.text, attention?.nextAction]);
  const progress = goalTodoProgress(state, attention);
  const changed = () => { setRevision((value) => value + 1); onChanged(); };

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
        <strong className={`loopx-group-name${info.missing ? ' gone' : ''}`} title={title}>{title && goalDisplayTitle(title)}</strong>
        {!info.missing && (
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
            <div className="overview-goal-actions loopx-card-actions">
              {goal && (goal.activationState === 'active' || goal.activationState === 'stopped') && (
                <GoalLifecycle token={token} goal={goal} onChanged={changed} />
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
    </section>
  );
}
