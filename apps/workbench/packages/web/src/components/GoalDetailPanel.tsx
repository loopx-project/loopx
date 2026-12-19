import type { GoalDispatchProps } from './GoalDispatchedAgentsStrip';
import type { GoalTurns } from './GoalInlineTurns';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { GoalSurfaceChangedEvent } from '../a2ui/goal-surface';
import type { Api, Thread } from '../api';
import { t } from '../i18n';
import { goalConversations, type GoalSection } from '../loopx/goal-navigation';
import { goalDisplayTitle, goalStatusInfo, goalTodoProgress, hasMeaningfulGoalProgress, isPlaceholderGoalText } from '../loopx/goal-summary';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import { DockPanel } from './DockPanel';
import { GoalAcceptCloseButton, reviewGoalThreadIds } from './GoalAcceptClose';
import type { GoalConversationActions } from './GoalConversationsList';
import { GoalDetails } from './GoalDetails';
import { GoalLifecycle } from './GoalLifecycle';
import { IconBack, IconClose, IconCrab } from './icons';

export const GOAL_PANEL_WIDTH_KEY = 'calli.goalPanel.width';
export const GOAL_PANEL_DEFAULT_WIDTH = 448;

export interface GoalDetailPanelProps extends GoalConversationActions, GoalDispatchProps {
  token: string | undefined;
  cadenceThreadId?: string | null;
  onRenameGoal?: (goalId: string, title: string) => void;
  onOpenCadenceThread?: (thread: Thread) => void;
  surfaceApi?: Api;
  goalTurns?: GoalTurns;
  surfaceEvent?: GoalSurfaceChangedEvent;
  hostId?: string | null;
  goalId: string;
  machineAvailable?: boolean;
  title: string;
  goal?: LoopxGoal;
  attention?: LoopxAttention;
  missing?: boolean;
  threads: Thread[];
  refreshKey?: number;
  section?: GoalSection | null;
  reportId?: string | null;
  /** Desktop: docked right sidebar via DockPanel; compact/mobile: full-height slide-over drawer. */
  docked: boolean;
  hidden?: boolean;
  onClose: () => void;
  onBack?: () => void;
  onBrowseFiles: (threadId: string) => void;
  onOpenManagedSession?: () => void;
  readOnlySession?: boolean;
  onMarkThreadsDone?: (threadIds: readonly string[]) => Promise<void>;
  onChanged: () => void;
}

/**
 * Full Goal detail reader in the docked right sidebar (desktop) or full-height slide-over drawer (mobile).
 * Replaces inline expansion inside the 340px overview popover so long objectives, task lists,
 * acceptance checks, and reports remain comfortable to read without crowding or overlap.
 */
