import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { Api, StewardGovernanceTier, StewardLedgerItem, StewardLedgerSnapshot, Thread, Todo } from '../api';
import { formatDateTime, t } from '../i18n';
import { joinGoalConversation } from '../loopx/join';
import {
  fetchLarkBridgeSnapshot,
  isBridgeListenerLive,
  isStandardStewardMonitor,
  resolveAppSteward,
  resolveBoundStewardGoalId,
  summarizeStewardMonitorSchedule,
  type LarkBridgeSnapshot,
} from '../loopx/lark-bridge';
import { goalConversation, hasGoalConversations, type GoalRequest, type GoalSection } from '../loopx/goal-navigation';
import { selectGoalSummary } from '../loopx/goal-summary';
import { needsYouGoalIds, countHostTurnStates, resolveStewardMonitorGoal, type LoopxAttention, type LoopxGoal, type LoopxStatusFailure } from '../loopx/status';
import { executeTodoMutationOneClick, fetchGoalTasks, monitorTasks, TodoApiError, type Task } from '../loopx/tasks';
import { formatScopeFolderTail, redactRawPathsInText } from '../loopx/supervision';
import { GoalDetails } from './GoalDetails';
import { GoalLifecycle } from './GoalLifecycle';
import { formatMonitorRunReceipt } from './GoalTodoInspector';
import { MatterSignals } from './MatterSignals';
import { IconChevron, IconChevronRight, IconHand, IconPlay, IconRefresh, IconStop, IconCrab } from './icons';

type LedgerFilter = 'all' | StewardGovernanceTier;

function localFolderLabel(cwd: string): string {
  return formatScopeFolderTail(cwd) || cwd;
}

function effectiveTier(item: StewardLedgerItem): StewardGovernanceTier {
  if (item.governanceTier) return item.governanceTier;
  if (item.kind === 'core_goal' || item.goalId || item.promotedGoalId || item.linkedGoalId) return 'goal';
  if (item.task || item.taskId) return 'supervised';
  return 'observed';
}

function tierBadgeText(tier: StewardGovernanceTier): string {
  switch (tier) {
    case 'goal':
      return t('loopx.ledger.tier.goal');
    case 'supervised':
      return t('loopx.ledger.tier.supervised');
    case 'observed':
      return t('loopx.ledger.tier.observed');
  }
}

/** Optional delivery diagnostics never gate the conversation. A parent read
 * (including a pending or failed read) supersedes standalone discovery. */
export function useStewardBridge(token: string | undefined, goalCount: number, enabled: boolean) {
  const [result, setResult] = useState<{
    token: string | undefined; goalCount: number; snap: LarkBridgeSnapshot;
  } | null>(null);
  useEffect(() => {
    setResult(null);
    if (!enabled) return;
    const controller = new AbortController();
    void fetchLarkBridgeSnapshot(token, controller.signal).then(
      snap => { if (!controller.signal.aborted) setResult({ token, goalCount, snap }); },
      () => { /* Keep diagnostics unavailable without selecting another steward. */ },
    );
    return () => controller.abort();
  }, [enabled, token, goalCount]);
  return enabled && result && result.token === token && result.goalCount === goalCount ? result.snap : null;
}

export function hasStewardBridge(snap: LarkBridgeSnapshot | null): snap is LarkBridgeSnapshot {
  return !!snap && (snap.connections.length > 0 || snap.goalConnections.length > 0 || snap.stopRecoveries.length > 0);
}

