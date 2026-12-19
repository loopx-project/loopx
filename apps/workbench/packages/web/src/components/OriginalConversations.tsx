import { ConversationSkeleton } from './ConversationSkeleton';
import { originalLocation, VisibleOriginal } from '../update-conversation';
import { useContext, useEffect, useLayoutEffect, useRef, useState, type UIEvent } from 'react';
import { createPortal } from 'react-dom';
import { formatDateTime, t } from '../i18n';
import {
  OriginalConversationReadError,
  OriginalSessionUnavailableError,
  ManagedModelMismatchError,
  ManagedSubscriptionError,
  fetchManagedSubscriptions,
  RegisterGoalAgentError,
  canLaunchManagedExecutor,
  configureManagedContinuation,
  fetchManagedExecutors,
  fetchManagedModels,
  fetchReviewedModels,
  inspectManagedTurn,
  normalizeAgentIdDraft,
  readManagedDirectory,
  ManagedDirectoryChanged,
  readOriginalHistory,
  registerGoalAgent,
  runManagedTurn,
  selectPreferredManagedExecutor,
  startManagedSession,
  verifyManagedLaunch,
  enableManagedLaunch,
  type ManagedExecutorOption,
  type ManagedLaunchOption,
  type ManagedTurnControlState,
  type OriginalConversation,
} from '../loopx/original-conversations';
import {
  applyManagerEvent,
  applyOlderManagerHistoryPage,
  reconcileManagerSnapshot,
  type ManagerHistoryReconcileResult,
  parseManagerActiveTurn,
  interruptManagerTurn,
  streamManagerEvents,
  type ManagerActiveTurn,
  type ManagerMessage,
  type ManagerTurn,
} from '../loopx/manager';
import { getLoopxHostId } from '../loopx/host-url';
import type { HostTurnObservation, HostTurnThread } from '../loopx/status';

import { ConversationImages, OriginalConversationComposer, type ConversationStarter, type SteeringUpdate } from './OriginalConversationComposer';
import { Popover } from './Popover';
import { ManagedExecutorHandoff } from './ManagedExecutorHandoff';
import { IconChevron, IconCheck, IconSideChat, IconCheckCircle } from './icons';
import { CopyButton } from './CopyButton';
import { OarSessionStatus } from './OarSessionStatus';
import { OriginalConversationTask } from './OriginalConversationTask';
import { previewAgentHandoff, type AgentHandoff, type GoalBinding, type HandoffCadence } from '../loopx/launch';
import { cadenceLabel } from './AgentHandoffDialog';
import { clockLabel } from '../timeline';
import { ChatMessagePreview, TurnResultMessage } from './ChatMessagePreview';
import { EntityMarkdown } from './EntityMarkdown';
import { StewardWorkSteps } from './StewardWorkSteps';
import { storedTurnWork } from './StoredTurnWork';
import { captureReadingAnchor, restoreReadingAnchor, type ReadingAnchor } from '../scroll-anchor';

export const ORIGINAL_POLL_BASE_MS = 10_000;
export const ORIGINAL_POLL_MAX_MS = 60_000;

export function originalPollDelayMs(consecutiveFailures: number): number {
  if (consecutiveFailures <= 0) return ORIGINAL_POLL_BASE_MS;
  return Math.min(ORIGINAL_POLL_MAX_MS, ORIGINAL_POLL_BASE_MS * (2 ** Math.min(consecutiveFailures, 4)));
}

/** The member whose conversation a page names in its title: the one it was opened on, or the only member. */
export function titledConversationMember(original: { agentId: string } | undefined, agents: readonly string[] | undefined): string | undefined {
  if (original) return agents?.includes(original.agentId) ? original.agentId : undefined;
  return agents?.length === 1 ? agents[0] : undefined;
}

type View =
  | { kind: 'loading' }
  | { kind: 'error'; status?: number }
  | { kind: 'list'; rows: OriginalConversation[]; instance: string | null }
  | ({ kind: 'history'; imagesEnabled: boolean; steeringImages: boolean } & ManagerHistoryReconcileResult);

type LiveTurnView = Pick<ManagerTurn, 'turnId' | 'startedAt' | 'answer' | 'steps' | 'workSteps' | 'earlierSteps' | 'error'> & {
  steered: SteeringUpdate[];
};

export function ContinuationSwitch({ checked, disabled, onChange, launching, handoff, compact }: {
  checked: boolean; disabled: boolean; onChange: () => void; launching?: boolean; handoff?: boolean; compact?: boolean;
}) {
  const label = t(handoff ? 'loopx.handoff.managedContinue' : 'loopx.original.autoContinue');
  return <label className="original-continue-toggle">
    {!compact && t('loopx.original.autoContinue')}
    <button type="button" role="switch" className="personal-switch" aria-label={label} aria-checked={checked}
      data-managed-continue={launching ? undefined : 'true'} data-managed-start-continue={launching ? 'true' : undefined}
      disabled={disabled} onClick={onChange}><span /></button>
  </label>;
}

type SessionScopedError = {
  sessionId: string;
  requiresReview?: boolean;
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
    startedAt: turn.startedAt ?? undefined,
    endedAt: null,
  };
}

function formatExternalThreadTime(row: HostTurnThread): string | null {
  return row.lastEventAt && Number.isFinite(Date.parse(row.lastEventAt)) ? formatDateTime(row.lastEventAt) : null;
}

function turnError(message: ManagerMessage, prior: boolean, onRetry?: () => void) {
  if (prior) {
    return <details className="original-prior-error">
      <summary>{t('loopx.handoff.priorError')}</summary>
      <p className="goal-failure">{message.text}</p>
    </details>;
  }
  return <div className="original-fail-card">
    <div className="original-fail-head">
      <strong>{t('status.error')}</strong>
      {onRetry && <button type="button" className="ghost" onClick={onRetry}>{t('common.retry')}</button>}
    </div>
    <p className="goal-failure">{message.text}</p>
  </div>;
}

const CHECK_TTL_MS = 180_000;

export function continuationNotice(
  check: ManagedTurnControlState['continuation'], now = Date.now(), messages?: readonly ManagerMessage[],
) {
  if (!check) return null;
  const note = (text: string, retry = false) => ({ text, retry });
  if (check.state === 'scheduled' && check.nextAt && check.nextAt > now) {
    return note(t('loopx.handoff.earliest', formatDateTime(new Date(check.nextAt).toISOString())));
  }
  const age = check.checkedAt ? now - check.checkedAt : 0;
  if (check.state === 'workspace_required') return age < 120_000
    ? note(t('loopx.handoff.preparing')) : note(t('loopx.handoff.workspaceError'), true);
  // Core keeps the dispatch time until the next idle check. Only a reply paired
  // with the native request spanning that dispatch can explain an old submission.
  if (check.state === 'submitted' && check.checkedAt) {
    const prompt = messages?.at(-2);
    const reply = messages?.at(-1);
    if (prompt?.role === 'user' && prompt.origin === 'native_loopx' && prompt.turnId
        && reply?.role === 'agent' && reply.turnId === prompt.turnId && prompt.createdAt && reply.createdAt) {
      const end = Date.parse(reply.createdAt);
      if (Date.parse(prompt.createdAt) <= check.checkedAt && check.checkedAt <= end
          && end <= now && now - end <= CHECK_TTL_MS) return note(t('loopx.handoff.nextCheck'));
    }
  }
  if (age > CHECK_TTL_MS) return note(t('loopx.handoff.outdated'), true);
  if (check.state === 'waiting' && check.loginPending) return note(t('loopx.handoff.loginWait'), true);
  if (check.state === 'admission_failed') return note(t('loopx.handoff.admissionError'), true);
  if (check.state === 'retained_wait') return note(t(check.taskReadOnly ? 'loopx.handoff.readOnlyWait' : 'loopx.handoff.retainedWait'));
  if (check.state === 'turn_limit' && check.maxTurns) return note(t('loopx.handoff.turnLimit', check.maxTurns));
  if (check.state === 'no_new_work') return note(t('loopx.handoff.noWork'));
  if (check.state === 'checking' || check.state === 'eligible' || check.state === 'submitted') {
    return note(t('loopx.handoff.checkContinuation'));
  }
  switch (check.action) {
    case 'unsettled_host_turn_recovery': return note(t('loopx.handoff.unsettled'), true);
    case 'peer_coordination_blocked': return note(t('loopx.handoff.peerWait'));
    case 'quota_skip': return note(t('loopx.handoff.quotaWait'));
    case 'operator_gate_notify': return note(t('loopx.handoff.approvalNeeded'), true);
  }
  if (check.state === 'blocked') return note(t('loopx.handoff.admissionError'), true);
  return note(t('loopx.handoff.waiting'));
}

// Discovery is scoped to a visible launch surface. A refresh may invalidate a
// choice, but only the user can replace an explicitly selected executor.
function useManagedExecutor(enabled: boolean, goalId: string, token?: string, initial?: InitialAgentLaunch['retry']) {
  const [id, setId] = useState(initial?.executorId ?? '');
  const [model, setModel] = useState(initial?.model);
  const [slot, setSlot] = useState(initial?.slot);
  const [options, setOptions] = useState<ManagedExecutorOption[] | null>(null);
  const [attempt, retry] = useState(0);
  useLayoutEffect(() => {
    setOptions(null);
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    void fetchManagedExecutors(token, signal)
      .then(rows => { if (!signal.aborted) setOptions(rows); })
      .catch(() => { if (!signal.aborted) setOptions([]); });
    return () => controller.abort();
  }, [enabled, token, attempt]);
  const selected = enabled && options ? selectPreferredManagedExecutor(options, id) : undefined;
  const launcher = slot && !selected?.subscriptionSupported ? undefined : selected;
  return { selected, launcher, options, goalId, token, model, setModel, slot, setSlot, setId, retry: () => retry(n => n + 1) };
}

