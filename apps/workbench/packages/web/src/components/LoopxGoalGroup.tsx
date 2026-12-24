import { useEffect, useRef, useState } from 'react';
import {
  readAcceptance,
  resolveAcceptanceTreeView,
  resolveTreeOwnerGate,
  runGoalAcceptanceTree,
  type AcceptanceTreeView,
} from '../loopx/acceptance';
import {
  activateGoalAutoContinue,
  coreAutoContinueUpgrade,
  fetchGoalBar,
  goalOf,
  LoopxError,
  type GoalAgentCapability,
  type GoalBarRead,
} from '../loopx/launch';
import { goalDisplayTitle, goalStatusInfo, goalTodoProgress, hasMeaningfulGoalProgress, selectGoalSummary } from '../loopx/goal-summary';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import type { Thread } from '../api';
import { t } from '../i18n';
import { Dialog } from './Dialog';
import { AcceptanceTreeAdaptiveCard } from './GoalAcceptance';
import {
  mergeOverviewLiveTreeSnapshot,
  reconcileOverviewAcceptanceTree,
  type OverviewLiveTreeSnapshot,
} from './GoalDetails';
import { GoalLifecycle } from './GoalLifecycle';
import { IconCrab, IconPanelRight } from './icons';

/**
 * The current Goal summary inside the overview panel: clean two-line title, compact semantic
 * status pill, deduplicated next-step hint, hairline todo progress meter, adaptive first-screen
 * `AcceptanceTree` card (only when configured; silent on `{}` legacy Goals), and one-click
 * drilldown controls into full Goal details, Acceptance, or Research comparison.
 */
