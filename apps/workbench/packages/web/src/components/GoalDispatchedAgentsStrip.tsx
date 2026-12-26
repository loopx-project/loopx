import { useEffect, useState } from 'react';
import type { Thread } from '../api';
import { t, formatDateTime } from '../i18n';
import { goalDisplayTitle } from '../loopx/goal-summary';
import { deriveGoalDispatchedAgents, type DispatchedAgentEntry, type DispatchedAgentState, type GoalDispatchedActivitySummary } from '../loopx/goal-dispatch-activity';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import type { ManagerDelegation } from '../loopx/manager';
import type { LoopxGoal } from '../loopx/status';
import type { TaskSessionOpenTarget } from '../loopx/tasks';
import { useGoalTaskActivity } from '../loopx/use-goal-task-activity';
import type { AgentMarkInfo } from '../thread-cache';
import type { StoredEvent } from '../timeline';
import { AgentMark, IconArrowRight, IconChevron } from './icons';

export interface GoalDispatchProps {
  token?: string;
  refreshNonce?: number;
  agents?: readonly AgentMarkInfo[] | null;
  delegations?: readonly ManagerDelegation[];
  threadEvents?: readonly StoredEvent[];
  hostSubagents?: readonly DispatchedAgentEntry[];
  onOpenThread?: (threadId: string) => void;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
  onOpenSteward?: () => void;
  onOpenConversation?: () => void;
  onOpenExternalRuns?: () => void;
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
}

interface StripProps extends GoalDispatchProps {
  goalId?: string;
  observedAt?: string | null;
  summary: GoalDispatchedActivitySummary;
  coreFailure?: string | null;
}

export function dispatchLabel(state: DispatchedAgentState) {
  switch (state) {
    case 'running': return t('status.running');
    case 'completed': case 'failed': return t(`mainConv.dock.status.${state}`);
    case 'rejected': case 'returned': return t(`loopx.delegation.${state}`);
    case 'paused': return t('turns.paused');
    case 'delivered': return t('loopx.dispatch.followUp');
    default: return t(`loopx.dispatch.${state}`);
  }
}

function destination(entry: DispatchedAgentEntry, props: GoalDispatchProps) {
  const { target } = entry;
  const { onOpenThread, onOpenSubagent } = props;
  switch (target.kind) {
    case 'thread': return onOpenThread && (() => onOpenThread(target.threadId));
    case 'host_subagent':
      if (target.conversationId) return onOpenSubagent && (() => onOpenSubagent(entry));
      return target.source === 'managed_session' ? undefined : onOpenThread && (() => onOpenThread(target.threadId));
    case 'steward': return props.onOpenSteward;
    case 'overview': return props.onOpenExternalRuns ?? props.onOpenConversation;
    case 'task': return props.onOpenTaskSession && target.sessionId ? () => props.onOpenTaskSession!({
      goalId: target.goalId,
      todoId: target.todoId,
      sessionId: target.sessionId!,
      title: '',
      agentId: null,
    }) : undefined;
    case 'none': return undefined;
  }
}

function openTask(entry: DispatchedAgentEntry, props: GoalDispatchProps) {
  if (entry.target.kind !== 'task' || !entry.target.sessionId || !props.onOpenTaskSession) return;
  props.onOpenTaskSession({
    goalId: entry.target.goalId,
    todoId: entry.target.todoId,
    sessionId: entry.target.sessionId,
    title: entry.taskTitle ?? entry.target.todoId,
    agentId: entry.agentId,
  });
}

