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
import type { Api, StewardLedgerItem, StewardLedgerPhase, StewardSessionFindHit, StewardSessionsFindResult, StewardSurfaceSnapshot } from '../api';
import { editMemberMention, memberMentions, mentionAt } from '../mentions';
import { IconCheck, IconClose, IconCopy, IconFile, IconImage, IconPlus, IconQuote, IconRead, IconSend, IconStop } from './icons';
import { Lightbox } from './Lightbox';
import { Popover } from './Popover';
import { SplitSendButton, type SplitSendMode } from './SplitSendButton';
import { clipboardImageFiles } from './OriginalConversationComposer';
import { coerceImageFile, downloadBlob, prepareImage, type PreparedImage } from '../images';
import { sizeLabel } from '../files';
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
import {
  applyManagerEvent, applyOlderManagerHistoryPage, buildManagerTurnEventsPath,
  hasPendingGoalReturns, interruptManagerTurn, loadOlderManagerHistory, managerCardMessages, openGoalStewardSession, openManagerSession,
  readManagerCapabilities, readManagerSessionSnapshot, reconcileManagerSnapshot, refreshManagerTail,
  restoreTrustedOwnerProfile, selectUnconfiguredStewardAutoRecovery, sendManagerTurn,
  managerAdapterBlock, streamManagerEvents, switchManagerAgent, uploadStewardFile,
  steerManagerTurn,
  proxyPathOfCorePath,
  ManagerError, TRUSTED_OWNER_ENDPOINTS,
  type ChatImage, type ChatUpload,
  type ManagerActiveTurn, type ManagerCapabilities, type ManagerEvent,
  type ManagerHistoryGap, type ManagerHistoryPage, type ManagerSessionSnapshot,
  type ManagerDelegation, type ManagerMessage, type ManagerTurn,
} from '../loopx/manager';
import type { LoopxStatusFailure } from '../loopx/status';
import { StewardModelPicker, type StewardModelChange, type StewardModelChoice } from './StewardModelPicker';
import { StewardPermissionShield, StewardProfileRefreshError, type StewardRuntimeProfile } from './PermissionShield';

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

const MAX_STEWARD_IMAGES = 4;
const MAX_STEWARD_UPLOADS = 10;
const MAX_STEWARD_UPLOAD_BYTES = 25 * 1024 * 1024;

type PendingUpload = {
  key: string;
  file: File;
  name: string;
  size: number;
  mimeType: string;
  status: 'pending' | 'uploading' | 'ready' | 'error';
  upload?: ChatUpload;
  /** Session the published receipt belongs to; null before the first upload or after a session switch. */
  sessionId: string | null;
};

type ComposerAttachments = {
  images: ChatImage[];
  uploads: PendingUpload[];
  /** Stable local image identities; equal-looking files are still distinct attachments. */
  localImageKey?: string;
  /** Stable PreparedImage ids captured in the send snapshot for selective confirmation removal. */
  imageIds?: string[];
  /** Stable PendingUpload keys captured in the send snapshot for selective confirmation removal. */
  uploadKeys?: string[];
};

/**
 * Focus inside a Steward model/permission control or its popover panel must never expand
 * the collapsed 390px composer. Popover panels are portaled to <body> but their focus still
 * bubbles through the React tree into the composer-box onFocus handler, so the exemption
 * has to match the panel classes themselves, not only the trigger buttons.
 */
export const STEWARD_FOCUS_KEEP_COLLAPSED_SELECTOR = [
  '.steward-model-trigger',
  '.steward-permission-trigger',
  '.steward-model-panel',
  '.steward-permission-panel',
].join(', ');

/** Duck-typed closest check so the guard is unit-testable with plain event targets. */
export function stewardFocusStaysCollapsed(target: unknown): boolean {
  if (!target || typeof target !== 'object') return false;
  const closest = (target as { closest?: unknown }).closest;
  if (typeof closest !== 'function') return false;
  try {
    return Boolean((closest as (selector: string) => unknown).call(target, STEWARD_FOCUS_KEEP_COLLAPSED_SELECTOR));
  } catch {
    return false;
  }
}

/**
 * A receipt is reusable only when it is ready and was published to the exact session about
 * to receive the turn. Anything bound to another session (or never uploaded) must re-upload.
 */
export function uploadReceiptUsableForSession(
  row: Pick<PendingUpload, 'status' | 'upload' | 'sessionId'>,
  sessionId: string,
): boolean {
  return row.status === 'ready' && Boolean(row.upload) && row.sessionId === sessionId;
}

/** One optimistic row in the compact steward queue strip above the composer. */
export interface StewardQueueEntry {
  key: string;
  clientTurnId: string;
  /** Core turn id returned by the 202 acceptance; matches `activeTurn.turnId` once promoted. */
  turnId: string;
  text: string;
  createdAt: string;
}

/** Executors known to support live `turns/:tid/steer` insertion. */
const LIVE_STEER_EXECUTORS = new Set(['codex', 'agy-cli', 'agy', 'pi']);

/**
 * Whether the active Steward executor can accept a live steering insertion.
 * An explicit Core `steering` boolean on the matching adapter wins (including
 * `false` for legacy executors); when Core leaves it undefined we fall back to
 * the known live-steering executor set.
 */
export function stewardExecutorSupportsSteering(
  executorId: string | null | undefined,
  capabilities?: ManagerCapabilities | null,
): boolean {
  const id = (executorId ?? '').trim().toLowerCase();
  if (!id) return false;
  const adapter = capabilities?.adapters.find(candidate =>
    candidate.agentId.trim().toLowerCase() === id);
  if (adapter && typeof adapter.steering === 'boolean') return adapter.steering;
  return LIVE_STEER_EXECUTORS.has(id);
}

/** A queued row is delivered once Core promotes its turn or echoes its client id in history. */
export function stewardQueueEntryDelivered(
  entry: StewardQueueEntry,
  activeTurnId: string | null | undefined,
  history: readonly ManagerMessage[] | null,
): boolean {
  if (activeTurnId && (activeTurnId === entry.turnId || activeTurnId === entry.clientTurnId)) return true;
  return Boolean(history?.some(message =>
    message.role === 'user'
    && (message.clientTurnId === entry.clientTurnId || message.turnId === entry.turnId)));
}

function ImageStrip({ images, onRemove }: {
  images: { name: string; url: string }[];
  onRemove?: (index: number) => void;
}) {
  const [preview, setPreview] = useState<number | null>(null);
  if (!images.length) return null;
  return <div className={`steward-image-strip${onRemove ? ' is-draft' : ' is-history'}`}>
    {images.map((image, index) => <div className="steward-image-thumb" key={`${image.name}-${index}`}>
      <button type="button" className="steward-image-view" aria-label={t('preview.label', image.name)}
        onClick={() => setPreview(index)}>
        <img src={image.url} alt={image.name} />
      </button>
      {onRemove ? <button type="button" className="steward-image-remove"
        aria-label={t('composer.remove', image.name)} onClick={() => onRemove(index)}>
        <IconClose size={12} />
      </button> : null}
    </div>)}
    {preview !== null ? <Lightbox images={images.map(image => ({ name: image.name, url: image.url }))}
      initialIndex={preview} onClose={() => setPreview(null)} /> : null}
  </div>;
}

