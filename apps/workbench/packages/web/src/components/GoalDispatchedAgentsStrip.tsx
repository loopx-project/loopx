import type { Thread } from '../api';
import { t } from '../i18n';
import { deriveGoalDispatchedAgents, type DispatchedAgentEntry, type DispatchedAgentState, type GoalDispatchedActivitySummary } from '../loopx/goal-dispatch-activity';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import type { ManagerDelegation } from '../loopx/manager';
import type { LoopxGoal } from '../loopx/status';
import type { AgentMarkInfo } from '../thread-cache';
import type { StoredEvent } from '../timeline';
import { AgentMark, IconArrowRight } from './icons';

export interface GoalDispatchProps {
  agents?: readonly AgentMarkInfo[] | null;
  delegations?: readonly ManagerDelegation[];
  threadEvents?: readonly StoredEvent[];
  hostSubagents?: readonly DispatchedAgentEntry[];
  onOpenThread?: (threadId: string) => void;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
  onOpenSteward?: () => void;
  onOpenConversation?: () => void;
  onOpenExternalRuns?: () => void;
}

interface StripProps extends GoalDispatchProps {
  summary: GoalDispatchedActivitySummary;
  coreFailure?: string | null;
}

export function dispatchLabel(state: DispatchedAgentState) {
  switch (state) {
    case 'running': return t('status.running');
    case 'completed': case 'failed': return t(`mainConv.dock.status.${state}`);
    case 'rejected': case 'returned': return t(`loopx.delegation.${state}`);
    case 'paused': return t('turns.paused');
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
      return onOpenThread && (() => onOpenThread(target.threadId));
    case 'steward': return props.onOpenSteward;
    case 'overview': return props.onOpenExternalRuns ?? props.onOpenConversation;
    case 'none': return undefined;
  }
}

export function DispatchedAgentList(props: StripProps & { dock?: boolean }) {
  const { summary, agents, dock, coreFailure } = props;
  const issue = coreFailure ? t('loopx.dispatch.unavailable') : summary.corePartial ? t('loopx.dispatch.partial')
    : summary.workerObservationIssue ? t(`loopx.dispatch.${summary.workerObservationIssue}`) : null;
  return <>
    {issue && <div className="wb-dispatch-issue" role="status">{issue}</div>}
    <div className={dock ? 'wb-sup-list' : undefined} role="list">
      {(dock ? summary.entries : summary.activeEntries).map(entry => {
        const open = destination(entry, props);
        const host = entry.source === 'host_subagent';
        const icon = !host && agents?.find(agent => agent.id === entry.agentId)?.icon;
        const note = entry.summary || entry.hostSurface;
        return <div key={entry.id} className={`wb-dispatch-row${open ? ' is-clickable' : ''}`} role="listitem"
          data-testid={dock ? 'wb-sup-dispatched-row' : undefined} data-dispatch-source={entry.source} data-dispatch-state={entry.state}
          onClick={open}>
          <span className={`sidebar-ws-dot ${entry.live ? 'is-running is-live' : entry.active ? 'is-waiting' : 'is-idle'}`} aria-hidden="true" />
          {icon && <AgentMark path={icon} size={13} />}
          <span className="wb-dispatch-name">{entry.displayName}</span>
          <span className="wb-dispatch-source" data-testid="wb-dispatch-source-badge">{t(host ? 'loopx.dispatch.host' : 'loopx.dispatch.core')}</span>
          {note && <span className="wb-dispatch-note">{note}</span>}
          <span className="wb-dispatch-state">{dispatchLabel(entry.state)}</span>
          {open && <button type="button" className="icon-btn" aria-label={t('loopx.dispatch.open', entry.displayName)}
            onClick={(e) => { e?.stopPropagation(); open(); }}><IconArrowRight size={15} /></button>}
        </div>;
      })}
    </div>
  </>;
}

export function GoalDispatchedAgentsStrip(props: StripProps) {
  if (!props.summary.activeEntries.length) return null;
  return <section className="gs-dispatched" data-testid="goal-dispatched-agents-strip">
    <h3>{t('loopx.dispatch.title')} <span>{props.summary.activeCount}</span></h3>
    <DispatchedAgentList {...props} />
  </section>;
}

export function GoalDispatchOverview({ goalId, goal, detail, threads, ...props }: GoalDispatchProps & {
  goalId: string; goal?: LoopxGoal; detail?: LoopxGoalDetail | null; threads?: readonly Thread[];
}) {
  const summary = deriveGoalDispatchedAgents({ goalId, goal, detail, localThreads: threads, agents: props.agents,
    delegations: props.delegations, threadEvents: props.threadEvents, hostSubagents: props.hostSubagents });
  return <GoalDispatchedAgentsStrip {...props} summary={summary} />;
}
