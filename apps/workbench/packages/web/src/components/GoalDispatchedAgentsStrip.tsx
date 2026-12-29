import { useEffect, useState } from 'react';
import type { Thread } from '../api';
import { t, formatDateTime } from '../i18n';
import { goalDisplayTitle } from '../loopx/goal-summary';
import { deriveGoalDispatchedAgents, memberAssignments, type DispatchedAgentEntry, type DispatchedAgentState, type GoalDispatchedActivitySummary } from '../loopx/goal-dispatch-activity';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import type { ManagerDelegation } from '../loopx/manager';
import type { LoopxGoal } from '../loopx/status';
import type { GoalTasks, TaskSessionOpenTarget } from '../loopx/tasks';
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
  onOpenMemberTask?: (todoId: string) => void;
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
}

interface StripProps extends GoalDispatchProps {
  goalId?: string;
  observedAt?: string | null;
  assignments?: GoalTasks | null;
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
    agentId: entry.taskOwnerConflict ? null : entry.taskOwner ?? null,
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
            <span className="wb-dispatch-task-agent">{entry.taskOwnerConflict || !entry.todoState
              ? t('loopx.dispatch.unknown') : entry.taskOwner ? entry.displayName : t('loopx.tasks.unassigned')}</span>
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

// The source already puts live work first. Keep one current task per owner
// and reserve space for a recent return when another member has one.
function memberHighlights(entries: readonly DispatchedAgentEntry[], now: number) {
  const selected = new Map<string, DispatchedAgentEntry>();
  let recent: DispatchedAgentEntry | undefined;
  for (const entry of entries) {
    if (entry.taskOwnerConflict || !entry.taskOwner || !entry.taskTitle || entry.target.kind !== 'task' || !entry.target.sessionId) continue;
    if (entry.state === 'completed') {
      const at = Date.parse(entry.completedAt ?? '');
      if (at <= now && now - at <= 30 * 60_000 && !selected.has(entry.taskOwner)
        && (!recent || at > Date.parse(recent.completedAt!))) recent = entry;
    } else if ((entry.live || isWaitingTask(entry)) && !selected.has(entry.taskOwner)) {
      selected.set(entry.taskOwner, entry);
    }
  }
  const rows = Array.from(selected.values());
  return recent && !selected.has(recent.agentId) ? [...rows.slice(0, 2), recent] : rows.slice(0, 3);
}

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

  if (props.coreFailure) return <section className="gs-dispatched">
    <DispatchedAgentList {...props} entries={otherActive} />
  </section>;
  const { assignments, onOpenMemberTask } = props;
  const work = assignments && assignments.goalId === props.goalId && onOpenMemberTask
    ? memberAssignments(assignments, taskEntries) : [];
  const incomplete = !!assignments && work.length > 0 && assignments.agent.total > assignments.agent.tasks.length;
  const assignmentRows = (rows: typeof work) => onOpenMemberTask && rows.map(row =>
    <button key={row.id} type="button" className="gs-member-task" data-member-assignment={true}
      onClick={() => onOpenMemberTask(row.id)}>
      <strong>{row.owner}</strong>
      <span className="gs-member-work">{goalDisplayTitle(row.title)}
        {row.reason && <span>{row.reason}</span>}
      </span>
      <span className="gs-member-state">{t(`loopx.tasks.state.${row.state}`)}</span>
    </button>);
  if (!taskEntries.length) {
    if (!summary.activeEntries.length && !work.length) return null;
    return <section className="gs-dispatched" data-testid="goal-dispatched-agents-strip">
      {work.length > 0 && assignments && onOpenMemberTask && <>
        <div className="gs-task-line">
          <strong>{t('loopx.dispatch.assignments')}</strong>
          {work.length > 3 && <button type="button" className="gs-task-expand" aria-expanded={expanded}
            aria-label={t(expanded ? 'loopx.dispatch.hideTasks' : 'loopx.dispatch.showTasks')}
            onClick={() => setExpanded(value => !value)}><IconChevron size={14} open={expanded} /></button>}
        </div>
        {incomplete &&
          <div className="wb-dispatch-issue" role="status">{t('loopx.dispatch.partial')}</div>}
        {assignmentRows(expanded ? work : work.slice(0, 3))}
      </>}
      {summary.activeEntries.length > 0 && <>
        <h3>{t('loopx.dispatch.title')} <span>{summary.activeCount}</span></h3>
        <DispatchedAgentList {...props} />
      </>}
    </section>;
  }