export function GoalDetailPanel({
  delegations, threadEvents, hostSubagents, onOpenThread, onOpenSubagent, onOpenSteward, onOpenTaskSession,
  token,
  cadenceThreadId,
  onOpenCadenceThread,
  onRenameGoal,
  surfaceApi,
  goalTurns,
  surfaceEvent,
  hostId = null,
  goalId,
  machineAvailable = true,
  title,
  goal,
  attention,
  missing = false,
  threads,
  agents,
  onNewConversation,
  onSelectConversation,
  refreshKey = 0,
  section = null,
  reportId = null,
  docked,
  hidden = false,
  onClose,
  onBack,
  onBrowseFiles,
  onOpenConversation,
  onOpenManagedSession,
  readOnlySession = false,
  onMarkThreadsDone,
  onChanged,
}: GoalDetailPanelProps) {
  const [goalTools, setGoalTools] = useState<HTMLDivElement | null>(null);
  const [localRevision, setLocalRevision] = useState(0);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const drawerRef = useRef<HTMLElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  // Restore keyboard focus to the trigger when the sidebar closes.
  useEffect(() => {
    const previous = typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null;
    if (!docked && !hidden) headingRef.current?.focus({ preventScroll: true });
    return () => {
      if (previous && previous.isConnected && typeof previous.focus === 'function') {
        previous.focus({ preventScroll: true });
      }
    };
  }, [docked, hidden]);

  // Mobile/compact modal drawer keyboard handling: Escape dismissal + focus trap.
  useEffect(() => {
    if (docked || hidden || typeof document === 'undefined') return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing || event.defaultPrevented) return;
      if (event.key === 'Escape') {
        if (document.querySelector('.dialog-scrim, .lightbox, .pop-panel:not(.overview-dock)')) return;
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key === 'Tab' && !document.querySelector('.dialog-scrim, .lightbox, .pop-panel:not(.overview-dock)')) {
        const items = [
          ...(drawerRef.current?.querySelectorAll<HTMLElement>(
            'button:not(:disabled), a[href], input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])',
          ) ?? []),
        ].filter((el) => el.getClientRects().length > 0);
        const first = items[0];
        const last = items.at(-1);
        if (first && last && (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [docked, hidden]);

  const statusBadge = goalStatusInfo({ missing, goal, attention });
  const progress = goalTodoProgress(null, attention);
  const reviewThreadIds = reviewGoalThreadIds(goalConversations(goalId, threads));
  const handleChanged = () => {
    setLocalRevision((value) => value + 1);
    onChanged();
  };

  const content = (
    <div className="goal-sidebar">
      <header className="goal-sidebar-head">
        <div className="goal-sidebar-bar">
          <div className="goal-sidebar-meta">
            {onBack && (
              <button
                type="button"
                className="icon-btn goal-sidebar-back"
                aria-label={t('common.back')}
                title={t('common.back')}
                onClick={onBack}
              >
                <IconBack size={16} />
              </button>
            )}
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
          <div className="goal-sidebar-controls">
            <div className="goal-reader-tools" ref={setGoalTools} />
            {onOpenConversation && <button type="button" className="ghost goals-action-btn"
              onClick={onOpenConversation}>{t('loopx.goalsPage.openMainChat')}</button>}
            {onOpenManagedSession && goal?.registeredAgents?.length ? (
              <button
                type="button"
                className="ghost goal-sidebar-managed"
                data-testid="goal-sidebar-open-managed"
                onClick={onOpenManagedSession}
              >
                {t('loopx.original.openManaged')}
              </button>
            ) : null}
            {!readOnlySession && goal && goal.activationState === 'active' && !missing && (
              <GoalAcceptCloseButton
                token={token}
                goal={goal}
                reviewThreadIds={reviewThreadIds}
                onMarkThreadsDone={onMarkThreadsDone}
                onChanged={handleChanged}
              />
            )}
            {!readOnlySession && goal && (goal.activationState === 'active' || goal.activationState === 'stopped') && (
              <GoalLifecycle
                token={token}
                goal={goal}
                reviewThreadIds={reviewThreadIds}
                onMarkThreadsDone={onMarkThreadsDone}
                onChanged={handleChanged}
                placement="below"
              />
            )}
            <button
              type="button"
              className="icon-btn goal-sidebar-close"
              data-testid="goal-sidebar-close"
              aria-label={t('common.close')}
              title={t('common.close')}
              onClick={onClose}
            >
              <IconClose size={16} />
            </button>
          </div>
        </div>
        <h1 ref={headingRef} tabIndex={-1} className={`goal-sidebar-title${missing ? ' gone' : ''}`} title={goalDisplayTitle(title)}>
          {goalDisplayTitle(title)}
        </h1>
      </header>
      <div className="goal-sidebar-body">
        {(() => {
          const objective = goal?.objective && !isPlaceholderGoalText(goal.objective) ? goal.objective : null;
          return (
            <>
              {!missing && (objective || hasMeaningfulGoalProgress(progress)) && (
                <div className="goal-sidebar-summary">
                  {objective && <p className="goal-sidebar-objective">{goalDisplayTitle(objective)}</p>}
                  {hasMeaningfulGoalProgress(progress) && (
                    <div
                      className="loopx-card-progress goal-sidebar-progress"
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
                </div>
              )}
              <GoalDetails
                delegations={delegations} threadEvents={threadEvents} hostSubagents={hostSubagents}
                onOpenThread={onOpenThread} onOpenSubagent={onOpenSubagent} onOpenSteward={onOpenSteward} onOpenTaskSession={onOpenTaskSession}
                key={goalId}
                token={token}
                cadenceThreadId={cadenceThreadId}
                onOpenCadenceThread={onOpenCadenceThread}
                headerSlot={goalTools}
                onRenameGoal={missing ? undefined : onRenameGoal}
                surfaceApi={surfaceApi}
                surfaceEvent={surfaceEvent}
                hostId={hostId}
                goalId={goalId}
                machineAvailable={machineAvailable}
                goal={goal}
                attention={attention}
                threads={threads}
                agents={agents}
                onNewConversation={onNewConversation}
                onSelectConversation={onSelectConversation}
                refreshKey={refreshKey + localRevision}
                onBrowseFiles={onBrowseFiles}
                onOpenConversation={onOpenConversation}
                goalTurns={goalTurns}
                section={section ?? (!missing && !reportId ? 'overview' : null)}
                reportId={reportId}
                readOnlySession={readOnlySession}
                onMarkThreadsDone={onMarkThreadsDone}
                onChanged={handleChanged}
                compactOverview={{
                  hideStatus: Boolean(statusBadge),
                  hideObjective: Boolean(!missing && objective),
                  hideTodoProgress: Boolean(!missing && progress),
                }}
              />
            </>
          );
        })()}
      </div>
    </div>
  );

  if (docked) {
    return (
      <DockPanel
        label={title}
        onDismiss={onBack ?? onClose}
        hidden={hidden}
        widthKey={GOAL_PANEL_WIDTH_KEY}
        defaultWidth={GOAL_PANEL_DEFAULT_WIDTH}
        className="goal-dock-panel"
        dataTestId="goal-detail-sidebar"
      >
        {content}
      </DockPanel>
    );
  }

  if (hidden) return null;

  const drawer = (
    <div
      className="goal-sidebar-scrim"
      data-testid="goal-detail-scrim"
      onClick={onClose}
    >
      <aside
        ref={drawerRef}
        className="goal-sidebar-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        data-testid="goal-detail-sidebar"
        onClick={(event) => event.stopPropagation()}
      >
        {content}
      </aside>
    </div>
  );

  return typeof document !== 'undefined' && document.body ? createPortal(drawer, document.body) : drawer;
}