export function DispatchedAgentList(props: StripProps & { dock?: boolean; entries?: readonly DispatchedAgentEntry[] }) {
  const { summary, agents, dock, coreFailure } = props;
  const issue = coreFailure ? t('loopx.dispatch.unavailable') : summary.corePartial ? t('loopx.dispatch.partial')
    : summary.workerObservationIssue ? t(`loopx.dispatch.${summary.workerObservationIssue}`) : null;
  const rows = props.entries ?? (dock ? summary.entries : summary.activeEntries);
  return <>
    {issue && <div className="wb-dispatch-issue" role="status">{issue}</div>}
    <div className={dock ? 'wb-sup-list' : undefined} role="list">
      {rows.map(entry => {
        const open = destination(entry, props);
        const host = entry.source === 'host_subagent';
        const task = entry.source === 'core_task';
        const icon = !host && !task && agents?.find(agent => agent.id === entry.agentId)?.icon;
        const note = entry.summary || (!task ? entry.hostSurface : null);
        const content = <>
          <span className={`sidebar-ws-dot ${entry.live ? 'is-running is-live' : entry.active ? 'is-waiting' : 'is-idle'}`} aria-hidden="true" />
          {icon && <AgentMark path={icon} size={13} />}
          {task ? <>
            <span className="wb-dispatch-task-title">{goalDisplayTitle(entry.taskTitle ?? '')}</span>
            <span className="wb-dispatch-task-agent">{entry.displayName}</span>
          </> : <span className="wb-dispatch-name">{entry.displayName}</span>}
          {!task && <span className="wb-dispatch-source" data-testid="wb-dispatch-source-badge">{t(host ? 'loopx.dispatch.host' : 'loopx.dispatch.core')}</span>}
          {note && <span className="wb-dispatch-note">{note}</span>}
          <span className={`wb-dispatch-state${entry.state === 'failed' ? ' is-error' : ''}${entry.stale ? ' is-stale' : ''}`}>{entry.stale ? t('loopx.dispatch.staleShort') : dispatchLabel(entry.state)}</span>
          {open && task && <IconArrowRight size={15} />}
        </>;
        const className = `wb-dispatch-row${task ? ' wb-dispatch-task-row' : ''}${open && !task ? ' is-clickable' : ''}${entry.state === 'completed' || entry.state === 'failed' ? ' is-settled' : ''}`;
        const attributes = {
          className,
          'data-dispatch-source': entry.source,
          'data-dispatch-state': entry.state,
          ...(entry.target.kind === 'task' ? { 'data-todo-id': entry.target.todoId } : {}),
          ...(dock ? { 'data-testid': 'wb-sup-dispatched-row' } : {}),
        };
        return <div key={entry.id} role="listitem">
          {open && task
            ? <button type="button" {...attributes} onClick={() => openTask(entry, props)} aria-label={t('loopx.dispatch.openTask', goalDisplayTitle(entry.taskTitle ?? entry.displayName))}>{content}</button>
            : <div {...attributes} onClick={open && !task ? open : undefined}>
                {content}
                {open && !task && <button type="button" className="icon-btn" aria-label={t('loopx.dispatch.open', entry.displayName)}
                  onClick={event => { event?.stopPropagation(); open(); }}><IconArrowRight size={15} /></button>}
              </div>}
        </div>;
      })}
    </div>
  </>;
}

const isWaitingTask = (entry: DispatchedAgentEntry) => entry.state === 'delivered' || entry.state === 'paused';

function taskCounts(entries: readonly DispatchedAgentEntry[]) {
  const failed = entries.filter(entry => entry.state === 'failed').length;
  const completed = entries.filter(entry => entry.state === 'completed').length;
  const running = entries.filter(entry => entry.state === 'running' || entry.state === 'dispatched').length;
  const waiting = entries.filter(isWaitingTask).length;
  return { failed, completed, running, waiting };
}

function firstFor(entries: readonly DispatchedAgentEntry[], state: 'running' | 'waiting' | 'failed' | 'completed') {
  if (state === 'running') return entries.find(entry => entry.state === 'running' || entry.state === 'dispatched');
  if (state === 'failed') return entries.find(entry => entry.state === 'failed');
  if (state === 'completed') return entries.find(entry => entry.state === 'completed');
  return entries.find(isWaitingTask);
}