function ManagedLaunchPicker({ choice, disabled, subscription = false }: {
  choice: ReturnType<typeof useManagedExecutor>; disabled: boolean; subscription?: boolean;
}) {
  const { goalId, selected, token } = choice;
  const current = subscription ? choice.slot : choice.model;
  const setCurrent = subscription ? choice.setSlot : choice.setModel;
  const label = subscription ? t('loopx.original.subscription') : t('loopx.goal.model');
  const [items, setItems] = useState<ManagedLaunchOption[] | null>(null);
  const [failed, setFailed] = useState(false);
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => request.current?.abort(), [token, goalId, selected?.id, disabled]);
  if (!selected) return null;
  const automatic = subscription ? t('loopx.original.hostSubscription') : t('loopx.original.hostModel');
  const native = selected.managedUnrestrictedAvailable && !getLoopxHostId();
  if (!subscription && !selected.available && !native && !current) return <span className="original-control-reason">{automatic}</span>;
  const picked = (item: ManagedLaunchOption) => current?.value === item.value && current.effort === item.effort;
  const prepare = async () => {
    request.current?.abort();
    const ctrl = new AbortController();
    request.current = ctrl;
    try {
      const next = subscription
        ? (selected.subscriptionSupported ? await fetchManagedSubscriptions(token, ctrl.signal) : [])
        : native ? await fetchReviewedModels(selected.id, token, ctrl.signal)
        : (selected.available ? await fetchManagedModels(goalId, selected.id, token, ctrl.signal) : null);
      ctrl.signal.throwIfAborted();
      setItems(next);
      setFailed(false);
    } catch {
      ctrl.signal.throwIfAborted();
      setItems(null);
      setFailed(true);
    }
  };
  return <Popover label={label} triggerClassName="ghost managed-model" placement="below"
    triggerLabel={label + ' · ' + (current?.label ?? automatic)}
    disabled={disabled} prepare={prepare} trigger={<>{subscription && current ? label + ' · ' : ''}{current?.label ?? automatic} <IconChevron size={12} /></>}>
    {close => <>
      {failed && <p role="alert" className="goal-failure">{subscription ? t('loopx.original.subscriptionLoadFailed') : t('loopx.original.modelLoadFailed')}</p>}
      {!failed && !items?.length && <p className="original-control-reason">
        {subscription ? t('loopx.original.subscriptionEmpty') : t('loopx.original.modelUnsupported')}
      </p>}
      {subscription && current && !failed && items?.length && !items.some(item => item.value === current.value)
        ? <p role="alert" className="goal-failure">{t('loopx.original.subscriptionUnavailable')}</p> : null}
      <button type="button" className="pop-item" role="menuitemradio" aria-checked={!current}
        onClick={() => { setCurrent(undefined); close(); }}>{automatic}</button>
      {items?.map(item => <button key={JSON.stringify([item.value, item.effort])} type="button" className="pop-item" role="menuitemradio"
        aria-checked={picked(item)} onClick={() => {
          // Selecting a model or subscription also commits the currently suggested executor.
          choice.setId(selected.id);
          setCurrent(item);
          close();
        }}>
        <span className="pop-item-text">{item.label}</span>
        {picked(item) && <IconCheck size={14} />}
      </button>)}
    </>}
  </Popover>;
}

function ExecutorPicker({ choice, disabled }: {
  choice: ReturnType<typeof useManagedExecutor>; disabled: boolean;
}) {
  const { selected, options, setId, setModel, setSlot, retry } = choice;
  if (!options) return <span role="status" className="original-control-reason">{t('common.loading')}</span>;
  return <>
    {options.some(canLaunchManagedExecutor) && (
      <Popover label={t('loopx.original.executor')} triggerClassName="ghost" placement="below"
        disabled={disabled} trigger={<>{selected?.label || t('loopx.original.executor')} <IconChevron size={12} /></>}>
        {close => options.map(item => (
          <button key={item.id} type="button" role="menuitemradio" className="pop-item"
            aria-checked={selected?.id === item.id} disabled={!canLaunchManagedExecutor(item)}
            title={item.managedUnrestrictedAvailable ? t('loopx.original.noSandbox') : item.reason ?? undefined}
            onClick={() => {
              if (item.id !== selected?.id) { setModel(undefined); setSlot(undefined); }
              setId(item.id);
              close();
            }}>
            <span className="pop-item-text">{item.label}</span>
            {selected?.id === item.id && <IconCheck size={14} />}
          </button>
        ))}
      </Popover>
    )}
    {selected && <ManagedLaunchPicker key={selected.id} choice={choice} disabled={disabled} />}
    {selected && (selected.subscriptionSupported || choice.slot) &&
      <ManagedLaunchPicker key={'subscription:' + selected.id} subscription choice={choice} disabled={disabled} />}
    {selected && <small className="original-control-reason">
      {t('loopx.original.launchScope', choice.goalId, Boolean(choice.slot))}
    </small>}
    {choice.slot && selected && !selected.subscriptionSupported &&
      <span role="alert" className="goal-failure">{t('loopx.original.subscriptionUnavailable')}</span>}
    {selected?.managedUnrestrictedAvailable && <span className="original-control-reason">{t('loopx.original.noSandbox')}</span>}
    {!selected && <span role="alert" className="goal-failure">
      {t('loopx.original.executorUnavailable')} <button type="button" className="ghost"
        disabled={disabled} onClick={retry}>{t('common.retry')}</button>
    </span>}
  </>;
}

type InitialAgentLaunch = {
  retry?: { executorId: string; model?: ManagedLaunchOption; slot?: ManagedLaunchOption; continueGoal: boolean };
  agentId: string;
  session: OriginalConversation | null;
  turn: ManagerActiveTurn | null;
  launchError: string | null;
  controlError: SessionScopedError | null;
  startContinueError: SessionScopedError | null;
};

function launchFailure(error: unknown): string {
  if (error instanceof ManagedDirectoryChanged) return t('loopx.original.directoryChanged');
  if (error instanceof ManagedSubscriptionError) return t('loopx.original.subscriptionUnavailable');
  if (error instanceof ManagedModelMismatchError) return t('loopx.original.modelUnconfirmed');
  if (error instanceof OriginalSessionUnavailableError) return t('loopx.original.executorUnconfirmed');
  return error instanceof Error && error.message.trim() ? error.message.trim() : t('loopx.original.controlError');
}

async function launchEmployee(
  input: Parameters<typeof startManagedSession>[0], continueGoal: boolean, unrestricted: boolean,
): Promise<InitialAgentLaunch> {
  const { token, signal, managedAgentId: agentId } = input;
  const host = getLoopxHostId();
  const session = await startManagedSession({ ...input, requireNew: true });
  if (getLoopxHostId() !== host) throw new ManagedDirectoryChanged();
  signal.throwIfAborted();
  const result: InitialAgentLaunch = {
    agentId, session, turn: null, controlError: null, startContinueError: null, launchError: null,
  };
  const { sessionId } = session;
  let stamp: string;
  try {
    stamp = await verifyManagedLaunch(session, unrestricted, token, signal);
    signal.throwIfAborted();
  } catch {
    signal.throwIfAborted();
    result.controlError = { sessionId, message: t('loopx.original.launchChanged') };
    return result;
  }
  if (getLoopxHostId() !== host) throw new ManagedDirectoryChanged();
  if (continueGoal) {
    try {
      await enableManagedLaunch(session, unrestricted, token, signal, stamp);
      // Core owns the first eligible turn too. A manual submission races its
      // wake and has no work binding on a newly registered, empty Goal.
      return result;
    } catch (error) {
      signal.throwIfAborted();
      if (getLoopxHostId() !== host) throw new ManagedDirectoryChanged();
      // A fresh toggle state alone cannot resolve an identity change or a refused write.
      result.startContinueError = { sessionId, message: t('loopx.original.launchChanged'),
        requiresReview: error instanceof ManagedDirectoryChanged };
      return result;
    }
  }
  try {
    const ack = await runManagedTurn(session, token, signal, crypto.randomUUID(), stamp);
    // A recovered receipt may already be terminal. Let history render it without opening a live stream.
    result.turn = parseManagerActiveTurn(sessionId, { active_turn: { turn_id: ack.turnId, status: ack.status } });
  } catch {
    signal.throwIfAborted();
    result.controlError = { sessionId, message: t('loopx.original.launchChanged') };
  }
  return result;
}

// A scoped link can reply only inside its registered receiver. It never enables
// account details, directory recovery, task launches or continuation controls.
type ReceiverAccess = {
  readOnly?: boolean;
  operatorLinkId?: string;
  onOpenAccess?: () => void;
  replySlot?: HTMLDivElement | null;
};

const isLinked = (access?: ReceiverAccess) => Boolean(access?.readOnly || access?.operatorLinkId);

