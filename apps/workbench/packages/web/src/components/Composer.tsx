import { pastedQuote } from '../clipboard';
import { attachedReferences, recoverNoteReferences, replaceAutomaticReference, sameReferencedMessage, referencePreview, mergeReferences, withReferences, type ContextReference, type ReferenceAction } from '../context-references';
import { parseReferenceDraft } from '../reference-drafts';
import { ReferenceChips, ReferencePicker, type ReferenceSource } from './ContextReferences';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ClipboardEvent, type DragEvent, type KeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type RefObject } from 'react';
import { createPortal, flushSync } from 'react-dom';
import { ApiError, MAX_QUEUED, type AgentMention, type ModelQueue, type OutgoingImage, type QueuedMessage, type SlashCommand } from '../api';
import { commandDraft, searchCommands, slashQuery, type HubAction, type MenuRow } from '../commands';
import { useIsNarrow, useIsTouch } from '../hooks';
import { DRAFTS_KEY, hasDraftContent, readDrafts, SendCancelled, storedDraftKeys, writeDraft, type DraftSendIdentity, type Sending, type StoredDraft } from '../drafts';
import { isOptimisticThreadId, UnconfirmedTurnError } from '../optimistic';
import { sizeLabel } from '../files';
import { mentionAt } from '../mentions';
import { MAX_IMAGES, prepareImage, restoreImage, type PreparedImage } from '../images';
import { channelRows, childTaskReportSummary, noteImageLabel, withNotes, type Note, type NoteSource } from '../timeline';
import { usePendingReferences, useReferencePaste } from '../reference-input';
import { Popover } from './Popover';
import { ComposerMenu, goalMenuActions, type GoalAction, type GoalCapability, type WritingMode } from './ComposerMenu';
import { GoalCard } from './GoalCard';
import { Lightbox } from './Lightbox';
import { NoteImageThumb, type NoteImageLoaders } from './NoteImageThumb';
import { DialogSurface } from './Dialog';
import { VideoPreview } from './VideoPreview';
import { isPlayable, isSupportedVideo, MAX_UPLOADS, MAX_VIDEOS, prepareFile, prepareVideo, type PreparedVideo } from '../videos';
import { SplitSendButton, useTurnSendMode } from './SplitSendButton';
import { applyQueueOrder, useQueueDragReorder } from './queue-reorder';
import {
  IconArchive,
  IconAgents,
  AgentMark,
  IconClose,
  IconCheck,
  IconChevron,
  IconComputer,
  IconCopy,
  IconCube,
  IconEdit,
  IconFolder,
  IconFork,
  IconGrip,
  IconHand,
  IconHelp,
  IconImport,
  IconInfo,
  IconList,
  IconPaperclip,
  IconPen,
  IconFile,
  IconPlay,
  IconPin,
  IconPlus,
  IconSend,
  IconSearch,
  IconShield,
  IconSlash,
  IconSparkle,
  IconStop,
  IconTarget,
} from './icons';
import {
  GoalOptimizeButton,
  GoalOptimizeFillUndo,
  GoalOptimizeNotice,
  GoalOptimizeStrip,
  useGoalOptimize,
  type GoalOptimizeApi,
} from './GoalOptimizeStrip';
import { t } from '../i18n';
import {
  EMPTY_NOTE_EDIT,
  addNoteWithImages,
  applyNoteComment,
  beginNoteEdit,
  cancelNoteEditSession,
  classifyNoteEditKey,
  commitNoteEditSession,
  isImeComposing,
  removeDraftImage,
  removeDraftNote,
  resolveDraftNotesForSend,
  type DraftNote,
  type NoteEditSession,
} from './draft-notes';

export {
  EMPTY_NOTE_EDIT,
  addNoteWithImages,
  applyNoteComment,
  beginNoteEdit,
  cancelNoteEditSession,
  classifyNoteEditKey,
  commitNoteEditSession,
  isImeComposing,
  removeDraftImage,
  removeDraftNote,
  resolveDraftNotesForSend,
  type DraftNote,
  type NoteEditSession,
};

/** What is left unsent in a box: the words, noted passages and pictures. */
interface Draft {
  mentions?: AgentMention[];
  references?: ContextReference[];
  text: string;
  notes: DraftNote[];
  images: PreparedImage[];
  videos?: PreparedVideo[];
  /** The message is on its way out. See `StoredDraft.sending`. */
  sending?: Sending;
  /** A lost reply leaves a separate recovery copy, including live attachments until reload. */
  unconfirmed?: UnconfirmedDraft[];
  /** A newly prepared handover should put the cursor in its input. */
  focus?: boolean;
}

/** A box's content as the one text it is sent as: the notes, numbered, then the words. */
const asMessage = (text: string, notes: DraftNote[], references: ContextReference[] = [], images: PreparedImage[] = []) =>
  withNotes(resolveDraftNotesForSend(notes, images), withReferences(attachedReferences(references, notes), text));

/** How long a send may take before the button says it is still going. */
const SLOW_SEND_MS = 400;
/** How far a finger can drift and still count as tapping the mobile send button. */
const SEND_TAP_SLOP = 12;
/** Mobile browsers may deliver the compatibility click after pointerup; keep it from sending twice. */
const SEND_CLICK_SUPPRESS_MS = 500;
/** Safety timeout if a mobile IME commits silently on blur without firing compositionend. */
const IME_FALLBACK_MS = 120;
const SUPPORTS_FIELD_SIZING = typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('field-sizing', 'content');

/**
 * While the thread's own agent is out of plan, bringing one other local instance in with @ hands it
 * the thread instead of asking the stranded agent to send it work.
 */
export function takeoverMention(mentions: AgentMention[], exhausted: boolean, current?: string): AgentMention | null {
  const [only] = mentions;
  return exhausted && mentions.length === 1 && only.kind === 'agent' && !only.host && only.id !== current ? only : null;
}

let noteSeq = 0;
const noteId = () => `note-${Date.now()}-${++noteSeq}`;

/**
 * Unsent drafts by thread, so what is typed in one thread stays there: switching away keeps it,
 * switching back brings it back, and another thread starts with its own. Words and notes are also
 * kept on the device and outlast a reload; pictures only last as long as the page.
 */
const drafts = new Map<string, Draft>();
const draftListeners = new Set<() => void>();
interface DraftBox {
  current: Draft;
  preparing: number;
  update: (change: Partial<Draft>, durable?: boolean) => void;
  focus: () => void;
}
// A queue hand-back can outlive its originating box or overlap another send.
const pendingReturns = new Set<{ key: string }>();
// A waiting row can be edited from a fresh box before this send settles.
const queueSends = new Map<string, { sent: Draft; hasFollowUp?: boolean }>();
/** Mounted composers own their live content before the storage debounce. */
const liveDrafts = new Map<symbol, {
  key: string;
  present: boolean;
  active: () => DraftBox | undefined;
}>();
let cachedDraftKeys: ReadonlySet<string> | null = null;

// The same draft may have reopened in a new Composer while the request was in flight.
function liveDraft(key: string): DraftBox | undefined {
  for (const box of liveDrafts.values()) {
    if (box.key !== key) continue;
    const active = box.active();
    if (active) return active;
  }
}

const storage = (): Storage | null => {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
};

function hasDraft(draft: Draft): boolean {
  return !!draft.unconfirmed?.length || hasDraftContent(draft);
}

function computeDraftKeys(): ReadonlySet<string> {
  const keys = new Set<string>();
  const store = storage();
  if (store) {
    for (const key of storedDraftKeys(store)) keys.add(key);
  }
  for (const [key, draft] of drafts) {
    if (hasDraft(draft)) keys.add(key);
  }
  const liveByKey = new Map<string, boolean>();
  for (const { key, present } of liveDrafts.values()) {
    liveByKey.set(key, (liveByKey.get(key) ?? false) || present);
  }
  for (const [key, present] of liveByKey) {
    if (present) keys.add(key);
    else keys.delete(key);
  }
  return keys;
}

function setsEqual(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  if (a.size !== b.size) return false;
  for (const item of a) if (!b.has(item)) return false;
  return true;
}

function subscribeDrafts(listener: () => void) {
  draftListeners.add(listener);
  return () => { draftListeners.delete(listener); };
}

function notifyDraftKeys(): void {
  const next = computeDraftKeys();
  // A send can settle without changing the set of non-empty drafts.
  if (!cachedDraftKeys || !setsEqual(cachedDraftKeys, next)) cachedDraftKeys = next;
  for (const listener of draftListeners) listener();
}

function getDraftKeysSnapshot(): ReadonlySet<string> {
  if (!cachedDraftKeys) cachedDraftKeys = computeDraftKeys();
  return cachedDraftKeys;
}

/** Reactive set of composer draft keys that currently hold unsent content. */
export function useDraftKeys(): ReadonlySet<string> {
  return useSyncExternalStore(
    (listener) => {
      const unsubscribe = subscribeDrafts(listener);
      const onStorage = (event: StorageEvent) => {
        if (event.key === null || event.key === DRAFTS_KEY) notifyDraftKeys();
      };
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('storage', onStorage);
      }
      return () => {
        unsubscribe();
        if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
          window.removeEventListener('storage', onStorage);
        }
      };
    },
    getDraftKeysSnapshot,
    getDraftKeysSnapshot,
  );
}

function fromStored(stored: Pick<StoredDraft, 'text' | 'notes' | 'references' | 'mentions'>): Draft {
  const recovered = recoverNoteReferences(stored.notes, stored.references ?? []);
  return { text: stored.text, references: recovered.references, mentions: stored.mentions ?? [], notes: recovered.notes.map(n => ({ ...n, id: noteId() })), images: [] };
}

type UnconfirmedDraft = Draft & { sending: Sending };

function recoveryText(copy: UnconfirmedDraft) {
  return copy.sending.text || copy.images[0]?.name || copy.videos?.[0]?.name;
}

function releaseAttachments(draft: Draft) {
  draft.images.forEach(img => URL.revokeObjectURL(img.previewUrl));
  draft.videos?.forEach(video => URL.revokeObjectURL(video.previewUrl));
}

function prependDraft(sent: Draft, current: Draft): Draft {
  return {
    ...prependMessage(sent, current),
    mentions: [...(sent.mentions ?? []), ...(current.mentions ?? [])],
    images: [...sent.images, ...current.images],
    videos: [...(sent.videos ?? []), ...(current.videos ?? [])],
  };
}

function loadDraft(key: string): Draft | undefined {
  const inMemory = drafts.get(key);
  if (inMemory || queueSends.has(key)) return inMemory;
  const store = storage();
  const stored = store ? readDrafts(store)[key] : undefined;
  if (!stored) return undefined;
  // Attachment-only copies no longer have recoverable content after a reload.
  const unconfirmed = stored.unconfirmed?.filter(hasDraftContent).map(copy => ({ ...fromStored(copy), sending: copy.sending })) ?? [];
  if (stored.sending && stored.followUp) {
    if (hasDraftContent(stored)) unconfirmed.push({ ...fromStored(stored), sending: stored.sending });
    return { ...fromStored(stored.followUp), unconfirmed };
  }
  return { ...fromStored(stored), sending: stored.sending, unconfirmed };
}

function keepDraft(key: string, draft: Draft | null): void {
  const pending = queueSends.get(key);
  const current = draft && hasDraft(draft) ? draft : undefined;
  if (current) drafts.set(key, current);
  else drafts.delete(key);
  const store = storage();
  if (store && pending) {
    // Clearing a follow-up must not put the earlier send back in the box on reload.
    if (current) pending.hasFollowUp = true;
    const followUp = pending.hasFollowUp ? draft ?? { text: '', notes: [] } : undefined;
    writeDraft(store, key, { ...pending.sent, followUp, unconfirmed: current?.unconfirmed });
  } else if (store) writeDraft(store, key, draft);
  notifyDraftKeys();
}

/** Restore metadata as visible attachments, including permissions owned by a quoted note. */
function messageDraft(text: string): Pick<Draft, 'text' | 'notes' | 'references'> {
  const draft = parseReferenceDraft(text);
  return { ...draft, notes: draft.notes.map(note => ({ ...note, id: noteId() })) };
}

function prependMessage(restored: Pick<Draft, 'text' | 'notes' | 'references'>, current: Draft) {
  return {
    references: mergeReferences(restored.references ?? [], current.references ?? []),
    notes: [...restored.notes, ...current.notes],
    text: [restored.text, current.text].filter(s => s.trim()).join('\n\n'),
  };
}

/** Seeds a newly created thread before the composer opens it, including an immediate durable copy. */
export function prefillComposerDraft(key: string, text: string): void {
  keepDraft(key, { ...messageDraft(text), images: [], focus: true });
}

/** Workspace navigation replaces only its own visible source, before a composer can mount or reload. */
export function replaceAutomaticComposerReference(key: string, source: ContextReference | null): void {
  const saved = loadDraft(key) ?? { text: '', notes: [], images: [] };
  keepDraft(key, { ...saved, references: replaceAutomaticReference(saved.references ?? [], source) });
}

/** How long typing pauses before the draft is written down. */
const SAVE_DELAY_MS = 400;

