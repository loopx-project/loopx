import { GoalInlineTurns, type TurnActions } from './GoalInlineTurns';
import type { AgentInfo, StewardTaskRecord } from '../api';
import { AgentMark } from './icons';
import { t } from '../i18n';
import { cleanReadableSummary, recordLoopTaskSeen, type ClassifiedLoopTask } from '../loopx/supervision';
import type { TimelineOverlayEntry } from '../loopx/timeline-stream';
import { EFFORT_LABELS } from '../permissions';
import { clockLabel } from '../timeline';
import type { EntityTarget } from './EntityMarkdown';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';

function isFreshTask(task: StewardTaskRecord): boolean {
  if (task.status !== 'running' && task.status !== 'queued_workspace') return false;
  if (task.resultSummary || task.errorMessage) return false;
  const createdMs = Date.parse(task.createdAt);
  if (!Number.isFinite(createdMs)) return false;
  return Date.now() - createdMs < 90_000;
}

function dispatchReason(item: ClassifiedLoopTask): { tone: 'error' | 'warn'; text: string } | null {
  const { task, stateKey } = item;
  if (stateKey === 'failed' || stateKey === 'cancelled') {
    const text = cleanReadableSummary(task.errorMessage) || cleanReadableSummary(task.resultSummary) || t(`mainConv.dock.status.${stateKey}`);
    return { tone: 'error', text };
  }
  if (stateKey === 'queued_workspace') {
    const pos = task.workspaceResolved?.queuePosition;
    const text = pos && pos > 0
      ? t('mainConv.timeline.queuedPosition', pos)
      : t('mainConv.timeline.queuedGeneric');
    return { tone: 'warn', text };
  }
  if (stateKey === 'waiting') {
    const text = cleanReadableSummary(task.errorMessage) || cleanReadableSummary(task.resultSummary) || t('mainConv.timeline.waitingApproval');
    return { tone: 'warn', text };
  }
  return null;
}

export function TimelineDispatchCard({
  item,
  agents,
  onOpenThread,
  onOpenTaskDetail,
  onOpenApprovals,
}: {
  item: ClassifiedLoopTask;
  agents: readonly AgentInfo[];
  onOpenThread: (threadId: string) => void;
  onOpenTaskDetail?: (taskId: string) => void;
  onOpenApprovals?: () => void;
}) {
  const { task, stateKey, tone } = item;
  const agent = agents.find((a) => a.id === task.agent);
  const agentLabel = agent?.label ?? task.agent;
  const permLabel = taskPermissionLabel(task);
  const workspace = taskWorkspaceName(task);
  const statusLabel = isFreshTask(task) && stateKey === 'running'
    ? t('mainConv.timeline.newTask')
    : t(`mainConv.dock.status.${stateKey}`);
  const timeStr = task.createdAt ? clockLabel(task.createdAt) : '';
  const reason = dispatchReason(item);
  const effortLabel = task.effort ? (EFFORT_LABELS[task.effort] ?? task.effort) : null;

  const handlePrimaryClick = () => {
    if (task.threadId) {
      recordLoopTaskSeen({
        taskId: task.id,
        threadId: task.threadId,
        settledAt: task.settledAt || task.updatedAt,
      });
      onOpenThread(task.threadId);
    } else if (onOpenTaskDetail) {
      onOpenTaskDetail(task.id);
    } else {
      onOpenApprovals?.();
    }
  };

  return (
    <div
      className={`row timeline-dispatch-row is-${tone}`}
      data-testid="timeline-dispatch-card"
      data-task-id={task.id}
      data-child-thread-id={task.threadId ?? undefined}
      data-task-state={stateKey}
    >
      <div className={`timeline-dispatch-card is-${tone}`}>
        <div className="timeline-dispatch-main">
          <button
            type="button"
            className="timeline-dispatch-hit"
            onClick={handlePrimaryClick}
          >
            <span className="timeline-dispatch-line">
              <span className="timeline-dispatch-branch" aria-hidden="true">↳</span>
              <span className={`loop-inline-dot is-${tone}`} aria-hidden="true" />
              <span className="timeline-dispatch-title">{task.title}</span>
              <span className="timeline-dispatch-sep" aria-hidden="true">·</span>
              <span className={`timeline-dispatch-status is-${tone}`}>{statusLabel}</span>
              {timeStr && (
                <>
                  <span className="timeline-dispatch-sep" aria-hidden="true">·</span>
                  <time className="timeline-dispatch-time" dateTime={task.createdAt}>{timeStr}</time>
                </>
              )}
              <span className="timeline-dispatch-arrow" aria-hidden="true">↗</span>
            </span>

            <span className="timeline-dispatch-meta">
              <span className="loop-inline-task-agent">
                {agent?.icon && (
                  <span className="loop-inline-task-agent-icon" aria-hidden="true">
                    <AgentMark path={agent.icon} size={11} />
                  </span>
                )}
                <span>{agentLabel}</span>
              </span>
              {task.model && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span className="timeline-dispatch-model">{task.model}</span>
                </>
              )}
              {effortLabel && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span>{effortLabel}</span>
                </>
              )}
              {permLabel && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span className="loop-inline-task-perm">{permLabel}</span>
                </>
              )}
              {workspace && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span className="loop-inline-task-ws">{workspace}</span>
                </>
              )}
            </span>
          </button>

          {onOpenTaskDetail && (
            <button
              type="button"
              className="timeline-dispatch-detail-btn"
              data-testid="timeline-dispatch-detail-btn"
              aria-label={t('mainConv.timeline.inspectTask')}
              title={t('mainConv.timeline.inspectTask')}
              onClick={() => onOpenTaskDetail(task.id)}
            >
              {t('mainConv.timeline.detailShort')}
            </button>
          )}
        </div>

        {reason && (
          <div
            className={`timeline-dispatch-reason is-${reason.tone}`}
            data-testid="timeline-dispatch-reason"
            role={reason.tone === 'error' ? 'alert' : 'status'}
          >
            {reason.text}
          </div>
        )}
      </div>
    </div>
  );
}

export function renderTimelineOverlayEntries(
  entries: readonly TimelineOverlayEntry[] | undefined,
  opts: {
    goalTurns?: TurnActions;
    agents: readonly AgentInfo[];
    onOpenChildThread: (threadId: string) => void;
    onOpenEntity?: (target: EntityTarget) => void;
    onOpenApprovals?: () => void;
  },
) {
  if (!entries || entries.length === 0) return null;
  return entries.map((entry) => {
    if (entry.kind === 'goal_turns') {
      return opts.goalTurns && <GoalInlineTurns key={entry.key} items={entry.items} actions={opts.goalTurns} />;
    }
    return (
      <TimelineDispatchCard
        key={entry.key}
        item={entry.item}
        agents={opts.agents}
        onOpenThread={opts.onOpenChildThread}
        onOpenTaskDetail={opts.onOpenEntity ? (id) => opts.onOpenEntity!({ kind: 'task', id }) : undefined}
        onOpenApprovals={opts.onOpenApprovals}
      />
    );
  });
}
