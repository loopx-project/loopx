import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { locale, t } from '../i18n';
import {
  buildAutoSuperviseInstruction,
  isNormalizedUserGateClass,
  supervisePlanSignature,
} from '../loopx/goal-supervise';
import {
  defaultTodoActorAgent,
  executeGoalSuperviseCore,
  executeTodoMutationOneClick,
  fetchGoalSupervisePlan,
  fetchGoalTasks,
  knownAgents,
  TodoApiError,
  type CoreTodoSupervisePlan,
  type CoreTodoSupervisePlanItem,
} from '../loopx/tasks';
import { IconAlertTriangle, IconChevron, IconClose, IconShieldAlert } from './icons';

const COLLAPSED_COUNT_DEBOUNCE_MS = 150;
const NOTICE_AUTO_DISMISS_MS = 4500;

export interface GoalTodoDockMergeSlot {
  /** Goal owning the MainConversationDock host; GoalTodoDock only merges when its goalId matches. */
  goalId: string;
  /** Portal target inside MainConversationDock's `.wb-sup-pills` row. */
  pillsSlot: HTMLDivElement | null;
  /** Portal target inside MainConversationDock above `.wb-sup-pills` for expanded card / alerts. */
  panelSlot: HTMLDivElement | null;
  /** Incremented whenever MainConversationDock opens one of its own panels so GoalTodoDock collapses. */
  supPanelOpenNonce: number;
  /** Closes any open MainConversationDock panel when GoalTodoDock expands. */
  onTodoExpand: () => void;
}

export interface GoalTodoDockProps {
  goalId: string | null | undefined;
  token?: string;
  hostId?: string | null;
  attentionOpenCount: number;
  canReply: boolean;
  writable?: boolean;
  activeTurn?: boolean;
  queuedCount?: number;
  refreshKey?: number;
  mergeSlot?: GoalTodoDockMergeSlot;
  onOpenTasks: () => void;
  onAutoSupervise?: (instruction: string) => Promise<void>;
  onChanged?: () => void;
}

