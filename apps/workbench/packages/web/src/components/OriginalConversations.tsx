import { useEffect, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  originalConversations,
  readOriginalHistory,
  type OriginalConversation,
} from '../loopx/original-conversations';
import type { ManagerMessage } from '../loopx/manager';

import { OriginalConversationComposer } from './OriginalConversationComposer';
import { OarSessionStatus } from './OarSessionStatus';
import { OriginalConversationTask } from './OriginalConversationTask';
import type { GoalBinding } from '../loopx/launch';
import { EntityMarkdown } from './EntityMarkdown';

function newestTurnsFirst(messages: ManagerMessage[]): ManagerMessage[] {
  const turns = new Map<string, ManagerMessage[]>();
  for (const message of messages) {
    const key = message.turnId ?? message.id;
    const rows = turns.get(key);
    if (rows) rows.push(message);
    else turns.set(key, [message]);
  }
  return Array.from(turns.values()).reverse().flat();
}

type View = { kind: 'loading' | 'error' } | { kind: 'list'; rows: OriginalConversation[] } | { kind: 'history'; messages: ManagerMessage[] };

function AgentConversations({ goalId, agentId, token, binding, directReader }: { directReader?: boolean; binding?: GoalBinding | null; goalId: string; agentId: string; token?: string }) {
  const [selected, select] = useState<OriginalConversation | null>(null);
  const [view, setView] = useState<View>({ kind: 'loading' });
  const [showList, setShowList] = useState(false);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setView({ kind: 'loading' });
    let timer: ReturnType<typeof setTimeout>;
    let lastUpdate: string | null = null;
    async function read() {
      try {
        if (selected) {
          const result = await readOriginalHistory(selected, token, controller.signal, lastUpdate);
          if (result && !controller.signal.aborted) {
            lastUpdate = result.updatedAt;
            setView({ kind: 'history', messages: result.messages });
          }
        } else {
          const rows = await originalConversations(goalId, agentId, token, controller.signal);
          if (!controller.signal.aborted) {
            if (directReader && !showList && rows.length === 1) select(rows[0]);
            else setView({ kind: 'list', rows });
          }
        }
      } catch {
        lastUpdate = null;
        if (!controller.signal.aborted) setView({ kind: 'error' });
      } finally {
        if (selected && !controller.signal.aborted) timer = setTimeout(checkVisible, 10000);
      }
    }
    function checkVisible() {
      if (document.hidden) timer = setTimeout(checkVisible, 10000);
      else void read();
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [goalId, agentId, selected, token, attempt, directReader, showList]);

  function choose(row: OriginalConversation | null) {
    setView({ kind: 'loading' });
    setShowList(!row);
    select(row);
  }

  return <div className="goal-files-reader">
    {selected && <div className="original-selection">
      <button type="button" className="ghost" onClick={() => choose(null)}>{t('common.back')}</button>
      <small>{selected.sessionId}</small>
    </div>}
    {view.kind === 'loading' && <p role="status" className="goal-empty">{t('common.loading')}</p>}
    {view.kind === 'error' && <p role="alert" className="goal-failure">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button></p>}
    {view.kind === 'list' && (view.rows.length ? <ul className="goal-files-list">{view.rows.map(row =>
      <li key={row.sessionId}><button type="button" className="goal-files-row" onClick={() => choose(row)}>
        <strong>{row.updatedAt && Number.isFinite(Date.parse(row.updatedAt)) ? formatDateTime(row.updatedAt) : row.agentId}</strong>
        <small>{row.sessionId}</small>
      </button></li>)}</ul> : <p className="goal-empty">{t('loopx.original.empty')}</p>)}
    {view.kind === 'history' && (view.messages.length ? <ol className="original-messages">{(directReader ? newestTurnsFirst(view.messages) : view.messages).map(message =>
      <li key={message.id}>
        <header className="original-message-meta">
          <strong>{message.role === 'agent' ? agentId : message.origin === 'native_loopx' ? 'LoopX' : t('markdown.you')}</strong>
          {message.createdAt && Number.isFinite(Date.parse(message.createdAt)) &&
            <time dateTime={message.createdAt}>{formatDateTime(message.createdAt)}</time>}
        </header>
        {message.role === 'agent'
          ? <EntityMarkdown className="markdown original-answer" text={message.text} />
          : <p className="original-prompt">{message.text}</p>}
      </li>)}</ol>
      : <p className="goal-empty">{t('loopx.original.noMessages')}</p>)}
    {view.kind === 'history' && selected && <OarSessionStatus key={selected.sessionId} source="core" target={selected} token={token} />}
    {view.kind === 'history' && selected && binding?.permission === 'workspace_auto'
      && binding.goalId === selected.goalId && binding.managedAgentId === selected.agentId
      && binding.goalInstanceId === selected.instance && <>
        <OriginalConversationComposer key={selected.sessionId}
        token={token} target={selected} onHistory={messages => setView({ kind: 'history', messages })} />
        <OriginalConversationTask target={selected} token={token} />
      </>}
  </div>;
}

export function OriginalConversations({ goalId, agents, token, binding, directReader }: { directReader?: boolean; binding?: GoalBinding | null; goalId: string; agents?: string[]; token?: string }) {
  const [chosen, choose] = useState<string | null>(null);
  if (!agents) return <p role="alert" className="goal-failure">{t('loopx.goal.stateUnavailable')}</p>;
  if (!agents.length) return <p className="goal-empty">{t('loopx.original.noAgents')}</p>;
  const agent = agents.length === 1 ? agents[0]! : chosen && agents.includes(chosen) ? chosen : null;
  return <>
    {directReader && <p className="managed-goal-agent">{agent ?? t('loopx.original.choose')}</p>}
    {agents.length > 1 && <div role="group" aria-label={t('loopx.original.choose')}>{agents.map(id =>
      <button type="button" key={id} className="ghost" aria-pressed={id === agent} onClick={() => choose(id)}>{id}</button>)}</div>}
    {agent && <AgentConversations directReader={directReader} key={JSON.stringify([agent, token])} binding={binding} goalId={goalId} agentId={agent} token={token} />}
  </>;
}