export function GoalDispatchedAgentsStrip(props: StripProps) {
  const { summary } = props;
  const [expanded, setExpanded] = useState(false);
  const taskEntries = summary.entries.filter(entry => entry.source === 'core_task');
  const otherActive = summary.activeEntries.filter(entry => entry.source !== 'core_task');
  useEffect(() => setExpanded(false), [props.goalId]);

  if (!taskEntries.length) {
    if (!summary.activeEntries.length) return null;
    return <section className="gs-dispatched" data-testid="goal-dispatched-agents-strip">
      <h3>{t('loopx.dispatch.title')} <span>{summary.activeCount}</span></h3>
      <DispatchedAgentList {...props} />
    </section>;
  }

  const counts = taskCounts(taskEntries);
  const stale = taskEntries.some(entry => entry.stale);
  const observedTitle = props.observedAt
    ? t('loopx.dispatch.lastObserved', formatDateTime(props.observedAt))
    : undefined;
  const latest = firstFor(taskEntries, 'running') ?? firstFor(taskEntries, 'waiting');
  const recentDone = taskEntries
    .filter(entry => entry.state === 'completed')
    .sort((a, b) => (Date.parse(b.completedAt ?? b.updatedAt ?? '') || 0) - (Date.parse(a.completedAt ?? a.updatedAt ?? '') || 0))[0];
  const recentDoneAt = Date.parse(recentDone?.completedAt ?? recentDone?.updatedAt ?? '');
  const justDone = recentDone && Number.isFinite(recentDoneAt) && Date.now() - recentDoneAt <= 30 * 60_000 ? recentDone : null;
  const peekEntry = justDone ?? latest;
  const countButton = (kind: 'running' | 'waiting' | 'failed' | 'completed', count: number, label: string, className: string) => {
    if (!count) return null;
    const entry = firstFor(taskEntries, kind);
    const content = <><span className={`gs-task-count-dot ${className}`} aria-hidden="true" />{label}</>;
    return entry && props.onOpenTaskSession && entry.target.kind === 'task'
      ? <button type="button" className={`gs-task-count ${className}`} onClick={() => openTask(entry, props)}
          aria-label={t('loopx.dispatch.openTask', goalDisplayTitle(entry.taskTitle ?? entry.displayName))}>{content}</button>
      : <span className={`gs-task-count ${className}`}>{content}</span>;
  };

  return <section className="gs-dispatched gs-task-dispatched" data-testid="goal-dispatched-agents-strip">
    <div className="gs-task-line">
      <div className="gs-task-counts" aria-label={t('loopx.dispatch.taskProgress')}>
        {countButton('running', counts.running, t('loopx.dispatch.runningCount', counts.running), 'is-running')}
        {countButton('waiting', counts.waiting, t('loopx.dispatch.waitingCount', counts.waiting), 'is-waiting')}
        {countButton('failed', counts.failed, t('loopx.dispatch.failedCount', counts.failed), 'is-failed')}
        {countButton('completed', counts.completed, t('loopx.dispatch.completedCount', counts.completed), 'is-completed')}
      </div>
      {stale ? <span className="gs-task-stale" role="status" title={observedTitle}>{t('loopx.dispatch.staleShort')}</span> : null}
      {!expanded && peekEntry && <button type="button" className={`gs-task-peek${justDone ? ' is-return' : ''}`} onClick={() => openTask(peekEntry, props)}
        title={goalDisplayTitle(peekEntry.taskTitle ?? peekEntry.displayName)}>
        <span>{justDone ? t('loopx.dispatch.justFinished') : peekEntry.displayName}</span>
        <strong>{justDone?.summary || goalDisplayTitle(peekEntry.taskTitle ?? '')}</strong>
      </button>}
      <button type="button" className="gs-task-expand" aria-expanded={expanded}
        aria-label={t(expanded ? 'loopx.dispatch.hideTasks' : 'loopx.dispatch.showTasks')}
        onClick={() => setExpanded(value => !value)}><IconChevron size={14} open={expanded} /></button>
    </div>
    {expanded && <div className="gs-task-expanded">
      <DispatchedAgentList {...props} entries={taskEntries} />
      {otherActive.length ? <div className="gs-task-other"><DispatchedAgentList {...props} entries={otherActive} /></div> : null}
    </div>}
  </section>;
}

export function GoalDispatchOverview({ goalId, goal, detail, threads, token, refreshNonce = 0, ...props }: GoalDispatchProps & {
  goalId: string; goal?: LoopxGoal; detail?: LoopxGoalDetail | null; threads?: readonly Thread[];
}) {
  const activity = useGoalTaskActivity({
    token,
    goalId,
    refreshNonce,
    enabled: Boolean(props.onOpenTaskSession),
  });
  const summary = deriveGoalDispatchedAgents({ goalId, goal, detail, localThreads: threads, agents: props.agents,
    delegations: props.delegations, threadEvents: props.threadEvents, hostSubagents: props.hostSubagents,
    taskDispatches: activity.taskDispatches });
  return <GoalDispatchedAgentsStrip {...props} goalId={goalId} observedAt={activity.observedAt} token={token} refreshNonce={refreshNonce} summary={summary} />;
}
