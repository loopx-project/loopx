import { useEffect, useRef, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  OriginalSessionUnavailableError,
  originalConversations,
  readOriginalHistory,
  type OriginalConversation,
} from '../loopx/original-conversations';
import type { ManagerMessage } from '../loopx/manager';
import type { HostTurnObservation, HostTurnThread } from '../loopx/status';

import { OriginalConversationComposer } from './OriginalConversationComposer';
import { OarSessionStatus } from './OarSessionStatus';
import { OriginalConversationTask } from './OriginalConversationTask';
import type { GoalBinding } from '../loopx/launch';
import { clockLabel } from '../timeline';
import { ChatMessagePreview, TurnResultMessage } from './ChatMessagePreview';
import { EntityMarkdown } from './EntityMarkdown';

export const ORIGINAL_POLL_BASE_MS = 10_000;
export const ORIGINAL_POLL_MAX_MS = 60_000;

export function originalPollDelayMs(consecutiveFailures: number): number {
  if (consecutiveFailures <= 0) return ORIGINAL_POLL_BASE_MS;
  return Math.min(ORIGINAL_POLL_MAX_MS, ORIGINAL_POLL_BASE_MS * (2 ** Math.min(consecutiveFailures, 4)));
}

/** Order turns newest-first while preserving prompt-before-reply causality, including untagged turns. */
export function newestTurnsFirst(messages: ManagerMessage[]): ManagerMessage[] {
  const groups: ManagerMessage[][] = [];
  const byTurnId = new Map<string, ManagerMessage[]>();
  let openUntagged: { rows: ManagerMessage[]; hasAgent: boolean } | null = null;

  for (const message of messages) {
    const turnId = typeof message.turnId === 'string' ? message.turnId.trim() : '';
    if (turnId) {
      openUntagged = null;
      const existing = byTurnId.get(turnId);
      if (existing) {
        existing.push(message);
      } else {
        const rows = [message];
        byTurnId.set(turnId, rows);
        groups.push(rows);
      }
      continue;
    }

    if (message.role === 'user') {
      if (!openUntagged || openUntagged.hasAgent) {
        const rows = [message];
        openUntagged = { rows, hasAgent: false };
        groups.push(rows);
      } else {
        openUntagged.rows.push(message);
      }
    } else if (!openUntagged) {
      const rows = [message];
      openUntagged = { rows, hasAgent: true };
      groups.push(rows);
    } else {
      openUntagged.rows.push(message);
      openUntagged.hasAgent = true;
    }
  }

  return groups.reverse().flat();
}

type View = { kind: 'loading' | 'error' } | { kind: 'list'; rows: OriginalConversation[] } | { kind: 'history'; messages: ManagerMessage[] };

function formatExternalThreadTime(row: HostTurnThread): string | null {
  return row.lastEventAt && Number.isFinite(Date.parse(row.lastEventAt)) ? formatDateTime(row.lastEventAt) : null;
}

