import { StewardPermissionShield } from './StewardPermissionShield';
import { StewardModelPicker, type StewardModelChoice, type StewardModelChange } from './StewardModelPicker';
import {
  parseStewardDefaultsChangedDetail, parseStewardDefaultsChangedStorage, readStewardModel, stewardDefaultsChanged,
} from '../loopx/executor-model';
import { getLoopxHostId } from '../loopx/host-url';
import { delegationState } from '../loopx/goal-dispatch-activity';
import { GoalTeam, sameReturn, type TeamRequest } from './GoalTeam';
import React, { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { t } from '../i18n';
import { useIsNarrow, useIsTouch } from '../hooks';
import { copyText, quoteMarkdown } from '../clipboard';
import { clockLabel, splitNotes, splitUserQuote, withNotes } from '../timeline';
import { buildEntityLinkIndex, type EntityLinkItem } from '../markdown-links';
import { EntityMarkdown, type EntityTarget } from './EntityMarkdown';
import { LoopCycleIcon } from './LoopCycleIcon';
import { addNoteWithImages, removeDraftImage, removeDraftNote, resolveDraftNotesForSend, type DraftNote } from './draft-notes';
import { MessageMore, PointMessageMenu, SelectMessage, useMessageGestures, type MessageAction } from './MessageActions';
import { SentNotes } from './NoteMarks';
import { Lightbox } from './Lightbox';
import type { Api, StewardLedgerItem, StewardLedgerPhase, StewardSessionFindHit, StewardSessionsFindResult, StewardSurfaceSnapshot } from '../api';
import { editMemberMention, memberMentions, mentionAt } from '../mentions';
import { IconAgents, IconCheck, IconClose, IconCopy, IconCornerUpLeft, IconFile, IconImage, IconPlus, IconQuote, IconRead, IconSend, IconStop } from './icons';
import { AttachmentDraft, HistoryUploadChip, ImageStrip, useStewardAttachments, type ComposerAttachments } from './StewardAttachments';
import { Popover } from './Popover';
import { SplitSendButton } from './SplitSendButton';
import { OriginalSteerRefused, steerOriginalTurn } from '../loopx/original-conversations';
import { clipboardImageFiles } from './OriginalConversationComposer';
import { coerceImageFile } from '../images';
import { randomUuid } from '../random-id';
import {
  EscalationReceiptBar,
  groupStewardMessages,
  partitionStewardSurfaceCards,
  StewardInlineCards,
  type EscalationResolvedReceipt,
} from './StewardInlineCards';
import { useStewardSurface } from '../loopx/steward-board';
import { formatScopeFolderTail, redactRawPathsInText } from '../loopx/scope-paths';
import { StewardWorkSteps } from './StewardWorkSteps';
import { storedTurnWork } from './StoredTurnWork';
import { ContextUsageMeter } from './ContextUsageMeter';
import type { ContextUsageSnapshot } from '../loopx/context-usage';
import {
  MAX_STEWARD_IMAGES, applyManagerEvent, applyOlderManagerHistoryPage, buildManagerTurnEventsPath,
  matchesTurnSteerMarker,
  hasPendingGoalReturns, interruptManagerTurn, loadOlderManagerHistory, managerCardMessages, openGoalStewardSession, openManagerSession,
  readManagerCapabilities, readManagerQueue, readManagerSessionSnapshot, reconcileManagerSnapshot, refreshManagerTail,
  restoreTrustedOwnerProfile, selectUnconfiguredStewardAutoRecovery, sendManagerTurn,
  managerAdapterBlock, streamManagerEvents, switchManagerAgent,
  ManagerError, requiresRestrictedProfile,
  type ChatImage,
  type ChatUpload,
  type ManagerActiveTurn, type ManagerCapabilities, type ManagerEvent,
  type ManagerHistoryGap, type ManagerHistoryPage, type ManagerSessionSnapshot, type StewardRuntimeProfile,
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

function delegationKey(item: ManagerDelegation) {
  return JSON.stringify([item.goalId, item.requestId]);
}

function evidenceQuote(item: ManagerDelegation) {
  const purpose = redactRawPathsInText(item.purpose).replace(/@/g, '＠').trim().slice(0, 1000);
  const ref = item.requestId.replace(/[@\s]/g, '_');
  return [item.agentId + ' · ' + purpose, ref + ' · r' + item.returnedRevision + ' · ' + (item.resultKey ?? '').replace(/[@\s]/g, '_')].filter(Boolean).join('\n');
}

function Delegations({ message, inGoal, action }: {
  message: ManagerMessage; inGoal: boolean; action: (item: ManagerDelegation) => React.ReactNode;
}) {
  if (!message.delegations?.length) return null;
  return <ul className="steward-delegations" aria-label={t('loopx.delegation.title')}>
    {message.delegations.map(item => (
      <li key={item.requestId}>
        <div><strong>{!inGoal && <span>{item.goalId} / </span>}{item.agentId}</strong>
          {item.purpose && <span>{redactRawPathsInText(item.purpose)}</span>}</div>
        <span className="steward-delegation-status">
          <span>{item.unavailable ? t('loopx.delegation.unknown') : t(`loopx.delegation.${delegationState(item)}`)}</span>
          {action(item)}
        </span>
      </li>
    ))}
  </ul>;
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
      JSON.stringify(left.returnedResult) !== JSON.stringify(right.returnedResult) ||
      left.turnId !== right.turnId ||
      left.createdAt !== right.createdAt ||
      JSON.stringify(left.delegations) !== JSON.stringify(right.delegations) ||
      left.images?.length !== right.images?.length ||
      left.images?.some((image, j) => image.name !== right.images?.[j]?.name || image.data_url !== right.images?.[j]?.data_url) ||
      JSON.stringify(left.uploads) !== JSON.stringify(right.uploads)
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

function messageBody(text: string, notes: DraftNote[], images: readonly { id: string }[] = []) {
  const resolved = resolveDraftNotesForSend(notes, images);
  return resolved.length ? withNotes(resolved, text.trim()) : text.trim();
}

function attachmentIds(images: ComposerAttachments['images'], uploads: ChatUpload[]) {
  return JSON.stringify([images.map(image => image.id), uploads.map(upload => upload.id)]);
}

/** Keep unsent text, references and retry identity together when a directory read hides the sender. */
export function useStewardDraft(token: string | undefined, initialDraft = '') {
  const [draft, setDraft] = useState(initialDraft);
  const [evidence, setEvidence] = useState<{
    request: TeamRequest; savedDraft: string; savedNotes: DraftNote[];
  } | null>(null);
  const [notes, setNotes] = useState<DraftNote[]>([]);
  const noteSeqRef = useRef(0);
  const unconfirmedPost = useRef<{ sessionId: string; message: string; clientTurnId: string; attachmentKey: string; steerTarget?: string } | null>(null);
  // The ordinary draft keeps its own attachments while the owner asks for evidence.
  const draftFiles = useStewardAttachments(token);
  const requestFiles = useStewardAttachments(evidence ? token ?? '' : undefined);
  const files = evidence ? requestFiles : draftFiles;
  const owner = useRef(token);
  useLayoutEffect(() => {
    if (owner.current === token) return;
    owner.current = token;
    unconfirmedPost.current = null;
    setEvidence(null);
    setDraft('');
    setNotes([]);
  }, [token]);
  return { draft, setDraft, notes, setNotes, noteSeqRef, unconfirmedPost, evidence, setEvidence, files };
}

/**
 * The steward conversation: the Python manager's own session, spoken to through the proxy. The page
 * is the chat, drawn with the thread's own parts — the person's words as user rows, the steward's
 * answers as assistant rows in the thread's markdown, the composer as the app's composer shell with
 * its send and stop buttons. An empty history opens on a centered question with one-tap asks.
 */
export function StewardConversation({
  goalScope,
  localLead,
  onDelegationsObserved,
  editor: { draft, setDraft, notes, setNotes, noteSeqRef, unconfirmedPost, evidence, setEvidence, files },
  token,
  hostId,
  failure,
  deferSessionOpen = false,
  onOpened,
  api,
  ledgerCapture = true,
  surface: controlledSurface,
  onRefreshSurface,
  onPeekSession,
  waitingGoals = [],
  entities,
  onOpenEntity,
  onOpenGoal,
  onOpenThread,
  roots,
  onOpenFile,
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
  localLead?: boolean;
  goalScope?: { goalId: string; title?: string; registeredAgents?: readonly string[] };
  deferSessionOpen?: boolean;
  onOpened?: () => void;
  api?: Api;
  ledgerCapture?: boolean;
  surface?: StewardSurfaceSnapshot | null;
  onRefreshSurface?: () => void;
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  waitingGoals?: StewardWaitingItem[];
  entities?: readonly EntityLinkItem[];
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread?: (threadId: string) => void;
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  noteTargetKey?: string;
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  onNotesChange?: (notes: DraftNote[]) => void;
}) {
  const narrow = useIsNarrow();
  const isTouch = useIsTouch();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [contextUsage, setContextUsage] = useState<ContextUsageSnapshot | null>(null);
  const [messages, setMessages] = useState<ManagerMessage[] | null>(() => deferSessionOpen ? [] : null);
  const relay = useRef(onDelegationsObserved);
  relay.current = onDelegationsObserved;
  const latest = useMemo(() => {
    const seen = new Map<string, ManagerDelegation>();
    for (const message of messages ?? []) {
      for (const item of message.delegations ?? []) seen.set(delegationKey(item), item);
    }
    return seen;
  }, [messages]);
  useEffect(() => {
    if (latest.size) relay.current?.([...latest.values()]);
  }, [latest]);
  const [error, setError] = useState<string | null>(null);
  const [capabilities, setCapabilities] = useState<ManagerCapabilities | null>(null);
  const [switchingAgent, setSwitchingAgent] = useState<string | null>(null);
  const [turn, setTurn] = useState<ManagerTurn | null>(null);
  const notesRef = useRef<DraftNote[]>([]);
  notesRef.current = notes;
  const consumedNoteRef = useRef<number | null>(null);
  const onNotesChangeRef = useRef(onNotesChange);
  onNotesChangeRef.current = onNotesChange;
  const [selectionSheetText, setSelectionSheetText] = useState<string | null>(null);
  const [notePreviewIndex, setNotePreviewIndex] = useState<number | null>(null);
  const [sentNoteGallery, setSentNoteGallery] = useState<{ images: { name: string; url: string }[]; index: number } | null>(null);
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
  const [menuOpen, setMenuOpen] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const { images, uploads, addImages, bind } = files;
  const [resolvingUploads, setResolvingUploads] = useState(false);
  const imagePickerRef = useRef<HTMLInputElement | null>(null);
  const filePickerRef = useRef<HTMLInputElement | null>(null);
  const plusButtonRef = useRef<HTMLButtonElement | null>(null);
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
  const openEffectAbortRef = useRef<AbortController | null>(null);
  const openEffectGenRef = useRef(0);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    setSessionOpening(false);
    return () => { openingSession.current?.abort(); openingSession.current = null; };
  }, [token]);
  const canLookupSessions = Boolean(!goalScope && api && ledgerCapture !== false);
  const mentionActive = canLookupSessions && (mentionRange !== null || pickerOpen);
  const [modelSaving, setModelSaving] = useState(false);
  const [modelSettings, setModelSettings] = useState<ManagerSessionSnapshot['modelSettings']>();
  const modelSettingsRef = useRef<ManagerSessionSnapshot['modelSettings']>();
  modelSettingsRef.current = modelSettings;
  const pendingModel = useRef<StewardModelChoice>();
  const pendingExecutorSyncRef = useRef<StewardModelChoice>();
  const autoAlignedTargetRef = useRef<string>();
  const defaultsCheckAbortRef = useRef<AbortController | null>(null);
  const [expectedProfile, setExpectedProfile] = useState<StewardRuntimeProfile>();
  const [profileSaving, setProfileSaving] = useState(false);
  const profileSavingRef = useRef(profileSaving);
  profileSavingRef.current = profileSaving;
  const modelSavingRef = useRef(modelSaving);
  modelSavingRef.current = modelSaving;
  const errorRef = useRef<string | null>(error);
  errorRef.current = error;
  const reopenRequested = useRef(false);
  const effectiveHostId = hostId ?? getLoopxHostId();
  const turnBusy = modelSaving || sessionOpening || turn?.state === 'sending' || turn?.state === 'streaming' || turn?.state === 'stopping';
  const settling = useRef<AbortController | null>(null);
  const pendingHead = useRef<string>();
  const followUpPost = useRef<AbortController | null>(null);
  const [followUpSending, setFollowUpSending] = useState(false);
  const [queueRevision, setQueueRevision] = useState(0);
  const [queuePage, setQueuePage] = useState<{
    sessionId: string; active: string; rows: Awaited<ReturnType<typeof readManagerQueue>> | null;
  }>();
  // A mismatched session is still observable (including Stop), but cannot receive drafts.
  const writableSession = expectedProfile ? null : sessionId;
  const addUploadFiles = (items: File[]) => files.addFiles(items, writableSession);
  const switchingBlocked = profileSaving || turnBusy || followUpSending;
  const busy = !!expectedProfile || switchingBlocked;
  const canQueue = !evidence && turn?.state === 'streaming' && !expectedProfile && !modelSaving && !profileSaving && !sessionOpening;
  const inputDisabled = profileSaving || modelSaving || sessionOpening || turn?.state === 'sending' || messages === null;
  const stoppable = turn?.state === 'streaming' || turn?.state === 'stopping';
  const activeId = stoppable ? turn?.turnId : undefined;
  const [steerTurn, setSteerTurn] = useState<string>();
  const [steered, setSteered] = useState<string>();
  const steeredInputsRef = useRef<Array<{ id: string; turnId: string; message: string; images?: ChatImage[]; uploads?: ChatUpload[] }>>([]);
  const observedSteerIdsRef = useRef<Set<string>>(new Set());
  const pending = unconfirmedPost.current;
  const retryPost = !followUpSending && pending && pending.sessionId === writableSession && !uploads.length
    && pending.message === messageBody(draft, notes, images) && pending.attachmentKey === attachmentIds(images, []) ? pending : null;
  const retryTarget = retryPost?.steerTarget;
  const canSteer = Boolean(activeId && canQueue && !retryPost && !uploads.length && modelSettings?.steering
    && (!images.length || modelSettings.steering.images));
  const steerPrimary = canSteer && steerTurn === activeId;
  const queue = queuePage && queuePage.sessionId === sessionId && queuePage.active === activeId ? queuePage.rows : undefined;
  useEffect(() => {
    if (!sessionId || !activeId) return;
    if (pendingHead.current === activeId) pendingHead.current = undefined;
    const controller = new AbortController();
    const apply = (rows: Awaited<ReturnType<typeof readManagerQueue>> | null) => {
      if (controller.signal.aborted || sessionRef.current !== sessionId || turnRef.current?.turnId !== activeId) return;
      if (rows?.length) pendingHead.current = rows[0].turnId;
      setQueuePage({ sessionId, active: activeId, rows });
    };
    void readManagerQueue(token, sessionId, controller.signal)
      .then(rows => apply(rows.filter(row => row.turnId !== activeId)), () => apply(null));
    return () => controller.abort();
  }, [token, sessionId, activeId, queueRevision]);
  const hasComposerContent = draft.trim() !== '' || notes.length > 0 || images.length > 0 || uploads.length > 0;
  const collapsed = narrow && !hasComposerContent && !focused && !mentionActive && !menuOpen
    && !dragOver && !turnBusy && !files.preparing && !files.error && !resolvingUploads;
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
    ? openGoalStewardSession(token, goalScope.goalId, signal, pendingModel.current)
    : openManagerSession(token, signal, selectedAgentRef.current, undefined, pendingModel.current);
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
    const next = removeDraftNote(notesRef.current, files.snapshot().images, id);
    updateNotes(next.notes);
    if (next.removedImages.length) {
      files.remove({ images: next.removedImages, uploads: [] });
      setNotePreviewIndex(null);
    }
  }, [files, updateNotes]);

  const removeImageFromDraft = React.useCallback((targetImage: { id: string }) => {
    unconfirmedPost.current = null;
    const currentImages = files.snapshot().images;
    const next = removeDraftImage(notesRef.current, currentImages, targetImage.id);
    if (next.removed) files.remove({ images: [next.removed], uploads: [] });
    if (next.notes !== notesRef.current) updateNotes(next.notes);
    setNotePreviewIndex(null);
  }, [files, updateNotes]);

  useLayoutEffect(() => bind(writableSession), [bind, writableSession]);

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
      ...(note.attachedImageIds?.length ? { attachedImageIds: note.attachedImageIds } : {}),
    };
    const pending = note.pendingImages ?? [];
    const currentImages = files.snapshot().images;
    const merged = addNoteWithImages(notesRef.current, currentImages, incoming, MAX_STEWARD_IMAGES, 0, pending);
    if (!merged.addedNote) {
      merged.rejectedUrls.forEach(url => URL.revokeObjectURL(url));
      onNoteConsumed?.(note.id);
      textareaRef.current?.focus?.();
      return;
    }
    const existingIds = new Set(currentImages.map(img => img.id));
    const acceptedNewIds = new Set(merged.images.filter(img => !existingIds.has(img.id)).map(img => img.id));
    const toAdd = pending.filter(img => acceptedNewIds.has(img.id));
    let finalNotes = merged.notes;
    if (toAdd.length) {
      const stored = files.addPreparedImages(toAdd);
      stored.rejectedUrls.forEach(url => URL.revokeObjectURL(url));
      if (stored.rejectedUrls.length > 0 || stored.accepted.length !== toAdd.length) {
        const storedIds = new Set(stored.accepted.map(img => img.id));
        const rejectedIds = new Set(toAdd.filter(img => !storedIds.has(img.id)).map(img => img.id));
        if (rejectedIds.size > 0) {
          finalNotes = merged.notes.map(n => {
            if (n.id !== incoming.id || !n.attachedImageIds?.length) return n;
            const kept = n.attachedImageIds.filter(id => !rejectedIds.has(id));
            if (kept.length === n.attachedImageIds.length) return n;
            if (kept.length) return { ...n, attachedImageIds: kept };
            const { attachedImageIds: _dropped, ...rest } = n;
            return rest;
          });
        }
      }
    }
    merged.rejectedUrls.forEach(url => URL.revokeObjectURL(url));
    updateNotes(finalNotes);
    onNoteConsumed?.(note.id);
    textareaRef.current?.focus?.();
  }, [note, files, onNoteConsumed, updateNotes]);

  turnRef.current = turn;
  /** Sets the live turn and its ref together, so code that runs before the next render sees it. */
  const showTurn = React.useCallback((next: ManagerTurn | null) => { turnRef.current = next; setTurn(next); }, []);

  const acceptOpened = (opened: ManagerSessionSnapshot & { sessionId: string }) => {
    sessionRef.current = opened.sessionId;
    rememberTail(opened.sessionId, opened.managerTail);
    openedFor.current = token;
    expandedOlderRef.current = false;
    historyGapRef.current = null;
    setSessionId(opened.sessionId);
    setContextUsage(opened.contextUsage ?? null);
    setMessages(opened.messages);
    updateHistoryPage(opened.historyPage);
    setLoadOlderError(null);
    setModelSettings(opened.modelSettings);
    modelSettingsRef.current = opened.modelSettings;
    const requested = pendingModel.current;
    pendingModel.current = undefined;
    reopenRequested.current = false;
    if (expectedProfile && opened.modelSettings?.runtimeProfile !== expectedProfile) return false;
    setExpectedProfile(undefined);
    const actual = opened.modelSettings?.observed;
    if (requested && actual && ((actual.endpoint && requested.endpoint !== actual.endpoint)
        || (actual.model && requested.model && requested.model !== actual.model)
        || (actual.effort && requested.effort && requested.effort !== actual.effort))) {
      const label = (choice: StewardModelChoice) => [choice.endpoint, choice.model, choice.effort].filter(Boolean).join(' · ');
      setError(t('loopx.stewardModel.readbackMismatch', label(requested), label(actual)));
      return false;
    }
    if (!goalScope && !requested && !opened.modelSettings?.original && opened.modelSettings?.allocation) {
      checkReloadDefaultsAlignment(opened);
    }
    return true;
  };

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
    setCapabilities(null);
    setError(managerErrorText(cause, null));
    if (cause instanceof ManagerError && cause.code === 'wrong_manager_session') return null;
    const failedAgent = (cause instanceof ManagerError && (cause.code === 'agent_endpoint_unavailable' || cause.code === 'manager_runtime_endpoint_unsupported'))
      ? parseUnavailableEndpoint(cause)?.agentId ?? null
      : null;
    const caps = await readManagerCapabilities(token, failedAgent, signal);
    if (signal?.aborted || !caps) return null;
    const autoTarget = !pendingModel.current && !autoRecoveredRef.current
      ? selectUnconfiguredStewardAutoRecovery(cause, caps, selectedAgentRef.current)
      : null;
    if (autoTarget) {
      autoRecoveredRef.current = true;
      setError(null);
      try {
        const opened = await openManagerSession(token, signal, autoTarget.agentId);
        if (signal?.aborted) return null;
        selectedAgentRef.current = autoTarget.agentId;
        if (!options?.deferActiveTurnAttach) acceptOpened(opened);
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
    setError(managerErrorText(cause, caps));
    return null;
  };

  const [openRetry, setOpenRetry] = useState(0);
  const openedFor = useRef<string | undefined | null>(null);
  const abortFollowUp = () => {
    settling.current?.abort();
    settling.current = null;
    pendingHead.current = undefined;
    followUpPost.current?.abort();
  };
  const clearSession = () => {
    abortFollowUp();
    followUpPost.current = null;
    setFollowUpSending(false);
    setQueuePage(undefined);
    setSteerTurn(undefined);
    setSteered(undefined);
    steeredInputsRef.current = [];
    observedSteerIdsRef.current.clear();
    attemptRef.current++;
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    foregroundSyncAbort.current?.abort();
    foregroundSyncAbort.current = null;
    defaultsCheckAbortRef.current?.abort();
    defaultsCheckAbortRef.current = null;
    openEffectAbortRef.current?.abort();
    openEffectAbortRef.current = null;
    openEffectGenRef.current++;
    olderAbortRef.current?.abort();
    olderAbortRef.current = null;
    expandedOlderRef.current = false;
    historyGapRef.current = null;
    lastForegroundSyncAt.current = 0;
    sessionRef.current = null;
    tail.current = undefined;
    openedFor.current = null;
    setSessionId(null);
    setContextUsage(null);
    updateHistoryPage(null);
    setLoadingOlder(false);
    setLoadOlderError(null);
    setModelSettings(undefined);
    modelSettingsRef.current = undefined;
    showTurn(null);
  };

  const reopenSession = (expected?: StewardRuntimeProfile) => {
    setExpectedProfile(expected);
    clearSession();
    reopenRequested.current = true;
    setMessages(null);
    setOpenRetry(previous => previous + 1);
  };

  const isExecutorSwitchBlocked = () => {
    const active = turnRef.current;
    return Boolean(
      openingSession.current || followUpPost.current || settling.current
      || profileSavingRef.current || modelSavingRef.current
      || (active && active.state !== 'idle'),
    );
  };

  const applyDefaultsChoice = (choice: StewardModelChoice, forceDefer = false) => {
    if (goalScope || modelSettingsRef.current?.original) return;
    if (!sessionRef.current) {
      if (openingSession.current) {
        pendingExecutorSyncRef.current = choice;
        return;
      }
      pendingExecutorSyncRef.current = undefined;
      pendingModel.current = choice;
      selectedAgentRef.current = choice.endpoint;
      if (!coreDown && (openEffectAbortRef.current || (errorRef.current && !deferSessionOpen))) {
        reopenSession();
      }
      return;
    }
    const currentEndpoint = modelSettingsRef.current?.observed.endpoint || modelSettingsRef.current?.selection.endpoint;
    if (currentEndpoint === choice.endpoint) {
      pendingExecutorSyncRef.current = undefined;
      return;
    }
    if (forceDefer || isExecutorSwitchBlocked()) {
      pendingExecutorSyncRef.current = choice;
      return;
    }
    pendingExecutorSyncRef.current = undefined;
    pendingModel.current = choice;
    selectedAgentRef.current = choice.endpoint;
    reopenSession();
  };

  const flushPendingExecutorSync = () => {
    const next = pendingExecutorSyncRef.current;
    if (!next || isExecutorSwitchBlocked()) return;
    applyDefaultsChoice(next);
  };
  const applyDefaultsChoiceRef = useRef(applyDefaultsChoice);
  applyDefaultsChoiceRef.current = applyDefaultsChoice;
  const flushPendingExecutorSyncRef = useRef(flushPendingExecutorSync);
  flushPendingExecutorSyncRef.current = flushPendingExecutorSync;

  const checkReloadDefaultsAlignment = (opened: ManagerSessionSnapshot & { sessionId: string }) => {
    const allocation = opened.modelSettings?.allocation;
    const observedEndpoint = opened.modelSettings?.observed.endpoint;
    if (!allocation || !observedEndpoint) return;
    if (allocation.allocationReason === 'user_explicit'
        && observedEndpoint !== allocation.configuredEndpoint) {
      return;
    }
    defaultsCheckAbortRef.current?.abort();
    const controller = new AbortController();
    defaultsCheckAbortRef.current = controller;
    void readStewardModel(token, effectiveHostId, controller.signal).then(settings => {
      if (controller.signal.aborted || sessionRef.current !== opened.sessionId || !settings.stored) return;
      const targetEndpoint = settings.config.executor_endpoint.trim();
      if (!targetEndpoint || targetEndpoint === observedEndpoint) return;
      if ((allocation.configuredEndpoint ?? null) === targetEndpoint) return;
      if (autoAlignedTargetRef.current === targetEndpoint) return;
      autoAlignedTargetRef.current = targetEndpoint;
      applyDefaultsChoiceRef.current({
        endpoint: targetEndpoint,
        model: (settings.config.executor_model ?? '').trim(),
        effort: (settings.config.executor_reasoning_effort ?? '').trim(),
      }, Boolean(opened.activeTurn));
    }).catch(() => undefined).finally(() => {
      if (defaultsCheckAbortRef.current === controller) defaultsCheckAbortRef.current = null;
    });
  };

  const modelChanged = (change: StewardModelChange) => {
    const next = { endpoint: change.endpoint, model: change.model, effort: change.effort };
    if (change.sessionApplied) {
      foregroundSyncAbort.current?.abort();
      setModelSettings(current => current && { ...current, selection: next });
    }
    if (!sessionRef.current || change.executorChanged) {
      pendingExecutorSyncRef.current = undefined;
      pendingModel.current = next;
      selectedAgentRef.current = change.endpoint;
    }
    if (!sessionRef.current || !change.executorChanged) return;
    reopenSession();
  };

  const sessionOwner = useRef(token);
  const coreDown = failure !== null;
  useEffect(() => {
    // Opened once per token. A core that was down when the page opened is retried once it is back;
    // a later status refresh does not open another session over the one already open.
    if (sessionOwner.current !== token) {
      sessionOwner.current = token;
      clearSession();
      pendingModel.current = undefined;
      pendingExecutorSyncRef.current = undefined;
      autoAlignedTargetRef.current = undefined;
      setExpectedProfile(undefined);
      reopenRequested.current = false;
      selectedAgentRef.current = undefined;
      autoRecoveredRef.current = false;
      setMenuOpen(false); setDragOver(false);
      updateNotes([]); setSelectionSheetText(null); setContextMenu(null); setError(null); setCapabilities(null);
      setMessages(deferSessionOpen ? [] : null);
    }
    if (deferSessionOpen && !reopenRequested.current) {
      if (!sessionRef.current && !turnRef.current) setMessages(current => current === null ? [] : current);
      return;
    }
    if (openingSession.current || coreDown || (sessionRef.current && openedFor.current === token)) return;
    let alive = true;
    openEffectAbortRef.current?.abort();
    const controller = new AbortController();
    openEffectAbortRef.current = controller;
    const gen = ++openEffectGenRef.current;
    setError(null);
    setCapabilities(null);
    if (!sessionRef.current) setMessages(null);
    openSession(controller.signal)
      .then(opened => {
        if (!alive || controller.signal.aborted || openEffectGenRef.current !== gen) return;
        if (openEffectAbortRef.current === controller) openEffectAbortRef.current = null;
        acceptOpened(opened);
        if (opened.activeTurn) attachActiveTurnRef.current(opened.sessionId, opened.activeTurn);
      })
      .catch(cause => {
        if (!alive || controller.signal.aborted || openEffectGenRef.current !== gen) return;
        void recordOpenFailure(cause, controller.signal);
      })
      .finally(() => {
        if (openEffectAbortRef.current === controller) openEffectAbortRef.current = null;
        if (alive && openEffectGenRef.current === gen) onOpened?.();
      });
    return () => {
      alive = false;
      controller.abort();
      if (openEffectAbortRef.current === controller) openEffectAbortRef.current = null;
    };
    // A core outage after the session opened surfaces in the send path.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, coreDown, deferSessionOpen, openRetry]);

  useEffect(() => {
    if (goalScope || typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const handle = (detail: ReturnType<typeof parseStewardDefaultsChangedDetail>) => {
      if (!detail || (detail.hostId ?? null) !== effectiveHostId) return;
      autoAlignedTargetRef.current = undefined;
      applyDefaultsChoiceRef.current(detail.choice);
    };
    const onChanged = (event: Event) => handle(parseStewardDefaultsChangedDetail((event as CustomEvent).detail));
    const onStorage = (event: StorageEvent) => {
      if (event.key === stewardDefaultsChanged) handle(parseStewardDefaultsChangedStorage(event.newValue));
    };
    window.addEventListener(stewardDefaultsChanged, onChanged);
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(stewardDefaultsChanged, onChanged);
      window.removeEventListener('storage', onStorage);
    };
  }, [goalScope, effectiveHostId]);

  useEffect(() => {
    flushPendingExecutorSyncRef.current();
  }, [turn?.state, sessionId, modelSaving, profileSaving, sessionOpening, followUpSending]);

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
  }, [sessionId, messages?.length, messages?.at(-1)?.id, turn?.state, turn?.steps.length, turn?.workSteps?.length, turn?.priorSegments?.length, turn?.answer, composerUnavailable,
    streamCardCount, recordScrollEnd, collapsed, queue?.length, notes.length, images.length, uploads.length, files.error]);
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
    abortFollowUp();
    attemptRef.current++;
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    foregroundSyncAbort.current?.abort();
    defaultsCheckAbortRef.current?.abort();
    olderAbortRef.current?.abort();
  }, []);

  const adoptTail = React.useCallback((id: string, snapshot: ManagerSessionSnapshot, settled = false) => {
    rememberTail(id, snapshot.managerTail);
    if (snapshot.modelSettings) setModelSettings(snapshot.modelSettings);
    setContextUsage(snapshot.contextUsage ?? null);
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
  }, [showTurn, updateHistoryPage]);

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
  const [showTeam, setShowTeam] = useState(false);
  const roster = [...new Set(members.filter(agent => agent && !/[@\s]/.test(agent)))];
  const receipts = useMemo(() => [...latest.values()].filter(item => item.goalId === goalId), [latest, goalId]);
  const teamAvailable = Boolean(goalScope && messages && (receipts.length || roster.length > 1 || showTeam));
  const teamOpen = teamAvailable && showTeam && !evidence;
  const [teamVisited, setTeamVisited] = useState(false);
  useLayoutEffect(() => {
    setShowTeam(false);
    setTeamVisited(false);
  }, [goalId, token]);
  useLayoutEffect(() => {
    if (!teamOpen) measureComposerClearance();
  }, [teamOpen]);
  const canAsk = (item: ManagerDelegation) => item.returnedRevision !== undefined
    && item.goalId === goalId && members.includes(item.agentId) && !/[@\s]/.test(item.agentId);
  const request = evidence?.request;
  const focusDraft = useRef(false);
  useLayoutEffect(() => {
    if (!request || !focusDraft.current) return;
    focusDraft.current = false;
    textareaRef.current?.focus();
    textareaRef.current?.select();
  }, [request]);
  const stale = request && (request.kind === 'plan'
    ? request.assignments.some(row => !roster.includes(row.agent))
    : !roster.includes(request.recipient) || request.sources.some(item =>
      !sameReturn(item, latest.get(delegationKey(item)))));
  // The first line follows a recipient, so a leading > there cannot hide a mention.
  const reply = request && messageBody(draft, notes);
  const evidenceError = stale ? t('loopx.delegation.changed')
    : reply && memberMentions('· ' + reply).size
      ? t('loopx.team.noMentions') : null;
  const beginRequest = (next: TeamRequest) => {
    if (busy || evidence || unconfirmedPost.current) return;
    focusDraft.current = true;
    setEvidence({request: next, savedDraft: draft, savedNotes: notes});
    setMentionRange(null);
    updateNotes([]);
    setDraft(t(next.kind === 'evidence' ? 'loopx.delegation.prompt'
      : next.kind === 'plan' ? 'loopx.team.planPrompt' : 'loopx.team.reviewPrompt'));
  };
  const restoreDraft = () => {
    if (!evidence) return;
    unconfirmedPost.current = null;
    setDraft(evidence.savedDraft);
    updateNotes(evidence.savedNotes);
    setEvidence(null);
    setMentionRange(null);
  };
  const evidenceAction = (item: ManagerDelegation) => {
    if (!canAsk(item) || latest.get(delegationKey(item)) !== item) return null;
    const selected = request?.kind === 'evidence' && request.sources[0].requestId === item.requestId;
    return <button type="button" className="text-btn steward-ask-evidence"
      aria-label={t('loopx.delegation.askMember', item.agentId)} aria-pressed={selected}
      disabled={busy || Boolean(evidence && !selected) || Boolean(unconfirmedPost.current)}
      onClick={() => {
        if (selected) textareaRef.current?.focus();
        else beginRequest({kind: 'evidence', recipient: item.agentId, sources: [item]});
      }}>
      <IconCornerUpLeft size={14} />{t('loopx.delegation.ask')}
    </button>;
  };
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
    if (attemptRef.current !== attempt || sessionRef.current !== id) return;
    // A queue acknowledgement can overtake the final history read. Supersede that read, never the stream.
    settling.current?.abort();
    const controller = new AbortController();
    settling.current = controller;
    // The stored history is the truth; the live turn is only its preview.
    const stillCurrent = () => !controller.signal.aborted && attemptRef.current === attempt
      && sessionRef.current === id && turnRef.current?.turnId === ended?.turnId;
    readManagerSessionSnapshot(token, id, controller.signal, { goalId, afterTurnId: ended?.turnId ?? null })
      .then(snapshot => {
        if (stillCurrent()) {
          adoptTail(id, snapshot, true);
          // The authoritative read can already contain the next external turn.
          // Its marker will intentionally suppress subsequent unchanged reads.
          const next = snapshot.activeTurn;
          if (next && next.turnId !== ended?.turnId) {
            if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
              lastForegroundSyncAt.current = 0;
            } else {
              attachActiveTurnRef.current(id, next);
            }
          } else if (pendingHead.current && pendingHead.current !== ended?.turnId) {
            // The terminal event can precede queue promotion. Observe the head only as a wake-up.
            // Core's next snapshot chooses the active stream, including when the head already finished.
            const head = pendingHead.current;
            pendingHead.current = undefined;
            const watcher = new AbortController();
            settling.current = watcher;
            const refresh = () => {
              if (watcher.signal.aborted || attemptRef.current !== attempt || turnRef.current) return;
              watcher.abort();
              finishTurn(null, id, attempt);
            };
            void streamManagerEvents(token, buildManagerTurnEventsPath(id, head), {
              signal: watcher.signal,
              onEvent: event => { if (event.kind === 'turn.started') refresh(); },
            }).then(refresh, refresh);
          }
          refreshSurface();
        }
      })
      .catch(() => {
        // The turn ended but the history did not come back; keep what streamed rather than blanking.
        if (!stillCurrent()) return;
        showTurn(ended?.answer ? { ...ended, state: 'idle', steps: [], workSteps: [] } : null);
      })
      .finally(() => {
        if (settling.current === controller) {
          settling.current = null;
          flushPendingExecutorSyncRef.current();
        }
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
            if (event.kind === 'turn.steered') {
              const ingress = event.payload?.client_ingress_id;
              if (typeof ingress === 'string' && ingress) observedSteerIdsRef.current.add(ingress);
              setSteered(undefined);
            }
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
    settling.current?.abort();
    settling.current = null;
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

  const sendInSession = async (
    text: string, attachments?: ComposerAttachments, followUp?: AbortSignal, steerTarget?: string,
  ) => {
    const pendingNotes = notesRef.current;
    const content = messageBody(text, pendingNotes, attachments?.images ?? []);
    let body = content;
    if (request?.kind === 'plan') {
      body = request.assignments.map(({agent, task}) => '@' + agent + ' ' + task).join('\n') + '\n\n' + content;
    } else if (request) {
      body = quoteMarkdown(request.sources.map((row, i) => {
        const excerpt = request.kind === 'review' && request.excerpts[i];
        return evidenceQuote(row) + (excerpt ? '\n' + excerpt : '');
      }).join('\n\n'))
        + '\n\n@' + request.recipient + ' ' + content;
    }
    const imageInput = attachments?.images.map(image => ({
      name: image.name, data_url: `data:${image.mimeType};base64,${image.data}`,
    })) ?? [];
    const fileRows = attachments?.uploads ?? [];
    const active = turnRef.current;
    const activeBusy = active !== null && active.state !== 'idle';
    const id = sessionRef.current;
    if ((!body && !imageInput.length && !fileRows.length) || (activeBusy && !followUp) || !id || failure) return;
    const sentUploads: ChatUpload[] = [];
    if (fileRows.length) {
      const attempt = attemptRef.current;
      setResolvingUploads(true);
      try {
        const receipts = await Promise.all(fileRows.map(row => files.upload(row, id)));
        if (followUp?.aborted || (!followUp && attemptRef.current !== attempt) || sessionRef.current !== id) return;
        for (const receipt of receipts) {
          if (!receipt) return;
          sentUploads.push(receipt);
        }
      } finally {
        setResolvingUploads(false);
      }
    }
    // A deferred open can outlive a removal even for image-only sends.
    if (attachments) {
      const current = files.snapshot();
      if (fileRows.some(row => !current.uploads.some(item => item.key === row.key))
        || attachments.images.some(image => !current.images.includes(image))) return;
    }
    const attachmentKey = attachmentIds(attachments?.images ?? [], sentUploads);
    const previous = unconfirmedPost.current;
    const retry = previous?.sessionId === id && previous.message === body && previous.attachmentKey === attachmentKey ? previous : null;
    // A retry must never cross from one endpoint or target to another.
    if (retry && retry.steerTarget !== steerTarget) return;
    const clientTurnId = retry?.clientTurnId ?? randomUuid();
    // The directory can disappear before fetch settles. Only an acknowledgement consumes the draft.
    unconfirmedPost.current = { sessionId: id, message: body, clientTurnId, attachmentKey, steerTarget };
    const post = (signal: AbortSignal) => sendManagerTurn(token, id, body, clientTurnId, signal, {
      attachments: imageInput, uploads: sentUploads.map(upload => upload.id), queue: Boolean(followUp),
    });
    const confirmed = () => {
      if (evidence) {
        setTeamVisited(false);
        setShowTeam(false);
        restoreDraft();
        return;
      }
      unconfirmedPost.current = null;
      if (attachments) {
        setDraft(current => current === text ? '' : current);
        files.remove(attachments);
      }
      updateNotes(notesRef.current.filter(note => !pendingNotes.includes(note)));
    };
    // A follow-up can outlive the active turn. Only a queue receipt can identify the next stream.
    if (followUp) {
      setError(null);
      try {
        setSteered(undefined);
        if (steerTarget) {
          steeredInputsRef.current = [
            ...steeredInputsRef.current.filter(item => item.id !== clientTurnId),
            { id: clientTurnId, turnId: steerTarget, message: body, images: imageInput, uploads: sentUploads },
          ];
          try {
            await steerOriginalTurn({ sessionId: id }, token, steerTarget, body, clientTurnId, followUp, imageInput);
          } catch (steerErr) {
            steeredInputsRef.current = steeredInputsRef.current.filter(item => item.id !== clientTurnId);
            throw steerErr;
          }
          if (followUp.aborted || sessionRef.current !== id) return;
          confirmed();
          const alreadyObserved = observedSteerIdsRef.current.has(clientTurnId)
            || Boolean(turnRef.current?.priorSegments?.some(seg => seg.steer.clientIngressId === clientTurnId));
          if (!alreadyObserved) setSteered(steerTarget);
          return;
        }
        const accepted = await post(followUp);
        if (followUp.aborted || sessionRef.current !== id) return;
        confirmed();
        setQueueRevision(n => n + 1);
        const current = turnRef.current;
        if (current?.turnId !== accepted.turnId) pendingHead.current ??= accepted.turnId;
        if (!current || current.state === 'idle' || settling.current) {
          foregroundSyncAbort.current?.abort();
          finishTurn(current, id, attemptRef.current);
        }
      } catch (cause) {
        if (followUp.aborted || sessionRef.current !== id) return;
        if (cause instanceof OriginalSteerRefused) {
          unconfirmedPost.current = null;
          setError(t('loopx.original.controlError'));
          return;
        }
        if (cause instanceof ManagerError && cause.body.delivery_state === 'not_delivered') unconfirmedPost.current = retry;
        setError(cause instanceof ManagerError && cause.status < 500 ? managerErrorText(cause) : t('loopx.stewardUnconfirmed'));
      }
      return;
    }
    // Only a turn still sending or streaming holds the conversation. One that ended without its history
    // coming back (a dropped stream, a failed read) stays on screen but does not block the next message.
    settling.current?.abort();
    settling.current = null;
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
    const startedAt = new Date(startedAtMs).toISOString();
    showTurn({ turnId: clientTurnId, eventsPath: '', state: 'sending', startedAt, steps: [], answer: '', error: null });
    if (isTouch) {
      textareaRef.current?.blur?.();
      setFocused(false);
    }
    setMessages(current => [...(current ?? []), {
      id: localId, role: 'user', text: body, createdAt: startedAt, turnId: null,
      ...(imageInput.length ? { images: imageInput } : {}),
      ...(sentUploads.length ? { uploads: sentUploads } : {}),
    }]);
    const postController = new AbortController();
    sendAbort.current = postController;
    try {
      const { turnId, eventsPath } = await post(postController.signal);
      if (!ownsAttempt()) return;
      confirmed();
      showTurn({ turnId, eventsPath, state: 'streaming', startedAt, steps: [], answer: '', error: null });
      void runStream(id, turnId, eventsPath, attempt);
    } catch (cause) {
      if (postController.signal.aborted || !ownsAttempt()) return;
      // A definite rejection applies to this attempt, never to an earlier ambiguous POST.
      if (cause instanceof ManagerError && cause.status < 500 && cause.status !== 408) {
        unconfirmedPost.current = retry;
      }
      if (cause instanceof ManagerError && cause.status === 409 && typeof cause.body.active_turn_id === 'string') {
        // A turn is already running (this page or the dashboard opened it); show it instead of failing.
        // This message was not sent: it goes back to the draft for after that turn.
        setMessages(current => (current ?? []).filter(m => m.id !== localId));
        setDraft(text.trim());
        updateNotes(pendingNotes);
        const turnId = cause.body.active_turn_id;
        const eventsPath = buildManagerTurnEventsPath(id, turnId);
        showTurn({ turnId, eventsPath, state: 'streaming', startedAt: new Date(Date.now()).toISOString(), steps: [], answer: '', error: null });
        void runStream(id, turnId, eventsPath, attempt);
        return;
      }
      showTurn(null);
      const message = managerErrorText(cause);
      setError(message);
      setMessages(current => (current ?? []).filter(m => m.id !== localId));
      setDraft(text.trim());
      updateNotes(pendingNotes);
    } finally {
      if (sendAbort.current === postController) sendAbort.current = null;
    }
  };

  /** Goal-reader entry does not create a chat session until the person actually sends. */
  const send = async (text: string, includeAttachments = false, alternate = false) => {
    if (expectedProfile || followUpPost.current || resolvingUploads || (includeAttachments && files.blocked)) return;
    if (request && (!includeAttachments || busy || evidenceError || !text.trim())) return;
    const preparedAttachments = includeAttachments ? files.snapshot() : undefined;
    const hasAttachments = Boolean(preparedAttachments?.images.length || preparedAttachments?.uploads.length);
    const active = turnRef.current;
    if ((!text.trim() && notesRef.current.length === 0 && !hasAttachments)
      || failure || profileSaving || modelSaving || openingSession.current) return;
    const retrySteer = includeAttachments ? retryTarget : undefined;
    if (retrySteer && (inputDisabled || sessionRef.current !== sessionId)) return;
    if (retrySteer || stoppable || (active && active.state !== 'idle')) {
      if (!includeAttachments || (!retrySteer && (!canQueue || active?.state !== 'streaming' || active.turnId !== activeId))) return;
      const steerTarget = retrySteer || (canSteer && steerPrimary !== alternate ? activeId : undefined);
      if (steerTarget && (preparedAttachments?.uploads.length
        || (!retrySteer && preparedAttachments?.images.length && !modelSettings?.steering?.images))) return;
      const controller = new AbortController();
      followUpPost.current = controller;
      setFollowUpSending(true);
      try {
        await sendInSession(text, preparedAttachments, controller.signal, steerTarget);
      } finally {
        if (followUpPost.current === controller) { followUpPost.current = null; setFollowUpSending(false); }
      }
      return;
    }
    if (sessionRef.current) { await sendInSession(text, preparedAttachments); return; }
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
          if (!controller.signal.aborted && text.trim()) setDraft(text.trim());
          return;
        }
        opened = recovered;
      }
      if (controller.signal.aborted) return;
      const matches = acceptOpened(opened);
      if (opened.activeTurn || !matches) {
        if (text.trim()) setDraft(text.trim());
        if (opened.activeTurn) attachActiveTurn(opened.sessionId, opened.activeTurn);
        return;
      }
      await sendInSession(text, preparedAttachments);
    } finally {
      if (openingSession.current === controller) { openingSession.current = null; setSessionOpening(false); }
    }
  };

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
    const profile = capabilities?.runtimeProfile ?? null;
    const alternatives = (capabilities?.availableAlternatives ?? []).map(alt => ({
      ...alt, willRestrict: requiresRestrictedProfile(profile, alt),
    })).sort((a, b) => Number(a.willRestrict) - Number(b.willRestrict));
    const isRestricted = profile === 'restricted';
    const unavailable = capabilities?.adapters.flatMap(alt => {
      const block = managerAdapterBlock(alt);
      if (!block) return [];
      const hint = block.kind === 'managedGoalOnly' && alt.trustedOwnerStewardSupported && isRestricted
        ? t('loopx.stewardAgentTrustedOwnerRequired', alt.displayName)
        : block.kind === 'managedGoalOnly' ? t('loopx.stewardAgentManagedGoalOnly', alt.displayName)
        : block.kind === 'notInstalled' ? t('loopx.stewardAgentNotInstalled', alt.displayName, block.executable)
        : block.kind === 'needEnv' ? t('loopx.stewardAgentNeedEnv', alt.displayName, block.variable)
        : t('loopx.stewardAgentUnavailable', alt.displayName);
      return [<span key={alt.agentId} className="steward-agent-state">{hint}</span>];
    }) ?? [];
    return <div className="steward-chat-failure">
      <p role="alert">{error}</p>
      {isRestricted && (
        <p className="steward-chat-failure-notice">
          {t('loopx.stewardCurrentProfile')}
        </p>
      )}
      <div className="steward-chat-failure-actions">
        <button type="button" className="ghost" disabled={switchingAgent !== null} onClick={() => {
          setOpenRetry(previous => previous + 1);
        }}>{t('common.retry')}</button>
        {isRestricted && (
          <button type="button" className="ghost" disabled={switchingAgent !== null} onClick={() => {
            setSwitchingAgent('restore-profile');
            restoreTrustedOwnerProfile(token)
              .then(() => readManagerCapabilities(token, null))
              .then(setCapabilities)
              .catch(cause => recordOpenFailure(cause))
              .finally(() => setSwitchingAgent(null));
          }}>{t('loopx.stewardRestoreTrustedOwner')}</button>
        )}
        {alternatives.map(alt => (
          <button key={alt.agentId} type="button" className={alt.willRestrict ? 'ghost' : 'primary'}
            disabled={switchingAgent !== null} onClick={() => {
              setSwitchingAgent(alt.agentId); setError(null); setMessages(null);
              switchManagerAgent(token, alt.agentId, capabilities)
                .then(opened => {
                  selectedAgentRef.current = alt.agentId;
                  pendingModel.current = undefined;
                  setCapabilities(null);
                  acceptOpened(opened);
                  if (opened.activeTurn) attachActiveTurn(opened.sessionId, opened.activeTurn);
                })
                .catch(cause => recordOpenFailure(cause))
                .finally(() => setSwitchingAgent(null));
            }}>
            {alt.willRestrict ? t('loopx.stewardSwitchAgentRestricted', alt.displayName) : t('loopx.stewardSwitchAgent', alt.displayName)}
          </button>
        ))}
      </div>
      {unavailable.length > 0 && <details className="steward-unavailable">
        <summary>{t('loopx.stewardUnavailableAgents')}</summary>
        {unavailable}
      </details>}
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
  const waiting = new Set(queue?.map(row => row.turnId));
  const visible = waiting.size ? messages?.filter(m => m.role !== 'user' || !m.turnId || !waiting.has(m.turnId)) : messages;
  const groupedMessages = visible ? groupStewardMessages(managerCardMessages(visible)) : null;
  const processFor = storedTurnWork(messages, token, sessionId, turn?.turnId, recordScrollEnd, {
    roots,
    onOpenFile,
  });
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
    {teamAvailable && !request && <div className="gt-nav" role="group" aria-label={t('loopx.goalSteward.title')}>
      <button type="button" aria-pressed={!teamOpen} onClick={() => setShowTeam(false)}>{t('loopx.team.chat')}</button>
      <button type="button" aria-pressed={teamOpen} disabled={busy && !localLead} onClick={() => {setTeamVisited(true); setShowTeam(true);}}>
        <IconAgents size={16}/>{t('loopx.team.title')}<span>{receipts.length || roster.length}</span>
      </button>
    </div>}
    {teamVisited && teamAvailable && messages && <GoalTeam hidden={!teamOpen} goal={goalScope?.title || goalId || ''} rows={receipts}
      lead={localLead && sessionId ? {token, session:sessionId, sync:syncOnForeground, onQuote: quote => {
        if (busy || unconfirmedPost.current) return;
        addLocalNote(quote);
        if (!draft.trim()) setDraft(t('loopx.compare.prompt'));
        setShowTeam(false);
        requestAnimationFrame(() => textareaRef.current?.focus());
      }} : undefined}
      members={roster} messages={messages} disabled={busy || Boolean(unconfirmedPost.current)}
      partialHistory={!!historyPage?.prevCursor} onLoad={() => void loadEarlierHistory()}
      loading={loadingOlder} loadError={loadOlderError} onDraft={beginRequest}/>}
    {empty && !teamOpen ? <div className="steward-greeting">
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
    <div className="steward-messages" ref={messagesRef} data-note-target={noteTargetKey} hidden={empty || teamOpen} {...gestures} onScroll={recordScrollEnd}>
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
        : groupedMessages
          .filter(entry => {
            if (!turn?.priorSegments?.length || entry.kind === 'background_fold') return true;
            return !turn.priorSegments.some(segment => matchesTurnSteerMarker(entry.message, turn.turnId, segment.steer));
          })
          .map(entry => entry.kind === 'background_fold'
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
                    <Delegations message={m} inGoal={Boolean(goalScope)} action={evidenceAction} />
                  </div>
                ))}
              </div>
            </details>
          )
          : entry.message.role === 'error' ? (
              <div key={entry.message.id} className="row assistant" data-message-key={entry.message.id}>
                {processFor(entry.message)}
                <p className="goal-failure"><strong>{t('status.error')}</strong> · {entry.message.text}</p>
              </div>
            ) : entry.message.role === 'user'
            ? (() => {
                const noted = splitNotes(entry.message.text);
                const { quote, body } = noted.notes.length > 0 ? { quote: null, body: noted.body } : splitUserQuote(noted.body);
                return (
                  <div key={entry.message.id} className="row user" data-message-key={entry.message.id}>
                    {noted.notes.length > 0 ? (
                      <SentNotes
                        notes={noted.notes}
                        images={entry.message.images?.map(image => ({ name: image.name, url: image.data_url }))}
                        onOpenImage={entry.message.images?.length ? (imgIdx) => setSentNoteGallery({
                          images: entry.message.images!.map(image => ({ name: image.name, url: image.data_url })),
                          index: imgIdx,
                        }) : undefined}
                      />
                    ) : null}
                    {quote !== null ? <div className="bubble-quote" title={quote}>{quote}</div> : null}
                    {entry.message.images?.length ? <ImageStrip images={entry.message.images.map(image => ({
                      name: image.name, url: image.data_url,
                    }))} /> : null}
                    {entry.message.uploads?.length ? <div className="steward-history-files">
                      {entry.message.uploads.map(upload => <HistoryUploadChip key={upload.id} upload={upload} token={token} />)}
                    </div> : null}
                    {body ? <div className="bubble">{body}</div> : null}
                    <Delegations message={entry.message} inGoal={Boolean(goalScope)} action={evidenceAction} />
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
                <Delegations message={entry.message} inGoal={Boolean(goalScope)} action={evidenceAction} />
                <StewardMessageActions
                  text={entry.message.text}
                  createdAt={entry.message.createdAt}
                  onQuote={(snippet) => addLocalNote(snippet)}
                  moreActions={messageActionsFor(entry.message.text)}
                />
              </Fragment>)}
      {turn ? <>
        {turn.priorSegments?.map((segment, index) => {
          const matchedMsg = messages?.find(message => matchesTurnSteerMarker(message, turn.turnId, segment.steer));
          const cached = segment.steer.clientIngressId
            ? steeredInputsRef.current.find(item => item.turnId === turn.turnId && item.id === segment.steer.clientIngressId)
            : undefined;
          const rawText = matchedMsg?.text?.trim()
            ? matchedMsg.text
            : cached?.message?.trim()
              ? cached.message
              : segment.steer.message?.trim()
                ? segment.steer.message
                : '';
          const steerImages = matchedMsg?.images?.length ? matchedMsg.images : cached?.images;
          const steerUploads = matchedMsg?.uploads?.length ? matchedMsg.uploads : cached?.uploads;
          const noted = splitNotes(rawText);
          const { quote, body } = noted.notes.length > 0 ? { quote: null, body: noted.body } : splitUserQuote(noted.body);
          const hasMedia = Boolean(steerImages?.length || steerUploads?.length);
          return (
            <Fragment key={`${turn.turnId}:seg:${index}:${segment.steer.id}`}>
              {segment.workSteps.length > 0 ? (
                <StewardWorkSteps
                  statusSteps={segment.steps}
                  steps={segment.workSteps}
                  earlierSteps={segment.earlierSteps}
                  turnState="idle"
                  live={false}
                  startedAt={segment.startedAt}
                  endedAt={segment.endedAt}
                  roots={roots}
                  onOpenFile={onOpenFile}
                />
              ) : null}
              {segment.answer ? <div className="row assistant">
                <EntityMarkdown
                  text={segment.answer}
                  done
                  entityIndex={entityIndex}
                  onOpenEntity={handleEntityOpen}
                  onOpenThread={onOpenThread}
                  className="markdown"
                />
              </div> : null}
              <div
                className="row user original-steered-message original-steered-live"
                data-original-steered="true"
                data-steer-id={segment.steer.clientIngressId || segment.steer.id || undefined}
              >
                <span className="original-steered-badge" data-original-steered-badge="true">
                  {t('loopx.original.steeredBadge')}
                </span>
                {noted.notes.length > 0 ? (
                  <SentNotes
                    notes={noted.notes}
                    images={steerImages?.map(image => ({ name: image.name, url: image.data_url }))}
                    onOpenImage={steerImages?.length ? (imgIdx) => setSentNoteGallery({
                      images: steerImages.map(image => ({ name: image.name, url: image.data_url })),
                      index: imgIdx,
                    }) : undefined}
                  />
                ) : null}
                {quote !== null ? <div className="bubble-quote" title={quote}>{quote}</div> : null}
                {steerImages?.length ? <ImageStrip images={steerImages.map(image => ({
                  name: image.name, url: image.data_url,
                }))} /> : null}
                {steerUploads?.length ? <div className="steward-history-files">
                  {steerUploads.map(upload => <HistoryUploadChip key={upload.id} upload={upload} token={token} />)}
                </div> : null}
                {body
                  ? <div className="bubble">{body}</div>
                  : !hasMedia
                    ? <div className="bubble">{matchedMsg?.hasAttachments
                        ? <span className="original-attachment-placeholder">{t('loopx.original.attachmentPlaceholder')}</span>
                        : t('loopx.original.steerSent')}</div>
                    : null}
              </div>
            </Fragment>
          );
        })}
        {turn.state === 'sending' || turn.state === 'streaming' || turn.state === 'stopping' || turn.steps.length > 0 || (turn.workSteps?.length ?? 0) > 0 ? (
          <StewardWorkSteps
            key={`${turn.turnId}:seg:${turn.priorSegments?.length ?? 0}`}
            statusSteps={turn.steps}
            steps={turn.workSteps ?? []}
            earlierSteps={turn.earlierSteps}
            turnState={turn.state}
            live={turn.state === 'sending' || turn.state === 'streaming' || turn.state === 'stopping'}
            stopping={turn.state === 'stopping'}
            startedAt={turn.segmentStartedAt ?? turn.startedAt}
            endedAt={turn.endedAt}
            roots={roots}
            onOpenFile={onOpenFile}
          />
        ) : null}
        {turn.answer ? <div className={`row assistant${turn.state === 'streaming' ? ' streaming' : ''}`}>
          <EntityMarkdown
            text={turn.answer}
            done={false}
            entityIndex={entityIndex}
            onOpenEntity={handleEntityOpen}
            onOpenThread={onOpenThread}
            className="markdown"
          />
        </div> : null}
        {turn.error ? <div className="row channel-note"><span role="alert">{turn.error}</span></div> : null}
      </> : null}
      {steered && steered === activeId && !hasComposerContent ? <div className="row channel-note"><span role="status">{t('loopx.original.steerSent')}</span></div> : null}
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
    <div className="steward-composer-slot" ref={composerSlotRef} hidden={teamOpen}>
      <div className="steward-composer-inner">
        {request ? (
          <div className="steward-evidence">
            <IconCornerUpLeft size={16} />
            <div className="note-body">
              <strong className="note-comment">{request.kind === 'plan' ? t('loopx.team.planDraft', request.assignments.length)
                : t(request.kind === 'review' ? 'loopx.team.reviewMember' : 'loopx.delegation.askMember', request.recipient)}</strong>
              {request.kind === 'plan'
                ? request.assignments.map(row => <span className="note-quote" key={row.agent}>@{row.agent} · {row.task}</span>)
                : request.sources.map((row, i) => <span className="note-quote" key={row.requestId} title={evidenceQuote(row)}>
                    {request.kind === 'review' ? row.agentId + ' · ' : ''}{(request.kind === 'review' && request.excerpts[i]) || redactRawPathsInText(row.purpose || row.requestId)}
                  </span>)}
            </div>
            <button type="button" className="quote-remove" disabled={busy || resolvingUploads}
              aria-label={t('loopx.team.cancel')} title={t('loopx.team.cancel')}
              onClick={() => { restoreDraft(); textareaRef.current?.focus(); }}><IconClose size={16} /></button>
          </div>
        ) : members.length ? (
          <div className="goal-steward-members" role="group" aria-label={t('loopx.delegation.to')}>
            <span>{t('loopx.delegation.to')}</span>
            {(matches.length ? matches : members).map(agent => (
              <button key={agent} type="button" disabled={inputDisabled}
                aria-pressed={selectedMembers?.has(agent)} data-active={agent === matches[mentionIndex] || undefined}
                onClick={() => chooseMember(agent)}>{agent}</button>
            ))}
          </div>
        ) : null}
        {evidenceError && <div role="alert" className="steward-evidence-error">{evidenceError}</div>}
        <form className="composer steward-composer" onSubmit={event => { event.preventDefault(); void send(draft, true); }}>
          {expectedProfile && sessionId ? <div className="steward-chat-failure-actions">
            <span role="alert">{t('loopx.permissionShield.mismatch')}</span>
            <button type="button" className="ghost" disabled={switchingBlocked}
              onClick={() => reopenSession(expectedProfile)}>{t('loopx.permissionShield.reopen')}</button>
          </div> : null}
          <div className="composer-anchor" ref={composerAnchorRef}>
            <input ref={imagePickerRef} type="file" accept="image/*" multiple hidden
              onChange={event => {
                void addImages(Array.from(event.target.files ?? []));
                event.target.value = '';
              }} />
            <input ref={filePickerRef} type="file" multiple hidden
              onChange={event => {
                addUploadFiles(Array.from(event.target.files ?? []));
                event.target.value = '';
              }} />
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
              className={`composer-box${collapsed ? ' collapsed' : ''}${dragOver ? ' is-drag-over' : ''}`}
              onDragOver={event => {
                if (!Array.from(event.dataTransfer.types).includes('Files')) return;
                event.preventDefault();
                event.dataTransfer.dropEffect = 'copy';
                setDragOver(true);
              }}
              onDragLeave={event => {
                if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragOver(false);
              }}
              onDrop={event => {
                if (!event.dataTransfer.files.length) return;
                event.preventDefault();
                setDragOver(false);
                const files = Array.from(event.dataTransfer.files);
                const droppedImages: File[] = [], droppedFiles: File[] = [];
                for (const file of files) (coerceImageFile(file) ? droppedImages : droppedFiles).push(file);
                if (droppedImages.length) void addImages(droppedImages);
                if (droppedFiles.length) addUploadFiles(droppedFiles);
              }}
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
              onFocus={event => {
                // Focus in a portaled panel (permission/model/context ring) bubbles through this composer.
                // Check each selector separately so narrow test doubles and real elements both match,
                // and the collapsed phone pill never expands (no height jump) for any of them.
                const target = event?.target as { closest?: (selector: string) => unknown } | null | undefined;
                const closest = target?.closest;
                if (typeof closest === 'function' && [
                  '.steward-permission-trigger', '.steward-permission-panel',
                  '.steward-model-trigger', '.steward-model-panel', '.usage-trigger',
                ].some(selector => closest(selector))) return;
                leaving.current?.();
                leaving.current = null;
                setFocused(true);
              }}
              onBlur={(e) => {
                if (!ownsTarget(e.relatedTarget) && boxPress.current === null) leave();
              }}
            >
              <span className="composer-sheen" aria-hidden="true" />
              {queue?.length ? (
                <div className="queue steward-queue" aria-label={t('composer.queued')} aria-live="polite">
                  {queue.map(row => <div key={row.turnId} className="queue-item">
                    <span className="queue-badge">{t('composer.queue')}</span>
                    <span className="queue-text" dir="auto">{row.preview || t('composer.attachments')}</span>
                  </div>)}
                </div>
              ) : null}
              {queue === null && <button type="button" className="queue-error" onClick={() => setQueueRevision(n => n + 1)}>
                {t('loopx.stewardQueueUnavailable')} · {t('common.retry')}
              </button>}
              {notes.length > 0 ? (
                <div className="notes" aria-label={t('composer.notes', notes.length)}>
                  {notes.map((n, i) => {
                    const boundImages = (n.attachedImageIds ?? [])
                      .map((imgId) => {
                        const idx = files.images.findIndex(img => img.id === imgId);
                        return idx >= 0 ? { image: files.images[idx]!, index: idx } : null;
                      })
                      .filter((entry): entry is { image: (typeof files.images)[number]; index: number } => entry !== null);
                    return (
                    <div key={n.id} className="note-strip">
                      <span className="note-num">{i + 1}</span>
                      <span className="note-body">
                        {n.file ? <span className="note-file" title={n.file}>{n.file}</span> : null}
                        <span className="note-quote" data-multiline={n.quote.includes('\n')} title={n.quote}>{n.quote}</span>
                        {n.comment ? <span className="note-comment">{n.comment}</span> : null}
                      </span>
                      {boundImages.length > 0 && (
                        <button
                          type="button"
                          className="note-attached-chip with-thumbs"
                          aria-label={t('composer.noteAttachedLabel', boundImages.length)}
                          title={t('files.preview')}
                          onMouseDown={(e) => e.preventDefault()}
                          onClick={() => setNotePreviewIndex(boundImages[0]!.index)}
                        >
                          <span className="note-attached-thumbs">
                            {boundImages.slice(0, 3).map(entry => (
                              <img key={entry.image.id} src={entry.image.previewUrl} alt="" draggable={false} />
                            ))}
                          </span>
                          <span>{t('composer.noteAttached', boundImages.length)}</span>
                        </button>
                      )}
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
                    );
                  })}
                </div>
              ) : null}
              <AttachmentDraft files={files} session={writableSession} onRemoveImage={removeImageFromDraft} />
              {notePreviewIndex !== null && files.images[notePreviewIndex] ? (
                <Lightbox
                  images={files.images.map(image => ({ name: image.name, url: image.previewUrl }))}
                  initialIndex={notePreviewIndex}
                  onClose={() => setNotePreviewIndex(null)}
                />
              ) : null}
              <textarea
                ref={textareaRef}
                rows={1}
                value={draft}
                placeholder={request?.kind === 'evidence' ? t('loopx.delegation.placeholder') : goalScope ? t('loopx.goalSteward.ask') : t('loopx.stewardAskInput')}
                disabled={inputDisabled}
                aria-label={t('composer.message')}
                aria-controls={mentionActive ? mentionId : undefined}
                aria-activedescendant={activeMentionId}
                onChange={event => {
                  const nextValue = event.target.value;
                  unconfirmedPost.current = null;
                  setDraft(nextValue);
                  if (!request && (canLookupSessions || members.length)) {
                    const start = typeof event.target.selectionStart === 'number' ? event.target.selectionStart : nextValue.length;
                    const end = typeof event.target.selectionEnd === 'number' ? event.target.selectionEnd : start;
                    const quoting = goalScope && nextValue.slice(nextValue.lastIndexOf('\n', start - 1) + 1, start).trimStart().startsWith('>');
                    const found = quoting ? null : mentionAt(nextValue, start, end);
                    setMentionIndex(0);
                    setMentionRange(found);
                    if (found) setPickerOpen(false);
                  }
                }}
                onPaste={event => {
                  const clipboard = event.clipboardData;
                  const pastedImages = clipboardImageFiles(clipboard);
                  const pastedFiles = Array.from(clipboard?.files ?? [])
                    .filter(file => coerceImageFile(file) === null);
                  if (!pastedImages.length && !pastedFiles.length) return;
                  event.preventDefault();
                  if (pastedImages.length) void addImages(pastedImages);
                  if (pastedFiles.length) addUploadFiles(pastedFiles);
                }}
                onSelect={event => {
                  if (goalScope && mentionRange && event.currentTarget.selectionStart !== mentionRange.end) setMentionRange(null);
                }}
                onKeyDown={event => {
                  if (request && event.key === 'Escape' && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    if (!busy && !resolvingUploads) restoreDraft();
                    return;
                  }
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
                  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    void send(draft, true, event.metaKey || event.ctrlKey);
                  }
                }}
              />
              <div className="composer-bar">
                <Popover
                  label={t('loopx.stewardAdd')}
                  triggerRef={plusButtonRef}
                  triggerClassName={`steward-add-btn tool-btn${collapsed ? ' icon-only' : ''}`}
                  triggerTitle={t('loopx.stewardAdd')}
                  triggerLabel={t('loopx.stewardAdd')}
                  triggerTestId="steward-plus-btn"
                  panelClassName="composer-add-menu steward-add-menu"
                  placement="above"
                  align="start"
                  disabled={inputDisabled}
                  trigger={<IconPlus size={19} />}
                  onOpen={() => {
                    setMentionRange(null);
                    setPickerOpen(false);
                    setFocused(true);
                  }}
                  onOpenChange={setMenuOpen}
                >
                  {close => <div className="composer-menu-list">
                    <button type="button" role="menuitem" className="pop-item" onClick={() => {
                      close();
                      imagePickerRef.current?.click();
                    }}>
                      <span className="pop-item-icon"><IconImage size={18} /></span>
                      <span className="pop-item-text"><span className="pop-item-label">{t('loopx.stewardAddImage')}</span></span>
                    </button>
                    <button type="button" role="menuitem" className="pop-item" onClick={() => {
                      close();
                      filePickerRef.current?.click();
                    }}>
                      <span className="pop-item-icon"><IconFile size={18} /></span>
                      <span className="pop-item-text"><span className="pop-item-label">{t('loopx.stewardUploadFile')}</span></span>
                    </button>
                    {canLookupSessions && narrow ? <>
                      <div className="pop-divider" />
                      <button type="button" role="menuitem" className="pop-item" onClick={() => {
                        close();
                        setPickerQuery('');
                        setPickerOpen(true);
                        setMentionRange(null);
                        setFocused(true);
                      }}>
                        <span className="pop-item-icon steward-plus-at" aria-hidden="true">@</span>
                        <span className="pop-item-text"><span className="pop-item-label">{t('loopx.stewardReferenceSession')}</span></span>
                      </button>
                    </> : null}
                  </div>}
                </Popover>
                {!goalScope && sessionId && modelSettings?.runtimeProfile && !modelSettings.original &&
                  <StewardPermissionShield token={token} hostId={hostId} sessionId={sessionId}
                    profile={modelSettings.runtimeProfile} executorId={modelSettings.observed.endpoint}
                    busy={turnBusy || followUpSending || resolvingUploads || files.preparing} saving={profileSaving}
                    onSavingChange={setProfileSaving} onReopen={reopenSession} />}
                {canLookupSessions ? (
                  <button
                    type="button"
                    className={`steward-mention-btn tool-btn${collapsed ? ' icon-only steward-mention-aux' : ''}`}
                    disabled={inputDisabled}
                    aria-expanded={mentionActive}
                    aria-label={t('loopx.stewardMentionTitle')}
                    title={t('loopx.stewardMentionTitle')}
                    onMouseDown={event => event.preventDefault()}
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
                {(sessionId || deferSessionOpen) && <StewardModelPicker
                  token={token} hostId={hostId} sessionId={sessionId}
                  busy={busy || resolvingUploads || files.preparing} editable={!modelSettings?.original}
                  localManager={!goalScope} adapters={capabilities?.adapters}
                  sessionSelection={modelSettings?.selection} modelSettingsSupported={modelSettings?.supported}
                  onSavingChange={setModelSaving} onModelChanged={modelChanged}
                />}
                <ContextUsageMeter
                  contextUsage={contextUsage}
                  threadId={sessionId ?? ''}
                  running={stoppable}
                />
                {stoppable ? <button type="button" className="send-btn stop" onClick={stop} disabled={turn?.state === 'stopping'} aria-label={t('composer.stop')} title={t('composer.stopTurn')}><IconStop size={16} /></button> : null}
                {retryTarget ? <button type="submit" className="send-btn retry-steer"
                  disabled={inputDisabled || followUpSending || files.blocked || resolvingUploads}
                  aria-label={t('common.retry')} title={t('loopx.stewardUnconfirmed')}>{t('common.retry')}</button>
                  : canQueue && hasComposerContent ? <SplitSendButton
                    mode={steerPrimary ? 'steer' : 'queue'} canSteer={canSteer}
                    disabled={inputDisabled || followUpSending || files.blocked || resolvingUploads}
                    onModeChange={mode => {
                      setSteerTurn(mode === 'steer' ? activeId : undefined);
                      textareaRef.current?.focus?.();
                    }}
                  /> : !stoppable ? <button type="submit" className="send-btn"
                    disabled={busy || !!evidenceError || (request ? !draft.trim() : !hasComposerContent) || messages === null || files.blocked || resolvingUploads}
                    aria-label={t('common.send')}><IconSend size={16} /></button> : null}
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
    {sentNoteGallery ? (
      <Lightbox
        images={sentNoteGallery.images}
        initialIndex={sentNoteGallery.index}
        onClose={() => setSentNoteGallery(null)}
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
    if (cause.code === 'bad_turn_answer') return t('loopx.stewardUnconfirmed');
    if (cause.status === 502 || cause.body.error === 'loopx_core_unavailable') return t('loopx.coreDown');
    if (cause.code === 'wrong_manager_session') return t('loopx.stewardSessionUnavailable');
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
