import { useState } from 'react';
import type { AgentInfo, StewardSupervisionEventRecord, StewardTaskRecord } from '../api';
import { t } from '../i18n';
import type { EntityLinkIndex } from '../markdown-links';
import { cleanReadableSummary, type ClassifiedLoopTask } from '../loopx/supervision';
import type { TimelineOverlayEntry } from '../loopx/timeline-stream';
import { EFFORT_LABELS } from '../permissions';
import { clockLabel } from '../timeline';
import { EntityMarkdown, type EntityTarget } from './EntityMarkdown';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import { AgentMark, IconCheck, IconChevron } from './icons';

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
  const { task, stateKey, tone, activeGrant } = item;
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
              {activeGrant && (
                <span className="loop-inline-task-sup-chip" data-testid="loop-inline-task-supervised">
                  <IconCheck size={10} />
                  <span>{t('mainConv.sup.activeShort')}</span>
                </span>
              )}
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

export function TimelinePatrolCard({
  event,
  entityIndex,
  onOpenEntity,
  onOpenThread,
}: {
  event: StewardSupervisionEventRecord;
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const text = cleanReadableSummary(event.detail) || event.detail.trim();
  if (!text) return null;
  const timeStr = event.createdAt ? clockLabel(event.createdAt) : '';

  return (
    <div className="row timeline-patrol-row" data-testid="timeline-patrol-card" data-patrol-id={event.id}>
      <aside className="wb-patrol-card is-inline" data-testid="wb-patrol-card" aria-label={t('mainConv.patrol.tag')}>
        <div className="wb-patrol-head">
          <span className="wb-patrol-tag">{t('mainConv.patrol.tag')}</span>
          {timeStr && <time className="wb-patrol-time" dateTime={event.createdAt}>{timeStr}</time>}
        </div>
        <div className={`wb-patrol-body${expanded ? ' is-expanded' : ''}`}>
          <EntityMarkdown
            text={text}
            entityIndex={entityIndex}
            onOpenEntity={onOpenEntity}
            onOpenThread={onOpenThread}
            className="markdown wb-patrol-md"
          />
        </div>
        <button
          type="button"
          className="wb-patrol-toggle"
          data-testid="wb-patrol-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? t('mainConv.patrol.collapse') : t('mainConv.patrol.expand')}
        </button>
      </aside>
    </div>
  );
}

export function TimelinePatrolRoutineRow({
  events,
  entityIndex,
  onOpenEntity,
  onOpenThread,
}: {
  events: readonly StewardSupervisionEventRecord[];
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  if (events.length === 0) return null;
  const lastAt = events[events.length - 1]?.createdAt ?? '';
  const timeStr = lastAt ? clockLabel(lastAt) : '';

  return (
    <div className="row timeline-patrol-routine-row" data-testid="timeline-patrol-routine">
      <div className="wb-patrol-routine">
        <button
          type="button"
          className="wb-patrol-routine-toggle"
          data-testid="wb-patrol-routine-toggle"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          <span className="wb-patrol-routine-quote" aria-hidden="true">&gt;</span>
          <span className="wb-patrol-routine-label">
            {events.length > 1
              ? t('mainConv.patrol.backgroundHandledCount', events.length)
              : t('mainConv.patrol.backgroundHandled')}
          </span>
          {timeStr && <time className="wb-patrol-routine-time" dateTime={lastAt}>{timeStr}</time>}
          <span className={`wb-patrol-routine-chev${open ? ' open' : ''}`} aria-hidden="true">
            <IconChevron size={12} open />
          </span>
        </button>
        {open && (
          <ul className="wb-patrol-routine-list" data-testid="wb-patrol-routine-list">
            {events.map((ev) => {
              const line = cleanReadableSummary(ev.detail) || ev.detail.trim();
              const evTime = ev.createdAt ? clockLabel(ev.createdAt) : '';
              return (
                <li key={ev.id} className="wb-patrol-routine-item">
                  {evTime && <time className="wb-patrol-routine-item-time" dateTime={ev.createdAt}>{evTime}</time>}
                  <EntityMarkdown
                    text={line}
                    entityIndex={entityIndex}
                    onOpenEntity={onOpenEntity}
                    onOpenThread={onOpenThread}
                    className="markdown wb-patrol-routine-md"
                  />
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}

export function renderTimelineOverlayEntries(
  entries: readonly TimelineOverlayEntry[] | undefined,
  opts: {
    agents: readonly AgentInfo[];
    entityIndex?: EntityLinkIndex | null;
    onOpenChildThread: (threadId: string) => void;
    onOpenEntity?: (target: EntityTarget) => void;
    onOpenApprovals?: () => void;
  },
) {
  if (!entries || entries.length === 0) return null;
  return entries.map((entry) => {
    if (entry.kind === 'dispatch') {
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
    }
    if (entry.kind === 'patrol_substantive') {
      return (
        <TimelinePatrolCard
          key={entry.key}
          event={entry.event}
          entityIndex={opts.entityIndex}
          onOpenEntity={opts.onOpenEntity}
          onOpenThread={opts.onOpenChildThread}
        />
      );
    }
    return (
      <TimelinePatrolRoutineRow
        key={entry.key}
        events={entry.events}
        entityIndex={opts.entityIndex}
        onOpenEntity={opts.onOpenEntity}
        onOpenThread={opts.onOpenChildThread}
      />
    );
  });
}