function AgentConversations({ goalId, agentId, token, binding, directReader, active = true, externalThreads = [] }: { directReader?: boolean; active?: boolean; binding?: GoalBinding | null; goalId: string; agentId: string; token?: string; externalThreads?: HostTurnThread[] }) {
  const [selected, select] = useState<OriginalConversation | null>(null);
  const [view, setView] = useState<View>({ kind: 'loading' });
  const [refreshError, setRefreshError] = useState(false);
  const [showList, setShowList] = useState(false);
  const [attempt, retry] = useState(0);
  const activeRef = useRef(active);
  activeRef.current = active;
  const manualRefreshRef = useRef<(() => void) | null>(null);
  const pausePollingRef = useRef<(() => void) | null>(null);
  const resumePollingRef = useRef<(() => void) | null>(null);
  const wasActiveRef = useRef(active);
  useEffect(() => {
    const controller = new AbortController();
    setView({ kind: 'loading' });
    setRefreshError(false);
    let timer: ReturnType<typeof setTimeout> | undefined;
    let lastRevision: string | null = null;
    let loadedHistory = false;
    let consecutiveFailures = 0;
    let inFlight = false;
    let stopped = false;

    function schedule(delayMs: number) {
      clearTimeout(timer);
      if (!selected || !activeRef.current || controller.signal.aborted || stopped) return;
      timer = setTimeout(checkVisible, delayMs);
    }

    async function read() {
      if (inFlight || controller.signal.aborted || stopped) return;
      inFlight = true;
      try {
        if (selected) {
          const result = await readOriginalHistory(selected, token, controller.signal, lastRevision);
          if (controller.signal.aborted) return;
          consecutiveFailures = 0;
          setRefreshError(false);
          loadedHistory = true;
          if (result) {
            lastRevision = result.transcriptRevision;
            setView({ kind: 'history', messages: result.messages });
          }
        } else {
          const rows = await originalConversations(goalId, agentId, token, controller.signal);
          if (!controller.signal.aborted) {
            if (directReader && !showList && rows.length === 1) select(rows[0]);
            else setView({ kind: 'list', rows });
          }
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        const unavailable = err instanceof OriginalSessionUnavailableError;
        if (selected && loadedHistory && !unavailable) {
          consecutiveFailures += 1;
          setRefreshError(true);
        } else {
          lastRevision = null;
          loadedHistory = false;
          setRefreshError(false);
          if (unavailable) {
            stopped = true;
          } else {
            consecutiveFailures += 1;
          }
          setView({ kind: 'error' });
        }
      } finally {
        inFlight = false;
        if (selected && activeRef.current && !controller.signal.aborted && !stopped) {
          schedule(originalPollDelayMs(consecutiveFailures));
        }
      }
    }

    function checkVisible() {
      if (!activeRef.current) return;
      if (typeof document !== 'undefined' && document.hidden) schedule(originalPollDelayMs(consecutiveFailures));
      else void read();
    }

    manualRefreshRef.current = () => {
      if (controller.signal.aborted || stopped) return;
      clearTimeout(timer);
      consecutiveFailures = 0;
      void read();
    };
    pausePollingRef.current = () => {
      clearTimeout(timer);
    };
    resumePollingRef.current = () => {
      if (!selected || !activeRef.current || controller.signal.aborted || stopped) return;
      clearTimeout(timer);
      void read();
    };
    void read();
    return () => {
      manualRefreshRef.current = null;
      pausePollingRef.current = null;
      resumePollingRef.current = null;
      controller.abort();
      clearTimeout(timer);
    };
  }, [goalId, agentId, selected, token, attempt, directReader, showList]);

  useEffect(() => {
    const wasActive = wasActiveRef.current;
    wasActiveRef.current = active;
    if (!active) {
      pausePollingRef.current?.();
    } else if (!wasActive) {
      resumePollingRef.current?.();
    }
  }, [active]);

  function choose(row: OriginalConversation | null) {
    setView({ kind: 'loading' });
    setRefreshError(false);
    setShowList(!row);
    select(row);
  }

  const lastMessageAt = view.kind === 'history' ? view.messages.at(-1)?.createdAt : null;
  return <div className="goal-files-reader">
    {externalThreads.length > 0 && <ul className="goal-files-list" data-external-conversations="true">
      {externalThreads.map((row, index) => {
        const observedTime = formatExternalThreadTime(row);
        const meta = [t('loopx.original.externalReadOnly'), observedTime].filter(Boolean).join(' · ');
        return <li key={`external:${row.host}:${index}`}>
          <div className="goal-files-row original-external-row" data-external-conversation="true" data-host-surface={row.host} data-host-state={row.state}>
            <strong>{row.host} · {t(`loopx.hostTurns.${row.state}`)}</strong>
            <small>{meta}</small>
          </div>
        </li>;
      })}
    </ul>}
    {selected && <div className="original-selection">
      <button type="button" className="text-btn" onClick={() => choose(null)}>{t('references.tab.threads')}</button>
      {selected.createdAt && <span>{t('loopx.original.created')} <time dateTime={selected.createdAt} title={formatDateTime(selected.createdAt)}>{clockLabel(selected.createdAt)}</time></span>}
      {lastMessageAt && Number.isFinite(Date.parse(lastMessageAt)) &&
        <span>{t('loopx.original.lastMessage')} <time dateTime={lastMessageAt} title={formatDateTime(lastMessageAt)}>{clockLabel(lastMessageAt)}</time></span>}
      <details><summary>{t('statusPanel.sessionId')}</summary><small>{selected.sessionId}</small></details>
    </div>}
    {view.kind === 'loading' && <p role="status" className="goal-empty">{t('common.loading')}</p>}
    {view.kind === 'error' && <p role="alert" className="goal-failure">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button></p>}
    {view.kind === 'history' && refreshError && <p role="alert" className="goal-failure" data-original-refresh-error="true">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => manualRefreshRef.current?.()}>{t('common.retry')}</button></p>}
    {view.kind === 'list' && (view.rows.length ? <ul className="goal-files-list">
      {view.rows.map(row =>
        <li key={row.sessionId}><button type="button" className="goal-files-row" onClick={() => choose(row)}>
          <strong>{row.updatedAt && Number.isFinite(Date.parse(row.updatedAt)) ? formatDateTime(row.updatedAt) : row.agentId}</strong>
          <small>{row.sessionId}</small>
        </button></li>)}
    </ul> : !externalThreads.length ? <p className="goal-empty">{t('loopx.original.empty')}</p> : null)}
    {view.kind === 'history' && (view.messages.length ? <ol className="original-messages">{(directReader ? newestTurnsFirst(view.messages) : view.messages).map(message =>
      <li key={message.id} className={message.role === 'user' ? 'row user' : 'row assistant'}>
        {message.role === 'user' ? <div className="bubble">
          {message.origin === 'native_loopx' && <span className="term-chip">LoopX</span>}
          <ChatMessagePreview text={message.text}>{message.text}</ChatMessagePreview>
        </div> : message.role === 'error'
          ? <p className="goal-failure"><strong>{t('status.error')}</strong> · {message.text}</p>
          : <TurnResultMessage text={message.text}><EntityMarkdown className="markdown original-answer" text={message.text} /></TurnResultMessage>}
        {message.createdAt && Number.isFinite(Date.parse(message.createdAt)) &&
          <time className="message-time" dateTime={message.createdAt} title={formatDateTime(message.createdAt)}>{clockLabel(message.createdAt)}</time>}
      </li>)}</ol>
      : <p className="goal-empty">{t('loopx.original.noMessages')}</p>)}
    {view.kind === 'history' && selected && <OarSessionStatus key={selected.sessionId} source="core" target={selected} token={token} />}
    {view.kind === 'history' && selected && binding?.permission === 'workspace_auto'
      && binding.goalId === selected.goalId && binding.managedAgentId === selected.agentId
      && binding.goalInstanceId === selected.instance && <>
        <OriginalConversationComposer key={selected.sessionId}
        token={token} target={selected} onHistory={messages => { setRefreshError(false); setView({ kind: 'history', messages }); }} />
        <OriginalConversationTask target={selected} token={token} />
      </>}
  </div>;
}