/** The steward reads and manages Goals, supervised tasks, and local sessions in one unified ledger view. */
export function StewardOverview({
  workerReview,
  token,
  api,
  goals,
  attention,
  failure,
  loading,
  onChanged,
  onRetry,
  threads,
  onOpenThread,
  defaultAgent,
  pickDirectory,
  onOpenAll,
  onBrowseFiles,
  focusedGoal,
  ledger,
  bridgeSnap: parentBridgeSnap,
  stewardMonitorGoal: parentStewardMonitorGoal,
  onPeekSession,
  onOpenLarkBridge,
  onOpenStewardNotify,
  onOpenGoalDetail,
  activeGoalDetailId,
}: {
  workerReview?: { api: Api; matters: Todo[]; retry?: () => void };
  token: string | undefined;
  api?: Api;
  goals: LoopxGoal[];
  attention: LoopxAttention[];
  failure: LoopxStatusFailure | null;
  loading: boolean;
  onChanged: () => void;
  onRetry: () => void;
  threads: Thread[];
  onOpenThread: (threadId: string) => void;
  defaultAgent: string;
  pickDirectory?: () => Promise<string | null>;
  onOpenAll?: () => void;
  onBrowseFiles?: (threadId: string) => void;
  focusedGoal?: GoalRequest;
  ledger?: StewardLedgerSnapshot | null;
  bridgeSnap?: LarkBridgeSnapshot | null;
  stewardMonitorGoal?: LoopxGoal | null;
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  onOpenLarkBridge?: () => void;
  onOpenStewardNotify?: () => void;
  /** Opens full Goal details in the docked right sidebar instead of inline inside the 340px dock. */
  onOpenGoalDetail?: (goal: LoopxGoal, opts?: { section?: GoalSection | null; reportId?: string | null }) => void;
  activeGoalDetailId?: string | null;
}) {
  const [expandedGoalId, setExpandedGoalId] = useState(focusedGoal?.goalId ?? null);
  const [tierFilter, setTierFilter] = useState<LedgerFilter>('all');
  const [promotedMap, setPromotedMap] = useState<Record<string, { goalId: string; goalTitle: string }>>({});
  useEffect(() => { setExpandedGoalId(focusedGoal?.goalId ?? null); }, [focusedGoal]);
  const standalone = parentBridgeSnap === undefined && !failure && Boolean(api && onOpenLarkBridge);
  const localBridge = useStewardBridge(token, goals.length, standalone);
  const bridgeSnap = parentBridgeSnap === undefined ? localBridge : parentBridgeSnap;
  const boundGoal = parentBridgeSnap !== undefined || standalone ? resolveBoundStewardGoalId(bridgeSnap) : undefined;
  const stewardMonitorGoal = parentStewardMonitorGoal === undefined
    ? resolveStewardMonitorGoal(goals, boundGoal)
    : parentStewardMonitorGoal;

  const needsYou = needsYouGoalIds(attention);
  const stopped = goals.filter(goal => goal.activationState === 'stopped');
  const needs = goals.filter(goal => goal.activationState !== 'stopped' && needsYou.has(goal.goalId));
  const active = goals.filter(goal => goal.activationState === 'active' && !needsYou.has(goal.goalId));
  const unknown = goals.filter(goal => goal.activationState !== 'active' && goal.activationState !== 'stopped' && !needsYou.has(goal.goalId));

  const ledgerItems = ledger?.ledgerCapture === false ? [] : (ledger?.items ?? []);
  const coreGoalIds = new Set(goals.map(g => g.goalId));
  const ledgerCoreGoals = ledgerItems.filter(item => item.kind === 'core_goal' && (!item.goalId || !coreGoalIds.has(item.goalId)));

  const supervisedItems = ledgerItems.filter(item => {
    if (item.kind === 'core_goal' || item.phase === 'done_recent') return false;
    const taskId = item.taskId ?? item.task?.taskId ?? null;
    if (taskId && promotedMap[taskId]) return true;
    const tier = effectiveTier(item);
    return tier === 'supervised' || Boolean(item.promotedGoalId || item.supervisionFenced);
  });

  const observedItems = ledgerItems.filter(item => {
    if (item.kind === 'core_goal' || item.phase === 'done_recent') return false;
    const taskId = item.taskId ?? item.task?.taskId ?? null;
    if (taskId && promotedMap[taskId]) return false;
    const tier = effectiveTier(item);
    return tier === 'observed' && !item.goalId && !item.promotedGoalId && !item.linkedGoalId;
  });

  const promotedLocalTasks = supervisedItems.filter(item => {
    const taskId = item.taskId ?? item.task?.taskId ?? null;
    return Boolean(item.promotedGoalId || item.supervisionFenced || (taskId && promotedMap[taskId]));
  });
  const unpromotedSupervised = supervisedItems.filter(item => {
    const taskId = item.taskId ?? item.task?.taskId ?? null;
    return !item.promotedGoalId && !item.supervisionFenced && !(taskId && promotedMap[taskId]);
  });

  const localScanOff = ledger?.ledgerCapture !== false
    && ledger?.sourceHealth.localSessions.status === 'unavailable'
    && ledger?.sourceHealth.localSessions.reason === 'local_scan_disabled';
  const coreSourceHealth = ledger?.sources?.coreGoals ?? ledger?.sourceHealth.coreGoals;
  const coreSourceUnavailable = Boolean(
    failure ||
    (coreSourceHealth && coreSourceHealth.status === 'unavailable' && coreSourceHealth.reason !== 'core_not_configured'),
  );

  const knownGoalIds = new Set<string>([
    ...goals.map((g) => g.goalId),
    ...ledgerCoreGoals.map((i) => i.goalId).filter((id): id is string => Boolean(id)),
  ]);
  const unmergedPromotedGoalIds = new Set<string>();
  let unmergedPromotedNoIdCount = 0;
  for (const item of promotedLocalTasks) {
    const taskId = item.taskId ?? item.task?.taskId ?? null;
    const targetGoalId =
      (taskId && promotedMap[taskId]?.goalId) || item.promotedGoalId || item.linkedGoalId || null;
    if (targetGoalId) {
      if (!knownGoalIds.has(targetGoalId)) unmergedPromotedGoalIds.add(targetGoalId);
    } else {
      unmergedPromotedNoIdCount += 1;
    }
  }

  const goalCount = goals.length + ledgerCoreGoals.length + unmergedPromotedGoalIds.size + unmergedPromotedNoIdCount;
  const supervisedCount = unpromotedSupervised.length;
  const observedCount = observedItems.length;
  const totalCount = goalCount + supervisedCount + observedCount;

  const showGoals = tierFilter === 'all' || tierFilter === 'goal';
  const showSupervised = tierFilter === 'all' || tierFilter === 'supervised';
  const showObserved = tierFilter === 'all' || tierFilter === 'observed';

  const cannotJoin = !defaultAgent && [...needs, ...active].some(goal => !goalConversation(goal.goalId, threads));
  const canOpenBoard = !failure && hasGoalConversations(goals, threads);
  const attachableGoals = goals.filter(g => !g.activationState || g.activationState === 'active');

  const row = (goal: LoopxGoal, waiting = false) => {
    const inlineExpanded = !onOpenGoalDetail && expandedGoalId === goal.goalId;
    const sidebarActive = Boolean(onOpenGoalDetail && activeGoalDetailId === goal.goalId);
    return <GoalRow key={goal.goalId} token={token} goal={goal} waiting={waiting}
      attention={attention.find(item => item.goalId === goal.goalId)} onChanged={onChanged} threads={threads}
      onOpenThread={onOpenThread} defaultAgent={defaultAgent} pickDirectory={pickDirectory} onBrowseFiles={onBrowseFiles}
      focused={focusedGoal?.goalId === goal.goalId} focusSignal={focusedGoal}
      section={focusedGoal?.goalId === goal.goalId ? focusedGoal.section : null}
      expanded={inlineExpanded || sidebarActive}
      renderInlineDetails={!onOpenGoalDetail}
      onToggle={() => {
        if (onOpenGoalDetail) {
          onOpenGoalDetail(goal, focusedGoal?.goalId === goal.goalId ? { section: focusedGoal.section ?? null, reportId: focusedGoal.reportId ?? null } : undefined);
        } else {
          setExpandedGoalId(current => current === goal.goalId ? null : goal.goalId);
        }
      }} />;
  };

  const renderSupervisedRow = (item: StewardLedgerItem) => {
    const taskId = item.taskId ?? item.task?.taskId ?? null;
    const promoted = (taskId && promotedMap[taskId])
      || (item.promotedGoalId ? { goalId: item.promotedGoalId, goalTitle: item.goalTitle ?? item.promotedGoalId } : null);
    const fenced = Boolean(item.supervisionFenced || item.task?.supervisionFenced || promoted);
    return (
      <SupervisedTaskRow
        key={item.id}
        item={item}
        taskId={taskId}
        promoted={promoted}
        fenced={fenced}
        api={api}
        goals={attachableGoals}
        onPeekSession={onPeekSession}
        onOpenThread={onOpenThread}
        onPromoted={(tid, res) => {
          setPromotedMap(prev => ({ ...prev, [tid]: res }));
          onChanged();
        }}
      />
    );
  };

  return <div className="thread-overview steward-overview" data-ready="true" aria-busy={loading}>
    <div className="overview-content">
      {workerReview && <section className="overview-group worker-review-matters" aria-label={t('desk.signal.workerReview')}>
        <h3>{t('desk.signal.workerReview')}</h3>
        {workerReview.retry && <p className="desk-signals-note problem" role="alert">{t('desk.signal.reviewUnavailable')} <button type="button" className="ghost" onClick={workerReview.retry}>{t('common.retry')}</button></p>}
        {workerReview.matters.map(todo => <MatterSignals key={todo.id} api={workerReview.api} matterId={todo.id} label={todo.text} reviewCount={todo.unconfirmedWorkerDeliveries ?? 0} />)}
      </section>}

      <div className="steward-tier-filters" role="tablist" aria-label={t('loopx.ledger.filter.all')}>
        {([
          ['all', totalCount],
          ['goal', goalCount],
          ['supervised', supervisedCount],
          ['observed', observedCount],
        ] as const).map(([key, count]) => (
          <button
            key={key}
            type="button"
            className={`steward-tier-filter${tierFilter === key ? ' is-active' : ''}`}
            data-tier-filter={key}
            aria-pressed={tierFilter === key}
            onClick={() => setTierFilter(key)}
          >
            <span>{t(`loopx.ledger.filter.${key}` as const)}</span>
            {count > 0 && <span className="steward-tier-filter-count">{count}</span>}
          </button>
        ))}
      </div>

      {hasStewardBridge(bridgeSnap) && (
        <StewardBridgeStrip
          snap={bridgeSnap}
          onManage={onOpenLarkBridge}
          onOpenStewardNotify={onOpenStewardNotify ?? onOpenLarkBridge}
        />
      )}

      {showGoals && !failure && stewardMonitorGoal && (
        <StewardMonitorGroup
          key={stewardMonitorGoal.goalId}
          token={token}
          goal={stewardMonitorGoal}
          onChanged={onChanged}
          onExpandGoal={() => {
            if (onOpenGoalDetail) onOpenGoalDetail(stewardMonitorGoal);
            else setExpandedGoalId(stewardMonitorGoal.goalId);
          }}
        />
      )}

      {!failure && cannotJoin && showGoals && <p className="overview-empty" role="status">{t('loopx.overview.noAgent')}</p>}

      {showGoals && (failure ? (
        <p className="overview-empty steward-source-gap" role="alert" data-source-health="core_unavailable">
          {t('loopx.goal.stateUnavailable')}
        </p>
      ) : (
        <>
          {coreSourceUnavailable && (
            <p className="overview-empty steward-source-gap" role="status" data-source-health="core_unavailable">
              {t('loopx.ledger.coreUnavailable')}
            </p>
          )}
          {needs.length > 0 && <GoalGroup focusSignal={focusedGoal} focusOpen={needs.some(goal => goal.goalId === expandedGoalId)} label={t('loopx.needsYou')} count={needs.length} icon={<IconHand size={14} />} waiting>
            {needs.map(goal => row(goal, true))}
          </GoalGroup>}
          {active.length > 0 && <GoalGroup focusSignal={focusedGoal} focusOpen={active.some(goal => goal.goalId === expandedGoalId)} label={t('loopx.running')} count={active.length} icon={<IconPlay size={14} />}>
            {active.map(goal => row(goal))}
          </GoalGroup>}
          {stopped.length > 0 && <GoalGroup focusSignal={focusedGoal} focusOpen={stopped.some(goal => goal.goalId === expandedGoalId)} label={t('loopx.stoppedShort')} count={stopped.length} icon={<IconStop size={14} />} initiallyOpen={false}>
            {stopped.map(goal => row(goal))}
          </GoalGroup>}
          {unknown.length > 0 && <GoalGroup focusSignal={focusedGoal} focusOpen={unknown.some(goal => goal.goalId === expandedGoalId)} label={t('loopx.goal.status.unknown')} count={unknown.length} icon={<IconCrab size={14} />} initiallyOpen={false}>
            {unknown.map(goal => row(goal))}
          </GoalGroup>}
          {ledgerCoreGoals.length > 0 && (
            <GoalGroup label={t('loopx.ledger.tier.goal')} count={ledgerCoreGoals.length} icon={<IconPlay size={14} />}>
              {ledgerCoreGoals.map(item => (
                <button
                  key={item.id}
                  type="button"
                  className="steward-local-row"
                  data-governance-tier="goal"
                  onClick={() => {
                    if (!item.jumpTarget) return;
                    if (onPeekSession) onPeekSession(item.jumpTarget, item.title);
                    else if (item.jumpTarget.kind === 'goal' && item.jumpTarget.threadId) onOpenThread(item.jumpTarget.threadId);
                  }}
                >
                  <span className="steward-local-head">
                    <span className="steward-local-title" title={item.title}>{redactRawPathsInText(item.title)}</span>
                    <span className="steward-tier-badge is-goal">{tierBadgeText('goal')}</span>
                  </span>
                  <span className="steward-local-sub">
                    {item.goalId}
                    {item.summary ? ` · ${redactRawPathsInText(item.summary)}` : ''}
                  </span>
                </button>
              ))}
            </GoalGroup>
          )}
          {promotedLocalTasks.length > 0 && (
            <GoalGroup label={t('loopx.promote.handoverBadge')} count={promotedLocalTasks.length} icon={<IconPlay size={14} />}>
              {promotedLocalTasks.map(renderSupervisedRow)}
            </GoalGroup>
          )}
          {focusedGoal?.goalId && !goals.some(goal => goal.goalId === focusedGoal.goalId) && <div className="overview-goal" data-goal-id={focusedGoal.goalId}><span className="overview-goal-title">{focusedGoal.goalId}</span><p className="overview-empty" role="status">{t(loading ? 'common.loading' : 'loopx.goalGone')}</p></div>}
        </>
      ))}

      {showSupervised && unpromotedSupervised.length > 0 && (
        <GoalGroup
          label={t('loopx.ledger.supervisedGroup')}
          count={unpromotedSupervised.length}
          icon={<IconPlay size={14} />}
          waiting={unpromotedSupervised.some(item => item.phase === 'needs_user')}
        >
          {unpromotedSupervised.map(renderSupervisedRow)}
        </GoalGroup>
      )}

      {showObserved && observedItems.length > 0 && (
        <GoalGroup
          label={t('loopx.stewardLocalGroup')}
          count={observedItems.length}
          icon={<IconPlay size={14} />}
          waiting={observedItems.some(item => item.phase === 'needs_user')}
        >
          {observedItems.map(item => (
            <button
              key={item.id}
              type="button"
              className="steward-local-row"
              data-governance-tier="observed"
              onClick={() => {
                if (!item.jumpTarget) return;
                if (onPeekSession) onPeekSession(item.jumpTarget, item.title);
                else if (item.jumpTarget.kind === 'thread') onOpenThread(item.jumpTarget.threadId);
              }}
            >
              <span className="steward-local-head">
                <span className="steward-local-title" title={item.title}>{redactRawPathsInText(item.title)}</span>
                <span className="steward-tier-badge is-observed">{tierBadgeText('observed')}</span>
                {item.phase !== 'idle_open' && (
                  <span className={`steward-phase-tag is-${item.phase}`}>
                    {t(`loopx.stewardMentionPhase.${item.phase}` as const)}
                  </span>
                )}
              </span>
              <span className="steward-local-sub">
                {item.agent}
                {item.cwd ? ` · ${localFolderLabel(item.cwd)}` : ''}
                {item.summary ? ` · ${redactRawPathsInText(item.summary)}` : ''}
              </span>
            </button>
          ))}
        </GoalGroup>
      )}

      {!failure && totalCount === 0 && !focusedGoal?.goalId && (
        <p className="overview-empty" role="status">{t(loading ? 'common.loading' : 'loopx.overview.empty')}</p>
      )}

      {localScanOff && showObserved && <p className="overview-empty steward-scan-gap" role="status">{t('loopx.stewardLocalScanOff')}</p>}
    </div>
    <div className="overview-foot">
      <span className="overview-readings">{!failure && (goals.length > 0 || !loading) ? t('loopx.overview.summary', goals.filter(goal => goal.activationState === 'active').length, goals.length) : ''}</span>
      <button type="button" className="icon-btn overview-refresh" aria-label={t(failure ? 'common.retry' : 'overview.refresh')} aria-busy={loading} disabled={loading} onClick={onRetry}><IconRefresh size={14} /></button>
      {onOpenAll && canOpenBoard && <button type="button" className="overview-trace" onClick={onOpenAll}>{t('goals.conversationsBoard')}<IconChevronRight size={12} /></button>}
    </div>
  </div>;
}

