import { delegationState } from '../loopx/goal-dispatch-activity';
import React, { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { t } from '../i18n';
import { useIsNarrow, useIsTouch } from '../hooks';
import { copyText } from '../clipboard';
import { clockLabel, splitNotes, splitUserQuote, withNotes } from '../timeline';
import { buildEntityLinkIndex, type EntityLinkItem } from '../markdown-links';
import { EntityMarkdown, type EntityTarget } from './EntityMarkdown';
import { LoopCycleIcon } from './LoopCycleIcon';
import type { DraftNote } from './Composer';
import { MessageMore, PointMessageMenu, SelectMessage, useMessageGestures, type MessageAction } from './MessageActions';
import { SentNotes } from './NoteMarks';
import type { Api, StewardLedgerItem, StewardLedgerPhase, StewardLedgerSnapshot, StewardSessionFindHit, StewardSessionsFindResult, StewardSurfaceSnapshot } from '../api';
import { editMemberMention, memberMentions, mentionAt } from '../mentions';
import { IconCheck, IconClose, IconCopy, IconQuote, IconRead, IconSend, IconShieldAlert, IconStop } from './icons';
import {
  EscalationReceiptBar,
  groupStewardMessages,
  isBackgroundStewardMessage,
  partitionStewardSurfaceCards,
  StewardInlineCards,
  type EscalationResolvedReceipt,
} from './StewardInlineCards';
import { readManagerRuntimeProfile, saveManagerRuntimeProfile, type ManagerRuntimeProfile } from '../loopx/executor-model';
import { getLoopxHostId } from '../loopx/host-url';
import { useStewardSurface, type StewardBoardLaneId, type StewardBoardModel } from '../loopx/steward-board';
import { formatScopeFolderTail, redactRawPathsInText } from '../loopx/scope-paths';
import { StewardWorkSteps } from './StewardWorkSteps';
import { storedTurnWork } from './StoredTurnWork';
import {
  applyManagerEvent, applyOlderManagerHistoryPage, buildManagerTurnEventsPath,
  classifyHostToolGate, hasPendingGoalReturns, interruptManagerTurn, loadOlderManagerHistory, managerCardMessages, openGoalStewardSession, openManagerSession,
  readManagerCapabilities, readManagerSessionSnapshot, reconcileManagerSnapshot, refreshManagerTail,
  selectUnconfiguredStewardAutoRecovery, sendManagerTurn,
  managerAdapterBlock, streamManagerEvents, switchManagerAgent,
  ManagerError, TRUSTED_OWNER_ENDPOINTS,
  type ManagerActiveTurn, type ManagerCapabilities, type ManagerErrorGate, type ManagerEvent,
  type ManagerHistoryGap, type ManagerHistoryPage, type ManagerSessionSnapshot,
  type ManagerDelegation, type ManagerMessage, type ManagerTurn,
} from '../loopx/manager';
import type { LoopxStatusFailure } from '../loopx/status';

export interface StewardWaitingItem {
  goalId: string;
  title: string;
  summary: string | null;
  threadId: string | null;
}

/** The questions the greeting offers: one tap starts the steward on them. */
const GREETING_ASKS = () => [
  t('loopx.stewardAsk.status'),
  t('loopx.stewardAsk.risks'),
  t('loopx.stewardAsk.push'),
];

function folderTail(cwd: string): string {
  return formatScopeFolderTail(cwd) || cwd;
}

const FOREGROUND_SYNC_THROTTLE_MS = 1000;
function atTail(box: HTMLDivElement | null) {
  return !box || box.scrollHeight - box.scrollTop - box.clientHeight <= 4;
}
const SUPPORTS_FIELD_SIZING =
  typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('field-sizing', 'content');

function Delegations({ message, inGoal }: { message: ManagerMessage; inGoal: boolean }) {
  if (!message.delegations?.length) return null;
  return <ul className="steward-delegations" aria-label={t('loopx.delegation.title')}>
    {message.delegations.map(item => (
      <li key={item.requestId}>
        <div><strong>{!inGoal && <span>{item.goalId} / </span>}{item.agentId}</strong>
          {item.purpose && <span>{redactRawPathsInText(item.purpose)}</span>}</div>
        <span className="steward-delegation-status">{t(`loopx.delegation.${delegationState(item)}`)}</span>
      </li>
    ))}
  </ul>;
}

/** Return the original user text for the exact failing turn, excluding background rounds and image turns. */
export function retryTextForTurn(
  messages: readonly ManagerMessage[] | null | undefined,
  turnId: string | null | undefined,
): string | null {
  if (!messages || !turnId) return null;
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]!;
    if (m.role !== 'user' || m.turnId !== turnId) continue;
    if (m.hasAttachments || (m.images && m.images.length > 0)) return null;
    if (isBackgroundStewardMessage(m)) return null;
    return m.text.trim() ? m.text : null;
  }
  return null;
}

function sameManagerMessages(a: readonly ManagerMessage[] | null, b: readonly ManagerMessage[]): boolean {
  if (!a || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    const left = a[i]!;
    const right = b[i]!;
    if (
      left.id !== right.id ||
      left.role !== right.role ||
      left.text !== right.text ||
      left.turnId !== right.turnId ||
      left.createdAt !== right.createdAt ||
      left.errorCode !== right.errorCode ||
      left.hasAttachments !== right.hasAttachments ||
      left.gate?.kind !== right.gate?.kind ||
      left.gate?.summary !== right.gate?.summary ||
      left.gate?.nextAction !== right.gate?.nextAction ||
      JSON.stringify(left.delegations) !== JSON.stringify(right.delegations)
    ) {
      return false;
    }
  }
  return true;
}

function phaseLabel(phase: StewardLedgerPhase): string {
  switch (phase) {
    case 'running':
      return t('loopx.stewardMentionPhase.running');
    case 'needs_user':
      return t('loopx.stewardMentionPhase.needs_user');
    case 'blocked':
      return t('loopx.stewardMentionPhase.blocked');
    case 'done_recent':
      return t('loopx.stewardMentionPhase.done_recent');
    default:
      return t('loopx.stewardMentionPhase.idle_open');
  }
}

function StewardMessageActions({
  text,
  createdAt,
  onQuote,
  moreActions,
}: {
  text: string;
  createdAt: string | null;
  onQuote: (snippet: string) => void;
  moreActions: MessageAction[];
}) {
  const [copyState, setCopyState] = useState<'idle' | 'done' | 'failed'>('idle');
  useEffect(() => {
    if (copyState === 'idle') return;
    const timer = setTimeout(() => setCopyState('idle'), 1600);
    return () => clearTimeout(timer);
  }, [copyState]);
  const copyLabel = t('view.copyAnswer');
  const timeText = createdAt ? clockLabel(createdAt) : '';
  return (
    <div className="row message-actions steward-message-actions">
      <button
        type="button"
        className="quiet-btn"
        aria-label={copyLabel}
        title={copyState === 'failed' ? t('view.copyFailed') : copyState === 'done' ? t('common.copied') : copyLabel}
        onClick={async () => setCopyState((await copyText(text)) ? 'done' : 'failed')}
      >
        {copyState === 'done' ? <IconCheck size={15} /> : <IconCopy size={15} />}
      </button>
      <button
        type="button"
        className="quiet-btn"
        aria-label={t('references.quote')}
        title={t('references.quote')}
        onClick={() => onQuote(text)}
      >
        <IconQuote size={15} />
      </button>
      <MessageMore actions={moreActions} />
      {timeText && createdAt ? (
        <time className="message-time" dateTime={createdAt} title={new Date(createdAt).toLocaleString()}>
          {timeText}
        </time>
      ) : null}
    </div>
  );
}

/** Keep unsent text, references and retry identity together when a directory read hides the sender. */
export function useStewardDraft(token: string | undefined, initialDraft = '') {
  const [draft, setDraft] = useState(initialDraft);
  const [notes, setNotes] = useState<DraftNote[]>([]);
  const noteSeqRef = useRef(0);
  const unconfirmedPost = useRef<{ sessionId: string; message: string; clientTurnId: string } | null>(null);
  const owner = useRef(token);
  useLayoutEffect(() => {
    if (owner.current === token) return;
    owner.current = token;
    unconfirmedPost.current = null;
    setDraft('');
    setNotes([]);
  }, [token]);
  return { draft, setDraft, notes, setNotes, noteSeqRef, unconfirmedPost };
}

/**
 * The steward conversation: the Python manager's own session, spoken to through the proxy. The page
 * is the chat, drawn with the thread's own parts — the person's words as user rows, the steward's
 * answers as assistant rows in the thread's markdown, the composer as the app's composer shell with
 * its send and stop buttons. An empty history opens on a centered question with one-tap asks.
 */