  // Several sessions can refer to one Todo. Keep all of them in the
  // expanded list, but only count a fresh Todo once, preferring live work.
  const byTodo = new Map<string, DispatchedAgentEntry>();
  for (const row of taskEntries) {
    if (row.taskOwnerConflict || row.stale || row.target.kind !== 'task' || byTodo.has(row.target.todoId)) continue;
    byTodo.set(row.target.todoId, row);
  }
  const current = Array.from(byTodo.values());
  const counts = taskCounts(current);
  const stale = taskEntries.some(entry => entry.stale);
  const observedTitle = props.observedAt
    ? t('loopx.dispatch.lastObserved', formatDateTime(props.observedAt))
    : undefined;
  // The expanded list reports Core coverage itself.
  const partial = expanded ? incomplete && !summary.corePartial
    : incomplete || summary.corePartial || taskEntries.some(row => row.taskOwnerConflict || !row.todoState);
  const highlights = props.onOpenTaskSession ? memberHighlights(current, Date.now()) : [];
  const shown = new Set(highlights.map(row => row.taskOwner));
  const extra = expanded ? work : work.filter(row => !shown.has(row.owner)).slice(0, 3 - highlights.length);
  const countButton = (kind: 'running' | 'waiting' | 'failed' | 'completed', count: number, label: string, className: string) => {
    if (!count) return null;
    const entry = firstFor(current, kind);
    const content = <><span className={`gs-task-count-dot ${className}`} aria-hidden="true" />{label}</>;
    return entry && props.onOpenTaskSession && entry.target.kind === 'task'
      ? <button type="button" className={`gs-task-count ${className}`} onClick={() => openTask(entry, props)}
          aria-label={t('loopx.dispatch.openTask', goalDisplayTitle(entry.taskTitle ?? entry.displayName))}>{content}</button>
      : <span className={`gs-task-count ${className}`}>{content}</span>;
  };

  return <section className="gs-dispatched gs-task-dispatched" data-testid="goal-dispatched-agents-strip">
    <div className="gs-task-line">
      <div className="gs-task-counts">
        <strong>{t('loopx.dispatch.taskProgress')}</strong>
        {countButton('running', counts.running, t('loopx.dispatch.runningCount', counts.running), 'is-running')}
        {countButton('waiting', counts.waiting, t('loopx.dispatch.waitingCount', counts.waiting), 'is-waiting')}
        {countButton('failed', counts.failed, t('loopx.dispatch.failedCount', counts.failed), 'is-failed')}
        {countButton('completed', counts.completed, t('loopx.dispatch.completedCount', counts.completed), 'is-completed')}
      </div>
      {stale ? <span className="gs-task-stale" role="status" title={observedTitle}>{t('loopx.dispatch.staleShort')}</span> : null}
      <button type="button" className="gs-task-expand" aria-expanded={expanded}
        aria-label={t(expanded ? 'loopx.dispatch.hideTasks' : 'loopx.dispatch.showTasks')}
        onClick={() => setExpanded(value => !value)}><IconChevron size={14} open={expanded} /></button>
    </div>
    {partial && <div className="wb-dispatch-issue" role="status">{t('loopx.dispatch.partial')}</div>}
    {!expanded && highlights.map(entry => {
      const done = entry.state === 'completed';
      const label = done ? t('loopx.dispatch.justFinished')
        : entry.todoState === 'blocked' ? t('loopx.tasks.state.blocked')
          : entry.todoState === 'deferred' ? t('loopx.tasks.state.deferred') : dispatchLabel(entry.state);
      return <button key={entry.id} type="button" className="gs-member-task" data-member-task={true}
        onClick={() => openTask(entry, props)}>
        <strong>{entry.displayName}</strong>
        <span className="gs-member-work">{goalDisplayTitle(entry.taskTitle!)}
          {entry.summary && <span>{entry.summary}</span>}
        </span>
        <span className="gs-member-state">{label}
          {done && entry.completedAt && <time dateTime={entry.completedAt}>{formatDateTime(entry.completedAt)}</time>}
        </span>
      </button>;
    })}
    {expanded && <div className="gs-task-expanded">
      <DispatchedAgentList {...props} entries={taskEntries} />
      {otherActive.length ? <div className="gs-task-other"><DispatchedAgentList {...props} entries={otherActive} /></div> : null}
    </div>}
    {extra.length > 0 && <>
      <div className="gs-task-line"><strong>{t('loopx.dispatch.assignments')}</strong></div>
      {assignmentRows(extra)}
    </>}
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
  return <GoalDispatchedAgentsStrip {...props} goalId={goalId}
    assignments={activity.sessionsLoaded ? activity.tasks : null}
    coreFailure={activity.sessionsError || ('tasksError' in activity && activity.tasksError) ? t('loopx.dispatch.unavailable') : null}
    observedAt={activity.observedAt} token={token} refreshNonce={refreshNonce} summary={summary} />;
}
