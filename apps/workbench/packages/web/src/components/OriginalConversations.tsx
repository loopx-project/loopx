import { useEffect, useRef, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  OriginalSessionUnavailableError,
  configureManagedContinuation,
  fetchManagedExecutors,
  inspectManagedTurn,
  isManagedExecutorAvailable,
  originalConversations,
  readOriginalHistory,
  runManagedTurn,
  selectPreferredManagedExecutor,
  startManagedSession,
  type ManagedExecutorOption,
  type ManagedTurnControlState,
  type OriginalConversation,
} from '../loopx/original-conversations';
import {
  applyManagerEvent,
  interruptManagerTurn,
  streamManagerEvents,
  type ManagerActiveTurn,
  type ManagerMessage,
  type ManagerTurn,
} from '../loopx/manager';
import type { HostTurnObservation, HostTurnThread } from '../loopx/status';

import { OriginalConversationComposer } from './OriginalConversationComposer';
import { Popover } from './Popover';
import { IconChevron, IconCheck } from './icons';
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

type View =
  | { kind: 'loading' | 'error' }
  | { kind: 'list'; rows: OriginalConversation[] }
  | { kind: 'history'; messages: ManagerMessage[] };

type LiveTurnView = {
  turnId: string;
  answer: string;
  steps: string[];
  steered: string[];
  error: string | null;
};

type SessionScopedError = {
  sessionId: string;
  message: string;
};

function initialManagerTurn(turn: ManagerActiveTurn): ManagerTurn {
  return {
    turnId: turn.turnId,
    eventsPath: turn.eventsPath,
    answer: '',
    steps: [],
    workSteps: [],
    state: 'streaming',
    error: null,
    startedAt: turn.startedAt ?? new Date().toISOString(),
    endedAt: null,
  };
}

function formatExternalThreadTime(row: HostTurnThread): string | null {
  return row.lastEventAt && Number.isFinite(Date.parse(row.lastEventAt)) ? formatDateTime(row.lastEventAt) : null;
}