function SupervisedTaskRow({
  item,
  taskId,
  promoted,
  fenced,
  api,
  goals,
  onPeekSession,
  onOpenThread,
  onPromoted,
}: {
  item: StewardLedgerItem;
  taskId: string | null;
  promoted: { goalId: string; goalTitle: string } | null;
  fenced: boolean;
  api?: Api;
  goals: LoopxGoal[];
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  onOpenThread: (threadId: string) => void;
  onPromoted: (taskId: string, result: { goalId: string; goalTitle: string }) => void;
}) {
  const [panelOpen, setPanelOpen] = useState(false);
  const [mode, setMode] = useState<'attach' | 'create'>(() => (goals.length > 0 ? 'attach' : 'create'));
  const [selectedGoalId, setSelectedGoalId] = useState<string>(() => goals[0]?.goalId ?? '');
  const [titleDraft, setTitleDraft] = useState<string>(item.title);
  const [completionDraft, setCompletionDraft] = useState<string>(item.task?.doneWhen.join('; ') ?? '');
  const [permission, setPermission] = useState<'workspace_auto' | 'read_only'>('workspace_auto');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!selectedGoalId && goals[0]?.goalId) {
      setSelectedGoalId(goals[0].goalId);
    }
  }, [goals, selectedGoalId]);

  const taskStatus = item.taskStatus ?? item.task?.status ?? null;
  const promotableStatus = taskStatus === null || taskStatus === 'running' || taskStatus === 'idle';
  const canPromote = Boolean(taskId && !promoted && !fenced && promotableStatus && api?.stewardPromoteTask);

  const submitPromote = async () => {
    if (!taskId || !api?.stewardPromoteTask) return;
    setBusy(true);
    setError(null);
    try {
      const payload =
        mode === 'attach'
          ? { mode: 'attach' as const, goalId: selectedGoalId.trim() }
          : {
              mode: 'create' as const,
              title: titleDraft.trim() || item.title,
              completion: completionDraft.trim() || undefined,
              permission,
            };
      const res = await api.stewardPromoteTask(taskId, payload);
      setPanelOpen(false);
      onPromoted(taskId, { goalId: res.goalId, goalTitle: res.goalTitle });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="steward-supervised-item"
      data-governance-tier={promoted ? 'goal' : 'supervised'}
      data-task-id={taskId ?? undefined}
      data-promoted-goal={promoted?.goalId ?? undefined}
      data-supervision-fenced={fenced ? 'true' : 'false'}
    >
      {item.jumpTarget ? (
        <button
          type="button"
          className="steward-local-row"
          onClick={() => {
            if (!item.jumpTarget) return;
            if (onPeekSession) onPeekSession(item.jumpTarget, item.title);
            else if (item.jumpTarget.kind === 'thread') onOpenThread(item.jumpTarget.threadId);
          }}
        >
          <span className="steward-local-head">
            <span className="steward-local-title" title={item.title}>{redactRawPathsInText(item.title)}</span>
            <span className={`steward-tier-badge ${promoted ? 'is-goal' : 'is-supervised'}`}>
              {tierBadgeText(promoted ? 'goal' : 'supervised')}
            </span>
            {item.phase !== 'idle_open' && (
              <span className={`steward-phase-tag is-${item.phase}`}>
                {t(`loopx.stewardMentionPhase.${item.phase}` as const)}
              </span>
            )}
          </span>
          <span className="steward-local-sub">
            {item.agent}
            {item.cwd ? ` · ${localFolderLabel(item.cwd)}` : ''}
            {item.summary ? ` · ${redactRawPathsInText(item.summary)}` : ''}
          </span>
        </button>
      ) : (
        <div className="steward-local-row is-static" data-jump-target="none">
          <span className="steward-local-head">
            <span className="steward-local-title" title={item.title}>{redactRawPathsInText(item.title)}</span>
            <span className={`steward-tier-badge ${promoted ? 'is-goal' : 'is-supervised'}`}>
              {tierBadgeText(promoted ? 'goal' : 'supervised')}
            </span>
            {item.phase !== 'idle_open' && (
              <span className={`steward-phase-tag is-${item.phase}`}>
                {t(`loopx.stewardMentionPhase.${item.phase}` as const)}
              </span>
            )}
          </span>
          <span className="steward-local-sub">
            {item.agent}
            {item.cwd ? ` · ${localFolderLabel(item.cwd)}` : ''}
            {item.summary ? ` · ${redactRawPathsInText(item.summary)}` : ''}
          </span>
        </div>
      )}

      <div className="steward-supervised-meta">
        {promoted && (
          <span className="steward-card-badge is-ok" data-promoted-badge={promoted.goalId}>
            {t('loopx.promote.linkedGoal', promoted.goalId)}
          </span>
        )}
        {fenced && (
          <span className="steward-card-chip" data-fenced-badge="true">
            {t('loopx.promote.handoverBadge')}
          </span>
        )}
        {canPromote && (
          <button
            type="button"
            className="overview-more steward-promote-trigger"
            data-action="open-promote"
            data-task-id={taskId!}
            aria-expanded={panelOpen}
            onClick={() => {
              setError(null);
              setPanelOpen((v) => !v);
            }}
          >
            {t('loopx.promote.button')}
          </button>
        )}
      </div>

      {panelOpen && canPromote && (
        <div className="steward-promote-panel" data-promote-panel={taskId!}>
          <div className="steward-promote-modes">
            <button
              type="button"
              className={`steward-card-btn${mode === 'attach' ? ' is-primary' : ''}`}
              data-promote-mode="attach"
              onClick={() => setMode('attach')}
            >
              {t('loopx.promote.modeAttach')}
            </button>
            <button
              type="button"
              className={`steward-card-btn${mode === 'create' ? ' is-primary' : ''}`}
              data-promote-mode="create"
              onClick={() => setMode('create')}
            >
              {t('loopx.promote.modeCreate')}
            </button>
          </div>

          {mode === 'attach' ? (
            <label className="steward-promote-field">
              <span>{t('loopx.promote.selectGoal')}</span>
              {goals.length > 0 ? (
                <select
                  className="goal-confirm-select"
                  value={selectedGoalId}
                  onChange={(ev) => setSelectedGoalId(ev.target.value)}
                >
                  {goals.map((g) => (
                    <option key={g.goalId} value={g.goalId}>
                      {g.title} ({g.goalId})
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type="text"
                  className="goal-confirm-select"
                  value={selectedGoalId}
                  placeholder={t('loopx.promote.goalIdPlaceholder')}
                  onChange={(ev) => setSelectedGoalId(ev.target.value)}
                />
              )}
            </label>
          ) : (
            <>
              <label className="steward-promote-field">
                <span>{t('loopx.promote.titleLabel')}</span>
                <input
                  type="text"
                  className="goal-confirm-select"
                  value={titleDraft}
                  onChange={(ev) => setTitleDraft(ev.target.value)}
                />
              </label>
              <label className="steward-promote-field">
                <span>{t('loopx.promote.completionLabel')}</span>
                <input
                  type="text"
                  className="goal-confirm-select"
                  value={completionDraft}
                  onChange={(ev) => setCompletionDraft(ev.target.value)}
                />
              </label>
              <label className="steward-promote-field">
                <span>{t('loopx.promote.permissionLabel')}</span>
                <select
                  className="goal-confirm-select"
                  value={permission}
                  onChange={(ev) => setPermission(ev.target.value === 'read_only' ? 'read_only' : 'workspace_auto')}
                >
                  <option value="workspace_auto">{t('loopx.promote.permissionWrite')}</option>
                  <option value="read_only">{t('loopx.promote.permissionRead')}</option>
                </select>
              </label>
            </>
          )}

          <p className="steward-card-meta">
            {mode === 'attach' ? t('loopx.promote.previewAttach') : t('loopx.promote.previewCreate')}
          </p>

          {error && <p className="steward-card-err" role="alert">{error}</p>}

          <div className="steward-card-actions">
            <button
              type="button"
              className="steward-card-btn is-primary"
              data-action="confirm-promote"
              disabled={busy || (mode === 'attach' && !selectedGoalId.trim())}
              onClick={() => void submitPromote()}
            >
              {mode === 'attach' ? t('loopx.promote.confirmAttach') : t('loopx.promote.confirmCreate')}
            </button>
            <button
              type="button"
              className="steward-card-btn"
              disabled={busy}
              onClick={() => setPanelOpen(false)}
            >
              {t('loopx.stewardCard.cancel')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

/** Format a Core monitor mutation failure into clear owner-facing language instead of raw gate boilerplate. */
export function formatStewardMonitorError(err: unknown): string {
  if (err instanceof TodoApiError && err.gate) {
    if (err.gate.kind === 'monitor_carrier_busy') {
      return t('loopx.stewardMonitors.carrierBusy');
    }
    const parts = [err.gate.summary, err.gate.nextAction]
      .map((part) => (typeof part === 'string' ? part.trim() : ''))
      .filter(Boolean);
    if (parts.length > 0) return parts.join(' ');
  }
  return err instanceof Error ? err.message : String(err);
}

function StewardMonitorGroup({
  token,
  goal,
  onChanged,
  onExpandGoal,
}: {
  token: string | undefined;
  goal: LoopxGoal;
  onChanged: () => void;
  onExpandGoal: () => void;
}) {
  const [monitorState, setMonitorState] = useState<{ goalId: string; items: Task[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rev, setRev] = useState(0);
  const [busyAction, setBusyAction] = useState<{ id: string; kind: 'run_now' | 'block' } | null>(null);
  const [rowError, setRowError] = useState<Record<string, string>>({});
  const [triggered, setTriggered] = useState<Record<string, string | null>>({});
  useEffect(() => {
    setMonitorState((prev) => (prev && prev.goalId === goal.goalId ? prev : null));
    setError(null);
    setRowError({});
    setTriggered({});
  }, [token, goal.goalId]);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const targetGoalId = goal.goalId;
    void fetchGoalTasks(token, targetGoalId, controller.signal).then(
      (data) => {
        if (!active) return;
        setMonitorState({ goalId: targetGoalId, items: monitorTasks(data) });
        setError(null);
      },
      (err) => {
        if (!active || controller.signal.aborted) return;
        setMonitorState((prev) => (prev && prev.goalId === targetGoalId ? prev : { goalId: targetGoalId, items: [] }));
        setError(err instanceof Error ? err.message : String(err));
      },
    );
    return () => {
      active = false;
      controller.abort();
    };
  }, [token, goal.goalId, rev]);
  const monitors = monitorState && monitorState.goalId === goal.goalId ? monitorState.items : null;
  const boundGoalId = monitorState && monitorState.goalId === goal.goalId ? monitorState.goalId : null;

  const changeMonitor = async (task: Task, kind: 'run_now' | 'block') => {
    if (!boundGoalId || boundGoalId !== goal.goalId || busyAction) return;
    const isCustom = !isStandardStewardMonitor(task.targetKey);
    if (task.state !== 'open') return;
    if (kind === 'block' && (!task.owner || !isCustom)) return;
    const actionLabel = t(kind === 'block' ? 'loopx.stewardMonitors.pause' : 'loopx.monitors.runNow');
    setBusyAction({ id: task.id, kind });
    setRowError((prev) => {
      const next = { ...prev };
      delete next[task.id];
      return next;
    });
    try {
      const res = await executeTodoMutationOneClick(token, {
        goalId: boundGoalId,
        todoId: task.id,
        role: task.role,
        taskClass: task.taskClass,
        kind,
        summary: `${actionLabel}: ${task.text}`,
        ...(task.owner ? { agentId: task.owner } : {}),
        ...(kind === 'block' ? { note: t('loopx.stewardMonitors.pauseReason') } : {}),
      });
      if (res.error || res.status !== 'applied') {
        throw new Error(res.error ?? t('loopx.coreAction.gatedNotice'));
      }
      if (kind === 'block') {
        const latest = monitorTasks(await fetchGoalTasks(token, boundGoalId));
        setMonitorState({ goalId: boundGoalId, items: latest });
        if (latest.find((item) => item.id === task.id)?.state !== 'blocked') {
          throw new Error(t('loopx.stewardMonitors.pauseUnconfirmed'));
        }
        setTriggered((prev) => ({ ...prev, [task.id]: null }));
      } else {
        setTriggered((prev) => ({ ...prev, [task.id]: formatMonitorRunReceipt(res) }));
        setRev((v) => v + 1);
      }
      onChanged();
    } catch (err) {
      setRowError((prev) => ({
        ...prev,
        [task.id]: formatStewardMonitorError(err),
      }));
    } finally {
      setBusyAction((cur) => (cur?.id === task.id ? null : cur));
    }
  };

  const renderMonitorRow = (task: Task) => {
    const isCustom = !isStandardStewardMonitor(task.targetKey);
    const canPause = isCustom && task.state === 'open' && Boolean(task.owner);
    const isRowBusy = busyAction?.id === task.id;
    const isTriggering = isRowBusy && busyAction?.kind === 'run_now';
    const isPausing = isRowBusy && busyAction?.kind === 'block';
    const nextText = task.nextDueAt && Number.isFinite(Date.parse(task.nextDueAt))
      ? (Date.parse(task.nextDueAt) <= Date.now()
          ? `${t('loopx.monitors.dueNow')} · ${formatDateTime(task.nextDueAt)}`
          : formatDateTime(task.nextDueAt))
      : t('loopx.monitors.unscheduled');
    return (
      <div key={task.id} className="overview-goal" data-steward-monitor-row={task.id} aria-busy={isRowBusy}>
        <div className="overview-goal-heading">
          <span className="overview-goal-title" title={task.text}>{task.text}</span>
        </div>
        <div className="overview-goal-vitals">
          {task.cadence && <span>{task.cadence}</span>}
          <span>{task.state !== 'open' ? t(`loopx.tasks.state.${task.state}`) : nextText}</span>
          {task.state === 'open' && triggered[task.id] && <span data-monitor-run-receipt={task.id}>{triggered[task.id]}</span>}
        </div>
        <div className="overview-goal-actions">
          <button
            type="button"
            className="overview-more"
            data-monitor-run-now={task.id}
            disabled={busyAction !== null || task.state !== 'open'}
            onClick={() => void changeMonitor(task, 'run_now')}
          >
            {isTriggering ? t('loopx.stewardMonitors.triggering') : t('loopx.monitors.runNow')}
          </button>
          {canPause && (
            <button
              type="button"
              className="overview-more"
              data-monitor-pause={task.id}
              disabled={busyAction !== null}
              onClick={() => void changeMonitor(task, 'block')}
            >
              {isPausing ? t('loopx.stewardMonitors.pausing') : t('loopx.stewardMonitors.pause')}
            </button>
          )}
          <button type="button" className="overview-more" onClick={onExpandGoal}>
            {t('loopx.stewardMonitors.openGoal')}
          </button>
        </div>
        {rowError[task.id] && <p className="overview-empty overview-attention" role="alert">{rowError[task.id]}</p>}
      </div>
    );
  };

  if (monitors !== null && monitors.length === 0 && !error) return null;
  const groups = monitors && ([
    { title: 'loopx.stewardMonitors.standard', tasks: monitors.filter(task => isStandardStewardMonitor(task.targetKey)) },
    { title: 'loopx.stewardMonitors.custom', tasks: monitors.filter(task => !isStandardStewardMonitor(task.targetKey)) },
  ] as const);

  return (
    <GoalGroup
      label={t('loopx.stewardMonitors.title')}
      count={monitors?.length ?? 0}
      icon={<IconRefresh size={14} />}
      initiallyOpen
    >
      <div className="steward-monitor-group" data-steward-monitors-goal={goal.goalId}>
        {error && <p className="overview-empty overview-attention" role="alert">{error}</p>}
        {groups === null ? (
          <p className="overview-empty" role="status">{t('common.loading')}</p>
        ) : (
          groups.filter(group => group.tasks.length > 0).map(group => (
            <div key={group.title}>
              <h4 className="steward-monitor-group-heading">{t(group.title)}</h4>
              {group.tasks.map(renderMonitorRow)}
            </div>
          ))
        )}
      </div>
    </GoalGroup>
  );
}

function StewardBridgeStrip({
  snap,
  onManage,
  onOpenStewardNotify,
}: {
  snap: LarkBridgeSnapshot;
  onManage?: () => void;
  onOpenStewardNotify?: () => void;
}) {
  const total = snap.connections.length;
  const live = snap.connections.filter(c => isBridgeListenerLive(c.listenerStatus)).length;
  const stewardConn = resolveAppSteward(snap);
  const steward = stewardConn?.managedSteward;
  const nextDueAt = steward ? summarizeStewardMonitorSchedule(steward).nextDueAt : null;
  const ownerAttn = stewardConn?.ownerAttention ?? null;
  const ownerAttnEnabled = ownerAttn?.available ? ownerAttn.enabled : stewardConn?.ownerAttentionEnabled ?? null;
  const ownerAttnWarn = Boolean(
    ownerAttn?.available && ownerAttn.enabled && (ownerAttn.failedCount > 0 || ownerAttn.errorCode),
  );
  const ownerNotifyLabel =
    ownerAttnEnabled === null
      ? null
      : ownerAttnWarn
        ? t('loopx.bridge.stripOwnerNotifyWarn')
        : ownerAttnEnabled
          ? t('loopx.bridge.stripOwnerNotifyOn')
          : t('loopx.bridge.stripOwnerNotifyOff');
  return (
    <div className="steward-bridge-strip" data-testid="steward-bridge-strip">
      <div className="steward-bridge-strip-main">
        {total > 0 && (
          <span className="steward-bridge-strip-status">
            <span className={`loopx-bridge-dot is-${live > 0 ? 'live' : 'muted'}`} aria-hidden="true" />
            <span>{t('loopx.bridge.openSummary', live, total)}</span>
          </span>
        )}
        {ownerNotifyLabel && (
          onOpenStewardNotify ? (
            <button
              type="button"
              className={`steward-bridge-notify-btn${ownerAttnWarn ? ' is-warn' : ownerAttnEnabled ? ' is-on' : ''}`}
              data-testid="steward-bridge-owner-notify"
              onClick={onOpenStewardNotify}
            >
              <span
                className={`loopx-bridge-dot is-${ownerAttnWarn ? 'warn' : ownerAttnEnabled ? 'live' : 'muted'}`}
                aria-hidden="true"
              />
              <span>{ownerNotifyLabel}</span>
            </button>
          ) : (
            <span
              className={`steward-bridge-strip-sub${ownerAttnWarn ? ' personal-warning' : ''}`}
              data-testid="steward-bridge-owner-notify"
            >
              {ownerNotifyLabel}
            </span>
          )
        )}
        {nextDueAt !== null && (
          <span className="steward-bridge-strip-sub">
            {t('loopx.bridge.nextWakeup', formatDateTime(nextDueAt))}
          </span>
        )}
        {snap.stopRecoveries.length > 0 && (
          <span className="steward-bridge-strip-sub personal-warning">
            {t('loopx.bridge.stopRecoveries', snap.stopRecoveries.length)}
          </span>
        )}
      </div>
      {onManage && (
        <button type="button" className="overview-more" onClick={onManage}>
          {t('loopx.bridge.manage')}
        </button>
      )}
    </div>
  );
}

function GoalGroup({ label, count, icon, waiting = false, initiallyOpen = true, focusOpen = false, focusSignal, children }: {
  label: string; count: number; icon: ReactNode; waiting?: boolean; initiallyOpen?: boolean; children: ReactNode; focusOpen?: boolean; focusSignal?: { goalId: string | null };
}) {
  const [open, setOpen] = useState(initiallyOpen || focusOpen);
  useEffect(() => { if (focusOpen) setOpen(true); }, [focusOpen, focusSignal]);
  return <section className={`overview-group${open ? ' open' : ''}${waiting ? ' needs-you' : ''}`} aria-label={label}>
    <div className="overview-head">
      <button type="button" className="overview-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="overview-chevron"><IconChevron size={12} open={false} /></span>
        <span className="overview-head-icon">{icon}</span><strong>{label}</strong><span className="overview-summary">{count}</span>
      </button>
    </div>
    {open && <div className="overview-body">{children}</div>}
  </section>;
}

function GoalRow({ token, goal, attention, waiting, onChanged, threads, onOpenThread, defaultAgent, pickDirectory, onBrowseFiles, expanded, renderInlineDetails = true, onToggle, focused, focusSignal, section }: {
  token: string | undefined; goal: LoopxGoal; attention?: LoopxAttention; waiting: boolean; onChanged: () => void;
  threads: Thread[]; onOpenThread: (threadId: string) => void; defaultAgent: string; pickDirectory?: () => Promise<string | null>; onBrowseFiles?: (threadId: string) => void; expanded: boolean; renderInlineDetails?: boolean; onToggle: () => void; focused?: boolean; focusSignal?: GoalRequest; section?: GoalSection | null;
}) {
  const rowRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (focused && expanded) rowRef.current?.scrollIntoView({ block: 'nearest' }); }, [focused, expanded, focusSignal]);
  const [joining, setJoining] = useState(false);
  const joiningRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const bound = goalConversation(goal.goalId, threads);
  const summary = selectGoalSummary(goal.title, [attention?.topTodo?.text, waiting ? attention?.recommendedAction : attention?.nextAction]);
  const { live: liveTurns, idle: idleTurns } = countHostTurnStates(goal.hostTurns);
  const monitorSummary = attention?.monitorSummary ?? null;
  const open = async () => {
    if (joiningRef.current) return;
    setError(null);
    if (bound) { onOpenThread(bound.id); return; }
    joiningRef.current = true;
    setJoining(true);
    try {
      const cwd = pickDirectory ? await pickDirectory() : undefined;
      if (cwd === null) return;
      const result = await joinGoalConversation(token, { goalId: goal.goalId, agent: defaultAgent, ...(cwd ? { cwd } : {}) });
      onOpenThread(result.threadId);
    } catch (cause) {
      setError(t('loopx.overview.openFailed', cause instanceof Error ? cause.message : String(cause)));
    } finally {
      joiningRef.current = false;
      setJoining(false);
    }
  };
  return <div ref={rowRef} className="overview-goal" data-goal-id={goal.goalId} data-governance-tier="goal">
    <div className="overview-goal-heading">
      {liveTurns > 0 && <span className="loopx-bridge-dot is-live" title={t('loopx.hostTurns.liveBadge', liveTurns)} aria-hidden="true" />}
      <span className="overview-goal-title" title={goal.title}>{goal.title}</span>
      <span className="steward-tier-badge is-goal">{tierBadgeText('goal')}</span>
    </div>
    {summary && <div className="overview-goal-summary" title={summary}>{summary}</div>}
    {(liveTurns > 0 || idleTurns > 0 || monitorSummary) && (
      <div className="overview-goal-vitals">
        {liveTurns > 0 && <span>{t('loopx.hostTurns.liveBadge', liveTurns)}</span>}
        {liveTurns === 0 && idleTurns > 0 && <span>{t('loopx.hostTurns.idleBadge', idleTurns)}</span>}
        {monitorSummary && (
          <span>
            {t(
              'loopx.monitors.summaryLine',
              monitorSummary.count,
              monitorSummary.nextDueAt && Number.isFinite(Date.parse(monitorSummary.nextDueAt))
                ? (monitorSummary.dueCount > 0 ? t('loopx.monitors.dueNow') : formatDateTime(monitorSummary.nextDueAt))
                : t('loopx.monitors.unscheduled'),
            )}
          </span>
        )}
      </div>
    )}
    <div className="overview-goal-actions">
      {goal.activationState !== 'stopped' && <button type="button" className="overview-more" disabled={joining || (!defaultAgent && !bound)} aria-busy={joining} onClick={() => void open()}>{t('loopx.overview.openConversation')}</button>}
      <button type="button" className="overview-more" aria-expanded={expanded} onClick={onToggle}>{t(expanded ? 'loopx.panel.closeGoal' : 'loopx.panel.openGoal')}</button>
      {(goal.activationState === 'active' || goal.activationState === 'stopped') && <GoalLifecycle token={token} goal={goal} onChanged={onChanged} />}
    </div>
    {expanded && renderInlineDetails && <GoalDetails token={token} goalId={goal.goalId} goal={goal} threads={threads} section={section}
      reportId={focused ? focusSignal?.reportId ?? null : null} onChanged={onChanged} onBrowseFiles={onBrowseFiles ?? (() => {})}
      onSelectConversation={thread => onOpenThread(thread.id)} onOpenConversation={bound ? () => onOpenThread(bound.id) : undefined} />}
    {error && <p className="overview-empty overview-attention" role="alert">{error}</p>}
  </div>;
}