export function LoopxGoalGroup({
  token,
  thread,
  goal,
  attention,
  onChanged,
  detailOpen = false,
  onOpenDetail,
  onOpenSection,
  prefetchedTree,
  onLiveTreeResolved,
  writable = true,
  ownerView = false,
  goalCaps,
  onActivateUncertain,
}: {
  token: string | undefined;
  thread: Thread;
  goal?: LoopxGoal;
  attention?: LoopxAttention;
  onChanged: () => void;
  /** Whether the right-side Goal detail sidebar is currently open for this Goal. */
  detailOpen?: boolean;
  /** Opens (or toggles) the right-side Goal detail sidebar. */
  onOpenDetail?: () => void;
  /** Opens the right-side Goal detail sidebar directly on a targeted section (`acceptance` or `research`). */
  onOpenSection?: (section: 'acceptance' | 'research') => void;
  /** Optional prefetched live `AcceptanceTreeView` resolved by parent first-screen probe. */
  prefetchedTree?: AcceptanceTreeView | null;
  /** Reports live `AcceptanceTreeView` readback so parent desktop dock open-state stays synchronized. */
  onLiveTreeResolved?: (goalId: string, tree: AcceptanceTreeView | null) => void;
  /** False for read-only link sessions; hides AcceptanceTree owner-gate and run-tree write buttons. */
  writable?: boolean;
  /** True only for a permanent local-owner session. */
  ownerView?: boolean;
  /** Daemon-reported Goal agent capabilities. */
  goalCaps?: readonly GoalAgentCapability[];
  /** Optional hook to surface uncertain managed launch activation in the conversation banner. */
  onActivateUncertain?: (message: string) => void;
}) {
  const info = thread.loopxInfo;
  const goalId = info?.goalId ?? '';
  const binding = goalOf(thread);
  const bound = Boolean(binding);
  const [read, setRead] = useState<GoalBarRead | null>(null);
  const [revision, setRevision] = useState(0);
  const [liveTree, setLiveTree] = useState<OverviewLiveTreeSnapshot | null>(null);
  const [gateBusy, setGateBusy] = useState(false);
  const [treeRunning, setTreeRunning] = useState(false);
  const [gateError, setGateError] = useState('');
  const gateFlight = useRef(false);
  const scope = `${token ?? ''}\0${thread.id}\0${goalId}`;
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const onLiveTreeResolvedRef = useRef(onLiveTreeResolved);
  onLiveTreeResolvedRef.current = onLiveTreeResolved;
  const [activating, setActivating] = useState(false);
  const [confirmReviewed, setConfirmReviewed] = useState<string | null>(null);
  const [activateError, setActivateError] = useState<string | null>(null);
  const [activateNotice, setActivateNotice] = useState<string | null>(null);
  const activatingRef = useRef(false);
  const activeThreadRef = useRef<string | null>(thread.id);
  activeThreadRef.current = thread.id;

  const parentContract = goalId && goal?.acceptance?.goalId === goalId ? goal.acceptance.contract : null;
  const parentNativeRevision = parentContract?.acceptanceTree?.revision ?? null;
  const parentNativeRevisionRef = useRef<number | null>(parentNativeRevision);
  parentNativeRevisionRef.current = parentNativeRevision;
  const parentTree = parentContract ? resolveAcceptanceTreeView(parentContract) : null;
  const hasParentNativeTree = Boolean(parentContract?.acceptanceTree);

  useEffect(() => {
    gateFlight.current = false;
    setGateBusy(false);
    setTreeRunning(false);
    setGateError('');
    setLiveTree(null);
  }, [scope]);

  useEffect(() => {
    if (!goalId || !prefetchedTree) return;
    setLiveTree(prev =>
      mergeOverviewLiveTreeSnapshot(prev, goalId, prefetchedTree, {
        floorRevision: parentNativeRevisionRef.current,
      }),
    );
  }, [goalId, prefetchedTree]);

  useEffect(() => {
    if (!liveTree) return;
    if (liveTree.goalId !== goalId || (parentNativeRevision !== null && parentNativeRevision >= liveTree.tree.revision)) {
      setLiveTree(null);
    }
  }, [goalId, liveTree, parentNativeRevision]);
  // Reset per-thread activation state on thread switch and clear active ref on unmount.
  useEffect(() => {
    activatingRef.current = false;
    setActivating(false);
    setConfirmReviewed(null);
    setActivateError(null);
    setActivateNotice(null);
    return () => { activeThreadRef.current = null; };
  }, [thread.id]);
  // A scoped effect rejects late reads from a previous conversation or lifecycle refresh.
  useEffect(() => {
    setRead(null);
    if (!info || info.missing || !bound) return;
    let active = true;
    const load = () => {
      void fetchGoalBar(token, thread.id, revision > 0).then(
        (next) => { if (active) setRead(next); },
        () => { if (active) setRead({ binding: goalOf(thread)!, state: null, freshness: 'unavailable', observedAt: '' }); },
      );
    };
    load();
    const timer = setInterval(load, 20000);
    return () => { active = false; clearInterval(timer); };
  }, [thread.id, token, info?.goalId, info?.missing, bound, revision]);

  // Snapshot identity is an output of the read. Only initial availability
  // and explicit refresh events should affect whether a request is needed.
  const needsRead = revision > 0 || (!hasParentNativeTree && prefetchedTree === undefined);
  useEffect(() => {
    if (!token || !goalId || info?.missing || !bound || !needsRead) return;
    let active = true;
    const controller = new AbortController();
    const targetGoalId = goalId;
    const targetScope = scopeRef.current;
    void readAcceptance(token, targetGoalId, controller.signal)
      .then(readback => {
        if (!active || controller.signal.aborted || scopeRef.current !== targetScope) return;
        const fallbackView = readback.contract ? resolveAcceptanceTreeView(readback.contract) : null;
        setLiveTree(prev =>
          mergeOverviewLiveTreeSnapshot(prev, targetGoalId, fallbackView, {
            allowClear: true,
            floorRevision: parentNativeRevisionRef.current,
          }),
        );
        onLiveTreeResolvedRef.current?.(targetGoalId, fallbackView);
      })
      .catch(() => {});
    return () => {
      active = false;
      controller.abort();
    };
  }, [token, goalId, info?.missing, bound, needsRead, revision, scope]);

  const wasRunning = useRef({ id: thread.id, running: thread.status === 'running' });
  useEffect(() => {
    if (wasRunning.current.id === thread.id && wasRunning.current.running && thread.status !== 'running' && bound && !info?.missing) {
      setRevision((value) => value + 1);
    }
    wasRunning.current = { id: thread.id, running: thread.status === 'running' };
  }, [thread.id, thread.status, bound, info?.missing]);
  if (!info?.goalId) return null;

  const state = read?.state ?? null;
  const title = goal?.title ?? (state && state.title !== info.goalId ? state.title : info.goalTitle);
  const statusBadge = goalStatusInfo({
    missing: info.missing,
    goal,
    state,
    attention,
    freshness: read?.freshness ?? null,
  });
  const hint = selectGoalSummary(title, [goal?.latestOutcome, state?.summary, attention?.topTodo?.text, attention?.nextAction]);
  const progress = goalTodoProgress(state, attention);
  const cardTree = reconcileOverviewAcceptanceTree(info.goalId, parentTree, parentNativeRevision, liveTree);
  const canWriteAcceptance = Boolean(writable && token && goal?.activationState !== 'stopped' && goal?.activationState !== 'archived');
  const changed = () => { setRevision((value) => value + 1); onChanged(); };

  const handleOwnerGate = async (decision: 'approve' | 'reject') => {
    if (gateFlight.current || !canWriteAcceptance || !cardTree?.pendingOwnerGate || !token) return;
    const targetGoalId = info.goalId;
    const targetScope = scopeRef.current;
    const expectedGateId = cardTree.pendingOwnerGate.gateId;
    gateFlight.current = true;
    setGateBusy(true);
    setGateError('');
    try {
      const readback = await readAcceptance(token, targetGoalId);
      if (scopeRef.current !== targetScope) return;
      const liveGateId = readback.contract?.acceptanceTree?.pendingOwnerGate?.gateId ?? null;
      if (liveGateId !== expectedGateId) {
        if (readback.contract?.acceptanceTree) {
          setLiveTree(prev =>
            mergeOverviewLiveTreeSnapshot(prev, targetGoalId, readback.contract!.acceptanceTree!, {
              floorRevision: parentNativeRevisionRef.current,
            }),
          );
          onLiveTreeResolvedRef.current?.(targetGoalId, readback.contract.acceptanceTree);
        }
        throw new Error('stale_owner_gate');
      }
      const resolved = await resolveTreeOwnerGate(token, targetGoalId, decision, readback.providerRevision);
      if (scopeRef.current !== targetScope) return;
      const nextTree = resolved.contract?.acceptanceTree ?? null;
      if (nextTree) {
        setLiveTree(prev =>
          mergeOverviewLiveTreeSnapshot(prev, targetGoalId, nextTree, {
            floorRevision: parentNativeRevisionRef.current,
          }),
        );
        onLiveTreeResolvedRef.current?.(targetGoalId, nextTree);
      }
      changed();
    } catch {
      if (scopeRef.current === targetScope) setGateError(t('loopx.accept.unconfirmed'));
    } finally {
      if (scopeRef.current === targetScope) {
        gateFlight.current = false;
        setGateBusy(false);
      }
    }
  };

  const handleRunTree = async () => {
    if (gateFlight.current || !canWriteAcceptance || !cardTree || !token) return;
    const targetGoalId = info.goalId;
    const targetScope = scopeRef.current;
    gateFlight.current = true;
    setTreeRunning(true);
    setGateError('');
    try {
      const readback = await readAcceptance(token, targetGoalId);
      if (scopeRef.current !== targetScope) return;
      const ran = await runGoalAcceptanceTree(token, targetGoalId, readback.providerRevision, { run_mounted_packs: true });
      if (scopeRef.current !== targetScope) return;
      const nextTree = ran.contract?.acceptanceTree ?? null;
      if (nextTree) {
        setLiveTree(prev =>
          mergeOverviewLiveTreeSnapshot(prev, targetGoalId, nextTree, {
            floorRevision: parentNativeRevisionRef.current,
          }),
        );
        onLiveTreeResolvedRef.current?.(targetGoalId, nextTree);
      }
      changed();
    } catch {
      if (scopeRef.current === targetScope) setGateError(t('loopx.accept.unconfirmed'));
    } finally {
      if (scopeRef.current === targetScope) {
        gateFlight.current = false;
        setTreeRunning(false);
      }
    }
  };
  const upgrade = info.missing
    ? null
    : coreAutoContinueUpgrade(binding, thread.agent, goal?.activationState, goalCaps, ownerView);
  const activateBusy = thread.status === 'running' || activating;

  const runActivate = async (unrestrictedExecutor?: string) => {
    if (activatingRef.current) return;
    const targetThreadId = thread.id;
    activatingRef.current = true;
    setActivating(true);
    setActivateError(null);
    setActivateNotice(null);
    try {
      const done = await activateGoalAutoContinue(
        token,
        targetThreadId,
        unrestrictedExecutor ? { unrestrictedExecutor } : {},
      );
      if (activeThreadRef.current !== targetThreadId) return;
      setConfirmReviewed(null);
      if (done.delivery === 'uncertain') {
        const notice = t('loopx.goal.checkManagedLaunch');
        setActivateNotice(notice);
        onActivateUncertain?.(notice);
      }
      changed();
    } catch (cause) {
      if (activeThreadRef.current !== targetThreadId) return;
      const msg = cause instanceof LoopxError
        ? cause.message
        : unrestrictedExecutor
          ? t('loopx.goal.checkManagedLaunch')
          : cause instanceof Error ? cause.message : String(cause);
      setActivateError(msg);
    } finally {
      if (activeThreadRef.current === targetThreadId) {
        activatingRef.current = false;
        setActivating(false);
      }
    }
  };

  return (
    <section className="overview-group open loopx-group" aria-label={t('loopx.panel.title')}>
      <div className="loopx-card">
        <div className="loopx-card-meta">
          <span className="loopx-card-eyebrow">
            <span className="loopx-card-mark"><IconCrab size={13} /></span>
            <span className="loopx-card-kind">{t('loopx.goal.goal')}</span>
          </span>
          {statusBadge && (
            <span
              className={`loopx-status-pill is-${statusBadge.tone}${statusBadge.live ? ' is-live' : ''}`}
              title={statusBadge.label}
            >
              <span className="loopx-status-dot" aria-hidden="true" />
              <span className="loopx-status-text">{statusBadge.label}</span>
            </span>
          )}
        </div>
        <strong className={`loopx-group-name${info.missing ? ' gone' : ''}`} title={title}>{title && goalDisplayTitle(title)}</strong>
        {!info.missing && (
          <div className="loopx-group-body">
            {hint && <div className="loopx-card-hint" title={hint}>{hint}</div>}
            {hasMeaningfulGoalProgress(progress) && (
              <div
                className="loopx-card-progress"
                aria-label={t('loopx.overview.todoProgress', progress.done, progress.total)}
              >
                <span className="loopx-card-progress-label">{t('loopx.panel.todos')}</span>
                <span className="loopx-card-progress-track" aria-hidden="true">
                  <span
                    className={`loopx-card-progress-fill${progress.percent >= 100 && progress.total > 0 ? ' is-complete' : ''}`}
                    style={{ width: `${progress.percent}%` }}
                  />
                </span>
                <span className="loopx-card-progress-count">{progress.done}/{progress.total}</span>
              </div>
            )}
            {cardTree && (
              <AcceptanceTreeAdaptiveCard
                tree={cardTree}
                compact
                writable={canWriteAcceptance}
                busy={gateBusy || treeRunning}
                onResolveOwnerGate={handleOwnerGate}
                onRunTree={handleRunTree}
              />
            )}
            {gateError && <p role="alert" className="goal-failure">{gateError}</p>}
            {bound && !read && !goal && <p className="loopx-group-note" role="status">{t('loopx.goal.reading')}</p>}
            {read?.freshness === 'unavailable' && <p className="loopx-group-note" role="status">{t('loopx.goal.stateUnavailable')}</p>}
            {activateNotice && <p className="loopx-group-note" role="status">{activateNotice}</p>}
            {activateError && !confirmReviewed && <p className="loopx-group-note goal-failure" role="alert">{activateError}</p>}
            <div className="overview-goal-actions loopx-card-actions">
              {goal && (goal.activationState === 'active' || goal.activationState === 'stopped') && (
                <GoalLifecycle token={token} goal={goal} onChanged={changed} />
              )}
              {cardTree && onOpenSection && (
                <button
                  type="button"
                  className="overview-more loopx-group-open"
                  data-testid="goal-overview-open-acceptance"
                  onClick={() => onOpenSection('acceptance')}
                >
                  <span>{t('loopx.accept.title')}</span>
                </button>
              )}
              {cardTree && cardTree.metrics.length > 0 && onOpenSection && (
                <button
                  type="button"
                  className="overview-more loopx-group-open"
                  data-testid="goal-overview-open-research"
                  onClick={() => onOpenSection('research')}
                >
                  <span>{t('loopx.tabResearch')}</span>
                </button>
              )}
              {upgrade && (
                <button
                  type="button"
                  className="tool-btn loopx-activate-continue"
                  data-testid="goal-activate-auto-continue"
                  disabled={activateBusy}
                  onClick={() => {
                    if (upgrade.kind === 'reviewed') {
                      setActivateError(null);
                      setActivateNotice(null);
                      setConfirmReviewed(upgrade.executorId);
                    } else {
                      void runActivate();
                    }
                  }}
                >
                  <span>{activating ? t('loopx.goal.activatingAutoContinue') : t('loopx.goal.activateAutoContinue')}</span>
                </button>
              )}
              <button
                type="button"
                className={`overview-more loopx-group-open${detailOpen ? ' is-open' : ''}`}
                data-testid="goal-overview-expand"
                aria-expanded={detailOpen}
                onClick={() => onOpenDetail?.()}
              >
                <IconPanelRight size={13} />
                <span>{t(detailOpen ? 'loopx.panel.closeGoal' : 'loopx.panel.openGoal')}</span>
              </button>
            </div>
          </div>
        )}
      </div>
      {confirmReviewed && (
        <Dialog
          title={t('loopx.goal.activateAutoContinue')}
          confirmLabel={activating ? t('loopx.goal.activatingAutoContinue') : t('loopx.goal.activateAutoContinue')}
          confirmDisabled={activateBusy}
          cancelDisabled={activating}
          onConfirm={() => void runActivate(confirmReviewed)}
          onCancel={() => { setConfirmReviewed(null); setActivateError(null); }}
        >
          <p className="dialog-message">{t('loopx.goal.activateReviewedWarning', binding?.managedAgentId ?? confirmReviewed)}</p>
          {activateError && <p className="goal-failure" role="alert">{activateError}</p>}
        </Dialog>
      )}
    </section>
  );
}
