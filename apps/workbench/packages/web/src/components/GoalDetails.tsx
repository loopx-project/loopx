import { GoalDispatchOverview, type GoalDispatchProps } from './GoalDispatchedAgentsStrip';
import { TurnFeedback, TurnPermission, type GoalTurns } from './GoalInlineTurns';
import { Fragment, lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react';
import type { Api, Thread } from '../api';
import { type GoalSurfaceChangedEvent, readGoalSurfaceMode, surfaceModeStorage, writeGoalSurfaceMode } from '../a2ui/goal-surface';
import { failureLabel, loopxFailureOf, type LoopxAttention, type LoopxGoal } from '../loopx/status';
import { fetchGoalDetail, type LoopxGoalDetail } from '../loopx/goal-detail';
import { isGoalPaused } from '../loopx/goals-page';
import { getLoopxHostId } from '../loopx/host-url';
import { goalConversations, type GoalSection } from '../loopx/goal-navigation';
import type { HomeDestination, HomeTarget } from '../loopx/goal-home';
import { statusWord } from '../loopx/launch';
import { hasRegisteredExternalThreads, probeOriginalConversations, type OriginalConversationsProbe } from '../loopx/original-conversations';
import { quoteMarkdown } from '../clipboard';
import { formatDateTime, t } from '../i18n';
import { GoalReaderMenu } from './GoalReaderMenu';
import { goalDisplayTitle } from '../loopx/goal-summary';
import { GoalConversationsList, type GoalConversationActions } from './GoalConversationsList';
import { GoalTasks } from './GoalTasks';
import { GoalControllerProfile } from './GoalControllerProfile';
import { OriginalConversations } from './OriginalConversations';
import type { OpenGitRequest } from './TurnGitChangesCard';
import { GoalFiles } from './GoalFiles';
import { AcceptanceTreeAdaptiveCard, GoalAcceptance } from './GoalAcceptance';
import { GoalOutcomesTree } from './GoalOutcomesTree';
import { GoalProgressHero } from './GoalProgressHero';
import { ExplorationDraft, GoalHome, GoalMemberRecords, type HomeDraft } from './GoalHome';
import {
  createAcceptanceTreeReadArbiter,
  readAcceptance,
  resolveAcceptanceTreeView,
  resolveTreeOwnerGate,
  runGoalAcceptanceTree,
  technicalAcceptanceTree,
  type Contract,
  type AcceptanceTreeReadArbiter,
  type AcceptanceTreeReadAttempt,
  type AcceptanceTreeView,
} from '../loopx/acceptance';
import { GoalEvidenceCard } from './GoalEvidenceCard';
import { GoalResearch } from './GoalResearch';
import { GoalReports } from './GoalReports';
import { GoalGovernance } from './GoalGovernance';
import { Popover } from './Popover';
import { IconAlertTriangle, IconCheck, IconChevron, IconPlus, IconSurface } from './icons';

// A tab surviving an upgrade may request a module the new build no longer serves.
// Keep the already-loaded details reader reachable without reloading the user's workspace.
const GoalSurfaceRenderer = lazy(() => import('./GoalSurfaceRenderer').catch(() => ({
  default: ({ onClassic }: { onClassic: () => void }) => (
    <div className="goal-failure" role="alert">
      <span>{t('a2ui.state.moduleFailed')}</span>
      <button type="button" className="ghost" onClick={onClassic}>{t('a2ui.mode.hide')}</button>
    </div>
  ),
})));

type GoalDetailTabId = GoalSection | 'controller-profile';

/** High-frequency sections kept directly on the single-row reader navigation bar. */
const DIRECT_PRIMARY_TABS: readonly GoalDetailTabId[] = ['overview', 'acceptance', 'tasks'];

/** Heavy readers mount only after their section is opened, and stop reading when it closes. */
function GoalDetailSection({ label, children, initiallyOpen = false, forceOpenSignal = 0 }: { label: string; children: ReactNode; initiallyOpen?: boolean; forceOpenSignal?: number }) {
  const [open, setOpen] = useState(initiallyOpen);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (initiallyOpen) setOpen(true); }, [initiallyOpen]);
  useEffect(() => {
    if (!forceOpenSignal) return;
    setOpen(true);
    if (!trigger.current?.parentElement?.contains(document.activeElement)) trigger.current?.focus();
  }, [forceOpenSignal]);
  return <section className="goal-detail-section">
    <button ref={trigger} type="button" className="goal-detail-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
      <IconChevron size={12} open={open} /><span>{label}</span>
    </button>
    {open && <div className="goal-detail-body">{children}</div>}
  </section>;
}

/** The scoped overview is read only after its disclosure opens. */
export interface OverviewLiveTreeSnapshot {
  goalId: string;
  tree: AcceptanceTreeView;
  contract?: Contract;
  reader?: AcceptanceTreeReadArbiter;
  readId?: number;
}

export function reconcileOverviewAcceptanceTree(
  goalId: string,
  parentTree: AcceptanceTreeView | null,
  parentNativeRevision: number | null,
  liveSnapshot: OverviewLiveTreeSnapshot | null,
): AcceptanceTreeView | null {
  if (!liveSnapshot || liveSnapshot.goalId !== goalId) {
    return parentTree;
  }
  if (parentNativeRevision !== null && parentNativeRevision >= liveSnapshot.tree.revision) {
    return parentTree;
  }
  return liveSnapshot.tree;
}

export function mergeOverviewLiveTreeSnapshot(
  prev: OverviewLiveTreeSnapshot | null,
  targetGoalId: string,
  incoming: AcceptanceTreeView | null,
  options?: Pick<OverviewLiveTreeSnapshot, 'contract' | 'reader' | 'readId'> & { allowClear?: boolean; floorRevision?: number | null },
): OverviewLiveTreeSnapshot | null {
  if (prev?.reader !== options?.reader) prev = null;
  if (!incoming) {
    if (options?.allowClear && prev?.goalId === targetGoalId) {
      return null;
    }
    return prev;
  }
  if (
    options?.floorRevision !== undefined &&
    options.floorRevision !== null &&
    incoming.revision <= options.floorRevision
  ) {
    return prev && prev.goalId === targetGoalId && prev.tree.revision > options.floorRevision
      ? prev
      : null;
  }
  if (prev?.goalId === targetGoalId) {
    if (prev.tree.revision > incoming.revision) return prev;
    // Evidence can change without a revision bump. Compare reads only within this reader.
    if (prev.tree.revision === incoming.revision && prev.readId !== undefined &&
        options?.readId !== undefined && prev.readId > options.readId) return prev;
  }
  return { goalId: targetGoalId, tree: incoming, contract: options?.contract, reader: options?.reader, readId: options?.readId };
}

