import { randomId } from '../random-id';
import { ConversationSkeleton } from './ConversationSkeleton';
import { originalLocation, VisibleOriginal } from '../update-conversation';
import { useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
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
  readOriginalQueue,
  mutateOriginalQueuedTurn,
  steerOriginalQueuedTurn,
  registerGoalAgent,
  runManagedTurn,
  selectPreferredManagedExecutor,
  startManagedSession,
  supportsManagedQueueSteering,
  verifyManagedLaunch,
  enableManagedLaunch,
  type ManagedExecutorOption,
  type ManagedLaunchOption,
  type ManagedTurnControlState,
  type OriginalConversation,
  type OriginalQueuedTurn,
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

import { ConversationImages, OriginalConversationComposer, type SteeringUpdate } from './OriginalConversationComposer';
import { OriginalQueueTray } from './OriginalQueueTray';
import { Popover } from './Popover';
import { permissionLabel } from './HandoffPicker';
import { ManagedPermissionButton, useManagedExecutorHandoff } from './ManagedExecutorHandoff';
import { IconChevron, IconCheck, IconCheckCircle, IconHandover, IconInfo, IconPlay, IconRefresh, IconStop } from './icons';
import { OarSessionStatus } from './OarSessionStatus';
import { OriginalConversationTask } from './OriginalConversationTask';
import { previewAgentHandoff, type AgentHandoff, type GoalBinding, type HandoffCadence } from '../loopx/launch';
import { cadenceLabel } from './AgentHandoffDialog';
import { clockLabel } from '../timeline';
import { ChatMessagePreview, TurnResultMessage } from './ChatMessagePreview';
import { EntityMarkdown } from './EntityMarkdown';
import { StewardWorkSteps } from './StewardWorkSteps';
import { storedTurnWork } from './StoredTurnWork';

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

function normalizeSteerText(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

/** SSE and the POST acknowledgement can describe the same steering ingress. */
function mergeSteeringUpdates(...groups: readonly SteeringUpdate[][]): SteeringUpdate[] {
  const merged: SteeringUpdate[] = [];
  for (const update of groups.flat()) {
    const index = merged.findIndex(existing =>
      Boolean(update.id && (existing.id === update.id || existing.clientIngressId === update.id))
      || Boolean(update.clientIngressId && (existing.id === update.clientIngressId
        || existing.clientIngressId === update.clientIngressId))
      || Boolean(update.messageId && existing.messageId === update.messageId));
    if (index < 0) {
      merged.push(update);
    } else if (update.message.length > merged[index]!.message.length) {
      merged[index] = { ...merged[index]!, ...update };
    }
  }
  return merged;
}

type View =
  | { kind: 'loading' }
  | { kind: 'error'; status?: number }
  | { kind: 'list'; rows: OriginalConversation[]; instance: string | null }
  | ({ kind: 'history'; imagesEnabled: boolean; steeringImages: boolean } & ManagerHistoryReconcileResult);

type LiveTurnView = Pick<ManagerTurn, 'turnId' | 'startedAt' | 'answer' | 'steps' | 'workSteps' | 'earlierSteps' | 'error'> & {
  steered: SteeringUpdate[];
};

export function ContinuationSwitch({ checked, disabled, onChange, launching, handoff, compact, menu = false }: {
  checked: boolean; disabled: boolean; onChange: () => void; launching?: boolean; handoff?: boolean; compact?: boolean; menu?: boolean;
}) {
  const label = t(handoff ? 'loopx.handoff.managedContinue' : 'loopx.original.autoContinue');
  const control = <button type="button" role="switch" className="personal-switch" aria-label={label} aria-checked={checked}
    data-managed-continue={launching ? undefined : 'true'} data-managed-start-continue={launching ? 'true' : undefined}
    disabled={disabled} onClick={onChange}><span /></button>;
  if (menu) return <div className="pop-item original-continue-row">
    <span className="pop-item-icon"><IconRefresh size={18} /></span>
    <span className="pop-item-text"><span className="pop-item-label">{t('loopx.original.autoContinue')}</span></span>
    {control}
  </div>;
  return <label className="original-continue-toggle">
    {!compact && t('loopx.original.autoContinue')}
    {control}
  </label>;
}

type SessionScopedError = {
  sessionId: string;
  requiresReview?: boolean;
  /** A launch/configuration failure remains meaningful while its session later runs. */
  preserveDuringTurn?: boolean;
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
    result.controlError = { sessionId, message: t('loopx.original.launchChanged'), preserveDuringTurn: true };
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
        requiresReview: error instanceof ManagedDirectoryChanged, preserveDuringTurn: true };
      return result;
    }
  }
  try {
    const ack = await runManagedTurn(session, token, signal, randomId(), stamp);
    // A recovered receipt may already be terminal. Let history render it without opening a live stream.
    result.turn = parseManagerActiveTurn(sessionId, { active_turn: { turn_id: ack.turnId, status: ack.status } });
  } catch {
    signal.throwIfAborted();
    result.controlError = { sessionId, message: t('loopx.original.launchChanged'), preserveDuringTurn: true };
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

type ManagedHeaderAccess = {
  headerSlot?: HTMLElement | null;
  onContinueGoalChanged?: (sessionId: string, continueGoal: boolean) => void;
};

const isLinked = (access?: ReceiverAccess) => Boolean(access?.readOnly || access?.operatorLinkId);

function HeaderAutoContinue({ checked, running, busy, onToggle }: {
  checked: boolean; running: boolean; busy: boolean; onToggle: () => void;
}) {
  const label = running && !checked
    ? t('loopx.original.headerRunning')
    : checked ? t('loopx.original.autoContinue') : t('loopx.original.headerPaused');
  const action = checked ? t('loopx.original.disableAutoContinue') : t('loopx.original.enableAutoContinue');
  const state = running ? 'running' : checked ? 'autocontinue' : 'paused';
  return <button type="button" role="switch" aria-checked={checked} aria-busy={busy || undefined}
    aria-label={`${label} · ${action}`} title={action} disabled={busy}
    className={`managed-header-autocontinue is-${state}`}
    data-managed-header-autocontinue="true"
    data-continue-goal={checked ? 'true' : 'false'}
    data-managed-state={state}
    onClick={onToggle}>
    {running && <span className="managed-header-auto-pulse" aria-hidden="true" />}
    <span className="managed-header-auto-infinity" aria-hidden="true">∞</span>
    <span className="managed-header-auto-label">{label}</span>
  </button>;
}

function AgentConversations({
  handoffs, initial, restoreKey, onOpened, source, goalId, agentId, token, binding, directReader, access, goalStopped = false, active = true, externalThreads = [], initialLaunch = null, headerSlot, onContinueGoalChanged,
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
} & ManagedHeaderAccess) {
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
  const [observed, setObserved] = useState<OriginalConversation | null>(null);
  const [view, setView] = useState<View>({ kind: 'loading' });
  useEffect(() => setTechOpen(false), [selected?.sessionId]);
  useEffect(() => {
    setQueueTurns([]);
    setOptimisticQueueTurns([]);
    setQueueError(null);
    setQueueBusyTurnId(null);
    setCancelledQueueIds(new Set());
    setPromotedQueue({});
    setSteeredExtras([]);
    setExecutorCapabilities(null);
    setQueueNonce(0);
  }, [selected?.sessionId]);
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
  const [queueTurns, setQueueTurns] = useState<OriginalQueuedTurn[]>([]);
  const [optimisticQueueTurns, setOptimisticQueueTurns] = useState<OriginalQueuedTurn[]>([]);
  const [queueNonce, setQueueNonce] = useState(0);
  const [queueBusyTurnId, setQueueBusyTurnId] = useState<string | null>(null);
  const [queueError, setQueueError] = useState<string | null>(null);
  const [cancelledQueueIds, setCancelledQueueIds] = useState<ReadonlySet<string>>(new Set());
  const [promotedQueue, setPromotedQueue] = useState<Readonly<Record<string, {
    targetTurnId: string; clientIngressId: string; messageId?: string;
  }>>>({});
  const [steeredExtras, setSteeredExtras] = useState<SteeringUpdate[]>([]);
  const [executorCapabilities, setExecutorCapabilities] = useState<ManagedExecutorOption[] | null>(null);
  useEffect(() => {
    setSteeredExtras([]);
  }, [activeTurn?.turnId]);
  const viewMessagesRef = useRef<ManagerMessage[]>([]);
  viewMessagesRef.current = view.kind === 'history' ? view.messages : [];
  const queueTurnsRef = useRef<OriginalQueuedTurn[]>([]);
  const refreshQueue = () => setQueueNonce(value => value + 1);
  const queuedTurns = [
    ...queueTurns,
    ...optimisticQueueTurns.filter(local => !queueTurns.some(row => row.turnId === local.turnId)),
  ].filter(row => !cancelledQueueIds.has(row.turnId) && !promotedQueue[row.turnId]);
  queueTurnsRef.current = queuedTurns;
  const activeExecutorId = observed && observed.sessionId === selected?.sessionId
    ? observed.executorId ?? selected?.executorId
    : selected?.executorId;
  const activeExecutorCapability = executorCapabilities?.find(row => row.id === activeExecutorId) ?? null;
  const steeringSupported = supportsManagedQueueSteering(activeExecutorId, activeExecutorCapability);
  const activeTurnAllowsSteer = Boolean(activeTurn && ['starting', 'running'].includes(activeTurn.status.toLowerCase()));
  const canSteerQueue = activeTurnAllowsSteer && steeringSupported;
  const steeringImages = view.kind === 'history' ? view.steeringImages : false;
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
  const continueGoalChangedRef = useRef(onContinueGoalChanged);
  continueGoalChangedRef.current = onContinueGoalChanged;
  const activeTurnRef = useRef<ManagerActiveTurn | null>(activeTurn);
  activeTurnRef.current = activeTurn;
  const activeTurnId = activeTurn?.turnId;
  // A failed manual advance can race Core's own wake-up. A newly observed live turn makes that
  // old 409 historical; errors from an interrupt on the same turn do not re-run this transition.
  const clearTransientControlErrors = (sessionId: string) => {
    setControlError(curr => curr?.sessionId === sessionId && !curr.preserveDuringTurn ? null : curr);
    setStartContinueError(curr => curr?.sessionId === sessionId && !curr.preserveDuringTurn ? null : curr);
  };
  useEffect(() => {
    if (selected?.sessionId && activeTurnId) clearTransientControlErrors(selected.sessionId);
  }, [selected?.sessionId, activeTurnId]);
  const earlierRef = useRef<((cursor: string) => void) | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [earlierError, setEarlierError] = useState(false);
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
              clearTransientControlErrors(selected.sessionId);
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
      refreshQueue();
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

  // The durable queue is separate from the transcript. Read it whenever an
  // active turn exists, after explicit queue writes, and on manual refresh.
  useEffect(() => {
    if (!selected || (!activeTurn?.turnId && queueNonce === 0)) return;
    const controller = new AbortController();
    void readOriginalQueue(selected, token, controller.signal)
      .then(snapshot => {
        if (controller.signal.aborted) return;
        setQueueTurns(snapshot.turns);
        // The first successful GET owns optimistic rows. If one has already
        // started, its turn id is absent and history reveals it in FIFO order.
        setOptimisticQueueTurns([]);
        setQueueError(null);
      })
      .catch(error => {
        if (controller.signal.aborted) return;
        const olderCore = error instanceof OriginalConversationReadError
          ? [400, 404, 405, 501].includes(error.status)
          : error instanceof Error && /invalid queued turn/i.test(error.message);
        if (olderCore) {
          setQueueTurns([]);
          setOptimisticQueueTurns([]);
        }
        // Transient 5xx/network failures preserve the last durable rows.
      });
    return () => controller.abort();
  }, [selected, token, activeTurn?.turnId, queueNonce]);

  // Executor capability metadata refines the conservative Codex/FIFO default.
  useEffect(() => {
    if (!selected || !activeTurn?.turnId) return;
    const controller = new AbortController();
    void fetchManagedExecutors(token, controller.signal)
      .then(rows => { if (!controller.signal.aborted) setExecutorCapabilities(rows); })
      .catch(() => { if (!controller.signal.aborted) setExecutorCapabilities(null); });
    return () => controller.abort();
  }, [selected, token, activeTurn?.turnId]);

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
            const queuedTurnId = typeof payload?.queued_turn_id === 'string' ? payload.queued_turn_id : undefined;
            const queued = queuedTurnId ? queueTurnsRef.current.find(row => row.turnId === queuedTurnId) : undefined;
            const queuedMessage = queuedTurnId
              ? viewMessagesRef.current.find(row => row.role === 'user' && row.turnId === queuedTurnId) : undefined;
            const message = typeof payload?.message === 'string' && payload.message.trim()
              ? payload.message.trim()
              : queuedMessage?.text || queued?.preview || t('loopx.original.steerSent');
            if (queuedTurnId) {
              setPromotedQueue(prev => prev[queuedTurnId] ? prev : {
                ...prev,
                [queuedTurnId]: { targetTurnId: activeTurn.turnId, clientIngressId: id,
                  ...(messageId ? { messageId } : {}) },
              });
              setQueueTurns(prev => prev.filter(row => row.turnId !== queuedTurnId));
              setOptimisticQueueTurns(prev => prev.filter(row => row.turnId !== queuedTurnId));
              refreshQueue();
            }
            fold = applyManagerEvent(fold, event);
            const { answer, steps, workSteps, earlierSteps, startedAt, error } = fold;
            setLiveTurn(prev => {
              if (prev?.turnId !== activeTurn.turnId) return prev;
              const steered = payload && (!id || !prev.steered.some(update => update.id === id))
                ? [...prev.steered, { id, message, messageId,
                    ...(queuedTurnId ? { queuedTurnId } : {}) }] : prev.steered;
              return { ...prev, answer, steps, workSteps, earlierSteps, startedAt, error, steered };
            });
          },
        });
        if (streamController.signal.aborted) return;
        activeTurnRef.current = null;
        setActiveTurn(null);
        setLiveTurn(null);
        refreshQueue();
        manualRefreshRef.current?.();
      } catch {
        if (streamController.signal.aborted) return;
        activeTurnRef.current = null;
        setActiveTurn(null);
        setLiveTurn(null);
        setRefreshError(true);
        refreshQueue();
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
        if (next) continueGoalChangedRef.current?.(selected.sessionId, next.continueGoal);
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
    if (selected) clearTransientControlErrors(selected.sessionId);
    activeTurnRef.current = turn;
    setActiveTurn(turn);
  }

  function queuedMessage(turnId: string): ManagerMessage | undefined {
    return viewMessagesRef.current.find(message => message.role === 'user' && message.turnId === turnId);
  }

  function publishSteered(turnId: string, update: SteeringUpdate) {
    const next = { ...update, turnId };
    setSteeredExtras(prev => mergeSteeringUpdates(prev, [next]));
    setLiveTurn(prev => prev?.turnId === turnId
      ? { ...prev, steered: mergeSteeringUpdates(prev.steered, [next]) }
      : prev);
  }

  function queueActionError(error: unknown): string {
    return error instanceof Error && error.message.trim()
      ? error.message.trim() : t('loopx.original.queueActionFailed');
  }

  async function handleQueueEdit(turn: OriginalQueuedTurn, text: string): Promise<boolean> {
    if (!selected || !activeTurn || queueBusyTurnId) return false;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setQueueBusyTurnId(turn.turnId);
    setQueueError(null);
    try {
      const result = await mutateOriginalQueuedTurn(selected, token, turn.turnId, {
        operationId: randomId(),
        expectedRevision: turn.inputRevision,
        action: 'edit',
        message: text,
      }, signal);
      if (signal.aborted || actionGenRef.current !== gen) return false;
      const patch = (row: OriginalQueuedTurn): OriginalQueuedTurn => row.turnId === turn.turnId
        ? { ...row, preview: text.slice(0, 240), characterCount: text.length,
            inputRevision: result.inputRevision, mutation: null }
        : row;
      setQueueTurns(prev => prev.map(patch));
      setOptimisticQueueTurns(prev => prev.map(patch));
      setView(prev => prev.kind !== 'history' ? prev : {
        ...prev,
        messages: prev.messages.map(message => message.role === 'user' && message.turnId === turn.turnId
          ? { ...message, text } : message),
      });
      refreshQueue();
      return true;
    } catch (error) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setQueueError(queueActionError(error));
        refreshQueue();
      }
      return false;
    } finally {
      if (actionGenRef.current === gen) setQueueBusyTurnId(null);
      if (actionControllerRef.current && actionGenRef.current === gen) actionControllerRef.current = null;
    }
  }

  async function handleQueueCancel(turn: OriginalQueuedTurn) {
    if (!selected || queueBusyTurnId) return;
    const { signal, gen } = nextActionSignal();
    setQueueBusyTurnId(turn.turnId);
    setQueueError(null);
    try {
      await mutateOriginalQueuedTurn(selected, token, turn.turnId, {
        operationId: randomId(),
        expectedRevision: turn.inputRevision,
        action: 'cancel',
      }, signal);
      if (signal.aborted || actionGenRef.current !== gen) return;
      setCancelledQueueIds(prev => new Set(prev).add(turn.turnId));
      setQueueTurns(prev => prev.filter(row => row.turnId !== turn.turnId));
      setOptimisticQueueTurns(prev => prev.filter(row => row.turnId !== turn.turnId));
      refreshQueue();
    } catch (error) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setQueueError(queueActionError(error));
        refreshQueue();
      }
    } finally {
      if (actionGenRef.current === gen) setQueueBusyTurnId(null);
      if (actionControllerRef.current && actionGenRef.current === gen) actionControllerRef.current = null;
    }
  }

  async function handleQueueSteer(turn: OriginalQueuedTurn) {
    if (!selected || !activeTurn || !canSteerQueue || queueBusyTurnId) return;
    if (turn.attachmentCount > 0 && !steeringImages) return;
    const targetTurnId = activeTurn.turnId;
    const operationId = randomId();
    const stored = queuedMessage(turn.turnId);
    const message = stored?.text || turn.preview;
    const { signal, gen } = nextActionSignal();
    setQueueBusyTurnId(turn.turnId);
    setQueueError(null);
    try {
      const receipt = await steerOriginalQueuedTurn(selected, token, turn.turnId, {
        targetTurnId, clientIngressId: operationId,
      }, signal);
      if (signal.aborted || actionGenRef.current !== gen) return;
      setPromotedQueue(prev => ({ ...prev, [turn.turnId]: {
        targetTurnId, clientIngressId: receipt.clientIngressId,
        ...(receipt.messageId ? { messageId: receipt.messageId } : {}),
      } }));
      setQueueTurns(prev => prev.filter(row => row.turnId !== turn.turnId));
      setOptimisticQueueTurns(prev => prev.filter(row => row.turnId !== turn.turnId));
      publishSteered(targetTurnId, {
        id: receipt.clientIngressId,
        clientIngressId: receipt.clientIngressId,
        ...(receipt.messageId ? { messageId: receipt.messageId } : {}),
        message,
        ...(stored?.images?.length ? { images: stored.images } : {}),
        queuedTurnId: turn.turnId,
      });
      refreshQueue();
    } catch (error) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setQueueError(queueActionError(error));
        refreshQueue();
      }
    } finally {
      if (actionGenRef.current === gen) setQueueBusyTurnId(null);
      if (actionControllerRef.current && actionGenRef.current === gen) actionControllerRef.current = null;
    }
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
      const ack = await runManagedTurn(selected, token, signal, randomId());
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
        available: prev?.available ?? updated.available,
        reason: prev?.reason ?? updated.reason,
        continueGoal: updated.continueGoal,
        replyRoute: updated.replyRoute,
        replyRoutes: updated.replyRoutes,
      }));
      continueGoalChangedRef.current?.(sessionId, updated.continueGoal);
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

  const allHistoryMessages = view.kind === 'history' ? view.messages : [];
  const firstUserMessageByTurn = new Map<string, string>();
  for (const message of allHistoryMessages) {
    if (message.role === 'user' && message.turnId && !firstUserMessageByTurn.has(message.turnId)) {
      firstUserMessageByTurn.set(message.turnId, message.id);
    }
  }
  // Core stores each live steer as another user row on the same active Turn,
  // after that Turn's original prompt. Later rows therefore carry the quiet
  // "steered" provenance without changing the history resume contract.
  const isPersistedSteerMessage = (message: ManagerMessage): boolean => {
    if (message.role !== 'user') return false;
    if (message.clientIngressId || message.id.startsWith('steer-')) return true;
    return Boolean(message.turnId && firstUserMessageByTurn.get(message.turnId) !== message.id);
  };
  const promotedDuplicateTurnIds = new Set<string>();
  for (const [queuedTurnId, promotion] of Object.entries(promotedQueue)) {
    const source = allHistoryMessages.find(message => message.role === 'user' && message.turnId === queuedTurnId);
    if (!source?.text.trim()) continue;
    const sourceText = normalizeSteerText(source.text);
    const originalId = firstUserMessageByTurn.get(promotion.targetTurnId);
    if (allHistoryMessages.some(message => message.role === 'user'
      && message.turnId === promotion.targetTurnId && message.id !== originalId
      && normalizeSteerText(message.text) === sourceText)) {
      promotedDuplicateTurnIds.add(queuedTurnId);
    }
  }
  const queuedTurnIds = new Set(queuedTurns.map(row => row.turnId));
  const visibleMessages = allHistoryMessages.filter(message => {
    if (message.role === 'user' && message.turnId) {
      if (queuedTurnIds.has(message.turnId) || cancelledQueueIds.has(message.turnId)) return false;
      const promotion = promotedQueue[message.turnId];
      if (promotion && (activeTurn?.turnId === promotion.targetTurnId
        || promotedDuplicateTurnIds.has(message.turnId))) return false;
    }
    return message.queueInputCancelled !== true;
  });
  const activeSteerTurnId = activeTurn?.turnId ?? liveTurn?.turnId ?? null;
  const liveSteered = mergeSteeringUpdates(liveTurn?.steered ?? [], steeredExtras).filter(update => {
    if (update.turnId && update.turnId !== activeSteerTurnId) return false;
    return !allHistoryMessages.some(message => {
      if (message.role !== 'user') return false;
      if (update.messageId && message.id === update.messageId) return true;
      if (update.clientIngressId && message.clientIngressId === update.clientIngressId) return true;
      if (update.id && message.clientIngressId === update.id) return true;
      if (!activeSteerTurnId || message.turnId !== activeSteerTurnId) return false;
      return normalizeSteerText(message.text) === normalizeSteerText(update.message);
    });
  });
  const steeredBubbles = liveSteered.length ? <div className="original-steered-list" data-steered-list="true">
    {liveSteered.map((item, index) => <div
      key={item.messageId || item.clientIngressId || item.id || index}
      className="row user original-steered-message original-steered-live"
      data-original-steered="true" data-steer-id={item.clientIngressId || item.id || undefined}>
      <span className="original-steered-badge" data-original-steered-badge="true">
        {t('loopx.original.steeredBadge')}
      </span>
      <div className="bubble">
        <ConversationImages images={item.images} />
        <ChatMessagePreview text={item.message}>{item.message}</ChatMessagePreview>
      </div>
    </div>)}
  </div> : null;

  const liveBubble = view.kind === 'history' && liveTurn && !preparationIds.has(liveTurn.turnId) ? (
    <div className="row assistant streaming original-live-turn" data-live-turn={liveTurn.turnId}>
      <div className="original-live-surface">
        <StewardWorkSteps
          key={liveTurn.turnId}
          initiallyOpen
          live
          turnState={activeTurn?.status === 'interrupting' ? 'stopping' : 'streaming'}
          startedAt={liveTurn.startedAt}
          statusSteps={liveTurn.steps}
          steps={liveTurn.workSteps ?? []}
          earlierSteps={liveTurn.earlierSteps}
          expandCompletedRuns
        />
        {liveTurn.answer && <div className="original-live-answer">
          <TurnResultMessage text={liveTurn.answer}><EntityMarkdown className="markdown original-answer" text={liveTurn.answer} /></TurnResultMessage>
        </div>}
        {liveTurn.error && <p role="alert" className="goal-failure">{liveTurn.error}</p>}
      </div>
    </div>
  ) : null;

  const earlier = initial && view.kind === 'history' ? view.historyPage?.prevCursor : null;
  const history = allHistoryMessages;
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
  const interrupt = () => void handleInterrupt();
  // The single quick action beside the composer is a stop while a turn owns the session.
  const stopAction = canManage && activeTurn ? (
    <button type="button" className="ghost original-managed-stop"
      aria-label={t('composer.stop')} title={t('composer.stopTurn')} disabled={controlBusy}
      onClick={interrupt}>
      <span className="original-stop-glyph" aria-hidden="true" />
    </button>
  ) : null;
  const advanceAction = (close: () => void) => control && !activeTurn ? (
    <button
      type="button"
      role="menuitem"
      className="pop-item original-managed-advance"
      data-managed-advance="true"
      disabled={controlBusy || !control.available}
      onClick={() => {
        close();
        void handleAdvanceTurn();
      }}
    >
      <span className="pop-item-icon"><IconPlay size={18} /></span>
      <span className="pop-item-text"><span className="pop-item-label">
        {controlBusy ? t('loopx.original.advancingTurn') : t('loopx.original.advanceTurn')}
      </span></span>
    </button>
  ) : null;
  const continuationSwitch = control && (
    <ContinuationSwitch menu handoff={!!handoff} checked={control.continueGoal} disabled={controlBusy}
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
  const executorHandoff = useManagedExecutorHandoff({
    source: !activeTurn && active && token && currentRoute ? currentRoute : null,
    token: token ?? '',
    blocked: controlBusy || refreshError,
    onPending: setHandoffPending,
    continuation: <>
      <span>{t(control?.continueGoal ? 'loopx.handoff.enabled' : 'loopx.handoff.disabled')}
        {control?.continueGoal && source?.cadence && ' · ' + cadenceLabel(source.cadence, { showNext: showCadenceTime })}</span>
      {notice && <span>{notice.text}</span>}
    </>,
    onRead: row => {
      handedOff.current = row;
      setReceipt(row);
      setView(prev => prev.kind === 'history' ? { ...prev, imagesEnabled: false, steeringImages: false } : prev);
      select(row);
      setObserved(row);
      setControl(null);
    },
  });
  const permissionBadge = selected && view.kind === 'history'
    && observed?.sessionId === selected.sessionId && observed.unrestricted ? (
      <span role="status" className="original-permission-badge" data-managed-permission="true"
        title={observed.unrestricted.confirmed && !refreshError
          ? t('loopx.original.noSandbox') : t('loopx.original.resumeNoSandbox')}>
        {observed.unrestricted.confirmed && !refreshError
          ? t('loopx.original.noSandbox') : t('loopx.original.resumeNoSandbox')}
      </span>
    ) : null;
  const techDetails = selected ? (
    <div className="original-selection">
      <details className="original-tech-fold" open={techOpen || undefined} data-menu-disclosure={techOpen ? 'open' : undefined}
        onToggle={event => setTechOpen(event.currentTarget.open)}
        onKeyDown={event => {
          if (event.key !== 'Escape' || !techOpen) return;
          event.preventDefault();
          event.stopPropagation();
          event.currentTarget.open = false;
          setTechOpen(false);
        }}>
        <summary className="pop-item" role="menuitem">
          <span className="pop-item-icon"><IconInfo size={18} /></span>
          <span className="pop-item-text"><span className="pop-item-label">{t('loopx.original.techDetails')}</span></span>
          <IconChevron size={14} open={techOpen} />
        </summary>
        <div className="original-tech-body">
          <div className="original-tech-grid">
            <div><span className="original-tech-label">{t('loopx.original.agent')}</span>
              <span className="original-tech-value">{selected.agentId}</span></div>
            <div><span className="original-tech-label">{t('loopx.original.executor')}</span>
              <span className="original-tech-value">{observed?.executorId ?? selected.executorId ?? t('common.unknown')}</span></div>
            <div><span className="original-tech-label">{t('loopx.original.created')}</span>
              <span className="original-tech-value">{selected.createdAt && Number.isFinite(Date.parse(selected.createdAt))
                ? <time dateTime={selected.createdAt} title={formatDateTime(selected.createdAt)}>{clockLabel(selected.createdAt)}</time>
                : t('common.unknown')}</span></div>
            <div><span className="original-tech-label">{t('loopx.original.lastMessage')}</span>
              <span className="original-tech-value">{lastMessageAt && Number.isFinite(Date.parse(lastMessageAt))
                ? <time dateTime={lastMessageAt} title={formatDateTime(lastMessageAt)}>{clockLabel(lastMessageAt)}</time>
                : t('common.unknown')}</span></div>
            <div><span className="original-tech-label">{t('statusPanel.sessionId')}</span>
              <code className="original-tech-value original-tech-code" title={selected.sessionId}>{selected.sessionId}</code></div>
            <div><span className="original-tech-label">{t('loopx.goal.model')}</span>
              <span className="original-tech-value">{observed?.modelId ?? selected.modelId ?? t('common.unknown')}</span></div>
            <div><span className="original-tech-label">{t('loopx.goal.effort')}</span>
              <span className="original-tech-value">{observed?.effort ?? selected.effort ?? t('common.unknown')}</span></div>
            <div><span className="original-tech-label">{t('statusPanel.permission')}</span>
              <span className="original-tech-value">{observed?.executorId === 'codex' && observed.requiredMode
              ? permissionLabel(observed.requiredMode) : observed?.unrestricted
                ? observed.unrestricted.confirmed && !refreshError ? t('loopx.original.noSandbox') : t('loopx.original.resumeNoSandbox')
                : t('common.unknown')}</span></div>
            {canManage && <div><span className="original-tech-label">{t('loopx.original.subscription')}</span>
              <span className="original-tech-value">{observed?.subscriptionSlot ?? selected.subscriptionSlot ?? t('common.unknown')}</span>
            </div>}
          </div>
          {techOpen && !linked && view.kind === 'history' && selected &&
            <OarSessionStatus key={selected.sessionId} source="core" target={selected} token={token} />}
          {techOpen && view.kind === 'history' && selected && canManage &&
            <OriginalConversationTask target={selected} token={token} />}
        </div>
      </details>
    </div>
  ) : null;
  // All occasional management capability lives in the composer's + menu. The group keeps the
  // existing test/accessibility name and also serves read-only readers through a standalone +.
  const managedTools = view.kind === 'history' && selected && (canManage || (linked && initial)) ? (close: () => void) => (
    <div className="original-managed-tools" {...(canManage ? { 'data-managed-controls': 'true' } : {})}
      role="group" aria-label={t('loopx.handoff.managed')}>
      {canManage && <div className="original-control-run">
        {continuationSwitch}
        {activeTurn ? (
          <button type="button" role="menuitem" className="pop-item original-menu-stop"
            disabled={controlBusy} onClick={() => { close(); interrupt(); }}>
            <span className="pop-item-icon"><IconStop size={18} /></span>
            <span className="pop-item-text"><span className="pop-item-label">{t('loopx.original.stopRunning')}</span></span>
          </button>
        ) : advanceAction(close)}
        {executorHandoff.eligible && !executorHandoff.permissionChanged && !executorHandoff.failed && executorHandoff.destinations.length > 0 && (
          <button type="button" role="menuitem" className="pop-item" data-managed-handoff="true"
            title={executorHandoff.buttonLabel}
            disabled={controlBusy || refreshError || !executorHandoff.available}
            onClick={() => { close(); executorHandoff.openReview(); }}>
            <span className="pop-item-icon"><IconHandover size={18} /></span>
            <span className="pop-item-text"><span className="pop-item-label">{t('loopx.switch.choose')}</span></span>
          </button>
        )}
        {executorHandoff.failed && <button type="button" role="menuitem" className="pop-item"
          disabled={controlBusy || refreshError} onClick={executorHandoff.retry}>
          <span className="pop-item-icon"><IconHandover size={18} /></span>
          <span className="pop-item-text"><span className="pop-item-label">{t('loopx.switch.retry')}</span></span>
        </button>}
        {executorHandoff.permissionChanged && <span className="original-menu-meta" role="alert">
          {t('loopx.switch.permissionChanged')}
        </span>}
        {activeTurn && currentRoute && <span className="original-tool-hint original-menu-meta">{t('loopx.original.handoffWhileRunning')}</span>}
        {executorHandoff.unavailableReason && <span className="original-control-reason original-menu-meta">
          {executorHandoff.unavailableReason}
        </span>}
        {!statusNote && control && control.replyRoutes.length > 0 ? <span className="original-route-tags original-menu-meta" data-managed-routes="true">
          {control.replyRoutes.map(route => (
            <span key={route} className="original-route-tag">{route}</span>
          ))}
        </span> : !statusNote && !activeTurn && control && !control.available && control.reason
          ? <span className="original-control-reason original-menu-meta">{control.reason}</span> : null}
      </div>}
      {statusNote}
      {sourceTools && <>
        {(canManage || statusNote) && <div className="pop-divider" />}
        <div className="original-tool-source original-menu-meta">{sourceTools}</div>
      </>}
      {(canManage || statusNote || sourceTools) && <div className="pop-divider" />}
      {techDetails}
    </div>
  ) : null;
  const standaloneTools = managedTools && !(view.kind === 'history' && canReply) ? (
    <div className="original-tools-standalone">
      <Popover
        label={t('loopx.original.composerTools')}
        triggerClassName="ghost original-tools-summary"
        triggerTitle={t('loopx.original.composerTools')}
        triggerLabel={t('loopx.original.composerTools')}
        triggerTestId="original-standalone-plus-btn"
        panelClassName="composer-add-menu original-add-menu"
        placement="below"
        align="end"
        trigger={<>{t('loopx.original.composerTools')}<IconChevron size={14} /></>}
      >
        {close => <div className="composer-menu-list">{managedTools(close)}</div>}
      </Popover>
    </div>
  ) : null;
  const reply = <>
    {access?.readOnly && initial && view.kind === 'history' && <div className="original-reply-access">
      <span>{t('loopx.handoff.linkReadOnly')}</span>
      {access.onOpenAccess && <button type="button" className="ghost" onClick={access.onOpenAccess}>{t('loopx.handoff.replyAccess')}</button>}
    </div>}
    {view.kind === 'history' && selected && (queuedTurns.length > 0 || queueError) &&
      <OriginalQueueTray
        turns={queuedTurns}
        activeTurnId={activeTurn?.turnId ?? null}
        steeringSupported={steeringSupported}
        canSteer={canSteerQueue}
        steeringImages={steeringImages}
        busyTurnId={queueBusyTurnId}
        error={queueError}
        readOnly={!canReply}
        messageForTurn={queuedMessage}
        onSteer={turn => { void handleQueueSteer(turn); }}
        onEdit={handleQueueEdit}
        onCancel={turn => { void handleQueueCancel(turn); }}
      />}
    {view.kind === 'history' && selected && canReply &&
      <OriginalConversationComposer
        key={JSON.stringify([selected.sessionId, access?.operatorLinkId])}
        operatorLinkId={access?.operatorLinkId}
        token={token}
        target={currentRoute ?? selected}
        activeTurn={activeTurn}
        toolsMenu={managedTools}
        stopSlot={stopAction}
        imagesEnabled={view.imagesEnabled}
        steeringImages={view.steeringImages}
        steeringSupported={steeringSupported}
        permissionControl={canManage && active && token && currentRoute?.requiredMode &&
          <ManagedPermissionButton key={currentRoute.sessionId} token={token} source={currentRoute}
            onPending={setHandoffPending} running={!!activeTurn} blocked={controlBusy || refreshError}
            onRead={row => { setObserved(row); select(row); setControl(null); }} />}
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
          setOptimisticQueueTurns(prev => [
            ...prev.filter(row => row.turnId !== turnId),
            {
              turnId,
              createdAt: input.createdAt,
              origin: 'web',
              preview: input.text.slice(0, 240),
              characterCount: input.text.length,
              attachmentCount: input.images?.length ?? 0,
              steering: null,
              inputRevision: 0,
              inputMutationAllowed: true,
              mutation: null,
            },
          ]);
          refreshQueue();
        }}
        onSteered={(turnId, update) => publishSteered(turnId, update)}
      />
    }
  </>;
  const headerAutoContinue = active && view.kind === 'history' && selected && canManage && control ? (
    <HeaderAutoContinue checked={control.continueGoal} running={Boolean(activeTurn)} busy={controlBusy}
      onToggle={() => void handleToggleContinue()} />
  ) : null;
  return <div className="goal-files-reader">
    {headerSlot && headerAutoContinue ? createPortal(headerAutoContinue, headerSlot) : headerAutoContinue}
    {executorHandoff.reviewDialog && (typeof document !== 'undefined' && document.body
      ? createPortal(executorHandoff.reviewDialog, document.body)
      : executorHandoff.reviewDialog)}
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
    {receipt && receipt === selected && canManage && !handoffPending && !refreshError &&
      currentRoute?.executorId === receipt.executorId && currentRoute?.modelId === receipt.modelId &&
      <div className="handoff-result" role="status"><IconCheckCircle size={16} />
        {t('loopx.switch.done')} {[receipt.executorId, receipt.modelId, receipt.effort].filter(Boolean).join(' · ')}
      </div>}
    {/* Back navigation stays above the transcript; permission metadata scrolls with it. */}
    {selected && !initial && (
      <div className="original-session-nav">
        <button type="button" className="text-btn original-back-btn" onClick={() => choose(null)}>
          {t('references.tab.threads')}
        </button>
      </div>
    )}
    {standaloneTools}
    {permissionBadge && <div className="original-permission-line">
      <div className="original-managed-title">{permissionBadge}</div>
    </div>}
    {view.kind === 'history' && selected && canManage && activeStartContinueError && (
      <p role="alert" className="goal-failure" data-managed-start-continue-error="true">{activeStartContinueError}</p>
    )}
    {view.kind === 'history' && selected && canManage && activeControlError && activeControlError !== activeStartContinueError && (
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
    {directReader && !initial && <>{liveBubble}{steeredBubbles}</>}
    {view.kind === 'history' && (visibleMessages.length ? <ol className="original-messages">{(directReader && !initial ? newestTurnsFirst(visibleMessages) : visibleMessages).map(message => {
      const steered = message.role === 'user' && message.origin !== 'native_loopx'
        && (isPersistedSteerMessage(message) || Boolean(message.turnId && promotedQueue[message.turnId]));
      return <li key={message.id} data-message-key={message.id}
        data-original-system-turn={message.role === 'user' && message.origin === 'native_loopx' ? 'native_loopx' : undefined}
        data-original-steered-message={steered ? 'true' : undefined}
        className={`${message.role === 'user' ? 'row user' : 'row assistant'}${message.role === 'user' && message.origin === 'native_loopx' ? ' original-loopx-system-turn' : ''}${steered ? ' original-steered-message' : ''}`}>
        {active && message.turnId && !preparationIds.has(message.turnId) && processFor(message)}
        {steered && <span className="original-steered-badge" data-original-steered-badge="true">
          {t('loopx.original.steeredBadge')}
        </span>}
        {message.role === 'user' ? (message.origin === 'native_loopx' ? (
          <div className="original-loopx-system">
            <span className="term-chip original-loopx-system-badge">
              <span aria-hidden="true">∞</span>LoopX
            </span>
            <span className="original-loopx-system-text">
              {handoff && message.turnId && preparationIds.has(message.turnId)
                ? linked ? t('loopx.attached.details') : <details className="handoff-details"><summary>{t('loopx.attached.details')}{!initial && <> · {handoff.model} · {handoff.effort}</>}</summary>
                    <pre>{message.text}</pre></details>
                : <ChatMessagePreview text={message.text}>{message.text}</ChatMessagePreview>}
            </span>
          </div>
        ) : <div className="bubble">
          <ConversationImages images={message.images} />
          {handoff && message.turnId && preparationIds.has(message.turnId)
            ? linked ? t('loopx.attached.details') : <details className="handoff-details"><summary>{t('loopx.attached.details')}{!initial && <> · {handoff.model} · {handoff.effort}</>}</summary>
                <pre>{message.text}</pre></details>
            : <ChatMessagePreview text={message.text}>{message.text}</ChatMessagePreview>}
        </div>) : message.role === 'error'
          ? turnError(message, isPriorError(message),
            canRetryLatestError && message === latestError && !isPriorError(message)
              ? () => void handleAdvanceTurn() : undefined)
          : handoff?.phase === 'completed' && message.turnId && preparationIds.has(message.turnId)
            ? <EntityMarkdown className="markdown original-answer" text={message.text.replace(/\nHANDOFF_READ [0-9a-f]{64}\s*$/, '')} />
          : <TurnResultMessage text={message.text}><EntityMarkdown className="markdown original-answer" text={message.text} /></TurnResultMessage>}
        {message.createdAt && Number.isFinite(Date.parse(message.createdAt)) &&
          <time className="message-time" dateTime={message.createdAt} title={formatDateTime(message.createdAt)}>{clockLabel(message.createdAt)}</time>}
      </li>;
    })}</ol>
      : !liveBubble && !steeredBubbles && !queuedTurns.length && <p className="goal-empty">{t('loopx.original.noMessages')}</p>)}
    {(!directReader || initial) && <>{liveBubble}{steeredBubbles}</>}
    {access?.replySlot ? createPortal(reply, access.replySlot) : reply}
  </div>;
}

// If Core lost the first reply, expose its session chooser without automatically resubmitting.
export function LaunchedConversation({ binding, token, active, onOpened, headerSlot, onContinueGoalChanged, ...access }: ReceiverAccess & ManagedHeaderAccess & {
  onOpened?: () => void;
  binding: GoalBinding; token: string; active: boolean;
}) {
  const { goalId, goalInstanceId: instance, managedAgentId: agentId, managedLaunch } = binding;
  const sessionId = managedLaunch?.sessionId;
  if (!agentId || isLinked(access) && !sessionId?.trim()) return null;
  return <section className="thread attached-history" aria-label={t('loopx.handoff.managed')}>
    <AgentConversations onOpened={onOpened} key={JSON.stringify([goalId, instance, agentId, sessionId])} binding={binding} access={access} directReader active={active} goalId={goalId} agentId={agentId} token={token}
      headerSlot={headerSlot} onContinueGoalChanged={onContinueGoalChanged}
      initial={sessionId ? { goalId, agentId, instance, sessionId, updatedAt: null } : undefined} />
  </section>;
}

/** A completed handoff opens the exact Core session in its existing thread slot. */
export function ManagedConversation({ handoff, threadId, token, active, onOpened, onSource, headerSlot, onContinueGoalChanged, ...access }: ReceiverAccess & ManagedHeaderAccess & {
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
      headerSlot={headerSlot} onContinueGoalChanged={onContinueGoalChanged}
      goalId={goalId} agentId={agentId} token={token} />
  </section>;
}

export function OriginalConversations({ original, handoffs, goalId, agents, token, binding, directReader, active = true, hostTurns, goalStopped = false, onAgentsChanged, headerSlot, onContinueGoalChanged }: { original?: OriginalConversation; handoffs?: AgentHandoff[]; directReader?: boolean; active?: boolean; binding?: GoalBinding | null; goalId: string; agents?: string[]; token?: string; hostTurns?: HostTurnObservation | null; goalStopped?: boolean; onAgentsChanged?: () => void } & ManagedHeaderAccess) {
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
  return <>
    <div className="original-agent-header">
      {unavailable}
      {directReader && !missingOriginal && (mergedAgents.length === 1 || !agent) && <p className="managed-goal-agent">{agent ?? t('loopx.original.choose')}</p>}
      {(mergedAgents.length > 1 || missingOriginal) && <div className="original-agent-choices" role="group" aria-label={t('loopx.original.choose')}>{mergedAgents.map(id =>
        <button type="button" key={id} className="ghost" aria-pressed={id === agent} onClick={() => { setInitialLaunch(null); choose(id); }}>{id === agent && <IconCheck size={14} />}{id}</button>)}</div>}
      {canRegister && !registerOpen && (
        <button
          type="button"
          className="ghost original-register-trigger"
          data-register-agent-open="true"
          onClick={() => { setRegisterError(null); setRegisterOpen(true); }}
        >
          + {t('loopx.original.registerAgent')}
        </button>
      )}
    </div>
    {registerPanel}
    {agent && !registering && <AgentConversations
      initial={original?.goalId === goalId && original.agentId === agent ? original : undefined}
      restoreKey={!selection && !original ? restore?.key : undefined}
      key={JSON.stringify([host, goalId, binding?.goalInstanceId, agent, token, original?.sessionId])}
      handoffs={handoffs} directReader={directReader} goalStopped={goalStopped} active={active} binding={binding}
      headerSlot={headerSlot} onContinueGoalChanged={onContinueGoalChanged}
      goalId={goalId} agentId={agent} token={token} externalThreads={externalThreads} initialLaunch={initialLaunch} />}
  </>;
}