interface Props {
  referenceSource?: ReferenceSource;
  /** Goal loops use explicit context attachment and keep inline @ text literal. */
  referenceOnMention?: boolean;
  reference?: ReferenceAction | null;
  onReferenceConsumed?: (id?: string) => void;
  /**
   * Whose draft the box holds: a thread's id, or one key for the new thread being started. Without
   * one the box keeps nothing once it is gone, as for a side chat, which is new each time.
   */
  draftKey?: string;
  /** Reusing a new-thread key for a different source invalidates old clipboard and picker work. */
  draftGeneration?: number;
  running: boolean;
  /** Identity of a running turn eligible for non-interrupting guidance. */
  steeringTurn?: string;
  disabled?: boolean;
  /** An accepted draft may only retry its acknowledgement. */
  inputLocked?: boolean;
  /** Disables submission without blocking typing (e.g. while draft model preferences are loading). */
  sendDisabled?: boolean;
  /** Allows sending with an empty text box (e.g. handoff continuation without an extra note). */
  allowEmptySend?: boolean;
  /** Custom accessible label and tooltip for the send button. */
  sendLabel?: (hasContent: boolean) => string;
  /** Clicking '+' opens the attachment picker directly instead of the command palette. */
  directAttach?: boolean;
  /** Focus the textarea on mount on pointer devices so typing or Cmd+V paste works right away. */
  autoFocus?: boolean;
  /** Called on Escape when no popup or menu inside the composer consumed it. */
  onEscape?: () => void;
  /** Extra class name on the outer `.composer` wrapper. */
  className?: string;
  /** Minimal composer interior: single quiet attachment button on left, no standalone '@' clutter. */
  surfaceClean?: boolean;
  placeholder: string;
  mentionOptions?: AgentMention[];
  collaboration?: (select: (mention: AgentMention) => void, selected: AgentMention[], anchorRef: RefObject<HTMLButtonElement>, openSignal: number) => ReactNode;
  collaborationActive?: boolean;
  mentionDirectories?: string[];
  /** Browse another machine's folders for an instance there; `choose` sets that one's folder. */
  onBrowseMentionDir?: (mention: AgentMention, choose: (cwd: string) => void) => void;
  /** A control of the app's own on an agent's line, such as the model its member starts with. */
  mentionExtra?: (mention: AgentMention) => ReactNode;
  /** The mark of the agent behind a choice, for the @ list. */
  mentionIcon?: (mention: AgentMention) => string | undefined;
  /** Report the created thread's scoped draft key before uploads, or null on rollback. */
  onSend: (text: string, images: PreparedImage[], mentions?: AgentMention[], videos?: PreparedVideo[], onCreated?: (draftKey: string | null) => void, references?: string[], identity?: DraftSendIdentity, mode?: 'send' | 'queue' | 'steer') => Promise<void> | void;
  /** When the receiver supports idempotent sends, correlate local drafts with its receipts. */
  delivery?: { scope: string | null; receipts: readonly DraftSendIdentity[] };
  /** Some callers return the waiting messages that Stop removed from the queue. */
  onStop: () => void | Promise<void | { dropped: string[]; mentions?: AgentMention[] }>;
  /** Strip above the text area: which agent and which directory. */
  header: ReactNode;
  /** Native planning is offered in the add menu only when the agent supports it. */
  planMode?: { active: boolean; disabled: boolean; onChange: (active: boolean) => void };
  /** Writing mode, offered next to plan mode. */
  writingMode?: WritingMode;
  /**
   * A band above the input, such as writing mode's stages. As a function it is handed `take`, which
   * empties the box and returns what was written, for a control that carries the draft elsewhere.
   */
  banner?: ReactNode | ((take: () => string) => ReactNode);
  /**
   * The thread's agent (`current`, shown as `from`) is out of plan: one instance brought in with @
   * takes the thread over through `go`, with what was written as its note, instead of being sent work.
   */
  takeover?: { from: string; current: string; go: (agent: string, note: string, references: string[]) => Promise<void> };
  /** Controls at the left of the bottom bar, after the add menu. */
  left: ReactNode | ((text: string, hasMedia: boolean, busy: boolean) => ReactNode);
  /** Controls at the right of the bottom bar, before the send button. */
  right: ReactNode;
  /** Inline ✨ freeform Goal optimization, enabled only on the fresh main loop draft canvas. */
  goalOptimize?: { api: GoalOptimizeApi; cwd: string | null; agent?: string | null; model?: string | null };
  /** Host-owned extension actions stay reachable when the phone composer is collapsed. */
  composerActions?: ReactNode;
  voiceControls?: ReactNode;
  /** The agent's own slash commands. */
  commands: SlashCommand[];
  goal?: GoalCapability;
  /** The thread's native goal right now, when the agent's state can be followed live. */
  goalState?: import('../api').GoalView | null;
  /** Things the hub does itself, offered in the same menu. */
  actions: HubAction[];
  /** Agent commands left out because a hub action replaces them. */
  hiddenCommands: string[];
  onAction: (id: string) => void;
  /** Why pictures cannot be attached right now, or null when they can. */
  attachBlocked: string | null;
  attachmentsBlocked?: string;
  /** New team tasks accept pictures but cannot upload other files before a thread exists. */
  uploadsBlocked?: string;
  /** Something worth knowing about how attached pictures will be read, shown on the attach button. */
  attachNote?: string | null;
  onError: (message: string) => void;
  /** Messages sent while a turn was running, waiting to go out. */
  queued: QueuedMessage[];
  /** The native model queue for the running turn, such as Trae's live queue position. */
  modelQueue?: ModelQueue | null;
  onRemoveQueued: (id: string) => void;
  /** Takes a waiting message out of the queue and returns it, to be edited in the box. */
  /** Videos and files may come later than the text: restoring them can mean downloading them again. */
  onEditQueued: (id: string) => Promise<{ text: string; images: OutgoingImage[]; videos?: PreparedVideo[] | Promise<PreparedVideo[]>; mentions?: AgentMention[] }>;
  /** Interrupt the running turn and send this waiting message next. */
  onSendQueuedNow: (id: string) => void;
  /** Reorder waiting messages in the queue. */
  onReorderQueued?: (ids: string[]) => Promise<void> | void;
  /** Text to put back in the box, such as messages that were waiting when the user pressed stop. */
  discussion?: { prefix: string; consumed: () => void };
  restore: { text: string; nonce: number; mentions?: AgentMention[] } | null;
  /** A passage noted out of a message, to go along with what is typed. Each one adds to the list. */
  note: (DraftNote & { nonce: number }) | null;
  /** Acknowledge delivery so the parent does not replay the note after this box remounts. */
  onNoteConsumed?: (id: string) => void;
  /** Told which notes are in the box, so their passages can stay highlighted in the conversation. */
  onNotesChange?: (notes: DraftNote[]) => void;
  /** Resolve provenance only when the pasted quote belongs to this machine. */
  quoteSource?: (threadId: string, turnId: string, host?: string | null) => NoteSource | undefined;
  /** Loaders for previewing quoted image thumbnails inside `.notes`. */
  noteImages?: NoteImageLoaders;
  /** The thread's latest message from the user, as it was sent; null when there is none or it is not known yet. */
  lastSent?: { turnId: string; text: string } | null;
}

const ACTION_ICONS: Record<string, (p: { size?: number }) => JSX.Element> = {
  new: IconEdit,
  model: IconCube,
  permission: IconShield,
  rename: IconEdit,
  pin: IconPin,
  archive: IconArchive,
  fork: IconFork,
  import: IconImport,
  status: IconInfo,
  export: IconCopy,
  help: IconHelp,
};

const sameSending = (a?: Sending | null, b?: Sending | null): boolean =>
  Boolean(a && b && a.text === b.text && a.after === b.after
    && a.delivery?.scope === b.delivery?.scope && a.delivery?.id === b.delivery?.id);

const matchesSendingText = (text: string, sending: Sending): boolean =>
  sending.delivery ? text === sending.text : sameReferencedMessage(text, sending.text);

// A changed message no longer matches a recovery copy, including an edit made off screen.
function changedDraft(current: Draft, change: Partial<Draft>): Draft {
  const next = { ...current, ...change };
  if (next.sending && !matchesSendingText(asMessage(next.text, next.notes, next.references), next.sending)) delete next.sending;
  return next;
}

const isOptimisticDraftKey = (key: string | undefined): boolean =>
  Boolean(key && (isOptimisticThreadId(key) || (key.startsWith('host:') && isOptimisticThreadId(key.slice(key.indexOf(':', 5) + 1)))));

type Selectable = Exclude<MenuRow, { type: 'heading' }>;