function AgentConversations({ goalId, agentId, token, binding, directReader, active = true, externalThreads = [] }: { directReader?: boolean; active?: boolean; binding?: GoalBinding | null; goalId: string; agentId: string; token?: string; externalThreads?: HostTurnThread[] }) {
  const [selected, select] = useState<OriginalConversation | null>(null);
  const [view, setView] = useState<View>({ kind: 'loading' });
  const [refreshError, setRefreshError] = useState(false);
  const [showList, setShowList] = useState(false);
  const [attempt, retry] = useState(0);
  const [activeTurn, setActiveTurn] = useState<ManagerActiveTurn | null>(null);
  const [liveTurn, setLiveTurn] = useState<LiveTurnView | null>(null);
  const [control, setControl] = useState<ManagedTurnControlState | null>(null);
  const [controlBusyOp, setControlBusyOp] = useState<{ sessionId: string; gen: number } | null>(null);
  const [controlError, setControlError] = useState<SessionScopedError | null>(null);
  const [startContinueError, setStartContinueError] = useState<SessionScopedError | null>(null);
  const [executors, setExecutors] = useState<ManagedExecutorOption[]>([]);
  const [selectedExecutor, setSelectedExecutor] = useState('');
  const [autoContinueOnStart, setAutoContinueOnStart] = useState(true);
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(null);

  const preservedRoutesRef = useRef<string[]>([]);
  const preservedRoutesSessionRef = useRef<string | null>(null);
  const pendingTurnRef = useRef<{ sessionId: string; turn: ManagerActiveTurn } | null>(null);
  const actionControllerRef = useRef<AbortController | null>(null);
  const actionGenRef = useRef(0);
  const controlBusy = Boolean(selected && controlBusyOp && controlBusyOp.sessionId === selected.sessionId);
  const activeControlError = selected && controlError && controlError.sessionId === selected.sessionId
    ? controlError.message
    : null;
  const activeStartContinueError = selected && startContinueError && startContinueError.sessionId === selected.sessionId
    ? startContinueError.message
    : null;
  const activeRef = useRef(active);
  activeRef.current = active;
  const activeTurnRef = useRef<ManagerActiveTurn | null>(activeTurn);
  activeTurnRef.current = activeTurn;
  const manualRefreshRef = useRef<(() => void) | null>(null);
  const pausePollingRef = useRef<(() => void) | null>(null);
  const resumePollingRef = useRef<(() => void) | null>(null);
  const wasActiveRef = useRef(active);

  useEffect(() => () => {
    actionGenRef.current += 1;
    actionControllerRef.current?.abort();
  }, []);

  const isWritableBinding = Boolean(
    binding?.permission === 'workspace_auto'
      && binding.goalId === (selected?.goalId ?? goalId)
      && binding.managedAgentId === (selected?.agentId ?? agentId)
      && (!selected || binding.goalInstanceId === selected.instance),
  );
  const canManage = Boolean(directReader || isWritableBinding);

  // Main directory & idle-history polling effect (pauses automatically while SSE streams an active turn).
  useEffect(() => {
    const controller = new AbortController();
    const seededTurn = selected && pendingTurnRef.current?.sessionId === selected.sessionId
      ? pendingTurnRef.current.turn
      : null;
    pendingTurnRef.current = null;
    setView({ kind: 'loading' });
    setRefreshError(false);
    activeTurnRef.current = seededTurn;
    setActiveTurn(seededTurn);
    setLiveTurn(null);
    let timer: ReturnType<typeof setTimeout> | undefined;
    let lastRevision: string | null = null;
    let loadedHistory = false;
    let consecutiveFailures = 0;
    let inFlight = false;
    let stopped = false;

    function schedule(delayMs: number) {
      clearTimeout(timer);
      if (!selected || !activeRef.current || controller.signal.aborted || stopped || activeTurnRef.current) return;
      timer = setTimeout(checkVisible, delayMs);
    }

    async function read(forceSnapshot = false) {
      if (inFlight || controller.signal.aborted || stopped) return;
      inFlight = true;
      try {
        if (selected) {
          const result = await readOriginalHistory(
            selected,
            token,
            controller.signal,
            forceSnapshot ? null : lastRevision,
          );
          if (controller.signal.aborted) return;
          consecutiveFailures = 0;
          setRefreshError(false);
          loadedHistory = true;
          if (result) {
            lastRevision = result.transcriptRevision;
            setView({ kind: 'history', messages: result.messages });
            if (result.activeTurn) {
              activeTurnRef.current = result.activeTurn;
              setActiveTurn(result.activeTurn);
              clearTimeout(timer);
            }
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
          activeTurnRef.current = null;
          setActiveTurn(null);
          setLiveTurn(null);
          if (unavailable) {
            stopped = true;
          } else {
            consecutiveFailures += 1;
          }
          setView({ kind: 'error' });
        }
      } finally {
        inFlight = false;
        if (selected && activeRef.current && !controller.signal.aborted && !stopped && !activeTurnRef.current) {
          schedule(originalPollDelayMs(consecutiveFailures));
        }
      }
    }

    function checkVisible() {
      if (!activeRef.current || activeTurnRef.current) return;
      if (typeof document !== 'undefined' && document.hidden) schedule(originalPollDelayMs(consecutiveFailures));
      else void read();
    }

    manualRefreshRef.current = () => {
      if (controller.signal.aborted || stopped) return;
      clearTimeout(timer);
      consecutiveFailures = 0;
      void read(true);
    };
    pausePollingRef.current = () => {
      clearTimeout(timer);
    };
    resumePollingRef.current = () => {
      if (!selected || !activeRef.current || controller.signal.aborted || stopped || activeTurnRef.current) return;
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

  // Live SSE streaming effect while an active Core turn is running.
  useEffect(() => {
    if (!selected || !activeTurn || !active) return;
    const streamController = new AbortController();
    pausePollingRef.current?.();
    let fold = initialManagerTurn(activeTurn);
    const steered: string[] = [];
    setLiveTurn({ turnId: activeTurn.turnId, answer: '', steps: [], steered: [], error: null });

    void (async () => {
      try {
        await streamManagerEvents(token, activeTurn.eventsPath, {
          signal: streamController.signal,
          onEvent: event => {
            if (streamController.signal.aborted) return;
            if (event.kind === 'turn.steered') {
              const payload = event.payload ?? {};
              const steeredText = typeof payload.message === 'string' && payload.message.trim()
                ? payload.message.trim()
                : t('loopx.original.steerSent');
              steered.push(steeredText);
            }
            fold = applyManagerEvent(fold, event);
            setLiveTurn({
              turnId: activeTurn.turnId,
              answer: fold.answer,
              steps: fold.steps,
              steered: [...steered],
              error: fold.error,
            });
          },
        });
        if (streamController.signal.aborted) return;
        activeTurnRef.current = null;
        setActiveTurn(null);
        setLiveTurn(null);
        manualRefreshRef.current?.();
      } catch {
        if (streamController.signal.aborted) return;
        activeTurnRef.current = null;
        setActiveTurn(null);
        setLiveTurn(null);
        setRefreshError(true);
        resumePollingRef.current?.();
      }
    })();

    return () => {
      streamController.abort();
    };
  }, [selected, activeTurn, active, token]);

  // Pause/resume polling on visibility toggle.
  useEffect(() => {
    const wasActive = wasActiveRef.current;
    wasActiveRef.current = active;
    if (!active) {
      pausePollingRef.current?.();
    } else if (!wasActive) {
      resumePollingRef.current?.();
    }
  }, [active]);

  // Inspect managed turn controls lazily once a Core session is selected.
  useEffect(() => {
    const nextSessionId = selected?.sessionId ?? null;
    if (preservedRoutesSessionRef.current !== nextSessionId) {
      preservedRoutesSessionRef.current = nextSessionId;
      preservedRoutesRef.current = [];
    }
    if (!nextSessionId || !canManage) {
      setControlError(null);
      setStartContinueError(null);
    } else {
      setControlError(curr => (curr && curr.sessionId === nextSessionId ? curr : null));
      setStartContinueError(curr => (curr && curr.sessionId === nextSessionId ? curr : null));
    }
    if (!selected || !canManage || !active) {
      setControl(null);
      return;
    }
    const ctrl = new AbortController();
    void inspectManagedTurn(selected, token, ctrl.signal)
      .then(next => {
        if (ctrl.signal.aborted) return;
        setControl(next);
        if (next?.continueGoal) {
          setStartContinueError(curr => (curr && curr.sessionId === selected.sessionId ? null : curr));
        }
        if (next && next.replyRoutes.length > 0) preservedRoutesRef.current = next.replyRoutes;
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setControl(null);
      });
    return () => ctrl.abort();
  }, [selected, canManage, active, token, activeTurn?.turnId]);

  // Discover Core executors lazily ONLY when launching a new managed session from an empty list.
  useEffect(() => {
    if (view.kind !== 'list' || view.rows.length > 0 || !canManage || !active) return;
    const ctrl = new AbortController();
    setLaunchError(null);
    void fetchManagedExecutors(token, ctrl.signal)
      .then(list => {
        if (ctrl.signal.aborted) return;
        setExecutors(list);
        const preferred = selectPreferredManagedExecutor(list);
        if (preferred) {
          setSelectedExecutor(current => {
            if (current && list.some(item => item.id === current && isManagedExecutorAvailable(item))) return current;
            return preferred.id;
          });
        }
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setExecutors([]);
      });
    return () => ctrl.abort();
  }, [view.kind, view.kind === 'list' ? view.rows.length : -1, canManage, active, token]);

  function choose(row: OriginalConversation | null) {
    actionGenRef.current += 1;
    actionControllerRef.current?.abort();
    actionControllerRef.current = null;
    preservedRoutesRef.current = [];
    pendingTurnRef.current = null;
    setView({ kind: 'loading' });
    setRefreshError(false);
    setActiveTurn(null);
    activeTurnRef.current = null;
    setLiveTurn(null);
    setControl(null);
    setControlBusyOp(null);
    setControlError(null);
    setStartContinueError(curr => (curr && row && curr.sessionId === row.sessionId ? curr : null));
    setLaunching(false);
    setShowList(!row);
    select(row);
  }

  function attachTurn(turn: ManagerActiveTurn) {
    activeTurnRef.current = turn;
    setActiveTurn(turn);
  }

  function nextActionSignal(): { signal: AbortSignal; gen: number } {
    const gen = ++actionGenRef.current;
    actionControllerRef.current?.abort();
    const ctrl = new AbortController();
    actionControllerRef.current = ctrl;
    return { signal: ctrl.signal, gen };
  }

  async function handleStartManaged() {
    if (launching) return;
    const { signal, gen } = nextActionSignal();
    setLaunching(true);
    setLaunchError(null);
    setControlError(null);
    setStartContinueError(null);
    try {
      const opened = await startManagedSession({
        goalId,
        managedAgentId: agentId,
        executorId: selectedExecutor || undefined,
        token,
        signal,
      });
      if (signal.aborted || actionGenRef.current !== gen) return;
      let startedTurn: ManagerActiveTurn | null = null;
      let startContinueErr: string | null = null;
      let turnError: string | null = null;
      if (autoContinueOnStart) {
        try {
          await configureManagedContinuation(opened, token, signal, { continueGoal: true });
        } catch (continueErr) {
          if (!signal.aborted && actionGenRef.current === gen) {
            startContinueErr = continueErr instanceof Error && continueErr.message.trim()
              ? continueErr.message.trim()
              : t('loopx.original.controlError');
          }
        }
      }
      if (signal.aborted || actionGenRef.current !== gen) return;
      try {
        const ack = await runManagedTurn(opened, token, signal, crypto.randomUUID());
        if (!signal.aborted && actionGenRef.current === gen) {
          startedTurn = {
            turnId: ack.turnId,
            status: ack.status,
            eventsPath: ack.eventsPath,
            startedAt: new Date().toISOString(),
          };
        }
      } catch (turnErr) {
        if (!signal.aborted && actionGenRef.current === gen) {
          turnError = turnErr instanceof Error && turnErr.message.trim() ? turnErr.message.trim() : t('loopx.original.controlError');
        }
      }
      if (signal.aborted || actionGenRef.current !== gen) return;
      if (startedTurn) pendingTurnRef.current = { sessionId: opened.sessionId, turn: startedTurn };
      setStartContinueError(startContinueErr ? { sessionId: opened.sessionId, message: startContinueErr } : null);
      setControlError(turnError ? { sessionId: opened.sessionId, message: turnError } : null);
      setShowList(false);
      select(opened);
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setLaunchError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.controlError'));
      }
    } finally {
      if (actionGenRef.current === gen) setLaunching(false);
    }
  }

  async function handleAdvanceTurn() {
    if (!selected || controlBusy || activeTurn) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    setStartContinueError(curr => (curr && curr.sessionId === sessionId ? null : curr));
    try {
      const ack = await runManagedTurn(selected, token, signal, crypto.randomUUID());
      if (signal.aborted || actionGenRef.current !== gen) return;
      attachTurn({
        turnId: ack.turnId,
        status: ack.status,
        eventsPath: ack.eventsPath,
        startedAt: new Date().toISOString(),
      });
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setControlError({
          sessionId,
          message: cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.controlError'),
        });
      }
    } finally {
      setControlBusyOp(curr => (curr && curr.gen === gen ? null : curr));
    }
  }

  async function handleToggleContinue() {
    if (!selected || !control || controlBusy) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    setStartContinueError(curr => (curr && curr.sessionId === sessionId ? null : curr));
    const nextContinue = !control.continueGoal;
    const routesToPreserve = control.replyRoutes.length > 0 ? control.replyRoutes : preservedRoutesRef.current;
    try {
      const updated = await configureManagedContinuation(selected, token, signal, {
        continueGoal: nextContinue,
        replyRoutes: nextContinue ? routesToPreserve : [],
      });
      if (signal.aborted || actionGenRef.current !== gen) return;
      if (updated.replyRoutes.length > 0) preservedRoutesRef.current = updated.replyRoutes;
      if (updated.continueGoal) {
        setStartContinueError(curr => (curr && curr.sessionId === sessionId ? null : curr));
      }
      setControl(prev => ({
        available: prev?.available ?? updated.available,
        reason: prev?.reason ?? updated.reason,
        continueGoal: updated.continueGoal,
        replyRoute: updated.replyRoute,
        replyRoutes: updated.replyRoutes,
      }));
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setControlError({
          sessionId,
          message: cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.controlError'),
        });
      }
    } finally {
      setControlBusyOp(curr => (curr && curr.gen === gen ? null : curr));
    }
  }

  async function handleInterrupt() {
    if (!selected || !activeTurn || controlBusy) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    setStartContinueError(curr => (curr && curr.sessionId === sessionId ? null : curr));
    try {
      await interruptManagerTurn(token, sessionId, activeTurn.turnId);
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setControlError({
          sessionId,
          message: cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.controlError'),
        });
      }
    } finally {
      setControlBusyOp(curr => (curr && curr.gen === gen ? null : curr));
    }
  }

  const liveBubble = view.kind === 'history' && liveTurn ? (
    <div className="row assistant streaming original-live-turn" data-live-turn={liveTurn.turnId} role="status">
      <header className="original-message-meta">
        <span className="loopx-status-dot is-live" aria-hidden="true" />
        <strong>{agentId}</strong>
        <span className="original-live-phase">{liveTurn.steps.at(-1) || t('loopx.original.liveStreaming')}</span>
      </header>
      {liveTurn.steered.map((item, idx) => (
        <p key={idx} className="original-live-steered">{item}</p>
      ))}
      {liveTurn.answer && <TurnResultMessage text={liveTurn.answer}><EntityMarkdown className="markdown original-answer" text={liveTurn.answer} /></TurnResultMessage>}
      {liveTurn.error && <p role="alert" className="goal-failure">{liveTurn.error}</p>}
    </div>
  ) : null;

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
    {view.kind === 'history' && selected && canManage && control && (
      <div className="original-managed-bar" data-managed-controls="true">
        <div className="original-managed-actions">
          {activeTurn ? (
            <button type="button" className="ghost" disabled={controlBusy} onClick={() => void handleInterrupt()}>
              {t('composer.stop')}
            </button>
          ) : (
            <button
              type="button"
              className="ghost"
              data-managed-advance="true"
              disabled={controlBusy || !control.available}
              onClick={() => void handleAdvanceTurn()}
            >
              {controlBusy ? t('loopx.original.advancingTurn') : t('loopx.original.advanceTurn')}
            </button>
          )}
          <button
            type="button"
            role="switch"
            aria-checked={control.continueGoal}
            className={`ghost original-continue-toggle${control.continueGoal ? ' is-on' : ''}`}
            data-managed-continue="true"
            disabled={controlBusy}
            onClick={() => void handleToggleContinue()}
          >
            {t('loopx.original.autoContinue')}
          </button>
          {control.replyRoutes.length > 0 && (
            <span className="original-route-tags" data-managed-routes="true">
              {control.replyRoutes.map(route => (
                <span key={route} className="original-route-tag">{route}</span>
              ))}
            </span>
          )}
        </div>
        {!control.available && control.reason && <p className="original-control-reason">{control.reason}</p>}
        {activeStartContinueError && (
          <p role="alert" className="goal-failure" data-managed-start-continue-error="true">{activeStartContinueError}</p>
        )}
        {activeControlError && activeControlError !== activeStartContinueError && (
          <p role="alert" className="goal-failure">{activeControlError}</p>
        )}
      </div>
    )}
    {view.kind === 'history' && selected && canManage && !control && activeStartContinueError && (
      <p role="alert" className="goal-failure" data-managed-start-continue-error="true">{activeStartContinueError}</p>
    )}
    {view.kind === 'history' && selected && canManage && !control && activeControlError && activeControlError !== activeStartContinueError && (
      <p role="alert" className="goal-failure">{activeControlError}</p>
    )}
    {view.kind === 'loading' && <p role="status" className="goal-empty">{t('common.loading')}</p>}
    {view.kind === 'error' && <p role="alert" className="goal-failure">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button></p>}
    {view.kind === 'history' && refreshError && <p role="alert" className="goal-failure" data-original-refresh-error="true">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => manualRefreshRef.current?.()}>{t('common.retry')}</button></p>}
    {view.kind === 'list' && (view.rows.length ? <ul className="goal-files-list">{view.rows.map(row =>
      <li key={row.sessionId}><button type="button" className="goal-files-row" onClick={() => choose(row)}>
        <strong>{row.updatedAt && Number.isFinite(Date.parse(row.updatedAt)) ? formatDateTime(row.updatedAt) : row.agentId}</strong>
        <small>{row.sessionId}</small>
      </button></li>)}</ul> : <div className="original-empty-launch">
        {!externalThreads.length && <p className="goal-empty">{t('loopx.original.empty')}</p>}
        {canManage && <div className="original-launch-bar" data-managed-launch="true">
          {executors.length > 0 && (
            <Popover label={t('loopx.original.executor')} triggerClassName="ghost" placement="below"
              disabled={launching} trigger={<>{executors.find(item => item.id === selectedExecutor)?.label || t('loopx.original.executor')} <IconChevron size={12} /></>}>
              {close => executors.map(item => {
                const selectable = isManagedExecutorAvailable(item);
                const managedOnly = item.managedUnrestrictedAvailable && !item.available;
                return (
                  <button key={item.id} type="button" role="menuitemradio" className="pop-item"
                    aria-checked={selectedExecutor === item.id} disabled={!selectable}
                    title={selectable ? undefined : (item.reason ?? undefined)}
                    onClick={() => { setSelectedExecutor(item.id); close(); }}>
                    <span className="pop-item-text">
                      <span className="pop-item-label">{item.label}</span>
                      {managedOnly && <span className="pop-item-hint">{t('loopx.original.managedWriteBadge')}</span>}
                    </span>
                    {selectedExecutor === item.id && <IconCheck size={14} />}
                  </button>
                );
              })}
            </Popover>
          )}
          <button
            type="button"
            role="switch"
            aria-checked={autoContinueOnStart}
            className={`ghost original-continue-toggle${autoContinueOnStart ? ' is-on' : ''}`}
            data-managed-start-continue="true"
            disabled={launching}
            onClick={() => setAutoContinueOnStart(value => !value)}
          >
            {t('loopx.original.autoContinue')}
          </button>
          <button
            type="button"
            className="ghost"
            data-managed-start="true"
            disabled={launching || (executors.length > 0 && !executors.some(item => item.id === selectedExecutor && isManagedExecutorAvailable(item)))}
            onClick={() => void handleStartManaged()}
          >
            {launching ? t('loopx.original.startingManaged') : t('loopx.original.startManaged')}
          </button>
          {launchError && <p role="alert" className="goal-failure">{launchError}</p>}
        </div>}
      </div>)}
    {directReader && liveBubble}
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
      : !liveBubble && <p className="goal-empty">{t('loopx.original.noMessages')}</p>)}
    {!directReader && liveBubble}
    {view.kind === 'history' && selected && <OarSessionStatus key={selected.sessionId} source="core" target={selected} token={token} />}
    {view.kind === 'history' && selected && canManage && <>
      <OriginalConversationComposer
        key={selected.sessionId}
        token={token}
        target={selected}
        activeTurn={activeTurn}
        onHistory={messages => { setRefreshError(false); setView({ kind: 'history', messages }); }}
        onTurnStarted={turn => { setRefreshError(false); setControlError(null); attachTurn(turn); }}
        onSteered={msg => {
          setLiveTurn(prev => prev ? { ...prev, steered: [...prev.steered, msg] } : prev);
        }}
      />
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
