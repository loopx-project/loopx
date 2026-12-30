import { GoalDispatchOverview, type GoalDispatchProps } from './GoalDispatchedAgentsStrip';
import { useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type { Thread } from '../api';
import { GoalConversationsList, type GoalConversationActions } from './GoalConversationsList';
import type { GoalSurfaceDataModel } from '../a2ui/goal-surface';
import type { SinceChangeItem } from '../a2ui/since-last-view';
import { formatDateTime, formatNumber, t } from '../i18n';
import { gateCounts, technicalAcceptanceTree, summarizeGateCandidateScope, summarizeOutcomeRequirements, type AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail, LoopxTodoItem } from '../loopx/goal-detail';
import { isTaskDone } from '../loopx/tasks';
import { goalHome, goalPulse, type HomeDestination, type HomeTarget } from '../loopx/goal-home';
import { executionNext, executionSummary, goalDisplayTitle, passedCandidateLabel, progressSegments, selectGoalSummary } from '../loopx/goal-summary';
import { formatWakeLabel } from '../loopx/next-wake';
import {
  buildSeenMarker, compareSeenMarker, goalSeenInput, readSeenMarker, seenMarkerStorage, seenMarkerStorageKey,
  writeSeenMarker, type SinceYouLookedDelta,
} from '../loopx/since-you-looked';
import { getLoopxHostId } from '../loopx/host-url';
import { isWritableCadenceThread } from '../loopx/automation-cadence';
import type { LoopxGoal } from '../loopx/status';
import { draftQuestion, GoalMemberRecords, GoalSource } from './GoalHome';
import { GoalVerification } from './GoalAcceptance';
import { GoalOutcomesTree, outcomeCheckLabels } from './GoalOutcomesTree';
import { GoalHorizon, IdeaArt } from './GoalHomeArt';
import type { GoalTurns } from './GoalInlineTurns';
import { GoalArtifact, GoalItemActions } from './GoalItemActions';
import { GoalAutomationCadence, type CadenceContext } from './GoalAutomationCadence';
import { Sparkline } from './GoalSurfaceCatalog';
import { IconActivity, IconArrowRight, IconChevron, IconExternal, IconList, IconPlus, IconRefresh, IconTarget } from './icons';

export interface GoalSurfaceReader extends GoalConversationActions, GoalDispatchProps {
  conversations?: Thread[];
  threads?: readonly Thread[];
  goal: LoopxGoal;
  workspace?: string | null;
  tree: AcceptanceTreeView | null;
  turns?: GoalTurns;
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
  focusedUserTodoId,
  onOpen,
}: {
  detail?: LoopxGoalDetail;
  fallbackOpenCount?: number;
  focusedUserTodoId?: string;
  onOpen: GoalSurfaceReader['onOpen'];
}) {
  const { openCount, items } = pendingUserTodosOf(detail, fallbackOpenCount);
  if (openCount <= 0) return null;
  if (openCount === 1 && items.length === 1 && items[0].id === focusedUserTodoId) return null;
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

/** The reader owns navigation. A saved layout can neither supply this action nor run it. */
export function GoalSurfaceOverview({ reader, token, detail, data, sinceChanges, children }: {
  reader: GoalSurfaceReader;
  token?: string;
  detail?: LoopxGoalDetail;
  data: GoalSurfaceDataModel;
  sinceChanges?: { seenAt: string; items: readonly SinceChangeItem[]; onAcknowledge: () => void } | null;
  children: ReactNode;
}) {
  const { goal, workspace, turns, onOpen } = reader;
  const actions = useContext(GoalItemActions);
  const [source, setSource] = useState(false);
  const [basis, setBasis] = useState(false);
  const [batch, setBatch] = useState(0);
  const tree = data.acceptanceTree ?? reader.tree;
  const { directions, reading, scene } = goalHome(detail ?? null, goal.objective ? goal : { ...goal, objective: goal.title }, tree, data);
  const [step, ...ideas] = directions;
  const pages = Math.ceil(ideas.length / 2);
  const page = batch < pages ? batch : 0;
  const title = goalDisplayTitle(goal.title || data.goal.title, goal.objective);
  const status = detail?.status ?? goal.status;
  const finished = ['done', 'completed', 'archived'].includes(status) || goal.activationState === 'archived';
  const gate = turns?.readFailed ? undefined : turns?.turns.find(turn => turn.gate && turn.status === 'needs_user')?.gate;
  const decision = tree?.pendingOwnerGate;
  const tasks = data.executionTasks;
  const activity = executionSummary(tasks, true);
  const technical = technicalAcceptanceTree(tree);
  const acceptanceGates = technical?.gates.length ? gateCounts(technical) : null;
  const gateScope = technical?.gates.length ? summarizeGateCandidateScope(technical.gates) : null;
  const observation = goal.acceptance?.goalId === goal.goalId ? goal.acceptance : null;
  const coverageNotice = observation?.coverage === 'unavailable' ? t('loopx.accept.unavailable')
    : observation?.truncated || observation?.missingSources.length ? t('loopx.home.partialAcceptance') : null;
  const outcomes = observation?.coverage === 'unavailable' ? [] : observation?.contract?.outcomes ?? [];
  const outcomeSummary = outcomes.length > 0
    ? summarizeOutcomeRequirements(outcomes)
    : null;
  const isOngoingGoal = Boolean(
    outcomeSummary && (outcomeSummary.totalOutcomes >= 2 || outcomeSummary.outcomesWithGaps > 0),
  );
  const checks = acceptanceGates
    ? t('loopx.accept.tree.gatesSummary', acceptanceGates.passed, acceptanceGates.total) : null;
  const active = !!(activity || data.latestProgress || checks || outcomeSummary);
  const attention = decision || gate || scene === 'decision' ||
    ['blocked', 'pending_approval', 'awaiting_approval', 'active_state_user_gate', 'active_state_user_todo'].includes(status);
  const stopped = goal.activationState === 'stopped' || status === 'stopped';
  const since = useSinceLooked(detail, goal.goalId, !finished && !stopped);
  const idle = finished || stopped || (!active && (status === 'connected_without_run' || status === 'idle'));
  const userStep = !gate && !decision && !finished && scene === 'decision' && step?.destination === 'tasks';
  const candidates = active || userStep ? [step?.title ?? executionNext(tasks)?.title, data.goal.recommendedAction]
    : [data.goal.recommendedAction, step?.title];
  const line = selectGoalSummary(title, candidates.map(s => s && goalDisplayTitle(s)));
  const next = decision ? t('loopx.home.owner') : gate ? goalDisplayTitle(gate.prompt)
    : finished ? t('loopx.home.reviewResults') : line || (active ? t('loopx.home.reviewResults') : t('loopx.home.slice'));
  const proof = decision?.reason || gate?.reasonSummary || (finished ? goal.latestOutcome : step?.reason || step?.evidence)
    || data.evidence?.[0]?.detail || goal.objective || detail?.recommendedAction;
  const metric = reading && reading.current != null
    ? [reading.label, formatNumber(reading.current), reading.unit, reading.freshness === 'stale' && t('a2ui.metric.stale')].filter(Boolean).join(' ')
    : null;
  const caption = active ? metric : [data.goal.todoProgress, metric].filter(Boolean).join(' · ') || step?.reason;
  const openAcceptance = !gate && !finished && step?.destination === 'acceptance';
  const open = () => {
    if (decision) onOpen('acceptance', { acceptance: { ownerId: decision.gateId } });
    else if (openAcceptance) onOpen('acceptance', { acceptance: step.acceptance });
    else if (userStep) onOpen('tasks', { task: step.task });
    else if (actions) actions.discuss(t('loopx.tasks.next', next));
    else onOpen('tasks', { task: step?.task });
  };
  const statusLine = [...new Set([
    (finished || stopped || (!active && !isOngoingGoal)) && goalDisplayTitle(data.goal.status || t('loopx.goal.status.unknown')),
    (decision || gate || scene === 'decision') && t('loopx.goalsPage.filterNeedsYou'),
    coverageNotice,
    observation?.coverage !== 'unavailable' && observation?.contract?.historicalOutcomes && t('loopx.outcomes.outsideLifetime'),
    !isOngoingGoal && checks,
    !isOngoingGoal && activity,
    !isOngoingGoal && !checks && !activity && data.latestProgress && t('loopx.delivery.progress'),
  ].filter(Boolean))].join(' · ');
  const last = turns?.readFailed ? undefined : turns?.turns.at(-1);
  return <div className="gs-overview" data-tint={attention ? 'decision' : idle ? 'idle' : 'work'}>
    <header className="gs-hero">
      <GoalHorizon />
      <button type="button" aria-expanded={source} onClick={() => setSource(!source)}>
        <IconTarget size={16} />{t('loopx.home.read')}<IconChevron size={14} open={source} />
      </button>
      <h1>{title}</h1>
      {statusLine && <p role="status">{statusLine}</p>}
      {isOngoingGoal && outcomeSummary ? (
        <div className="gs-dimensions" data-testid="goal-progress-dimensions">
          <div className="gs-dimension" data-dimension="outcomes">
            <span className="gs-dim-label">{t('loopx.progress.dim.outcomes')}</span>
            <strong className="gs-dim-value">
              {t('loopx.progress.dim.outcomesSummary', outcomeSummary.accepted, outcomeSummary.totalRequirements)}
            </strong>
            <span className="gs-dim-meta">
              {[
                outcomeSummary.failed > 0 && t('loopx.progress.dim.outcomesFailed', outcomeSummary.failed),
                outcomeSummary.agentSelfReportedMet > 0 && t('loopx.progress.dim.outcomesSelfReview', outcomeSummary.agentSelfReportedMet),
                outcomeSummary.historicalMet > 0 && t('loopx.outcomes.historicalMet', outcomeSummary.historicalMet),
                outcomeSummary.unknownBasisMet > 0 && t('loopx.outcomes.unknownBasisMet', outcomeSummary.unknownBasisMet),
                ...outcomeCheckLabels(outcomeSummary).map(item => item.label),
                outcomeSummary.unverified > 0 && t('loopx.progress.dim.outcomesUnverified', outcomeSummary.unverified),
              ].filter(Boolean).join(' · ') || t('loopx.outcomes.summaryLine', outcomeSummary.totalOutcomes, outcomeSummary.totalRequirements)}
            </span>
          </div>
          {acceptanceGates && (
            <div className="gs-dimension" data-dimension="technical" data-mismatch={gateScope?.hasBasisMismatch || undefined}>
              <span className="gs-dim-label">{t('loopx.progress.dim.technical')}</span>
              <strong className="gs-dim-value">{`${acceptanceGates.passed}/${acceptanceGates.total}`}</strong>
              <span className="gs-dim-meta">
                {gateScope?.passedCount
                  ? `${passedCandidateLabel(gateScope)}${gateScope.hasBasisMismatch ? ` · ${t('loopx.progress.dim.basisMismatch')}` : ` · ${t('loopx.progress.dim.historicalOnly')}`}`
                  : checks}
              </span>
            </div>
          )}
          {tasks && tasks.total > 0 && (
            <div className="gs-dimension" data-dimension="execution">
              <span className="gs-dim-label">{t('loopx.progress.dim.execution')}</span>
              <strong className="gs-dim-value">{t('loopx.delivery.ratio', tasks.completed, tasks.total)}</strong>
              {activity && <span className="gs-dim-meta">{activity}</span>}
            </div>
          )}
        </div>
      ) : acceptanceGates && acceptanceGates.total >= 1 ? <div className="gs-progress" aria-label={checks!}>
        <span>{`${acceptanceGates.passed}/${acceptanceGates.total}`}</span>
        {gateScope?.passedCount ? (
          <span className="gs-dim-candidate">
            {passedCandidateLabel(gateScope)}
          </span>
        ) : null}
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
    <GoalPendingUserTodos detail={detail} fallbackOpenCount={reader.openUserTodoCount}
      focusedUserTodoId={userStep ? step.task?.todoId : undefined} onOpen={onOpen} />
    <section className="gs-focus">
      <div className="gs-between">
        <strong><IconList size={16} />{t('loopx.accept.next')}</strong>
        {proof && <button type="button" aria-expanded={basis} onClick={() => setBasis(!basis)}>
          <IconChevron size={14} open={basis} />{t('loopx.home.basis')}
        </button>}
      </div>
      <h2>{next}</h2>
      {caption && <div className="gs-between gs-kpi">
        <span>{goalDisplayTitle(caption)}</span>
        {reading && <Sparkline points={reading.history} />}
      </div>}
      {basis && <p className="gs-proof">{proof}</p>}
      <button type="button" className="gs-continue" onClick={open}>
        {decision ? t('loopx.home.decision') : openAcceptance ? t('loopx.accept.title')
          : userStep ? (step.task ? t('entity.openTask') : t('loopx.tabTasks'))
          : !actions ? t('loopx.tabTasks') : gate ? t('loopx.home.respond') : t('loopx.home.continue')}
        <IconArrowRight size={17} />
      </button>
    </section>
    {detail && data.goal.id === goal.goalId && <GoalMemberRecords key={goal.goalId} goal={goal} detail={detail} onOpen={onOpen} />}
    {outcomes.length > 0 && (
      <GoalOutcomesTree key={`outcomes:${goal.goalId}`}
        outcomes={outcomes}
        registeredAgents={goal.registeredAgents}
        compact
        onOpenAcceptance={() => onOpen('acceptance')}
        onOpenRequirement={acceptance => onOpen('acceptance', { acceptance })}
        onOpenTask={(todoId, outcomeId) => onOpen('tasks', { task: { todoId, outcomeId } })}
      />
    )}
    <GoalDispatchOverview {...reader} goalId={goal.goalId} detail={detail} />
    <GoalVerification data={data} detail={detail} tree={technical} onOpenAcceptance={() => onOpen('acceptance')} />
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
