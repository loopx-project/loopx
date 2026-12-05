import { useEffect, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  originalConversations,
  originalHistory,
  originalOarStatus,
  type OriginalConversation,
  type OriginalOarStatus,
} from '../loopx/original-conversations';
import type { ManagerMessage } from '../loopx/manager';

import { OriginalConversationComposer } from './OriginalConversationComposer';
import { OriginalConversationTask } from './OriginalConversationTask';
import type { GoalBinding } from '../loopx/launch';

type View = { kind: 'loading' | 'error' } | { kind: 'list'; rows: OriginalConversation[] } | { kind: 'history'; messages: ManagerMessage[] };

function formatOarStatus(status: OriginalOarStatus): string {
  const parts = [status.kind === 'running' && status.phase ? `OAR · ${status.phase}` : `OAR · ${status.kind}`];
  if (status.kind === 'idle' && status.lastOutcome) parts.push(status.lastOutcome);
  if (status.contextPercent !== undefined) parts.push(`${Math.round(status.contextPercent)}% ctx`);
  if (status.persistenceDegraded) parts.push('persistence degraded');
  return parts.join(' · ');
}

function AgentConversations({ goalId, agentId, token, binding }: { binding?: GoalBinding | null; goalId: string; agentId: string; token?: string }) {
  const [selected, select] = useState<OriginalConversation | null>(null);
  const [view, setView] = useState<View>({ kind: 'loading' });
  const [oarStatus, setOarStatus] = useState<OriginalOarStatus | null>(null);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setView({ kind: 'loading' });
    setOarStatus(null);
    const read = selected ? originalHistory(selected, token, controller.signal).then((messages): View => ({ kind: 'history', messages }))
      : originalConversations(goalId, agentId, token, controller.signal).then((rows): View => ({ kind: 'list', rows }));
    void read.then(next => { if (!controller.signal.aborted) setView(next); }, () => { if (!controller.signal.aborted) setView({ kind: 'error' }); });
    if (selected) {
      void originalOarStatus(selected, token, controller.signal)
        .then(status => { if (!controller.signal.aborted) setOarStatus(status); }, () => { if (!controller.signal.aborted) setOarStatus(null); });
    }
    return () => controller.abort();
  }, [goalId, agentId, selected, token, attempt]);

  function choose(row: OriginalConversation | null) {
    setView({ kind: 'loading' });
    select(row);
  }

  return <div className="goal-files-reader">
    {selected && <div className="original-selection">
      <button type="button" className="ghost" onClick={() => choose(null)}>{t('common.back')}</button>
      <small>{selected.sessionId}</small>
      {oarStatus && <small className="original-oar-status" role="status">{formatOarStatus(oarStatus)}</small>}
    </div>}
    {view.kind === 'loading' && <p role="status" className="goal-empty">{t('common.loading')}</p>}
    {view.kind === 'error' && <p role="alert" className="goal-failure">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button></p>}
    {view.kind === 'list' && (view.rows.length ? <ul className="goal-files-list">{view.rows.map(row =>
      <li key={row.sessionId}><button type="button" className="goal-files-row" onClick={() => choose(row)}>
        <strong>{row.updatedAt && Number.isFinite(Date.parse(row.updatedAt)) ? formatDateTime(row.updatedAt) : row.agentId}</strong>
        <small>{row.sessionId}</small>
      </button></li>)}</ul> : <p className="goal-empty">{t('loopx.original.empty')}</p>)}
    {view.kind === 'history' && (view.messages.length ? <ol className="original-messages">{view.messages.map(message =>
      <li key={message.id}><strong>{message.role === 'user' ? t('markdown.you') : agentId}</strong><p>{message.text}</p></li>)}</ol>
      : <p className="goal-empty">{t('loopx.original.noMessages')}</p>)}
    {view.kind === 'history' && selected && binding?.permission === 'workspace_auto'
      && binding.goalId === selected.goalId && binding.managedAgentId === selected.agentId
      && binding.goalInstanceId === selected.instance && <>
        <OriginalConversationComposer key={selected.sessionId}
        token={token} target={selected} onHistory={messages => setView({ kind: 'history', messages })} />
        <OriginalConversationTask target={selected} token={token} />
      </>}
  </div>;
}

export function OriginalConversations({ goalId, agents, token, binding }: { binding?: GoalBinding | null; goalId: string; agents?: string[]; token?: string }) {
  const [chosen, choose] = useState<string | null>(null);
  if (!agents) return <p role="alert" className="goal-failure">{t('loopx.goal.stateUnavailable')}</p>;
  if (!agents.length) return <p className="goal-empty">{t('loopx.original.noAgents')}</p>;
  const agent = agents.length === 1 ? agents[0]! : chosen && agents.includes(chosen) ? chosen : null;
  return <>
    {agents.length > 1 && <div role="group" aria-label={t('loopx.original.choose')}>{agents.map(id =>
      <button type="button" key={id} className="ghost" aria-pressed={id === agent} onClick={() => choose(id)}>{id}</button>)}</div>}
    {agent && <AgentConversations key={JSON.stringify([agent, token])} binding={binding} goalId={goalId} agentId={agent} token={token} />}
  </>;
}