export function OriginalConversations({ goalId, agents, token, binding, directReader, active = true, hostTurns }: { directReader?: boolean; active?: boolean; binding?: GoalBinding | null; goalId: string; agents?: string[]; token?: string; hostTurns?: HostTurnObservation | null }) {
  const [chosen, choose] = useState<string | null>(null);
  if (!agents) return <p role="alert" className="goal-failure">{t('loopx.goal.stateUnavailable')}</p>;
  if (!agents.length) return <p className="goal-empty">{t('loopx.original.noAgents')}</p>;
  const agent = agents.length === 1 ? agents[0]! : chosen && agents.includes(chosen) ? chosen : null;
  const externalThreads = agent ? (hostTurns?.threads ?? []).filter(row => row.agent === agent) : [];
  return <>
    {directReader && (agents.length === 1 || !agent) && <p className="managed-goal-agent">{agent ?? t('loopx.original.choose')}</p>}
    {agents.length > 1 && <div role="group" aria-label={t('loopx.original.choose')}>{agents.map(id =>
      <button type="button" key={id} className="ghost" aria-pressed={id === agent} onClick={() => choose(id)}>{id}</button>)}</div>}
    {agent && <AgentConversations directReader={directReader} active={active} key={JSON.stringify([agent, token])} binding={binding} goalId={goalId} agentId={agent} token={token} externalThreads={externalThreads} />}
  </>;
}