function AgentConversations({
  handoffs, initial, restoreKey, onOpened, source, goalId, agentId, token, binding, directReader, access, goalStopped = false, active = true, externalThreads = [], initialLaunch = null,
  techInMenu = false, techSignal = 0, onTechAvailable,
}: {
  handoffs?: AgentHandoff[];
  initial?: OriginalConversation;
  restoreKey?: string;
  onOpened?: () => void;
  source?: { cadence: HandoffCadence | null; onSource?: () => void };
  directReader?: boolean;
  access?: ReceiverAccess;
  goalStopped?: boolean;
  active?: boolean;
  binding?: GoalBinding | null;
  goalId: string;
  agentId: string;
  token?: string;
  externalThreads?: HostTurnThread[];
  initialLaunch?: InitialAgentLaunch | null;
  /** The page menu opens the technical details, so closed they leave no row above the composer. */
  techInMenu?: boolean;
  /** Counts the page menu's requests to open the technical details. */
  techSignal?: number;
  /** Reports whether a conversation is open, so the menu offers the details only then. */
  onTechAvailable?: (available: boolean) => void;
}) {
  const matchedLaunch = initialLaunch && initialLaunch.agentId === agentId ? initialLaunch : null;
  const [selected, select] = useState<OriginalConversation | null>(() => initial ?? matchedLaunch?.session ?? null);
  const handedOff = useRef<OriginalConversation | null>(null);
  const [handoffPending, setHandoffPending] = useState(false);
  const [receipt, setReceipt] = useState<OriginalConversation>();
  useEffect(() => {
    if (!receipt) return;
    const timer = setTimeout(() => setReceipt(undefined), 8_000);
    return () => clearTimeout(timer);
  }, [receipt]);
  const [techOpen, setTechOpen] = useState(false);
  const [starter, setStarter] = useState<ConversationStarter | null>(null);
  const [observed, setObserved] = useState<OriginalConversation | null>(null);
  const [view, setView] = useState<View>({ kind: 'loading' });
  useEffect(() => setTechOpen(false), [selected?.sessionId]);
  useEffect(() => setStarter(null), [selected?.sessionId]);
  useEffect(() => { if (techSignal) setTechOpen(true); }, [techSignal]);
  const conversationOpen = Boolean(selected);
  useEffect(() => { onTechAvailable?.(conversationOpen); }, [conversationOpen, onTechAvailable]);
  useEffect(() => {
    if (active && (view.kind === 'history' || view.kind === 'error')) onOpened?.();
  }, [active, view.kind, onOpened]);
  const visible = useContext(VisibleOriginal)?.visible;
  // A section can stay mounted while hidden. Returning to it must not revive
  // an unfinished automatic selection after the user has navigated away.
  const restoring = useRef(Boolean(restoreKey));
  useLayoutEffect(() => { if (!active) restoring.current = false; }, [active]);
  useLayoutEffect(() => {
    if (!visible || !active || view.kind !== 'history') return;
    visible.current = selected;
    return () => { visible.current = null; };
  }, [visible, active, view.kind, selected]);
  const [refreshError, setRefreshError] = useState(false);
  const [showList, setShowList] = useState(Boolean(matchedLaunch?.launchError));
  const recoveryInstance = directReader && binding?.managedLaunch && !initial ? binding.goalInstanceId ?? null : undefined;
  const [attempt, retry] = useState(0);
  const [activeTurn, setActiveTurn] = useState<ManagerActiveTurn | null>(null);
  const [liveTurn, setLiveTurn] = useState<LiveTurnView | null>(null);
  const [control, setControl] = useState<ManagedTurnControlState | null>(null);
  const [controlBusyOp, setControlBusyOp] = useState<{ sessionId: string; gen: number } | null>(null);
  const [controlError, setControlError] = useState<SessionScopedError | null>(() => matchedLaunch?.controlError ?? null);
  const [startContinueError, setStartContinueError] = useState<SessionScopedError | null>(() => matchedLaunch?.startContinueError ?? null);
  const [autoContinueOnStart, setAutoContinueOnStart] = useState(matchedLaunch?.retry?.continueGoal ?? true);
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(() => matchedLaunch?.launchError ?? null);

  const preservedRoutesRef = useRef<string[]>([]);
  const preservedRoutesSessionRef = useRef<string | null>(null);
  const pendingTurnRef = useRef<{ sessionId: string; turn: ManagerActiveTurn } | null>(
    matchedLaunch?.session && matchedLaunch.turn
      ? { sessionId: matchedLaunch.session.sessionId, turn: matchedLaunch.turn }
      : null,
  );
  const actionControllerRef = useRef<AbortController | null>(null);
  const actionGenRef = useRef(0);
  const controlBusy = Boolean(selected && controlBusyOp && controlBusyOp.sessionId === selected.sessionId);
  // Older hosts only acknowledge configuration writes. Do not replace their receipt with a stale read.
  const suspendObservation = handoffPending || (controlBusy && !!(initial || control?.canPrepare || control?.continuation));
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
  const earlierRef = useRef<((cursor: string) => void) | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [earlierError, setEarlierError] = useState(false);
  const transcript = useRef<HTMLDivElement>(null);
  const atLatest = useRef(true);
  const reading = useRef<ReadingAnchor | null>(null);
  // A conversation opens at its newest turn, and so does coming back to it. From there it follows new
  // turns; whoever scrolled up keeps reading the same turn while older or newer turns arrive.
  const trackScroll = (el: HTMLDivElement) => {
    atLatest.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
    // Earlier turns fade out at the top edge instead of being cut off.
    el.classList.toggle('is-scrolled', el.scrollTop > 0);
  };
  useLayoutEffect(() => { atLatest.current = true; }, [active, selected?.sessionId]);
  useLayoutEffect(() => {
    const el = transcript.current;
    if (!el) return;
    if (atLatest.current) el.scrollTop = el.scrollHeight;
    else restoreReadingAnchor(el, reading.current);
    reading.current = captureReadingAnchor(el);
    trackScroll(el);
    // Turns that grow without a commit (a landed image, an opened process) keep the newest turn in view.
    const keep = () => { if (atLatest.current) el.scrollTop = el.scrollHeight; };
    const watch = new ResizeObserver(keep);
    watch.observe(el);
    for (const child of el.children) watch.observe(child);
    return () => watch.disconnect();
  });
  const manualRefreshRef = useRef<(() => void) | null>(null);
  const pausePollingRef = useRef<(() => void) | null>(null);
  const resumePollingRef = useRef<(() => void) | null>(null);
  const wasActiveRef = useRef(active);

  const isWritableBinding = Boolean(
    binding && binding.permission !== 'read_only'
      && binding.goalId === (selected?.goalId ?? goalId)
      && binding.managedAgentId === (selected?.agentId ?? agentId)
      && (!selected || binding.goalInstanceId === selected.instance),
  );
  const linked = isLinked(access);
  const canManage = !goalStopped && !linked && Boolean(directReader || isWritableBinding);
  const canReply = canManage || Boolean(access?.operatorLinkId && !access.readOnly && !goalStopped
    && initial && selected?.sessionId === initial.sessionId);
  const stoppedDirectory = goalStopped && !selected;
  const canInspect = canManage || Boolean(linked && initial && view.kind === 'history');
  useLayoutEffect(() => {
    setLaunching(false);
    setControlBusyOp(null);
    return () => {
      actionGenRef.current += 1;
      actionControllerRef.current?.abort();
      actionControllerRef.current = null;
    };
  }, [active, canManage, goalId, agentId, token, binding?.goalInstanceId]);
  const handoff = selected && handoffs?.find(h => h.sessionId === selected.sessionId && h.source.goalId === goalId
    && h.source.agentId === agentId && h.source.goalInstanceId === selected.instance);
  const preparationIds = new Set(handoff?.priorPreparationTurnIds);
  if (handoff?.turnId) preparationIds.add(handoff.turnId);

  // Main directory & idle-history polling effect (pauses automatically while SSE streams an active turn).
  useEffect(() => {
    // Abort the old executor's reads during confirmation. The directory may
    // reflect the switch before the POST returns its verified replacement.
    if (handoffPending) {
      handedOff.current = selected;
      return;
    }
    const controller = new AbortController();
    const seededTurn = selected && pendingTurnRef.current?.sessionId === selected.sessionId
      ? pendingTurnRef.current.turn
      : null;
    pendingTurnRef.current = null;
    // A verified handoff changes the pinned executor, not the conversation.
    // Keep its mounted editor and history while reading the new capabilities.
    const retained = selected !== null && handedOff.current === selected;
    handedOff.current = null;
    if (!retained) {
      setView({ kind: 'loading' });
      setObserved(null);
    }
    setRefreshError(false);
    activeTurnRef.current = seededTurn;
    setActiveTurn(seededTurn);
    setLiveTurn(null);
    let timer: ReturnType<typeof setTimeout> | undefined;
    let lastRevision: string | null = null;
    let loadedHistory = retained;
    let consecutiveFailures = 0;
    let inFlight = false;
    let stopped = false;
    // Switching the executor can retain the verified conversation and its page.
    let paged = view.kind === 'history' && !!view.historyPage;
    let pendingRefresh = false;
    let pendingCursor: string | undefined;
    setLoadingEarlier(false);
    setEarlierError(false);

    function schedule(delayMs: number) {
      clearTimeout(timer);
      if (!selected || !activeRef.current || controller.signal.aborted || stopped || activeTurnRef.current) return;
      timer = setTimeout(checkVisible, delayMs);
    }

    // A single deadline covers registration and the body. Reissuing a slow opening
    // after five seconds used to start another full projection on the same Core.
    async function readHistory(target: OriginalConversation, revision: string | null, cursor?: string) {
      if (!initial) return readOriginalHistory(target, token, controller.signal, revision, setObserved);
      const deadline = new AbortController();
      const signal = AbortSignal.any([controller.signal, deadline.signal]);
      const timeout = setTimeout(() => deadline.abort(), 15_000);
      let aborted!: () => void;
      const cancelled = new Promise<never>((_, reject) => {
        aborted = () => reject(signal.reason);
        signal.addEventListener('abort', aborted, { once: true });
      });
      try {
        const page = !loadedHistory || paged ? { limit: 20, cursor } : undefined;
        return await Promise.race([cancelled, readOriginalHistory(target, token, signal, revision,
          cursor ? undefined : setObserved, page)]);
      } finally {
        clearTimeout(timeout);
        signal.removeEventListener('abort', aborted);
      }
    }

    async function read(forceSnapshot = false, cursor?: string) {
      if (controller.signal.aborted || stopped) return;
      if (inFlight) {
        pendingRefresh ||= forceSnapshot;
        if (cursor) pendingCursor = cursor;
        return;
      }
      inFlight = true;
      try {
        if (selected) {
          const result = await readHistory(selected, forceSnapshot ? null : lastRevision, cursor);
          if (controller.signal.aborted) return;
          if (cursor) {
            if (result?.historyPage?.order !== 'tail' || result.historyPage.prevCursor === cursor) throw new Error('Invalid older page');
            setView(prev => prev.kind !== 'history' || prev.historyPage?.prevCursor !== cursor ? prev : {
              ...prev, ...applyOlderManagerHistoryPage({
                current: prev.messages, gap: prev.gap, olderMessages: result.messages, olderHistoryPage: result.historyPage,
              }),
            });
            return;
          }
          consecutiveFailures = 0;
          setRefreshError(false);
          loadedHistory = true;
          if (result) {
            paged = !!result.historyPage;
            lastRevision = result.transcriptRevision;
            setView(prev => {
              const current = prev.kind === 'history' && result.historyPage ? prev : null;
              return {
                kind: 'history', imagesEnabled: result.imagesEnabled, steeringImages: result.steeringImages,
                ...reconcileManagerSnapshot({
                  existing: current?.messages ?? null, currentHistoryPage: current?.historyPage ?? null,
                  gap: current?.gap ?? null, expandedOlder: current?.expandedOlder ?? false,
                  snapshotMessages: result.messages, snapshotHistoryPage: result.historyPage,
                }),
              };
            });
            if (result.activeTurn) {
              activeTurnRef.current = result.activeTurn;
              setActiveTurn(result.activeTurn);
              clearTimeout(timer);
            }
          }
        } else {
          const { rows, instance } = await readManagedDirectory(goalId, agentId, token, controller.signal);
          if (!controller.signal.aborted) {
            // A lost launch response is not a fresh agent browser. A sole row might
            // belong to a replacement Goal, and an empty directory cannot authorize a new start.
            if (recoveryInstance !== undefined
              && (!recoveryInstance || !rows.length || rows.some(row => row.instance !== recoveryInstance))) {
              throw new OriginalSessionUnavailableError('Original launch unavailable');
            }
            const matches = restoring.current && !showList ? rows.filter(row =>
              row.status !== 'archived' && originalLocation(row).key === restoreKey) : [];
            restoring.current = false;
            if (matches.length === 1) select(matches[0]);
            else if (!restoreKey && directReader && recoveryInstance === undefined && !showList && rows.length === 1) select(rows[0]);
            else setView({ kind: 'list', rows, instance });
          }
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        const unavailable = err instanceof OriginalSessionUnavailableError
          || ((linked || initial) && err instanceof OriginalConversationReadError && [401, 403, 404, 409].includes(err.status));
        if (cursor && !unavailable) {
          setEarlierError(true);
        } else if (selected && loadedHistory && !unavailable) {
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
          setView({ kind: 'error', status: err instanceof OriginalConversationReadError ? err.status : undefined });
        }
      } finally {
        inFlight = false;
        if (controller.signal.aborted) return;
        if (cursor) setLoadingEarlier(false);
        if (pendingRefresh && !stopped) {
          pendingRefresh = false;
          void read(true);
        } else if (pendingCursor && !stopped) {
          const next = pendingCursor;
          pendingCursor = undefined;
          void read(false, next);
        } else {
          schedule(originalPollDelayMs(consecutiveFailures));
        }
      }
    }

    function checkVisible() {
      if (!activeRef.current || activeTurnRef.current) return;
      if (typeof document !== 'undefined' && document.hidden) schedule(originalPollDelayMs(consecutiveFailures));
      else void read();
    }

    earlierRef.current = cursor => {
      setLoadingEarlier(true);
      setEarlierError(false);
      void read(false, cursor);
    };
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
    if (!initial || activeRef.current) void read();
    return () => {
      earlierRef.current = null;
      manualRefreshRef.current = null;
      pausePollingRef.current = null;
      resumePollingRef.current = null;
      controller.abort();
      clearTimeout(timer);
    };
  }, [goalId, agentId, selected, token, attempt, directReader, showList, recoveryInstance, stoppedDirectory, linked, restoreKey, handoffPending]);

  // Live SSE streaming effect while an active Core turn is running.
  useEffect(() => {
    if (!selected || !activeTurn || !active) return;
    const streamController = new AbortController();
    pausePollingRef.current?.();
    let fold = initialManagerTurn(activeTurn);
    setLiveTurn({ ...fold, steered: [] });

    void (async () => {
      try {
        await streamManagerEvents(token, activeTurn.eventsPath, {
          signal: streamController.signal,
          onEvent: event => {
            if (streamController.signal.aborted) return;
            const payload = event.kind === 'turn.steered' ? event.payload : null;
            const id = typeof payload?.client_ingress_id === 'string' ? payload.client_ingress_id : '';
            const messageId = typeof payload?.message_id === 'string' ? payload.message_id : undefined;
            const message = typeof payload?.message === 'string' && payload.message.trim()
              ? payload.message.trim() : t('loopx.original.steerSent');
            fold = applyManagerEvent(fold, event);
            const { answer, steps, workSteps, earlierSteps, startedAt, error } = fold;
            setLiveTurn(prev => {
              if (prev?.turnId !== activeTurn.turnId) return prev;
              const steered = payload && (!id || !prev.steered.some(update => update.id === id))
                ? [...prev.steered, { id, message, messageId }] : prev.steered;
              return { ...prev, answer, steps, workSteps, earlierSteps, startedAt, error, steered };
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
    if (!selected || !canInspect || !active) {
      setControl(null);
      return;
    }
    if (suspendObservation) return;
    const ctrl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const inspect = async () => {
      try {
        const next = await inspectManagedTurn(selected, token, ctrl.signal);
        if (ctrl.signal.aborted) return;
        setControl(next);
        if (next?.continueGoal) {
          setStartContinueError(curr => (curr && curr.sessionId === selected.sessionId && !curr.requiresReview ? null : curr));
        }
        if (next && next.replyRoutes.length > 0) preservedRoutesRef.current = next.replyRoutes;
        // A link has no local switch event when the owner enables continuation.
        if ((next?.continuation || linked) && !activeTurn) timer = setTimeout(inspect, 30_000);
      } catch {
        if (!ctrl.signal.aborted) {
          setControl(null);
          timer = setTimeout(inspect, 30_000);
        }
      }
    };
    void inspect();
    return () => { ctrl.abort(); clearTimeout(timer); };
  }, [selected, canManage, canInspect, linked, active, token, activeTurn?.turnId, suspendObservation]);

  const choice = useManagedExecutor(
    active && canManage && view.kind === 'list' && view.rows.length === 0, goalId, token, matchedLaunch?.retry,
  );
  const executor = choice.launcher;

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
    setLaunchError(null);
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
    if (launching || !executor || !active || !canManage || actionControllerRef.current
      || view.kind !== 'list' || view.rows.length) return;
    const { signal, gen } = nextActionSignal();
    const launchHost = getLoopxHostId();
    setLaunching(true);
    setLaunchError(null);
    setControlError(null);
    setStartContinueError(null);
    try {
      if (binding?.goalInstanceId !== undefined && binding.goalInstanceId !== view.instance) {
        throw new ManagedDirectoryChanged();
      }
      const opened = await launchEmployee({
        goalId, managedAgentId: agentId, executorId: executor.id, token, signal,
        modelId: choice.model?.value, effort: choice.model?.effort, subscriptionSlot: choice.slot?.value, expectedInstance: view.instance,
      }, autoContinueOnStart, executor.managedUnrestrictedAvailable);
      if (signal.aborted || actionGenRef.current !== gen || !opened.session) return;
      if (getLoopxHostId() !== launchHost) throw new ManagedDirectoryChanged();
      if (opened.turn) pendingTurnRef.current = { sessionId: opened.session.sessionId, turn: opened.turn };
      setStartContinueError(opened.startContinueError);
      setControlError(opened.controlError);
      setShowList(false);
      select(opened.session);
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        if (getLoopxHostId() !== launchHost) {
          setLaunchError(t('loopx.original.launchChanged'));
          return;
        }
        setLaunchError(launchFailure(cause));
        if (cause instanceof ManagedDirectoryChanged) {
          // Show the winner for explicit inspection. Do not select it or replay the launch.
          setShowList(true);
          retry(n => n + 1);
        }
      }
    } finally {
      if (actionGenRef.current === gen) {
        actionControllerRef.current = null;
        setLaunching(false);
      }
    }
  }

  async function handleAdvanceTurn() {
    if (!canManage || !selected || controlBusy || activeTurn) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    // A manual Turn cannot confirm or repair a failed continuation setting.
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

  async function handleToggleContinue(recheck = false) {
    if (!canManage || !selected || !control || controlBusy) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    const nextContinue = recheck || !control.continueGoal;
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
        canPrepare: prev?.canPrepare,
        messageReadOnly: prev?.messageReadOnly,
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
    if (!canManage || !selected || !activeTurn || controlBusy) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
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

  const liveBubble = view.kind === 'history' && liveTurn && !preparationIds.has(liveTurn.turnId) ? (
    <div className="row assistant streaming original-live-turn" data-live-turn={liveTurn.turnId}>
      <StewardWorkSteps
        key={liveTurn.turnId}
        initiallyOpen
        live
        turnState={activeTurn?.status === 'interrupting' ? 'stopping' : 'streaming'}
        startedAt={liveTurn.startedAt}
        statusSteps={liveTurn.steps}
        steps={liveTurn.workSteps ?? []}
        earlierSteps={liveTurn.earlierSteps}
      />
      {liveTurn.steered.filter(item => !item.messageId || view.kind !== 'history'
        || !view.messages.some(message => message.id === item.messageId)).map((item, idx) => (
        <div key={item.id || idx} className="original-live-steered">
          <ConversationImages images={item.images} />{item.message}
        </div>
      ))}
      {liveTurn.answer && <TurnResultMessage text={liveTurn.answer}><EntityMarkdown className="markdown original-answer" text={liveTurn.answer} /></TurnResultMessage>}
      {liveTurn.error && <p role="alert" className="goal-failure">{liveTurn.error}</p>}
    </div>
  ) : null;

  const earlier = initial && view.kind === 'history' ? view.historyPage?.prevCursor : null;
  const history = view.kind === 'history' ? view.messages : undefined;
  const processFor = storedTurnWork(history, token, selected?.sessionId, activeTurn?.turnId);
  const notice = !activeTurn && control?.continueGoal
    ? continuationNotice(control.continuation, Date.now(), history) : null;
  const lastMessageAt = history?.at(-1)?.createdAt;
  const latestError = history?.reduce<ManagerMessage | undefined>((latest, message) =>
    message.role === 'error' ? message : latest, undefined);
  const isPriorError = (message: ManagerMessage) => {
    if (message !== latestError) return true;
    const index = history?.findIndex(item => item.id === message.id) ?? -1;
    const laterAnswer = index >= 0 ? history?.slice(index + 1).reduce<ManagerMessage | undefined>(
      (latest, item) => item.role === 'agent' ? item : latest, undefined) : undefined;
    return Boolean(message.turnId && laterAnswer?.turnId && message.turnId !== laterAnswer.turnId);
  };
  const canRetryLatestError = Boolean(canManage && control?.available && !activeTurn && !controlBusy);
  const runAction = control && (activeTurn ? (
    <button type="button" className="ghost original-managed-stop" disabled={controlBusy} onClick={() => void handleInterrupt()}>
      {t('composer.stop')}
    </button>
  ) : (
    <button
      type="button"
      className="primary original-managed-advance"
      data-managed-advance="true"
      disabled={controlBusy || !control.available}
      onClick={() => void handleAdvanceTurn()}
    >
      {controlBusy ? t('loopx.original.advancingTurn') : t('loopx.original.advanceTurn')}
    </button>
  ));
  const continuationSwitch = control && (
    <ContinuationSwitch compact handoff={!!handoff} checked={control.continueGoal} disabled={controlBusy}
      onChange={() => void handleToggleContinue()} />
  );
  // The live continuation owns its next eligible time. Older Cores may only report a cadence.
  const showCadenceTime = !activeTurn && (!control || (control.continueGoal && !control.continuation));
  const statusNote = notice && <div className="original-continuation-note" role="status">
    <span>{notice.text}</span>
    {canManage && notice.retry && <button type="button" className="ghost" disabled={controlBusy}
      onClick={() => void handleToggleContinue(true)}>{t('loopx.handoff.recheck')}</button>}
  </div>;
  // The attachment records the original transfer. Core owns subsequent executor changes.
  const currentRoute = observed && observed.sessionId === selected?.sessionId ? observed : undefined;
  const routeSlot = currentRoute ? currentRoute.subscriptionSlot : handoff?.destination ? undefined : handoff?.subscriptionSlot;
  const sourceTools = handoff && source && (
    <>
      <span className="managed-route">
        <span>{(currentRoute ? [currentRoute.executorId, currentRoute.modelId, currentRoute.effort]
          : handoff.destination ? [handoff.destination.executor, handoff.destination.model, handoff.destination.effort]
            : [handoff.model, handoff.effort]).filter(Boolean).join(' · ')}</span>
        {!linked && routeSlot && <span>{t('loopx.handoff.subscription')} {routeSlot}</span>}
        {source.cadence && source.cadence.minIntervalMinutes > 0 &&
          <span className="agent-handoff-cadence">{cadenceLabel(source.cadence, { showNext: showCadenceTime })}</span>}
      </span>
      {source.onSource && <button className="ghost" type="button" onClick={source.onSource}>{t('loopx.attached.source')}</button>}
    </>
  );
  const controls = linked && initial ? (
    <div className="original-managed-bar">
      <div className="original-managed-summary">
        <span className="wb-managed-chip" aria-hidden="true">∞</span>
        <div className="original-managed-copy">
          <strong>{activeTurn ? t('status.running') : control
            ? t(control.continueGoal ? 'loopx.original.autoContinueOn' : 'loopx.original.autoContinueOff')
            : t('loopx.handoff.managed')}</strong>
          {statusNote}
          {sourceTools}
        </div>
      </div>
    </div>
  ) : view.kind === 'history' && selected && canManage && control && (
    <div className="original-managed-bar" data-managed-controls="true">
      <div className="original-managed-summary">
        <span className="wb-managed-chip" aria-hidden="true">∞</span>
        <div className="original-managed-copy">
          <strong>{activeTurn ? t('status.running')
            : t(control.continueGoal ? 'loopx.original.autoContinueOn' : 'loopx.original.autoContinueOff')}</strong>
          {statusNote ?? (control.replyRoutes.length > 0 ? <span className="original-route-tags" data-managed-routes="true">
            {control.replyRoutes.map(route => (
              <span key={route} className="original-route-tag">{route}</span>
            ))}
          </span> : !activeTurn && !control.available && control.reason
            ? <span className="original-control-reason">{control.reason}</span> : null)}
          {sourceTools}
        </div>
      </div>
      <div className="original-managed-actions">
        {initial && continuationSwitch}
        {runAction}
        {active && token && currentRoute && <ManagedExecutorHandoff key={currentRoute.sessionId}
          token={token} source={currentRoute} onPending={setHandoffPending}
          continuation={<>
            <span>{t(control.continueGoal ? 'loopx.handoff.enabled' : 'loopx.handoff.disabled')}
              {control.continueGoal && source?.cadence && ' · ' + cadenceLabel(source.cadence, { showNext: showCadenceTime })}</span>
            {notice && <span>{notice.text}</span>}
          </>}
          blocked={controlBusy || !!activeTurn || refreshError} onRead={row => {
            handedOff.current = row;
            setReceipt(row);
            setView(prev => prev.kind === 'history' ? { ...prev, imagesEnabled: false, steeringImages: false } : prev);
            select(row);
            setObserved(row);
            setControl(null);
          }} />}
        {!initial && continuationSwitch}
      </div>
      {activeStartContinueError && (
        <p role="alert" className="goal-failure" data-managed-start-continue-error="true">{activeStartContinueError}</p>
      )}
      {activeControlError && activeControlError !== activeStartContinueError && (
        <p role="alert" className="goal-failure">{activeControlError}</p>
      )}
    </div>
  );
  const reply = <>
    {access?.readOnly && initial && view.kind === 'history' && <div className="original-reply-access">
      <span>{t('loopx.handoff.linkReadOnly')}</span>
      {access.onOpenAccess && <button type="button" className="ghost" onClick={access.onOpenAccess}>{t('loopx.handoff.replyAccess')}</button>}
    </div>}
    {view.kind === 'history' && selected && canReply &&
      <OriginalConversationComposer
        key={JSON.stringify([selected.sessionId, access?.operatorLinkId])}
        operatorLinkId={access?.operatorLinkId}
        token={token}
        target={selected}
        activeTurn={activeTurn}
        imagesEnabled={view.imagesEnabled}
        steeringImages={view.steeringImages}
        messageReadOnly={control?.messageReadOnly}
        starter={starter}
        onHistory={messages => {
          setRefreshError(false);
          setView({ ...view, messages, historyPage: null, gap: null, expandedOlder: false });
        }}
        onTurnStarted={(turn, input) => {
          setRefreshError(false);
          setControlError(null);
          setView(prev => prev.kind !== 'history' || prev.messages.some(item => item.turnId === turn.turnId)
            ? prev : { ...prev, messages: [...prev.messages, input] });
          attachTurn(turn);
        }}
        onTurnQueued={(turnId, input) => {
          setRefreshError(false);
          setControlError(null);
          setView(prev => prev.kind !== 'history' || prev.messages.some(item => item.turnId === turnId || item.id === input.id)
            ? prev : { ...prev, messages: [...prev.messages, input] });
        }}
        onSteered={(turnId, update) => {
          setLiveTurn(prev => prev?.turnId === turnId ? {
            ...prev, steered: [...prev.steered.filter(item => item.id !== update.id), update],
          } : prev);
        }}
      />
    }
  </>;
  const followScroll = (event: UIEvent<HTMLDivElement>) => {
    trackScroll(event.currentTarget);
    reading.current = captureReadingAnchor(event.currentTarget);
  };
  // A conversation without messages says what this place is for and starts the first message.
  const canDispatch = view.kind === 'history' && canManage && !control?.messageReadOnly && !activeTurn;
  const startWith = (kind: 'dispatch' | 'progress' | 'acceptance') => setStarter(kind === 'dispatch' ? { dispatch: true }
    : { text: t(kind === 'progress' ? 'loopx.original.starterProgress' : 'loopx.original.starterAcceptance') });
  const empty = selected && view.kind === 'history' && !view.messages.length && !liveBubble && (
    <div className="original-empty" data-original-empty="true">
      <span className="original-empty-mark" aria-hidden="true"><IconSideChat size={18} /></span>
      <h2>{t('loopx.original.startTitle', selected.agentId)}</h2>
      {canDispatch && <p>{t('loopx.original.startHint')}</p>}
      {canReply && <div className="original-empty-starters">
        {canDispatch && <button type="button" className="ghost" data-original-starter="dispatch" onClick={() => startWith('dispatch')}>
          {t('loopx.original.starterDispatch')}
        </button>}
        <button type="button" className="ghost" data-original-starter="progress" onClick={() => startWith('progress')}>
          {t('loopx.original.starterProgress')}
        </button>
        <button type="button" className="ghost" data-original-starter="acceptance" onClick={() => startWith('acceptance')}>
          {t('loopx.original.starterAcceptance')}
        </button>
      </div>}
    </div>
  );
  return <div className="goal-files-reader">
    {/* The transcript scrolls on its own where the composer is pinned below it; see loopx.css. */}
    <div className="original-transcript" ref={transcript} onScroll={followScroll}>
      {receipt && receipt === selected && canManage && !handoffPending && !refreshError &&
        currentRoute?.executorId === receipt.executorId && currentRoute?.modelId === receipt.modelId &&
        <div className="handoff-result" role="status"><IconCheckCircle size={16} />
          {t('loopx.switch.done')} {[receipt.executorId, receipt.modelId, receipt.effort].filter(Boolean).join(' · ')}
        </div>}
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
      {initial && (sourceTools || controls) && (
        <div className="attached-tools managed-session-tools" role="group" aria-label={t('loopx.handoff.managed')}>
          {controls || sourceTools}
        </div>
      )}
      {!initial && controls}
      {/* Back navigation and the unrestricted-execution notice stay above a long transcript. */}
      {selected && (!initial || (view.kind === 'history' && observed?.sessionId === selected.sessionId && observed.unrestricted)) &&
        <div className="original-session-nav">
          {!initial && <button type="button" className="text-btn original-back-btn" onClick={() => choose(null)}>
            {t('references.tab.threads')}
          </button>}
          {view.kind === 'history' && observed?.sessionId === selected.sessionId && observed.unrestricted &&
            <span role="status" className="original-permission-badge" data-managed-permission="true">
              {observed.unrestricted.confirmed && !refreshError
                ? t('loopx.original.noSandbox') : t('loopx.original.resumeNoSandbox')}
            </span>}
        </div>}
      {view.kind === 'history' && selected && canManage && !control && activeStartContinueError && (
        <p role="alert" className="goal-failure" data-managed-start-continue-error="true">{activeStartContinueError}</p>
      )}
      {view.kind === 'history' && selected && canManage && !control && activeControlError && activeControlError !== activeStartContinueError && (
        <p role="alert" className="goal-failure">{activeControlError}</p>
      )}
      {view.kind === 'loading' && (initial ? <ConversationSkeleton /> : <p role="status" className="goal-empty">{t('common.loading')}</p>)}
      {view.kind === 'error' && (stoppedDirectory && view.status === 409
        ? <p role="status" className="goal-empty">{t('loopx.original.stoppedDirectory')}</p>
        : <p role="alert" className="goal-failure">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button></p>)}
      {view.kind === 'history' && refreshError && <p role="alert" className="goal-failure" data-original-refresh-error="true">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => manualRefreshRef.current?.()}>{t('common.retry')}</button></p>}
      {launchError && view.kind !== 'history' && <p role="alert" className="goal-failure">{launchError}</p>}
      {view.kind === 'list' && (view.rows.length ? <ul className="goal-files-list">{view.rows.map(row =>
        <li key={row.sessionId}><button type="button" className="goal-files-row" onClick={() => choose(row)}>
          <strong>{row.updatedAt && Number.isFinite(Date.parse(row.updatedAt)) ? formatDateTime(row.updatedAt) : row.agentId}</strong>
          <small>{row.sessionId}</small>
        </button></li>)}</ul> : <div className="original-empty-launch">
          {!externalThreads.length && !(canManage && executor) && <p className="goal-empty">{t('loopx.original.empty')}</p>}
          {canManage && <div className="original-launch-bar" data-managed-launch="true">
            <ExecutorPicker choice={choice} disabled={launching} />
            <ContinuationSwitch launching checked={autoContinueOnStart} disabled={launching}
              onChange={() => setAutoContinueOnStart(value => !value)} />
            <button
              type="button"
              className="primary"
              data-managed-start="true"
              disabled={launching || !executor}
              onClick={() => void handleStartManaged()}
            >
              {launching ? t('loopx.original.startingManaged') : t('loopx.original.startManaged')}
            </button>
          </div>}
        </div>)}
      {earlier && <div className="steward-history-more">
        <button type="button" className="steward-history-more-btn" data-original-load-earlier="true"
          disabled={loadingEarlier} aria-busy={loadingEarlier} onClick={() => earlierRef.current?.(earlier)}>
          {loadingEarlier ? t('loopx.stewardHistory.loadingEarlier') : t('loopx.stewardHistory.loadEarlier')}
        </button>
        {earlierError && <p className="steward-history-more-error" role="alert">{t('loopx.stewardHistory.loadEarlierFailed')}</p>}
      </div>}
      {view.kind === 'history' && (view.messages.length ? <ol className="original-messages">{view.messages.map((message, index) => {
        // A completed handoff keeps its receipt marker out of what is read and copied.
        const answer = handoff?.phase === 'completed' && message.turnId && preparationIds.has(message.turnId)
          ? message.text.replace(/\nHANDOFF_READ [0-9a-f]{64}\s*$/, '') : message.text;
        const time = message.createdAt && Number.isFinite(Date.parse(message.createdAt))
          ? <time className="message-time" dateTime={message.createdAt} title={formatDateTime(message.createdAt)}>{clockLabel(message.createdAt)}</time>
          : null;
        return <li key={message.id} data-message-key={message.id} className={message.role === 'user' ? 'row user' : 'row assistant'}>
          {active && message.turnId && !preparationIds.has(message.turnId) && processFor(message)}
          {message.role === 'user' ? <div className="bubble">
            <ConversationImages images={message.images} />
            {message.origin === 'native_loopx' && <span className="term-chip">LoopX</span>}
            {handoff && message.turnId && preparationIds.has(message.turnId)
              ? linked ? t('loopx.attached.details') : <details className="handoff-details"><summary>{t('loopx.attached.details')}{!initial && <> · {handoff.model} · {handoff.effort}</>}</summary>
                  <pre>{message.text}</pre></details>
              : <ChatMessagePreview text={message.text}>{message.text}</ChatMessagePreview>}
          </div> : message.role === 'error'
            ? turnError(message, isPriorError(message),
              canRetryLatestError && message === latestError && !isPriorError(message)
                ? () => void handleAdvanceTurn() : undefined)
            : handoff?.phase === 'completed' && message.turnId && preparationIds.has(message.turnId)
              ? <EntityMarkdown className="markdown original-answer" text={answer} />
            : <TurnResultMessage text={message.text}><EntityMarkdown className="markdown original-answer" text={message.text} /></TurnResultMessage>}
          {/* As under any answer: copy beside the time. */}
          {message.role === 'agent'
            ? <div className="row message-actions"><CopyButton text={answer} label={t('view.copyAnswer')} />{time}</div>
            : time}
        </li>;
      })}</ol>
        : !liveBubble && empty)}
      {liveBubble}
    </div>
    {selected && <div className={techInMenu ? 'original-selection original-selection-from-menu' : 'original-selection'}>
      <details className="original-tech-fold" open={techOpen || undefined} onToggle={event => setTechOpen(event.currentTarget.open)}>
        <summary>{t('loopx.original.techDetails')}</summary>
        <div className="original-tech-grid">
          <div><span>{t('loopx.original.agent')}</span>{selected.agentId}</div>
          <div><span>{t('loopx.original.executor')}</span>{observed?.executorId ?? selected.executorId ?? t('common.unknown')}</div>
          <div><span>{t('loopx.original.created')}</span>{selected.createdAt && Number.isFinite(Date.parse(selected.createdAt))
            ? <time dateTime={selected.createdAt} title={formatDateTime(selected.createdAt)}>{clockLabel(selected.createdAt)}</time>
            : <span>{t('common.unknown')}</span>}</div>
          <div><span>{t('loopx.original.lastMessage')}</span>{lastMessageAt && Number.isFinite(Date.parse(lastMessageAt))
            ? <time dateTime={lastMessageAt} title={formatDateTime(lastMessageAt)}>{clockLabel(lastMessageAt)}</time>
            : <span>{t('common.unknown')}</span>}</div>
          <div><span>{t('statusPanel.sessionId')}</span><small>{selected.sessionId}</small></div>
          <div><span>{t('loopx.goal.model')}</span>{observed?.modelId ?? selected.modelId ?? t('common.unknown')}</div>
          <div><span>{t('loopx.goal.effort')}</span>{observed?.effort ?? selected.effort ?? t('common.unknown')}</div>
          <div><span>{t('statusPanel.permission')}</span>{observed?.unrestricted
            ? observed.unrestricted.confirmed && !refreshError ? t('loopx.original.noSandbox') : t('loopx.original.resumeNoSandbox')
            : t('common.unknown')}</div>
          {canManage && <div><span>{t('loopx.original.subscription')}</span>
            {observed?.subscriptionSlot ?? selected.subscriptionSlot ?? t('common.unknown')}
          </div>}
        </div>
        {techOpen && !linked && view.kind === 'history' && selected &&
          <OarSessionStatus key={selected.sessionId} source="core" target={selected} token={token} />}
        {techOpen && view.kind === 'history' && selected && canManage &&
          <OriginalConversationTask target={selected} token={token} />}
      </details>
    </div>}
    {access?.replySlot ? createPortal(reply, access.replySlot) : reply}
  </div>;
}

// If Core lost the first reply, expose its session chooser without automatically resubmitting.
export function LaunchedConversation({ binding, token, active, onOpened, ...access }: ReceiverAccess & {
  onOpened?: () => void;
  binding: GoalBinding; token: string; active: boolean;
}) {
  const { goalId, goalInstanceId: instance, managedAgentId: agentId, managedLaunch } = binding;
  const sessionId = managedLaunch?.sessionId;
  if (!agentId || isLinked(access) && !sessionId?.trim()) return null;
  return <section className="thread attached-history" aria-label={t('loopx.handoff.managed')}>
    <AgentConversations onOpened={onOpened} key={JSON.stringify([goalId, instance, agentId, sessionId])} binding={binding} access={access} directReader active={active} goalId={goalId} agentId={agentId} token={token}
      initial={sessionId ? { goalId, agentId, instance, sessionId, updatedAt: null } : undefined} />
  </section>;
}

/** A completed handoff opens the exact Core session in its existing thread slot. */
export function ManagedConversation({ handoff, threadId, token, active, onOpened, onSource, ...access }: ReceiverAccess & {
  onOpened?: () => void;
  threadId?: string;
  handoff: AgentHandoff; token: string; active: boolean; onSource?: () => void;
}) {
  const { goalId, agentId, goalInstanceId } = handoff.source;
  const linked = isLinked(access);
  const [cadence, setCadence] = useState<HandoffCadence | null>(null);
  useEffect(() => {
    if (linked || !threadId || !active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const view = await previewAgentHandoff(token, threadId, controller.signal);
        if (!controller.signal.aborted) setCadence(view.handoff?.sessionId === handoff.sessionId ? view.cadence : null);
      } catch { if (!controller.signal.aborted) setCadence(null); }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 60_000);
    };
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [token, threadId, active, handoff.sessionId, linked]);
  if (!handoff.sessionId || handoff.phase !== 'completed') return null;
  const initial = { goalId, agentId, instance: goalInstanceId, sessionId: handoff.sessionId, updatedAt: null };
  return <section className="thread attached-history" aria-label={t('loopx.handoff.managed')}>
    <AgentConversations onOpened={onOpened} key={JSON.stringify([goalId, goalInstanceId, agentId, handoff.sessionId])} initial={initial} access={access} source={{ cadence: linked ? null : cadence, onSource }} handoffs={[handoff]} directReader active={active}
      goalId={goalId} agentId={agentId} token={token} />
  </section>;
}

export function OriginalConversations({ original, handoffs, goalId, agents, token, binding, directReader, active = true, hostTurns, goalStopped = false, onAgentsChanged, memberTitled = false, registerSignal = 0, techInMenu = false, techSignal = 0, onTechAvailable }: {
  original?: OriginalConversation; handoffs?: AgentHandoff[]; directReader?: boolean; active?: boolean; binding?: GoalBinding | null;
  goalId: string; agents?: string[]; token?: string; hostTurns?: HostTurnObservation | null; goalStopped?: boolean; onAgentsChanged?: () => void;
  /** The page title already names this member, so the reader does not repeat the line. */
  memberTitled?: boolean;
  /** Counts the page menu's requests to register a member. */
  registerSignal?: number;
  /** The page menu opens the technical details, so closed they leave no row above the composer. */
  techInMenu?: boolean;
  /** Counts the page menu's requests to open the technical details. */
  techSignal?: number;
  /** Reports whether a conversation is open, so the menu offers the details only then. */
  onTechAvailable?: (available: boolean) => void;
}) {
  const [selection, setSelection] = useState<{ original?: OriginalConversation; id: string } | null>(null);
  const navigation = useContext(VisibleOriginal);
  const [restore, setRestore] = useState(() => directReader && active && !original && navigation?.pending.current
    && navigation.restore?.goalId === goalId ? navigation.restore : undefined);
  useLayoutEffect(() => {
    if (!restore) return;
    if (navigation) navigation.pending.current = false;
    if (original) setRestore(undefined);
    else if (restore.agentId && agents && !agents.includes(restore.agentId)) {
      // A removed member cannot be replaced by the sole remaining sibling.
      setRestore({ ...restore, agentId: undefined });
    }
  }, [restore, navigation, agents, original]);
  const choose = (id: string) => {
    setRestore(undefined);
    setSelection({ original, id });
  };
  const chosen = selection && selection.original === original ? selection.id
    : original?.goalId === goalId ? original.agentId : restore?.agentId ?? null;
  const host = getLoopxHostId();
  // A verified write bridges only the current snapshot. The next read owns the full list.
  const [receipt, setReceipt] = useState<{ before: string[]; members: string[] } | null>(null);
  const [rosterCheck, setRosterCheck] = useState<{
    before: string[] | null; id: string; launchRequested: boolean; duplicate: boolean;
  } | null>(null);
  const [registerOpen, setRegisterOpen] = useState(false);
  const [draftAgentId, setDraftAgentId] = useState('');
  const [registerContinue, setRegisterContinue] = useState(true);
  const [registerBusy, setRegisterBusy] = useState<'launch' | 'register' | null>(null);
  const [registerError, setRegisterError] = useState<string | null>(null);
  // With the member line gone, registering lives in the page menu.
  useEffect(() => { if (registerSignal) { setRegisterError(null); setRegisterOpen(true); } }, [registerSignal]);
  const [initialLaunch, setInitialLaunch] = useState<InitialAgentLaunch | null>(null);
  const registerCtrlRef = useRef<AbortController | null>(null);

  const canRegister = Boolean(
    agents && !goalStopped && (directReader
      || ((binding?.permission === 'workspace_auto' || binding?.permission === 'full_access') && binding.goalId === goalId)),
  );

  // Invalidate the next write before a late response can start a session or arm continuation.
  useLayoutEffect(() => {
    setSelection(null);
    setReceipt(null);
    setRosterCheck(null);
    setRegisterOpen(false);
    setRegisterContinue(true);
    setDraftAgentId('');
    setRegisterBusy(null);
    setRegisterError(null);
    setInitialLaunch(null);
  }, [canRegister, goalId, token, host, binding?.goalInstanceId, original]);

  const registration = useManagedExecutor(registerOpen && canRegister && active, goalId, token);
  const launcher = registration.launcher;
  useLayoutEffect(() => {
    setRegisterBusy(null);
    if (!registerOpen) {
      registration.setId('');
      registration.setModel(undefined);
      registration.setSlot(undefined);
      setRegisterContinue(true);
    }
    return () => {
      registerCtrlRef.current?.abort();
      registerCtrlRef.current = null;
    };
  }, [registerOpen, active, canRegister, goalId, token, host, binding?.goalInstanceId, registration.setId, registration.setModel, registration.setSlot]);

  if (!agents) return <p role="alert" className="goal-failure">{t('loopx.goal.stateUnavailable')}</p>;

  const roster = agents;
  const mergedAgents = receipt?.before === roster ? receipt.members : roster;
  // A poll can land during the POST, including in the same render as its failure.
  // Compare against the roster at refresh time, never the one captured at submit.
  if (rosterCheck?.before === null) setRosterCheck({ ...rosterCheck, before: roster });
  const check = rosterCheck && rosterCheck.id === normalizeAgentIdDraft(draftAgentId) ? rosterCheck : null;
  const recovered = check && roster.includes(check.id) ? check : null;
  const awaitingRoster = !!check && check.before === roster && !!onAgentsChanged;
  const errorMessage = check
    ? t(check.duplicate ? 'loopx.original.registerAgentDuplicate' : 'loopx.original.registerAgentUnknown')
    : registerError;

  async function handleRegisterSubmit(mode: 'launch' | 'register') {
    if (!active || !canRegister || host !== getLoopxHostId() || registerCtrlRef.current) return;
    if (awaitingRoster || recovered || (mode === 'launch' && !launcher)) return;
    const normalized = normalizeAgentIdDraft(draftAgentId);
    if (!normalized) {
      setRegisterError(t('loopx.original.registerAgentInvalid'));
      return;
    }
    if (mergedAgents.includes(normalized)) {
      setRegisterError(t('loopx.original.registerAgentDuplicate'));
      return;
    }
    const ctrl = new AbortController();
    registerCtrlRef.current = ctrl;
    const current = () => !ctrl.signal.aborted && host === getLoopxHostId();
    setRegisterBusy(mode);
    setRosterCheck(null);
    setRegisterError(null);
    try {
      const registered = await registerGoalAgent({
        goalId,
        agentId: normalized,
        requireNew: true,
        token,
        signal: ctrl.signal,
      });
      if (!current()) return;
      let nextLaunch: InitialAgentLaunch | null = null;
      if (mode === 'launch' && launcher) {
        try {
          nextLaunch = await launchEmployee({
            goalId, managedAgentId: registered.agentId, executorId: launcher.id, token, signal: ctrl.signal,
            modelId: registration.model?.value, effort: registration.model?.effort, subscriptionSlot: registration.slot?.value, expectedInstance: binding?.goalInstanceId,
          }, registerContinue, launcher.managedUnrestrictedAvailable);
        } catch (error) {
          nextLaunch = {
            agentId: registered.agentId, session: null, turn: null,
            retry: { executorId: launcher.id, model: registration.model, slot: registration.slot, continueGoal: registerContinue },
            launchError: t('loopx.original.registeredNotStarted', launchFailure(error)),
            controlError: null, startContinueError: null,
          };
        }
      }
      if (!current()) return;
      // Publish the selection and its first Turn together even for an empty roster.
      setInitialLaunch(nextLaunch);
      setReceipt({ before: roster, members: registered.registeredAgents });
      setRegisterOpen(false);
      setDraftAgentId('');
      setRegisterError(null);
      choose(registered.agentId);
      onAgentsChanged?.();
    } catch (cause) {
      if (!current()) return;
      // A lost response can follow a committed write. Re-read the roster without
      // claiming the member or replaying either registration or launch.
      const duplicate = cause instanceof RegisterGoalAgentError && cause.status === 409
        && cause.errorKind === 'agent_identity_already_registered';
      if (duplicate || !(cause instanceof RegisterGoalAgentError) || cause.status < 400 || cause.status === 408 || cause.status >= 500) {
        setRosterCheck({ before: null, id: normalized, launchRequested: mode === 'launch', duplicate });
        onAgentsChanged?.();
      } else if (cause.errorKind === 'agent_identity_invalid' || cause.errorKind === 'agent_identity_empty') {
        setRegisterError(t('loopx.original.registerAgentInvalid'));
      } else {
        setRegisterError(cause.message.trim() || t('loopx.original.controlError'));
        if (cause.errorKind === 'goal_stopped') onAgentsChanged?.();
      }
    } finally {
      if (registerCtrlRef.current === ctrl) {
        registerCtrlRef.current = null;
        setRegisterBusy(null);
      }
    }
  }

  function closeRegistration() {
    if (recovered) setDraftAgentId('');
    setRegisterOpen(false);
    setRegisterError(null);
    if (recovered || rosterCheck?.before !== roster) setRosterCheck(null);
  }

  const registerPanel = !canRegister || !registerOpen ? null : recovered ? (
    <div className="original-register-panel">
      <span role="status" className="managed-goal-agent">
        {t('loopx.original.registerAgentFound', recovered.id, recovered.launchRequested)}
      </span>
      <div className="original-register-actions">
        <button type="button" className="primary" data-register-agent-view="true" onClick={() => {
          setInitialLaunch(null);
          choose(recovered.id);
          closeRegistration();
        }}>{t('loopx.original.registerAgentView')}</button>
        <button type="button" className="text-btn" onClick={closeRegistration}>{t('common.close')}</button>
      </div>
    </div>
  ) : (
    <form
      className="original-register-panel"
      data-register-agent-form="true"
      onSubmit={event => {
        event.preventDefault();
        void handleRegisterSubmit(launcher ? 'launch' : 'register');
      }}
    >
      <div className="original-register-fields">
        <input
          type="text"
          className="original-register-input"
          data-register-agent-input="true"
          aria-label={t('loopx.original.registerAgentIdLabel')}
          placeholder={t('loopx.original.registerAgentIdPlaceholder')}
          value={draftAgentId}
          disabled={registerBusy !== null}
          onChange={event => {
            setDraftAgentId(event.target.value);
            setRegisterError(null);
          }}
        />
        <ExecutorPicker choice={registration} disabled={registerBusy !== null} />
      </div>
      {launcher && <ContinuationSwitch launching checked={registerContinue}
        disabled={registerBusy !== null} onChange={() => setRegisterContinue(value => !value)} />}
      <div className="original-register-actions">
        {launcher && <button
          type="submit"
          className="primary"
          data-register-agent-submit="launch"
          disabled={registerBusy !== null || awaitingRoster}
        >
          {registerBusy === 'launch' ? t('loopx.original.startingManaged') : t('loopx.original.registerAndStart')}
        </button>}
        <button
          type={launcher ? 'button' : 'submit'}
          className={launcher ? 'ghost' : 'primary'}
          data-register-agent-submit="register"
          disabled={registerBusy !== null || awaitingRoster}
          onClick={launcher ? () => void handleRegisterSubmit('register') : undefined}
        >
          {registerBusy === 'register' ? t('loopx.original.registering') : t('loopx.original.registerOnly')}
        </button>
        <button
          type="button"
          className="text-btn"
          data-register-agent-cancel="true"
          disabled={registerBusy !== null}
          onClick={closeRegistration}
        >
          {t('common.cancel')}
        </button>
      </div>
      {errorMessage && <div className="original-register-actions">
        <span role="alert" className="goal-failure">{errorMessage}</span>
        {check && onAgentsChanged && <button type="button" className="text-btn" data-register-agent-refresh="true"
          onClick={() => { setRosterCheck({ ...check, before: null }); onAgentsChanged(); }}>{t('loopx.original.registerAgentRefresh')}</button>}
      </div>}
    </form>
  );

  // Only a directory visit may implicitly select the sole remaining member.
  const missingOriginal = (original || restore) && (!chosen || !mergedAgents.includes(chosen));
  const unavailable = missingOriginal && <p role="alert" className="goal-failure">{t('loopx.original.memberUnavailable')}</p>;
  if (!mergedAgents.length) {
    return <>
      <div className="original-agent-header">
        {unavailable || <p className="goal-empty">{t('loopx.original.noAgents')}</p>}
        {canRegister && !registerOpen && (
          <button
            type="button"
            className="ghost"
            data-register-agent-open="true"
            onClick={() => { setRegisterError(null); setRegisterOpen(true); }}
          >
            + {t('loopx.original.registerAgent')}
          </button>
        )}
      </div>
      {registerPanel}
    </>;
  }

  const agent = chosen && mergedAgents.includes(chosen) ? chosen
    : !original && !restore && mergedAgents.length === 1 ? mergedAgents[0]! : null;
  // A poll may publish the new member before the registration request returns.
  // Mount its conversation once the launch receipt can seed the session or retry.
  const registering = registerBusy !== null && agent === normalizeAgentIdDraft(draftAgentId);
  const externalThreads = agent ? (hostTurns?.threads ?? []).filter(row => row.agent === agent) : [];
  // The page title names the only member, so the reader does not repeat the line.
  const namedByTitle = memberTitled && Boolean(agent) && mergedAgents.length === 1;
  const showMemberLine = directReader && !missingOriginal && (mergedAgents.length === 1 || !agent) && !namedByTitle;
  const showRegister = canRegister && !registerOpen && !namedByTitle;
  return <>
    {unavailable || showMemberLine || mergedAgents.length > 1 || showRegister ? <div className="original-agent-header">
      {unavailable}
      {showMemberLine && <p className="managed-goal-agent">{agent ?? t('loopx.original.choose')}</p>}
      {(mergedAgents.length > 1 || missingOriginal) && <div className="original-agent-choices" role="group" aria-label={t('loopx.original.choose')}>{mergedAgents.map(id =>
        <button type="button" key={id} className="ghost" aria-pressed={id === agent} onClick={() => { setInitialLaunch(null); choose(id); }}>{id === agent && <IconCheck size={14} />}{id}</button>)}</div>}
      {showRegister && (
        <button
          type="button"
          className="ghost original-register-trigger"
          data-register-agent-open="true"
          onClick={() => { setRegisterError(null); setRegisterOpen(true); }}
        >
          + {t('loopx.original.registerAgent')}
        </button>
      )}
    </div> : null}
    {registerPanel}
    {agent && !registering && <AgentConversations
      initial={original?.goalId === goalId && original.agentId === agent ? original : undefined}
      restoreKey={!selection && !original ? restore?.key : undefined}
      key={JSON.stringify([host, goalId, binding?.goalInstanceId, agent, token, original?.sessionId])}
      handoffs={handoffs} directReader={directReader} goalStopped={goalStopped} active={active} binding={binding}
      goalId={goalId} agentId={agent} token={token} externalThreads={externalThreads} initialLaunch={initialLaunch}
      techInMenu={techInMenu} techSignal={techSignal} onTechAvailable={onTechAvailable} />}
  </>;
}