export function GoalTodoDock({
  goalId,
  token,
  hostId,
  attentionOpenCount,
  canReply,
  writable,
  activeTurn = false,
  queuedCount = 0,
  refreshKey = 0,
  mergeSlot,
  onOpenTasks,
  onAutoSupervise,
  onChanged,
}: GoalTodoDockProps) {
  const canMutate = writable ?? canReply;
  // Never expose raw token in DOM/attributes; keep scope identity in memory via refs/effects only.
  const scopeIdentity = `${hostId ?? ''}\0${goalId ?? ''}\0${token ?? ''}`;
  const [plan, setPlan] = useState<CoreTodoSupervisePlan | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [busyTodoId, setBusyTodoId] = useState<string | null>(null);
  const [supervising, setSupervising] = useState(false);
  const [sentSignature, setSentSignature] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [localRefresh, setLocalRefresh] = useState(0);

  const scopeRef = useRef(scopeIdentity);
  scopeRef.current = scopeIdentity;
  const fetchGenRef = useRef(0);
  const hasLoadedRef = useRef(false);
  const actionGenRef = useRef(0);
  const actionAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const prevRefreshRef = useRef({ refreshKey, localRefresh, expanded });
  const prevSupPanelNonceRef = useRef<number | null>(mergeSlot?.supPanelOpenNonce ?? null);

  useEffect(() => {
    const nextNonce = mergeSlot?.supPanelOpenNonce ?? null;
    if (nextNonce === null) {
      prevSupPanelNonceRef.current = null;
      return;
    }
    if (prevSupPanelNonceRef.current !== null && nextNonce > prevSupPanelNonceRef.current) {
      setExpanded(false);
    }
    prevSupPanelNonceRef.current = nextNonce;
  }, [mergeSlot?.supPanelOpenNonce]);

  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => {
      if (mountedRef.current) setNotice(null);
    }, NOTICE_AUTO_DISMISS_MS);
    if (typeof timer === 'object' && timer !== null && 'unref' in timer && typeof (timer as { unref?: unknown }).unref === 'function') {
      (timer as { unref: () => void }).unref();
    }
    return () => clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      actionAbortRef.current?.abort();
      actionAbortRef.current = null;
    };
  }, []);

  // Reset all transient state whenever the bound Goal, host, or credential changes.
  useEffect(() => {
    fetchGenRef.current += 1;
    actionGenRef.current += 1;
    hasLoadedRef.current = false;
    prevRefreshRef.current = { refreshKey: 0, localRefresh: 0, expanded: false };
    actionAbortRef.current?.abort();
    actionAbortRef.current = null;
    setPlan(null);
    setLoading(false);
    setLoadError(null);
    setExpanded(false);
    setBusyTodoId(null);
    setSupervising(false);
    setSentSignature(null);
    setActionError(null);
    setNotice(null);
    setLocalRefresh(0);
  }, [scopeIdentity]);

  // Clear stale plan once Core confirms 0 open items while collapsed, without wiping an active loadError.
  useEffect(() => {
    if (attentionOpenCount === 0 && !expanded && localRefresh === 0 && refreshKey === 0 && !loadError) {
      hasLoadedRef.current = false;
      setPlan(null);
      setLoading(false);
    }
  }, [attentionOpenCount, expanded, localRefresh, refreshKey, loadError]);

  // Fetch the Goal-scoped Core supervision plan only when needed (never full status.json, never on quiet 0-todo Goals).
  const shouldFetch = Boolean(goalId) && (attentionOpenCount > 0 || expanded || localRefresh > 0 || refreshKey > 0);
  useEffect(() => {
    if (!goalId || !shouldFetch) return;
    const prev = prevRefreshRef.current;
    const explicitRefresh = refreshKey !== prev.refreshKey
      || localRefresh !== prev.localRefresh
      || (expanded && !prev.expanded);
    prevRefreshRef.current = { refreshKey, localRefresh, expanded };

    const controller = new AbortController();
    const gen = ++fetchGenRef.current;
    const capturedScope = scopeIdentity;
    const delayMs = !expanded && hasLoadedRef.current && !explicitRefresh
      ? COLLAPSED_COUNT_DEBOUNCE_MS
      : 0;

    const runFetch = () => {
      if (!mountedRef.current || controller.signal.aborted || fetchGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      setLoading(true);
      setLoadError(null);
      void fetchGoalSupervisePlan(token, goalId, controller.signal, hostId)
        .then(result => {
          if (!mountedRef.current || controller.signal.aborted || fetchGenRef.current !== gen || scopeRef.current !== capturedScope) return;
          hasLoadedRef.current = true;
          setPlan(result);
          setLoadError(null);
          if (attentionOpenCount === 0 && result.openCount === 0) {
            setExpanded(false);
            setLocalRefresh(0);
          }
        })
        .catch(cause => {
          if (!mountedRef.current || controller.signal.aborted || fetchGenRef.current !== gen || scopeRef.current !== capturedScope) return;
          if (cause instanceof DOMException && cause.name === 'AbortError') return;
          setLoadError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.todoDock.loadError'));
          if (attentionOpenCount === 0) {
            setLocalRefresh(0);
          }
        })
        .finally(() => {
          if (mountedRef.current && fetchGenRef.current === gen && scopeRef.current === capturedScope) {
            setLoading(false);
          }
        });
    };

    if (delayMs > 0) {
      const timer = setTimeout(runFetch, delayMs);
      return () => {
        clearTimeout(timer);
        controller.abort();
      };
    }
    runFetch();
    return () => controller.abort();
  }, [goalId, token, hostId, scopeIdentity, shouldFetch, attentionOpenCount, refreshKey, localRefresh, expanded]);

  const safeFallbackCount = Number.isFinite(attentionOpenCount) ? Math.max(0, Math.floor(attentionOpenCount)) : 0;
  const openCount = plan ? plan.openCount : safeFallbackCount;
  const blockingCount = plan ? plan.blockingCount : 0;
  const items = plan?.items ?? [];
  const hiddenOpenCount = plan ? Math.max(0, plan.openCount - plan.items.length) : safeFallbackCount;
  const directResolveIds = plan?.directResolveIds ?? [];
  const agentSuperviseIds = plan?.agentSuperviseIds ?? [];

  const visibleError = actionError ?? loadError;
  if (!goalId || (openCount === 0 && !visibleError && !notice)) {
    return null;
  }

  const canDirect = canMutate && directResolveIds.length > 0;
  const canAgentSupervise = canReply && Boolean(onAutoSupervise) && agentSuperviseIds.length > 0;
  const canSupervise = canDirect || canAgentSupervise;
  const actionableCount = (canDirect ? directResolveIds.length : 0) + (canAgentSupervise ? agentSuperviseIds.length : 0);
  const busy = busyTodoId !== null || supervising;
  const planSignature = plan && canAgentSupervise ? supervisePlanSignature(plan, agentSuperviseIds) : null;
  const alreadySent = Boolean(canAgentSupervise && planSignature && sentSignature === planSignature);
  const superviseBlocked = busy || activeTurn || alreadySent;
  const subdued = !expanded && (activeTurn || supervising || alreadySent);
  const mobileHidden = !expanded && !visibleError && !notice && (activeTurn || queuedCount > 0);
  const superviseState = supervising
    ? 'sending'
    : activeTurn
      ? 'turn-active'
      : alreadySent
        ? 'queued'
        : 'ready';
  const superviseLabel = (expandedView: boolean) => {
    if (supervising) return t('loopx.todoDock.supervising');
    if (activeTurn) return t('loopx.todoDock.superviseRunning');
    if (alreadySent) return t('loopx.todoDock.superviseQueued');
    return expandedView
      ? t('loopx.todoDock.superviseAction', actionableCount)
      : t('loopx.todoDock.superviseShortCount', actionableCount);
  };

  async function resolveQuickActorAgent(item: CoreTodoSupervisePlanItem, signal: AbortSignal): Promise<string> {
    const isGate = isNormalizedUserGateClass(item.taskClass);
    const preferred = isGate ? (item.blocksAgent ?? item.boundAgent) : (item.boundAgent ?? item.blocksAgent);
    if (preferred) return preferred;
    if (!goalId) return '';
    try {
      const snapshot = await fetchGoalTasks(token, goalId, signal, hostId);
      return defaultTodoActorAgent(
        {
          role: 'user',
          taskClass: item.taskClass,
          boundAgent: item.boundAgent,
          blocksAgent: item.blocksAgent,
        },
        knownAgents(snapshot),
        snapshot.registeredAgents !== undefined,
      );
    } catch {
      return '';
    }
  }

  async function handleQuickResolve(item: CoreTodoSupervisePlanItem) {
    if (!goalId || !canMutate || busy) return;
    const isGate = isNormalizedUserGateClass(item.taskClass);
    const preferredAgent = isGate ? (item.blocksAgent ?? item.boundAgent) : (item.boundAgent ?? item.blocksAgent);
    const controller = new AbortController();
    actionAbortRef.current?.abort();
    actionAbortRef.current = controller;
    const gen = ++actionGenRef.current;
    const capturedScope = scopeIdentity;
    setBusyTodoId(item.todoId);
    setActionError(null);
    setNotice(null);
    try {
      const agentId = preferredAgent ?? await resolveQuickActorAgent(item, controller.signal);
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      const result = await executeTodoMutationOneClick(token, {
        goalId,
        todoId: item.todoId,
        role: 'user',
        taskClass: item.taskClass,
        kind: isGate ? 'resolve' : 'complete',
        ...(isGate ? { decision: 'approve' as const } : {}),
        ...(agentId ? { agentId } : {}),
        summary: `${isGate ? 'Approve' : 'Complete'} ${item.todoId}`,
      }, controller.signal, hostId);
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      if (result.stale) {
        setActionError(t('loopx.todoDock.actionStale'));
        setLocalRefresh(n => n + 1);
        return;
      }
      if (result.error || result.status === 'failed' || result.status === 'gated') {
        const detail = result.error ?? result.gate?.summary ?? t('loopx.todoDock.actionFailed');
        setActionError(detail);
        return;
      }
      setNotice(t('loopx.todoDock.actionDone', item.title));
      setLocalRefresh(n => n + 1);
      onChanged?.();
    } catch (cause) {
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      if (cause instanceof DOMException && cause.name === 'AbortError') return;
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') return;
      if (cause instanceof TodoApiError) {
        const detail = cause.gate?.summary ? `${cause.message} — ${cause.gate.summary}` : cause.message;
        setActionError(detail || t('loopx.todoDock.actionFailed'));
      } else {
        setActionError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.todoDock.actionFailed'));
      }
    } finally {
      if (actionAbortRef.current === controller) actionAbortRef.current = null;
      if (mountedRef.current && actionGenRef.current === gen && scopeRef.current === capturedScope) {
        setBusyTodoId(null);
      }
    }
  }

  async function handleAutoSupervise() {
    if (!goalId || !plan || !canSupervise || superviseBlocked) return;
    const gen = ++actionGenRef.current;
    const capturedScope = scopeIdentity;
    setSupervising(true);
    setActionError(null);
    setNotice(null);
    let directDoneCount = 0;
    let remainingIds: string[] = canAgentSupervise ? [...plan.agentSuperviseIds] : [];
    const controller = new AbortController();
    actionAbortRef.current?.abort();
    actionAbortRef.current = controller;
    let postedDirect = false;
    try {
      if (canDirect) {
        postedDirect = true;
        const receipt = await executeGoalSuperviseCore(token, goalId, controller.signal, hostId);
        if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
        directDoneCount = receipt.completedTodoIds.length;
        if (!receipt.ok || receipt.failedTodos.length > 0) {
          const detail = receipt.failedTodos.map(f => `${f.todoId}: ${f.error}`).join('; ');
          setActionError(detail || t('loopx.todoDock.superviseDirectPartial', directDoneCount, receipt.failedTodos.length));
          if (directDoneCount > 0) {
            setLocalRefresh(n => n + 1);
            onChanged?.();
          }
          return;
        }
        const planAgentSet = new Set(plan.agentSuperviseIds);
        remainingIds = canAgentSupervise
          ? receipt.agentSuperviseIds.filter(id => planAgentSet.has(id))
          : [];
      }

      if (canAgentSupervise && onAutoSupervise && remainingIds.length > 0) {
        const instruction = buildAutoSuperviseInstruction(plan, locale(), remainingIds);
        if (instruction) {
          const sentSig = supervisePlanSignature(plan, remainingIds);
          await onAutoSupervise(instruction);
          if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
          setSentSignature(sentSig);
          setExpanded(false);
          setNotice(
            directDoneCount > 0
              ? t('loopx.todoDock.superviseMixedDone', directDoneCount, remainingIds.length)
              : t('loopx.todoDock.superviseSent', remainingIds.length),
          );
          setLocalRefresh(n => n + 1);
          onChanged?.();
          return;
        }
      }

      if (directDoneCount > 0) {
        setExpanded(false);
        setNotice(t('loopx.todoDock.superviseDirectDone', directDoneCount));
        setLocalRefresh(n => n + 1);
        onChanged?.();
      }
    } catch (cause) {
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      const isAbort = cause instanceof DOMException && cause.name === 'AbortError';
      if (directDoneCount > 0 || (isAbort && postedDirect)) {
        setLocalRefresh(n => n + 1);
        onChanged?.();
      }
      if (isAbort) {
        if (postedDirect) {
          const failedRemaining = Math.max(0, directResolveIds.length - directDoneCount);
          setActionError(
            directDoneCount > 0 && failedRemaining > 0
              ? t('loopx.todoDock.superviseDirectPartial', directDoneCount, failedRemaining)
              : t('loopx.todoDock.superviseAborted'),
          );
        }
        return;
      }
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') return;
      setActionError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.todoDock.superviseError'));
    } finally {
      if (actionAbortRef.current === controller) actionAbortRef.current = null;
      if (mountedRef.current && actionGenRef.current === gen && scopeRef.current === capturedScope) {
        setSupervising(false);
      }
    }
  }

  const badgeLabel = openCount > 9 ? '9+' : String(openCount);
  const topTitle = items[0]?.title ?? null;
  const merged = Boolean(
    mergeSlot
    && goalId
    && mergeSlot.goalId === goalId
    && mergeSlot.pillsSlot
    && mergeSlot.panelSlot,
  );
  const toggleExpanded = () => {
    setExpanded(prev => {
      const next = !prev;
      if (next) mergeSlot?.onTodoExpand();
      return next;
    });
  };

  // Quiet notice/error bar after the last open todo is resolved.
  if (openCount === 0) {
    const quietFeedback = (
      <section
        className={`goal-todo-dock is-quiet-feedback${merged ? ' is-merged-panel' : ''}`}
        data-testid="goal-todo-dock"
        data-merged={merged ? 'true' : undefined}
        aria-label={t('loopx.todoDock.ariaLabel')}
      >
        <div className="goal-todo-dock-bar">
          <span className={visibleError ? 'goal-todo-dock-feedback is-error' : 'goal-todo-dock-feedback'} role={visibleError ? 'alert' : 'status'}>
            {visibleError ?? notice}
          </span>
          <button
            type="button"
            className="goal-todo-dock-icon-btn"
            aria-label={t('loopx.todoDock.dismiss')}
            onClick={() => { setActionError(null); setLoadError(null); setNotice(null); }}
          >
            <IconClose size={13} />
          </button>
        </div>
      </section>
    );
    return merged && mergeSlot?.panelSlot ? createPortal(quietFeedback, mergeSlot.panelSlot) : quietFeedback;
  }

  const alertStrip = (visibleError || notice) ? (
    <div
      className={`goal-todo-dock-alert${visibleError ? ' is-error' : ''}`}
      role={visibleError ? 'alert' : 'status'}
      data-testid="goal-todo-dock-feedback"
    >
      {visibleError && <IconAlertTriangle size={13} />}
      <span>{visibleError ?? notice}</span>
      <button
        type="button"
        className="goal-todo-dock-icon-btn"
        aria-label={t('loopx.todoDock.dismiss')}
        onClick={() => { setActionError(null); setLoadError(null); setNotice(null); }}
      >
        <IconClose size={12} />
      </button>
    </div>
  ) : null;

  const checklistBody = expanded ? (
    <div className="goal-todo-dock-body" data-testid="goal-todo-dock-checklist">
      {loading && !plan ? (
        <p className="goal-todo-dock-empty" role="status">{t('common.loading')}</p>
      ) : loadError && !plan ? (
        <div className="goal-todo-dock-load-error" data-testid="goal-todo-dock-load-error">
          <p className="goal-todo-dock-empty">{t('loopx.todoDock.loadError')}</p>
          <button
            type="button"
            className="goal-todo-dock-ghost"
            data-testid="goal-todo-dock-retry-btn"
            onClick={() => setLocalRefresh(n => n + 1)}
          >
            {t('common.retry')}
          </button>
        </div>
      ) : items.length === 0 ? (
        <p className="goal-todo-dock-empty">{t('loopx.todoDock.emptyList')}</p>
      ) : (
        <ul className="goal-todo-dock-list">
          {items.map(item => {
            const isGate = isNormalizedUserGateClass(item.taskClass);
            const isHold = item.lane === 'hard_gate_hold';
            const isDirect = item.lane === 'direct_typed_resolve';
            const isDeferred = item.lane === 'deferred_or_blocked';
            const isRowBusy = busyTodoId === item.todoId;
            const laneClass = isHold ? 'is-hold' : isDirect ? 'is-direct' : isDeferred ? 'is-deferred' : 'is-auto';
            const laneLabel = isHold
              ? t('loopx.todoDock.laneHold')
              : isDirect
                ? t('loopx.todoDock.laneDirect')
                : isDeferred
                  ? t('loopx.todoDock.laneDeferred')
                  : t('loopx.todoDock.laneAuto');
            return (
              <li
                key={item.todoId}
                className={`goal-todo-dock-row${isHold ? ' is-hold' : isDirect ? ' is-direct' : isDeferred ? ' is-deferred' : ''}`}
                data-testid={`goal-todo-dock-row-${item.todoId}`}
                data-lane={item.lane}
              >
                <div className="goal-todo-dock-row-main">
                  <span className="goal-todo-dock-row-title">{item.title}</span>
                  <div className="goal-todo-dock-row-meta">
                    {item.priority && (
                      <span className="goal-todo-dock-tag is-priority">{item.priority}</span>
                    )}
                    {item.blocking && (
                      <span className="goal-todo-dock-tag is-blocking">{t('loopx.todoDock.blockingTag')}</span>
                    )}
                    <span className={`goal-todo-dock-tag ${laneClass}`}>
                      {isHold && <IconShieldAlert size={11} />}
                      <span>{laneLabel}</span>
                    </span>
                  </div>
                </div>
                {canMutate && (
                  <button
                    type="button"
                    className="goal-todo-dock-row-action"
                    data-testid={`goal-todo-dock-action-${item.todoId}`}
                    disabled={busy}
                    aria-busy={isRowBusy}
                    onClick={() => void handleQuickResolve(item)}
                  >
                    {isGate ? t('loopx.todoDock.approve') : t('loopx.todoDock.complete')}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {!(loadError && !plan) && hiddenOpenCount > 0 && (
        <button
          type="button"
          className="goal-todo-dock-hidden-link"
          data-testid="goal-todo-dock-hidden-link"
          onClick={onOpenTasks}
        >
          {t('loopx.todoDock.hiddenMore', hiddenOpenCount)}
        </button>
      )}

      <footer className="goal-todo-dock-footer">
        <div className="goal-todo-dock-footer-actions">
          <button
            type="button"
            className="goal-todo-dock-ghost"
            data-testid="goal-todo-dock-open-all"
            onClick={onOpenTasks}
          >
            {t('loopx.todoDock.openAllTasks')}
          </button>
          {canSupervise && (
            <button
              type="button"
              className="goal-todo-dock-primary"
              data-testid="goal-todo-dock-supervise-footer-btn"
              data-supervise-state={superviseState}
              title={t('loopx.todoDock.guardrail')}
              disabled={superviseBlocked}
              aria-busy={supervising}
              onClick={() => void handleAutoSupervise()}
            >
              {superviseLabel(true)}
            </button>
          )}
        </div>
      </footer>
    </div>
  ) : null;

  if (merged && mergeSlot?.pillsSlot && mergeSlot?.panelSlot) {
    const mergedPills = openCount > 0 ? (
      <>
        <button
          type="button"
          role="tab"
          aria-selected={expanded}
          aria-expanded={expanded}
          className={`wb-sup-pill is-todo${expanded ? ' is-active' : ''}${subdued ? ' is-subdued' : ''}${mobileHidden ? ' is-mobile-hidden' : ''}`}
          data-testid="goal-todo-dock-toggle"
          data-merged="true"
          data-mobile-hidden={mobileHidden ? 'true' : 'false'}
          onClick={toggleExpanded}
        >
          <span className="wb-sup-todo-dot" aria-hidden="true" />
          <span>{t('loopx.todoDock.summary', openCount)}</span>
          <IconChevron size={11} open={expanded} />
        </button>
        {!expanded && canSupervise && (
          <button
            type="button"
            className={`wb-sup-pill is-todo-supervise${superviseBlocked ? ' is-subdued-status' : ''}${mobileHidden ? ' is-mobile-hidden' : ''}`}
            data-testid="goal-todo-dock-supervise-btn"
            data-merged="true"
            data-supervise-state={superviseState}
            data-mobile-hidden={mobileHidden ? 'true' : 'false'}
            title={t('loopx.todoDock.guardrail')}
            disabled={superviseBlocked}
            aria-busy={supervising}
            onClick={() => void handleAutoSupervise()}
          >
            {superviseLabel(false)}
          </button>
        )}
      </>
    ) : null;

    const mergedPanel = (expanded || alertStrip) ? (
      <section
        className={`goal-todo-dock is-merged-panel${expanded ? ' is-expanded' : ''}${subdued ? ' is-subdued' : ''}`}
        data-testid="goal-todo-dock"
        data-merged="true"
        data-expanded={expanded ? 'true' : 'false'}
        data-subdued={subdued ? 'true' : 'false'}
        aria-label={t('loopx.todoDock.ariaLabel')}
      >
        {expanded && (
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">
              {t('loopx.todoDock.summary', openCount)}
              {blockingCount > 0 && (
                <span className="goal-todo-dock-blocking-summary">{t('loopx.todoDock.blockingCount', blockingCount)}</span>
              )}
            </span>
            <div className="wb-sup-head-actions">
              <button
                type="button"
                className="wb-sup-close"
                data-testid="goal-todo-dock-expand-btn"
                aria-label={t('loopx.todoDock.collapse')}
                onClick={() => setExpanded(false)}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>
        )}
        {alertStrip}
        {checklistBody}
      </section>
    ) : null;

    return (
      <>
        {mergedPills ? createPortal(mergedPills, mergeSlot.pillsSlot) : null}
        {mergedPanel ? createPortal(mergedPanel, mergeSlot.panelSlot) : null}
      </>
    );
  }

  return (
    <section
      className={`goal-todo-dock${expanded ? ' is-expanded' : ''}${subdued ? ' is-subdued' : ''}${mobileHidden ? ' is-mobile-hidden' : ''}`}
      data-testid="goal-todo-dock"
      data-expanded={expanded ? 'true' : 'false'}
      data-subdued={subdued ? 'true' : 'false'}
      data-mobile-hidden={mobileHidden ? 'true' : 'false'}
      aria-label={t('loopx.todoDock.ariaLabel')}
    >
      <div className="goal-todo-dock-bar">
        <button
          type="button"
          className="goal-todo-dock-trigger"
          data-testid="goal-todo-dock-toggle"
          aria-expanded={expanded}
          onClick={toggleExpanded}
        >
          <span className="goal-todo-dock-count" aria-hidden="true">{badgeLabel}</span>
          <span className="goal-todo-dock-summary">{t('loopx.todoDock.summary', openCount)}</span>
          {!expanded && !subdued && topTitle && (
            <span className="goal-todo-dock-preview" title={topTitle}>{topTitle}</span>
          )}
          {expanded && blockingCount > 0 && (
            <span className="goal-todo-dock-blocking-summary">{t('loopx.todoDock.blockingCount', blockingCount)}</span>
          )}
        </button>

        <div className="goal-todo-dock-head-actions">
          {!expanded && canSupervise && (
            <button
              type="button"
              className={`goal-todo-dock-primary${superviseBlocked ? ' is-subdued-status' : ''}`}
              data-testid="goal-todo-dock-supervise-btn"
              data-supervise-state={superviseState}
              title={t('loopx.todoDock.guardrail')}
              disabled={superviseBlocked}
              aria-busy={supervising}
              onClick={() => void handleAutoSupervise()}
            >
              {superviseLabel(false)}
            </button>
          )}
          <button
            type="button"
            className={expanded ? 'goal-todo-dock-ghost' : 'goal-todo-dock-chevron-btn'}
            data-testid="goal-todo-dock-expand-btn"
            aria-expanded={expanded}
            aria-label={expanded ? t('loopx.todoDock.collapse') : t('loopx.todoDock.view')}
            onClick={toggleExpanded}
          >
            {expanded && <span>{t('loopx.todoDock.collapse')}</span>}
            <IconChevron size={12} open={expanded} />
          </button>
        </div>
      </div>

      {alertStrip}
      {checklistBody}
    </section>
  );
}
