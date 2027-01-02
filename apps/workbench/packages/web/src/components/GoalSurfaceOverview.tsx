import { GoalDispatchOverview, type GoalDispatchProps } from './GoalDispatchedAgentsStrip';
import { useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type { Thread } from '../api';
import { GoalConversationsList, type GoalConversationActions } from './GoalConversationsList';
import type { GoalSurfaceDataModel } from '../a2ui/goal-surface';
import type { SinceChangeItem } from '../a2ui/since-last-view';
import { formatDateTime, formatNumber, t } from '../i18n';
import { readAcceptance, resolveTreeOwnerGate, type AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail, LoopxTodoItem } from '../loopx/goal-detail';
import { isTaskDone } from '../loopx/tasks';
import { goalHome, goalPulse, type HomeDestination, type HomeTarget } from '../loopx/goal-home';
import { executionNext, executionSummary, goalDisplayTitle, progressSegments, selectGoalSummary } from '../loopx/goal-summary';
import { formatWakeLabel } from '../loopx/next-wake';
import {
  buildSeenMarker, compareSeenMarker, goalSeenInput, readSeenMarker, seenMarkerStorage, seenMarkerStorageKey,
  writeSeenMarker, type SinceYouLookedDelta,
} from '../loopx/since-you-looked';
import { getLoopxHostId } from '../loopx/host-url';
import { isWritableCadenceThread } from '../loopx/automation-cadence';
import type { LoopxGoal } from '../loopx/status';
import { draftQuestion, GoalSource } from './GoalHome';
import { GoalVerification } from './GoalAcceptance';
import { GoalHorizon, IdeaArt } from './GoalHomeArt';
import type { GoalTurns } from './GoalInlineTurns';
import { GoalArtifact, GoalItemActions } from './GoalItemActions';
import { GoalAutomationCadence, type CadenceContext } from './GoalAutomationCadence';
import { Sparkline } from './GoalSurfaceCatalog';
import { IconActivity, IconAlertTriangle, IconArrowRight, IconCheckCircle, IconChevron, IconClose, IconExternal, IconList, IconPlus, IconRefresh, IconTarget } from './icons';

export type SurfaceOverviewState = 'loading' | 'empty' | 'error' | 'stale' | 'unknown' | 'ready';

/** Classify Goal surface freshness honestly across the five degraded/non-normal states; never coerce unknown to 0 or ready. */
export function resolveSurfaceOverviewState(input: {
  detail?: LoopxGoalDetail;
  detailFailed?: boolean;
  surfaceStale?: boolean;
  status?: string | null;
  data: GoalSurfaceDataModel;
  tree: AcceptanceTreeView | null;
  active: boolean;
}): SurfaceOverviewState {
  const { detail, detailFailed, surfaceStale, status, data, tree, active } = input;
  const metricFreshness = data.metric?.freshness ?? null;
  const packStatus = data.verifySummary?.packStatus ?? null;
  if (detailFailed || packStatus === 'unavailable' || metricFreshness === 'unavailable') return 'error';
  if (surfaceStale || metricFreshness === 'stale') return 'stale';
  const normalizedStatus = (status ?? data.goal.status ?? '').trim().toLowerCase();
  if (!detail && !normalizedStatus && !active && !tree) return 'loading';
  if (!normalizedStatus || normalizedStatus === 'unknown' || (data.metric && data.metric.current == null && !active && !tree)) {
    return 'unknown';
  }
  if (!active && !tree && !data.metric && packStatus === 'absent') return 'empty';
  return 'ready';
}

export interface GoalSurfaceReader extends GoalConversationActions, GoalDispatchProps {
  conversations?: Thread[];
  threads?: readonly Thread[];
  goal: LoopxGoal;
  workspace?: string | null;
  tree: AcceptanceTreeView | null;
  turns?: GoalTurns;
  writable?: boolean;
  openUserTodoCount?: number;
  cadence?: CadenceContext & { machineAvailable?: boolean };
  onOpen: (section: HomeDestination, target?: HomeTarget) => void;
}

export function pendingUserTodosOf(
  detail?: LoopxGoalDetail,
  fallbackOpenCount?: number,
): { openCount: number; items: LoopxTodoItem[] } {
  const openCount = detail ? Math.max(0, detail.userTodos.open) : Math.max(0, fallbackOpenCount ?? 0);
  if (openCount <= 0) return { openCount: 0, items: [] };
  const items = (detail?.userTodos.items ?? []).filter(
    item => !isTaskDone(item.status) && item.status !== 'deferred' && item.status !== 'cancelled' && item.status !== 'archived',
  );
  return { openCount, items };
}

/** Quiet when 0 open user todos; keeps pending user todos visible on Goal overview even when a custom surface omits Checklist. */
export function GoalPendingUserTodos({
  detail,
  fallbackOpenCount,
  onOpen,
}: {
  detail?: LoopxGoalDetail;
  fallbackOpenCount?: number;
  onOpen: GoalSurfaceReader['onOpen'];
}) {
  const { openCount, items } = pendingUserTodosOf(detail, fallbackOpenCount);
  if (openCount <= 0) return null;
  const shown = items.slice(0, 3);
  return (
    <section className="gs-user-todos" data-testid="goal-surface-user-todos" aria-label={t('loopx.tasks.lane.needsYou')}>
      <div className="gs-user-todos-head">
        <span className="gs-user-todos-title">
          <span className="gs-user-todos-count" aria-hidden="true">{openCount > 9 ? '9+' : openCount}</span>
          <strong>{t('loopx.todoDock.summary', openCount)}</strong>
        </span>
        <button
          type="button"
          className="gs-user-todos-all"
          data-testid="goal-surface-user-todos-open"
          onClick={() => onOpen('tasks')}
        >
          <span>{t('loopx.tabTasks')}</span>
          <IconChevron size={12} open={false} />
        </button>
      </div>
      {shown.length > 0 && (
        <ul className="gs-user-todos-list">
          {shown.map(item => (
            <li key={item.id}>
              <button
                type="button"
                className="gs-user-todos-row"
                data-testid={`goal-surface-user-todo-${item.id}`}
                onClick={() => onOpen('tasks', { task: { todoId: item.id, role: 'user' } })}
              >
                <span className="gs-user-todos-text">{goalDisplayTitle(item.text)}</span>
                <IconChevron size={12} open={false} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function CoreSummary({ turns }: { turns: GoalTurns }) {
  const { snapshot, readFailed } = turns;
  if (!snapshot || snapshot.legacy || readFailed) return null;
  const last = snapshot.turns.at(-1);
  const { budgetRatio, tokensUsed, tokenBudget, stopConditions } = snapshot.budget;
  if (!last && budgetRatio == null && tokensUsed == null && !stopConditions?.length) return null;
  return <details className="gs-core">
    <summary><IconRefresh size={16} />
      <span>{[last && 'loopx turn · ' + t('loopx.home.turn', last.turnNumber),
        budgetRatio != null && t('loopx.home.remaining', Math.max(0, Math.round((1 - budgetRatio) * 100))),
        budgetRatio == null && tokensUsed != null && t('turns.usage', formatNumber(tokensUsed)),
      ].filter(Boolean).join(' · ') || 'loopx quota'}</span>
      <IconChevron open size={15} />
    </summary>
    {last && <p>{goalDisplayTitle(last.evidenceSummary || last.title)}</p>}
    {tokensUsed != null && <p>loopx quota · {t('turns.usage', [tokensUsed, tokenBudget].filter(n => n != null).map(n => formatNumber(n)).join(' / '))}</p>}
    {stopConditions?.map(line => <p key={line}>{line}</p>)}
  </details>;
}

/** Quiet when unchanged; surfaces concrete diffs since last acknowledged view and recedes on mark-read. */
export function SinceLastViewStrip({ seenAt, items, onAcknowledge }: {
  seenAt: string;
  items: readonly SinceChangeItem[];
  onAcknowledge: () => void;
}) {
  if (!items.length) return null;
  const parsed = Date.parse(seenAt);
  const when = Number.isFinite(parsed) ? formatDateTime(parsed) : null;
  return <section className="gs-since" data-testid="goal-since-changes" aria-label={t('a2ui.since.title')}>
    <div className="gs-since-head">
      <div className="gs-since-heading">
        <strong>{t('a2ui.since.title')}</strong>
        {when && <span className="gs-meta">{t('a2ui.since.from', when)}</span>}
      </div>
      <button type="button" className="ghost gs-since-ack" data-testid="goal-since-mark-read" onClick={onAcknowledge}>
        {t('a2ui.since.markRead')}
      </button>
    </div>
    <ul className="gs-since-list">
      {items.map(item => <li key={item.kind} className="gs-since-item" data-tone={item.tone}>
        <span className="gs-since-dot" aria-hidden="true" />
        <span>{item.text}</span>
      </li>)}
    </ul>
  </section>;
}

/** Compare once with the look that lands. Later changes stay unacknowledged until the next visit. */
function useSinceLooked(detail: LoopxGoalDetail | undefined, goalId: string, canDisplay: boolean) {
  const host = getLoopxHostId() ?? 'local';
  const scope = `${host}:${goalId}`;
  const compared = useRef<string | null>(null);
  const pending = useRef<{
    scope: string;
    storage: ReturnType<typeof seenMarkerStorage>;
    key: string;
    marker: ReturnType<typeof buildSeenMarker>;
    displayed: boolean;
  } | null>(null);
  const [look, setLook] = useState<{ scope: string; delta: SinceYouLookedDelta | null } | null>(null);
  useEffect(() => {
    if (!detail || compared.current === scope) return;
    compared.current = scope;
    const storage = seenMarkerStorage();
    const key = seenMarkerStorageKey(host, goalId);
    const previous = readSeenMarker(storage, key);
    const input = goalSeenInput(detail);
    const delta = previous ? compareSeenMarker(previous, input) : null;
    // Keep this exact first observation pending. Advancing immediately would consume
    // a delta that is hidden by a stopped/finished Goal, or changes arriving later.
    pending.current = { scope, storage, key, marker: buildSeenMarker(input), displayed: false };
    setLook({ scope, delta });
  }, [detail, goalId, host, scope]);
  useEffect(() => {
    if (canDisplay && look?.scope === scope && pending.current?.scope === scope) {
      // A material delta renders in the pulse for every non-terminal Goal. With no
      // previous marker this also establishes the baseline on a normal visible visit.
      pending.current.displayed = true;
    }
  }, [canDisplay, look, scope]);
  useEffect(() => {
    return () => {
      const current = pending.current;
      if (current?.scope !== scope || !current.displayed) return;
      writeSeenMarker(current.storage, current.key, current.marker);
    };
  }, [scope]);
  return look?.scope === scope ? look.delta : null;
}

function LongHorizonPulse({ goalId, token, detail, turns, latestProgress, latestProgressAt, since, active, finished, stopped, cadence, onOpen, onAddMonitor }: {
  goalId: string;
  token?: string;
  detail?: LoopxGoalDetail;
  turns?: GoalTurns;
  latestProgress?: string;
  latestProgressAt?: string;
  since: SinceYouLookedDelta | null;
  active: boolean;
  finished: boolean;
  stopped: boolean;
  cadence?: GoalSurfaceReader['cadence'];
  onOpen: GoalSurfaceReader['onOpen'];
  onAddMonitor?: () => void;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const pulse = goalPulse(detail, turns?.readFailed ? null : turns?.snapshot, latestProgress, now, latestProgressAt);
  const sinceText = since?.material
    ? t('loopx.sinceLine', since.newlyDone, since.newDecisions, since.newlyBlocked, since.resultsReturned) : null;
  const recent = sinceText ?? pulse.recent;
  if (finished || stopped || (!active && !pulse.monitorCount && !pulse.autoCount && !pulse.recent && !sinceText)) return null;

  const auto = pulse.autoRunning ? t('loopx.pulse.autoRunning')
    : pulse.autoQueued ? t('loopx.pulse.autoQueued')
      : pulse.autoCount > 0
        ? pulse.autoCountExact ? t('loopx.pulse.autoTurns', pulse.autoCount)
          : t('loopx.pulse.autoTurnsAtLeast', pulse.autoCount)
        : pulse.autoIdle ? t('loopx.pulse.autoIdle') : null;
  const nextAt = pulse.nextMonitor?.nextDueAt ?? null;
  const monitor = !detail ? null : !pulse.monitorsComplete
    ? pulse.dueCount > 0 ? t('loopx.pulse.monitorsDuePartial', pulse.dueCount) : t('loopx.pulse.monitorsPartial')
    : pulse.dueCount > 0 ? t('loopx.pulse.monitorsDue', pulse.dueCount)
      : nextAt ? t('loopx.pulse.nextMonitor', formatWakeLabel(nextAt, now) ?? t('loopx.monitors.unscheduled'))
        : pulse.monitorCount > 0 ? t('loopx.pulse.monitorsUnscheduled') : t('loopx.pulse.noMonitors');
  const full = [auto, monitor, recent].filter(Boolean).join(' · ');
  const budgetLeft = pulse.budgetRatio != null ? Math.max(0, Math.round((1 - pulse.budgetRatio) * 100)) : null;
  const { machineAvailable = true, ...cadenceContext } = cadence ?? {};
  const cadenceThreads = cadence?.threads ?? [];
  const writableCadenceThreads = cadenceThreads.filter(thread => isWritableCadenceThread(thread, goalId));
  const cadenceThreadId = cadenceContext.threadId
    ?? (writableCadenceThreads.length === 1 ? writableCadenceThreads[0].id : undefined);
  return <details className="gs-pulse" data-testid="goal-long-horizon-pulse"
    data-pulse-state={pulse.autoRunning ? 'running' : pulse.dueCount > 0 ? 'due' : 'quiet'}>
    <summary aria-label={full || t('loopx.pulse.label')}>
      <IconActivity size={15} />
      <span className="gs-pulse-text" title={full}>
        {auto && <span className="gs-pulse-auto" data-running={pulse.autoRunning || undefined}>{auto}</span>}
        {auto && monitor && <i aria-hidden="true">·</i>}
        {monitor && <span className="gs-pulse-monitor">{monitor}</span>}
        {(auto || monitor) && recent && <i aria-hidden="true">·</i>}
        {recent && <span className="gs-pulse-recent">{goalDisplayTitle(recent)}</span>}
      </span>
      <IconChevron size={14} />
    </summary>
    <div className="gs-pulse-body">
      {(pulse.last || budgetLeft != null || (pulse.tokensUsed != null && budgetLeft == null)) && <div className="gs-pulse-budget">
        {pulse.last && <span>{t('loopx.home.turn', pulse.last.turnNumber)}</span>}
        {budgetLeft != null && <span>{t('loopx.home.remaining', budgetLeft)}</span>}
        {budgetLeft == null && pulse.tokensUsed != null && <span>{t('turns.usage', formatNumber(pulse.tokensUsed))}</span>}
      </div>}
      {sinceText && <p className="gs-pulse-since-full">{sinceText}</p>}
      {pulse.recent && <p className="gs-pulse-latest">{goalDisplayTitle(pulse.recent)}</p>}
      {pulse.secondaryRecent && <p className="gs-pulse-since-full">{goalDisplayTitle(pulse.secondaryRecent)}</p>}
      {(pulse.monitorCount > 0 || (detail && !pulse.monitorsComplete)) && <div className="gs-pulse-monitors">
        {pulse.monitorCount > 0 && <div className="gs-pulse-section-title">{t('loopx.monitors.lane')}<span>{pulse.monitorCount}</span></div>}
        {pulse.monitorCount > 0 && <ul>
          {detail!.monitors.slice(0, 3).map(item => {
            const due = item.nextDueAt ? formatWakeLabel(item.nextDueAt, now) : t('loopx.monitors.unscheduled');
            return <li key={item.todoId} data-monitor-id={item.todoId}>
              <span>{goalDisplayTitle(item.title)}</span>
              <time dateTime={item.nextDueAt ?? undefined}>{due}</time>
            </li>;
          })}
        </ul>}
        {detail && !pulse.monitorsComplete && <p className="gs-pulse-partial">{t('loopx.pulse.monitorsPartialHelp')}</p>}
        {(pulse.monitorCount > 3 || (detail && !pulse.monitorsComplete)) && <button type="button" className="gs-pulse-link" onClick={() => onOpen('tasks')}>
          {!pulse.monitorsComplete ? t('loopx.pulse.openTasks') : t('loopx.pulse.allMonitors', pulse.monitorCount)}
        </button>}
      </div>}
      <div className="gs-pulse-controls">
        {cadence && <GoalAutomationCadence token={token} goalId={goalId} {...cadenceContext} threadId={cadenceThreadId} machineAvailable={machineAvailable} />}
        {onAddMonitor && <button type="button" className="ghost gs-pulse-add" onClick={onAddMonitor}>
          <IconPlus size={14} />{t('loopx.pulse.addMonitor')}
        </button>}
      </div>
    </div>
  </details>;
}

/** The reader owns navigation and owner-gate adjudication. A saved layout can neither supply this action nor run it. */
export function GoalSurfaceOverview({
  reader,
  token,
  detail,
  detailFailed = false,
  surfaceStale = false,
  data,
  sinceChanges,
  gateResolved: controlledGateResolved,
  onGateResolvedChange,
  liveTree: controlledLiveTree,
  onLiveTreeChange,
  onChanged,
  children,
}: {
  reader: GoalSurfaceReader;
  token?: string;
  detail?: LoopxGoalDetail;
  detailFailed?: boolean;
  surfaceStale?: boolean;
  data: GoalSurfaceDataModel;
  sinceChanges?: { seenAt: string; items: readonly SinceChangeItem[]; onAcknowledge: () => void } | null;
  gateResolved?: boolean;
  onGateResolvedChange?: (resolved: boolean) => void;
  liveTree?: { goalId: string; tree: AcceptanceTreeView } | null;
  onLiveTreeChange?: (next: { goalId: string; tree: AcceptanceTreeView } | null) => void;
  onChanged?: () => void;
  children: ReactNode;
}) {
  const { goal, workspace, turns, onOpen } = reader;
  const actions = useContext(GoalItemActions);
  const [source, setSource] = useState(false);
  const [basis, setBasis] = useState(false);
  const [batch, setBatch] = useState(0);
  const [localLiveTree, setLocalLiveTree] = useState<{ goalId: string; tree: AcceptanceTreeView } | null>(null);
  const liveTree = controlledLiveTree !== undefined ? controlledLiveTree : localLiveTree;
  const setLiveTree = (next: { goalId: string; tree: AcceptanceTreeView } | null) => {
    setLocalLiveTree(next);
    onLiveTreeChange?.(next);
  };
  const [gateBusy, setGateBusy] = useState(false);
  const [gateError, setGateError] = useState('');
  const [localGateResolved, setLocalGateResolved] = useState(false);
  const gateResolved = controlledGateResolved ?? localGateResolved;
  const setGateResolved = (next: boolean) => {
    setLocalGateResolved(next);
    onGateResolvedChange?.(next);
  };
  const gateFlight = useRef(false);
  const gateAttemptSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const submittedGateIdRef = useRef<string | null>(null);
  const scope = `${getLoopxHostId() ?? ''}\0${token ?? ''}\0${goal.goalId}`;
  const scopeRef = useRef(scope);
  scopeRef.current = scope;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      gateAttemptSeqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    gateAttemptSeqRef.current += 1;
    gateFlight.current = false;
    submittedGateIdRef.current = null;
    setGateBusy(false);
    setGateError('');
    setLocalGateResolved(false);
    setLocalLiveTree(null);
  }, [scope]);

  const surfaceTree = data.acceptanceTree ?? null;
  const detailTree = reader.tree ?? null;
  const baseTree = surfaceTree && detailTree
    ? (detailTree.revision > surfaceTree.revision ? detailTree : surfaceTree)
    : (surfaceTree ?? detailTree);
  const tree = liveTree && liveTree.goalId === goal.goalId
    && (!baseTree || liveTree.tree.revision >= baseTree.revision)
    ? liveTree.tree
    : baseTree;
  useEffect(() => {
    if (liveTree && liveTree.goalId === goal.goalId && baseTree && baseTree.revision > liveTree.tree.revision) {
      setLiveTree(null);
    }
    if (gateResolved && tree?.pendingOwnerGate) {
      setGateResolved(false);
    }
  }, [liveTree, baseTree, goal.goalId, gateResolved, tree?.pendingOwnerGate]);

  const { directions, reading, scene } = goalHome(detail ?? null, goal.objective ? goal : { ...goal, objective: goal.title }, tree, data);
  const [step, ...ideas] = directions;
  const pages = Math.ceil(ideas.length / 2);
  const page = batch < pages ? batch : 0;
  const title = goalDisplayTitle(goal.title || data.goal.title, goal.objective);
  const status = detail?.status ?? goal.status;
  const finished = ['done', 'completed', 'archived'].includes(status) || goal.activationState === 'archived';
  const stopped = goal.activationState === 'stopped' || status === 'stopped';
  const gate = turns?.readFailed ? undefined : turns?.turns.find(turn => turn.gate && turn.status === 'needs_user')?.gate;
  const decision = tree?.pendingOwnerGate ?? null;
  const canResolveGate = Boolean(reader.writable && token && goal.activationState === 'active' && !finished && !stopped);
  const canResolveGateRef = useRef(canResolveGate);
  canResolveGateRef.current = canResolveGate;
  useEffect(() => {
    if (!canResolveGate) {
      gateAttemptSeqRef.current += 1;
      if (gateFlight.current) {
        gateFlight.current = false;
        setGateBusy(false);
      }
    }
  }, [canResolveGate]);
  const tasks = data.executionTasks;
  const activity = executionSummary(tasks, true);
  const acceptanceGates = tree?.gates.length ? {
    passed: tree.gates.filter(row => row.verdict === 'passed').length,
    total: tree.gates.length,
  } : null;
  const checks = acceptanceGates
    ? t('loopx.accept.tree.gatesSummary', acceptanceGates.passed, acceptanceGates.total) : null;
  const active = !!(activity || data.latestProgress || checks);
  const attention = decision || gate || scene === 'decision' ||
    ['blocked', 'pending_approval', 'awaiting_approval', 'active_state_user_gate', 'active_state_user_todo'].includes(status);
  const since = useSinceLooked(detail, goal.goalId, !finished && !stopped);
  const idle = finished || stopped || (!active && (status === 'connected_without_run' || status === 'idle'));
  const surfaceState = resolveSurfaceOverviewState({ detail, detailFailed, surfaceStale, status, data, tree, active });
  const candidates = active ? [step?.title ?? executionNext(tasks)?.title, data.goal.recommendedAction]
    : [data.goal.recommendedAction, step?.title];
  const line = selectGoalSummary(title, candidates.map(s => s && goalDisplayTitle(s)));
  const next = decision ? t('loopx.home.owner') : gate ? goalDisplayTitle(gate.prompt)
    : finished ? t('loopx.home.reviewResults') : line || (active ? t('loopx.home.reviewResults') : t('loopx.home.slice'));
  const proof = decision?.reason || gate?.reasonSummary || (finished ? goal.latestOutcome : step?.reason || step?.evidence)
    || data.evidence?.[0]?.detail || goal.objective || detail?.recommendedAction;
  const metricUnavailable = Boolean(reading && reading.freshness === 'unavailable');
  const metricStale = Boolean(reading && reading.freshness === 'stale');
  const metricUnknown = Boolean(reading && !metricUnavailable && reading.current == null);
  const metric = reading && reading.current != null && !metricUnavailable
    ? [reading.label, formatNumber(reading.current), reading.unit].filter(Boolean).join(' ')
    : reading
      ? `${reading.label} —`
      : null;
  const metricStateChip = metricUnavailable
    ? { state: 'unavailable' as const, label: t('a2ui.metric.unavailable') }
    : metricStale
      ? { state: 'stale' as const, label: t('a2ui.metric.stale') }
      : metricUnknown
        ? { state: 'unknown' as const, label: t('a2ui.metric.noReading') }
        : null;
  const caption = active ? metric : [data.goal.todoProgress, metric].filter(Boolean).join(' · ') || step?.reason;

  const handleResolveOwnerGate = async (choice: 'approve' | 'reject') => {
    if (gateFlight.current || !canResolveGate || !decision || !token) return;
    const targetGoalId = goal.goalId;
    const targetScope = scopeRef.current;
    const expectedGateId = decision.gateId;
    const attemptSeq = ++gateAttemptSeqRef.current;
    gateFlight.current = true;
    submittedGateIdRef.current = null;
    setGateBusy(true);
    setGateError('');
    try {
      const readback = await readAcceptance(token, targetGoalId);
      if (!mountedRef.current || scopeRef.current !== targetScope || !canResolveGateRef.current || gateAttemptSeqRef.current !== attemptSeq) return;
      const liveGateId = readback.contract?.acceptanceTree?.pendingOwnerGate?.gateId ?? null;
      if (liveGateId !== expectedGateId) {
        if (readback.contract?.acceptanceTree) {
          setLiveTree({ goalId: targetGoalId, tree: readback.contract.acceptanceTree });
        }
        throw new Error('stale_owner_gate');
      }
      const resolved = await resolveTreeOwnerGate(token, targetGoalId, choice, readback.providerRevision);
      if (scopeRef.current !== targetScope) return;
      submittedGateIdRef.current = expectedGateId;
      const nextTree = resolved.contract?.acceptanceTree ?? (await readAcceptance(token, targetGoalId)).contract?.acceptanceTree ?? null;
      if (scopeRef.current !== targetScope) return;
      if (!nextTree) {
        setGateResolved(false);
        setGateError(t('loopx.accept.unconfirmed'));
        return;
      }
      setLiveTree({ goalId: targetGoalId, tree: nextTree });
      if (nextTree.pendingOwnerGate?.gateId === expectedGateId) {
        setGateResolved(false);
        setGateError(t('loopx.accept.unconfirmed'));
      } else {
        submittedGateIdRef.current = null;
        setGateResolved(true);
      }
      onChanged?.();
    } catch {
      if (scopeRef.current === targetScope) setGateError(t('loopx.accept.unconfirmed'));
    } finally {
      if (scopeRef.current === targetScope) {
        gateFlight.current = false;
        setGateBusy(false);
      }
    }
  };

  const handleRecheckOwnerGate = async () => {
    if (gateFlight.current || !token) return;
    const targetGoalId = goal.goalId;
    const targetScope = scopeRef.current;
    gateFlight.current = true;
    setGateBusy(true);
    try {
      const readback = await readAcceptance(token, targetGoalId);
      if (scopeRef.current !== targetScope) return;
      const nextTree = readback.contract?.acceptanceTree ?? null;
      if (!nextTree) {
        setGateError(t('loopx.accept.unconfirmed'));
        return;
      }
      setLiveTree({ goalId: targetGoalId, tree: nextTree });
      setGateError('');
      if (submittedGateIdRef.current && nextTree.pendingOwnerGate?.gateId !== submittedGateIdRef.current) {
        submittedGateIdRef.current = null;
        setGateResolved(true);
      }
      onChanged?.();
    } catch {
      if (scopeRef.current === targetScope) setGateError(t('loopx.accept.unconfirmed'));
    } finally {
      if (scopeRef.current === targetScope) {
        gateFlight.current = false;
        setGateBusy(false);
      }
    }
  };

  const open = () => {
    if (decision) onOpen('acceptance', { acceptance: { ownerId: decision.gateId } });
    else if (actions) actions.discuss(t('loopx.tasks.next', next));
    else onOpen('tasks', { task: step?.task });
  };
  const last = turns?.readFailed ? undefined : turns?.turns.at(-1);
  return <div className="gs-overview" data-tint={attention ? 'decision' : idle ? 'idle' : 'work'} data-surface-state={surfaceState}>
    <header className="gs-hero">
      <GoalHorizon />
      <button type="button" aria-expanded={source} onClick={() => setSource(!source)}>
        <IconTarget size={16} />{t('loopx.home.read')}<IconChevron size={14} open={source} />
      </button>
      <h1>{title}</h1>
      <p role="status">
        {[(!active || finished || stopped) && goalDisplayTitle(data.goal.status || t('loopx.goal.status.unknown')),
          active && (decision || gate || scene === 'decision') && t('loopx.goalsPage.filterNeedsYou'),
          checks, activity, !checks && !activity && data.latestProgress && t('loopx.delivery.progress')].filter(Boolean).join(' · ')}
        {surfaceStale && <span className="gs-state-chip" data-state="stale">{t('a2ui.source.stale')}</span>}
      </p>
      {acceptanceGates && acceptanceGates.total >= 1 ? <div className="gs-progress" aria-label={checks!}>
        <span>{`${acceptanceGates.passed}/${acceptanceGates.total}`}</span>
        <span className="goals-micro" aria-hidden="true">{progressSegments(acceptanceGates.passed, acceptanceGates.total, 12).map((done, i) =>
          <i key={i} data-done={done || undefined} />)}</span>
      </div> : tasks && tasks.total >= 2 && <div className="gs-progress">
        <span>{t('loopx.delivery.ratio', tasks.completed, tasks.total)}</span>
        <span className="goals-micro" aria-hidden="true">{progressSegments(tasks.completed, tasks.total, 12).map((done, i) =>
          <i key={i} data-done={done || undefined} />)}</span>
      </div>}
      <LongHorizonPulse goalId={goal.goalId} token={token} detail={detail} turns={turns} latestProgress={data.latestProgress}
        latestProgressAt={data.progressAt} since={since} active={active} finished={finished} stopped={stopped} cadence={reader.cadence} onOpen={onOpen}
        onAddMonitor={actions ? () => actions.discuss(t('loopx.pulse.addMonitorPrompt')) : undefined} />
      {(finished || stopped) && data.latestProgress && <p className="gs-latest" title={data.latestProgress}>{data.latestProgress}</p>}
      {source && <div className="gs-original">
        <GoalSource goalId={goal.goalId} token={token} summary={goal.objective || goal.title} />
        {workspace && <p>{t('loopx.goal.workspace')} · <code>{workspace}</code></p>}
      </div>}
    </header>
    {sinceChanges && sinceChanges.items.length > 0 && <SinceLastViewStrip {...sinceChanges} />}
    <GoalDispatchOverview {...reader} goalId={goal.goalId} detail={detail} />
    <GoalPendingUserTodos detail={detail} fallbackOpenCount={reader.openUserTodoCount} onOpen={onOpen} />
    {gateResolved && !decision && (
      <p className="gs-decision-resolved" data-testid="gs-decision-resolved" role="status">
        <IconCheckCircle size={15} />
        <span>{t('loopx.accept.tree.ownerGateResolved')}</span>
        <button type="button" className="gs-decision-dismiss" aria-label={t('common.close')} onClick={() => setGateResolved(false)}>
          <IconClose size={13} />
        </button>
      </p>
    )}
    {gateError && !decision && (
      <p className="gs-decision-error" data-testid="gs-decision-error" role="alert">{gateError}</p>
    )}
    {decision ? (
      <section className="gs-focus">
        <div className="gs-decision-frame" data-testid="gs-decision-frame" role="region" aria-label={t('loopx.accept.tree.ownerGateTitle')}>
          <div className="gs-between">
            <strong><IconAlertTriangle size={16} />{t('loopx.home.owner')}</strong>
          </div>
          <p className="gs-decision-title">{t('loopx.accept.tree.ownerGateTitle')}</p>
          <p className="gs-decision-reason">{decision.reason}</p>
          {decision.violations.length > 0 && (
            <ul className="gs-decision-violations">
              {decision.violations.map((v, idx) => (
                <li key={`${v.code}-${v.subject}-${idx}`}>{v.detail || v.code}</li>
              ))}
            </ul>
          )}
          <details className="acceptance-tree-tech">
            <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
            <div className="acceptance-tree-tech-body">
              <code>{decision.gateId} · {decision.requestedBy}</code>
              {decision.requestedAt && <span>{decision.requestedAt}</span>}
              {decision.violations.map((v, idx) => <code key={`${v.code}-${v.subject}-${idx}`}>{v.code} · {v.subject}</code>)}
            </div>
          </details>
          {gateError && (
            <div className="gs-decision-error" data-testid="gs-decision-error" role="alert">
              <span>{gateError}</span>
              {token && (
                <button
                  type="button"
                  className="gs-decision-open"
                  data-testid="gs-decision-recheck"
                  disabled={gateBusy}
                  onClick={() => void handleRecheckOwnerGate()}
                >
                  {t('common.retry')}
                </button>
              )}
            </div>
          )}
          <div className="gs-decision-actions">
            {canResolveGate && (
              <>
                <button
                  type="button"
                  className="gs-decision-primary"
                  data-testid="gs-decision-reject"
                  disabled={gateBusy}
                  onClick={() => void handleResolveOwnerGate('reject')}
                >
                  {gateBusy ? t('a2ui.action.working') : t('loopx.accept.tree.ownerGateReject')}
                </button>
                <button
                  type="button"
                  className="gs-decision-secondary"
                  data-testid="gs-decision-approve"
                  disabled={gateBusy}
                  onClick={() => void handleResolveOwnerGate('approve')}
                >
                  {t('loopx.accept.tree.ownerGateApprove')}
                </button>
              </>
            )}
            <button
              type="button"
              className="gs-decision-open"
              data-testid="gs-decision-open-acceptance"
              disabled={gateBusy}
              onClick={() => onOpen('acceptance', { acceptance: { ownerId: decision.gateId } })}
            >
              {t('loopx.accept.empty.open')}
            </button>
          </div>
        </div>
      </section>
    ) : (
      <section className="gs-focus">
        <div className="gs-between">
          <strong><IconList size={16} />{t('loopx.accept.next')}</strong>
          {proof && <button type="button" aria-expanded={basis} onClick={() => setBasis(!basis)}>
            <IconChevron size={14} open={basis} />{t('loopx.home.basis')}
          </button>}
        </div>
        <h2>{next}</h2>
        {(caption || metricStateChip) && <div className="gs-between gs-kpi">
          <span className="gs-kpi-main">
            {caption && <span>{goalDisplayTitle(caption)}</span>}
            {metricStateChip && <span className="gs-state-chip" data-state={metricStateChip.state}>{metricStateChip.label}</span>}
          </span>
          {reading && !metricUnavailable && <Sparkline points={reading.history} />}
        </div>}
        {basis && <p className="gs-proof">{proof}</p>}
        <button type="button" className="gs-continue" onClick={open}>
          {!actions ? t('loopx.tabTasks') : gate ? t('loopx.home.respond') : t('loopx.home.continue')}
          <IconArrowRight size={17} />
        </button>
      </section>
    )}
    <GoalVerification
      data={data}
      detail={detail}
      tree={tree}
      writable={canResolveGate}
      busy={gateBusy}
      hideOwnerGate={Boolean(decision)}
      onResolveOwnerGate={canResolveGate ? choice => void handleResolveOwnerGate(choice) : undefined}
      onOpenAcceptance={() => onOpen('acceptance')}
    />
    {last && (last.status === 'verified' || last.status === 'completed') && !!last.artifacts?.length &&
      <section className="gs-card gs-products">
        <h3 className="gs-title">{goalDisplayTitle(last.evidenceSummary || last.title)}</h3>
        {last.artifacts.map((item, i) => <GoalArtifact key={i} item={item} onOpenFile={actions?.openFile} />)}
      </section>}
    <GoalConversationsList goalId={goal.goalId} goalTitle={goal.title} conversations={reader.conversations}
      agents={reader.agents} onSelectConversation={reader.onSelectConversation} onNewConversation={reader.onNewConversation} />
    {children}
    {actions && ideas.length > 0 && <section className="gs-directions">
      <div className="gs-between">
        <h2 className="gs-title">{t('loopx.home.explore')}</h2>
        {pages > 1 && <button type="button" onClick={() => setBatch((page + 1) % pages)}>
          <IconRefresh size={15} />{t('loopx.home.refresh')} · {page + 1}/{pages}
        </button>}
      </div>
      <div className="gs-ideas" aria-live="polite">
        {ideas.slice(page * 2, page * 2 + 2).map(row => <button type="button" key={row.id}
          onClick={() => actions.discuss(draftQuestion(row))}>
          <IdeaArt row={row} /><span>{goalDisplayTitle(row.title)}</span><IconExternal size={14} />
        </button>)}
      </div>
    </section>}
  </div>;
}