function GoalOverviewRead({
  children,
  dispatch,
  token,
  machineAvailable = true,
  goalId,
  refreshKey,
  goal,
  writable = false,
  compactOverview,
  onAskSteward,
  choice,
  draftEdits,
  onChoose,
  onDraft,
  onOpen,
  onMutated,
  onRefresh,
}: {
  children?: ReactNode;
  dispatch: GoalDispatchProps & { threads: readonly Thread[] };
  token?: string;
  machineAvailable?: boolean;
  goalId: string;
  refreshKey: number;
  goal?: LoopxGoal;
  writable?: boolean;
  compactOverview?: { hideStatus?: boolean; hideObjective?: boolean; hideTodoProgress?: boolean };
  onAskSteward?: (draft: string) => void;
  choice?: string;
  draftEdits: Record<string, string>;
  onChoose: (choice?: string) => void;
  onDraft: React.Dispatch<React.SetStateAction<HomeDraft | undefined>>;
  onOpen: (section: HomeDestination, target?: HomeTarget) => void;
  onMutated?: () => void;
  onRefresh?: () => void;
}) {
  const [read, setRead] = useState<{ reader: object; refreshKey: number; detail?: LoopxGoalDetail; error?: string } | null>(null);
  const [revision, setRevision] = useState(0);
  const [progressOpen, setProgressOpen] = useState(false);
  const [gateBusy, setGateBusy] = useState(false);
  const [treeRunning, setTreeRunning] = useState(false);
  const [snapshot, setSnapshot] = useState<OverviewLiveTreeSnapshot | null>(null);
  const [gateError, setGateError] = useState('');
  const gateFlight = useRef(false);
  const treeReadArbiter = useRef(createAcceptanceTreeReadArbiter());
  const goalIdRef = useRef(goalId);
  goalIdRef.current = goalId;
  const scope = `${token ?? ''}\0${goalId}`;
  const scopeRef = useRef(scope);
  if (scopeRef.current !== scope) {
    scopeRef.current = scope;
    treeReadArbiter.current = createAcceptanceTreeReadArbiter();
  }
  const liveTree = snapshot?.reader === treeReadArbiter.current ? snapshot : null;
  const canWrite = useRef(writable ? refreshKey : null);
  canWrite.current = writable ? refreshKey : null;
  const host = getLoopxHostId();
  const inScope = (targetGoalId: string, targetScope: string) =>
    goalIdRef.current === targetGoalId && scopeRef.current === targetScope;
  const stillWritable = (targetScope: string) => inScope(goalId, targetScope)
    && canWrite.current === refreshKey && host === getLoopxHostId();
  const parentAcceptance = goal?.goalId === goalId && goal.acceptance?.goalId === goalId ? goal.acceptance : null;
  const parentContract = parentAcceptance?.contract ?? null;
  const parentNativeRevision = parentContract?.acceptanceTree?.revision ?? null;
  const parentNativeRevisionRef = useRef<number | null>(parentNativeRevision);
  parentNativeRevisionRef.current = parentNativeRevision;
  const parentTree = parentContract ? resolveAcceptanceTreeView(parentContract) : null;
  const applyOverviewRead = (
    targetGoalId: string,
    targetScope: string,
    readArbiter: AcceptanceTreeReadArbiter,
    attempt: AcceptanceTreeReadAttempt,
    contract: Contract | null,
  ) => {
    const incoming = resolveAcceptanceTreeView(contract);
    if (!inScope(targetGoalId, targetScope)) return;
    if (!incoming) {
      if (!readArbiter.canClear(attempt)) return;
      readArbiter.recordClear(attempt);
    } else if (readArbiter.isSupersededByClear(attempt)) {
      return;
    }
    setSnapshot(prev =>
      mergeOverviewLiveTreeSnapshot(prev, targetGoalId, incoming, {
        reader: readArbiter, readId: attempt.id, contract: contract ?? undefined, allowClear: true,
        floorRevision: parentNativeRevisionRef.current,
      }),
    );
  };
  useEffect(() => {
    gateFlight.current = false;
    setGateBusy(false);
    setGateError('');
    setTreeRunning(false);
  }, [goalId, token]);
  useEffect(() => () => {
    goalIdRef.current = '';
  }, []);
  useEffect(() => {
    if (!liveTree) return;
    if (liveTree.goalId !== goalId || (parentNativeRevision !== null && parentNativeRevision >= liveTree.tree.revision)) {
      setSnapshot(null);
    }
  }, [goalId, liveTree, parentNativeRevision]);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const reader = treeReadArbiter.current;
    setRead(null);
    void fetchGoalDetail(token, goalId, { signal: controller.signal }).then(
      detail => { if (active) setRead({ reader, refreshKey, detail }); },
      cause => { if (active && !controller.signal.aborted) setRead({ reader, refreshKey, error: failureLabel(loopxFailureOf(cause)) }); },
    );
    return () => { active = false; controller.abort(); };
  }, [token, goalId, revision, refreshKey]);
  useEffect(() => {
    if (!token || !machineAvailable || parentContract !== null) return;
    let active = true;
    const controller = new AbortController();
    const targetGoalId = goalId;
    const targetScope = scope;
    const readArbiter = treeReadArbiter.current;
    const attempt = readArbiter.beginRead();
    void readAcceptance(token, targetGoalId, controller.signal)
      .then(readback => {
        if (!active || controller.signal.aborted) return;
        applyOverviewRead(targetGoalId, targetScope, readArbiter, attempt, readback.contract);
      })
      .catch(() => {
        if (active && inScope(targetGoalId, targetScope)) setGateError(t('loopx.accept.unavailable'));
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [token, machineAvailable, goalId, scope, parentContract]);
  const overviewTree = reconcileOverviewAcceptanceTree(goalId, parentTree, parentNativeRevision, liveTree);
  // Navigation shortcuts can share requirement IDs. Render the outcomes from the
  // same read as the selected tree, never count the shortcuts as checks.
  const treeContract = overviewTree !== parentTree ? liveTree?.contract : undefined;
  const outcomes = treeContract ? treeContract.outcomes
    : parentAcceptance?.coverage === 'unavailable' ? undefined : parentContract?.outcomes;
  const technical = technicalAcceptanceTree(overviewTree);
  const { detail = null, error } = read?.refreshKey === refreshKey && read.reader === treeReadArbiter.current ? read : {};
  const home = (detail || goal?.goalId === goalId) && <GoalHome token={token} goalId={goalId} detail={detail} refreshKey={refreshKey}
    goal={goal?.goalId === goalId ? goal : undefined} tree={overviewTree} outcomes={outcomes} failed={!!error}
    choice={choice} draftEdits={draftEdits} onChoose={onChoose} onOpen={onOpen} onDraft={onDraft} />;
  const agentsStrip = <GoalDispatchOverview {...dispatch} goalId={goalId} goal={goal} detail={detail} />;
  if (!detail) return <div className="goal-detail-overview">{home}{agentsStrip}{children}
    {error ? <div className="goal-failure goal-home-failure" role="alert">
      <IconAlertTriangle size={19} />
      <div><strong>{t('loopx.home.readFailed')}</strong><p>{error}</p></div>
      <button type="button" className="ghost" onClick={() => { setRevision(value => value + 1); onRefresh?.(); }}>{t('common.retry')}</button>
    </div>
      : <p className="goal-home-loading" role="status" aria-busy="true">{t('common.loading')}</p>}
  </div>;
  const observation = detail.hostTurns;
  const openTurns = observation?.threads.filter(row => row.state === 'turn_open').length ?? 0;
  const soonestMonitor = detail.monitors[0] ?? null;
  const nextWakeText = soonestMonitor?.nextDueAt
    ? (Date.parse(soonestMonitor.nextDueAt) <= Date.now()
        ? `${t('loopx.monitors.dueNow')} · ${formatDateTime(soonestMonitor.nextDueAt)}`
        : formatDateTime(soonestMonitor.nextDueAt))
    : t('loopx.monitors.unscheduled');
  const onOpenAcceptance = () => onOpen('acceptance', overviewTree?.pendingOwnerGate
    ? { acceptance: { ownerId: overviewTree.pendingOwnerGate.gateId } } : undefined);
  const handleOverviewOwnerGate = async (decision: 'approve' | 'reject') => {
    if (gateFlight.current || !writable || !overviewTree?.pendingOwnerGate) return;
    const targetGoalId = goalId;
    const targetScope = scope;
    const writeArbiter = treeReadArbiter.current;
    const expectedGateId = overviewTree.pendingOwnerGate.gateId;
    gateFlight.current = true;
    writeArbiter.beginAction();
    setGateBusy(true);
    setGateError('');
    try {
      const readback = await readAcceptance(token, targetGoalId);
      if (!stillWritable(targetScope)) return;
      const liveGateId = readback.contract?.acceptanceTree?.pendingOwnerGate?.gateId ?? null;
      if (liveGateId !== expectedGateId) {
        throw new Error('stale_owner_gate');
      }
      const resolved = await resolveTreeOwnerGate(token, targetGoalId, decision, readback.providerRevision);
      if (!inScope(targetGoalId, targetScope)) return;
      const nextTree = resolved.contract?.acceptanceTree ?? null;
      if (nextTree) {
        setSnapshot(prev =>
          mergeOverviewLiveTreeSnapshot(prev, targetGoalId, nextTree, {
            reader: writeArbiter, contract: resolved.contract ?? undefined,
            floorRevision: parentNativeRevisionRef.current,
          }),
        );
      }
      setRevision(v => v + 1);
      onMutated?.();
    } catch {
      if (inScope(targetGoalId, targetScope)) setGateError(t('loopx.accept.unconfirmed'));
    } finally {
      writeArbiter.endAction();
      if (inScope(targetGoalId, targetScope)) {
        gateFlight.current = false;
        setGateBusy(false);
      }
    }
  };
  const handleOverviewRunTree = async () => {
    if (gateFlight.current || !writable || !overviewTree) return;
    const targetGoalId = goalId;
    const targetScope = scope;
    const writeArbiter = treeReadArbiter.current;
    gateFlight.current = true;
    writeArbiter.beginAction();
    setTreeRunning(true);
    setGateError('');
    try {
      const readback = await readAcceptance(token, targetGoalId);
      if (!stillWritable(targetScope)) return;
      const ran = await runGoalAcceptanceTree(token, targetGoalId, readback.providerRevision, { run_mounted_packs: true });
      if (!inScope(targetGoalId, targetScope)) return;
      const nextTree = ran.contract?.acceptanceTree ?? null;
      if (nextTree) {
        setSnapshot(prev =>
          mergeOverviewLiveTreeSnapshot(prev, targetGoalId, nextTree, {
            reader: writeArbiter, contract: ran.contract ?? undefined,
            floorRevision: parentNativeRevisionRef.current,
          }),
        );
      }
      setRevision(v => v + 1);
      onMutated?.();
    } catch {
      if (inScope(targetGoalId, targetScope)) setGateError(t('loopx.accept.unconfirmed'));
    } finally {
      writeArbiter.endAction();
      if (inScope(targetGoalId, targetScope)) {
        gateFlight.current = false;
        setTreeRunning(false);
      }
    }
  };
  const handleManualRefresh = () => {
    setRevision(value => value + 1);
    onRefresh?.();
    if ((liveTree && liveTree.goalId === goalId) || overviewTree || (Boolean(token) && machineAvailable)) {
      const targetGoalId = goalId;
      const targetScope = scope;
      const readArbiter = treeReadArbiter.current;
      const attempt = readArbiter.beginRead();
      setGateError('');
      void readAcceptance(token, targetGoalId)
        .then(readback => {
          applyOverviewRead(targetGoalId, targetScope, readArbiter, attempt, readback.contract);
        })
        .catch(() => {
          if (inScope(targetGoalId, targetScope)) setGateError(t('loopx.accept.unavailable'));
        });
    }
  };
  const statusText = !compactOverview?.hideStatus ? statusWord(detail.status ?? goal?.status ?? 'unknown') : null;
  return <div className="goal-detail-overview">
    {home}
    {goal?.goalId === goalId && !gateError && <GoalMemberRecords goal={goal} detail={detail} onOpen={onOpen} />}
    {agentsStrip}
    {outcomes && <GoalOutcomesTree outcomes={outcomes} compact onOpenAcceptance={onOpenAcceptance}
      registeredAgents={goal?.goalId === goalId && !gateError && parentAcceptance?.coverage !== 'unavailable'
        ? goal.registeredAgents : undefined}
      onOpenRequirement={acceptance => onOpen('acceptance', { acceptance })}
      onOpenTask={(todoId, outcomeId) => onOpen('tasks', { task: { todoId, outcomeId } })} />}
    {technical && (
      <AcceptanceTreeAdaptiveCard
        tree={technical}
        summarized={goal?.objective}
        compact
        onAskSteward={onAskSteward}
        writable={writable}
        busy={gateBusy || treeRunning}
        onRunTree={writable ? () => void handleOverviewRunTree() : undefined}
        onResolveOwnerGate={decision => void handleOverviewOwnerGate(decision)}
        onOpenAcceptance={onOpenAcceptance}
      />
    )}
    {children}
    {gateError ? <p role="alert" className="goal-failure">{gateError}</p> : null}
    <div className="goal-home-row goal-home-data">
      <button type="button" aria-expanded={progressOpen} onClick={() => setProgressOpen(!progressOpen)}>
        <IconChevron size={14} open={progressOpen} />{t('loopx.home.progress')}
      </button>
      <button type="button" onClick={handleManualRefresh}>{t('loopx.goal.refresh')}</button>
    </div>
    <div hidden={!progressOpen}>
    <GoalProgressHero detail={detail} goal={goal} tree={overviewTree} treeContract={treeContract} observation={parentAcceptance}
      hideObjective statusLabel={statusText} onOpenAcceptance={onOpenAcceptance} onOpenTasks={() => onOpen('tasks')} />
    {detail.monitors.length > 0 && (
      <p className="goal-detail-monitors">
        {t('loopx.monitors.summaryLine', detail.monitors.length, nextWakeText)}
        {soonestMonitor?.cadence ? ` · ${soonestMonitor.cadence}` : ''}
      </p>
    )}
    {detail.channel?.configured && detail.channel.targetRef && (
      <p className="goal-detail-monitors">
        {t('loopx.notify.group', detail.channel.targetRef)}
        {' · '}
        {detail.channel.enabled ? t('loopx.notify.bound') : t('loopx.notify.disabled')}
      </p>
    )}
    {observation ? <details className="goal-host-turns">
      <summary>{t('loopx.hostTurns.title')}
        {(observation.complete || openTurns > 0) && <> · {t('loopx.hostTurns.open', openTurns)}</>}
        {!observation.complete && <> · {t('loopx.hostTurns.partial')}</>}
      </summary>
      <p>{t('loopx.hostTurns.observed')} <time dateTime={observation.observedAt}>{formatDateTime(observation.observedAt)}</time></p>
      <ul>{observation.threads.map((row, index) => <li key={index}>
        {row.agent} · {row.host} · {t(`loopx.hostTurns.${row.state}`)}
        {row.lastEventAt && <> · {t('loopx.hostTurns.lastEvent')} <time dateTime={row.lastEventAt}>{formatDateTime(row.lastEventAt)}</time></>}
      </li>)}</ul>
    </details> : <p>{t('loopx.hostTurns.unavailable')}</p>}
    </div>
  </div>;
}

/** Unbound side-panel Goals stay read-only; the full direct reader may write only with an operator credential. */
export function goalTasksReadOnly(bound: boolean, directReader?: boolean, readOnlySession = false) {
  return readOnlySession || (!bound && !directReader);
}

/** Shared in-place Goal details; an unbound Core Goal is a read-only reader unless opened in the full operator route. */
export function GoalDetails({ original, delegations, threadEvents, hostSubagents, onOpenThread, onOpenSubagent, onOpenSteward, onOpenTaskSession, headerSlot, onOpenGit, onRenameGoal, cadenceThreadId, onOpenCadenceThread, token, goalId, goalTurns, machineAvailable = true, surfaceApi, surfaceEvent, hostId = null, goal, attention, threads, agents, onSelectConversation, onNewConversation, refreshKey = 0, onBrowseFiles, onOpenConversation, directReader, readOnlySession = false, section = null, reportId = null, onAskSteward, onSectionChange, onSelectReport, onChanged, compactOverview }: GoalConversationActions & GoalDispatchProps & {
  cadenceThreadId?: string | null;
  onOpenCadenceThread?: (thread: Thread) => void;
  surfaceApi?: Api;
  onOpenGit?: (opts?: OpenGitRequest) => void;
  goalTurns?: GoalTurns;
  headerSlot?: HTMLElement | null;

  onRenameGoal?: (goalId: string, title: string) => void;
  surfaceEvent?: GoalSurfaceChangedEvent;
  hostId?: string | null;
  machineAvailable?: boolean;
  token?: string; goalId: string; goal?: LoopxGoal; threads: Thread[]; refreshKey?: number;
  attention?: LoopxAttention;
  onBrowseFiles: (threadId: string) => void;
  directReader?: boolean;
  /** A read-only share link must not expose Todo writes or task follow-up. */
  readOnlySession?: boolean;
  /** The section a link named, open from the start. */
  original?: import('../loopx/original-conversations').OriginalConversation;
  section?: GoalSection | null;
  reportId?: string | null;
  /** Called when the direct reader changes to a hash-addressable GoalSection (user click or auto-focus). */
  onSectionChange?: (section: GoalSection) => void;
  onAskSteward?: (draft: string) => void;
  onSelectReport?: (todoId: string | null) => void;
  onChanged?: () => void;
  /** Suppress overview lines already shown in a surrounding sidebar header/summary. */
  compactOverview?: { hideStatus?: boolean; hideObjective?: boolean; hideTodoProgress?: boolean };
}) {
  const conversations = goalConversations(goalId, threads);
  const bound = conversations[0] ?? null;
  const chats = { conversations, agents, onSelectConversation, onNewConversation };
  const handoffs = threads.flatMap(thread => {
    const h = thread.loopx?.handoff;
    return h?.source.goalId === goalId && h.sessionId && h.turnId ? [h] : [];
  });
  const turnControl = machineAvailable && bound && goalTurns?.feed.goalId === goalId ? goalTurns : undefined;
  const boundRef = useRef(bound);
  boundRef.current = bound;
  const sectionRef = useRef(section);
  sectionRef.current = section;
  const reportIdRef = useRef(reportId);
  reportIdRef.current = reportId;
  const onSectionChangeRef = useRef(onSectionChange);
  onSectionChangeRef.current = onSectionChange;
  const readSurfaceMode = () => Boolean(surfaceApi) && readGoalSurfaceMode(surfaceModeStorage(), hostId, goalId);
  const [surface, setSurface] = useState(() => ({ goalId, hostId, on: readSurfaceMode() }));
  const [choice, setChoice] = useState<string>();
  const [draft, setDraft] = useState<HomeDraft>();
  const [draftEdits, setDraftEdits] = useState<Record<string, string>>({});
  const [focus, setFocus] = useState<HomeTarget>();
  const host = getLoopxHostId();
  const [focusReader, setFocusReader] = useState({ token, host });
  if (focusReader.token !== token || focusReader.host !== host) {
    setFocusReader({ token, host });
    setFocus(undefined);
  }
  const [sectionOpens, setSectionOpens] = useState<Partial<Record<GoalDetailTabId, number>>>({});
  if (surface.goalId !== goalId || surface.hostId !== hostId) {
    setSurface({ goalId, hostId, on: readSurfaceMode() });
    setChoice(undefined);
    setDraft(undefined);
    setDraftEdits({});
    setFocus(undefined);
    setSectionOpens({});
  }
  const surfaceOn = Boolean(surfaceApi) && surface.on;
  // A deep link wins on arrival. Drawers have no route callback, so an explicit switch is local.
  const [openedHere, setOpenedHere] = useState(false);
  useEffect(() => setOpenedHere(false), [hostId, goalId, section, reportId]);
  const showSurface = surfaceOn && (openedHere || ((section === null || section === 'overview') && !reportId));
  const showSurfaceRef = useRef(showSurface);
  showSurfaceRef.current = showSurface;
  const switchSurface = (on: boolean) => {
    writeGoalSurfaceMode(surfaceModeStorage(), hostId, goalId, on);
    setSurface({ goalId, hostId, on });
    setOpenedHere(on);
    if (on) onSectionChangeRef.current?.('overview');
  };
  const [localRefresh, setLocalRefresh] = useState(0);
  // A poll recreates objects even if nothing changed. Refresh mounted readers only when
  // this Goal's intent, work or acceptance changed, or an explicit refresh was requested.
  const signature = JSON.stringify([hostId, goalId, goal?.title, goal?.objective, goal?.updatedAt,
    goal?.hostTurns?.threads, goal?.hostTurns?.complete, goal?.subagentActivity, goal?.hostWorkerObservations,
    goal?.status, goal?.activationState, goal?.lifecyclePhase, goal?.acceptance?.contract?.acceptanceTree?.revision,
    attention?.goalId === goalId ? attention : null, refreshKey, localRefresh]);
  const [snapshot, setSnapshot] = useState({ signature, version: 0 });
  if (signature !== snapshot.signature) setSnapshot({ signature, version: snapshot.version + 1 });
  const [probeRefresh, setProbeRefresh] = useState(0);
  const [selectedReportId, setSelectedReportId] = useState<string | null>(reportId ?? null);
  const [reportsFocused, setReportsFocused] = useState(section === 'reports' || Boolean(reportId));
  const [activeSection, setActiveSection] = useState<GoalDetailTabId>(reportId ? 'reports' : section ?? 'overview');
  const [conversationsMounted, setConversationsMounted] = useState(
    () => (reportId ? 'reports' : section ?? 'overview') === 'conversations',
  );
  const [externalSessionsProbe, setExternalSessionsProbe] = useState<OriginalConversationsProbe | null>(null);
  const [reportOpenNonce, setReportOpenNonce] = useState(0);
  const userSelectedRef = useRef(false);
  const autoFocusAllowedRef = useRef(true);
  const prevGoalIdRef = useRef(goalId);
  const prevReportIdRef = useRef(reportId);
  if (prevGoalIdRef.current !== goalId) {
    autoFocusAllowedRef.current = true;
  }

  useEffect(() => {
    const initialSection: GoalDetailTabId = reportId ? 'reports' : section ?? 'overview';
    const goalChanged = prevGoalIdRef.current !== goalId;
    const reportChanged = prevReportIdRef.current !== reportId;
    prevGoalIdRef.current = goalId;
    prevReportIdRef.current = reportId;
    userSelectedRef.current = false;
    if (goalChanged || reportChanged) {
      setSelectedReportId(reportId ?? null);
    }
    setActiveSection(initialSection);
    if (goalChanged) {
      setConversationsMounted(initialSection === 'conversations');
      setExternalSessionsProbe(null);
    } else if (initialSection === 'conversations') {
      setConversationsMounted(true);
    }
    if (section === 'reports' || reportId) setReportsFocused(true);
  }, [goalId, section, reportId]);

  const registeredAgentsKey = goal?.registeredAgents?.join('\0') ?? '';
  useEffect(() => {
    if (!directReader || !registeredAgentsKey) {
      setExternalSessionsProbe(null);
      return;
    }
    // Deep links into conversations already mount OriginalConversations directly; skip duplicate directory probe.
    if (sectionRef.current === 'conversations') {
      return;
    }
    const controller = new AbortController();
    void probeOriginalConversations(goalId, goal?.registeredAgents, token, controller.signal).then((status) => {
      if (controller.signal.aborted) return;
      setExternalSessionsProbe(status);
      // Only auto-focus external runs on initial open when no local main thread exists and no explicit section was requested.
      if (status === 'available' && autoFocusAllowedRef.current && !showSurfaceRef.current && !boundRef.current && !sectionRef.current && !reportIdRef.current && !userSelectedRef.current) {
        autoFocusAllowedRef.current = false;
        setConversationsMounted(true);
        setActiveSection('conversations');
        onSectionChangeRef.current?.('conversations');
      }
    });
    return () => controller.abort();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [directReader, goalId, token, registeredAgentsKey, refreshKey, localRefresh, probeRefresh]);

  const goalStopped = Boolean(goal && isGoalPaused(goal));
  // A known roster supports registration even when no executor can launch.
  const canRegister = directReader && !goalStopped && goal?.registeredAgents != null;

  const handleMutated = () => {
    setLocalRefresh(v => v + 1);
    onChanged?.();
  };
  const selectDirectSection = (id: GoalDetailTabId, target?: HomeTarget) => {
    // Restore only the requirement that led to this task. Explicit destinations win.
    const returning = activeSection === 'tasks' && id === 'acceptance' && focus?.task && focus.acceptance;
    setFocus(target ?? (returning ? { acceptance: returning } : undefined));
    setSurface({ goalId, hostId, on: false });
    userSelectedRef.current = true;
    if (id === 'conversations') setConversationsMounted(true);
    setActiveSection(id);
    if (directReader && id !== 'controller-profile') {
      onSectionChangeRef.current?.(id);
    }
  };

  const openFromHome = (id: HomeDestination | 'conversations', target?: HomeTarget) => {
    setSectionOpens(prev => ({ ...prev, [id]: (prev[id] ?? 0) + 1 }));
    selectDirectSection(id, target);
  };
  const dispatch = {
    agents, delegations, threadEvents, hostSubagents, onOpenThread, onOpenSubagent, onOpenSteward, onOpenTaskSession,
    token, refreshNonce: snapshot.version, onOpenConversation: bound ? onOpenConversation : undefined,
    threads: threads.filter(th => (th.loopx?.goalId ?? th.loopxInfo?.goalId) === goalId),
    onOpenExternalRuns: hasRegisteredExternalThreads(goal?.registeredAgents, goal?.hostTurns)
      ? () => openFromHome('conversations') : undefined,
  };
  const evidenceNode = token && machineAvailable && !readOnlySession
    ? <GoalEvidenceCard key={JSON.stringify(['evidence', hostId, goalId])} token={token} goalId={goalId} refreshKey={refreshKey + localRefresh + probeRefresh} />
    : null;
  const localOwnerAuthenticated = Boolean(token) && machineAvailable;
  const showControllerProfile = Boolean(bound?.loopx && (bound.agent === 'codex' || bound.loopx.goalAgentId === 'codex'));
  const sections: { id: GoalDetailTabId; label: string; open: boolean; body: ReactNode }[] = [
    { id: 'overview', label: t(surfaceApi && directReader ? 'loopx.goalsPage.openDetail' : 'loopx.tabOverview'), open: section === 'overview', body: (
      <>
      {!directReader && evidenceNode}
      <GoalOverviewRead
        dispatch={dispatch}
        key={JSON.stringify([hostId, goalId])}
        refreshKey={snapshot.version}
        token={token}
        machineAvailable={machineAvailable}
        goalId={goalId}
        goal={goal}
        writable={(Boolean(bound) || localOwnerAuthenticated) && goal?.activationState === 'active'}
        compactOverview={compactOverview}
        onAskSteward={goalStopped ? undefined : onAskSteward}
        choice={choice} draftEdits={draftEdits}
        onChoose={setChoice}
        onDraft={setDraft}
        onOpen={openFromHome}
        onMutated={handleMutated}
        onRefresh={() => {
          autoFocusAllowedRef.current = false;
          setProbeRefresh(v => v + 1);
          onChanged?.();
        }}
      >
        <GoalConversationsList goalId={goalId} goalTitle={goal?.title} {...chats} />
      </GoalOverviewRead>
      </>
    ) },
    ...(showControllerProfile && bound?.loopx ? [{
      id: 'controller-profile' as const,
      label: t('loopx.controller.profile.title'),
      open: false,
      body: <GoalControllerProfile key={bound.id} token={token} goalId={goalId} threadId={bound.id} writable={bound.loopx.permission !== 'read_only'} />,
    }] : []),
    { id: 'tasks', label: t('loopx.tabTasks'), open: section === 'tasks', body: (
      <GoalTasks key={JSON.stringify([hostId, goalId])} token={token} goalId={goalId} focusTask={focus?.task} refreshKey={snapshot.version} onOpenTaskSession={onOpenTaskSession} readOnly={goalTasksReadOnly(Boolean(bound), directReader, readOnlySession)}
        onReturnToOutcome={(todoId, outcomeId) => openFromHome('acceptance', { acceptance: { todoId, outcomeId } })}
        editContext={machineAvailable && bound?.loopx?.goalId === goalId
          && (bound.loopx.permission === 'workspace_auto' || bound.loopx.permission === 'full_access') ? bound.id : null} allowMonitorRunNow={Boolean(token) && !goalStopped} onOpenReport={todoId => { setSelectedReportId(todoId); setReportsFocused(true); selectDirectSection('reports'); setReportOpenNonce(n => n + 1); onSelectReport?.(todoId); }} onChanged={handleMutated} />
    ) },
    { id: 'conversations', label: t('loopx.original.title'), open: section === 'conversations', body: (
      <OriginalConversations original={original} handoffs={handoffs} directReader={directReader} binding={bound?.loopx} key={goalId} token={token} goalId={goalId} agents={goal?.registeredAgents} hostTurns={goal?.hostTurns} goalStopped={goalStopped} onAgentsChanged={handleMutated} headerSlot={headerSlot} api={surfaceApi} onOpenGit={onOpenGit} onOpenSubagent={onOpenSubagent}
        onAskGoalSteward={!readOnlySession && !goalStopped && onAskSteward ? text => {
          const chars = Array.from(text.trim().slice(0, 2002));
          const excerpt = chars.length > 1000 ? chars.slice(0, 1000).join('') + '…' : chars.join('');
          const quote = quoteMarkdown(t('loopx.goalSteward.fromLoop', goal?.title || goalId) + '\n' + excerpt);
          onAskSteward(quote + '\n\n');
        } : undefined} />
    ) },
    { id: 'files', label: t('loopx.tabFiles'), open: section === 'files', body: (
      <GoalFiles token={token} goalId={goalId} threads={threads} onBrowse={onBrowseFiles} onOpenConversations={bound ? onOpenConversation : undefined} />
    ) },
    { id: 'acceptance', label: t('loopx.accept.title'), open: section === 'acceptance', body: (
      goal?.goalId === goalId ? <GoalAcceptance key={JSON.stringify([hostId, goalId])} token={token} goal={goal} focus={focus?.acceptance}
        onOpenTask={(todoId, outcomeId, acceptance) => openFromHome('tasks', { task: { todoId, outcomeId }, acceptance })} readOnly={!bound && !localOwnerAuthenticated} onAskSteward={goalStopped ? undefined : onAskSteward} /> : <p className="goal-empty" role="status">{t('loopx.goal.stateUnavailable')}</p>
    ) },
    { id: 'research', label: t('loopx.tabResearch'), open: section === 'research', body: (
      <GoalResearch key={JSON.stringify([hostId, goalId])} machineAvailable={machineAvailable} token={token} goalId={goalId} goal={goal} />
    ) },
    { id: 'reports', label: t('loopx.tabReports'), open: reportsFocused, body: (
      <GoalReports
        machineAvailable={machineAvailable}
        token={token}
        goalId={goalId}
        readOnly={!bound}
        availableAgents={goal?.registeredAgents ?? goal?.agents ?? []}
        initialReportId={selectedReportId}
        onSelectReport={todoId => {
          setSelectedReportId(todoId);
          onSelectReport?.(todoId);
        }}
        onChanged={handleMutated}
      />
    ) },
    { id: 'governance', label: t('loopx.tabGovernance'), open: section === 'governance', body: (
      <GoalGovernance token={token} goalId={goalId} cadenceContext={{ api: surfaceApi, threadId: cadenceThreadId, threads, onOpenThread: onOpenCadenceThread }} machineAvailable={machineAvailable} readOnly={!bound} onChanged={handleMutated} />
    ) },
  ];

  const primaryIds = DIRECT_PRIMARY_TABS.filter(id => !surfaceApi || id !== 'overview');
  const primarySections = primaryIds
    .map(id => sections.find(item => item.id === id))
    .filter((item): item is (typeof sections)[number] => Boolean(item));
  // Observed external host threads are real read-only content, so they keep External runs reachable without Core sessions.
  const showConversationsInMenu =
    externalSessionsProbe === 'available'
    || externalSessionsProbe === 'error'
    || hasRegisteredExternalThreads(goal?.registeredAgents, goal?.hostTurns)
    || canRegister
    || section === 'conversations'
    || activeSection === 'conversations'
    || conversationsMounted;
  const overflowSections = sections.filter(item =>
    !primaryIds.includes(item.id)
    && (item.id !== 'conversations' || showConversationsInMenu),
  );
  // Keep External runs at the tail of the More menu behind a subtle separator.
  const orderedOverflow = [
    ...overflowSections.filter(item => item.id !== 'conversations'),
    ...overflowSections.filter(item => item.id === 'conversations'),
  ];
  const activePanel = sections.find(item => item.id === activeSection) ?? sections[0];
  const activeOverflow = showSurface ? null : orderedOverflow.find(item => item.id === activePanel?.id) ?? null;
  const conversationsActive = !showSurface && activePanel?.id === 'conversations';
  const permission = turnControl && <TurnPermission key={goalId} control={turnControl} />;
  const feedback = turnControl && <TurnFeedback control={turnControl} />;
  const surfaceSwitch = surfaceApi && <button
    type="button"
    className="goal-surface-switch"
    data-testid="managed-goal-surface"
    aria-pressed={showSurface}
    data-has-override={!showSurface && surfaceEvent?.goalId === goalId && surfaceEvent.source === 'agent_override' ? 'true' : undefined}
    title={t(showSurface ? 'a2ui.mode.hide' : 'a2ui.mode.show')}
    onClick={() => showSurface && directReader ? openFromHome('tasks') : switchSurface(!showSurface)}
  >
    <IconSurface size={14} /><span>{t(showSurface ? directReader ? 'loopx.tabTasks' : 'a2ui.mode.hide' : 'a2ui.mode.surface')}</span>
  </button>;

  const tree = goal?.acceptance?.goalId === goalId ? resolveAcceptanceTreeView(goal.acceptance.contract) : null;
  const rename = machineAvailable && token && !hostId && goal?.goalId === goalId && onRenameGoal
    ? () => onRenameGoal(goalId, goalDisplayTitle(goal.title || goalId)) : undefined;
  const newChat = (close?: () => void, menuItem?: boolean) => onNewConversation && (
    <button type="button" className={menuItem ? 'managed-goal-more-item' : undefined} data-testid="goal-reader-new-chat"
      onClick={() => { close?.(); onNewConversation(); }}>
      <IconPlus size={15} />{t('loopx.goal.newChat')}
    </button>
  );
  const surfacePanel = showSurface && surfaceApi && <Suspense fallback={<div className="gs gs-skeleton" role="status" aria-busy="true">{t('a2ui.state.loading')}</div>}>
      <GoalSurfaceRenderer
        key={`${hostId ?? ''}:${goalId}`}
        api={surfaceApi}
        surfaceEvent={surfaceEvent}
        hostId={hostId}
        token={token}
        goalId={goalId}
        goalTitle={goal?.title}
        refreshKey={snapshot.version}
        headerSlot={headerSlot}
        onRenameGoal={rename}
        onNewConversation={onNewConversation}
        reader={(directReader || compactOverview) && goal?.goalId === goalId
          ? { ...chats, ...dispatch, goal, tree, workspace: bound?.loopx?.workspace ?? bound?.cwd, turns: turnControl,
            openUserTodoCount: attention?.goalId === goalId ? attention.userTodos.open : undefined,
            cadence: { api: surfaceApi, threadId: cadenceThreadId, threads, onOpenThread: onOpenCadenceThread, machineAvailable },
            onOpen: openFromHome } : undefined}
        tools={<>{surfaceSwitch}{permission}</>}
        feedback={feedback}
        onClassic={() => switchSurface(false)}
        renderExploration={(detail, observations, previous) => <GoalHome observations={observations} previous={previous} token={token} goalId={goalId} detail={detail} refreshKey={snapshot.version}
          goal={goal?.goalId === goalId ? goal : undefined}
          tree={tree}
          choice={choice} draftEdits={draftEdits} onChoose={setChoice} onOpen={openFromHome} onDraft={setDraft} />}
        onChanged={handleMutated}
      />
    </Suspense>;

  return <div className="goal-details" data-goal-detail={goalId}>
    {!showSurface && headerSlot && <GoalReaderMenu headerSlot={headerSlot} onRenameGoal={rename}>
      {close => newChat(close)}
    </GoalReaderMenu>}
    {draft && <ExplorationDraft direction={draft} objective={goal?.objective} initialEdit={draftEdits[draft.id]}
      onClose={edit => {
        if (edit !== draftEdits[draft.id]) setDraftEdits(previous => {
          const next = { ...previous };
          if (edit === undefined) delete next[draft.id];
          else next[draft.id] = edit;
          return next;
        });
        setDraft(undefined);
      }} />}
    {directReader ? <>
      {!showSurface && <nav className="managed-goal-sections" aria-label={t('loopx.tabs')}>
        {surfaceSwitch}
        {primarySections.map(item => <button type="button" key={item.id}
          data-testid={`managed-goal-tab-${item.id}`}
          aria-current={activePanel?.id === item.id ? 'page' : undefined}
          onClick={() => selectDirectSection(item.id)}>{item.label}</button>)}
        {(orderedOverflow.length > 0 || (!headerSlot && onNewConversation)) && (
          <Popover
            label={t('loopx.goal.moreSections')}
            triggerClassName={`managed-goal-more-btn${activeOverflow ? ' is-active' : ''}`}
            triggerTestId="managed-goal-more"
            align="end"
            placement="below"
            panelClassName="managed-goal-more-menu"
            trigger={
              <>
                <span className="managed-goal-more-label">
                  {activeOverflow ? activeOverflow.label : t('loopx.goal.moreSections')}
                </span>
                <IconChevron size={12} open />
              </>
            }
          >
            {close => <>{!headerSlot && newChat(close, true)}{orderedOverflow.map((item, idx) => {
              const selected = activePanel?.id === item.id;
              return (
                <Fragment key={item.id}>
                  {item.id === 'conversations' && idx > 0 && (
                    <div className="managed-goal-more-sep" role="separator" />
                  )}
                  <button
                    type="button"
                    role="menuitemradio"
                    aria-checked={selected}
                    data-testid={`managed-goal-more-${item.id}`}
                    data-probe-status={item.id === 'conversations' ? (externalSessionsProbe ?? 'idle') : undefined}
                    className={`managed-goal-more-item${selected ? ' is-selected' : ''}`}
                    onClick={() => {
                      selectDirectSection(item.id);
                      close();
                    }}
                  >
                    <span>{item.label}</span>
                    {selected && <IconCheck size={13} />}
                  </button>
                </Fragment>
              );
            })}</>}
          </Popover>
        )}
      </nav>}
      {(showSurface || (!conversationsActive && activePanel?.id === 'overview')) && evidenceNode}
      {surfacePanel}
      {(conversationsMounted || conversationsActive) && (
        <div hidden={!conversationsActive}>
          <OriginalConversations original={original}
            handoffs={handoffs}
            directReader={directReader}
            active={conversationsActive}
            binding={bound?.loopx}
            key={goalId}
            token={token}
            goalId={goalId}
            agents={goal?.registeredAgents}
            hostTurns={goal?.hostTurns}
            goalStopped={goalStopped}
            onAgentsChanged={handleMutated}
            headerSlot={headerSlot}
            api={surfaceApi}
            onOpenGit={onOpenGit}
            onOpenSubagent={onOpenSubagent}
            onAskGoalSteward={!readOnlySession && !goalStopped && onAskSteward ? text => {
              const chars = Array.from(text.trim().slice(0, 2002));
              const excerpt = chars.length > 1000 ? chars.slice(0, 1000).join('') + '…' : chars.join('');
              const quote = quoteMarkdown(t('loopx.goalSteward.fromLoop', goal?.title || goalId) + '\n' + excerpt);
              onAskSteward(quote + '\n\n');
            } : undefined}
          />
        </div>
      )}
      {!showSurface && !conversationsActive && activePanel?.body}
    </> : <>
      {!showSurface && (surfaceSwitch || onNewConversation) && <nav className="managed-goal-sections" aria-label={t('loopx.tabs')}>
        {surfaceSwitch}{newChat()}{permission}{feedback}
      </nav>}
      {surfacePanel}
      {!showSurface && sections.map(item => <GoalDetailSection key={item.id} label={item.label} initiallyOpen={item.open}
        forceOpenSignal={item.id === 'reports' ? reportOpenNonce : sectionOpens[item.id]}>{item.body}</GoalDetailSection>)}
    </>}
  </div>;
}
