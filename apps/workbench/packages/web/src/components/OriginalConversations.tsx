import { randomUuid } from '../random-id';
import { ConversationSkeleton } from './ConversationSkeleton';
import { GoalTodoDock, type GoalTodoDockMergeSlot } from './GoalTodoDock';
import { ObserveManagedActivity } from '../loopx/use-managed-sidebar';
import { originalLocation, VisibleOriginal } from '../update-conversation';
import { Fragment, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Api } from '../api';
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
  canSendManagedInstruction,
  sendManagedInstruction,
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
  matchesTurnSteerMarker,
  reconcileManagerSnapshot,
  type ManagerHistoryReconcileResult,
  parseManagerActiveTurn,
  interruptManagerTurn,
  streamManagerEvents,
  isOarResumeCwdErrorCode,
  type ManagerActiveTurn,
  type ManagerMessage,
  type ManagerTurn,
  type ChatImage,
  type ManagerTurnSteerMarker,
} from '../loopx/manager';
import { getLoopxHostId } from '../loopx/host-url';
import { formatWakeLabel } from '../loopx/next-wake';
import type { HostTurnObservation, HostTurnThread } from '../loopx/status';

import { ConversationImages, OriginalConversationComposer, type SteeringUpdate } from './OriginalConversationComposer';
import { useOriginalQueue } from './OriginalQueueTray';
import type { DraftNote } from './Composer';
import { Popover } from './Popover';
import { permissionLabel } from './HandoffPicker';
import { ManagedPermissionShield, useManagedExecutorHandoff } from './ManagedExecutorHandoff';
import { IconAlertTriangle, IconClock, IconChevron, IconCheck, IconCheckCircle, IconClipboard, IconCopy, IconHandover, IconInfo, IconPlay, IconQuote, IconRead, IconRefresh, IconSparkle, IconStop } from './icons';
import { copyText, quoteMarkdown } from '../clipboard';
import { MessageMore, PointMessageMenu, SelectMessage, useMessageGestures, type MessageAction } from './MessageActions';
import { SentNotes } from './NoteMarks';
import { Lightbox } from './Lightbox';
import { OarSessionStatus } from './OarSessionStatus';
import { OriginalConversationTask } from './OriginalConversationTask';
import { previewAgentHandoff, type AgentHandoff, type GoalBinding, type HandoffCadence } from '../loopx/launch';
import { cadenceLabel } from './AgentHandoffDialog';
import { clockLabel, splitNotes, splitUserQuote } from '../timeline';
import { ChatMessagePreview, TurnResultMessage } from './ChatMessagePreview';
import { EntityMarkdown } from './EntityMarkdown';
import { ManagedSubagentsNotice, StewardWorkSteps, type ManagedSubagentStepContext } from './StewardWorkSteps';
import { storedTurnWork } from './StoredTurnWork';
import { TurnGitChangesCard, type OpenGitRequest } from './TurnGitChangesCard';
import type { DispatchedAgentEntry } from '../loopx/goal-dispatch-activity';
import { isAsyncSubagentManagedSession, isSubagentSpawnStep } from '../loopx/managed-subagents';
import { useManagedSubagentRead } from '../loopx/use-goal-subagents';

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
  | { kind: 'loading'; slow?: boolean }
  | { kind: 'error'; status?: number; timedOut?: boolean }
  | { kind: 'list'; rows: OriginalConversation[]; instance: string | null }
  | ({ kind: 'history'; imagesEnabled: boolean; steering?: { images: boolean } } & ManagerHistoryReconcileResult);

type LiveTurnView = Pick<ManagerTurn, 'turnId' | 'startedAt' | 'segmentStartedAt' | 'priorSegments' | 'answer' | 'steps' | 'workSteps' | 'earlierSteps' | 'error'>;

function matchesSteerUpdate(item: SteeringUpdate, steer: ManagerTurnSteerMarker): boolean {
  return Boolean(
    (steer.messageId && item.messageId === steer.messageId)
    || (steer.clientIngressId && (item.clientIngressId === steer.clientIngressId || item.id === steer.clientIngressId))
    || (steer.queuedTurnId && item.queuedTurnId === steer.queuedTurnId),
  );
}