function HistoryUploadChip({ upload, token }: { upload: ChatUpload; token: string | undefined }) {
  const [downloading, setDownloading] = useState(false);
  const [failed, setFailed] = useState(false);
  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    setFailed(false);
    try {
      const response = await fetch(proxyPathOfCorePath(upload.download_url), {
        headers: { Authorization: `Bearer ${token ?? ''}` },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      downloadBlob(await response.blob(), upload.name);
    } catch {
      setFailed(true);
    } finally {
      setDownloading(false);
    }
  };
  return <button type="button" className={`steward-file-chip is-download${failed ? ' has-error' : ''}`}
    onClick={() => void download()} disabled={downloading}
    title={failed ? t('loopx.stewardDownloadFailed') : upload.name}
    aria-label={t('uploads.download', upload.name)}>
    <IconFile size={16} />
    <span className="steward-file-name">{upload.name}</span>
    <span className="steward-file-size">{downloading ? t('uploads.loading') : sizeLabel(upload.size)}</span>
  </button>;
}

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
      JSON.stringify(left.delegations) !== JSON.stringify(right.delegations) ||
      JSON.stringify(left.images) !== JSON.stringify(right.images) ||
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

/** Keep unsent text, references and retry identity together when a directory read hides the sender. */
export function useStewardDraft(token: string | undefined, initialDraft = '') {
  const [draft, setDraft] = useState(initialDraft);
  const [notes, setNotes] = useState<DraftNote[]>([]);
  const noteSeqRef = useRef(0);
  const unconfirmedPost = useRef<{ sessionId: string; message: string; clientTurnId: string; attachmentKey: string } | null>(null);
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
  ledgerCapture = true,
  surface: controlledSurface,
  onRefreshSurface,
  onPeekSession,
  waitingGoals = [],
  entities,
  onOpenEntity,
  onOpenGoal,
  onOpenThread,
  noteTargetKey,
  note,
  onNoteConsumed,
  onNotesChange,
}: {
  token: string | undefined;
  /** Remote Hub machine owning this conversation; defaults to the active LoopX host. */
  hostId?: string | null;
  failure: LoopxStatusFailure | null;
  editor: ReturnType<typeof useStewardDraft>;
  onDelegationsObserved?: (delegations: ManagerDelegation[]) => void;
  goalScope?: { goalId: string; registeredAgents?: readonly string[] };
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
  noteTargetKey?: string;
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  onNotesChange?: (notes: DraftNote[]) => void;
}) {
  const narrow = useIsNarrow();
  const isTouch = useIsTouch();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [modelSettingsSupported, setModelSettingsSupported] = useState(false);
  const [sessionModelSelection, setSessionModelSelection] = useState<StewardModelChoice | null>(null);
  const [modelReopening, setModelReopening] = useState(false);
  const [forceSessionOpen, setForceSessionOpen] = useState(false);
  const openGeneration = useRef(0);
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
  const [menuOpen, setMenuOpen] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [preparingImages, setPreparingImages] = useState(false);
  const [resolvingUploads, setResolvingUploads] = useState(false);
  const [attachError, setAttachError] = useState<string | null>(null);
  const [images, setImages] = useState<PreparedImage[]>([]);
  const [uploads, setUploads] = useState<PendingUpload[]>([]);
  const imagesRef = useRef<PreparedImage[]>([]);
  const uploadsRef = useRef<PendingUpload[]>([]);
  imagesRef.current = images;
  uploadsRef.current = uploads;
  // Running-turn queue/steer parity with the ordinary composer.
  const [queueEntries, setQueueEntries] = useState<StewardQueueEntry[]>([]);
  const queueEntriesRef = useRef<StewardQueueEntry[]>([]);
  queueEntriesRef.current = queueEntries;
  const [sendMode, setSendMode] = useState<SplitSendMode>('queue');
  const [runningAction, setRunningAction] = useState<SplitSendMode | null>(null);
  const [runningError, setRunningError] = useState<string | null>(null);
  const [steerNotice, setSteerNotice] = useState<string | null>(null);
  const steerNoticeTimer = useRef<number | null>(null);
  // Read-back notice for model/effort switches that the target session did not confirm.
  const [modelNotice, setModelNotice] = useState<string | null>(null);
  const modelNoticeTimer = useRef<number | null>(null);
  /** Requested model/effort carried into the next executor-switch open for read-back verification. */
  const pendingModelApplyRef = useRef<{ model: string; effort: string } | null>(null);
  // Synchronous re-entrancy lock for submitRunning. It is set before the first await so a
  // double-click cannot race the render-driven state mirror; the state below only drives UI.
  const runningActionRef = useRef<SplitSendMode | null>(null);
  const runningActionControllerRef = useRef<AbortController | null>(null);
  // Latest draft/token refs for post-await identity checks and snapshot-scoped cleanup.
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const tokenRef = useRef(token);
  tokenRef.current = token;
  const imagePickerRef = useRef<HTMLInputElement | null>(null);
  const filePickerRef = useRef<HTMLInputElement | null>(null);
  const plusButtonRef = useRef<HTMLButtonElement | null>(null);
  const uploadControllers = useRef(new Map<string, AbortController>());
  // Coalesces concurrent upload callers for the same row key (the session-binding effect
  // and a deferred first send can both start an upload for the same File). The value is
  // the shared promise so only one POST /uploads ever fires.
  const uploadInflight = useRef(new Map<string, Promise<ChatUpload | null>>());
  const uploadSeq = useRef(0);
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
  const busy = sessionOpening || modelReopening || turn?.state === 'sending' || turn?.state === 'streaming' || turn?.state === 'stopping';
  const stoppable = turn?.state === 'streaming' || turn?.state === 'stopping';
  const streaming = turn?.state === 'streaming';
  // Typing stays available while a turn streams; only opening/reopening, a missing
  // session or an in-flight stop lock the box.
  const composerLocked = sessionOpening || modelReopening || messages === null || turn?.state === 'stopping';
  const hasComposerContent = draft.trim() !== '' || notes.length > 0 || images.length > 0 || uploads.length > 0;
  const collapsed = narrow && !hasComposerContent && !focused && !mentionActive && !menuOpen
    && !dragOver && !busy && !preparingImages && !resolvingUploads && queueEntries.length === 0;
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
  const activeExecutorId = selectedAgentRef.current
    ?? sessionModelSelection?.endpoint
    ?? capabilities?.selectedAgentId
    ?? '';
  // Live steer needs a streaming turn, a known supporting executor and no file uploads
  // (the steer endpoint has no uploads field). Images are still supported.
  const canSteerSteward = streaming
    && Boolean(turn?.turnId)
    && uploads.length === 0
    && stewardExecutorSupportsSteering(activeExecutorId, capabilities);
  // An unsupported executor (or attached file uploads) always presents queue as the
  // effective action even if a previous session/turn left the preference on steer.
  const effectiveSendMode: SplitSendMode = canSteerSteward ? sendMode : 'queue';
  const goalId = goalScope?.goalId;
  const openSession = (signal?: AbortSignal) => {
    const modelSettings = pendingModelApplyRef.current ?? undefined;
    return goalScope
      ? openGoalStewardSession(token, goalScope.goalId, signal, selectedAgentRef.current, modelSettings)
      : openManagerSession(token, signal, selectedAgentRef.current, undefined, modelSettings);
  };
  const applySessionModelSettings = (snapshot: Pick<ManagerSessionSnapshot, 'modelSettingsSupported' | 'sessionSelection'>) => {
    setModelSettingsSupported(snapshot.modelSettingsSupported === true);
    setSessionModelSelection(snapshot.sessionSelection ?? null);
  };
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

  const patchUpload = React.useCallback((key: string, patch: Partial<PendingUpload>) => {
    setUploads(current => current.map(row => row.key === key ? { ...row, ...patch } : row));
  }, []);

  const performUpload = React.useCallback(async (row: PendingUpload, session: string): Promise<ChatUpload | null> => {
    // Coalesce a live upload for the same row key: the session-binding effect and a
    // deferred first send can both reach performUpload for one File, and sharing the
    // in-flight promise guarantees a single POST /uploads. An aborted/stale controller
    // is not reused, so a session reopen starts a clean upload.
    const liveController = uploadControllers.current.get(row.key);
    const inflight = uploadInflight.current.get(row.key);
    if (liveController && !liveController.signal.aborted && inflight) return inflight;
    const controller = new AbortController();
    uploadControllers.current.set(row.key, controller);
    patchUpload(row.key, { status: 'uploading', sessionId: session });
    let inflightPromise: Promise<ChatUpload | null> | null = null;
    const runUpload = async (): Promise<ChatUpload | null> => {
      try {
        const upload = await uploadStewardFile(token, session, row.file, controller.signal);
        if (controller.signal.aborted) return null;
        // A session/executor switch may have moved on while the request was in flight:
        // never bind a receipt to a stale session or overwrite the reset row.
        if (sessionRef.current !== session) return null;
        patchUpload(row.key, { status: 'ready', upload, sessionId: session });
        return upload;
      } catch (cause) {
        if (!controller.signal.aborted && sessionRef.current === session) {
          patchUpload(row.key, { status: 'error', sessionId: session });
          setAttachError(cause instanceof Error ? cause.message : t('loopx.stewardUploadFailed'));
        }
        return null;
      } finally {
        if (uploadControllers.current.get(row.key) === controller) uploadControllers.current.delete(row.key);
        if (inflightPromise && uploadInflight.current.get(row.key) === inflightPromise) {
          uploadInflight.current.delete(row.key);
        }
      }
    };
    inflightPromise = runUpload();
    uploadInflight.current.set(row.key, inflightPromise);
    return inflightPromise;
  }, [patchUpload, token]);

  const addImages = React.useCallback(async (files: File[]) => {
    if (!files.length) return;
    const room = MAX_STEWARD_IMAGES - imagesRef.current.length;
    if (room <= 0 || files.length > room) {
      setAttachError(t('loopx.stewardMaxImages', MAX_STEWARD_IMAGES));
      return;
    }
    setAttachError(null);
    setPreparingImages(true);
    try {
      const prepared = await Promise.all(files.slice(0, room).map(prepareImage));
      const total = prepared.reduce((sum, image) => sum + Math.floor(image.data.length * 3 / 4), 0);
      if (prepared.some(image => image.data.length > Math.ceil(5 * 1024 * 1024 / 3) * 4 + 4)
        || total > 12 * 1024 * 1024) {
        setAttachError(t('composer.maxImages', MAX_STEWARD_IMAGES));
        for (const image of prepared) URL.revokeObjectURL(image.previewUrl);
        return;
      }
      setImages(current => [...current, ...prepared].slice(0, MAX_STEWARD_IMAGES));
    } catch (cause) {
      setAttachError(cause instanceof Error ? cause.message : t('images.unreadable'));
    } finally {
      setPreparingImages(false);
    }
  }, []);

  const removeImage = React.useCallback((index: number) => {
    setImages(current => {
      const target = current[index];
      if (target) URL.revokeObjectURL(target.previewUrl);
      return current.filter((_, i) => i !== index);
    });
  }, []);

  const addUploadFiles = React.useCallback((files: File[]) => {
    if (!files.length) return;
    const room = MAX_STEWARD_UPLOADS - uploadsRef.current.length;
    if (room <= 0 || files.length > room) {
      setAttachError(t('loopx.stewardMaxFiles', MAX_STEWARD_UPLOADS));
      return;
    }
    const accepted: PendingUpload[] = [];
    let rejected = false;
    for (const file of files.slice(0, room)) {
      if (file.size > MAX_STEWARD_UPLOAD_BYTES) {
        rejected = true;
        setAttachError(t('loopx.stewardFileTooLarge', file.name));
        continue;
      }
      if (file.size <= 0) {
        rejected = true;
        setAttachError(t('uploads.empty', file.name));
        continue;
      }
      accepted.push({
        key: `steward-upload-${Date.now()}-${++uploadSeq.current}`,
        file, name: file.name || 'upload.bin', size: file.size,
        mimeType: file.type || 'application/octet-stream', status: 'pending',
        sessionId: sessionRef.current ?? null,
      });
    }
    if (!accepted.length) return;
    if (!rejected) setAttachError(null);
    const session = sessionRef.current;
    setUploads(current => [...current, ...accepted]);
    if (session) for (const row of accepted) void performUpload(row, session);
  }, [performUpload]);

  const removeUpload = React.useCallback((key: string) => {
    uploadControllers.current.get(key)?.abort();
    uploadControllers.current.delete(key);
    setUploads(current => current.filter(row => row.key !== key));
  }, []);

  const retryUpload = React.useCallback((row: PendingUpload) => {
    const session = sessionRef.current;
    if (session) void performUpload(row, session);
  }, [performUpload]);

  /**
   * Remove exactly the attachments captured in a send snapshot. Files/images dropped or
   * added after the snapshot keep their stable ids and survive the confirmation.
   */
  const removeSentAttachments = React.useCallback((imageIds: readonly string[], uploadKeys: readonly string[]) => {
    const imageIdSet = new Set(imageIds);
    const uploadKeySet = new Set(uploadKeys);
    if (imageIdSet.size) {
      setImages(current => {
        for (const image of current) if (imageIdSet.has(image.id)) URL.revokeObjectURL(image.previewUrl);
        return current.filter(image => !imageIdSet.has(image.id));
      });
    }
    if (uploadKeySet.size) {
      for (const key of uploadKeySet) uploadControllers.current.get(key)?.abort();
      setUploads(current => current.filter(row => !uploadKeySet.has(row.key)));
    }
    setAttachError(null);
  }, []);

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

  // Reconcile the optimistic queue strip with Core: once a queued turn is promoted
  // to the active turn, or its client id is echoed in stored history, it is delivered
  // and leaves the strip so nothing sticks or duplicates.
  useEffect(() => {
    if (!queueEntriesRef.current.length) return;
    const activeId = turn?.turnId ?? null;
    setQueueEntries(prev => {
      const next = prev.filter(entry => !stewardQueueEntryDelivered(entry, activeId, messages));
      return next.length === prev.length ? prev : next;
    });
  }, [turn?.turnId, turn?.state, messages]);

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
    const autoTarget = !autoRecoveredRef.current
      ? selectUnconfiguredStewardAutoRecovery(cause, caps, selectedAgentRef.current)
      : null;
    if (autoTarget) {
      autoRecoveredRef.current = true;
      setError(null);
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
        applySessionModelSettings(opened);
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
      openGeneration.current++;
      setModelReopening(false);
      setForceSessionOpen(false);
      setModelSettingsSupported(false);
      setSessionModelSelection(null);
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
      for (const controller of uploadControllers.current.values()) controller.abort();
      uploadControllers.current.clear();
      uploadInflight.current.clear();
      for (const image of imagesRef.current) URL.revokeObjectURL(image.previewUrl);
      setImages([]); setUploads([]); setMenuOpen(false); setDragOver(false); setAttachError(null);
      updateNotes([]); setSelectionSheetText(null); setContextMenu(null); setError(null); setCapabilities(null);
      setMessages(deferSessionOpen ? [] : null);
      showTurn(null);
      setQueueEntries([]);
      setSendMode('queue');
      runningActionControllerRef.current?.abort();
      runningActionControllerRef.current = null;
      runningActionRef.current = null;
      setRunningAction(null);
      setRunningError(null);
      setSteerNotice(null);
    }
    if (deferSessionOpen && !forceSessionOpen) {
      if (!sessionRef.current && !turnRef.current) setMessages(current => current === null ? [] : current);
      return;
    }
    if (openingSession.current || coreDown || (sessionRef.current && openedFor.current === token)) return;
    let alive = true;
    const generation = openGeneration.current;
    const controller = new AbortController();
    setError(null);
    // Do not wipe an already-loaded capabilities snapshot here: a normal reopen or
    // model/executor switch would otherwise make the permission shield vanish until a
    // token change. The dedicated capabilities effect refreshes it on openRetry/sessionId.
    if (!sessionRef.current) setMessages(null);
    openSession(controller.signal)
      .then(opened => {
        if (!alive || generation !== openGeneration.current) return;
        const { sessionId: id, messages: history, activeTurn, historyPage: page, managerTail, ...modelSettings } = opened;
        sessionRef.current = id;
        rememberTail(id, managerTail);
        openedFor.current = token;
        expandedOlderRef.current = false;
        historyGapRef.current = null;
        setSessionId(id);
        setMessages(history);
        applySessionModelSettings(modelSettings);
        updateHistoryPage(page);
        setLoadOlderError(null);
        const requestedModel = pendingModelApplyRef.current;
        pendingModelApplyRef.current = null;
        const mismatch = verifyOpenedModelSelection(modelSettings, requestedModel);
        if (mismatch) showModelNotice(mismatch);
        if (activeTurn) attachActiveTurnRef.current(id, activeTurn);
      })
      .catch(cause => {
        if (!alive || controller.signal.aborted) return;
        void recordOpenFailure(cause, controller.signal);
      })
      .finally(() => {
        if (alive && generation === openGeneration.current) {
          setModelReopening(false);
          setForceSessionOpen(false);
          onOpened?.();
        }
      });
    return () => { alive = false; controller.abort(); };
    // A core outage after the session opened surfaces in the send path.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, coreDown, deferSessionOpen, openRetry, forceSessionOpen]);

  // Bind every uploaded receipt to its exact session. When the executor/session changes,
  // abort stale in-flight uploads, keep the original File objects and reset the rows so
  // they re-upload cleanly to the new session instead of pointing at an orphan receipt.
  const uploadBoundSessionRef = useRef<string | null>(null);
  useEffect(() => {
    const next = sessionId;
    const previous = uploadBoundSessionRef.current;
    if (next === previous) return;
    uploadBoundSessionRef.current = next;

    const rows = uploadsRef.current;
    // A live controller already bound to the new session belongs to the current send
    // path (the deferred first-send may have started it before this effect runs). Keep
    // it alive and do not duplicate it. Controllers bound to the previous session are
    // stale and must be aborted.
    const currentKeys = new Set<string>();
    const staleKeys = new Set<string>();
    for (const row of rows) {
      if (!uploadControllers.current.has(row.key)) continue;
      if (next && row.sessionId === next) currentKeys.add(row.key);
      else staleKeys.add(row.key);
    }
    for (const key of staleKeys) uploadControllers.current.get(key)?.abort();
    for (const key of staleKeys) {
      uploadControllers.current.delete(key);
      uploadInflight.current.delete(key);
    }
    // Synchronously reset every row whose stale upload we aborted to pending/unbound.
    // Without this, the s1 -> null -> s1 reopen left the row frozen in 'uploading' and
    // the reopened session never picked the File back up.
    if (staleKeys.size) {
      setUploads(current => current.map(row => staleKeys.has(row.key)
        ? { ...row, status: 'pending', upload: undefined, sessionId: null }
        : row));
    }

    if (!next) return;
    // Rows that need an upload to `next`: no usable receipt for this session, not a
    // terminal error row, and not already uploading under a live controller. The
    // controller clause prevents the deferred first-send path from firing a second
    // parallel POST /uploads for the same file.
    const rowsToUpload = rows.filter(row =>
      !uploadReceiptUsableForSession(row, next)
      && row.status !== 'error'
      && !uploadControllers.current.has(row.key));
    if (!rowsToUpload.length) return;
    // Reset exactly the rows this effect is about to re-upload. Mapping every row
    // that merely lacked a usable receipt also reset terminal error rows (whose retry
    // button and error state must survive a reopen) and rows owned by another live
    // controller.
    const uploadKeys = new Set(rowsToUpload.map(row => row.key));
    setUploads(current => current.map(row => uploadKeys.has(row.key)
      ? { ...row, status: 'pending', upload: undefined, sessionId: null }
      : row));
    for (const row of rowsToUpload) {
      void performUpload({ ...row, status: 'pending', upload: undefined, sessionId: null }, next);
    }
  }, [sessionId, performUpload]);

  // A queue/steer POST is bound to the session it was submitted against. Abort an
  // in-flight running send whenever the session identity changes (reopen, executor or
  // profile switch); the submitRunning continuation then bails via isStale() and the
  // owning finally releases the lock.
  useEffect(() => {
    runningActionControllerRef.current?.abort();
  }, [sessionId]);

  // The switchable shield needs the runtime tier even on the happy open path, where the
  // session open itself does not load capabilities. GET only; the shield writes via the API.
  //
  // Refresh cleanly whenever the token, core connectivity, session or an explicit reopen
  // generation changes. A normal model/executor switch no longer clears capabilities, so
  // this effect is what converges the snapshot to the new tier/endpoint. Portfolio
  // `manager_runtime_profile` only governs the `is_manager_channel`; a Goal Steward
  // (`goal.<goalId>`) is out of scope and must neither load portfolio caps nor show the
  // portfolio shield.
  useEffect(() => {
    if (goalScope || coreDown) return;
    const controller = new AbortController();
    void readManagerCapabilities(token, null, controller.signal)
      .then(caps => {
        // Replace with the fresh snapshot when the read succeeds; keep the previous
        // snapshot on a transient null/abort so the shield never vanishes on a hiccup.
        if (caps && !controller.signal.aborted) setCapabilities(caps);
      })
      .catch(() => {});
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, coreDown, sessionId, openRetry, goalScope]);

  // Shield success path: read back the profile, then reopen the session so the executor
  // picks up the new tier. Failures are surfaced inline by the shield (typed error).
  // The shield's own AbortSignal is threaded through: if the token changes, the shield
  // unmounts or a newer switch starts, we must not tear down and reopen a session out
  // of band against the stale context.
  const handleStewardProfileChanged = async (next: StewardRuntimeProfile, signal?: AbortSignal) => {
    const caps = await readManagerCapabilities(token, null, signal);
    if (signal?.aborted) return;
    // Fail closed: a missing capabilities read or a tier that did not converge to the
    // requested value means the switch is not confirmed. Never proceed to reopen on a
    // null receipt / stale tier (which previously closed the popover on the old tier).
    if (!caps || caps.runtimeProfile !== next) {
      throw new StewardProfileRefreshError(
        t('loopx.permissionShield.profileReadbackMismatch', next, caps?.runtimeProfile ?? t('common.unknown')),
      );
    }
    setCapabilities(caps);
    const id = sessionRef.current ?? sessionId;
    if (!id) return;
    attemptRef.current++;
    openGeneration.current++;
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    streamAbort.current = null;
    foregroundSyncAbort.current?.abort();
    foregroundSyncAbort.current = null;
    tail.current = undefined;
    sessionRef.current = null;
    openedFor.current = null;
    setSessionId(null);
    setSessionModelSelection(null);
    setModelSettingsSupported(false);
    setMessages(null);
    setError(null);
    showTurn(null);
    updateHistoryPage(null);
    setLoadOlderError(null);
    setModelReopening(true);
    const controller = new AbortController();
    // Link the shield lifetime to this reopen so an external abort cancels the open.
    const abortFromShield = () => controller.abort();
    if (signal) {
      if (signal.aborted) controller.abort();
      else signal.addEventListener('abort', abortFromShield, { once: true });
    }
    openingSession.current?.abort();
    openingSession.current = controller;
    setSessionOpening(true);
    try {
      const opened = await openSession(controller.signal);
      if (controller.signal.aborted) return;
      sessionRef.current = opened.sessionId;
      rememberTail(opened.sessionId, opened.managerTail);
      openedFor.current = token;
      expandedOlderRef.current = false;
      historyGapRef.current = null;
      setSessionId(opened.sessionId);
      setMessages(opened.messages);
      applySessionModelSettings(opened);
      updateHistoryPage(opened.historyPage);
      setLoadOlderError(null);
      if (opened.activeTurn) attachActiveTurnRef.current(opened.sessionId, opened.activeTurn);
    } catch (cause) {
      if (controller.signal.aborted) return;
      const recovered = await recordOpenFailure(cause, controller.signal);
      if (!recovered) throw new StewardProfileRefreshError(t('loopx.permissionShield.reopenFailed'));
    } finally {
      signal?.removeEventListener('abort', abortFromShield);
      if (openingSession.current === controller) { openingSession.current = null; setSessionOpening(false); }
      setModelReopening(false);
    }
  };

  const handleModelChanged = (change: StewardModelChange) => {
    if (!change.executorChanged) {
      if (change.sessionApplied) setSessionModelSelection(change);
      if (change.notice) showModelNotice(change.notice);
      return;
    }
    selectedAgentRef.current = change.endpoint;
    // Carry the explicit model/effort into the reopen request so Core opens the new
    // Goal/manager session with the verified choice; the open read-back verifies it.
    pendingModelApplyRef.current = { model: change.model, effort: change.effort };
    const id = sessionRef.current ?? sessionId;
    // A deferred Goal Steward has no conversation to reopen yet; its next send uses the
    // explicit endpoint. Reopening here would create a session the user never asked for.
    if (!id) return;
    openGeneration.current++;
    streamAbort.current?.abort();
    streamAbort.current = null;
    foregroundSyncAbort.current?.abort();
    foregroundSyncAbort.current = null;
    tail.current = undefined;
    sessionRef.current = null;
    openedFor.current = null;
    setSessionId(null);
    setSessionModelSelection(null);
    setModelSettingsSupported(false);
    setMessages(null);
    setError(null);
    // Keep the last known capabilities visible while the reopen is in flight; the
    // capabilities effect refreshes them once openRetry/sessionId changes, so the
    // shield never disappears on a model/executor switch.
    showTurn(null);
    updateHistoryPage(null);
    setLoadOlderError(null);
    setModelReopening(true);
    setForceSessionOpen(true);
    setOpenRetry(previous => previous + 1);
  };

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
    for (const controller of uploadControllers.current.values()) controller.abort();
    uploadControllers.current.clear();
    uploadInflight.current.clear();
    for (const image of imagesRef.current) URL.revokeObjectURL(image.previewUrl);
    sendAbort.current?.abort();
    streamAbort.current?.abort();
    foregroundSyncAbort.current?.abort();
    olderAbortRef.current?.abort();
    runningActionControllerRef.current?.abort();
    if (steerNoticeTimer.current !== null) globalThis.clearTimeout(steerNoticeTimer.current);
    if (modelNoticeTimer.current !== null) globalThis.clearTimeout(modelNoticeTimer.current);
  }, []);

  const adoptTail = React.useCallback((id: string, snapshot: ManagerSessionSnapshot, settled = false) => {
    rememberTail(id, snapshot.managerTail);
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
          // Goal sessions must take over a promoted queued turn too; the previous
          // !goalId guard dropped queued Goal Steward turns and stuck the tray.
          if (next && next.turnId !== ended.turnId) {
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

  const sendInSession = async (text: string, attachments?: ComposerAttachments) => {
    const trimmed = text.trim();
    const pendingNotes = notesRef.current;
    const body = pendingNotes.length > 0 ? withNotes(pendingNotes, trimmed) : trimmed;
    const imageInput = attachments?.images ?? [];
    const fileRows = attachments?.uploads ?? [];
    const active = turnRef.current;
    const activeBusy = active !== null && active.state !== 'idle';
    const id = sessionRef.current ?? sessionId;
    if ((!body && !imageInput.length && !fileRows.length) || activeBusy || !id || failure) return;
    if (fileRows.some(row => row.status === 'error' || row.status === 'uploading')) {
      if (fileRows.some(row => row.status === 'error')) setAttachError(t('loopx.stewardUploadFailed'));
      return;
    }
    let sentUploads: ChatUpload[] = [];
    if (fileRows.length) {
      setResolvingUploads(true);
      try {
        for (const row of fileRows) {
          // Read the live row: the session-binding effect or a concurrent upload can
          // have moved status/receipt after `fileRows` was captured, and a stale snapshot
          // would re-POST a fast file that already has a usable receipt.
          const latest = uploadsRef.current.find(candidate => candidate.key === row.key) ?? row;
          // A receipt bound to another session is stale: re-upload the retained File to `id`.
          const upload = uploadReceiptUsableForSession(latest, id) ? latest.upload! : await performUpload(latest, id);
          if (!upload) return;
          sentUploads.push(upload);
        }
      } finally {
        setResolvingUploads(false);
      }
    }
    // Only a turn still sending or streaming holds the conversation. One that ended without its history
    // coming back (a dropped stream, a failed read) stays on screen but does not block the next message.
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
    const attachmentKey = JSON.stringify([
      attachments?.localImageKey ?? imageInput.map(image => [image.name, image.data_url.length, image.data_url]),
      sentUploads.map(upload => upload.id),
    ]);
    const previous = unconfirmedPost.current;
    const retry = previous?.sessionId === id && previous.message === body && previous.attachmentKey === attachmentKey ? previous : null;
    const clientTurnId = retry?.clientTurnId ?? randomUuid();
    // The directory can disappear before fetch settles. Only an acknowledgement consumes the draft.
    unconfirmedPost.current = { sessionId: id, message: body, clientTurnId, attachmentKey };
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
      const { turnId, eventsPath } = await sendManagerTurn(
        token, id, body, clientTurnId, postController.signal, imageInput,
        { uploads: sentUploads.map(upload => upload.id) },
      );
      if (!ownsAttempt()) return;
      unconfirmedPost.current = null;
      setDraft('');
      updateNotes([]);
      // Remove only the snapshot's stable ids. A session switch would already have reset
      // those rows for the new session, so skip removal when the session no longer matches.
      if (attachments && (sessionRef.current ?? sessionId) === id) {
        removeSentAttachments(attachments.imageIds ?? [], attachments.uploadKeys ?? []);
      }
      showTurn({ turnId, eventsPath, state: 'streaming', startedAt, steps: [], answer: '', error: null });
      await runStream(id, turnId, eventsPath, attempt);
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
        setDraft(trimmed);
        updateNotes(pendingNotes);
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
      setDraft(trimmed);
      updateNotes(pendingNotes);
    } finally {
      if (sendAbort.current === postController) sendAbort.current = null;
    }
  };

  /** Goal-reader entry does not create a chat session until the person actually sends. */
  const send = async (text: string, includeAttachments = false) => {
    const preparedImages = imagesRef.current;
    const preparedUploads = [...uploadsRef.current];
    const preparedAttachments: ComposerAttachments | undefined = includeAttachments ? {
      images: preparedImages.map(image => ({
        name: image.name, data_url: `data:${image.mimeType};base64,${image.data}`,
      })),
      uploads: preparedUploads,
      localImageKey: JSON.stringify(preparedImages.map(image => [image.id, image.name, image.data.length])),
      imageIds: preparedImages.map(image => image.id),
      uploadKeys: preparedUploads.map(row => row.key),
    } : undefined;
    const hasAttachments = Boolean(preparedAttachments?.images.length || preparedAttachments?.uploads.length);
    const active = turnRef.current;
    if ((!text.trim() && notesRef.current.length === 0 && !hasAttachments)
      || failure || openingSession.current || (active && active.state !== 'idle')) return;
    if (sessionRef.current ?? sessionId) { await sendInSession(text, preparedAttachments); return; }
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
      sessionRef.current = opened.sessionId;
      rememberTail(opened.sessionId, opened.managerTail);
      openedFor.current = token;
      expandedOlderRef.current = false;
      historyGapRef.current = null;
      setSessionId(opened.sessionId);
      setMessages(opened.messages);
      applySessionModelSettings(opened);
      updateHistoryPage(opened.historyPage);
      setLoadOlderError(null);
      const requestedModel = pendingModelApplyRef.current;
      pendingModelApplyRef.current = null;
      const deferredMismatch = verifyOpenedModelSelection(opened, requestedModel);
      if (deferredMismatch) showModelNotice(deferredMismatch);
      if (opened.activeTurn) {
        if (text.trim()) setDraft(text.trim());
        attachActiveTurn(opened.sessionId, opened.activeTurn);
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

  const showSteerNotice = (message: string) => {
    setSteerNotice(message);
    if (steerNoticeTimer.current !== null) globalThis.clearTimeout(steerNoticeTimer.current);
    steerNoticeTimer.current = globalThis.setTimeout(() => setSteerNotice(null), 4000) as unknown as number;
  };

  const showModelNotice = (message: string) => {
    setModelNotice(message);
    if (modelNoticeTimer.current !== null) globalThis.clearTimeout(modelNoticeTimer.current);
    modelNoticeTimer.current = globalThis.setTimeout(() => setModelNotice(null), 8000) as unknown as number;
  };

  /**
   * Verify an opened session's confirmed model/effort against the requested choice.
   * Returns a mismatch notice when Core reports a different confirmed model; absent
   * confirmed fields mean the adapter does not report them, so no false alarm.
   */
  const verifyOpenedModelSelection = (
    snapshot: { confirmedSelection?: { model: string; effort: string } },
    requested: { model: string; effort: string } | null,
  ): string | null => {
    if (!requested) return null;
    const confirmedModel = snapshot.confirmedSelection?.model ?? '';
    if (confirmedModel && requested.model && confirmedModel !== requested.model) {
      return t('loopx.stewardModel.readbackMismatch', requested.model, confirmedModel);
    }
    return null;
  };

  /**
   * Send a draft while a turn streams. `queue` hands the message to Core's FIFO queue
   * (delivery: 'queue'); `steer` inserts it into the active turn. Both keep the draft
   * intact on rejection so the person can retry or switch modes.
   */
  const submitRunning = async (requestedMode?: SplitSendMode) => {
    const mode: SplitSendMode = requestedMode ?? sendMode;
    const current = turnRef.current;
    const id = sessionRef.current ?? sessionId;
    const submittedToken = token;
    const submittedDraft = draft;
    const trimmed = submittedDraft.trim();
    const pendingNotes = notesRef.current;
    if (!current || !id || current.state !== 'streaming' || failure) return;
    if (!trimmed && pendingNotes.length === 0 && imagesRef.current.length === 0 && uploadsRef.current.length === 0) return;
    // Synchronous re-entry lock BEFORE any await: a rapid double-click must not fire two
    // POSTs even before the running state reaches a re-rendered ref.
    if (runningActionRef.current) return;
    if (uploadsRef.current.some(row => row.status === 'error' || row.status === 'uploading' || row.status === 'pending')) {
      if (uploadsRef.current.some(row => row.status === 'error')) setAttachError(t('loopx.stewardUploadFailed'));
      return;
    }
    if (mode === 'steer' && uploadsRef.current.length > 0) {
      setRunningError(t('loopx.stewardSteerUnsupported'));
      return;
    }
    const body = pendingNotes.length > 0 ? withNotes(pendingNotes, trimmed) : trimmed;
    const imageInput: ChatImage[] = imagesRef.current.map(image => ({
      name: image.name, data_url: `data:${image.mimeType};base64,${image.data}`,
    }));
    const submittedImageIds = imagesRef.current.map(image => image.id);
    const submittedUploadKeys = uploadsRef.current.map(row => row.key);
    const submittedNoteIds = new Set(pendingNotes.map(note => note.id));
    const controller = new AbortController();
    runningActionControllerRef.current = controller;
    runningActionRef.current = mode;
    setRunningAction(mode);
    setRunningError(null);

    // Commit only the notes captured in this snapshot and only if the draft has not
    // changed since submission. Notes/draft added while the request was in flight survive.
    const consumeSubmission = () => {
      updateNotes(notesRef.current.filter(note => !submittedNoteIds.has(note.id)));
      if (draftRef.current === submittedDraft) setDraft('');
    };
    // Bail out of post-response mutation once the request is stale (aborted or the
    // session/token moved on).
    const isStale = () => controller.signal.aborted
      || sessionRef.current !== id
      || tokenRef.current !== submittedToken;
    // Release the synchronous lock only while this invocation still owns it, so a token/
    // session change that already moved the lock to a newer action is not cleared.
    const releaseLock = () => {
      if (runningActionControllerRef.current === controller) {
        runningActionControllerRef.current = null;
        runningActionRef.current = null;
        setRunningAction(null);
      }
    };

    if (mode === 'queue') {
      let sentUploads: ChatUpload[] = [];
      if (uploadsRef.current.length) {
        setResolvingUploads(true);
        try {
          for (const row of uploadsRef.current) {
            const upload = uploadReceiptUsableForSession(row, id) ? row.upload! : await performUpload(row, id);
            if (!upload) { releaseLock(); return; }
            sentUploads.push(upload);
          }
        } finally {
          setResolvingUploads(false);
        }
      }
      if (isStale()) { releaseLock(); return; }
      const clientTurnId = randomUuid();
      try {
        const accepted = await sendManagerTurn(
          token, id, body, clientTurnId, controller.signal, imageInput,
          { delivery: 'queue', uploads: sentUploads.map(upload => upload.id) },
        );
        if (isStale()) return;
        consumeSubmission();
        if ((sessionRef.current ?? sessionId) === id) {
          removeSentAttachments(submittedImageIds, submittedUploadKeys);
        }
        const entry: StewardQueueEntry = {
          key: clientTurnId,
          clientTurnId,
          turnId: accepted.turnId,
          text: trimmed || t('composer.attachments'),
          createdAt: new Date().toISOString(),
        };
        const liveTurn = turnRef.current;
        // The 202 can resolve while finishTurn's authoritative snapshot readback is
        // still in flight (turnRef already flipped to idle on turn.completed) or behind
        // earlier FIFO entries. Attaching here bumps attemptRef and discards that
        // readback, losing the finished answer and the true FIFO head. Append the
        // accepted row instead: the snapshot lands the final answer plus the echoed
        // user turn and attaches the real active_turn, whose reconciliation removes it.
        // Direct attach is only safe when no turn exists at all and no earlier queue
        // entry can precede this accepted turn.
        const soleFifoHead = !liveTurn && queueEntriesRef.current.length === 0;
        if (soleFifoHead) {
          // The previous turn is fully settled and this is the only queued entry: the
          // 202 names the turn Core already promoted, so attach it immediately.
          attachActiveTurnRef.current(id, {
            turnId: accepted.turnId,
            eventsPath: accepted.eventsPath,
            status: accepted.status ?? 'queued',
            startedAt: null,
          });
        } else if (!stewardQueueEntryDelivered(entry, liveTurn?.turnId ?? null, messagesStateRef.current)) {
          // Never append a row Core has already promoted/echoed (it would linger forever).
          setQueueEntries(prev => [...prev, entry]);
        }
      } catch (cause) {
        if (isStale()) return;
        // Keep/restore the draft: only a 202 acceptance consumes it.
        setRunningError(managerErrorText(cause));
      } finally {
        releaseLock();
      }
      return;
    }

    const clientIngressId = randomUuid();
    try {
      await steerManagerTurn(token, id, current.turnId, body, clientIngressId, imageInput, controller.signal);
      if (isStale()) return;
      consumeSubmission();
      if ((sessionRef.current ?? sessionId) === id) removeSentAttachments(submittedImageIds, []);
      showSteerNotice(t('loopx.stewardSteered'));
      // Board/context surfaces refresh quietly; the active event stream stays untouched.
      refreshSurface();
    } catch (cause) {
      if (isStale()) return;
      if (cause instanceof ManagerError && (cause.status === 409 || cause.status === 424)) {
        setRunningError(t('loopx.stewardSteerFailed'));
      } else {
        setRunningError(managerErrorText(cause));
      }
    } finally {
      releaseLock();
    }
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
            restoreTrustedOwnerProfile(token)
              .then(() => readManagerCapabilities(token, null))
              .then(setCapabilities)
              .catch(cause => recordOpenFailure(cause))
              .finally(() => setSwitchingAgent(null));
          }}>{t('loopx.stewardRestoreTrustedOwner')}</button>
        )}
        {alternatives.map(alt => {
          const willRestrict = !TRUSTED_OWNER_ENDPOINTS.has(alt.agentId) && capabilities?.runtimeProfile === 'trusted_owner';
          return (
            <button key={alt.agentId} type="button" disabled={switchingAgent !== null} onClick={() => {
              setSwitchingAgent(alt.agentId); setError(null); setMessages(null);
              switchManagerAgent(token, alt.agentId, capabilities)
                .then(({ sessionId: id, messages: history, activeTurn, historyPage: page, managerTail, ...modelSettings }) => {
                  selectedAgentRef.current = alt.agentId;
                  sessionRef.current = id;
                  rememberTail(id, managerTail);
                  openedFor.current = token;
                  expandedOlderRef.current = false;
                  historyGapRef.current = null;
                  // Keep the previous capabilities until the refresh effect reads the
                  // new executor/tier; clearing here made the shield vanish.
                  setSessionId(id);
                  setMessages(history);
                  applySessionModelSettings(modelSettings);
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
        : groupedMessages.map(entry => entry.kind === 'background_fold'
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
                <p className="goal-failure"><strong>{t('status.error')}</strong> · {entry.message.text}</p>
              </div>
            ) : entry.message.role === 'user'
            ? (() => {
                const noted = splitNotes(entry.message.text);
                const { quote, body } = noted.notes.length > 0 ? { quote: null, body: noted.body } : splitUserQuote(noted.body);
                return (
                  <div key={entry.message.id} className="row user" data-message-key={entry.message.id}>
                    {noted.notes.length > 0 ? <SentNotes notes={noted.notes} /> : null}
                    {quote !== null ? <div className="bubble-quote" title={quote}>{quote}</div> : null}
                    {entry.message.images?.length ? <ImageStrip images={entry.message.images.map(image => ({
                      name: image.name, url: image.data_url,
                    }))} /> : null}
                    {entry.message.uploads?.length ? <div className="steward-history-files">
                      {entry.message.uploads.map(upload => <HistoryUploadChip key={upload.id} upload={upload} token={token} />)}
                    </div> : null}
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
        {turn.error ? <div className="row channel-note"><span role="alert">{turn.error}</span></div> : null}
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
        <form className="composer steward-composer" onSubmit={event => {
          event.preventDefault();
          if (streaming && hasComposerContent) void submitRunning(effectiveSendMode);
          else void send(draft, true);
        }}>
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
                const droppedImages = files.filter(file => coerceImageFile(file) !== null);
                const droppedFiles = files.filter(file => coerceImageFile(file) === null);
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
              onFocus={(e) => {
                const target = e?.target;
                // Focus inside the model/permission trigger OR their portaled panels
                // (e.g. .steward-model-choose) keeps the single 390px row collapsed.
                if (stewardFocusStaysCollapsed(target)) return;
                // Portaled popover focus bubbles through the React tree; ignore nodes that
                // are not DOM descendants of the composer box.
                const box = boxRef.current;
                if (box && typeof box.contains === 'function'
                  && target && typeof target === 'object' && typeof (target as Node).nodeType === 'number'
                  && !box.contains(target as Node)) return;
                leaving.current?.();
                leaving.current = null;
                setFocused(true);
              }}
              onBlur={(e) => {
                if (!ownsTarget(e.relatedTarget) && boxPress.current === null) leave();
              }}
            >
              <span className="composer-sheen" aria-hidden="true" />
              {queueEntries.length > 0 ? (
                <div className="queue steward-queue" aria-label={t('loopx.stewardQueueStrip')} aria-live="polite">
                  {queueEntries.map(entry => (
                    <div className="queue-entry" key={entry.key}>
                      <div className="queue-item">
                        <span className="queue-badge">{t('composer.queue')}</span>
                        <span className="queue-text" title={entry.text}>{entry.text}</span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : null}
              {steerNotice ? <p className="steward-running-notice" role="status">{steerNotice}</p> : null}
              {modelNotice ? <p className="steward-model-notice" role="status">{modelNotice}</p> : null}
              {runningError ? <p className="steward-attach-error steward-running-error" role="alert">{runningError}</p> : null}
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
              {attachError ? <p className="steward-attach-error" role="alert">{attachError}</p> : null}
              {images.length ? <ImageStrip images={images.map(image => ({
                name: image.name, url: image.previewUrl,
              }))} onRemove={removeImage} /> : null}
              {uploads.length ? <div className="steward-file-chips" aria-label={t('composer.attachments')}>
                {uploads.map(row => <div className={`steward-file-chip is-draft status-${row.status}`} key={row.key}>
                  <IconFile size={16} />
                  <span className="steward-file-name" title={row.name}>{row.name}</span>
                  <span className="steward-file-size">{sizeLabel(row.size)}</span>
                  {row.status === 'uploading' || row.status === 'pending'
                    ? <span className="steward-file-status">{t('loopx.stewardUploading')}</span> : null}
                  {row.status === 'error' ? <>
                    <span className="steward-file-status is-error">{t('loopx.stewardUploadFailed')}</span>
                    <button type="button" className="steward-file-retry" aria-label={t('loopx.stewardUploadRetry', row.name)}
                      title={t('loopx.stewardUploadRetry', row.name)} onClick={() => retryUpload(row)}>↻</button>
                  </> : null}
                  <button type="button" className="steward-file-remove" aria-label={t('loopx.stewardRemoveUpload', row.name)}
                    onClick={() => removeUpload(row.key)}><IconClose size={12} /></button>
                </div>)}
              </div> : null}
              <textarea
                ref={textareaRef}
                rows={1}
                value={draft}
                placeholder={goalScope ? t('loopx.goalSteward.ask') : t('loopx.stewardAskInput')}
                disabled={composerLocked}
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
                    const withModifier = event.metaKey || event.ctrlKey;
                    if (streaming && hasComposerContent) {
                      // Enter runs the displayed default; Cmd/Ctrl+Enter runs the alternate.
                      const alternate: SplitSendMode = effectiveSendMode === 'queue' ? 'steer' : 'queue';
                      void submitRunning(withModifier && canSteerSteward ? alternate : effectiveSendMode);
                    } else {
                      void send(draft, true);
                    }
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
                  disabled={composerLocked}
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
                    {canLookupSessions ? <>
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
                    {stoppable ? <>
                      <div className="pop-divider" />
                      <button type="button" role="menuitem" className="pop-item" onClick={() => {
                        close();
                        stop();
                      }}>
                        <span className="pop-item-icon"><IconStop size={18} /></span>
                        <span className="pop-item-text"><span className="pop-item-label">{t('loopx.stewardStopRunning')}</span></span>
                      </button>
                    </> : null}
                  </div>}
                </Popover>
                {!goalScope ? <StewardPermissionShield
                  token={token}
                  profile={capabilities?.runtimeProfile ?? null}
                  busy={busy}
                  executorId={activeExecutorId}
                  onProfileChanged={handleStewardProfileChanged}
                /> : null}
                {canLookupSessions ? (
                  <button
                    type="button"
                    className={`steward-mention-btn tool-btn${collapsed ? ' icon-only steward-mention-aux' : ''}`}
                    disabled={busy || messages === null}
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
                  token={token}
                  hostId={hostId}
                  sessionId={sessionId}
                  modelSettingsSupported={modelSettingsSupported}
                  sessionSelection={sessionModelSelection}
                  busy={busy}
                  onModelChanged={handleModelChanged}
                />}
                {streaming && hasComposerContent ? <SplitSendButton
                  mode={effectiveSendMode}
                  canSteer={canSteerSteward}
                  disabled={runningAction !== null || preparingImages || resolvingUploads
                    || uploads.some(row => row.status === 'uploading' || row.status === 'error')}
                  busy={runningAction !== null}
                  label={effectiveSendMode === 'steer' ? t('composer.split.steer') : t('composer.split.queue')}
                  ariaLabel={effectiveSendMode === 'steer' ? t('composer.split.steerAria') : t('composer.queueSend')}
                  title={effectiveSendMode === 'steer'
                    ? (canSteerSteward ? t('composer.split.steerTitle') : t('composer.split.strictTitle'))
                    : (canSteerSteward ? t('composer.split.queueTitle') : t('composer.split.strictTitle'))}
                  primaryClassName="send-btn"
                  onPrimary={() => { void submitRunning(effectiveSendMode); }}
                  onModeChange={setSendMode}
                /> : null}
                {stoppable && !(streaming && hasComposerContent) ? <button type="button" className="send-btn stop" onClick={stop} disabled={turn?.state === 'stopping'} aria-label={t('composer.stop')} title={t('composer.stopTurn')}><IconStop size={16} /></button> : null}
                {!stoppable ? <button type="submit" className="send-btn"
                  disabled={busy || (!draft.trim() && notes.length === 0 && !images.length && !uploads.length)
                    || messages === null || preparingImages || resolvingUploads
                    || uploads.some(row => row.status === 'uploading' || row.status === 'error')}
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