export function Composer({
  draftKey,
  draftGeneration = 0,
  running,
  steeringTurn,
  disabled,
  inputLocked,
  sendDisabled,
  allowEmptySend = false,
  sendLabel,
  directAttach = false,
  autoFocus = false,
  onEscape,
  className,
  surfaceClean = false,
  placeholder,
  onSend,
  onStop,
  header,
  planMode,
  writingMode,
  banner,
  takeover,
  left,
  right,
  goalOptimize,
  composerActions,
  voiceControls,
  commands,
  goal,
  goalState,
  actions,
  hiddenCommands,
  onAction,
  attachBlocked,
  attachmentsBlocked,
  uploadsBlocked,
  attachNote,
  onError,
  queued: queuedProp,
  modelQueue = null,
  onRemoveQueued,
  onEditQueued,
  onSendQueuedNow,
  onReorderQueued,
  restore,
  discussion,
  note,
  onNoteConsumed,
  onNotesChange,
  noteImages,
  quoteSource,
  lastSent = null,
  delivery,
  mentionOptions = [],
  collaboration,
  collaborationActive,
  mentionDirectories = [],
  onBrowseMentionDir,
  mentionIcon,
  mentionExtra,
  referenceSource,
  referenceOnMention = true,
  reference,
  onReferenceConsumed,
}: Props) {
  const narrow = useIsNarrow();
  const [text, setText] = useState('');
  const [references, setReferences] = useState<ContextReference[]>([]);
  const [referenceSignal, setReferenceSignal] = useState(0);
  const [referenceQuery, setReferenceQuery] = useState('');
  const [mentions, setMentions] = useState<AgentMention[]>([]);
  const [mentionActive, setMentionActive] = useState(0);
  const [mentionDismissed, setMentionDismissed] = useState(false);
  const [selection, setSelection] = useState({ text: '', start: 0, end: 0 });
  const [notes, setNotes] = useState<DraftNote[]>([]);
  const [busy, setBusy] = useState(false);
  const [menuBusy, setMenuBusy] = useState(false);
  /** The send has been going for a while: a picture uploading over a slow line, an agent waking up. */
  const [slow, setSlow] = useState(false);
  const [images, setImages] = useState<PreparedImage[]>([]);
  const [videos, setVideos] = useState<PreparedVideo[]>([]);
  // Waiting messages being taken back into the box, hidden before the thread list catches up.
  const [taking, setTaking] = useState<string[]>([]);
  const queued = useMemo(() => taking.length ? queuedProp.filter(q => !taking.includes(q.id)) : queuedProp, [queuedProp, taking]);
  const queueDrag = useQueueDragReorder({
    ids: queued.map((q) => q.id),
    enabled: Boolean(onReorderQueued && queued.length > 1),
    onReorder: onReorderQueued,
  });
  const orderedQueued = useMemo(
    () => applyQueueOrder(queued, (q) => q.id, queueDrag.pendingOrder),
    [queued, queueDrag.pendingOrder],
  );
  // Several waiting rows can take over the space reserved for the conversation on any viewport.
  // They start as one summary row; a failed message keeps the list open because its recovery is urgent.
  const [queueOpen, setQueueOpen] = useState(false);
  useEffect(() => { setQueueOpen(false); }, [draftKey]);
  useEffect(() => { if (queued.length <= 1) setQueueOpen(false); }, [queued.length]);
  const queueHasError = queued.some(q => q.error);
  const compactQueue = queued.length > 1 && !queueHasError;
  const queuedPreview = (q: QueuedMessage) =>
    q.childTaskReport
      ? childTaskReportSummary(q.childTaskReport)
      : q.channel?.parts
        ? channelRows(q.channel, q.text).map((row, index) => `${index > 0 ? ' · ' : ''}${row.text}`).join('')
        : referencePreview(q.text) || (q.targets?.length ? t('app.collab') : q.files ? t('uploads.file') : q.videos ? t('videos.video') : t('images.image'));
  useEffect(() => {
    setTaking(current => current.length && current.some(id => !queuedProp.some(q => q.id === id)) ? current.filter(id => queuedProp.some(q => q.id === id)) : current);
  }, [queuedProp]);
  const [videoPreview, setVideoPreview] = useState<PreparedVideo | null>(null);
  const [preparing, setPreparing] = useState(0);
  const preparingRef = useRef(preparing);
  preparingRef.current = preparing;
  const [dragOver, setDragOver] = useState(false);
  const [active, setActive] = useState(0);
  const [dismissed, setDismissed] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [collaborationSignal, setCollaborationSignal] = useState(0);
  const [addQuery, setAddQuery] = useState('');
  const [catalog, setCatalog] = useState<'all' | 'actions' | 'skills'>('all');
  /** A picture being looked at full size before it goes out. */
  const [preview, setPreview] = useState<PreparedImage | null>(null);
  /** A quoted image thumbnail opened full size from `.notes`. */
  const [notePreview, setNotePreview] = useState<{ noteId: string; url: string; name: string } | null>(null);
  const [editingNoteId, setEditingNoteId] = useState<string | null>(null);
  const [editingComment, setEditingComment] = useState('');
  const noteEditRef = useRef<NoteEditSession>(EMPTY_NOTE_EDIT);
  const noteEditComposingRef = useRef(false);
  const noteEditInputRef = useRef<HTMLInputElement | null>(null);
  const ref = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const revealSelection = useRef(false);
  const paletteRef = useRef<HTMLDivElement>(null);
  const addRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const isTouch = useIsTouch();
  // Scope is the draft identity only. goalOptimize cwd/presence must NOT join it: the optimize
  // hook watches cwd and api through independent effects, while a scope change here would flip
  // loadedScope and stop the render-time draftRef sync, silently dropping state-only additions
  // (images/mentions/slash-command fills) that land after a cold-start cwd load or cwd switch.
  const scope = JSON.stringify([draftKey, draftGeneration]);
  const scopeRef = useRef(scope); scopeRef.current = scope;
  const loadedScope = useRef(scope);
  const [unconfirmed, setUnconfirmed] = useState<UnconfirmedDraft[]>();
  const [inspecting, setInspecting] = useState<UnconfirmedDraft>();
  const inFlight = useRef<Sending | null>(null);
  const unsettled = inFlight.current != null && matchesSendingText(asMessage(text, notes, references, images), inFlight.current);
  const draftRef = useRef<Draft>({ text, notes, references, images, videos });
  // A navigation renders before its layout cleanup. Keep the departing draft, not the arriving key's stale state.
  if (loadedScope.current === scope) draftRef.current = { text, notes, references, images, videos, mentions, unconfirmed, ...(unsettled ? { sending: inFlight.current! } : {}) };
  const sendingRef = useRef<{ key: string | undefined; origin: string | undefined; scope: string; sent: Draft } | null>(null);
  const previousDraftKey = useRef<string | undefined>(draftKey);
  const keyRef = useRef(draftKey);
  keyRef.current = draftKey;
  const canSave = (key: string) => sendingRef.current?.key !== key || queueSends.has(key);
  const updateDraft = (change: Partial<Draft>, durable = true) => {
    const current = draftRef.current;
    const next = changedDraft(current, change);
    if (change.sending) inFlight.current = next.sending ?? null;
    else if (!next.sending && current.sending?.delivery && inFlight.current === current.sending) inFlight.current = null;
    draftRef.current = next;
    if ('unconfirmed' in change) setUnconfirmed(next.unconfirmed);
    if (change.text !== undefined) setText(change.text);
    if (change.references !== undefined) setReferences(change.references);
    if (change.notes !== undefined) setNotes(change.notes);
    if (change.mentions !== undefined) setMentions(change.mentions);
    if (change.images !== undefined) setImages(change.images);
    if (change.videos !== undefined) setVideos(change.videos);
    if (keyRef.current !== undefined && canSave(keyRef.current)) {
      if (durable) keepDraft(keyRef.current, next);
      else drafts.set(keyRef.current, next);
    }
  };

  useEffect(() => { setAddOpen(false); }, [draftKey, draftGeneration, narrow]);
  useEffect(() => { setCollaborationSignal(0); }, [draftKey]);
  useEffect(() => {
    if (!addOpen) return;
    const outside = (event: PointerEvent) => {
      if (!paletteRef.current?.contains(event.target as Node) && !addRef.current?.contains(event.target as Node)) {
        setAddOpen(false);
        setDismissed(true);
      }
    };
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      setAddOpen(false);
      setDismissed(true);
      (addRef.current ?? ref.current)?.focus();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [addOpen]);

  const runMenuCommand = async (command: string) => {
    setMenuBusy(true);
    try {
      // Menu controls are independent of the unsent draft and its attachments.
      await onSend(command, [], undefined, undefined, undefined, []);
    } catch (error) {
      onError(error instanceof Error ? error.message : String(error));
    } finally { setMenuBusy(false); }
  };
  // Starting a goal works like Codex: the command lands in the box, the objective is typed
  // right after it and sent as an ordinary message. No form of the composer's own.
  const chooseGoal = (action: GoalAction) => {
    if (action === 'set') {
      setText(current => /^\s*\/goal\b/.test(current) ? current : `/goal ${current}`);
      requestAnimationFrame(() => {
        const el = ref.current;
        if (!el) return;
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      });
      return;
    }
    void runMenuCommand(action === 'show' ? '/goal' : `/goal ${action}`);
  };

  const rows = useMemo(() => {
    const query = addOpen ? addQuery : slashQuery(text);
    if (query === null) return [];
    if (addOpen && catalog !== 'all') {
      const entries = commands.filter(c => catalog === 'skills' ? c.kind !== 'command' : c.kind !== 'skill' && c.kind !== 'prompt');
      return searchCommands(query, catalog === 'actions' ? actions.filter(a => !['help', 'skills'].includes(a.id)) : [], entries, [...hiddenCommands, ...(goal ? ['goal'] : [])]);
    }
    const additions: HubAction[] = [{ id: 'composer:attach', label: t('composerMenu.attach'), hint: '', keywords: ['attach', 'image', 'video', 'file', '附件', '文件'] }];
    if (referenceSource) additions.push({ id: 'composer:reference', label: t('references.add'), hint: '', keywords: ['reference', '引用', '目录', '会话'] });
    if (collaboration) additions.push({ id: 'composer:collaboration', label: t('app.collab'), hint: '', keywords: ['collaboration', 'agents', '协作'] });
    if (planMode) additions.push({ id: 'composer:plan', label: t('composerMenu.planMode'), hint: planMode.disabled ? t('composer.planAfterTurn') : planMode.active ? t('composer.planActive') : t('composerMenu.planOn'), keywords: ['plan', '计划'], disabled: planMode.disabled });
    if (writingMode) additions.push({ id: 'composer:writing', label: t('writing.mode'), hint: writingMode.active ? t('writing.off') : t('writing.modeHint'), keywords: ['writing', 'write', '写作', '文章'], disabled: writingMode.disabled });
    if (goal) {
      for (const { action, blocked } of goalMenuActions(goal, running, !!planMode?.active)) {
        additions.push({ id: `composer:goal:${action}`, label: t(`goal.${action}`), hint: blocked || (action === 'set' ? t('composer.goalSetHint') : ''), keywords: ['goal', '目标', 'target'], disabled: !!blocked });
      }
    }
    const group = (label: string, entries: HubAction[]): MenuRow[] => searchCommands(query, entries, []).map(row => row.type === 'heading' ? { ...row, label } : row);
    // Both desktop entry points share one catalog, ordering and filtering behavior.
    return [
      ...(!narrow ? group(t('composer.add'), additions) : []),
      ...searchCommands(query, actions, commands, hiddenCommands),
    ];
  }, [addOpen, addQuery, catalog, text, narrow, actions, commands, hiddenCommands, planMode, writingMode, goal, running, collaboration, referenceSource]);
  const selectable = useMemo(() => rows.filter((r): r is Selectable => r.type !== 'heading' && !(r.type === 'action' && r.action.disabled)), [rows]);
  const menuOpen = addOpen || (rows.length > 0 && !dismissed);

  const readSelection = (el: HTMLTextAreaElement) => setSelection({ text: el.value, start: el.selectionStart, end: el.selectionEnd });
  const mentionMatch = mentionAt(text, selection.text === text ? selection.start : text.length, selection.text === text ? selection.end : text.length);
  const mentionRows = mentionOptions.filter(m => !mentions.some(v => v.id === m.id && v.kind === m.kind) && (!mentionMatch?.query || `${m.label} ${m.id}`.toLowerCase().includes(mentionMatch.query.toLowerCase())));
  const mentionOpen = !referenceSource && Boolean(mentionMatch && mentionRows.length && !mentionDismissed && !addOpen);
  const openReferences = (query = '') => { setReferenceQuery(query); setReferenceSignal(value => value + 1); setMentionDismissed(true); };
  const referenceMention = useRef<{ scope: string; prefix: string } | null>(null);
  useEffect(() => {
    const previous = referenceMention.current;
    if (previous && (previous.scope !== scope || !text.startsWith(previous.prefix))) referenceMention.current = null;
    if (!referenceOnMention || !referenceSource || !mentionMatch || addOpen || text !== draftRef.current.text) return;
    const prefix = text.slice(0, mentionMatch.start + 1);
    // Closing a picker dismisses this @ even if focus/caret events or a parent refresh arrive later.
    if (referenceMention.current?.prefix === prefix) return;
    referenceMention.current = { scope, prefix };
    openReferences(mentionMatch.query);
  }, [referenceSource, referenceOnMention, text, scope, mentionMatch?.start, mentionMatch?.query, addOpen]);
  const pickerPending = useRef(false);
  const [pickingReference, setPickingReference] = useState(false);
  const setPickerPending = (value: boolean) => { pickerPending.current = value; setPickingReference(value); };
  const referencePaste = useReferencePaste(referenceSource?.api, scope, {
    text,
    readText: () => draftRef.current.text,
    changeText: value => updateDraft({ text: value }),
    attach: (reference, pointer, value) => {
      const current = draftRef.current;
      const addedNote: DraftNote | null = pointer.quote !== undefined && reference.turnId && reference.sourceId
        ? { id: noteId(), quote: pointer.quote, comment: '', reference, source: { threadId: reference.sourceId, turnId: reference.turnId, elsewhere: true } }
        : null;
      const nextReferences = addedNote ? current.references ?? [] : mergeReferences(current.references ?? [], [reference]);
      const nextNotes = addedNote ? [...current.notes, addedNote] : current.notes;
      if (attachedReferences(nextReferences, nextNotes).length > 12) { onError(t('references.limit', 12)); return; }
      updateDraft({ text: value, references: nextReferences, notes: nextNotes });
    },
    onError,
  });
  usePendingReferences(referenceSource?.api, scope, attachedReferences(references, notes), (id, resolved) => {
    const current = draftRef.current;
    const replace = (value: ContextReference) => value.id === id ? { ...resolved, ...(value.automatic ? { automatic: true } : {}) } : value;
    updateDraft({ references: (current.references ?? []).map(replace), notes: current.notes.map(note => note.reference?.id === id ? { ...note, reference: replace(note.reference) } : note) });
  }, onError, () => attachedReferences(draftRef.current.references ?? [], draftRef.current.notes));
  const referencePending = () => referencePaste.isPending() || pickerPending.current || attachedReferences(draftRef.current.references ?? [], draftRef.current.notes).some(value => value.pending);
  const syncNoteEditDomValue = (targetId?: string) => {
    const input = noteEditInputRef.current;
    const current = noteEditRef.current;
    if (input && current.id && (targetId === undefined || current.id === targetId)) {
      noteEditRef.current = { ...current, comment: input.value };
    }
  };
  const resetNoteEdit = () => {
    noteEditRef.current = EMPTY_NOTE_EDIT;
    noteEditComposingRef.current = false;
    setEditingNoteId(null);
    setEditingComment('');
  };
  const focusNoteEditEnd = () => {
    const input = noteEditInputRef.current;
    if (!input) return;
    input.focus();
    const len = input.value.length;
    try {
      input.setSelectionRange(len, len);
    } catch {
      // Ignore input types that do not support selection ranges.
    }
  };
  const startNoteEdit = (targetId: string) => {
    syncNoteEditDomValue();
    const next = beginNoteEdit(draftRef.current.notes, noteEditRef.current, targetId);
    noteEditRef.current = next.session;
    noteEditComposingRef.current = false;
    flushSync(() => {
      if (next.changed) updateDraft({ notes: next.notes });
      setEditingNoteId(next.session.id);
      setEditingComment(next.session.comment);
    });
    focusNoteEditEnd();
  };
  const changeNoteEdit = (value: string) => {
    if (noteEditRef.current.id) noteEditRef.current = { ...noteEditRef.current, comment: value };
    setEditingComment(value);
  };
  const commitNoteEdit = (targetId?: string, durable = true) => {
    syncNoteEditDomValue(targetId);
    const next = commitNoteEditSession(draftRef.current.notes, noteEditRef.current, targetId);
    if (next.session === noteEditRef.current) return;
    noteEditRef.current = next.session;
    noteEditComposingRef.current = false;
    setEditingNoteId(null);
    setEditingComment('');
    if (next.changed) updateDraft({ notes: next.notes }, durable);
  };
  const cancelNoteEdit = () => {
    noteEditRef.current = cancelNoteEditSession(noteEditRef.current);
    noteEditComposingRef.current = false;
    setEditingNoteId(null);
    setEditingComment('');
    ref.current?.focus();
  };
  const blurNoteEdit = (targetId: string) => {
    if (noteEditRef.current.canceled) {
      noteEditRef.current = EMPTY_NOTE_EDIT;
      noteEditComposingRef.current = false;
      return;
    }
    commitNoteEdit(targetId);
  };
  useLayoutEffect(() => {
    setReferenceSignal(0); setReferenceQuery(''); setPickerPending(false);
    resetNoteEdit(); setNotePreview(null);
    referenceMention.current = null;
  }, [scope]);
  const chooseReference = (reference: ContextReference) => {
    const current = draftRef.current;
    const next = mergeReferences(current.references ?? [], [reference]);
    if (attachedReferences(next, current.notes).length > 12) { onError(t('references.limit', 12)); return; }
    updateDraft({ references: next, ...(mentionMatch ? { text: current.text.slice(0, mentionMatch.start) + current.text.slice(mentionMatch.end) } : {}) });
    setMentionDismissed(true);
    ref.current?.focus();
  };
  const restoreMessage = (value: string) => {
    referencePaste.invalidate();
    updateDraft(prependMessage(messageDraft(value), draftRef.current));
  };
  const taskRefs = useRef<Array<HTMLTextAreaElement | null>>([]);
  const mentionListRef = useRef<HTMLDivElement>(null);
  const chooseMention = (mention: AgentMention, replaceQuery = true) => {
    const existing = mentions.findIndex(m => m.id === mention.id && m.kind === mention.kind);
    const target = existing < 0 ? mentions.length : existing;
    // Mount and focus inside the tap gesture so mobile browsers can open the keyboard.
    flushSync(() => {
      if (existing < 0) setMentions(prev => [...prev, mention]);
      if (replaceQuery && mentionMatch) setText(prev => prev.slice(0, mentionMatch.start) + prev.slice(mentionMatch.end));
      setMentionDismissed(true);
    });
    taskRefs.current[target]?.focus();
  };
  // Turned away once, the list stays away for that @: the word after it is the user's own. A new @ asks again.
  const mentioning = mentionMatch !== null;
  useEffect(() => { setMentionActive(0); }, [text, selection.start]);
  useEffect(() => { if (!mentioning) setMentionDismissed(false); }, [mentioning]);
  useEffect(() => { setMentionDismissed(false); }, [mentionMatch?.start, draftKey]);
  useEffect(() => {
    if (mentionOpen) mentionListRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [mentionActive, mentionOpen, mentionMatch?.query]);

  // Typing changes the list, so the highlight goes back to the first row and a dismissed menu can reopen.
  useEffect(() => {
    setActive(0);
    setDismissed(false);
  }, [text]);
  useEffect(() => { setActive(0); }, [addQuery, addOpen]);

  // A passage or image noted out of a message joins the others. Keyed on the nonce: the same passage can be noted twice.
  useEffect(() => {
    if (!note) return;
    const { nonce: _nonce, ...added } = note;
    const current = draftRef.current;
    if (attachedReferences(current.references ?? [], [...current.notes, added]).length > 12) {
      added.pendingImages?.forEach((img) => URL.revokeObjectURL(img.previewUrl));
      onError(t('references.limit', 12));
    } else {
      const merged = addNoteWithImages(current.notes, current.images, added, MAX_IMAGES, preparing);
      merged.rejectedUrls.forEach((url) => URL.revokeObjectURL(url));
      if (merged.droppedCount > 0) onError(t('composer.maxImagesDropped', MAX_IMAGES));
      if (merged.addedNote) {
        updateDraft({
          notes: merged.notes,
          ...(merged.images.length !== current.images.length ? { images: merged.images } : {}),
        });
      }
    }
    onNoteConsumed?.(added.id);
    ref.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [note?.nonce]);
  useEffect(() => onNotesChange?.(notes), [notes, onNotesChange]);
  useEffect(() => {
    if (!reference) return;
    const current = draftRef.current;
    const next = reference.replaceAutomatic ? replaceAutomaticReference(current.references ?? [], reference.value)
      : mergeReferences(current.references ?? [], reference.value ? [reference.value] : []);
    if (attachedReferences(next, current.notes).length > 12) onError(t('references.limit', 12));
    else updateDraft({ references: next });
    onReferenceConsumed?.(reference.value?.id);
    ref.current?.focus();
    // Delivery is keyed to one action, like a picked note.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reference?.nonce]);

  useEffect(() => {
    if (!revealSelection.current) return;
    revealSelection.current = false;
    listRef.current?.querySelector('[data-active="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [active]);
  useEffect(() => { if (menuOpen) paletteRef.current?.scrollTo({ top: 0 }); }, [addQuery, text, menuOpen]);

  // Text handed back goes in front of whatever is being typed, so nothing is lost either way.
  useEffect(() => {
    if (!restore) return;
    if (restore.mentions?.length) setMentions(current => [...restore.mentions!, ...current]);
    restoreMessage(restore.text);
    ref.current?.focus();
    // Keyed on the nonce: the same text can be handed back twice.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [restore?.nonce]);

  // Each thread has its own draft. Swapped before paint, so the old text never flashes in the new
  // thread. The pictures' object URLs go with the draft; they are released once it is sent.
  const showDraft = (saved: Draft | undefined) => {
    const next: Draft = saved ?? { text: '', notes: [], references: [], mentions: [], images: [], videos: [] };
    loadedScope.current = scope;
    draftRef.current = next;
    inFlight.current = next.sending ?? null;
    setUnconfirmed(next.unconfirmed);
    setInspecting(undefined);
    setText(next.text);
    setReferences(next.references ?? []);
    setMentions(next.mentions ?? []);
    setNotes(next.notes);
    setImages(next.images);
    setVideos(next.videos ?? []);
    setVideoPreview(null);
    if (saved?.focus) {
      saved.focus = false;
      ref.current?.focus();
    }
  };
  useLayoutEffect(() => {
    const previous = previousDraftKey.current;
    previousDraftKey.current = draftKey;
    if (draftKey === undefined) {
      loadedScope.current = scope;
      return;
    }
    const activeSend = sendingRef.current;
    const inActiveFlow = Boolean(
      activeSend
      && (draftKey === activeSend.key || isOptimisticDraftKey(draftKey))
      && (previous === activeSend.origin || previous === activeSend.key || isOptimisticDraftKey(previous)),
    );
    if (inActiveFlow) {
      loadedScope.current = scope;
    } else {
      const saved = loadDraft(draftKey);
      showDraft(activeSend && draftKey === activeSend.key && sameSending(saved?.sending, activeSend.sent.sending) ? undefined : saved);
    }
    return () => {
      const draft = draftRef.current;
      // A same-key navigation already replaced the automatic source in memory and storage.
      if (keyRef.current === draftKey && scopeRef.current !== scope) return;
      // Keep the durable `sending` marker intact until the in-flight request settles.
      if (!canSave(draftKey)) return;
      if (isOptimisticDraftKey(draftKey)) return;
      // A creation receipt or send completion may already have moved/cleared this marked draft.
      // A late layout cleanup must not resurrect it or replace a newer draft.
      if (draft.sending && !sameSending(loadDraft(draftKey)?.sending, draft.sending)) return;
      keepDraft(draftKey, draft);
    };
  }, [draftKey, draftGeneration]);

  // Apply only after restoring this thread's draft. Keep its attachments and mentions intact.
  const focusEnd = useRef(false);
  useEffect(() => {
    if (!discussion) return;
    const { prefix } = discussion;
    const current = draftRef.current.text;
    const line = prefix + '\n';
    focusEnd.current = true;
    updateDraft({ text: current.startsWith(line) ? current : line + current });
    discussion.consumed();
  }, [discussion]);
  useLayoutEffect(() => {
    const input = ref.current;
    if (!input || !focusEnd.current) return;
    focusEnd.current = false;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });

  const takeDraft = (): string => {
    if (sendingRef.current) return '';
    commitNoteEdit(undefined, false);
    const current = draftRef.current;
    const message = asMessage(current.text, current.notes, current.references, current.images);
    referencePaste.invalidate();
    setReferenceSignal(0);
    // The box may be gone before it renders again; its last word on the draft must be the empty one.
    resetNoteEdit();
    updateDraft({ text: '', notes: [], references: [] });
    return message;
  };

  // Written down shortly after typing pauses, so a reload keeps it. The timer reads the box as it
  // is when it fires, so a switch to another thread in between saves under the right one.
  const flush = () => {
    if (keyRef.current !== undefined && canSave(keyRef.current)) keepDraft(keyRef.current, draftRef.current);
  };
  useEffect(() => {
    if (draftKey === undefined) return;
    const timer = setTimeout(flush, SAVE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [draftKey, text, notes, references, mentions]);
  useEffect(() => {
    if (draftKey === undefined) return;
    const flushWhenHidden = () => {
      if (document.visibilityState === 'hidden') flush();
    };
    window.addEventListener('pagehide', flush);
    window.addEventListener('beforeunload', flush);
    document.addEventListener('visibilitychange', flushWhenHidden);
    return () => {
      window.removeEventListener('pagehide', flush);
      window.removeEventListener('beforeunload', flush);
      document.removeEventListener('visibilitychange', flushWhenHidden);
    };
  }, [draftKey]);
  // A queue row or a later turn with identical text could belong to another send.
  // Only an operation receipt can retire a detached recovery copy automatically.
  useEffect(() => {
    const pending = draftRef.current.unconfirmed;
    if (!pending?.length || !delivery?.receipts.length) return;
    const remaining = pending.filter(copy => {
      const identity = copy.sending.delivery;
      if (!identity || !delivery.receipts.some(receipt => receipt.scope === identity.scope && receipt.id === identity.id)) return true;
      releaseAttachments(copy);
      return false;
    });
    if (remaining.length !== pending.length) updateDraft({ unconfirmed: remaining });
  }, [unconfirmed, delivery?.receipts]);
  // A receipt resolves the original operation even after a reload. Ordinary sends
  // still recover from the user's next message in the thread.
  useEffect(() => {
    const mark = inFlight.current;
    if (!unsettled || !mark) return;
    const identity = mark.delivery;
    if (identity) {
      if (!delivery?.receipts.some(receipt => receipt.scope === identity.scope && receipt.id === identity.id)) return;
    } else if (!lastSent || lastSent.turnId === mark.after || !sameReferencedMessage(lastSent.text, mark.text)) return;
    inFlight.current = null;
    draftRef.current.images.forEach((img) => URL.revokeObjectURL(img.previewUrl));
    draftRef.current.videos?.forEach(video => URL.revokeObjectURL(video.previewUrl));
    setVideos([]);
    setImages([]);
    setText('');
    setNotes([]);
    resetNoteEdit();
    setReferences([]);
    setMentions([]);
    if (draftKey !== undefined) keepDraft(draftKey, draftRef.current.unconfirmed?.length
      ? { text: '', notes: [], images: [], unconfirmed: draftRef.current.unconfirmed } : null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [unsettled, lastSent?.turnId, lastSent?.text, draftKey, delivery?.receipts]);
  const draftSlot = useRef<symbol | null>(null);
  if (draftSlot.current === null) draftSlot.current = Symbol('composer-draft');
  const hasDraftBox = hasDraft({ text, notes, images, videos, mentions, references, unconfirmed });
  const activeBox = (): DraftBox | undefined => {
    if (!ref.current || keyRef.current !== draftKey || loadedScope.current !== scopeRef.current) return;
    return {
      current: draftRef.current,
      preparing: preparingRef.current,
      update: updateDraft,
      focus: () => { referencePaste.invalidate(); ref.current?.focus(); },
    };
  };
  useLayoutEffect(() => {
    const slot = draftSlot.current!;
    if (draftKey === undefined) {
      if (liveDrafts.delete(slot)) notifyDraftKeys();
      return;
    }
    const previous = liveDrafts.get(slot);
    if (previous?.key !== draftKey || previous.present !== hasDraftBox) {
      liveDrafts.set(slot, { key: draftKey, present: hasDraftBox, active: activeBox });
      notifyDraftKeys();
    }
    return () => {
      if (liveDrafts.delete(slot)) notifyDraftKeys();
    };
  }, [draftKey, hasDraftBox]);

  // Without a draft to keep them, thumbnails left in the box are released when it goes away.
  useEffect(
    () => () => {
      if (draftKey === undefined) {
        draftRef.current.images.forEach((img) => URL.revokeObjectURL(img.previewUrl));
        draftRef.current.videos?.forEach(video => URL.revokeObjectURL(video.previewUrl));
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const addFiles = async (files: File[]) => {
    if (attachmentsBlocked) return onError(attachmentsBlocked);
    // Pictures go to the model as pictures, videos can be previewed here; anything else is a plain file.
    const pictures = files.filter((f) => f.type.startsWith('image/'));
    const uploads = files.filter((f) => !f.type.startsWith('image/'));
    if (uploads.length && uploadsBlocked) onError(uploadsBlocked);
    if (uploads.length && !uploadsBlocked) {
      let room = MAX_UPLOADS - videos.length;
      let videoRoom = MAX_VIDEOS - videos.filter(isPlayable).length;
      const ready: PreparedVideo[] = [];
      for (const file of uploads) {
        const video = isSupportedVideo(file);
        if (room <= 0) { onError(t('composer.maxUploads', MAX_UPLOADS)); break; }
        if (video && videoRoom <= 0) { onError(t('composer.maxVideos', MAX_VIDEOS)); continue; }
        try {
          ready.push(video ? prepareVideo(file) : prepareFile(file));
          room -= 1;
          if (video) videoRoom -= 1;
        } catch (error) { onError(error instanceof Error ? error.message : t(video ? 'composer.videoFailed' : 'composer.fileFailed')); }
      }
      setVideos(current => [...current, ...ready]);
    }
    if (pictures.length === 0) return;
    if (attachBlocked) return onError(attachBlocked);
    const room = MAX_IMAGES - images.length - preparing;
    if (room <= 0) return onError(t('composer.maxImages', MAX_IMAGES));
    if (pictures.length > room) onError(t('composer.maxImagesDropped', MAX_IMAGES));
    const picked = pictures.slice(0, room);

    setPreparing((n) => n + picked.length);
    const results = await Promise.allSettled(picked.map(prepareImage));
    setPreparing((n) => n - picked.length);

    const ready = results.flatMap((r) => (r.status === 'fulfilled' ? [r.value] : []));
    const failed = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
    if (failed) onError(failed.reason instanceof Error ? failed.reason.message : t('composer.imageFailed'));
    if (ready.length) updateDraft({ images: [...draftRef.current.images, ...ready] }, false);
    ref.current?.focus();
  };

  // The daemon removes the queue entries before replying. Keep their owner and any concurrent
  // send's recovery copy, even if the originating box switches threads or unmounts.
  const beginDraftReturn = () => {
    const pending = draftKey === undefined ? null : { key: draftKey };
    if (pending) {
      pendingReturns.add(pending);
      if (sendingRef.current?.key === pending.key) queueSends.set(pending.key, sendingRef.current);
    }
    return () => { if (pending) pendingReturns.delete(pending); };
  };
  const mergeIntoSource = (edit: (current: Draft, preparing: number) => Partial<Draft>, focus = false) => {
    const box = activeBox() ?? (draftKey !== undefined ? liveDraft(draftKey) : undefined);
    if (box) {
      box.update(edit(box.current, box.preparing));
      if (focus) box.focus();
    } else if (draftKey !== undefined) {
      const current = loadDraft(draftKey) ?? { text: '', notes: [], images: [] };
      keepDraft(draftKey, changedDraft(current, edit(current, 0)));
    }
  };

  const stop = async () => {
    const finish = beginDraftReturn();
    try {
      const result = await onStop();
      if (result && (result.dropped.length || result.mentions?.length)) {
        mergeIntoSource(current => ({
          ...prependMessage(messageDraft(result.dropped.join('\n\n')), current),
          mentions: [...(result.mentions ?? []), ...(current.mentions ?? [])],
        }), true);
      }
    } finally { finish(); }
  };

  // A waiting message goes back in the box, in front of anything typed, pictures included.
  const editQueued = async (id: string) => {
    const finish = beginDraftReturn();

    // The row goes at once; waiting for the thread list to say so left it standing beside its own text.
    setTaking(current => [...current, id]);
    try {
      const taken = await onEditQueued(id);
      mergeIntoSource((current, preparingImages) => {
        const room = Math.max(0, MAX_IMAGES - current.images.length - preparingImages);
        if (taken.images.length > room) onError(t('composer.maxImagesNotRestored', MAX_IMAGES));
        return {
          ...prependMessage(messageDraft(taken.text), current),
          mentions: [...(taken.mentions ?? []), ...(current.mentions ?? [])],
          images: [...taken.images.slice(0, room).map(restoreImage), ...current.images],
        };
      }, true);
      const returnedVideos = await (taken.videos ?? []);
      if (returnedVideos.length) mergeIntoSource(current => {
        const videos = current.videos ?? [];
        const room = Math.max(0, MAX_UPLOADS - videos.length);
        if (returnedVideos.length > room) onError(t('composer.maxUploads', MAX_UPLOADS));
        returnedVideos.slice(room).forEach(video => URL.revokeObjectURL(video.previewUrl));
        return { videos: [...returnedVideos.slice(0, room), ...videos] };
      });
    } catch (e) {
      // The turn ahead of it may have ended in the meantime, taking the message out with it.
      if (e instanceof ApiError && e.status === 404) onError(t('composer.alreadySent'));
      else {
        setTaking(current => current.filter(other => other !== id));
        onError(e instanceof Error ? e.message : t('composer.takeBackFailed'));
      }
    } finally {
      finish();
    }
  };

  const removeImage = (id: string) => {
    const next = removeDraftImage(draftRef.current.notes, draftRef.current.images, id);
    if (next.removed) URL.revokeObjectURL(next.removed.previewUrl);
    updateDraft({ images: next.images, notes: next.notes });
  };

  const choose = (row: Selectable) => {
    if (row.type === 'action' && row.action.disabled) return;
    if (row.type === 'action' && row.action.id === 'help') {
      // Everything there is to run is in this menu; show all of it.
      if (addOpen) { setAddQuery(''); if (!isTouch) searchRef.current?.focus(); }
      else { setText('/'); ref.current?.focus(); }
      return;
    }
    setAddOpen(false);
    setDismissed(true);
    ref.current?.focus();
    if (row.type === 'action') {
      if (!addOpen) setText('');
      const id = row.action.id;
      if (id === 'composer:attach') fileRef.current?.click();
      else if (id === 'composer:reference') openReferences();
      else if (id === 'composer:collaboration') setCollaborationSignal(value => value + 1);
      else if (id === 'composer:plan') planMode?.onChange(!planMode.active);
      else if (id === 'composer:writing') writingMode?.onChange(!writingMode.active);
      else if (id.startsWith('composer:goal:')) chooseGoal(id.slice('composer:goal:'.length) as GoalAction);
      else onAction(id);
    } else {
      setText(current => addOpen ? commandDraft(row.command.name, current, commands) : `/${row.command.name} `);
    }
  };

  const browse = (section: 'actions' | 'skills') => {
    // Mount and focus inside the tap gesture so the browser allows focus at all. On a touch
    // screen the focus would raise the keyboard over the menu, so there the search stays
    // unfocused until the user taps it.
    flushSync(() => { setCatalog(section); setAddQuery(''); setAddOpen(true); setDismissed(true); });
    if (!isTouch) searchRef.current?.focus();
  };

  /**
   * Enter in the menu. A command typed out in full that takes nothing after it runs straight away,
   * as in a terminal; otherwise the highlighted entry is filled in for the user to finish.
   */
  const enter = (row: Selectable) => {
    if (!addOpen && row.type === 'command' && !row.command.hint && text.trim() === `/${row.command.name}`) {
      void submit();
      return;
    }
    choose(row);
  };

  // The person can say no, and the @ goes back to asking for work; a new @ asks again.
  const [takeoverOff, setTakeoverOff] = useState(false);
  useEffect(() => { if (!mentions.length) setTakeoverOff(false); }, [mentions.length]);
  const taker = takeover && !takeoverOff ? takeoverMention(mentions, true, takeover.current) : null;
  const hasContent = !!taker || text.trim() !== '' || images.length > 0 || videos.length > 0 || notes.length > 0 || references.length > 0 || mentions.some((m) => m.task?.trim());
  // On a phone, a box with nothing being written gives up the room: one line, back to two the
  // moment it is touched. Anything in it, waiting in it, or focus keeps the whole box; so does a
  // new thread's strip of agent and directory, which is the choice being made.
  const [focused, setFocused] = useState(false);
  // Folding moves everything above the box down. A tap elsewhere takes the focus at the press, so
  // the box waits for the finger to lift, and the tap to land where it was aimed, before it folds.
  // `leaving` calls off a fold that is still waiting.
  const pressing = useRef(false);
  const leaving = useRef<(() => void) | null>(null);
  const leave = () => {
    leaving.current?.();
    if (!pressing.current) return setFocused(false);
    const off = () => {
      document.removeEventListener('pointerup', fold, true);
      document.removeEventListener('pointercancel', fold, true);
    };
    const fold = () => {
      off();
      const timer = window.setTimeout(() => { leaving.current = null; setFocused(false); }, 0);
      leaving.current = () => window.clearTimeout(timer);
    };
    document.addEventListener('pointerup', fold, true);
    document.addEventListener('pointercancel', fold, true);
    leaving.current = off;
  };
  // A touch on the box itself never folds it. Safari moves the focus at the click, not the
  // press, and a button cannot hold it, so the focus ends up on the page. Folding then would pull
  // the button, and the menu it opened, away. The box stays whole until a tap lands outside it.
  // The press ends with the click, or shortly after the finger lifts.
  const boxRef = useRef<HTMLDivElement>(null);
  // A portaled picker still belongs to its trigger, including during touch focus changes.
  const ownsTarget = (target: EventTarget | null) => {
    if (target instanceof Node && boxRef.current?.contains(target)) return true;
    const panel = target instanceof Element ? target.closest('.pop-panel[id]') : null;
    return Boolean(panel && [...(boxRef.current?.querySelectorAll('[aria-controls]') ?? [])].some(button => button.getAttribute('aria-controls') === panel.id));
  };
  const boxPress = useRef<number | null>(null);
  const endBoxPress = () => {
    if (boxPress.current === null) return;
    window.clearTimeout(boxPress.current);
    boxPress.current = null;
  };
  useEffect(() => {
    const down = (e: PointerEvent) => {
      pressing.current = true;
      // With the focus left on the page (see above) there is no blur to fold on; a tap elsewhere is.
      if (e.target instanceof Node && !ownsTarget(e.target)) {
        endBoxPress();
        if (!ownsTarget(document.activeElement)) leave();
      }
    };
    const up = () => {
      pressing.current = false;
      if (boxPress.current !== null) {
        window.clearTimeout(boxPress.current);
        boxPress.current = window.setTimeout(endBoxPress, 1000);
      }
    };
    document.addEventListener('pointerdown', down, true);
    document.addEventListener('pointerup', up);
    document.addEventListener('pointercancel', up);
    return () => {
      document.removeEventListener('pointerdown', down, true);
      document.removeEventListener('pointerup', up);
      document.removeEventListener('pointercancel', up);
      leaving.current?.();
    };
  }, []);
  const collapsed = !allowEmptySend && !voiceControls && narrow && !header && !hasContent && !unconfirmed?.length && queued.length === 0 && !modelQueue && preparing === 0 && !focused;
  // Fallback auto-resize for browsers without CSS `field-sizing: content` (older iOS Safari, Firefox).
  useLayoutEffect(() => {
    if (SUPPORTS_FIELD_SIZING) return;
    const el = ref.current;
    if (!el || !el.style) return;
    if (collapsed || !text) { el.style.height = ''; return; }
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text, collapsed]);
  const goalControl = text.trim() === '/goal' ? 'show' : text.trim() === '/goal pause' ? 'pause' : text.trim() === '/goal clear' ? 'clear' : null;
  const immediate = !!goalControl && !!goal?.controls.includes(goalControl) && !images.length && !videos.length && !notes.length && !references.length && !mentions.length;
  const runningQueueSteerActive = running && !immediate && !taker && !voiceControls;
  // Videos, routed messages and commands require their own turn in the daemon.
  const split = useTurnSendMode(runningQueueSteerActive && steeringTurn && !videos.length && !references.length
    && !mentions.length && !notes.length && !text.trimStart().startsWith('/') ? JSON.stringify([scope, steeringTurn]) : undefined);
  const queueFull = running && !immediate && queued.length >= MAX_QUEUED;
  const resolvingReference = referencePaste.pending > 0 || pickingReference || attachedReferences(references, notes).some(value => value.pending);
  // The original box can unmount while a send still owns this draft's recovery record.
  const pendingQueueSend = useSyncExternalStore(subscribeDrafts, () => draftKey !== undefined && queueSends.has(draftKey), () => false);
  const showSending = slow || (pendingQueueSend && !busy);
  const canSend = (hasContent || allowEmptySend) && !busy && !pendingQueueSend && !menuBusy && !disabled && !sendDisabled && preparing === 0 && !queueFull && !resolvingReference;
  // The optimize accept path writes the formatted Goal into the box synchronously before submit,
  // so its launch gate must NOT depend on the current textarea content (the user may have cleared
  // the box while the preview was open). Mirrors every send gate except the content check.
  const canLaunchOptimized = !busy && !pendingQueueSend && !menuBusy && !disabled && !sendDisabled && preparing === 0 && !queueFull && !resolvingReference && !sendingRef.current;
  useEffect(() => {
    if (autoFocus && !isTouch) ref.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoFocus, draftKey]);
  const sendPress = useRef<{ pointerId: number; x: number; y: number; moved: boolean } | null>(null);
  const suppressSendClick = useRef(false);
  const sendClickReset = useRef<number | null>(null);
  const composing = useRef(false);
  const pendingImeSend = useRef(false);
  const pendingImeMode = useRef<'send' | 'queue' | 'steer' | undefined>(undefined);
  const imeSendTask = useRef<number | null>(null);
  const imeFallbackTask = useRef<number | null>(null);
  useEffect(() => () => {
    if (sendClickReset.current !== null) window.clearTimeout(sendClickReset.current);
    if (imeSendTask.current !== null) window.clearTimeout(imeSendTask.current);
    if (imeFallbackTask.current !== null) window.clearTimeout(imeFallbackTask.current);
    sendClickReset.current = imeSendTask.current = imeFallbackTask.current = null;
    sendPress.current = null;
    pendingImeMode.current = undefined;
    suppressSendClick.current = composing.current = pendingImeSend.current = false;
  }, [draftKey]);
  const modelQueueNotice = modelQueue
    ? {
        text: modelQueue.position === null ? t('composer.modelQueueWaiting') : t('composer.modelQueuePosition', modelQueue.position),
        message: modelQueue.message,
      }
    : null;

  const flushPendingImeSend = () => {
    if (!pendingImeSend.current || !ref.current) return;
    const requestedMode = pendingImeMode.current;
    pendingImeMode.current = undefined;
    pendingImeSend.current = false;
    composing.current = false;
    const committedText = ref.current.value;
    flushSync(() => updateDraft({ text: committedText }));
    void submitRef.current(requestedMode);
  };

  const submit = async (requestedMode?: 'send' | 'queue' | 'steer') => {
    if (referencePending()) { onError(t('references.pending')); return; }
    // Read the live draft ref: optimize accept synchronously writes the formatted Goal via
    // updateDraft before calling submit, while this render's `canSend` may still reflect a box the
    // user cleared while the preview was open. Only the content requirement is read live; every
    // other gate still applies exactly as in `canSend`.
    const liveHasContent = hasContent || hasDraftContent(draftRef.current);
    const liveCanSend = (liveHasContent || allowEmptySend) && !busy && !pendingQueueSend && !menuBusy && !disabled && !sendDisabled && preparing === 0 && !queueFull && !resolvingReference;
    if (!liveCanSend || sendingRef.current || pendingImeSend.current) return;
    if (composing.current) {
      // Keep this tap: blur asks the native IME to commit, and compositionend (or a short fallback
      // if the keyboard commits silently on blur) resumes the send without deadlocking the button.
      pendingImeSend.current = true;
      pendingImeMode.current = requestedMode;
      if (imeFallbackTask.current !== null) window.clearTimeout(imeFallbackTask.current);
      imeFallbackTask.current = window.setTimeout(() => {
        imeFallbackTask.current = null;
        flushPendingImeSend();
      }, IME_FALLBACK_MS);
      ref.current?.blur();
      return;
    }
    if (attachmentsBlocked && (images.length || videos.length)) return onError(attachmentsBlocked);
    if (uploadsBlocked && videos.length) return onError(uploadsBlocked);
    if (images.length && attachBlocked) return onError(attachBlocked);
    if (taker && (images.length || videos.length)) return onError(t('composer.takeoverAttachments'));
    // A real send wins over any stale optimize preview / error / fill-undo chip: cancel the model
    // call and clear every optimize surface so a late reply can never touch the sent draft.
    optimize.dismiss();
    commitNoteEdit(undefined, false);
    const sent: Draft = {
      text: draftRef.current.text,
      notes: [...draftRef.current.notes],
      references: [...(draftRef.current.references ?? [])],
      mentions: [...(draftRef.current.mentions ?? [])],
      images: [...draftRef.current.images],
      videos: [...(draftRef.current.videos ?? [])],
    };
    const attached = attachedReferences(sent.references ?? [], sent.notes).map(value => value.id);
    if (attached.length > 12) return onError(t('references.limit', 12));
    const message = asMessage(sent.text, sent.notes, sent.references, sent.images);
    const previous = inFlight.current?.text === message ? inFlight.current.delivery : undefined;
    if (previous && previous.scope !== delivery?.scope) return onError(t('composer.sendScopeChanged'));
    const identity = previous ?? (delivery?.scope ? {
      scope: delivery.scope,
      id: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''),
    } : undefined);
    referencePaste.invalidate();
    setReferenceSignal(0);
    setBusy(true);
    const mark: Sending = { text: message, after: lastSent?.turnId ?? null, ...(identity && { delivery: identity }) };
    const sentFrom = draftKey;
    const sentDraft = { ...sent, sending: mark };
    const sendOwner = { key: sentFrom, origin: sentFrom, scope, sent: sentDraft };
    if (sentFrom !== undefined && (runningQueueSteerActive || unconfirmed?.length || queued.length || [...pendingReturns].some(returned => returned.key === sentFrom))) {
      queueSends.set(sentFrom, sendOwner);
    }
    sendingRef.current = sendOwner;
    // Persist the in-flight marker so a mid-send reload still recovers an undelivered draft,
    // while immediately clearing the visible box so follow-up typing never sticks to sent text.
    inFlight.current = null;
    const emptyDraft: Draft = { text: '', notes: [], references: [], mentions: [], images: [], videos: [] };
    draftRef.current = { ...emptyDraft, unconfirmed };
    if (sentFrom !== undefined) {
      if (queueSends.has(sentFrom)) keepDraft(sentFrom, draftRef.current);
      else {
        const store = storage();
        if (store) writeDraft(store, sentFrom, sentDraft);
        drafts.delete(sentFrom);
      }
    }
    setText('');
    setNotes([]);
    resetNoteEdit();
    setReferences([]);
    setMentions([]);
    setImages([]);
    setVideos([]);
    setVideoPreview(null);
    notifyDraftKeys();
    const onCreated = (createdKey: string | null) => {
      if (sendingRef.current !== sendOwner) return;
      const nextKey = createdKey ?? sendOwner.origin;
      if (nextKey === sendOwner.key) return;
      const previousKey = sendOwner.key;
      sendOwner.key = nextKey;
      const s = storage();
      if (previousKey !== undefined && sameSending(loadDraft(previousKey)?.sending, mark)) {
        drafts.delete(previousKey);
        if (s) writeDraft(s, previousKey, null);
        notifyDraftKeys();
      }
      if (nextKey !== undefined && !loadDraft(nextKey) && s) {
        writeDraft(s, nextKey, sentDraft);
        notifyDraftKeys();
      }
    };
    const effectiveMode: 'send' | 'queue' | 'steer' = runningQueueSteerActive
      ? (split.canSteer && (requestedMode ?? split.mode) === 'steer' ? 'steer' : 'queue')
      : 'send';
    const settleQueueSend = (result: 'sent' | 'failed' | 'cancelled' | 'unconfirmed') => {
      const key = sendOwner.key;
      if (key === undefined || queueSends.get(key) !== sendOwner) return false;
      queueSends.delete(key);
      // A remounted box can have newer files than the last saved draft.
      const box = liveDraft(key);
      const current = box?.current ?? drafts.get(key) ?? emptyDraft;
      // A lost response can follow a successful enqueue. Keep it out of the next POST.
      if (result === 'unconfirmed') {
        const unconfirmed = [...(current.unconfirmed ?? []), sentDraft];
        keepDraft(key, { ...current, unconfirmed });
        box?.update({ unconfirmed }, false);
        return true;
      }
      const next = result === 'sent' ? current : { ...prependDraft(sent, current), unconfirmed: current.unconfirmed };
      if (result === 'failed' && !hasDraftContent(current)) next.sending = mark;
      keepDraft(key, next);
      if (result !== 'sent') box?.update(next, false);
      return true;
    };
    const slowTimer = setTimeout(() => setSlow(true), SLOW_SEND_MS);
    try {
      if (taker) await takeover!.go(taker.id, [message, taker.task?.trim()].filter(Boolean).join('\n\n'), attached);
      else await onSend(message, sent.images, sent.mentions, sent.videos, onCreated, attached, identity, effectiveMode);
      const sentKey = sendOwner.key;
      if (!settleQueueSend('sent') && sentKey !== undefined && sameSending(loadDraft(sentKey)?.sending, mark)) {
        if (keyRef.current === sentKey && hasDraftContent(draftRef.current)) keepDraft(sentKey, draftRef.current);
        else keepDraft(sentKey, null);
      }
      if (sentFrom !== undefined && sentFrom !== sentKey && sameSending(loadDraft(sentFrom)?.sending, mark)) {
        keepDraft(sentFrom, null);
      }
      releaseAttachments(sent);
    } catch (error) {
      const outcome = error instanceof SendCancelled ? 'cancelled'
        : error instanceof UnconfirmedTurnError ? 'unconfirmed' : 'failed';
      if (settleQueueSend(outcome)) return;
      const sentKey = sendOwner.key;
      const stored = sentKey !== undefined ? loadDraft(sentKey) : undefined;
      const ownsStorage = sentKey === undefined || !stored || sameSending(stored.sending, mark);
      const viewingOwner = keyRef.current === sentKey || isOptimisticDraftKey(keyRef.current);
      const restored: Draft = {
        ...prependDraft(sent, viewingOwner ? draftRef.current : emptyDraft),
        ...(error instanceof SendCancelled ? {} : { sending: mark }),
      };
      if (keyRef.current !== undefined && keyRef.current !== sentKey && isOptimisticDraftKey(keyRef.current)) {
        drafts.delete(keyRef.current);
      }
      if (ownsStorage) {
        if (sentKey !== undefined) keepDraft(sentKey, restored);
        if (keyRef.current === sentKey) {
          inFlight.current = restored.sending ?? null;
          updateDraft(restored, false);
        }
      }
    } finally {
      clearTimeout(slowTimer);
      setSlow(false);
      if (sendingRef.current === sendOwner) sendingRef.current = null;
      setBusy(false);
      if (keyRef.current === sendOwner.key) {
        if (!isTouch) {
          ref.current?.focus();
        } else if (!hasDraftContent(draftRef.current)) {
          ref.current?.blur();
          setFocused(false);
        }
      }
    }
  };
  const submitRef = useRef(submit);
  submitRef.current = submit;

  // Inline ✨ Goal optimization (fresh main loop draft only). The hook keeps its own abort /
  // generation state; it only reads the box and writes through the same draft + send path.
  const optimize = useGoalOptimize({
    api: goalOptimize?.api,
    cwd: goalOptimize?.cwd ?? null,
    agent: goalOptimize?.agent ?? null,
    model: goalOptimize?.model ?? null,
    text,
    scope,
    acceptEnabled: canLaunchOptimized,
    replaceText: (value) => updateDraft({ text: value }, false),
    focusTextarea: () => ref.current?.focus(),
    launch: (value) => { updateDraft({ text: value }, false); void submit(); },
  });
  // Clicking the ✨ button moves focus onto it (outside the textarea), so the textarea's own
  // onKeyDown never sees Escape. Mirror the addOpen document listener: a document-level Escape
  // closes/cancels an active optimize surface and returns focus to the box. Higher-priority overlays
  // keep their own Escape handling; IME composition keeps its native Escape semantics.
  useEffect(() => {
    if (!goalOptimize || !optimize.active) return;
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      if (isImeComposing({ nativeEvent: event })) return;
      if (addOpen || menuOpen || mentionOpen || editingNoteId) return;
      event.preventDefault();
      optimize.dismiss();
      ref.current?.focus();
    };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [goalOptimize, optimize.active, optimize.dismiss, addOpen, menuOpen, mentionOpen, editingNoteId]);
  const compositionEnd = () => {
    composing.current = false;
    if (imeFallbackTask.current !== null) {
      window.clearTimeout(imeFallbackTask.current);
      imeFallbackTask.current = null;
    }
    if (!pendingImeSend.current) return;
    if (imeSendTask.current !== null) window.clearTimeout(imeSendTask.current);
    // Some IMEs emit their final input after compositionend. Read the committed DOM value and
    // latest submit in the next task; compositionend, rather than elapsed time, permits sending.
    imeSendTask.current = window.setTimeout(() => {
      imeSendTask.current = null;
      if (composing.current || !pendingImeSend.current) return;
      flushPendingImeSend();
    }, 0);
  };
  const endSendPress = (button: HTMLButtonElement, pointerId: number) => {
    if (button.hasPointerCapture(pointerId)) button.releasePointerCapture(pointerId);
    sendPress.current = null;
    sendClickReset.current = window.setTimeout(() => {
      sendClickReset.current = null;
      suppressSendClick.current = false;
    }, SEND_CLICK_SUPPRESS_MS);
  };
  const sendPointerDown = (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (e.pointerType === 'mouse' || !canSend) return;
    // On phones, letting the button take focus can make the keyboard close and swallow the click.
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    suppressSendClick.current = true;
    sendPress.current = { pointerId: e.pointerId, x: e.clientX, y: e.clientY, moved: false };
  };
  const sendPointerMove = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const press = sendPress.current;
    if (!press || press.pointerId !== e.pointerId) return;
    if (Math.hypot(e.clientX - press.x, e.clientY - press.y) > SEND_TAP_SLOP) press.moved = true;
  };
  const sendPointerUp = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const press = sendPress.current;
    if (!press || press.pointerId !== e.pointerId) return;
    e.preventDefault();
    const target = document.elementFromPoint(e.clientX, e.clientY);
    const rect = e.currentTarget.getBoundingClientRect();
    const nearButton = e.clientX >= rect.left - SEND_TAP_SLOP && e.clientX <= rect.right + SEND_TAP_SLOP
      && e.clientY >= rect.top - SEND_TAP_SLOP && e.clientY <= rect.bottom + SEND_TAP_SLOP;
    endSendPress(e.currentTarget, e.pointerId);
    if (!press.moved && ((target && e.currentTarget.contains(target)) || nearButton)) void submit();
  };
  const sendPointerCancel = (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (sendPress.current?.pointerId === e.pointerId) {
      endSendPress(e.currentTarget, e.pointerId);
    }
  };

  const sendEvents = {
    onPointerDown: sendPointerDown, onPointerMove: sendPointerMove,
    onPointerUp: sendPointerUp, onPointerCancel: sendPointerCancel,
    onClick: () => { void submit(); },
  };

  const menuKeyDown = (e: KeyboardEvent<HTMLTextAreaElement | HTMLInputElement>): boolean => {
    if (menuOpen && !isImeComposing(e)) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const step = e.key === 'ArrowDown' ? 1 : -1;
        revealSelection.current = true;
        if (selectable.length) setActive((i) => (i + step + selectable.length) % selectable.length);
        return true;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        const row = selectable[active] ?? selectable[0];
        if (row) { if (e.key === 'Enter') enter(row); else choose(row); }
        return true;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        setAddOpen(false);
        setDismissed(true);
        ref.current?.focus();
        return true;
      }
    }
    return false;
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (mentionOpen && !isImeComposing(e)) {
      if (e.key === 'Escape') { e.preventDefault(); setMentionDismissed(true); return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); setMentionActive(i => (i + (e.key === 'ArrowDown' ? 1 : -1) + mentionRows.length) % mentionRows.length); return; }
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); chooseMention(mentionRows[mentionActive] ?? mentionRows[0]); return; }
    }
    if (menuKeyDown(e)) return;
    // Escape closes an active optimize preview/notice first (and its in-flight request), before
    // the host's own Escape collapse behavior. IME composition keeps its own Escape semantics.
    if (e.key === 'Escape' && !isImeComposing(e) && optimize.active) {
      e.preventDefault();
      optimize.dismiss();
      return;
    }
    if (e.key === 'Escape' && onEscape && !isImeComposing(e)) {
      e.preventDefault();
      onEscape();
      return;
    }
    if (e.key !== 'Enter') return;
    if (e.shiftKey || e.altKey || isImeComposing(e)) return;
    if (e.metaKey || e.ctrlKey) {
      e.preventDefault();
      void submit(runningQueueSteerActive ? split.alternate : 'send');
      return;
    }
    // Desktop: Enter sends (or queues/steers primary mode while running), Shift+Enter inserts a newline. Touch keyboards get the send button instead.
    const fine = typeof window !== 'undefined' && window.matchMedia?.('(pointer: fine)').matches;
    if (fine) {
      e.preventDefault();
      void submit();
    }
  };

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = [...e.clipboardData.files];
    if (files.length) {
      e.preventDefault();
      void addFiles(files);
      return;
    }
    if (referencePaste.paste(e)) return;
    // Old copied passages remain notes, but their text alone never creates permission.
    const quote = pastedQuote(e.clipboardData.getData('text/plain'));
    if (!quote) return;
    e.preventDefault();
    const source = quote.threadId && quote.turnId ? quoteSource?.(quote.threadId, quote.turnId, quote.host) : undefined;
    updateDraft({ notes: [...draftRef.current.notes, { id: noteId(), quote: quote.text, comment: '', ...(source ? { source } : {}) }] });
  };

  const hasFiles = (e: DragEvent) => [...e.dataTransfer.types].includes('Files');
  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    setDragOver(false);
    void addFiles([...e.dataTransfer.files]);
  };

  return (
    <div className={`composer${voiceControls ? ' voice-composer' : ''}${className ? ` ${className}` : ''}`}>
      <div className="composer-anchor">
        {menuOpen && (
          <div className={`command-menu${addOpen && catalog !== 'all' ? ' catalog-menu' : ''}`} ref={paletteRef}>
            {addOpen && <label className="pop-search command-search"><IconSearch size={16} /><input ref={searchRef} autoFocus={!isTouch} aria-label={catalog === 'all' ? t('composer.searchAll') : catalog === 'skills' ? t('skills.search') : t('composer.searchActions')} placeholder={catalog === 'all' ? t('composer.searchAllPlaceholder') : catalog === 'skills' ? t('composer.searchSkillsPlaceholder') : t('composer.searchActionsPlaceholder')} value={addQuery} onChange={e => setAddQuery(e.target.value)} onKeyDown={menuKeyDown} /></label>}
            <div className="command-menu-list" role="listbox" aria-label={t('commands.kind.command')} ref={listRef}>
            {rows.map((row) => {
              if (row.type === 'heading') {
                return (
                  <div key={`h-${row.label}`} className="command-heading" role="presentation">
                    {row.label}
                  </div>
                );
              }
              const index = selectable.indexOf(row);
              const selected = index >= 0 && row === (selectable[active] ?? selectable[0]);
              const isAction = row.type === 'action';
              const plan = isAction && row.action.id === 'composer:plan';
              const writing = isAction && row.action.id === 'composer:writing';
              const checked = plan ? planMode?.active : writing ? writingMode?.active : undefined;
              const Icon = isAction ? row.action.id === 'composer:attach' ? IconPaperclip : row.action.id === 'composer:collaboration' ? IconAgents : plan ? IconList : writing ? IconPen : row.action.id.startsWith('composer:goal:') ? IconTarget : (ACTION_ICONS[row.action.id] ?? IconSlash) : row.command.kind === 'skill' ? IconSparkle : IconSlash;
              return (
                <button
                  key={isAction ? `a-${row.action.id}` : `c-${row.command.name}`}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  aria-checked={checked}
                  disabled={isAction && row.action.disabled}
                  data-active={selected}
                  className={`command-item${selected ? ' active' : ''}`}
                  onPointerMove={e => { if (e.pointerType === 'mouse' && index >= 0) { revealSelection.current = false; setActive(index); } }}
                  // Keep focus in the input so the keyboard stays open on phones.
                  onMouseDown={e => e.preventDefault()}
                  onClick={() => choose(row)}
                >
                  <span className="command-icon">
                    <Icon size={16} />
                  </span>
                  <span className="command-content">{isAction ? (
                    <>
                      <span className="command-label">{row.action.label}</span>
                      <span className="command-desc">{row.action.hint}</span>
                    </>
                  ) : (
                    <>
                      <span className="command-name">
                        /{row.command.name}
                        {row.command.hint && <span className="command-hint"> {row.command.hint}</span>}
                      </span>
                      <span className="command-desc">{row.command.description}</span>
                    </>
                  )}</span>
                  {checked && <span className="command-check"><IconCheck size={16} /></span>}
                </button>
              );
            })}
            {!rows.length && <p className="pop-note">{t('composer.noMatch')}</p>}
            </div>
            {addOpen && catalog === 'skills' && actions.some(a => a.id === 'skills') && <button type="button" className="composer-menu-footer" onClick={() => { setAddOpen(false); setDismissed(true); onAction('skills'); }}>{t('composer.manageSkills')}<IconChevron size={14} /></button>}
          </div>
        )}

        {typeof banner === 'function' ? banner(takeDraft) : banner}
        {taker && <div className="takeover-note" role="status">
          <IconHand size={14} />
          <span>{t('composer.takeover', takeover!.from, taker.label)}</span>
          <button type="button" className="icon-btn" aria-label={t('composer.takeoverOff')} title={t('composer.takeoverOff')} onClick={() => setTakeoverOff(true)}><IconClose size={13} /></button>
        </div>}
        {goalState && goal?.live && <GoalCard goal={goalState} running={running} actions={goal.actions} controls={goal.controls} onAction={chooseGoal} />}
        <div
          ref={boxRef}
          className={`composer-box${dragOver ? ' drag-over' : ''}${collapsed ? ' collapsed' : ''}`}
          onPointerMove={(e) => {
            if (e.pointerType !== 'mouse') return;
            const r = e.currentTarget.getBoundingClientRect();
            e.currentTarget.style.setProperty('--lg-mx', `${e.clientX - r.left}px`);
            e.currentTarget.style.setProperty('--lg-my', `${e.clientY - r.top}px`);
          }}
          onPointerDownCapture={(e) => {
            if (sendClickReset.current !== null) window.clearTimeout(sendClickReset.current);
            sendClickReset.current = null;
            suppressSendClick.current = false;
            if (e.pointerType === 'mouse') return;
            if (boxPress.current !== null) window.clearTimeout(boxPress.current);
            boxPress.current = window.setTimeout(endBoxPress, 1500);
          }}
          onClickCapture={(e) => {
            if (boxPress.current !== null) window.setTimeout(endBoxPress, 0);
            // Queuing on pointerup unmounts the send button before the browser's compatibility
            // click arrives, sliding adjacent bar controls under the finger.
            if (e.detail !== 0 && suppressSendClick.current) {
              e.preventDefault();
              e.stopPropagation();
            }
          }}
          onFocus={() => {
            leaving.current?.();
            leaving.current = null;
            setFocused(true);
          }}
          onBlur={(e) => {
            // A tap on a button in the box moves the focus to it; the box stays whole so the
            // change of shape cannot pull the button out from under the finger.
            if (!ownsTarget(e.relatedTarget) && boxPress.current === null) leave();
          }}
          onDragOver={(e) => {
            if (!hasFiles(e)) return;
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragOver(false);
          }}
          onDrop={onDrop}
          onPaste={(e) => {
            if (e.defaultPrevented) return;
            const files = [...e.clipboardData.files];
            if (!files.length) return;
            e.preventDefault();
            void addFiles(files);
          }}
        >
          <span className="composer-sheen" aria-hidden="true" />
          {header && <div className="composer-context">{header}</div>}

          {modelQueueNotice && (
            <div className="queue model-queue" aria-label={t('composer.modelQueue')} aria-live="polite">
              <div className="queue-item model-queue-item">
                <span className="queue-badge">{t('composer.modelQueue')}</span>
                <span className="queue-text model-queue-text" title={modelQueueNotice.message ?? modelQueueNotice.text}>{modelQueueNotice.text}</span>
              </div>
            </div>
          )}

          {unconfirmed?.map((copy, index) => (
            <div className="queue" key={index}>
              <div className="queue-item">
                <span className="queue-badge">{t('loopx.bridge.reportControl.delivery.unconfirmed')}</span>
                <div className="queue-text">
                  <button type="button" className="queue-summary" onClick={() => setInspecting(copy)}>
                    <span className="queue-text">{referencePreview(recoveryText(copy) ?? '')}</span>
                    <IconChevron size={14} open={false} />
                  </button>
                </div>
                <button type="button" className="queue-now" onClick={() => {
                  updateDraft({ ...prependDraft(copy, draftRef.current), unconfirmed: unconfirmed.filter(item => item !== copy) });
                  ref.current?.focus();
                }}>{t('composer.edit')}</button>
              </div>
            </div>
          ))}
          {inspecting && unconfirmed?.includes(inspecting) && createPortal(
            <DialogSurface labelledBy="unconfirmed-send-title" onClose={() => setInspecting(undefined)}>
              <h2 className="dialog-title" id="unconfirmed-send-title">{t('loopx.bridge.reportControl.delivery.unconfirmed')}</h2>
              <p className="dialog-message" tabIndex={0} style={{ whiteSpace: 'pre-wrap', maxHeight: '50dvh', overflowY: 'auto' }}>
                {recoveryText(inspecting)}
              </p>
              <div className="dialog-actions">
                <button type="button" className="ghost" onClick={() => setInspecting(undefined)}>{t('common.cancel')}</button>
                <button type="button" className="danger" onClick={() => {
                  releaseAttachments(inspecting);
                  updateDraft({ unconfirmed: unconfirmed.filter(item => item !== inspecting) });
                  setInspecting(undefined);
                }}>{t('loopx.original.discardAttempt')}</button>
              </div>
            </DialogSurface>,
            document.body,
          )}
          {queued.length > 0 && (
            <div className={`queue${queued.length > 1 && (queueOpen || queueHasError) ? ' queue-expanded' : ''}`} aria-label={t('composer.queued')}>
              {compactQueue && (
                <button type="button" className="queue-summary" aria-expanded={queueOpen} onClick={() => setQueueOpen((open) => !open)}>
                  <span className="queue-summary-count">{t('composer.queueCount', queued.length)}</span>
                  {!queueOpen && orderedQueued[0] && (
                    <span className="queue-text queue-summary-preview" title={queuedPreview(orderedQueued[0])}>
                      {queuedPreview(orderedQueued[0])}
                    </span>
                  )}
                  <IconChevron size={14} open={queueOpen} />
                </button>
              )}
              {(!compactQueue || queueOpen) && orderedQueued.map((q, index) => {
                const error = q.recovered ? t('composer.queueRecovered') : q.error && t('composer.queueFailed', q.error);
                const isDragging = queueDrag.draggingId === q.id;
                const dropBefore = queueDrag.dropTarget?.beforeId === q.id;
                const dropAfter = queueDrag.dropTarget !== null && queueDrag.dropTarget.beforeId === null && index === orderedQueued.length - 1;
                return (
                <div
                  key={q.id}
                  data-queue-drag-id={q.id}
                  className={`queue-entry${isDragging ? ' dragging' : ''}${dropBefore ? ' drop-before' : ''}${dropAfter ? ' drop-after' : ''}`}
                >
                <div className="queue-item">
                  {onReorderQueued && orderedQueued.length > 1 && (
                    <button
                      type="button"
                      className="queue-grip"
                      data-queue-grip={q.id}
                      aria-label={t('composer.dragQueued')}
                      title={t('composer.dragQueued')}
                      onPointerDown={(e) => queueDrag.startDrag(e, q.id)}
                      onKeyDown={(e) => queueDrag.onKeyDown(e, q.id)}
                    >
                      <IconGrip size={14} />
                    </button>
                  )}
                  <span className={`queue-badge${q.error ? ' failed' : ''}`}>{t(q.recovered ? 'composer.queueReview' : q.error ? 'composer.notSent' : 'composer.queue')}</span>
                  <span className={`queue-text${q.channel?.parts ? ' parts' : ''}`} title={q.childTaskReport ? childTaskReportSummary(q.childTaskReport) : referencePreview(q.text)}>
                    {q.childTaskReport
                      ? <span className="muted">{childTaskReportSummary(q.childTaskReport)}</span>
                      : q.channel?.parts
                        ? channelRows(q.channel, q.text).map((row, index) => <span key={index} className={row.kind === 'note' ? 'muted' : undefined}>{index > 0 && ' · '}{row.text}</span>)
                        : referencePreview(q.text) || (q.targets?.length ? t('app.collab') : q.files ? t('uploads.file') : q.videos ? t('videos.video') : t('images.image'))}
                    {q.images > 0 && q.text && <span className="muted"> · {t('composer.images', q.images)}</span>}
                    {!!q.videos && <span className="muted"> · {t('composer.videos', q.videos!)}</span>}
                    {!!q.files && <span className="muted"> · {t('composer.files', q.files!)}</span>}
                  </span>
                  {!!q.targets?.length && <span className="queue-targets" title={t('composer.queueTargets', q.targets.join(', '))} aria-label={t('composer.queueTargets', q.targets.join(', '))}><span className="queue-target-names">@{q.targets.join(', ')}</span><span className="queue-target-count">{t('composer.queueTargetCount', q.targets.length)}</span></span>}
                  <button type="button" className="queue-now" title={t(q.error ? 'common.retry' : q.prioritize ? 'composer.prioritizeHint' : 'composer.sendNowHint')} onClick={() => onSendQueuedNow(q.id)}>
                    {t(q.error ? 'common.retry' : q.prioritize ? 'composer.prioritize' : 'composer.sendNow')}
                  </button>
                  <button type="button" className="queue-remove" aria-label={t('composer.editQueued')} title={t('composer.edit')} onClick={() => void editQueued(q.id)}>
                    <IconEdit size={13} />
                  </button>
                  <button type="button" className="queue-remove" aria-label={t('composer.cancelQueued')} onClick={() => onRemoveQueued(q.id)}>
                    <IconClose size={13} />
                  </button>
                </div>
                {error && <div className="queue-error" role="alert" title={error}><span className="queue-error-text">{error}</span></div>}
                </div>
                );
              })}
            </div>
          )}

          {(images.length > 0 || videos.length > 0 || preparing > 0) && (
            <div className="attachments" aria-label={t('composer.attachments')}>
              {images.map((img) => (
                <div key={img.id} className="attachment">
                  <button
                    type="button"
                    className="attachment-view"
                    aria-label={t('preview.label', img.name)}
                    title={t('files.preview')}
                    onClick={() => setPreview(img)}
                  >
                    <img src={img.previewUrl} alt={img.name} />
                  </button>
                  <button type="button" className="attachment-remove" aria-label={t('composer.remove', img.name)} onClick={() => removeImage(img.id)}>
                    <IconClose size={12} />
                  </button>
                </div>
              ))}
              {videos.map(video => <div key={video.id} className="attachment video-attachment">
                {isPlayable(video)
                  ? <button type="button" className="video-card" aria-label={t('composer.previewVideo', video.name)} onClick={() => setVideoPreview(video)}>
                    <IconPlay size={20} /><span><span className="video-name">{video.name}</span><span className="video-size">{t('videos.video')} · {sizeLabel(video.file.size)}</span></span>
                  </button>
                  : <div className="video-card file-card" title={video.name}>
                    <IconFile size={20} /><span><span className="video-name">{video.name}</span><span className="video-size">{sizeLabel(video.file.size)}</span></span>
                  </div>}
                <button type="button" className="attachment-remove" aria-label={t('composer.remove', video.name)} onClick={() => { URL.revokeObjectURL(video.previewUrl); setVideos(current => current.filter(v => v.id !== video.id)); }}><IconClose size={12} /></button>
              </div>)}
              {Array.from({ length: preparing }, (_, i) => (
                <div key={`p-${i}`} className="attachment pending" aria-label={t('composer.processing')} />
              ))}
            </div>
          )}

          <ReferenceChips references={references} onRemove={id => updateDraft({ references: (draftRef.current.references ?? []).filter(value => value.id !== id) })} />
          {notes.length > 0 && (
            <div className="notes" aria-label={t('composer.notes', notes.length)}>
              {notes.map((n, i) => {
                const imgLabel = n.image ? noteImageLabel(n.image, t('composer.quotedImage')) : '';
                const imgFile = n.image?.kind === 'file' ? n.image.path : n.image?.kind === 'url' ? n.image.url : n.file;
                const boundImages = (n.attachedImageIds ?? [])
                  .map((imgId) => {
                    const idx = images.findIndex((img) => img.id === imgId);
                    return idx >= 0 ? { image: images[idx]!, index: idx + 1 } : null;
                  })
                  .filter((entry): entry is { image: PreparedImage; index: number } => entry !== null);
                const editing = editingNoteId === n.id;
                return (
                <div key={n.id} className={`note-strip${n.image ? ' has-thumb' : ''}${editing ? ' editing' : ''}`}>
                  <span className="note-num">{i + 1}</span>
                  {n.image && (
                    <NoteImageThumb
                      image={n.image}
                      loadFile={noteImages?.loadFile}
                      loadImage={noteImages?.loadImage}
                      onOpen={(url, name) => setNotePreview({ noteId: n.id, url, name })}
                    />
                  )}
                  <span
                    className={`note-body${editing ? ' editing' : ''}`}
                    onMouseDown={(e) => {
                      if (!editing) e.preventDefault();
                    }}
                    onClick={() => {
                      if (!editing) startNoteEdit(n.id);
                    }}
                  >
                    {imgFile && <span className="note-file" title={imgFile}>{imgFile}</span>}
                    <span className="note-quote" title={n.quote || imgLabel}>
                      {n.quote || imgLabel}
                    </span>
                    {editing ? (
                      <input
                        ref={noteEditInputRef}
                        type="text"
                        className="note-edit-input"
                        value={editingComment}
                        placeholder={t('composer.noteCommentPlaceholder')}
                        aria-label={t('composer.editNoteComment')}
                        onChange={(e) => changeNoteEdit(e.target.value)}
                        onCompositionStart={() => { noteEditComposingRef.current = true; }}
                        onCompositionEnd={(e) => {
                          noteEditComposingRef.current = false;
                          changeNoteEdit(e.currentTarget.value);
                        }}
                        onBlur={() => blurNoteEdit(n.id)}
                        onKeyDown={(e) => {
                          const action = classifyNoteEditKey(e, noteEditComposingRef.current);
                          if (action === 'commit') {
                            e.preventDefault();
                            commitNoteEdit(n.id);
                            ref.current?.focus();
                          } else if (action === 'cancel') {
                            e.preventDefault();
                            e.stopPropagation();
                            cancelNoteEdit();
                          }
                        }}
                      />
                    ) : (
                      n.comment && <span className="note-comment">{n.comment}</span>
                    )}
                  </span>
                  {boundImages.length > 0 && (
                    <button
                      type="button"
                      className="note-attached-chip with-thumbs"
                      aria-label={t('composer.noteAttachedLabel', boundImages.length)}
                      title={t('files.preview')}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => setPreview(boundImages[0]!.image)}
                    >
                      <span className="note-attached-thumbs">
                        {boundImages.slice(0, 3).map((entry) => (
                          <img key={entry.image.id} src={entry.image.previewUrl} alt="" draggable={false} />
                        ))}
                      </span>
                      <span>{t('composer.noteAttached', boundImages.length)}</span>
                    </button>
                  )}
                  <span className="note-actions">
                    <button
                      type="button"
                      className="note-edit-btn"
                      aria-label={t('composer.editNoteComment')}
                      title={t('composer.editNoteComment')}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => {
                        if (editing) {
                          commitNoteEdit(n.id);
                          ref.current?.focus();
                        } else {
                          startNoteEdit(n.id);
                        }
                      }}
                    >
                      <IconEdit size={13} />
                    </button>
                    <button
                      type="button"
                      className="quote-remove"
                      aria-label={t('composer.removeNote', i + 1)}
                      title={t('composer.removeNoteTitle')}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => {
                        if (noteEditRef.current.id === n.id) resetNoteEdit();
                        if (notePreview?.noteId === n.id) setNotePreview(null);
                        const next = removeDraftNote(draftRef.current.notes, draftRef.current.images, n.id);
                        next.removedImages.forEach((img) => URL.revokeObjectURL(img.previewUrl));
                        updateDraft({ notes: next.notes, images: next.images });
                      }}
                    >
                      <IconClose size={13} />
                    </button>
                  </span>
                </div>
                );
              })}
            </div>
          )}

          {mentionOpen && <div ref={mentionListRef} className="coord-mention-menu" role="listbox" aria-label={t('collab.choose')}>
            {(['member', 'agent'] as const).map(kind => <div key={kind}>
              {mentionRows.some(m => m.kind === kind) && <div className="coord-caption">
                <span>{kind === 'member' ? t('composer.thisCollab') : t('composer.newMember')}</span>
                {kind === mentionRows[0]?.kind && <button type="button" className="icon-btn" aria-label={t('composer.noMention')} title={t('composer.noMentionHint')} onClick={() => { setMentionDismissed(true); ref.current?.focus(); }}><IconClose size={13} /></button>}
              </div>}
              {mentionRows.map((m, i) => m.kind === kind && (
                <button type="button" role="option" aria-selected={i === mentionActive} className={`pop-item compact${i === mentionActive ? ' selected' : ''}`} key={`${m.kind}:${m.id}`} onClick={() => chooseMention(m)}>
                  <span className="pop-item-icon">{mentionIcon?.(m) ? <AgentMark path={mentionIcon(m)!} size={16} /> : null}</span>
                  <span className="pop-item-text"><span className="pop-item-label">{m.label}</span><small className="pop-item-hint">{kind === 'member' ? t('collab.appendTask') : t('composer.createMember')}</small></span>
                </button>
              ))}
            </div>)}
          </div>}
          {goalOptimize && optimize.phase === 'ready' && optimize.result && (
            <GoalOptimizeStrip
              result={optimize.result}
              acceptDisabled={!canLaunchOptimized}
              onAccept={optimize.accept}
              onFill={optimize.fill}
              onDismiss={optimize.dismiss}
            />
          )}
          {goalOptimize && optimize.phase === 'error' && optimize.error && (
            <GoalOptimizeNotice
              error={optimize.error}
              retryable={optimize.errorRetryable}
              onRetry={optimize.retry}
              onClose={optimize.dismiss}
            />
          )}
          {goalOptimize && optimize.phase === 'idle' && optimize.canUndoFill && (
            <GoalOptimizeFillUndo onUndo={optimize.undoFill} onDismiss={optimize.dismissFillUndo} />
          )}
          <textarea
            ref={ref}
            rows={1}
            value={text}
            placeholder={dragOver ? t('composer.drop') : split.mode === 'steer' ? t('loopx.original.steerPrimaryPlaceholder')
              : collapsed && running ? t('composer.appendOne') : placeholder}
            onChange={(e) => { updateDraft({ text: e.target.value }, false); readSelection(e.target); }}
            onCompositionStart={() => { composing.current = true; }}
            onCompositionEnd={compositionEnd}
            onSelect={(e) => readSelection(e.currentTarget)}
            onKeyDown={onKeyDown}
            onPaste={onPaste}
            disabled={disabled || inputLocked}
            aria-label={t('composer.message')}
            aria-expanded={menuOpen || mentionOpen}
            aria-autocomplete="list"
          />

          {/* One line per agent brought in: what is written there is for that one alone. */}
          {mentions.length > 0 && (
            <div className="coord-rows">
              {mentions.map((m, i) => (
                <div className="coord-row" key={`${m.kind}:${m.id}:${i}`}>
                  <span className="coord-row-name" title={m.label}>@{m.name ?? m.label}</span>
                  {m.kind === 'agent' && (
                    <Popover label={t('composer.memberDir')} triggerClassName={`coord-row-where${m.cwd ? ' set' : ''}`} triggerTitle={m.cwd ?? t('composer.pickDir')} triggerLabel={t('composer.pickDir')}
                      trigger={<>
                        {m.machine ? <IconComputer size={14} /> : <IconFolder size={14} />}
                        {m.machine && <span className="coord-row-machine">{m.machine}</span>}
                        {(m.cwd || m.machine) && <span className="coord-row-dir">{m.cwd ? m.cwd.split('/').pop() : t('composer.pickDirShort')}</span>}
                      </>}>
                      {close => <>
                        {(m.directories ?? mentionDirectories).map(dir => <button className="pop-item compact" role="menuitemradio" aria-checked={m.cwd === dir} key={dir} onClick={() => { setMentions(prev => prev.map(v => v === m ? { ...v, cwd: dir } : v)); close(); }}>{dir}</button>)}
                        {m.host && onBrowseMentionDir && <button className="pop-item compact" onClick={() => { close(); onBrowseMentionDir(m, cwd => setMentions(prev => prev.map(v => v.kind === m.kind && v.id === m.id ? { ...v, cwd } : v))); }}>{t('composer.browseDir')}</button>}
                      </>}
                    </Popover>
                  )}
                  <span className="coord-row-tools">{m.kind === 'agent' && mentionExtra?.(m)}</span>
                  <button type="button" className="icon-btn coord-row-close" aria-label={t('composer.remove', m.label)} onClick={() => setMentions(prev => prev.filter(v => v !== m))}><IconClose size={13} /></button>
                  <textarea
                    ref={(el) => { taskRefs.current[i] = el; }}
                    rows={1}
                    value={m.task ?? ''}
                    placeholder={taker ? t('composer.takeoverTask') : t('composer.taskPlaceholder')}
                    aria-label={t('composer.taskFor', m.label)}
                    disabled={disabled || inputLocked}
                    onChange={(e) => { const task = e.target.value; setMentions(prev => prev.map(v => v === m ? { ...v, task } : v)); }}
                    onKeyDown={(e) => {
                      // Enter leaves the line for the message; a task is one line of intent, not an essay.
                      if (e.key === 'Enter' && !e.shiftKey && !isImeComposing(e)) { e.preventDefault(); ref.current?.focus(); }
                    }}
                  />
                </div>
              ))}
            </div>
          )}

          <div className="composer-bar">
            <input
              ref={fileRef}
              type="file"
              accept={uploadsBlocked ? 'image/*' : undefined}
              multiple
              hidden
              onChange={(e) => {
                void addFiles([...(e.target.files ?? [])]);
                e.target.value = ''; // so picking the same file again fires a change
              }}
            />
            {directAttach ? (
              <button
                ref={addRef}
                type="button"
                className="tool-btn icon-only composer-add"
                aria-label={t('actions.forkAddImage')}
                title={attachBlocked ? t('composer.attachBlocked', attachBlocked) : attachNote ?? t('actions.forkAddImage')}
                disabled={disabled || inputLocked || menuBusy || busy || Boolean(attachmentsBlocked) || (Boolean(uploadsBlocked) && Boolean(attachBlocked))}
                onClick={() => fileRef.current?.click()}
              >
                <IconPlus size={20} />
              </button>
            ) : <Popover
              triggerRef={addRef}
              label={t('composer.addAndMode')}
              triggerClassName={`tool-btn icon-only composer-add${collaborationActive ? ' on' : ''}`}
              triggerTestId="composer-plus-btn"
              triggerLabel={t('composer.addAndMode')}
              triggerTitle={t('composer.addAndModeHint')}
              panelClassName="composer-add-menu"
              trigger={<IconPlus size={19} />}
              disabled={disabled || menuBusy || busy}
            >
              {close => <ComposerMenu close={close} commands={commands} planMode={planMode} writingMode={writingMode} goal={goal} running={running}
                collaboration={collaboration ? { active: !!collaborationActive, open: () => setCollaborationSignal(value => value + 1) } : undefined}
                attachDisabled={Boolean(attachmentsBlocked)}
                attachTitle={attachBlocked ? t('composer.attachBlocked', attachBlocked) : attachNote ?? t('composer.attachHint')}
                onReference={referenceSource ? () => openReferences() : undefined}
                onAttach={() => fileRef.current?.click()} onGoal={chooseGoal} onBrowse={browse} />}
            </Popover>}
            {referenceSource && <Popover key={scope} anchorRef={surfaceClean ? addRef : undefined} label={t('references.add')} triggerLabel={t('references.add')} triggerClassName="tool-btn icon-only"
              trigger={<span aria-hidden="true">@</span>} openSignal={referenceSignal} panelClassName="context-picker-panel" disabled={disabled || busy}>
              {close => <ReferencePicker source={referenceSource} scope={scope} initialQuery={referenceQuery} agents={mentionOptions.filter(m => !mentions.some(v => v.id === m.id && v.kind === m.kind))}
                onPending={value => { if (scopeRef.current === scope) setPickerPending(value); }}
                onAgent={agent => { close(); chooseMention(agent); }} onPick={reference => { if (scopeRef.current !== scope) return; close(); chooseReference(reference); }} />}
            </Popover>}
            {!collapsed && (typeof left === 'function' ? left(text, !!(images.length || videos.length), busy) : left)}
            {/* Only active modes take space; their compact marks can turn them off. */}
            {planMode?.active && (
              <button
                type="button"
                className="plan-pill"
                aria-label={t('composer.planExit')}
                title={t('composer.planExit')}
                onClick={() => planMode.onChange(false)}
              >
                <IconList size={15} />
                <span>{t('composer.planPill')}</span>
                <IconClose size={13} />
              </button>
            )}
            <div className="spacer" />
            {!collapsed && right}
            {composerActions}
            {running && !slow && (
              <button className="send-btn stop" onClick={stop} aria-label={t('composer.stop')} title={t('composer.stopTurn')}>
                <IconStop size={16} />
              </button>
            )}
            {goalOptimize && (
              <GoalOptimizeButton controller={optimize} disabled={disabled || busy || menuBusy} />
            )}
            {runningQueueSteerActive && hasContent && !showSending ? (
              <SplitSendButton key={steeringTurn} {...split} disabled={!canSend} primaryEvents={sendEvents}
                disabledTitle={queueFull ? t('composer.queueMax', MAX_QUEUED) : undefined} />
            ) : (voiceControls ? hasContent || slow : !running || hasContent || slow) && (
              <button
                className={`send-btn${showSending ? ' sending' : ''}`}
                {...sendEvents}
                disabled={!canSend}
                aria-label={showSending ? t('composer.sending') : taker ? t('composer.takeoverSend', taker.label) : running && !immediate ? t('composer.queueSend') : sendLabel ? sendLabel(hasContent) : t('common.send')}
                title={showSending ? t('composer.sendingEllipsis') : taker ? t('composer.takeoverSend', taker.label) : queueFull ? t('composer.queueMax', MAX_QUEUED) : running ? immediate ? t('composer.goalNow') : t('composer.afterTurn') : sendLabel?.(hasContent)}
              >
                {showSending ? <span className="send-spinner" aria-hidden="true" /> : <IconSend size={16} />}
              </button>
            )}
          </div>
        </div>
      </div>
      {voiceControls}
      {collaboration?.(mention => chooseMention(mention, false), mentions, addRef, collaborationSignal)}
      {videoPreview && <VideoPreview url={videoPreview.previewUrl} name={videoPreview.name} onClose={() => setVideoPreview(null)} />}
      {preview && <Lightbox url={preview.previewUrl} name={preview.name} onClose={() => setPreview(null)} />}
      {notePreview && <Lightbox url={notePreview.url} name={notePreview.name} onClose={() => setNotePreview(null)} />}
    </div>
  );
}