export function ContinuationSwitch({ checked, disabled, onChange, launching, handoff, compact, menu = false, hint }: {
  checked: boolean; disabled: boolean; onChange: () => void; launching?: boolean; handoff?: boolean;
  compact?: boolean; menu?: boolean; hint?: string;
}) {
  const label = t(handoff ? 'loopx.handoff.managedContinue' : 'loopx.original.autoContinue');
  if (!launching && !menu) return <button type="button" role="switch" className="auto-toggle" data-managed-continue="true"
    aria-label={label} aria-checked={checked} aria-description={hint} title={hint} disabled={disabled} onClick={onChange}>
    <span aria-hidden="true">∞</span>
    {t(checked ? 'loopx.original.autoContinueOn' : 'loopx.original.autoContinueOff')}
  </button>;
  const control = <button type="button" role="switch" className="personal-switch" aria-label={label} aria-checked={checked}
    aria-description={hint} title={hint}
    data-managed-continue={launching ? undefined : 'true'} data-managed-start-continue={launching ? 'true' : undefined}
    disabled={disabled} onClick={onChange}><span /></button>;
  if (menu) return <div className="pop-item original-continue-row">
    <span className="pop-item-icon"><IconRefresh size={18} /></span>
    <span className="pop-item-text"><span className="pop-item-label">{t('loopx.original.autoContinue')}</span></span>
    {control}
  </div>;
  return <label className="original-continue-toggle">
    {!compact && label}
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

export type LatestErrorRetryAction =
  | { kind: 'advance' }
  | { kind: 'instruct'; text: string }
  | { kind: 'blocked'; reason: 'attachments' | 'empty' | 'steered' };

/** Match the failed turn to all preceding user inputs so Retry never drops attachments, prompts, or steers. */
export function resolveLatestErrorRetryAction(
  history: readonly ManagerMessage[],
  errorMessage: ManagerMessage,
): LatestErrorRetryAction {
  const errorIndex = history.findIndex(item => item === errorMessage || (Boolean(errorMessage.id) && item.id === errorMessage.id));
  const searchEnd = errorIndex >= 0 ? errorIndex : history.length;
  const errorTurnId = typeof errorMessage.turnId === 'string' ? errorMessage.turnId.trim() : '';

  const userMessages: ManagerMessage[] = [];
  if (errorTurnId) {
    for (let i = 0; i < searchEnd; i += 1) {
      const item = history[i];
      if (item && item.role === 'user' && !item.queueInputCancelled && item.turnId?.trim() === errorTurnId) {
        userMessages.push(item);
      }
    }
  }

  if (userMessages.length === 0) {
    return { kind: 'advance' };
  }
  const firstUserMsg = userMessages[0]!;
  if (firstUserMsg.origin === 'native_loopx') {
    return { kind: 'advance' };
  }
  if (userMessages.some(item => Boolean(item.images?.length || item.uploads?.length || item.hasAttachments))) {
    return { kind: 'blocked', reason: 'attachments' };
  }
  if (userMessages.length > 1 || firstUserMsg.id.startsWith('steer-') || Boolean(firstUserMsg.clientIngressId)) {
    return { kind: 'blocked', reason: 'steered' };
  }
  if (!firstUserMsg.text.trim()) {
    return { kind: 'blocked', reason: 'empty' };
  }
  return { kind: 'instruct', text: firstUserMsg.text };
}

function localizedErrorMessage(message: ManagerMessage): string {
  const code = isOarResumeCwdErrorCode(message.errorCode) ? message.errorCode : null;
  if (code === 'oar_resume_cwd_mismatch') return t('loopx.original.resumeCwdMismatch');
  if (code === 'oar_resume_cwd_unlisted') return t('loopx.original.resumeCwdUnlisted');
  if (code === 'oar_resume_cwd_unverified') return t('loopx.original.resumeCwdUnverified');
  return message.text;
}

type TurnErrorControls = {
  onRetry?: () => void;
  hint?: string;
  handoff?: { label: string; onClick: () => void; disabled?: boolean; reload?: boolean };
};

function turnError(message: ManagerMessage, prior: boolean, controls?: TurnErrorControls) {
  const body = localizedErrorMessage(message);
  if (prior) {
    return <details className="original-prior-error">
      <summary>{t('loopx.handoff.priorError')}</summary>
      <p className="goal-failure">{body}</p>
    </details>;
  }
  const hasActions = Boolean(controls?.handoff || controls?.onRetry);
  return <div className="original-fail-card" data-error-code={message.errorCode || undefined}>
    <div className="original-fail-head">
      <strong>{t('status.error')}</strong>
      {hasActions && <span className="original-fail-actions">
        {controls?.handoff && <button
          type="button"
          className={controls.handoff.reload ? 'ghost original-fail-handoff' : 'primary original-fail-handoff'}
          data-resume-handoff="true"
          disabled={controls.handoff.disabled}
          onClick={controls.handoff.onClick}>
          <IconHandover size={14} />{controls.handoff.label}
        </button>}
        {controls?.onRetry && <button type="button" className="ghost" onClick={controls.onRetry}>{t('common.retry')}</button>}
      </span>}
    </div>
    <p className="goal-failure">{body}</p>
    {controls?.hint && <p className="original-fail-hint" role="note">{controls.hint}</p>}
  </div>;
}

const CHECK_TTL_MS = 180_000;

export function continuationNotice(
  check: ManagedTurnControlState['continuation'], now = Date.now(), messages?: readonly ManagerMessage[],
) {
  if (!check) return null;
  const note = (text: string, retry = false) => ({ text, retry });
  if (check.state === 'scheduled' && check.nextAt && check.nextAt > now) {
    return note(t('loopx.handoff.nextWakePrefix') + ' ' + formatWakeLabel(check.nextAt, now));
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
    const ack = await runManagedTurn(session, token, signal, randomUuid(), { initialStamp: stamp });
    // A recovered receipt may already be terminal. Let history render it without opening a live stream.
    result.turn = parseManagerActiveTurn(sessionId, { active_turn: { turn_id: ack.turnId, status: ack.status } });
  } catch {
    signal.throwIfAborted();
    result.controlError = { sessionId, message: t('loopx.original.launchChanged'), preserveDuringTurn: true };
  }
  return result;
}

// Selection notes (注释) routed from the conversation scroller into the receiver composer.
type NoteAccess = {
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  onNotesChange?: (notes: DraftNote[]) => void;
};

// A scoped link can reply only inside its registered receiver. It never enables
// account details, directory recovery, task launches or continuation controls.
type ReceiverAccess = NoteAccess & {
  readOnly?: boolean;
  operatorLinkId?: string;
  onOpenAccess?: () => void;
  replySlot?: HTMLDivElement | null;
  recent?: { replies: RecentReplies; thread: string };
  todoDockMerge?: GoalTodoDockMergeSlot;
};

// A reading aid only. No credentials, controls, media, live events or optimistic inputs.
type Reply = { question?: string; answer: string };
export class RecentReplies {
  private entries = new Map<string, { rows: Reply[]; expires: number; timer: ReturnType<typeof setTimeout> }>();

  get(key: string) {
    const entry = this.entries.get(key);
    return entry && entry.expires > Date.now() ? entry : undefined;
  }

  forget(key: string) {
    clearTimeout(this.entries.get(key)?.timer);
    this.entries.delete(key);
  }

  clear() {
    for (const key of this.entries.keys()) this.forget(key);
  }

  remember(key: string, messages: readonly ManagerMessage[], preparation: Set<string>) {
    this.forget(key);
    const rows: Reply[] = [];
    let remaining = 32_768;
    for (let i = messages.length - 1; i >= 0 && rows.length < 6; --i) {
      const m = messages[i];
      if (m.role !== 'agent' || m.waitReason || !m.text.trim() || (m.turnId && preparation.has(m.turnId))) continue;
      if (m.text.length > remaining && rows.length) break;
      const answer = m.text.length <= remaining ? m.text : '…' + m.text.slice(1 - remaining);
      remaining -= answer.length;
      const input = messages[i - 1];
      const question = input?.role === 'user' && input.turnId && input.turnId === m.turnId
        && input.origin !== 'native_loopx' && !input.queueInputCancelled && !input.clientIngressId
        && input.text.length <= remaining ? splitUserQuote(splitNotes(input.text).body).body : undefined;
      remaining -= question?.length ?? 0;
      rows.unshift({ answer, question });
    }
    if (!rows.length) return;
    if (this.entries.size >= 12) this.forget(this.entries.keys().next().value!);
    const ttl = 300_000;
    this.entries.set(key, { rows, expires: Date.now() + ttl, timer: setTimeout(() => this.forget(key), ttl) });
  }
}

type ManagedHeaderAccess = {
  headerSlot?: HTMLElement | null;
  api?: Api;
  onOpenGit?: (opts?: OpenGitRequest) => void;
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

function OriginalCopyButton({ text, label }: { text: string; label: string }) {
  const [copyState, setCopyState] = useState<'idle' | 'done' | 'failed'>('idle');
  useEffect(() => {
    if (copyState === 'idle') return;
    const timer = setTimeout(() => setCopyState('idle'), 1600);
    return () => clearTimeout(timer);
  }, [copyState]);
  return (
    <button
      type="button"
      className="quiet-btn"
      aria-label={label}
      title={copyState === 'failed' ? t('view.copyFailed') : copyState === 'done' ? t('common.copied') : label}
      onClick={async () => setCopyState((await copyText(text)) ? 'done' : 'failed')}
    >
      {copyState === 'done' ? <IconCheck size={15} /> : <IconCopy size={15} />}
    </button>
  );
}

function OriginalMessageActions({
  text,
  createdAt,
  onQuote,
  onAskGoalSteward,
  moreActions,
}: {
  text: string;
  createdAt?: string | null;
  onQuote?: (text: string) => void;
  onAskGoalSteward?: (text: string) => void;
  moreActions: MessageAction[];
}) {
  const validTime = createdAt && Number.isFinite(Date.parse(createdAt)) ? createdAt : null;
  return (
    <div className="row message-actions original-message-actions">
      <OriginalCopyButton text={text} label={t('view.copyAnswer')} />
      {onQuote && (
        <button
          type="button"
          className="quiet-btn"
          aria-label={t('references.quote')}
          title={t('references.quote')}
          onClick={() => onQuote(text)}
        >
          <IconQuote size={15} />
        </button>
      )}
      {onAskGoalSteward && (
        <button
          type="button"
          className="quiet-btn"
          aria-label={t('loopx.goalSteward.withMessage')}
          title={t('loopx.goalSteward.withMessage')}
          onClick={() => onAskGoalSteward(text)}
        >
          <IconSparkle size={15} />
        </button>
      )}
      <MessageMore actions={moreActions} />
      {validTime && (
        <time className="message-time" dateTime={validTime} title={formatDateTime(validTime)}>{clockLabel(validTime)}</time>
      )}
    </div>
  );
}

function AgentConversations({
  handoffs, initial, restoreKey, onOpened, source, goalId, agentId, token, binding, directReader, access, goalStopped = false, active = true, externalThreads = [], initialLaunch = null, headerSlot, api, onOpenGit, onOpenSubagent, roots, onOpenFile, onAskGoalSteward, goalTodoCount, onOpenGoalTasks, onGoalChanged,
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
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  api?: Api;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
  onAskGoalSteward?: (text: string) => void;
  goalTodoCount?: number;
  onOpenGoalTasks?: () => void;
  onGoalChanged?: () => void;
} & ManagedHeaderAccess) {
  const effectiveRoots = useMemo(
    () => (roots?.length ? roots : binding?.workspace?.trim() ? [binding.workspace.trim()] : undefined),
    [roots, binding?.workspace],
  );
  const matchedLaunch = initialLaunch && initialLaunch.agentId === agentId ? initialLaunch : null;
  const [selected, select] = useState<OriginalConversation | null>(() => initial ?? matchedLaunch?.session ?? null);
  const selectedRef = useRef<OriginalConversation | null>(selected);
  selectedRef.current = selected;
  const handedOff = useRef<OriginalConversation | null>(null);
  const [handoffPending, setHandoffPending] = useState(false);
  const [composerLocked, setSendLocked] = useState(false);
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
  // Undefined until inspected. A failed or mismatched read is null (unknown, never “off”).
  const [control, setControl] = useState<ManagedTurnControlState | null>();
  const [inspection, retryInspection] = useState(0);
  const [controlBusyOp, setControlBusyOp] = useState<{ sessionId: string; gen: number } | null>(null);
  const [controlError, setControlError] = useState<SessionScopedError | null>(() => matchedLaunch?.controlError ?? null);
  const [startContinueError, setStartContinueError] = useState<SessionScopedError | null>(() => matchedLaunch?.startContinueError ?? null);
  const [autoContinueOnStart, setAutoContinueOnStart] = useState(matchedLaunch?.retry?.continueGoal ?? true);
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(() => matchedLaunch?.launchError ?? null);
  const [localNote, setLocalNote] = useState<(DraftNote & { nonce: number }) | null>(null);
  const localNoteSeqRef = useRef(0);
  const [selectionSheetText, setSelectionSheetText] = useState<string | null>(null);
  const [contextMenu, setContextMenu] = useState<{ text: string; x: number; y: number; nonce: number } | null>(null);
  const [noteGallery, setNoteGallery] = useState<{ images: ChatImage[]; index: number } | null>(null);
  useEffect(() => {
    setLocalNote(null);
    setSelectionSheetText(null);
    setContextMenu(null);
    setNoteGallery(null);
  }, [selected?.sessionId]);

  const preservedRoutesRef = useRef<string[]>([]);
  const preservedRoutesSessionRef = useRef<string | null>(null);
  const pendingTurnRef = useRef<{ sessionId: string; turn: ManagerActiveTurn } | null>(
    matchedLaunch?.session && matchedLaunch.turn
      ? { sessionId: matchedLaunch.session.sessionId, turn: matchedLaunch.turn }
      : null,
  );
  const actionControllerRef = useRef<AbortController | null>(null);
  const actionGenRef = useRef(0);
  const controlBusy = handoffPending || Boolean(selected && controlBusyOp && controlBusyOp.sessionId === selected.sessionId);
  // Older hosts only acknowledge configuration writes. Do not replace their receipt with a stale read.
  const suspendObservation = handoffPending || (controlBusy && !!(initial || control?.canPrepare || control?.continuation));
  // Core admits a new enrollment only when idle. Pausing does not interrupt a live turn.
  const enableAfterTurn = !!activeTurn && !control?.continueGoal;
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
  const activeTurnId = activeTurn?.turnId;
  const subagentSessionId = selected?.sessionId ?? null;
  const hostKey = getLoopxHostId();
  const subagentApi = useMemo(
    () => api ?? (token ? new Api(token, '', hostKey || null) : null),
    [api, token, hostKey],
  );
  const isAsyncManaged = isAsyncSubagentManagedSession(observed) || isAsyncSubagentManagedSession(selected);
  const hasLiveSubagentStep = Boolean(
    liveTurn?.workSteps?.some(isSubagentSpawnStep)
    || liveTurn?.priorSegments?.some(segment => segment.workSteps.some(isSubagentSpawnStep)),
  );
  const [storedSubagentSession, setStoredSubagentSession] = useState<string | null>(null);
  const storedSubagentDetected = Boolean(subagentSessionId && storedSubagentSession === subagentSessionId);
  const onSubagentStepDetected = useCallback(() => {
    if (subagentSessionId) setStoredSubagentSession(subagentSessionId);
  }, [subagentSessionId]);
  const shouldObserveSubagents = Boolean(
    active
    && subagentApi
    && !subagentApi.demo
    && subagentSessionId
    && isAsyncManaged
    && (Boolean(activeTurnId) || hasLiveSubagentStep || storedSubagentDetected),
  );
  const subagentIds = useMemo(
    () => (subagentSessionId ? [subagentSessionId] : []),
    [subagentSessionId],
  );
  const managedSubagentsState = useManagedSubagentRead(
    subagentApi,
    subagentIds,
    Boolean(activeTurnId),
    shouldObserveSubagents,
    4_000,
  );
  const managedSubagentRows = subagentSessionId
    ? managedSubagentsState.data?.bySession[subagentSessionId]
    : undefined;
  const subagentContext = useMemo<ManagedSubagentStepContext | undefined>(() => {
    if (!subagentSessionId || !isAsyncManaged) return undefined;
    return {
      goalId,
      sessionId: subagentSessionId,
      observed: managedSubagentRows,
      onOpenSubagent,
    };
  }, [goalId, subagentSessionId, isAsyncManaged, managedSubagentRows, onOpenSubagent]);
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
  const manualRefreshRef = useRef<((clearQueueError?: boolean) => void) | null>(null);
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
  const currentRoute = observed && observed.sessionId === selected?.sessionId ? observed : undefined;
  function onInput(input: ManagerMessage, turn?: ManagerActiveTurn) {
    setRefreshError(false);
    setControlError(null);
    setView(prev => prev.kind !== 'history' || prev.messages.some(item => item.turnId === input.turnId || item.id === input.id)
      ? prev : { ...prev, messages: [...prev.messages, input] });
    if (turn) attachTurn(turn);
  }
  const queue = useOriginalQueue({
    target: currentRoute ?? selected, operatorLinkId: access?.operatorLinkId,
    onInput,
    selected, token, active, canReply, activeTurn,
    messages: view.kind === 'history' ? view.messages : [],
    steering: view.kind === 'history' ? view.steering : undefined,
    onEdit: (turnId, text) => setView(prev => prev.kind !== 'history' ? prev : {
      ...prev, messages: prev.messages.map(row => row.role === 'user' && row.turnId === turnId ? { ...row, text } : row),
    }),
  });
  const sendLocked = composerLocked || queue.sending;
  const stoppedDirectory = goalStopped && !selected;
  // On a bound switch give the history request the first connection.
  const canInspect = initial ? view.kind === 'history' && (canManage || linked) : canManage;
  const observe = useContext(ObserveManagedActivity);
  useEffect(() => {
    if (!observe || !active || !canManage || !selected || view.kind !== 'history') return;
    const { sessionId, goalId, agentId, instance } = selected;
    observe({ sessionId, goalId, agentId, instance, activeTurnId: activeTurn?.turnId ?? null, continueGoal: control?.continueGoal });
  }, [observe, active, canManage, selected, view.kind, activeTurn?.turnId, control?.continueGoal]);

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

  const replies = !linked && !hostKey && !goalStopped && !binding?.goalMissing ? access?.recent?.replies : undefined;
  const replyKey = replies && initial && selected && selected.instance !== undefined && selected.sessionId === initial.sessionId
    ? JSON.stringify([access?.recent?.thread, goalId, selected.instance, agentId, selected.sessionId, handoff?.turnId]) : null;
  const preview = active && view.kind === 'loading' && replyKey ? replies?.get(replyKey) : undefined;
  const [, expirePreview] = useState(0);
  useEffect(() => {
    if (!preview) return;
    const timer = setTimeout(() => expirePreview(n => n + 1), Math.max(0, preview.expires - Date.now()));
    return () => clearTimeout(timer);
  }, [preview]);
  useLayoutEffect(() => {
    if (replyKey && (handoffPending || view.kind === 'error')) replies?.forget(replyKey);
  }, [replies, replyKey, handoffPending, view.kind]);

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

    // Slow reads stay live until the owner retries or leaves the conversation.
    async function readHistory(target: OriginalConversation, revision: string | null, cursor?: string) {
      const { signal } = controller;
      if (!initial) return readOriginalHistory(target, token, signal, revision, setObserved);
      const slow = !loadedHistory && !cursor ? setTimeout(() => {
        if (!signal.aborted) setView(prev => prev.kind === 'loading' ? { ...prev, slow: true } : prev);
      }, 8_000) : undefined;
      try {
        const page = !loadedHistory || paged ? { limit: 20, cursor } : undefined;
        return await readOriginalHistory(target, token, signal, revision, cursor ? undefined : setObserved, page);
      } finally {
        clearTimeout(slow);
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
            if (replyKey) replies?.remember(replyKey, result.messages, preparationIds);
            paged = !!result.historyPage;
            lastRevision = result.transcriptRevision;
            setView(prev => {
              const current = prev.kind === 'history' && result.historyPage ? prev : null;
              return {
                kind: 'history', imagesEnabled: result.imagesEnabled, steering: result.steering,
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
        if (replyKey) replies?.forget(replyKey);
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
          setView({
            kind: 'error', status: err instanceof OriginalConversationReadError ? err.status : undefined,
            timedOut: err instanceof DOMException && err.name === 'TimeoutError',
          });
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
    manualRefreshRef.current = (clearQueueError = true) => {
      if (controller.signal.aborted || stopped) return;
      clearTimeout(timer);
      consecutiveFailures = 0;
      if (clearQueueError) queue.refresh();
      else queue.reload();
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
    // Skip network fan-out for rows passed over in a rapid sequence of warm switches.
    if (preview && !attempt) timer = setTimeout(() => void read(), 140);
    else if (!initial || activeRef.current) void read();
    return () => {
      earlierRef.current = null;
      manualRefreshRef.current = null;
      pausePollingRef.current = null;
      resumePollingRef.current = null;
      controller.abort();
      clearTimeout(timer);
    };
  }, [goalId, agentId, selected, token, attempt, directReader, showList, recoveryInstance, stoppedDirectory, linked, restoreKey, handoffPending, replies, replyKey]);

  // Live SSE streaming effect while an active Core turn is running.
  useEffect(() => {
    if (!selected || !activeTurn || !active) return;
    const streamController = new AbortController();
    pausePollingRef.current?.();
    let fold = initialManagerTurn(activeTurn);
    setLiveTurn(fold);

    void (async () => {
      try {
        await streamManagerEvents(token, activeTurn.eventsPath, {
          signal: streamController.signal,
          onEvent: event => {
            if (streamController.signal.aborted) return;
            if (event.kind === 'turn.steered') queue.observeSteer(activeTurn.turnId, event.payload);
            fold = applyManagerEvent(fold, event);
            const { answer, steps, workSteps, earlierSteps, startedAt, segmentStartedAt, priorSegments, error } = fold;
            setLiveTurn(prev => {
              if (prev?.turnId !== activeTurn.turnId) return prev;
              return { ...prev, answer, steps, workSteps, earlierSteps, startedAt, segmentStartedAt, priorSegments, error };
            });
          },
        });
        if (streamController.signal.aborted) return;
        activeTurnRef.current = null;
        setActiveTurn(null);
        setLiveTurn(null);
        manualRefreshRef.current?.(false);
      } catch {
        if (streamController.signal.aborted) return;
        activeTurnRef.current = null;
        setActiveTurn(null);
        setLiveTurn(null);
        setRefreshError(true);
        queue.reload();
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
      setControl(undefined);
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
          // A failed/mismatched read is a known-unknown (null), not "off".
          setControl(null);
          timer = setTimeout(inspect, 30_000);
        }
      }
    };
    void inspect();
    return () => { ctrl.abort(); clearTimeout(timer); };
  }, [selected, canManage, canInspect, linked, active, token, activeTurn?.turnId, suspendObservation, inspection]);

  const choice = useManagedExecutor(
    active && canManage && view.kind === 'list' && view.rows.length === 0, goalId, token, matchedLaunch?.retry,
  );
  const executor = choice.launcher;

  function choose(row: OriginalConversation | null) {
    selectedRef.current = row;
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
    setControl(undefined);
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

  async function handleAdvanceTurn(recheck = false) {
    if (!canManage || !selected || controlBusy || activeTurn) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    // A manual Turn cannot confirm or repair a failed continuation setting.
    try {
      const ack = await runManagedTurn(selected, token, signal, randomUuid(), recheck ? { ownerWake: true } : undefined);
      if (signal.aborted || actionGenRef.current !== gen) return;
      attachTurn({
        turnId: ack.turnId,
        status: ack.status,
        eventsPath: ack.eventsPath,
        startedAt: new Date().toISOString(),
      });
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        if (recheck) retryInspection(n => n + 1);
        setControlError({
          sessionId,
          message: cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.controlError'),
        });
      }
    } finally {
      setControlBusyOp(curr => (curr && curr.gen === gen ? null : curr));
    }
  }

  async function handleRetryInstruction(text: string) {
    const target = observed && observed.sessionId === selected?.sessionId ? observed : selected;
    if (!canManage || !target || controlBusy || activeTurn || !canSendManagedInstruction(target)) return;
    const sessionId = target.sessionId;
    const { signal, gen } = nextActionSignal();
    const operationId = randomUuid();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
    try {
      const ack = await sendManagedInstruction(target, token, text, operationId, signal, []);
      if (signal.aborted || actionGenRef.current !== gen) return;
      const createdAt = new Date().toISOString();
      const input: ManagerMessage = {
        id: operationId,
        turnId: ack.turnId,
        role: 'user',
        text,
        createdAt,
      };
      setRefreshError(false);
      setView(prev => prev.kind !== 'history' || prev.messages.some(item => item.turnId === ack.turnId || item.id === input.id)
        ? prev : { ...prev, messages: [...prev.messages, input] });
      attachTurn({
        turnId: ack.turnId,
        status: ack.status,
        eventsPath: ack.eventsPath,
        startedAt: createdAt,
      });
    } catch (cause) {
      if (!signal.aborted && actionGenRef.current === gen) {
        setControlError({
          sessionId,
          message: cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.sendError'),
        });
      }
    } finally {
      setControlBusyOp(curr => (curr && curr.gen === gen ? null : curr));
    }
  }

  async function handleToggleContinue() {
    if (!canManage || !selected || !control || controlBusy || enableAfterTurn) return;
    const sessionId = selected.sessionId;
    const { signal, gen } = nextActionSignal();
    setControlBusyOp({ sessionId, gen });
    setControlError(null);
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
        canPrepare: prev?.canPrepare,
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

  const addLocalNote = useCallback((quote: string, comment = '') => {
    const trimmed = quote.trim();
    if (!trimmed) return;
    const nonce = Date.now() * 1000 + (++localNoteSeqRef.current % 1000);
    setLocalNote({ id: `loop-note-${nonce}`, quote: trimmed, comment, nonce });
  }, []);

  const composerNote = localNote ?? access?.note ?? null;
  const handleNoteConsumed = useCallback((id: string) => {
    setLocalNote(curr => (curr?.id === id ? null : curr));
    access?.onNoteConsumed?.(id);
  }, [access]);

  const messageActionsFor = (text: string): MessageAction[] => [
    {
      key: 'copy',
      label: t('view.copyAnswer'),
      icon: IconCopy,
      run: async () => {
        if (!(await copyText(text))) throw new Error(t('view.copyFailed'));
      },
    },
    {
      key: 'copyQuote',
      label: t('view.copyQuote'),
      icon: IconClipboard,
      run: async () => {
        if (!(await copyText(quoteMarkdown(text)))) throw new Error(t('view.copyFailed'));
      },
    },
    ...(canReply ? [{
      key: 'quote',
      label: t('references.quote'),
      icon: IconQuote,
      run: () => addLocalNote(text),
    }] : []),
    ...(onAskGoalSteward ? [{
      key: 'goal-steward',
      label: t('loopx.goalSteward.withMessage'),
      icon: IconSparkle,
      run: () => onAskGoalSteward(text),
    }] : []),
    {
      key: 'select',
      label: t('messageActions.select'),
      icon: IconRead,
      run: () => setSelectionSheetText(text),
    },
  ];

  const { visibleMessages, liveSteered, insertions } = queue;
  const history = view.kind === 'history' ? view.messages : [];
  const gestures = useMessageGestures((element, x, y) => {
    const key = element.dataset.messageKey;
    const match = visibleMessages.find(m => m.id === key);
    if (!match || !match.text.trim()) return;
    const isNativeSystem = match.role === 'user' && match.origin === 'native_loopx';
    const isHandoffPrep = Boolean(handoff && match.turnId && preparationIds.has(match.turnId));
    if (isNativeSystem || match.role === 'error' || Boolean(match.waitReason)) return;
    if (isHandoffPrep && (linked || !(handoff?.phase === 'completed' && match.role === 'agent'))) return;
    const text = isHandoffPrep && handoff?.phase === 'completed' && match.role === 'agent'
      ? match.text.replace(/\nHANDOFF_READ [0-9a-f]{64}\s*$/, '')
      : match.text;
    setContextMenu({ text, x, y, nonce: Date.now() });
  });
  const showLiveTurn = view.kind === 'history' && Boolean(liveTurn) && !preparationIds.has(liveTurn!.turnId);
  const priorSegments = showLiveTurn ? liveTurn?.priorSegments ?? [] : [];
  const pendingSteers = showLiveTurn && priorSegments.length
    ? liveSteered.filter(item => !priorSegments.some(segment => matchesSteerUpdate(item, segment.steer)))
    : liveSteered;
  const renderedMessages = showLiveTurn && priorSegments.length
    ? visibleMessages.filter(message => !priorSegments.some(segment =>
      matchesTurnSteerMarker(message, liveTurn!.turnId, segment.steer)))
    : visibleMessages;
  const activeTurnInitialPrompts = directReader && !initial && showLiveTurn && priorSegments.length && liveTurn
    ? renderedMessages.filter(message =>
      message.role === 'user' && message.origin !== 'native_loopx' && message.turnId === liveTurn.turnId)
    : [];
  const historyMessages = activeTurnInitialPrompts.length
    ? renderedMessages.filter(message => !activeTurnInitialPrompts.includes(message))
    : renderedMessages;

  const renderSteeredBubble = (
    key: string,
    steerId: string | undefined,
    text: string,
    images?: ManagerMessage['images'],
    hasAttachments?: boolean,
    optimistic?: boolean,
  ) => {
    const noted = splitNotes(text);
    const sentNoteImages = images?.map(img => ({ name: img.name, url: img.data_url }));
    return (
      <div
        key={key}
        className="row user original-steered-message original-steered-live"
        data-original-steered="true" data-steer-id={steerId}>
        {!optimistic && <span className="original-steered-badge" data-original-steered-badge="true">
          {t('loopx.original.steeredBadge')}
        </span>}
        {noted.notes.length > 0 && (
          <SentNotes
            notes={noted.notes}
            images={sentNoteImages}
            onOpenImage={images?.length ? (imgIdx) => setNoteGallery({ images, index: imgIdx }) : undefined}
          />
        )}
        <ConversationImages images={images} />
        {(noted.body.trim() || (!noted.notes.length && text.trim()))
          ? <div className="bubble"><ChatMessagePreview text={noted.body}>{noted.body}</ChatMessagePreview></div>
          : !images?.length && hasAttachments
            ? <div className="bubble"><span className="original-attachment-placeholder">{t('loopx.original.attachmentPlaceholder')}</span></div>
            : null}
      </div>
    );
  };

  const renderPendingSteers = pendingSteers.length ? <div className="original-steered-list" data-steered-list="true">
    {pendingSteers.map((item, index) => renderSteeredBubble(
      item.messageId || item.clientIngressId || item.id || String(index),
      item.clientIngressId || item.id || undefined,
      item.message,
      item.images, undefined, item.optimistic,
    ))}
  </div> : null;

  const steeredBubbles = showLiveTurn ? null : renderPendingSteers;

  const liveBubble = showLiveTurn && liveTurn ? (
    <>
      {activeTurnInitialPrompts.map(message => {
        const noted = splitNotes(message.text);
        const split = noted.notes.length > 0 ? { quote: null, body: noted.body } : splitUserQuote(noted.body);
        const sentNoteImages = message.images?.map(img => ({ name: img.name, url: img.data_url }));
        return (
          <div
            key={`live-initial:${message.id}`}
            data-message-key={message.id}
            data-live-turn-initial={liveTurn.turnId}
            className="row user original-live-initial"
          >
            {noted.notes.length > 0 && (
              <SentNotes
                notes={noted.notes}
                images={sentNoteImages}
                onOpenImage={message.images?.length ? (imgIdx) => setNoteGallery({ images: message.images!, index: imgIdx }) : undefined}
              />
            )}
            {split.quote !== null && (
              <div className="bubble-quote" title={split.quote}>{split.quote}</div>
            )}
            <ConversationImages images={message.images} />
            {split.body.trim()
              ? <div className="bubble"><ChatMessagePreview text={split.body}>{split.body}</ChatMessagePreview></div>
              : (!noted.notes.length && split.quote === null && !message.images?.length && message.hasAttachments)
                ? <div className="bubble"><span className="original-attachment-placeholder">{t('loopx.original.attachmentPlaceholder')}</span></div>
                : null}
            {message.createdAt && Number.isFinite(Date.parse(message.createdAt)) &&
              <time className="message-time" dateTime={message.createdAt} title={formatDateTime(message.createdAt)}>{clockLabel(message.createdAt)}</time>}
          </div>
        );
      })}
      {priorSegments.map((segment, index) => {
        const { steer } = segment;
        const matchedInsert = insertions.find(item => item.turnId === liveTurn.turnId && matchesSteerUpdate(item, steer));
        const matchedMsg = history.find(message => matchesTurnSteerMarker(message, liveTurn.turnId, steer));
        const steerImages = matchedMsg?.images?.length ? matchedMsg.images : matchedInsert?.images;
        const steerText = matchedMsg?.text?.trim()
          ? matchedMsg.text
          : matchedInsert?.message?.trim()
            ? matchedInsert.message
            : steer.message?.trim()
              ? steer.message
              : (steerImages?.length || matchedMsg?.hasAttachments) ? '' : t('loopx.original.steerSent');
        const hasAssistantContent = segment.workSteps.length > 0 || Boolean(segment.answer);
        return <Fragment key={`${liveTurn.turnId}:seg:${index}:${steer.id}`}>
          {hasAssistantContent && (
            <div className="row assistant original-live-turn original-live-segment" data-live-turn-segment={index}>
              <div className="original-live-surface">
                <StewardWorkSteps
                  live={false}
                  compactLive={false}
                  turnState="idle"
                  startedAt={segment.startedAt}
                  endedAt={segment.endedAt}
                  statusSteps={segment.steps}
                  steps={segment.workSteps}
                  earlierSteps={segment.earlierSteps}
                  roots={effectiveRoots}
                  onOpenFile={onOpenFile}
                  subagentContext={subagentContext ? {
                    ...subagentContext,
                    turnWindow: { startedAt: segment.startedAt, endedAt: segment.endedAt ?? null },
                  } : undefined}
                />
                {segment.answer && <div className="original-live-answer">
                  <TurnResultMessage text={segment.answer}><EntityMarkdown className="markdown original-answer" text={segment.answer} done /></TurnResultMessage>
                </div>}
              </div>
            </div>
          )}
          {renderSteeredBubble(
            `steer:${steer.messageId || steer.clientIngressId || steer.id || index}`,
            steer.clientIngressId || steer.id || undefined,
            steerText,
            steerImages,
            matchedMsg?.hasAttachments,
          )}
        </Fragment>;
      })}
      <div className="row assistant streaming original-live-turn" data-live-turn={liveTurn.turnId}>
        <div className="original-live-surface">
          <StewardWorkSteps
            key={`${liveTurn.turnId}:seg:${priorSegments.length}`}
            live
            compactLive
            turnState={activeTurn?.status === 'interrupting' ? 'stopping' : 'streaming'}
            startedAt={liveTurn.segmentStartedAt ?? liveTurn.startedAt}
            statusSteps={liveTurn.steps}
            steps={liveTurn.workSteps ?? []}
            earlierSteps={liveTurn.earlierSteps}
            roots={effectiveRoots}
            onOpenFile={onOpenFile}
            subagentContext={subagentContext ? {
              ...subagentContext,
              turnWindow: { startedAt: liveTurn.startedAt, endedAt: null },
            } : undefined}
          />
          {liveTurn.answer && <div className="original-live-answer">
            <TurnResultMessage text={liveTurn.answer}><EntityMarkdown className="markdown original-answer" text={liveTurn.answer} done={false} /></TurnResultMessage>
          </div>}
          {liveTurn.error && <p role="alert" className="goal-failure">{liveTurn.error}</p>}
        </div>
      </div>
      {renderPendingSteers}
    </>
  ) : null;

  const earlier = initial && view.kind === 'history' ? view.historyPage?.prevCursor : null;
  const processFor = storedTurnWork(history, token, selected?.sessionId, activeTurn?.turnId, undefined, {
    roots: effectiveRoots,
    onOpenFile,
    subagentContext,
    onSubagentStepDetected: isAsyncManaged ? onSubagentStepDetected : undefined,
  });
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
  const retryTarget = observed && observed.sessionId === selected?.sessionId ? observed : selected;
  const currentError = latestError && !isPriorError(latestError) ? latestError : null;
  const latestErrorAction = currentError ? resolveLatestErrorRetryAction(history, currentError) : null;
  // A handoff preserves the transcript but clears the session failure. Older
  // hosts may omit last_error_code, which does not establish recovery.
  const recovered = retryTarget?.status === 'ready' && retryTarget.lastErrorCode === null;
  const cwdFailure = !recovered && isOarResumeCwdErrorCode(currentError?.errorCode) ? currentError.errorCode : null;
  const needsHandoff = cwdFailure === 'oar_resume_cwd_mismatch' || cwdFailure === 'oar_resume_cwd_unlisted';
  const latestErrorRetry = !canManage || activeTurn || controlBusy || !latestErrorAction || needsHandoff
    ? undefined
    : latestErrorAction.kind === 'instruct'
      ? canSendManagedInstruction(retryTarget)
        ? { onRetry: () => void handleRetryInstruction(latestErrorAction.text) }
        : undefined
      : latestErrorAction.kind === 'advance'
        ? control?.available
          ? { onRetry: () => void handleAdvanceTurn() }
          : undefined
        : latestErrorAction.reason === 'attachments'
          ? { hint: t('loopx.original.retryNeedsAttachments') }
          : undefined;
  const interrupt = () => void handleInterrupt();
  // The single quick action beside the composer is a stop while a turn owns the session.
  // It targets the verified live turn even when continuation inspection failed or is loading.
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
  const continuationSwitch = control ? (
    <ContinuationSwitch menu handoff={!!handoff} checked={control.continueGoal}
      disabled={controlBusy || enableAfterTurn}
      hint={enableAfterTurn ? t('loopx.original.enableAfterTurn') : undefined}
      onChange={() => void handleToggleContinue()} />
  ) : control === null ? (
    <button type="button" role="menuitem" className="pop-item" data-managed-inspect="true"
      disabled={controlBusy} onClick={() => { setControl(undefined); retryInspection(n => n + 1); }}>
      <span className="pop-item-icon"><IconRefresh size={18} /></span>
      <span className="pop-item-text"><span className="pop-item-label">
        {t('loopx.original.autoContinue')} · {t('loopx.handoff.recheck')}
      </span></span>
    </button>
  ) : (
    <div className="pop-item original-menu-meta" role="status">{t('common.loading')}</div>
  );
  // The live continuation owns its next eligible time. Older Cores may only report a cadence.
  const showCadenceTime = !activeTurn && (!control || (control.continueGoal && !control.continuation));
  const statusNote = notice && <div className="original-continuation-note" role="status">
    <span>{notice.text}</span>
    {canManage && notice.retry && <button type="button" className="ghost" disabled={controlBusy}
      onClick={() => void handleAdvanceTurn(true)}>{t('loopx.handoff.recheck')}</button>}
  </div>;
  // The attachment records the original transfer. Core owns subsequent executor changes.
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
    blocked: sendLocked || controlBusy || refreshError,
    onPending: setHandoffPending,
    continuation: <>
      <span>{t(control?.continueGoal ? 'loopx.handoff.enabled' : 'loopx.handoff.disabled')}
        {control?.continueGoal && source?.cadence && ' · ' + cadenceLabel(source.cadence, { showNext: showCadenceTime })}</span>
      {notice && <span>{notice.text}</span>}
    </>,
    onRead: row => {
      handedOff.current = row;
      setReceipt(row);
      setView(prev => prev.kind === 'history' ? { ...prev, imagesEnabled: false, steering: undefined } : prev);
      select(row);
      setObserved(row);
      setControl(undefined);
    },
  });
  const errorControls: TurnErrorControls = { ...latestErrorRetry };
  if (canManage && !activeTurn && currentError && (cwdFailure || retryTarget?.status === 'resume_failed'
      || retryTarget?.lastErrorCode === 'resume_failed')) {
    if (executorHandoff.failed) {
      errorControls.handoff = {
        label: t('loopx.switch.retry'), onClick: executorHandoff.retry,
        disabled: controlBusy || refreshError, reload: true,
      };
    } else if (executorHandoff.permissionChanged) {
      errorControls.hint = t('loopx.switch.permissionChanged');
    } else if (executorHandoff.eligible && executorHandoff.destinations.length) {
      const preferred = executorHandoff.destinations.find(option => option.inPlace && option.available);
      errorControls.handoff = {
        label: t('actions.handoffContinue'), onClick: () => executorHandoff.openReview(preferred?.id),
        disabled: controlBusy || refreshError || !executorHandoff.available,
      };
      if (executorHandoff.unavailableReason) errorControls.hint = executorHandoff.unavailableReason;
    }
  }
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
  const superviseGenRef = useRef(0);
  const superviseAbortRef = useRef<AbortController | null>(null);
  useEffect(() => () => {
    superviseGenRef.current += 1;
    superviseAbortRef.current?.abort();
    superviseAbortRef.current = null;
  }, [selected?.sessionId]);

  // A mixed task plan may await earlier edits before calling its captured sender.
  const superviseTarget = currentRoute ?? selected;
  const superviseEnabled = canReply && !handoffPending && canSendManagedInstruction(superviseTarget);
  const liveSupervise = useRef<OriginalConversation | null>(null);
  liveSupervise.current = superviseEnabled ? superviseTarget : null;
  async function handleAutoSuperviseInstruction(text: string): Promise<void> {
    const target = liveSupervise.current;
    if (!target || target.sessionId !== superviseTarget?.sessionId || target.instance !== superviseTarget.instance
        || target.executorId !== superviseTarget.executorId || target.requiredMode !== superviseTarget.requiredMode
        || selectedRef.current?.sessionId !== target.sessionId) {
      throw new Error(t('loopx.original.sendError'));
    }
    const sessionId = target.sessionId;
    const operationId = randomUuid();
    const gen = ++superviseGenRef.current;
    superviseAbortRef.current?.abort();
    const controller = new AbortController();
    superviseAbortRef.current = controller;
    try {
      const ack = await sendManagedInstruction(target, token, text, operationId, controller.signal, []);
      if (controller.signal.aborted || superviseGenRef.current !== gen || selectedRef.current?.sessionId !== sessionId) {
        throw new DOMException('Auto-supervise request superseded', 'AbortError');
      }
      const createdAt = new Date().toISOString();
      const input: ManagerMessage = {
        id: operationId,
        turnId: ack.turnId,
        role: 'user',
        text,
        createdAt,
      };
      setRefreshError(false);
      setControlError(null);
      setView(prev => prev.kind !== 'history' || prev.messages.some(item => item.turnId === ack.turnId || item.id === input.id)
        ? prev : { ...prev, messages: [...prev.messages, input] });
      if (ack.status === 'queued' && activeTurnRef.current && activeTurnRef.current.turnId !== ack.turnId) {
        queue.enqueue(ack.turnId, input);
      } else {
        attachTurn({
          turnId: ack.turnId,
          status: ack.status,
          eventsPath: ack.eventsPath,
          startedAt: createdAt,
        });
      }
      onGoalChanged?.();
    } finally {
      if (superviseAbortRef.current === controller) {
        superviseAbortRef.current = null;
      }
    }
  }

  const reply = <>
    {access?.readOnly && initial && view.kind === 'history' && <div className="original-reply-access">
      <span>{t('loopx.handoff.linkReadOnly')}</span>
      {access.onOpenAccess && <button type="button" className="ghost" onClick={access.onOpenAccess}>{t('loopx.handoff.replyAccess')}</button>}
    </div>}
    {view.kind === 'history' && selected && goalTodoCount !== undefined && onOpenGoalTasks && (
      <GoalTodoDock
        goalId={goalId}
        token={token}
        hostId={getLoopxHostId()}
        attentionOpenCount={goalTodoCount}
        canReply={superviseEnabled}
        writable={Boolean(canManage && !goalStopped)}
        activeTurn={Boolean(activeTurn)}
        queuedCount={queue.count}
        mergeSlot={access?.todoDockMerge}
        onOpenTasks={onOpenGoalTasks}
        onAutoSupervise={handleAutoSuperviseInstruction}
        onChanged={onGoalChanged}
      />
    )}
    {view.kind === 'history' && selected && queue.tray}
    {view.kind === 'history' && selected && canReply &&
      <OriginalConversationComposer
        key={JSON.stringify([selected.sessionId, access?.operatorLinkId])}
        operatorLinkId={access?.operatorLinkId}
        token={token}
        target={currentRoute ?? selected}
        activeTurn={activeTurn}
        toolsMenu={managedTools}
        stopSlot={stopAction}
        active={active}
        note={composerNote}
        onNoteConsumed={handleNoteConsumed}
        onNotesChange={access?.onNotesChange}
        imagesEnabled={view.imagesEnabled}
        steering={view.steering}
        modelHandoff={canManage && active && token && currentRoute?.executorId ? {
          running: Boolean(activeTurn),
          blocked: sendLocked || controlBusy || refreshError,
          onPending: setHandoffPending,
          onConflict: () => manualRefreshRef.current?.(),
          onRead: row => {
            if (selectedRef.current?.sessionId !== row.sessionId) return;
            // Same-executor model/effort updates retain the live composer and capabilities
            // without flashing the loading state or raising a cross-executor handoff receipt.
            handedOff.current = row;
            setObserved(row);
            select(row);
          },
        } : undefined}
        handoffPending={handoffPending}
        onSendLocked={setSendLocked}
        permissionControl={canManage && active && token && currentRoute?.requiredMode &&
          <ManagedPermissionShield key={currentRoute.sessionId} token={token} source={currentRoute}
            onPending={setHandoffPending} running={!!activeTurn}
            blocked={sendLocked || controlBusy || refreshError}
            onRead={row => {
              // Mark this route retained so the polling effect keeps the mounted composer
              // (unsent draft, images and selection notes) instead of reloading to a blank canvas.
              handedOff.current = row;
              setObserved(row); select(row); setControl(undefined);
            }} />}
        onHistory={messages => {
          setRefreshError(false);
          setView({ ...view, messages, historyPage: null, gap: null, expandedOlder: false });
        }}
        onTurnStarted={(turn, input) => onInput(input, turn)}
        onTurnQueued={(turnId, input) => { onInput(input); queue.enqueue(turnId, input); }}
        submitActive={queue.submit}
        steerEvents={insertions}
        history={history}
        onSteered={queue.inserted}
      />
    }
  </>;
  const headerAutoContinue = active && view.kind === 'history' && selected && canManage && control ? (
    <HeaderAutoContinue checked={control.continueGoal} running={Boolean(activeTurn)} busy={controlBusy}
      onToggle={() => void handleToggleContinue()} />
  ) : null;
  return <div className="goal-files-reader" data-note-images={view.kind === 'history' && canReply && view.imagesEnabled ? 'true' : 'false'}>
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
    {view.kind === 'loading' && preview && <>
      <ol className="original-messages original-preview">{preview.rows.map(({ answer, question }, i) =>
        <Fragment key={i}>
          {question && <li className="row user"><div className="bubble">{question}</div></li>}
          <li className="row assistant"><div className="original-answer">{answer}</div></li>
        </Fragment>)}</ol>
      <div role="status" className="original-sync">{t('loopx.original.syncing')}
        {view.slow && <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button>}
      </div>
    </>}
    {view.kind === 'loading' && !preview && (initial && !view.slow ? <ConversationSkeleton />
      : <p role="status" className="goal-empty">{t(view.slow ? 'loopx.original.loadingHistory' : 'common.loading')}
        {view.slow && <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button>}</p>)}
    {view.kind === 'error' && (stoppedDirectory && view.status === 409
      ? <p role="status" className="goal-empty">{t('loopx.original.stoppedDirectory')}</p>
      : <p role="alert" className="goal-failure">{t(view.timedOut || view.status === 504 ? 'loopx.original.historyTimeout' : 'loopx.original.error')} <button type="button" className="ghost" onClick={() => retry(n => n + 1)}>{t('common.retry')}</button></p>)}
    {view.kind === 'history' && refreshError && <p role="alert" className="goal-failure" data-original-refresh-error="true">{t('loopx.original.error')} <button type="button" className="ghost" onClick={() => manualRefreshRef.current?.()}>{t('common.retry')}</button></p>}
    {shouldObserveSubagents && (managedSubagentsState.status === 'error' || managedSubagentsState.status === 'incomplete') && (
      <ManagedSubagentsNotice
        status={managedSubagentsState.status}
        exhausted={managedSubagentsState.exhausted}
        onRetry={managedSubagentsState.retry}
      />
    )}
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
    {view.kind === 'history' && (historyMessages.length ? <ol className="original-messages" {...gestures}>{(directReader && !initial ? newestTurnsFirst(historyMessages) : historyMessages).map(message => {
      const steered = message.role === 'user' && message.origin !== 'native_loopx'
        && Boolean(message.clientIngressId || message.id.startsWith('steer-') || (message.turnId && queue.promoted.has(message.turnId)));
      const isHandoffPrep = Boolean(handoff && message.turnId && preparationIds.has(message.turnId));
      const isNativeSystem = message.role === 'user' && message.origin === 'native_loopx';
      const userNoted = message.role === 'user' && !isNativeSystem && !isHandoffPrep ? splitNotes(message.text) : null;
      const userSplit = userNoted
        ? (userNoted.notes.length > 0 ? { quote: null, body: userNoted.body } : splitUserQuote(userNoted.body))
        : null;
      const sentNoteImages = message.images?.map(img => ({ name: img.name, url: img.data_url }));
      const assistantText = message.role === 'agent' && !message.waitReason
        ? (handoff?.phase === 'completed' && isHandoffPrep
            ? message.text.replace(/\nHANDOFF_READ [0-9a-f]{64}\s*$/, '')
            : message.text)
        : '';
      const hasAssistantActions = message.role === 'agent' && !message.waitReason && Boolean(assistantText.trim());
      return <li key={message.id} data-message-key={message.id}
        data-original-system-turn={isNativeSystem ? 'native_loopx' : undefined}
        data-original-steered-message={steered ? 'true' : undefined}
        className={`${message.role === 'user' ? 'row user' : 'row assistant'}${isNativeSystem ? ' original-loopx-system-turn' : ''}${steered ? ' original-steered-message' : ''}`}>
        {active && message.turnId && !preparationIds.has(message.turnId) && processFor(message)}
        {steered && <span className="original-steered-badge" data-original-steered-badge="true">
          {t('loopx.original.steeredBadge')}
        </span>}
        {message.role === 'user' ? (isNativeSystem ? (
          <div className="original-loopx-system">
            <span className="term-chip original-loopx-system-badge">
              <span aria-hidden="true">∞</span>LoopX
            </span>
            <span className="original-loopx-system-text">
              {isHandoffPrep
                ? linked ? t('loopx.attached.details') : <details className="handoff-details"><summary>{t('loopx.attached.details')}{!initial && <> · {handoff!.model} · {handoff!.effort}</>}</summary>
                    <pre>{message.text}</pre></details>
                : <ChatMessagePreview text={message.text}>{message.text}</ChatMessagePreview>}
            </span>
          </div>
        ) : isHandoffPrep ? (
          <>
            <ConversationImages images={message.images} />
            <div className="bubble">
              {linked ? t('loopx.attached.details') : <details className="handoff-details"><summary>{t('loopx.attached.details')}{!initial && <> · {handoff!.model} · {handoff!.effort}</>}</summary>
                  <pre>{message.text}</pre></details>}
            </div>
          </>
        ) : (
          <>
            {userNoted && userNoted.notes.length > 0 && (
              <SentNotes
                notes={userNoted.notes}
                images={sentNoteImages}
                onOpenImage={message.images?.length ? (imgIdx) => setNoteGallery({ images: message.images!, index: imgIdx }) : undefined}
              />
            )}
            {userSplit && userSplit.quote !== null && (
              <div className="bubble-quote" title={userSplit.quote}>{userSplit.quote}</div>
            )}
            <ConversationImages images={message.images} />
            {userSplit && userSplit.body.trim() ? (
              <div className="bubble">
                <ChatMessagePreview text={userSplit.body}>{userSplit.body}</ChatMessagePreview>
              </div>
            ) : (!userNoted?.notes.length && userSplit?.quote === null && !message.images?.length && message.hasAttachments) ? (
              <div className="bubble">
                <span className="original-attachment-placeholder">{t('loopx.original.attachmentPlaceholder')}</span>
              </div>
            ) : null}
          </>
        )) : message.role === 'error'
          ? turnError(message, isPriorError(message),
            message === currentError ? errorControls : undefined)
          : isHandoffPrep && handoff?.phase === 'completed'
            ? <EntityMarkdown className="markdown original-answer" text={assistantText} />
          : message.waitReason ? <TurnPause reason={message.waitReason} />
          : <TurnResultMessage text={message.text}><EntityMarkdown className="markdown original-answer" text={message.text} /></TurnResultMessage>}
        {message.role === 'agent' && message.gitChanges && (
          <TurnGitChangesCard api={api} goalId={goalId} changes={message.gitChanges} onOpenGit={onOpenGit} />
        )}
        {hasAssistantActions ? (
          <OriginalMessageActions
            text={assistantText}
            createdAt={message.createdAt}
            onQuote={canReply ? addLocalNote : undefined}
            onAskGoalSteward={onAskGoalSteward}
            moreActions={messageActionsFor(assistantText)}
          />
        ) : message.role === 'user' && !isNativeSystem && !isHandoffPrep && message.text.trim() ? (
          <div className="user-message-actions">
            {message.createdAt && Number.isFinite(Date.parse(message.createdAt)) &&
              <time className="message-time" dateTime={message.createdAt} title={formatDateTime(message.createdAt)}>{clockLabel(message.createdAt)}</time>}
            <OriginalCopyButton text={message.text} label={t('view.copyAnswer')} />
            <MessageMore actions={messageActionsFor(message.text)} />
          </div>
        ) : message.createdAt && Number.isFinite(Date.parse(message.createdAt)) && (
          <time className="message-time" dateTime={message.createdAt} title={formatDateTime(message.createdAt)}>{clockLabel(message.createdAt)}</time>
        )}
      </li>;
    })}</ol>
      : !liveBubble && !steeredBubbles && !queue.tray && <p className="goal-empty">{t('loopx.original.noMessages')}</p>)}
    {(!directReader || initial) && <>{liveBubble}{steeredBubbles}</>}
    {access?.replySlot ? createPortal(reply, access.replySlot) : reply}
    {contextMenu && (
      <PointMessageMenu
        key={contextMenu.nonce}
        point={{ x: contextMenu.x, y: contextMenu.y }}
        actions={messageActionsFor(contextMenu.text)}
      />
    )}
    {selectionSheetText !== null && (
      <SelectMessage
        text={selectionSheetText}
        onQuote={canReply ? (picked) => addLocalNote(picked) : undefined}
        onClose={() => setSelectionSheetText(null)}
      />
    )}
    {noteGallery && (
      <Lightbox
        images={noteGallery.images.map(img => ({ name: img.name, url: img.data_url }))}
        initialIndex={noteGallery.index}
        onClose={() => setNoteGallery(null)}
      />
    )}
  </div>;
}

// If Core lost the first reply, expose its session chooser without automatically resubmitting.
export function LaunchedConversation({ binding, token, active, onOpened, headerSlot, api, onOpenGit, onOpenSubagent, roots, onOpenFile, onAskGoalSteward, goalTodoCount, onOpenGoalTasks, onGoalChanged, ...access }: ReceiverAccess & ManagedHeaderAccess & {
  onOpened?: () => void;
  binding: GoalBinding; token: string; active: boolean;
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  api?: Api;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
  onAskGoalSteward?: (text: string) => void;
  goalTodoCount?: number;
  onOpenGoalTasks?: () => void;
  onGoalChanged?: () => void;
}) {
  const { goalId, goalInstanceId: instance, managedAgentId: agentId, managedLaunch } = binding;
  const sessionId = managedLaunch?.sessionId;
  if (!agentId || isLinked(access) && !sessionId?.trim()) return null;
  return <section className="thread attached-history" aria-label={t('loopx.handoff.managed')}>
    <AgentConversations onOpened={onOpened} key={JSON.stringify([goalId, instance, agentId, sessionId])} binding={binding} access={access} directReader active={active} goalId={goalId} agentId={agentId} token={token}
      headerSlot={headerSlot} api={api} onOpenGit={onOpenGit} onOpenSubagent={onOpenSubagent} roots={roots} onOpenFile={onOpenFile} onAskGoalSteward={onAskGoalSteward}
      goalTodoCount={goalTodoCount} onOpenGoalTasks={onOpenGoalTasks} onGoalChanged={onGoalChanged}
      initial={sessionId ? { goalId, agentId, instance, sessionId, updatedAt: null } : undefined} />
  </section>;
}

/** A completed handoff opens the exact Core session in its existing thread slot. */
export function ManagedConversation({ handoff, threadId, token, active, onOpened, onSource, headerSlot, api, onOpenGit, onOpenSubagent, roots, onOpenFile, onAskGoalSteward, goalTodoCount, onOpenGoalTasks, onGoalChanged, ...access }: ReceiverAccess & ManagedHeaderAccess & {
  onOpened?: () => void;
  threadId?: string;
  handoff: AgentHandoff; token: string; active: boolean; onSource?: () => void;
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  api?: Api;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
  onAskGoalSteward?: (text: string) => void;
  goalTodoCount?: number;
  onOpenGoalTasks?: () => void;
  onGoalChanged?: () => void;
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
      headerSlot={headerSlot} api={api} onOpenGit={onOpenGit} onOpenSubagent={onOpenSubagent} roots={roots} onOpenFile={onOpenFile} onAskGoalSteward={onAskGoalSteward}
      goalTodoCount={goalTodoCount} onOpenGoalTasks={onOpenGoalTasks} onGoalChanged={onGoalChanged}
      goalId={goalId} agentId={agentId} token={token} />
  </section>;
}

export function OriginalConversations({ original, handoffs, goalId, agents, token, binding, directReader, active = true, hostTurns, goalStopped = false, onAgentsChanged, headerSlot, api, onOpenGit, onOpenSubagent, roots, onOpenFile, onAskGoalSteward }: { original?: OriginalConversation; handoffs?: AgentHandoff[]; directReader?: boolean; active?: boolean; binding?: GoalBinding | null; goalId: string; agents?: string[]; token?: string; hostTurns?: HostTurnObservation | null; goalStopped?: boolean; onAgentsChanged?: () => void; roots?: readonly string[]; onOpenFile?: (path: string) => Promise<void>; api?: Api; onOpenSubagent?: (entry: DispatchedAgentEntry) => void; onAskGoalSteward?: (text: string) => void } & ManagedHeaderAccess) {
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
      headerSlot={headerSlot} api={api} onOpenGit={onOpenGit} onOpenSubagent={onOpenSubagent} roots={roots} onOpenFile={onOpenFile} onAskGoalSteward={onAskGoalSteward}
      goalId={goalId} agentId={agent} token={token} externalThreads={externalThreads} initialLaunch={initialLaunch} />}
  </>;
}

export function TurnPause({ reason }: { reason: NonNullable<ManagerMessage['waitReason']> }) {
  const pending = reason === 'wait';
  const Icon = pending ? IconClock : IconAlertTriangle;
  return <div className={`original-pause${pending ? ' is-pending' : ''}`} role="note">
    <span aria-hidden="true"><Icon size={17} /></span>
    <div>
      <div className="original-pause-title">
        <strong>{t(`loopx.original.pause.${reason}`)}</strong>
        <small>{t('loopx.original.pause.uncharged')}</small>
      </div>
      <p>{t(`loopx.original.pause.${reason}.next`)}</p>
    </div>
  </div>;
}