export function StewardConversation({
  goalScope,
  onDelegationsObserved,
  editor: { draft, setDraft, notes, setNotes, noteSeqRef, unconfirmedPost },
  token,
  hostId,
  failure,
  deferSessionOpen = false,
  onOpened,
  api,
  ledger,
  ledgerCapture = true,
  surface: controlledSurface,
  onRefreshSurface,
  onPeekSession,
  waitingGoals = [],
  entities,
  onOpenEntity,
  onOpenGoal,
  onOpenThread,
  onOpenSettings,
  configuredRuntimeProfile,
  onRuntimeSaved,
  onRuntimeObserved,
  runtimeRefreshKey,
  noteTargetKey,
  note,
  onNoteConsumed,
  onNotesChange,
}: {
  token: string | undefined;
  hostId?: string | null;
  failure: LoopxStatusFailure | null;
  editor: ReturnType<typeof useStewardDraft>;
  onDelegationsObserved?: (delegations: ManagerDelegation[]) => void;
  goalScope?: { goalId: string; registeredAgents?: readonly string[] };
  deferSessionOpen?: boolean;
  onOpened?: () => void;
  api?: Api;
  ledger?: StewardLedgerSnapshot | null;
  ledgerCapture?: boolean;
  surface?: StewardSurfaceSnapshot | null;
  onRefreshSurface?: () => void;
  boardModel?: StewardBoardModel | null;
  onOpenBoard?: (lane?: StewardBoardLaneId) => void;
  boardOpen?: boolean;
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  waitingGoals?: StewardWaitingItem[];
  entities?: readonly EntityLinkItem[];
  onOpenEntity?: (target: EntityTarget) => void;
  stewardGoalId?: string | null;
  stewardMonitorCount?: number;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread?: (threadId: string) => void;
  onOpenSettings?: () => void;
  configuredRuntimeProfile?: ManagerRuntimeProfile | null;
  onRuntimeSaved?: (profile: ManagerRuntimeProfile, configuredEndpoint?: string | null) => void;
  onRuntimeObserved?: (state: { configuredProfile: ManagerRuntimeProfile | null; adapterKind: string | null }) => void;
  runtimeRefreshKey?: number;
  onOpenGoalsOverview?: () => void;
  noteTargetKey?: string;
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  onNotesChange?: (notes: DraftNote[]) => void;
}) {
  const narrow = useIsNarrow();
  const isTouch = useIsTouch();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ManagerMessage[] | null>(() => deferSessionOpen ? [] : null);
  const relay = useRef(onDelegationsObserved);
  relay.current = onDelegationsObserved;
  useEffect(() => {
    if (!relay.current || !messages) return;
    const seen = new Map<string, ManagerDelegation>();
    for (const message of messages) {
      for (const item of message.delegations ?? []) seen.set(JSON.stringify([item.goalId, item.requestId]), item);
    }
    if (seen.size) relay.current([...seen.values()]);
  }, [messages]);
  const [error, setError] = useState<string | null>(null);
  const [capabilities, setCapabilities] = useState<ManagerCapabilities | null>(null);
  const [switchingAgent, setSwitchingAgent] = useState<string | null>(null);
  const [runtimeState, setRuntimeState] = useState<{
    configuredProfile: ManagerRuntimeProfile | null;
    sessionProfile: ManagerRuntimeProfile | null;
    adapterKind: string | null;
  }>({
    configuredProfile: null,
    sessionProfile: null,
    adapterKind: null,
  });
  const [gateCardState, setGateCardState] = useState<Record<string, {
    busy?: boolean;
    switchedTrusted?: boolean;
    notice?: string | null;
    error?: string | null;
  }>>({});
  const runtimeObservedRef = useRef(onRuntimeObserved);
  runtimeObservedRef.current = onRuntimeObserved;
  const lastObservedRuntimeRef = useRef<{
    configuredProfile: ManagerRuntimeProfile | null;
    adapterKind: string | null;
  }>({
    configuredProfile: null,
    adapterKind: null,
  });
  const recordRuntime = React.useCallback((next: {
    configuredProfile?: ManagerRuntimeProfile | null;
    sessionProfile?: ManagerRuntimeProfile | null;
    adapterKind?: string | null;
  }) => {
    setRuntimeState(prev => {
      const merged = {
        configuredProfile: next.configuredProfile !== undefined ? next.configuredProfile : prev.configuredProfile,
        sessionProfile: next.sessionProfile !== undefined ? next.sessionProfile : prev.sessionProfile,
        adapterKind: next.adapterKind !== undefined ? next.adapterKind : prev.adapterKind,
      };
      if (
        merged.configuredProfile === prev.configuredProfile
        && merged.sessionProfile === prev.sessionProfile
        && merged.adapterKind === prev.adapterKind
      ) {
        return prev;
      }
      return merged;
    });
  }, []);
  useEffect(() => {
    const prev = lastObservedRuntimeRef.current;
    if (
      prev.configuredProfile === runtimeState.configuredProfile
      && prev.adapterKind === runtimeState.adapterKind
    ) {
      return;
    }
    lastObservedRuntimeRef.current = {
      configuredProfile: runtimeState.configuredProfile,
      adapterKind: runtimeState.adapterKind,
    };
    runtimeObservedRef.current?.({
      configuredProfile: runtimeState.configuredProfile,
      adapterKind: runtimeState.adapterKind,
    });
  }, [runtimeState.configuredProfile, runtimeState.adapterKind]);
  useEffect(() => {
    if (!configuredRuntimeProfile) return;
    setRuntimeState(prev => (
      prev.configuredProfile === configuredRuntimeProfile
        ? prev
        : { ...prev, configuredProfile: configuredRuntimeProfile }
    ));
  }, [configuredRuntimeProfile]);
  useEffect(() => {
    setGateCardState({});
  }, [hostId]);
  const switchToTrustedOwner = async () => {
    const activeHostId = hostId === undefined ? getLoopxHostId() : hostId;
    if (getLoopxHostId() !== activeHostId) throw new Error(t('loopx.bridge.modelStale'));
    const current = await readManagerRuntimeProfile(token, activeHostId);
    if (getLoopxHostId() !== activeHostId) throw new Error(t('loopx.bridge.modelStale'));
    if (current.configuredEndpoint && !TRUSTED_OWNER_ENDPOINTS.has(current.configuredEndpoint)) {
      throw new Error(t('loopx.stewardRuntime.unsupportedEndpoint', current.configuredEndpoint));
    }
    const saved = await saveManagerRuntimeProfile(token, current, 'trusted_owner');
    if (getLoopxHostId() !== activeHostId) return null;
    return saved;
  };
  const [turn, setTurn] = useState<ManagerTurn | null>(null);
  const notesRef = useRef<DraftNote[]>([]);
  notesRef.current = notes;
  const consumedNoteRef = useRef<number | null>(null);
  const onNotesChangeRef = useRef(onNotesChange);
  onNotesChangeRef.current = onNotesChange;
  const [selectionSheetText, setSelectionSheetText] = useState<string | null>(null);
  const [contextMenu, setContextMenu] = useState<{ text: string; x: number; y: number; nonce: number } | null>(null);
  const [mentionRange, setMentionRange] = useState<{ start: number; end: number; query: string } | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerQuery, setPickerQuery] = useState('');
  const [mentionHits, setMentionHits] = useState<StewardSessionFindHit[]>([]);
  const [mentionSourceHealth, setMentionSourceHealth] = useState<StewardSessionsFindResult['sourceHealth'] | null>(null);
  const [mentionFailed, setMentionFailed] = useState(false);
  const [mentionLoading, setMentionLoading] = useState(false);
  const [mentionIndex, setMentionIndex] = useState(0);
  const mentionId = useId();
  const mentionListRef = useRef<HTMLDivElement>(null);
  const composerAnchorRef = useRef<HTMLDivElement | null>(null);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [focused, setFocused] = useState(false);
  const pressing = useRef(false);
  const leaving = useRef<(() => void) | null>(null);
  const boxPress = useRef<number | null>(null);
  const ownsTarget = (target: EventTarget | null) =>
    typeof Node !== 'undefined' && target instanceof Node && Boolean(boxRef.current?.contains?.(target) || composerAnchorRef.current?.contains?.(target));
  const endBoxPress = () => {
    if (boxPress.current === null) return;
    globalThis.clearTimeout(boxPress.current);
    boxPress.current = null;
  };
  const leave = () => {
    leaving.current?.();
    if (!pressing.current) return setFocused(false);
    const off = () => {
      if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
        document.removeEventListener('pointerup', fold, true);
        document.removeEventListener('pointercancel', fold, true);
      }
    };
    const fold = () => {
      off();
      const timer = globalThis.setTimeout(() => { leaving.current = null; setFocused(false); }, 0);
      leaving.current = () => globalThis.clearTimeout(timer);
    };
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('pointerup', fold, true);
      document.addEventListener('pointercancel', fold, true);
      leaving.current = off;
    } else {
      setFocused(false);
    }
  };
  useEffect(() => {
    if (typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
    const down = (e: PointerEvent) => {
      pressing.current = true;
      if (typeof Node !== 'undefined' && e.target instanceof Node && !ownsTarget(e.target)) {
        endBoxPress();
        if (!ownsTarget(document.activeElement)) leave();
      }
    };
    const up = () => {
      pressing.current = false;
      if (boxPress.current !== null) {
        globalThis.clearTimeout(boxPress.current);
        boxPress.current = globalThis.setTimeout(endBoxPress, 1000) as unknown as number;
      }
    };
    document.addEventListener('pointerdown', down, true);
    document.addEventListener('pointerup', up);
    document.addEventListener('pointercancel', up);
    return () => {
      if (typeof document.removeEventListener === 'function') {
        document.removeEventListener('pointerdown', down, true);
        document.removeEventListener('pointerup', up);
        document.removeEventListener('pointercancel', up);
      }
      leaving.current?.();
      endBoxPress();
    };
  }, []);
  const local = useStewardSurface(api ?? null, controlledSurface === undefined && !onRefreshSurface, 0);
  const surface = controlledSurface === undefined ? local.surface : controlledSurface;
  const refreshSurface = onRefreshSurface ?? local.reload;
  const [escalationReceipts, setEscalationReceipts] = useState<EscalationResolvedReceipt[]>([]);
  const [historyPage, setHistoryPage] = useState<ManagerHistoryPage | null>(null);
  const historyPageRef = useRef<ManagerHistoryPage | null>(null);
  const historyGapRef = useRef<ManagerHistoryGap | null>(null);
  const updateHistoryPage = React.useCallback((next: ManagerHistoryPage | null) => {
    historyPageRef.current = next;
    setHistoryPage(next);
  }, []);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [loadOlderError, setLoadOlderError] = useState<string | null>(null);
  const olderAbortRef = useRef<AbortController | null>(null);
  const expandedOlderRef = useRef(false);
  const suppressNextBottomScrollRef = useRef(false);
  const previousEnd = useRef<{ sessionId: string | null; top: number } | null>(null);
  const pendingScrollRestoreRef = useRef<{ scrollHeight: number; scrollTop: number } | null>(null);
  const [sessionOpening, setSessionOpening] = useState(false);
  const openingSession = useRef<AbortController | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    setSessionOpening(false);
    return () => { openingSession.current?.abort(); openingSession.current = null; };
  }, [token]);
  const canLookupSessions = Boolean(!goalScope && api && ledgerCapture !== false);
  const mentionActive = canLookupSessions && (mentionRange !== null || pickerOpen);
  const hasComposerContent = draft.trim() !== '' || notes.length > 0;
  const collapsed = narrow && !hasComposerContent && !focused && !mentionActive;
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el || !el.style) return;
    if (SUPPORTS_FIELD_SIZING || collapsed || !draft) {
      el.style.height = '';
      return;
    }
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight || 24, 200)}px`;
  }, [draft, collapsed]);
  const sessionRef = useRef<string | null>(null);
  const selectedAgentRef = useRef<string | undefined>(undefined);
  const goalId = goalScope?.goalId;
  const openSession = (signal?: AbortSignal) => goalScope
    ? openGoalStewardSession(token, goalScope.goalId, signal)
    : openManagerSession(token, signal, selectedAgentRef.current);
  const messagesStateRef = useRef<ManagerMessage[] | null>(messages);
  messagesStateRef.current = messages;
  const turnRef = useRef<ManagerTurn | null>(null);
  const attemptRef = useRef(0);
  const cursorRef = useRef<string>('');
  const sendAbort = useRef<AbortController | null>(null);
  const streamAbort = useRef<AbortController | null>(null);
  const foregroundSyncAbort = useRef<AbortController | null>(null);
  const lastForegroundSyncAt = useRef(0);
  const tail = useRef<{ id: string; marker?: string; checked: number }>();
  const rememberTail = (id: string, marker?: string) => { tail.current = { id, marker, checked: Date.now() }; };
  const attachActiveTurnRef = useRef<(id: string, activeTurn: ManagerActiveTurn) => void>(() => undefined);
  const scrollAnchor = useRef<HTMLDivElement | null>(null);
  const messagesRef = useRef<HTMLDivElement>(null);
  const composerSlotRef = useRef<HTMLDivElement>(null);

  const updateNotes = React.useCallback((next: DraftNote[]) => {
    notesRef.current = next;
    setNotes(next);
    onNotesChangeRef.current?.(next);
  }, []);

  const addLocalNote = React.useCallback((quote: string, comment = '') => {
    const trimmedQuote = quote.trim();
    if (!trimmedQuote) return;
    unconfirmedPost.current = null;
    const id = `steward-note-${Date.now()}-${++noteSeqRef.current}`;
    updateNotes([...notesRef.current, { id, quote: trimmedQuote, comment }]);
    textareaRef.current?.focus?.();
  }, [updateNotes]);

  const removeNote = React.useCallback((id: string) => {
    unconfirmedPost.current = null;
    updateNotes(notesRef.current.filter(item => item.id !== id));
  }, [updateNotes]);

  useEffect(() => () => onNotesChangeRef.current?.([]), []);

  useEffect(() => {
    if (!note || consumedNoteRef.current === note.nonce) return;
    consumedNoteRef.current = note.nonce;
    unconfirmedPost.current = null;
    const incoming: DraftNote = {
      id: note.id,
      quote: note.quote,
      comment: note.comment,
      ...(note.file ? { file: note.file } : {}),
      ...(note.source ? { source: note.source } : {}),
      ...(note.reference ? { reference: note.reference } : {}),
    };
    updateNotes([...notesRef.current.filter(item => item.id !== incoming.id), incoming]);
    onNoteConsumed?.(note.id);
    textareaRef.current?.focus?.();
  }, [note, onNoteConsumed, updateNotes]);

  turnRef.current = turn;
  /** Sets the live turn and its ref together, so code that runs before the next render sees it. */
  const showTurn = React.useCallback((next: ManagerTurn | null) => { turnRef.current = next; setTurn(next); }, []);
  const busy = sessionOpening || turn?.state === 'sending' || turn?.state === 'streaming' || turn?.state === 'stopping';
  const stoppable = turn?.state === 'streaming' || turn?.state === 'stopping';

  const autoRecoveredRef = useRef(false);
  const recordOpenFailure = async (
    cause: unknown,
    signal?: AbortSignal,
    options?: { deferActiveTurnAttach?: boolean },
  ): Promise<Awaited<ReturnType<typeof openManagerSession>> | null> => {
    // A Goal open failure never changes the portfolio steward's profile or endpoint.
    if (goalScope) {
      setError(t('loopx.goalSteward.unavailable'));
      return null;
    }
    setError(managerErrorText(cause, null));
    const failedAgent = (cause instanceof ManagerError && (cause.code === 'agent_endpoint_unavailable' || cause.code === 'manager_runtime_endpoint_unsupported'))
      ? parseUnavailableEndpoint(cause)?.agentId ?? null
      : null;
    let caps: ManagerCapabilities | null = null;
    try {
      caps = await readManagerCapabilities(token, failedAgent, signal);
    } catch {
      return null;
    }
    if (signal?.aborted || !caps) return null;
    const autoTarget = !autoRecoveredRef.current
      ? selectUnconfiguredStewardAutoRecovery(cause, caps, selectedAgentRef.current)
      : null;
    if (autoTarget) {
      autoRecoveredRef.current = true;
      setError(null);
      setCapabilities(null);
      try {
        const opened = await openManagerSession(token, signal, autoTarget.agentId);
        if (signal?.aborted) return null;
        selectedAgentRef.current = autoTarget.agentId;
        sessionRef.current = opened.sessionId;
        rememberTail(opened.sessionId, opened.managerTail);
        openedFor.current = token;
        expandedOlderRef.current = false;
        historyGapRef.current = null;
        setSessionId(opened.sessionId);
        setMessages(opened.messages);
        recordRuntime({
          sessionProfile: opened.managerRuntime?.runtimeProfile ?? null,
          adapterKind: opened.adapterKind ?? null,
        });
        updateHistoryPage(opened.historyPage);
        setLoadOlderError(null);
        if (opened.activeTurn && !options?.deferActiveTurnAttach) {
          attachActiveTurnRef.current(opened.sessionId, opened.activeTurn);
        }
        return opened;
      } catch (retryCause) {
        if (signal?.aborted) return null;
        setCapabilities(caps);
        setError(managerErrorText(retryCause, caps));
        return null;
      }
    }
    setCapabilities(caps);
    if (caps.runtimeProfile) recordRuntime({ configuredProfile: caps.runtimeProfile });
    setError(managerErrorText(cause, caps));
    return null;
  };

  const [openRetry, setOpenRetry] = useState(0);
  const openedFor = useRef<string | undefined | null>(null);
  const sessionOwner = useRef(token);
  const coreDown = failure !== null;
  useEffect(() => {
    // Opened once per token. A core that was down when the page opened is retried once it is back;
    // a later status refresh does not open another session over the one already open.
    if (sessionOwner.current !== token) {
      sessionOwner.current = token;
      attemptRef.current++;
      sendAbort.current?.abort();
      streamAbort.current?.abort();
      foregroundSyncAbort.current?.abort();
      foregroundSyncAbort.current = null;
      olderAbortRef.current?.abort();
      olderAbortRef.current = null;
      expandedOlderRef.current = false;
      historyGapRef.current = null;
      lastForegroundSyncAt.current = 0;
      sessionRef.current = null;
      tail.current = undefined;
      openedFor.current = null;
      setSessionId(null);
      updateHistoryPage(null);
      setLoadingOlder(false);
      setLoadOlderError(null);
      selectedAgentRef.current = undefined;
      autoRecoveredRef.current = false;
      setRuntimeState({ configuredProfile: null, sessionProfile: null, adapterKind: null });
      setGateCardState({});
      updateNotes([]); setSelectionSheetText(null); setContextMenu(null); setError(null); setCapabilities(null);
      setMessages(deferSessionOpen ? [] : null);
      showTurn(null);
    }
    if (deferSessionOpen) {
      if (!sessionRef.current && !turnRef.current) setMessages(current => current === null ? [] : current);
      return;
    }
    if (openingSession.current || coreDown || (sessionRef.current && openedFor.current === token)) return;
    let alive = true;
    const controller = new AbortController();
    setError(null);
    setCapabilities(null);
    if (!sessionRef.current) setMessages(null);
    openSession(controller.signal)
      .then((opened) => {
        if (!alive) return;
        const { sessionId: id, messages: history, activeTurn, historyPage: page, managerTail } = opened;
        sessionRef.current = id;
        rememberTail(id, managerTail);
        openedFor.current = token;
        expandedOlderRef.current = false;
        historyGapRef.current = null;
        setSessionId(id);
        setMessages(history);
        recordRuntime({
          sessionProfile: opened.managerRuntime?.runtimeProfile ?? null,
          adapterKind: opened.adapterKind ?? null,
        });
        updateHistoryPage(page);
        setLoadOlderError(null);
        if (activeTurn) attachActiveTurnRef.current(id, activeTurn);
      })
      .catch(cause => {
        if (!alive || controller.signal.aborted) return;
        void recordOpenFailure(cause, controller.signal);
      })
      .finally(() => { if (alive) onOpened?.(); });
    return () => { alive = false; controller.abort(); };
    // A core outage after the session opened surfaces in the send path.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, coreDown, deferSessionOpen, openRetry]);

  const composerUnavailable = coreDown || Boolean(error && !sessionId);
  const measureComposerClearance = () => {
    if (typeof document === 'undefined' || !messagesRef.current || !composerSlotRef.current) return;
    const top = composerSlotRef.current.getBoundingClientRect().top;
    // Keep readable content above the 20px fade, matching regular chat's 24px bottom clearance.
    const clearance = messagesRef.current.getBoundingClientRect().bottom - top + 24;
    messagesRef.current.style.setProperty('--steward-composer-clearance', `${Math.max(0, clearance)}px`);
  };
  const { streamCards } = partitionStewardSurfaceCards(surface?.inlineCards ?? [], sessionId);
  const streamCardCount = streamCards.length;
  useLayoutEffect(() => {
    const restore = pendingScrollRestoreRef.current;
    const container = messagesRef.current;
    if (!restore || !container) return;
    pendingScrollRestoreRef.current = null;
    const delta = container.scrollHeight - restore.scrollHeight;
    if (delta > 0) container.scrollTop = restore.scrollTop + delta;
  }, [messages?.length]);
  // A stored turn can expand independently of the live answer. Its old bottom
  // is no longer a signal to follow the next delta, even without a scroll event.
  const recordScrollEnd = React.useCallback(() => {
    const container = messagesRef.current;
    if (!container) return 0;
    const top = Math.max(0, container.scrollHeight - container.clientHeight);
    previousEnd.current = { sessionId, top };
    return top;
  }, [sessionId]);
  useLayoutEffect(() => {
    measureComposerClearance();
    const container = messagesRef.current;
    if (!container) return;
    const prior = previousEnd.current;
    const top = recordScrollEnd();
    if (suppressNextBottomScrollRef.current) {
      suppressNextBottomScrollRef.current = false;
      return;
    }
    if (prior?.sessionId === sessionId && container.scrollTop < Math.min(prior.top, top) - 4) return;
    scrollAnchor.current?.scrollIntoView({ block: 'end' });
  }, [sessionId, messages?.length, messages?.at(-1)?.id, turn?.state, turn?.steps.length, turn?.workSteps?.length, turn?.answer, composerUnavailable, streamCardCount, recordScrollEnd]);
  useEffect(() => {
    measureComposerClearance();
  }, [collapsed, notes.length, draft]);
  useEffect(() => {
    if (typeof ResizeObserver !== 'function' || !composerSlotRef.current) return;
    const observer = new ResizeObserver(() => {
      const messages = messagesRef.current;
      if (!messages) return;
      const clearance = parseFloat(messages.style.getPropertyValue('--steward-composer-clearance')) || 0;
      const atEnd = atTail(messages);
      const answerBottom = scrollAnchor.current?.getBoundingClientRect().bottom;
      const followingAnswer = answerBottom !== undefined && Math.abs(answerBottom - (messages.getBoundingClientRect().bottom - clearance)) <= 4;
      measureComposerClearance();
      if (atEnd) messages.scrollTop = messages.scrollHeight;
      else if (followingAnswer) scrollAnchor.current?.scrollIntoView({ block: 'end' });
    });
    observer.observe(composerSlotRef.current, { box: 'border-box' });
    return () => observer.disconnect();
  }, [composerUnavailable]);

  useEffect(() => () => {
    attemptRef.current++;
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    foregroundSyncAbort.current?.abort();
    olderAbortRef.current?.abort();
  }, []);

  const adoptTail = React.useCallback((id: string, snapshot: ManagerSessionSnapshot, settled = false) => {
    rememberTail(id, snapshot.managerTail);
    if (snapshot.managerRuntime || snapshot.adapterKind !== undefined) {
      recordRuntime({
        ...(snapshot.managerRuntime ? { sessionProfile: snapshot.managerRuntime.runtimeProfile } : {}),
        ...(snapshot.adapterKind !== undefined ? { adapterKind: snapshot.adapterKind } : {}),
      });
    }
    const reconciled = reconcileManagerSnapshot({
      existing: messagesStateRef.current,
      currentHistoryPage: historyPageRef.current,
      gap: historyGapRef.current,
      expandedOlder: expandedOlderRef.current,
      snapshotMessages: snapshot.messages,
      snapshotHistoryPage: snapshot.historyPage,
    });
    expandedOlderRef.current = reconciled.expandedOlder;
    historyGapRef.current = reconciled.gap;
    const changed = settled || !sameManagerMessages(messagesStateRef.current, reconciled.messages);
    const pageChanged = settled || historyPageRef.current?.prevCursor !== reconciled.historyPage?.prevCursor
      || historyPageRef.current?.offset !== reconciled.historyPage?.offset
      || historyPageRef.current?.total !== reconciled.historyPage?.total;
    if (changed) {
      // A rolling page removes the first row. Capture the reader's intent
      // before browser scroll anchoring moves the viewport up.
      if (atTail(messagesRef.current)) previousEnd.current = null;
      setMessages(reconciled.messages);
    }
    if (pageChanged) updateHistoryPage(reconciled.historyPage);
    if (settled || (!snapshot.activeTurn && turnRef.current?.state === 'idle' && (changed || pageChanged))) showTurn(null);
    return changed;
  }, [recordRuntime, showTurn, updateHistoryPage]);

  const syncOnForeground = React.useCallback((passive = false) => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    if (coreDown || openingSession.current) return;
    const id = sessionRef.current;
    if (!id) return;
    const active = turnRef.current;
    if (active && active.state !== 'idle') return;
    if (foregroundSyncAbort.current) return;
    const now = Date.now();
    if (now - lastForegroundSyncAt.current < FOREGROUND_SYNC_THROTTLE_MS) return;
    const prior = tail.current;
    if (passive) {
      if (goalId || prior?.id !== id || !atTail(messagesRef.current)) return;
      // A paged Core without conditional reads gets a slower bounded refresh.
      if (!prior.marker && !historyPageRef.current) return;
      if (now - prior.checked < (prior.marker ? 3500 : 30_000)) return;
      prior.checked = now;
    }
    lastForegroundSyncAt.current = now;
    const controller = new AbortController();
    foregroundSyncAbort.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    const read = passive ? refreshManagerTail(token, id, signal, prior?.marker)
      : readManagerSessionSnapshot(token, id, signal, { goalId });
    void read
      .then(snapshot => {
        if (!snapshot || signal.aborted || sessionRef.current !== id) return;
        if (passive && (document.visibilityState !== 'visible' || !atTail(messagesRef.current))) return;
        const currentTurn = turnRef.current;
        if (currentTurn && currentTurn.state !== 'idle') return;
        if (adoptTail(id, snapshot) && !passive) refreshSurface();
        if (snapshot.activeTurn) {
          attachActiveTurnRef.current(id, snapshot.activeTurn);
        }
      })
      .catch(() => undefined)
      .finally(() => {
        if (foregroundSyncAbort.current === controller) foregroundSyncAbort.current = null;
      });
  }, [token, goalId, coreDown, refreshSurface, adoptTail]);

  // Reuse settled board refreshes while the global steward stays open. A
  // refreshed card is a wake-up only; the original session owns the transcript.
  useEffect(() => {
    if (surface && !goalScope && !deferSessionOpen && !loadingOlder
      && typeof document !== 'undefined' && document.visibilityState === 'visible') syncOnForeground(true);
  }, [surface, goalScope, deferSessionOpen, loadingOlder, syncOnForeground]);

  // The shared Goal directory supplies a fresh snapshot on its existing cadence.
  // Reuse the visible-session read and its in-flight guards, never open a turn.
  useEffect(() => {
    if (goalScope && hasPendingGoalReturns(messagesStateRef.current, goalScope.goalId)) syncOnForeground();
  }, [goalScope, syncOnForeground]);

  useEffect(() => {
    if (typeof document === 'undefined' && typeof window === 'undefined') return;
    const onFocus = () => syncOnForeground();
    const onVisibility = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
        syncOnForeground();
      }
    };
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', onVisibility);
    }
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('focus', onFocus);
    }
    return () => {
      foregroundSyncAbort.current?.abort();
      foregroundSyncAbort.current = null;
      if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
        document.removeEventListener('visibilitychange', onVisibility);
      }
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('focus', onFocus);
      }
    };
  }, [syncOnForeground]);

  // The Goal uses its registered members in place. Session search belongs to the global steward.
  const members = goalScope?.registeredAgents ?? [];
  const selectedMembers = goalScope ? memberMentions(draft) : null;
  const matches = mentionRange ? members.filter(id => id.toLowerCase().startsWith(mentionRange.query.toLowerCase())) : [];
  const chooseMember = (agent: string) => {
    const next = editMemberMention(draft, agent, matches.length ? mentionRange : null);
    unconfirmedPost.current = null;
    setDraft(next.text);
    setMentionRange(null);
    textareaRef.current?.focus();
    requestAnimationFrame(() => textareaRef.current?.setSelectionRange(next.caret, next.caret));
  };

  const activeMentionQuery = mentionRange ? mentionRange.query : pickerQuery;
  const activeMentionId = mentionActive && mentionHits[mentionIndex] ? `${mentionId}-${mentionIndex}` : undefined;
  const closeMention = () => {
    setMentionRange(null);
    setPickerOpen(false);
    textareaRef.current?.focus({ preventScroll: true });
  };
  useEffect(() => {
    if (typeof document === 'undefined') return;
    mentionListRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [mentionIndex, mentionHits, mentionActive]);

  useEffect(() => {
    if (!canLookupSessions) {
      setMentionRange(null);
      setPickerOpen(false);
      setMentionHits([]);
      setMentionSourceHealth(null);
      setMentionFailed(false);
    }
  }, [canLookupSessions]);

  useEffect(() => {
    if (!mentionActive || !api) {
      setMentionLoading(false);
      return;
    }
    const controller = new AbortController();
    setMentionLoading(true);
    setMentionHits([]);
    api
      .stewardFindSessions(activeMentionQuery, { limit: 8 }, controller.signal)
      .then(res => {
        if (controller.signal.aborted) return;
        setMentionHits(res.hits);
        setMentionSourceHealth(res.sourceHealth ?? null);
        setMentionFailed(false);
        setMentionIndex(0);
        setMentionLoading(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setMentionHits([]);
          setMentionSourceHealth(null);
          setMentionFailed(true);
          setMentionLoading(false);
        }
      });
    return () => controller.abort();
  }, [api, mentionActive, activeMentionQuery]);

  const mentionIncomplete = mentionFailed || (
    mentionSourceHealth !== null &&
    (mentionSourceHealth.localSessions.status !== 'ok' || mentionSourceHealth.workbenchThreads.status !== 'ok')
  );

  useEffect(() => {
    if (!mentionActive || typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
    const onPointerDown = (event: PointerEvent) => {
      if (composerAnchorRef.current && typeof Node !== 'undefined' && event.target instanceof Node && !composerAnchorRef.current.contains(event.target)) {
        setMentionRange(null);
        setPickerOpen(false);
        setFocused(false);
      }
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      if (typeof document.removeEventListener === 'function') document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [mentionActive]);

  const selectMentionHit = (hit: StewardSessionFindHit) => {
    if (mentionRange) {
      const before = draft.slice(0, mentionRange.start);
      const after = draft.slice(mentionRange.end);
      const nextDraft = (before.endsWith(' ') && after.startsWith(' ')) ? `${before}${after.slice(1)}` : `${before}${after}`;
      setDraft(nextDraft.replace(/^\s+/, ''));
    }
    setMentionRange(null);
    setPickerOpen(false);
    setPickerQuery('');
    onPeekSession?.(hit.jumpTarget, hit.title);
  };

  const loadEarlierHistory = async () => {
    const id = sessionRef.current ?? sessionId;
    const cursor = historyPage?.prevCursor;
    if (!id || !cursor || loadingOlder) return;
    olderAbortRef.current?.abort();
    const controller = new AbortController();
    olderAbortRef.current = controller;
    setLoadingOlder(true);
    setLoadOlderError(null);
    try {
      const older = await loadOlderManagerHistory(token, id, cursor, controller.signal, undefined, goalId);
      if (controller.signal.aborted || sessionRef.current !== id) return;
      if (messagesRef.current) {
        pendingScrollRestoreRef.current = {
          scrollHeight: messagesRef.current.scrollHeight,
          scrollTop: messagesRef.current.scrollTop,
        };
      }
      suppressNextBottomScrollRef.current = true;
      const applied = applyOlderManagerHistoryPage({
        current: messagesStateRef.current,
        gap: historyGapRef.current,
        olderMessages: older.messages,
        olderHistoryPage: older.historyPage,
      });
      expandedOlderRef.current = applied.expandedOlder;
      historyGapRef.current = applied.gap;
      setMessages(applied.messages);
      updateHistoryPage(applied.historyPage);
    } catch (cause) {
      if (controller.signal.aborted || sessionRef.current !== id) return;
      setLoadOlderError(cause instanceof Error ? cause.message : t('loopx.stewardHistory.loadEarlierFailed'));
    } finally {
      if (olderAbortRef.current === controller) olderAbortRef.current = null;
      setLoadingOlder(false);
    }
  };

  const finishTurn = (ended: ManagerTurn | null, id: string, attempt: number) => {
    if (!ended || attemptRef.current !== attempt || sessionRef.current !== id) return;
    // The stored history is the truth; the live turn is only its preview. Read it back once.
    const stillCurrent = () => attemptRef.current === attempt && sessionRef.current === id && turnRef.current?.turnId === ended.turnId;
    readManagerSessionSnapshot(token, id, undefined, { goalId, afterTurnId: ended.turnId })
      .then(snapshot => {
        if (stillCurrent()) {
          adoptTail(id, snapshot, true);
          // The authoritative read can already contain the next external turn.
          // Its marker will intentionally suppress subsequent unchanged reads.
          const next = snapshot.activeTurn;
          if (!goalId && next && next.turnId !== ended.turnId) {
            if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
              lastForegroundSyncAt.current = 0;
            } else {
              attachActiveTurnRef.current(id, next);
            }
          }
          refreshSurface();
        }
      })
      .catch(() => {
        // The turn ended but the history did not come back; keep what streamed rather than blanking.
        if (!stillCurrent()) return;
        showTurn(ended.answer ? { ...ended, state: 'idle', steps: [], workSteps: [] } : null);
      });
  };

  const runStream = async (id: string, turnId: string, eventsPath: string, attempt: number, after = '') => {
    const ownsTurn = () => attemptRef.current === attempt && sessionRef.current === id && turnRef.current?.turnId === turnId;
    if (!ownsTurn()) return;
    cursorRef.current = after;
    for (let retry = 0; ; retry++) {
      if (!ownsTurn()) return;
      const controller = new AbortController();
      streamAbort.current = controller;
      try {
        await streamManagerEvents(token, eventsPath, {
          signal: controller.signal,
          after: cursorRef.current || undefined,
          onEvent: (event: ManagerEvent) => {
            if (!ownsTurn()) return;
            if (event.id) cursorRef.current = event.id;
            // Folded here, not in a state updater (React may defer those to the next render): when the
            // stream closes, finishTurn reads the ref before any render.
            showTurn(applyManagerEvent(turnRef.current!, event));
          },
        });
        if (!ownsTurn()) return;
        // The stream closed: the turn ended (interrupted turns close without a terminal event).
        finishTurn(turnRef.current, id, attempt);
        return;
      } catch (cause) {
        if (controller.signal.aborted || !ownsTurn()) return;
        if (retry >= 2 || cause instanceof ManagerError) {
          showTurn({ ...turnRef.current!, state: 'idle', endedAt: new Date().toISOString(), error: managerErrorText(cause) });
          return;
        }
        await new Promise(resolve => setTimeout(resolve, 700 * (retry + 1)));
      } finally {
        if (streamAbort.current === controller) streamAbort.current = null;
      }
    }
  };

  const attachActiveTurn = (id: string, activeTurn: ManagerActiveTurn) => {
    if (sessionRef.current !== id) return;
    const current = turnRef.current;
    if (current && current.state !== 'idle') return;
    const attempt = ++attemptRef.current;
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    setError(null);
    const nextState = activeTurn.status === 'interrupting' ? 'stopping' : 'streaming';
    showTurn({
      turnId: activeTurn.turnId,
      eventsPath: activeTurn.eventsPath,
      state: nextState,
      startedAt: activeTurn.startedAt ?? new Date(Date.now()).toISOString(),
      steps: [],
      answer: '',
      error: null,
    });
    void runStream(id, activeTurn.turnId, activeTurn.eventsPath, attempt);
  };
  attachActiveTurnRef.current = attachActiveTurn;

  const sendInSession = async (text: string, options?: { isRetry?: boolean }) => {
    const isRetry = options?.isRetry === true;
    const trimmed = text.trim();
    const pendingNotes = isRetry ? [] : notesRef.current;
    const body = pendingNotes.length > 0 ? withNotes(pendingNotes, trimmed) : trimmed;
    const active = turnRef.current;
    const activeBusy = active !== null && active.state !== 'idle';
    const id = sessionRef.current ?? sessionId;
    // Only a turn still sending or streaming holds the conversation. One that ended without its history
    // coming back (a dropped stream, a failed read) stays on screen but does not block the next message.
    if (!body || activeBusy || !id || failure) return;
    previousEnd.current = null;
    const attempt = ++attemptRef.current;
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    foregroundSyncAbort.current?.abort();
    foregroundSyncAbort.current = null;
    const ownsAttempt = () => attemptRef.current === attempt && (sessionRef.current ?? sessionId) === id;
    if (active) {
      if (active.answer) setMessages(current => [...(current ?? []), { id: `turn-${active.turnId}`, role: 'agent', text: active.answer, createdAt: null, turnId: active.turnId }]);
    }
    setError(null);
    const startedAtMs = Date.now();
    const localId = `local-${startedAtMs}-${attempt}`;
    const previous = unconfirmedPost.current;
    const retry = !isRetry && previous?.sessionId === id && previous.message === body ? previous : null;
    const clientTurnId = retry?.clientTurnId ?? (crypto.randomUUID?.() ?? `${startedAtMs}-${attempt}`);
    // The directory can disappear before fetch settles. Only an acknowledgement consumes the draft.
    if (!isRetry) unconfirmedPost.current = { sessionId: id, message: body, clientTurnId };
    const startedAt = new Date(startedAtMs).toISOString();
    showTurn({ turnId: clientTurnId, eventsPath: '', state: 'sending', startedAt, steps: [], answer: '', error: null });
    if (isTouch) {
      textareaRef.current?.blur?.();
      setFocused(false);
    }
    setMessages(current => [...(current ?? []), { id: localId, role: 'user', text: body, createdAt: startedAt, turnId: null }]);
    const postController = new AbortController();
    sendAbort.current = postController;
    try {
      const { turnId, eventsPath } = await sendManagerTurn(token, id, body, clientTurnId, postController.signal);
      if (!ownsAttempt()) return;
      if (!isRetry) {
        unconfirmedPost.current = null;
        setDraft('');
        updateNotes([]);
      }
      setMessages(current => current ? current.map(m => m.id === localId ? { ...m, turnId } : m) : current);
      showTurn({ turnId, eventsPath, state: 'streaming', startedAt, steps: [], answer: '', error: null });
      await runStream(id, turnId, eventsPath, attempt);
    } catch (cause) {
      if (postController.signal.aborted || !ownsAttempt()) return;
      // A definite rejection applies to this attempt, never to an earlier ambiguous POST.
      if (!isRetry && cause instanceof ManagerError && cause.status < 500 && cause.status !== 408) {
        unconfirmedPost.current = retry;
      }
      if (cause instanceof ManagerError && cause.status === 409 && typeof cause.body.active_turn_id === 'string') {
        // A turn is already running (this page or the dashboard opened it); show it instead of failing.
        // This message was not sent: it goes back to the draft for after that turn.
        setMessages(current => (current ?? []).filter(m => m.id !== localId));
        if (!isRetry) {
          setDraft(trimmed);
          updateNotes(pendingNotes);
        }
        const turnId = cause.body.active_turn_id;
        const eventsPath = buildManagerTurnEventsPath(id, turnId);
        showTurn({ turnId, eventsPath, state: 'streaming', startedAt: new Date(Date.now()).toISOString(), steps: [], answer: '', error: null });
        await runStream(id, turnId, eventsPath, attempt);
        return;
      }
      showTurn(null);
      const message = managerErrorText(cause);
      setError(message);
      setMessages(current => (current ?? []).filter(m => m.id !== localId));
      if (!isRetry) {
        setDraft(trimmed);
        updateNotes(pendingNotes);
      }
    } finally {
      if (sendAbort.current === postController) sendAbort.current = null;
    }
  };

  /** Goal-reader entry does not create a chat session until the person actually sends. */
  const send = async (text: string, options?: { isRetry?: boolean }) => {
    const isRetry = options?.isRetry === true;
    const active = turnRef.current;
    if ((!text.trim() && (isRetry || notesRef.current.length === 0)) || failure || openingSession.current || (active && active.state !== 'idle')) return;
    if (sessionRef.current ?? sessionId) { await sendInSession(text, options); return; }
    if (!deferSessionOpen) return;
    const controller = new AbortController();
    openingSession.current = controller;
    setSessionOpening(true);
    setError(null);
    try {
      let opened: Awaited<ReturnType<typeof openManagerSession>>;
      try {
        opened = await openSession(controller.signal);
      } catch (cause) {
        if (controller.signal.aborted) return;
        const recovered = await recordOpenFailure(cause, controller.signal, { deferActiveTurnAttach: true });
        if (!recovered || controller.signal.aborted) {
          if (!controller.signal.aborted && !isRetry && text.trim()) setDraft(text.trim());
          return;
        }
        opened = recovered;
      }
      if (controller.signal.aborted) return;
      sessionRef.current = opened.sessionId;
      rememberTail(opened.sessionId, opened.managerTail);
      openedFor.current = token;
      expandedOlderRef.current = false;
      historyGapRef.current = null;
      setSessionId(opened.sessionId);
      setMessages(opened.messages);
      recordRuntime({
        sessionProfile: opened.managerRuntime?.runtimeProfile ?? null,
        adapterKind: opened.adapterKind ?? null,
      });
      updateHistoryPage(opened.historyPage);
      setLoadOlderError(null);
      if (opened.activeTurn) {
        if (!isRetry && text.trim()) setDraft(text.trim());
        attachActiveTurn(opened.sessionId, opened.activeTurn);
        return;
      }
      await sendInSession(text, options);
    } finally {
      if (openingSession.current === controller) { openingSession.current = null; setSessionOpening(false); }
    }
  };

  useEffect(() => {
    if (!runtimeRefreshKey || goalScope || coreDown) return;
    const controller = new AbortController();
    void readManagerCapabilities(token, null, controller.signal).then(caps => {
      if (!controller.signal.aborted && caps?.runtimeProfile) {
        recordRuntime({ configuredProfile: caps.runtimeProfile });
      }
    });
    return () => controller.abort();
  }, [runtimeRefreshKey, token, goalScope, coreDown, recordRuntime]);

  const stop = () => {
    const current = turnRef.current;
    const id = sessionRef.current ?? sessionId;
    if (!current || !id || current.state !== 'streaming') return;
    showTurn({ ...current, state: 'stopping' });
    void interruptManagerTurn(token, id, current.turnId).catch(() => {
      // The stream closing below ends the turn even when the interrupt request itself fails.
    });
  };

  const entityIndex = useMemo(() => {
    const combined: EntityLinkItem[] = [...(entities ?? [])];
    for (const g of waitingGoals) {
      combined.push({ kind: 'goal', id: g.goalId, title: g.title });
    }
    if (surface) {
      for (const item of [...surface.inProgress, ...surface.stewardReviewing]) {
        if (item.taskId) {
          combined.push({ kind: 'task', id: item.taskId, title: item.title, threadId: item.threadId });
        } else if (item.threadId) {
          combined.push({ kind: 'thread', id: item.threadId, title: item.title });
        }
      }
    }
    return combined.length > 0 ? buildEntityLinkIndex(combined) : null;
  }, [entities, waitingGoals, surface]);

  if (failure) {
    return <div className="steward-chat-failure">
      <p role="alert">{failure.kind === 'not-connected' ? t('loopx.notConnected')
        : failure.detail === 'loopx_core_unavailable' ? t('loopx.coreDown') : t('loopx.unavailable', failure.detail)}</p>
    </div>;
  }
  if (error && !sessionId) {
    const alternatives = capabilities?.availableAlternatives ?? [];
    const isRestricted = capabilities?.runtimeProfile === 'restricted';
    return <div className="steward-chat-failure">
      <p role="alert">{error}</p>
      {isRestricted && (
        <p className="steward-chat-failure-notice">
          {t('loopx.stewardCurrentProfile', 'restricted')}
        </p>
      )}
      <div className="steward-chat-failure-actions">
        <button type="button" disabled={switchingAgent !== null} onClick={() => {
          setOpenRetry(previous => previous + 1);
        }}>{t('common.retry')}</button>
        {isRestricted && (
          <button type="button" disabled={switchingAgent !== null} onClick={() => {
            setSwitchingAgent('restore-profile');
            void switchToTrustedOwner()
              .then(saved => {
                if (!saved) return;
                recordRuntime({ configuredProfile: saved.profile });
                onRuntimeSaved?.(saved.profile, saved.configuredEndpoint);
                return readManagerCapabilities(token, null).then(caps => {
                  if (caps) {
                    setCapabilities(caps);
                    if (caps.runtimeProfile) recordRuntime({ configuredProfile: caps.runtimeProfile });
                  }
                });
              })
              .catch(cause => recordOpenFailure(cause))
              .finally(() => setSwitchingAgent(null));
          }}>{t('loopx.stewardRestoreTrustedOwner')}</button>
        )}
        {onOpenSettings && (
          <button type="button" disabled={switchingAgent !== null} onClick={onOpenSettings}>
            {t('loopx.stewardRuntime.openSettings')}
          </button>
        )}
        {alternatives.map(alt => {
          const willRestrict = !TRUSTED_OWNER_ENDPOINTS.has(alt.agentId) && capabilities?.runtimeProfile === 'trusted_owner';
          return (
            <button key={alt.agentId} type="button" disabled={switchingAgent !== null} onClick={() => {
              setSwitchingAgent(alt.agentId); setError(null); setMessages(null);
              switchManagerAgent(token, alt.agentId, capabilities)
                .then((opened) => {
                  const { sessionId: id, messages: history, activeTurn, historyPage: page, managerTail } = opened;
                  selectedAgentRef.current = alt.agentId;
                  sessionRef.current = id;
                  rememberTail(id, managerTail);
                  openedFor.current = token;
                  expandedOlderRef.current = false;
                  historyGapRef.current = null;
                  setCapabilities(null);
                  setSessionId(id);
                  setMessages(history);
                  recordRuntime({
                    ...(willRestrict ? { configuredProfile: 'restricted' as const } : {}),
                    sessionProfile: opened.managerRuntime?.runtimeProfile ?? null,
                    adapterKind: opened.adapterKind ?? null,
                  });
                  if (willRestrict) onRuntimeSaved?.('restricted');
                  updateHistoryPage(page);
                  setLoadOlderError(null);
                  if (activeTurn) attachActiveTurn(id, activeTurn);
                })
                .catch(cause => recordOpenFailure(cause))
                .finally(() => setSwitchingAgent(null));
            }}>
              {willRestrict ? t('loopx.stewardSwitchAgentRestricted', alt.displayName) : t('loopx.stewardSwitchAgent', alt.displayName)}
            </button>
          );
        })}
        {(capabilities?.adapters ?? []).filter(alt => !alternatives.some(other => other.agentId === alt.agentId)).map(alt => {
          const block = managerAdapterBlock(alt);
          if (!block) return null;
          const hint = block.kind === 'managedGoalOnly' ? t('loopx.stewardAgentManagedGoalOnly', alt.displayName)
            : block.kind === 'notInstalled' ? t('loopx.stewardAgentNotInstalled', alt.displayName, block.executable)
            : block.kind === 'needEnv' ? t('loopx.stewardAgentNeedEnv', alt.displayName, block.variable)
            : t('loopx.stewardAgentUnavailable', alt.displayName);
          return <span key={alt.agentId} className="steward-agent-state">{hint}</span>;
        })}
      </div>
    </div>;
  }

  const activeStreamProposalIds = new Set(
    streamCards
      .filter((c): c is Extract<typeof c, { kind: 'escalation_approval' }> => c.kind === 'escalation_approval')
      .map((c) => c.proposalId),
  );
  const retainedEscalationReceipts = escalationReceipts.filter(
    (r) => r.decision === 'approve' && !activeStreamProposalIds.has(r.proposalId),
  );
  const hasInlineCards = streamCards.length > 0 || retainedEscalationReceipts.length > 0;
  const empty = messages !== null && messages.length === 0 && !turn && !hasInlineCards;
  const groupedMessages = messages ? groupStewardMessages(managerCardMessages(messages)) : null;
  const effectiveRuntimeProfile = runtimeState.configuredProfile ?? runtimeState.sessionProfile;
  const anyGateBusy = Object.values(gateCardState).some(s => s.busy);
  const renderGateCard = (input: {
    cardKey: string;
    text: string;
    errorCode?: string | null;
    gate?: ManagerErrorGate | null;
    retryText?: string | null;
  }) => {
    const cardState = gateCardState[input.cardKey];
    const classified = classifyHostToolGate({
      errorCode: input.errorCode,
      gate: input.gate,
      runtimeProfile: effectiveRuntimeProfile,
      adapterKind: runtimeState.adapterKind,
    });
    const gateKind = cardState?.switchedTrusted ? 'restricted_profile' : classified;
    if (gateKind === 'none') return null;
    const title = gateKind === 'restricted_profile'
      ? t('loopx.stewardRuntime.gateRestrictedTitle')
      : gateKind === 'native_permission'
        ? t('loopx.stewardRuntime.gateNativeTitle')
        : t('loopx.stewardRuntime.gateOtherTitle');
    const hint = gateKind === 'restricted_profile'
      ? t('loopx.stewardRuntime.gateRestrictedHint')
      : gateKind === 'native_permission'
        ? t('loopx.stewardRuntime.gateNativeHint')
        : (input.gate?.nextAction ?? '');
    const showSwitchButton = gateKind === 'restricted_profile' && !goalScope && !cardState?.switchedTrusted;
    return (
      <div className="steward-gate-card" role="alert" data-gate-kind={gateKind}>
        <div className="steward-gate-head">
          <IconShieldAlert size={15} />
          <strong>{title}</strong>
        </div>
        {hint ? <p className="steward-gate-hint">{hint}</p> : null}
        <p className="steward-gate-detail">{input.text}</p>
        {cardState?.notice ? <p className="steward-gate-notice" role="status">{cardState.notice}</p> : null}
        {cardState?.error ? <p className="steward-gate-error" role="alert">{cardState.error}</p> : null}
        <div className="steward-gate-actions">
          {showSwitchButton && (
            <button
              type="button"
              className="primary"
              disabled={anyGateBusy}
              onClick={() => {
                setGateCardState(prev => ({
                  ...prev,
                  [input.cardKey]: { ...prev[input.cardKey], busy: true, error: null, notice: null },
                }));
                void switchToTrustedOwner()
                  .then(saved => {
                    if (!saved) {
                      setGateCardState(prev => ({
                        ...prev,
                        [input.cardKey]: { ...prev[input.cardKey], busy: false },
                      }));
                      return;
                    }
                    recordRuntime({ configuredProfile: saved.profile });
                    onRuntimeSaved?.(saved.profile, saved.configuredEndpoint);
                    setGateCardState(prev => ({
                      ...prev,
                      [input.cardKey]: {
                        busy: false,
                        switchedTrusted: true,
                        notice: t('loopx.stewardRuntime.switchedTrusted'),
                        error: null,
                      },
                    }));
                  })
                  .catch(cause => {
                    setGateCardState(prev => ({
                      ...prev,
                      [input.cardKey]: {
                        ...prev[input.cardKey],
                        busy: false,
                        error: cause instanceof Error ? cause.message : String(cause),
                      },
                    }));
                  });
              }}
            >
              {t('loopx.stewardRuntime.switchAndRetry')}
            </button>
          )}
          {input.retryText && !busy && sessionId && (
            <button
              type="button"
              className={showSwitchButton ? 'ghost' : 'primary'}
              disabled={anyGateBusy}
              onClick={() => {
                setGateCardState(prev => ({
                  ...prev,
                  [input.cardKey]: { ...prev[input.cardKey], notice: null, error: null },
                }));
                void send(input.retryText!, { isRetry: true });
              }}
            >
              {t('loopx.stewardRuntime.retryLast')}
            </button>
          )}
          {onOpenSettings && (
            <button type="button" className="ghost" onClick={onOpenSettings}>
              {t('loopx.stewardRuntime.openSettings')}
            </button>
          )}
        </div>
      </div>
    );
  };
  const lastErrorIndex = groupedMessages
    ? groupedMessages.reduce((acc, entry, idx) => (entry.kind === 'message' && entry.message.role === 'error' ? idx : acc), -1)
    : -1;
  const lastErrorIsLatest = lastErrorIndex >= 0 && groupedMessages !== null && lastErrorIndex === groupedMessages.length - 1;
  const processFor = storedTurnWork(messages, token, sessionId, turn?.turnId, recordScrollEnd);
  const handleEntityOpen = (target: EntityTarget) => {
    if (onOpenEntity) {
      onOpenEntity(target);
    } else if (target.kind === 'goal' && onOpenGoal) {
      onOpenGoal(target.id);
    }
  };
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
      key: 'quote',
      label: t('references.quote'),
      icon: IconQuote,
      run: () => addLocalNote(text),
    },
    {
      key: 'select',
      label: t('messageActions.select'),
      icon: IconRead,
      run: () => setSelectionSheetText(text),
    },
  ];
  const gestures = useMessageGestures((element, x, y) => {
    const key = element.dataset.messageKey;
    const match = messages?.find(m => m.id === key);
    if (!match || !match.text.trim()) return;
    setContextMenu({ text: match.text, x, y, nonce: Date.now() });
  });
  return <div className="steward-chat">
    {empty ? <div className="steward-greeting">
      <span className="steward-greeting-mark" aria-hidden="true">
        <LoopCycleIcon state="idle" size={44} />
      </span>
      <h2>{goalScope ? t('loopx.goalSteward.greeting') : t('loopx.stewardHelloTitle')}</h2>
      {!goalScope && <div className="steward-greeting-asks" aria-label={t('loopx.stewardAskLabel')}>
        {GREETING_ASKS().map(ask => (
          <button key={ask} type="button" className="steward-ask" disabled={busy} onClick={() => void send(ask)}>{ask}</button>
        ))}
      </div>}
    </div> : null}
    <div className="steward-messages" ref={messagesRef} data-note-target={noteTargetKey} hidden={empty} {...gestures} onScroll={recordScrollEnd}>
      {groupedMessages !== null && historyPage?.prevCursor ? (
        <div className="steward-history-more">
          <button
            type="button"
            className="steward-history-more-btn"
            data-steward-load-earlier="true"
            disabled={loadingOlder}
            aria-busy={loadingOlder}
            onClick={() => void loadEarlierHistory()}
          >
            {loadingOlder ? t('loopx.stewardHistory.loadingEarlier') : t('loopx.stewardHistory.loadEarlier')}
          </button>
          {loadOlderError ? <p className="steward-history-more-error" role="alert">{loadOlderError}</p> : null}
        </div>
      ) : null}
      {groupedMessages === null ? <p className="steward-hint">{t('common.loading')}</p>
        : groupedMessages.map((entry, idx) => entry.kind === 'background_fold'
          ? (
            <details key={entry.id} className="steward-bg-fold">
              <summary className="steward-bg-fold-summary">{t('loopx.stewardFold.background', entry.messages.length)}</summary>
              <div className="steward-bg-fold-body">
                {entry.messages.map(m => (
                  <div key={m.id} className={`row ${m.role === 'user' ? 'user' : 'assistant'}`}>
                    {processFor(m)}
                    <EntityMarkdown
                      text={m.text}
                      entityIndex={entityIndex}
                      onOpenEntity={handleEntityOpen}
                      onOpenThread={onOpenThread}
                      className="markdown"
                    />
                    <Delegations message={m} inGoal={Boolean(goalScope)} />
                  </div>
                ))}
              </div>
            </details>
          )
          : entry.message.role === 'error' ? (
              <div key={entry.message.id} className="row assistant" data-message-key={entry.message.id}>
                {processFor(entry.message)}
                {renderGateCard({
                  cardKey: entry.message.id || `turn-${entry.message.turnId ?? idx}`,
                  text: entry.message.text,
                  errorCode: entry.message.errorCode,
                  gate: entry.message.gate,
                  retryText: lastErrorIsLatest && idx === lastErrorIndex && !turn
                    ? retryTextForTurn(messages, entry.message.turnId)
                    : null,
                }) ?? <p className="goal-failure"><strong>{t('status.error')}</strong> · {entry.message.text}</p>}
              </div>
            ) : entry.message.role === 'user'
            ? (() => {
                const noted = splitNotes(entry.message.text);
                const { quote, body } = noted.notes.length > 0 ? { quote: null, body: noted.body } : splitUserQuote(noted.body);
                return (
                  <div key={entry.message.id} className="row user" data-message-key={entry.message.id}>
                    {noted.notes.length > 0 ? <SentNotes notes={noted.notes} /> : null}
                    {quote !== null ? <div className="bubble-quote" title={quote}>{quote}</div> : null}
                    {body ? <div className="bubble">{body}</div> : null}
                    <Delegations message={entry.message} inGoal={Boolean(goalScope)} />
                    {entry.message.text.trim() ? (
                      <div className="user-message-actions">
                        <MessageMore actions={messageActionsFor(entry.message.text)} />
                      </div>
                    ) : null}
                  </div>
                );
              })()
            : <Fragment key={entry.message.id}>
                {processFor(entry.message)}
                <div className="row assistant" data-message-key={entry.message.id}>
                  <EntityMarkdown
                    text={entry.message.text}
                    entityIndex={entityIndex}
                    onOpenEntity={handleEntityOpen}
                    onOpenThread={onOpenThread}
                    className="markdown"
                  />
                </div>
                <Delegations message={entry.message} inGoal={Boolean(goalScope)} />
                <StewardMessageActions
                  text={entry.message.text}
                  createdAt={entry.message.createdAt}
                  onQuote={(snippet) => addLocalNote(snippet)}
                  moreActions={messageActionsFor(entry.message.text)}
                />
              </Fragment>)}
      {turn ? <>
        {turn.state === 'sending' || turn.state === 'streaming' || turn.state === 'stopping' || turn.steps.length > 0 || (turn.workSteps?.length ?? 0) > 0 ? (
          <StewardWorkSteps
            key={turn.turnId}
            statusSteps={turn.steps}
            steps={turn.workSteps ?? []}
            earlierSteps={turn.earlierSteps}
            turnState={turn.state}
            live={turn.state === 'sending' || turn.state === 'streaming' || turn.state === 'stopping'}
            stopping={turn.state === 'stopping'}
            startedAt={turn.startedAt}
            endedAt={turn.endedAt}
          />
        ) : null}
        {turn.answer ? <div className={`row assistant${turn.state === 'streaming' ? ' streaming' : ''}`}>
          <EntityMarkdown
            text={turn.answer}
            entityIndex={entityIndex}
            onOpenEntity={handleEntityOpen}
            onOpenThread={onOpenThread}
            className="markdown"
          />
        </div> : null}
        {turn.error ? (
          renderGateCard({
            cardKey: `live-${turn.turnId}`,
            text: turn.error,
            errorCode: turn.errorCode,
            gate: turn.gate,
            retryText: retryTextForTurn(messages, turn.turnId),
          }) ?? <div className="row channel-note"><span role="alert">{turn.error}</span></div>
        ) : null}
      </> : null}
      {error && sessionId ? <div className="row channel-note"><span role="alert">{error}</span></div> : null}
      <StewardInlineCards
        cards={streamCards}
        api={api}
        token={token}
        paged
        onChanged={() => refreshSurface()}
        onOpenGoal={onOpenGoal}
        onOpenThread={onPeekSession ? (threadId) => onPeekSession({ kind: 'thread', threadId }) : onOpenThread}
        onEscalationResolved={(receipt) => {
          if (receipt.decision !== 'approve') return;
          setEscalationReceipts((prev) => [
            receipt,
            ...prev.filter((item) => item.proposalId !== receipt.proposalId),
          ]);
        }}
      />
      {retainedEscalationReceipts.length > 0 && (
        <div className="steward-chat-retained-receipts">
          {retainedEscalationReceipts.map((receipt) => (
            <EscalationReceiptBar
              key={receipt.proposalId}
              receipt={receipt}
              onOpenThread={onPeekSession ? (threadId) => onPeekSession({ kind: 'thread', threadId }) : onOpenThread}
              onDismiss={(proposalId) =>
                setEscalationReceipts((prev) => prev.filter((item) => item.proposalId !== proposalId))
              }
            />
          ))}
        </div>
      )}
      <div ref={scrollAnchor} />
    </div>
    {/* Unified composer shell matching regular chat (collapses to single-line pill on narrow screens). */}
    <div className="steward-composer-slot" ref={composerSlotRef}>
      <div className="steward-composer-inner">
        {members.length ? (
          <div className="goal-steward-members" role="group" aria-label={t('loopx.delegation.to')}>
            <span>{t('loopx.delegation.to')}</span>
            {(matches.length ? matches : members).map(agent => (
              <button key={agent} type="button" disabled={busy || messages === null}
                aria-pressed={selectedMembers?.has(agent)} data-active={agent === matches[mentionIndex] || undefined}
                onClick={() => chooseMember(agent)}>{agent}</button>
            ))}
          </div>
        ) : null}
        <form className="composer steward-composer" onSubmit={event => { event.preventDefault(); void send(draft); }}>
          <div className="composer-anchor" ref={composerAnchorRef}>
            {mentionActive ? (
              <div className="pop-panel steward-mention-popover" role="region" aria-label={t('loopx.stewardMentionTitle')}>
                <div className="steward-mention-head">
                  <span className="steward-mention-caption">{t('loopx.stewardMentionTitle')}</span>
                  {pickerOpen && !mentionRange ? (
                    <input
                      type="search"
                      className="steward-mention-filter"
                      value={pickerQuery}
                      placeholder={t('loopx.stewardMentionPlaceholder')}
                      aria-label={t('loopx.stewardMentionTitle')}
                      role="combobox"
                      aria-expanded={mentionActive}
                      aria-controls={mentionId}
                      aria-activedescendant={activeMentionId}
                      aria-autocomplete="list"
                      autoFocus
                      onChange={ev => setPickerQuery(ev.target.value)}
                      onKeyDown={ev => {
                        if (ev.key === 'Escape') {
                          ev.preventDefault();
                          closeMention();
                        } else if (ev.key === 'ArrowDown' && mentionHits.length > 0) {
                          ev.preventDefault();
                          setMentionIndex(idx => (idx + 1) % mentionHits.length);
                        } else if (ev.key === 'ArrowUp' && mentionHits.length > 0) {
                          ev.preventDefault();
                          setMentionIndex(idx => (idx - 1 + mentionHits.length) % mentionHits.length);
                        } else if (ev.key === 'Enter' && mentionHits[mentionIndex]) {
                          ev.preventDefault();
                          selectMentionHit(mentionHits[mentionIndex]);
                        }
                      }}
                    />
                  ) : null}
                  <button type="button" className="main-dock-close" aria-label={t('mainConv.dock.close')} onClick={closeMention}><IconClose size={16} /></button>
                </div>
                <div className="steward-mention-list" ref={mentionListRef} id={mentionId} role="listbox" aria-label={t('loopx.stewardMentionTitle')}>
                  {!mentionLoading && mentionIncomplete && mentionHits.length > 0 ? (
                    <p className="steward-mention-notice" role="status">
                      {t('loopx.stewardMentionIncompleteNotice')}
                    </p>
                  ) : null}
                  {mentionHits.length > 0 ? (
                    mentionHits.map((hit, idx) => (
                      <button
                        key={hit.id}
                        id={`${mentionId}-${idx}`}
                        type="button"
                        role="option"
                        aria-selected={idx === mentionIndex}
                        className={`steward-mention-row${idx === mentionIndex ? ' active' : ''}`}
                        onMouseMove={event => { if (event.movementX || event.movementY) setMentionIndex(idx); }}
                        onClick={() => selectMentionHit(hit)}
                      >
                        <span className="steward-mention-row-top">
                          <span className="steward-mention-title">{hit.title}</span>
                          <span className={`steward-phase-tag is-${hit.phase}`}>{phaseLabel(hit.phase)}</span>
                        </span>
                        <span className="steward-mention-sub">
                          {hit.agent}
                          {hit.cwd ? ` · ${folderTail(hit.cwd)}` : ''}
                          {hit.snippet && hit.snippet !== hit.title ? ` · ${hit.snippet}` : ''}
                        </span>
                      </button>
                    ))
                  ) : (
                    <p className={mentionIncomplete && !mentionLoading ? 'steward-mention-notice' : 'steward-mention-empty'} role={mentionIncomplete && !mentionLoading ? 'status' : undefined}>
                      {mentionLoading
                        ? t('common.loading')
                        : mentionIncomplete
                          ? t('loopx.stewardMentionIncompleteEmpty')
                          : t('loopx.stewardMentionEmpty')}
                    </p>
                  )}
                </div>
              </div>
            ) : null}
            <div
              ref={boxRef}
              className={`composer-box${collapsed ? ' collapsed' : ''}`}
              onPointerMove={(e) => {
                if (e.pointerType !== 'mouse') return;
                const r = e.currentTarget.getBoundingClientRect();
                e.currentTarget.style.setProperty('--lg-mx', `${e.clientX - r.left}px`);
                e.currentTarget.style.setProperty('--lg-my', `${e.clientY - r.top}px`);
              }}
              onPointerDownCapture={(e) => {
                if (e.pointerType === 'mouse') return;
                if (boxPress.current !== null) globalThis.clearTimeout(boxPress.current);
                boxPress.current = globalThis.setTimeout(endBoxPress, 1500) as unknown as number;
              }}
              onClickCapture={() => {
                if (boxPress.current !== null) globalThis.setTimeout(endBoxPress, 0);
              }}
              onFocus={() => {
                leaving.current?.();
                leaving.current = null;
                setFocused(true);
              }}
              onBlur={(e) => {
                if (!ownsTarget(e.relatedTarget) && boxPress.current === null) leave();
              }}
            >
              <span className="composer-sheen" aria-hidden="true" />
              {notes.length > 0 ? (
                <div className="notes" aria-label={t('composer.notes', notes.length)}>
                  {notes.map((n, i) => (
                    <div key={n.id} className="note-strip">
                      <span className="note-num">{i + 1}</span>
                      <span className="note-body">
                        {n.file ? <span className="note-file" title={n.file}>{n.file}</span> : null}
                        <span className="note-quote" title={n.quote}>{n.quote}</span>
                        {n.comment ? <span className="note-comment">{n.comment}</span> : null}
                      </span>
                      <button
                        type="button"
                        className="quote-remove"
                        aria-label={t('composer.removeNote', i + 1)}
                        title={t('composer.removeNoteTitle')}
                        onClick={() => removeNote(n.id)}
                      >
                        <IconClose size={13} />
                      </button>
                    </div>
                  ))}
                </div>
              ) : null}
              <textarea
                ref={textareaRef}
                rows={1}
                value={draft}
                placeholder={goalScope ? t('loopx.goalSteward.ask') : t('loopx.stewardAskInput')}
                disabled={busy || messages === null}
                aria-label={t('composer.message')}
                aria-controls={mentionActive ? mentionId : undefined}
                aria-activedescendant={activeMentionId}
                onChange={event => {
                  const nextValue = event.target.value;
                  unconfirmedPost.current = null;
                  setDraft(nextValue);
                  if (canLookupSessions || members.length) {
                    const start = typeof event.target.selectionStart === 'number' ? event.target.selectionStart : nextValue.length;
                    const end = typeof event.target.selectionEnd === 'number' ? event.target.selectionEnd : start;
                    const quoting = goalScope && nextValue.slice(nextValue.lastIndexOf('\n', start - 1) + 1, start).trimStart().startsWith('>');
                    const found = quoting ? null : mentionAt(nextValue, start, end);
                    setMentionIndex(0);
                    setMentionRange(found);
                    if (found) setPickerOpen(false);
                  }
                }}
                onSelect={event => {
                  if (goalScope && mentionRange && event.currentTarget.selectionStart !== mentionRange.end) setMentionRange(null);
                }}
                onKeyDown={event => {
                  if ((mentionActive || matches.length) && !event.nativeEvent.isComposing) {
                    const count = mentionActive ? mentionHits.length : matches.length;
                    if (event.key === 'Escape') { event.preventDefault(); closeMention(); return; }
                    if (count && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
                      event.preventDefault();
                      const step = event.key === 'ArrowDown' ? 1 : -1;
                      setMentionIndex(idx => (idx + step + count) % count);
                      return;
                    }
                    if (event.key === 'Enter' && !event.shiftKey) {
                      event.preventDefault();
                      if (matches.length) chooseMember(matches[mentionIndex] ?? matches[0]!);
                      else if (mentionHits[mentionIndex]) selectMentionHit(mentionHits[mentionIndex]);
                      return;
                    }
                  }
                  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(draft); }
                }}
              />
              <div className="composer-bar">
                {canLookupSessions ? (
                  <button
                    type="button"
                    className={`steward-mention-btn tool-btn${collapsed ? ' icon-only' : ''}`}
                    disabled={busy || messages === null}
                    aria-expanded={mentionActive}
                    aria-label={t('loopx.stewardMentionTitle')}
                    title={t('loopx.stewardMentionTitle')}
                    onClick={() => {
                      if (mentionActive) {
                        setMentionRange(null);
                        setPickerOpen(false);
                      } else {
                        setPickerQuery('');
                        setPickerOpen(true);
                        setFocused(true);
                      }
                    }}
                  >
                    <span className="steward-mention-at" aria-hidden="true">@</span>
                    {!collapsed ? <span className="steward-mention-label">{t('loopx.stewardMentionButton')}</span> : null}
                  </button>
                ) : null}
                <div className="spacer" />
                {stoppable ? <button type="button" className="send-btn stop" onClick={stop} disabled={turn?.state === 'stopping'} aria-label={t('composer.stop')} title={t('composer.stopTurn')}><IconStop size={16} /></button> : null}
                {!stoppable ? <button type="submit" className="send-btn" disabled={busy || (!draft.trim() && notes.length === 0) || messages === null} aria-label={t('common.send')}><IconSend size={16} /></button> : null}
              </div>
            </div>
          </div>
        </form>
      </div>
    </div>
    {contextMenu ? <PointMessageMenu key={contextMenu.nonce} point={{ x: contextMenu.x, y: contextMenu.y }} actions={messageActionsFor(contextMenu.text)} /> : null}
    {selectionSheetText !== null ? (
      <SelectMessage
        text={selectionSheetText}
        onQuote={(picked) => addLocalNote(picked)}
        onClose={() => setSelectionSheetText(null)}
      />
    ) : null}
  </div>;
}

function parseUnavailableEndpoint(cause: ManagerError): { agentId: string; reason: string } | null {
  const match = /^The Agent endpoint '([^']+)' cannot serve this request:\s*([a-z0-9_]+)\.?$/i.exec(cause.message.trim());
  return match ? { agentId: match[1], reason: match[2] } : null;
}

function defaultAgentLabel(agentId: string): string {
  if (agentId === 'codex') return 'Codex';
  if (agentId === 'antigravity') return 'Antigravity';
  if (agentId === 'claude-code') return 'Claude Code';
  if (agentId === 'kiro-cli') return 'Kiro CLI';
  return agentId;
}

function managerErrorText(cause: unknown, capabilities: ManagerCapabilities | null = null): string {
  if (cause instanceof ManagerError) {
    if (cause.status === 502 || cause.body.error === 'loopx_core_unavailable') return t('loopx.coreDown');
    if (cause.code === 'session_queue_full') return t('loopx.queueFull');
    if (cause.code === 'agent_endpoint_unavailable') {
      const parsed = parseUnavailableEndpoint(cause);
      if (parsed && parsed.reason === 'executable_not_found') {
        const adapter = capabilities?.adapters.find(a => a.agentId === parsed.agentId);
        const label = adapter?.displayName ?? defaultAgentLabel(parsed.agentId);
        const cmd = adapter?.executable ?? parsed.agentId;
        return t('loopx.stewardExecutableNotFound', label, cmd);
      }
    }
    return cause.message;
  }
  return cause instanceof Error ? cause.message : String(cause);
}
