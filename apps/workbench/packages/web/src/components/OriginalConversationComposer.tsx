import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { hash } from 'fast-sha256';
import { flushSync } from 'react-dom';
import { t } from '../i18n';
import { randomUuid } from '../random-id';
import { coerceImageFile, prepareImage } from '../images';
import { withNotes } from '../timeline';
import { Lightbox } from './Lightbox';
import { Popover } from './Popover';
import { ManagedModelPicker } from './ManagedModelPicker';
import { ContextUsageMeter } from './ContextUsageMeter';
import { usageMeterData } from '../loopx/context-usage';
import { IconClose, IconEdit, IconImage, IconPlus, IconSend } from './icons';
import {
  EMPTY_NOTE_EDIT,
  addNoteWithImages,
  beginNoteEdit,
  cancelNoteEditSession,
  classifyNoteEditKey,
  commitNoteEditSession,
  removeDraftImage,
  removeDraftNote,
  resolveDraftNotesForSend,
  type DraftNote,
  type NoteEditSession,
} from './draft-notes';
import {
  canSendManagedInstruction,
  originalHistory,
  readOriginalHistory,
  OriginalSteerRefused,
  OriginalReceiptUnknown,
  steerOriginalTurn,
  sendManagedInstruction,
  type OriginalConversation,
} from '../loopx/original-conversations';
import {
  MAX_STEWARD_IMAGES,
  MAX_STEWARD_IMAGE_TOTAL_BYTES,
  matchesTurnSteerMarker,
  streamManagerEvents,
  type ChatImage,
  type ManagerActiveTurn,
  type ManagerMessage,
} from '../loopx/manager';
import { loopxApiPath } from '../loopx/host-url';
import { SplitSendButton, useTurnSendMode, type ComposerSubmitMode } from './SplitSendButton';

type Attempt = {
  message: string;
  id: string;
  turnId?: string;
  steerTarget?: string;
  queued?: boolean;
  imageKey?: string;
};
export type SteeringUpdate = {
  id: string;
  clientIngressId?: string;
  messageId?: string;
  message: string;
  images?: ChatImage[];
  turnId?: string;
  queuedTurnId?: string;
};

const HTML_DATA_IMAGE_RE = /<img\b[^>]*\bsrc=["'](data:(image\/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/=]+))["']/i;
const MAX_CLIPBOARD_BASE64_LEN = Math.ceil((5 * 1024 * 1024) / 3) * 4 + 4;

/** Extract image Files across standard `files`, macOS/Chromium `items`, and copied HTML data-URL images. */
export function clipboardImageFiles(
  data: Pick<DataTransfer, 'files'> & Partial<Pick<DataTransfer, 'items' | 'getData'>> | null | undefined,
): File[] {
  if (!data) return [];
  const fromFiles = Array.from(data.files ?? []).flatMap(file => {
    const image = coerceImageFile(file);
    return image ? [image] : [];
  });
  if (fromFiles.length > 0) return fromFiles;

  const fromItems = Array.from(data.items ?? []).flatMap(item => {
    if (item.kind !== 'file' || (item.type && !item.type.startsWith('image/'))) return [];
    const raw = item.getAsFile();
    const image = raw ? coerceImageFile(raw) : null;
    return image ? [image] : [];
  });
  if (fromItems.length > 0) return fromItems;

  const plain = data.getData?.('text/plain') ?? '';
  if (plain.trim()) return [];
  const html = data.getData?.('text/html') ?? '';
  const match = HTML_DATA_IMAGE_RE.exec(html);
  if (!match) return [];
  const mime = match[2]!.toLowerCase();
  const encoded = match[3]!;
  if (encoded.length > MAX_CLIPBOARD_BASE64_LEN) return [];
  try {
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    const ext = mime === 'image/jpeg' ? 'jpg' : mime.slice('image/'.length);
    return [new File([bytes], `pasted-image.${ext}`, { type: mime })];
  } catch {
    return [];
  }
}

export function ConversationImages({ images, remove }: {
  images?: ChatImage[]; remove?: (index: number) => void;
}) {
  const [preview, setPreview] = useState<number | null>(null);
  if (!images?.length) return null;
  return <div className={remove ? 'attachments' : 'sent-images'} aria-label={t('composer.attachments')}>
    {images.map(({ name, data_url }, index) => <div key={index} className={remove ? 'attachment' : undefined}>
      <button type="button" className={remove ? 'attachment-view' : 'sent-image'} aria-label={t('preview.label', name)}
        onClick={() => setPreview(index)}>
        <img src={data_url} alt={name} />
      </button>
      {remove && <button type="button" className="attachment-remove" aria-label={t('composer.remove', name)}
        onClick={() => remove(index)}><IconClose size={12} /></button>}
    </div>)}
    {preview !== null && <Lightbox images={images.map(img => ({ name: img.name, url: img.data_url }))}
      initialIndex={preview} onClose={() => setPreview(null)} />}
  </div>;
}

// Session storage keeps only a digest for retry, never a multi-megabyte image.
const IMAGE_KEY_RE = /^[a-f\d]{64}$/;

function hex(digest: Uint8Array): string {
  return Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
}

export async function imageKey(images: ChatImage[]): Promise<string | undefined> {
  if (!images.length) return undefined;
  const bytes = new TextEncoder().encode(JSON.stringify(images));
  // Plain HTTP on a LAN lacks SubtleCrypto. Keep the same SHA-256 key for saved retries.
  const digest = globalThis.crypto?.subtle
    ? new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
    : hash(bytes);
  return hex(digest);
}

type DraftChatImage = ChatImage & { id: string };

const MAX_ORIGINAL_IMAGES = MAX_STEWARD_IMAGES;
const MAX_ORIGINAL_IMAGE_BYTES = MAX_STEWARD_IMAGE_TOTAL_BYTES;
export const ORIGINAL_SEND_RECEIPT_TIMEOUT_MS = 15_000;

async function withReceiptTimeout<T>(
  parentSignal: AbortSignal,
  timeoutMs: number,
  run: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  if (parentSignal.aborted) {
    throw parentSignal.reason ?? new DOMException('The operation was aborted.', 'AbortError');
  }
  const request = new AbortController();
  let timedOut = false;
  const onParentAbort = () => request.abort(parentSignal.reason);
  parentSignal.addEventListener('abort', onParentAbort, { once: true });
  const timer = setTimeout(() => {
    timedOut = true;
    request.abort();
  }, Math.max(1, timeoutMs));
  (timer as unknown as { unref?: () => void }).unref?.();
  try {
    return await run(request.signal);
  } catch (cause) {
    if (timedOut && !parentSignal.aborted) {
      throw new OriginalReceiptUnknown(t('loopx.original.receiptTimeout'));
    }
    throw cause;
  } finally {
    clearTimeout(timer);
    parentSignal.removeEventListener('abort', onParentAbort);
  }
}

function stripChatImageIds(entries: readonly DraftChatImage[]): ChatImage[] {
  return entries.map(({ name, data_url }) => ({ name, data_url }));
}

function chatImageBytes(entries: readonly Pick<ChatImage, 'data_url'>[]): number {
  return entries.reduce((sum, img) => {
    const encoded = img.data_url.split(',')[1] ?? '';
    return sum + encoded.length * 3 / 4 - (encoded.endsWith('==') ? 2 : encoded.endsWith('=') ? 1 : 0);
  }, 0);
}

async function prepareChatImage(file: File): Promise<DraftChatImage> {
  const image = await prepareImage(file);
  URL.revokeObjectURL(image.previewUrl);
  return { id: image.id, name: image.name, data_url: `data:${image.mimeType};base64,${image.data}` };
}

export interface OriginalConversationComposerProps {
  target: OriginalConversation;
  operatorLinkId?: string;
  token?: string;
  activeTurn?: ManagerActiveTurn | null;
  /** Whether this receiver surface is the visible one. Inactive (hidden) receivers must not consume notes. */
  active?: boolean;
  permissionControl?: React.ReactNode;
  handoffPending?: boolean;
  onSendLocked?: (locked: boolean) => void;
  /** Occasional managed controls, rendered inside the + menu. */
  toolsMenu?: ReactNode | ((close: () => void) => ReactNode);
  /** Quick stop button supplied by the managed header logic. */
  stopSlot?: ReactNode;
  imagesEnabled?: boolean;
  steering?: { images: boolean };
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  /** Told which notes wait in the box, so the passage highlights stay in sync with the conversation. */
  onNotesChange?: (notes: DraftNote[]) => void;
  /** Inline Calli/Chat same-executor model/effort selector wiring; omitted by isolated composer tests. */
  modelHandoff?: {
    running: boolean;
    blocked: boolean;
    onPending: (active: boolean) => void;
    onRead: (row: OriginalConversation) => void;
    onConflict?: () => void;
  };
  onHistory: (history: ManagerMessage[]) => void;
  onTurnStarted?: (turn: ManagerActiveTurn, input: ManagerMessage) => void;
  onTurnQueued?: (turnId: string, input: ManagerMessage) => void;
  steerEvents?: readonly SteeringUpdate[];
  history?: readonly ManagerMessage[];
  onSteered?: (turnId: string, update: SteeringUpdate) => void;
  /** Bounded receipt wait before releasing a hung send into idempotent retry (default 15s). */
  receiptTimeoutMs?: number;
}

export function OriginalConversationComposer(props: OriginalConversationComposerProps) {
  const {
  target,
  operatorLinkId,
  token,
  activeTurn = null,
  active = true,
  permissionControl,
  toolsMenu,
  stopSlot,
  imagesEnabled = false,
  steering,
  note = null,
  onNoteConsumed,
  onNotesChange,
  modelHandoff,
  onHistory,
  onTurnStarted,
  onTurnQueued,
  onSteered,
  receiptTimeoutMs = ORIGINAL_SEND_RECEIPT_TIMEOUT_MS,
  } = props;

  // Keep an owner's pending attempt private when the same browser opens a temporary link.
  const storageKey = JSON.stringify(['loopx.managed.instruction', target.goalId, target.instance, target.agentId, target.sessionId,
    target.executorId, target.requiredMode,
    ...(operatorLinkId ? [operatorLinkId] : [])]);
  const [draft, setDraft] = useState('');
  const [submission, setSubmission] = useState<{ key: string; mode: ComposerSubmitMode; text: string } | null>(null);
  const busy = !!submission;
  const pending = submission?.key === storageKey && submission.mode !== 'send' ? submission : null;
  const [error, setError] = useState<string | null>(null);
  const attemptKey = useRef(storageKey);
  const submittedImages = useRef<ChatImage[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [focused, setFocused] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const [retry, setRetry] = useState<Attempt | null>(null);
  const savedAttempt = useRef(retry);
  savedAttempt.current = retry;
  const sendLocked = busy || !!retry;
  useLayoutEffect(() => {
    if (!sendLocked) return;
    props.onSendLocked?.(true);
    return () => props.onSendLocked?.(false);
  }, [props.onSendLocked, sendLocked]);
  const [images, setImages] = useState<DraftChatImage[]>([]);
  const imagesRef = useRef<DraftChatImage[]>([]);
  imagesRef.current = images;
  const [notePreviewIndex, setNotePreviewIndex] = useState<number | null>(null);
  const [pasteBlocked, setPasteBlocked] = useState(false);
  useEffect(() => setPasteBlocked(false), [imagesEnabled]);
  const [preparingCount, setPreparingCount] = useState(0);
  const preparingCountRef = useRef(0);
  const preparing = preparingCount > 0;
  const picker = useRef<HTMLInputElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const [storageFailed, setStorageFailed] = useState(false);
  const [notes, setNotes] = useState<DraftNote[]>([]);
  const notesRef = useRef<DraftNote[]>([]);
  notesRef.current = notes;
  const [editingNoteId, setEditingNoteId] = useState<string | null>(null);
  const [editingComment, setEditingComment] = useState('');
  const noteEditRef = useRef<NoteEditSession>(EMPTY_NOTE_EDIT);
  const noteEditComposingRef = useRef(false);
  const noteEditInputRef = useRef<HTMLInputElement | null>(null);
  const consumedNoteRef = useRef<number | null>(null);
  const onNotesChangeRef = useRef(onNotesChange);
  onNotesChangeRef.current = onNotesChange;

  const updateImages = useCallback((next: DraftChatImage[]) => {
    imagesRef.current = next;
    setImages(next);
  }, []);

  const updateNotes = useCallback((next: DraftNote[]) => {
    notesRef.current = next;
    setNotes(next);
    onNotesChangeRef.current?.(next);
  }, []);

  const syncNoteEditDomValue = (targetId?: string) => {
    const input = noteEditInputRef.current;
    const current = noteEditRef.current;
    if (input && current.id && (targetId === undefined || current.id === targetId)) {
      noteEditRef.current = { ...current, comment: input.value };
    }
  };
  const resetNoteEdit = useCallback(() => {
    noteEditRef.current = EMPTY_NOTE_EDIT;
    noteEditComposingRef.current = false;
    setEditingNoteId(null);
    setEditingComment('');
  }, []);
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
    if (retry) return;
    syncNoteEditDomValue();
    const next = beginNoteEdit(notesRef.current, noteEditRef.current, targetId);
    noteEditRef.current = next.session;
    noteEditComposingRef.current = false;
    flushSync(() => {
      if (next.changed) updateNotes(next.notes);
      setEditingNoteId(next.session.id);
      setEditingComment(next.session.comment);
    });
    focusNoteEditEnd();
  };
  const changeNoteEdit = (value: string) => {
    if (noteEditRef.current.id) noteEditRef.current = { ...noteEditRef.current, comment: value };
    setEditingComment(value);
  };
  const commitNoteEdit = (targetId?: string) => {
    syncNoteEditDomValue(targetId);
    const next = commitNoteEditSession(notesRef.current, noteEditRef.current, targetId);
    if (next.session === noteEditRef.current) return;
    noteEditRef.current = next.session;
    noteEditComposingRef.current = false;
    setEditingNoteId(null);
    setEditingComment('');
    if (next.changed) updateNotes(next.notes);
  };
  const cancelNoteEdit = () => {
    noteEditRef.current = cancelNoteEditSession(noteEditRef.current);
    noteEditComposingRef.current = false;
    setEditingNoteId(null);
    setEditingComment('');
    textarea.current?.focus?.();
  };
  const blurNoteEdit = (targetId: string) => {
    if (noteEditRef.current.canceled) {
      noteEditRef.current = EMPTY_NOTE_EDIT;
      noteEditComposingRef.current = false;
      return;
    }
    commitNoteEdit(targetId);
  };

  const removeNote = useCallback((id: string) => {
    if (noteEditRef.current.id === id) resetNoteEdit();
    const next = removeDraftNote(notesRef.current, imagesRef.current, id);
    updateNotes(next.notes);
    if (next.removedImages.length) {
      updateImages(next.images);
      setNotePreviewIndex(null);
    }
  }, [resetNoteEdit, updateImages, updateNotes]);

  // Switching the target session starts from an empty annotation tray and drops its highlights.
  const sessionIdRef = useRef(target.sessionId);
  useEffect(() => {
    if (sessionIdRef.current === target.sessionId) return;
    sessionIdRef.current = target.sessionId;
    consumedNoteRef.current = null;
    resetNoteEdit();
    setNotePreviewIndex(null);
    updateNotes([]);
  }, [target.sessionId, resetNoteEdit, updateNotes]);

  // On unmount the parent must clear the green marks that belonged to this box.
  useEffect(() => () => onNotesChangeRef.current?.([]), []);

  // Consume a SelectionMenu note once per nonce, mirroring Composer/StewardConversation.
  // While a retry attempt is locked, never inject a newly arriving note: it would drift the
  // payload away from the frozen attempt.message under the same operation_id.
  useEffect(() => {
    if (retry) return;
    if (!active || !note || consumedNoteRef.current === note.nonce) return;
    consumedNoteRef.current = note.nonce;
    const rawPending = note.pendingImages ?? [];
    let convertedPending: DraftChatImage[] = [];
    if (rawPending.length > 0) {
      rawPending.forEach((img) => {
        if (img.previewUrl) URL.revokeObjectURL(img.previewUrl);
      });
      if (imagesEnabled) {
        convertedPending = rawPending.map((img) => ({
          id: img.id,
          name: img.name,
          data_url: `data:${img.mimeType};base64,${img.data}`,
        }));
      } else {
        setError(t('loopx.original.imagesUnavailable'));
      }
    }
    const incoming: DraftNote = {
      id: note.id,
      quote: note.quote,
      comment: note.comment,
      ...(note.file ? { file: note.file } : {}),
      ...(note.image ? { image: note.image } : {}),
      ...(note.source ? { source: note.source } : {}),
      ...(note.reference ? { reference: note.reference } : {}),
      ...(note.attachedImageIds?.length ? { attachedImageIds: note.attachedImageIds } : {}),
    };
    const existingSameId = notesRef.current.some(item => item.id === incoming.id);
    let baseNotes = notesRef.current;
    let baseImages = imagesRef.current;
    if (existingSameId) {
      const cleaned = removeDraftNote(notesRef.current, imagesRef.current, incoming.id);
      baseNotes = cleaned.notes;
      baseImages = cleaned.images;
    }
    const merged = addNoteWithImages(
      baseNotes,
      baseImages,
      incoming,
      MAX_ORIGINAL_IMAGES,
      preparingCountRef.current,
      convertedPending,
    );
    if (merged.addedNote) {
      if (merged.images.length !== baseImages.length && chatImageBytes(merged.images) > MAX_ORIGINAL_IMAGE_BYTES) {
        setError(t('loopx.original.imageBudget'));
        const withoutNew = addNoteWithImages(baseNotes, baseImages, incoming, MAX_ORIGINAL_IMAGES, preparingCountRef.current, []);
        updateNotes(withoutNew.notes);
        if (existingSameId && baseImages.length !== imagesRef.current.length) {
          updateImages(baseImages);
          setNotePreviewIndex(null);
        }
      } else {
        if (merged.droppedCount > 0) setError(t('composer.maxImagesDropped', MAX_ORIGINAL_IMAGES));
        updateNotes(merged.notes);
        if (merged.images.length !== imagesRef.current.length
          || (existingSameId && baseImages.length !== imagesRef.current.length)) {
          updateImages(merged.images);
          setNotePreviewIndex(null);
        }
      }
    }
    onNoteConsumed?.(note.id);
    textarea.current?.focus?.();
  }, [active, note, imagesEnabled, onNoteConsumed, updateImages, updateNotes, retry]);

  useEffect(() => {
    // A fresh storage key starts clean: a previous corrupt record must not keep the
    // composer locked after the target session/storage key changes.
    attemptKey.current = storageKey;
    submittedImages.current = [];
    setStorageFailed(false);
    try {
      setRetry(null);
      const raw = sessionStorage.getItem(storageKey);
      if (raw) {
        const saved: Attempt = JSON.parse(raw);
        if (!saved || typeof saved.message !== 'string' || !saved.id || typeof saved.id !== 'string'
          || (saved.steerTarget !== undefined && (typeof saved.steerTarget !== 'string' || !saved.steerTarget || saved.turnId || saved.queued))
          || (saved.queued !== undefined && typeof saved.queued !== 'boolean')
          || (saved.imageKey !== undefined && !IMAGE_KEY_RE.test(saved.imageKey))
          || (saved.turnId !== undefined && typeof saved.turnId !== 'string')) throw new Error('Invalid saved turn');
        setRetry(saved);
        setDraft(saved.message);
      }
    } catch { setStorageFailed(true); }
    return () => {
      // External permission changes can retain this editor across storage keys.
      controller.current?.abort();
      controller.current = null;
      setSubmission(null);
      setError(null);
      // Never turn a saved attempt into a new operation on another binding.
      if (savedAttempt.current) clearComposer();
    };
  }, [storageKey]);

  const accepted = Boolean(retry?.turnId);
  const hasActiveTurn = Boolean(activeTurn);

  // Keep the message itself on a full-width first row. Grow only after the browser has laid out
  // the current value, capped below the toolbar so long drafts never push the actions away.
  useLayoutEffect(() => {
    const area = textarea.current;
    if (!area || area.scrollHeight === 0) return;
    const resize = () => {
      area.style.height = 'auto';
      area.style.height = `${Math.min(area.scrollHeight, 140)}px`;
      area.style.overflowY = area.scrollHeight > 140 ? 'auto' : 'hidden';
    };
    resize();
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, [draft, busy, accepted]);
  const hasDraftContent = Boolean(draft.trim() || images.length > 0 || notes.length > 0);
  const steerImageBlocked = images.length > 0 && !steering?.images && !accepted;
  // Eligibility for the per-turn selection must stay stable across the retry lock: gating the
  // hook key on `retry` would flip it to undefined mid-attempt and reset the user's mode, so the
  // following opposite chord would submit the wrong delivery.
  const steeringEligible = hasActiveTurn && Boolean(steering) && !steerImageBlocked;
  const canSteerActive = !retry && steeringEligible;
  // Canonical per-turn selection: the mode never leaks across turns/sessions.
  const split = useTurnSendMode(steeringEligible && activeTurn ? activeTurn.turnId : undefined);
  const primaryMode: ComposerSubmitMode = retry
    ? (retry.steerTarget ? 'steer' : retry.queued ? 'queue' : 'send')
    : hasActiveTurn ? split.mode : 'send';
  const canEditImages = (!retry || !!retry.imageKey) && !busy && !accepted && !storageFailed && !preparing;
  const canPick = imagesEnabled && canEditImages;
  const missingImages = Boolean(retry?.imageKey && !images.length && !accepted);
  // A fresh or queued image turn works without a live image-steering channel.
  // Block only mid-turn steering when the runtime lacks live image steering.
  const unsupportedPrimarySteer = primaryMode === 'steer' && steerImageBlocked;
  const waitForImages = imagesEnabled && unsupportedPrimarySteer && !retry;
  const needsPermission = target.requiredMode === 'read_only';
  // A saved retry carries its own exact message; even if the editable draft is empty (locked
  // readOnly box / cleared state), the retry must remain submittable and resend that message.
  const retryHasMessage = Boolean(retry?.message);
  const baseDisabled = props.handoffPending || needsPermission || busy || storageFailed || preparing || missingImages
    || (!accepted && !draft.trim() && !images.length && notes.length === 0 && !retryHasMessage)
    || (images.length > 0 && !imagesEnabled);
  const canSubmitMode = (mode: ComposerSubmitMode): boolean => {
    if (baseDisabled) return false;
    if (mode === 'steer') {
      return !steerImageBlocked && Boolean(retry?.steerTarget ?? activeTurn?.turnId);
    }
    return true;
  };
  // An unconfirmed steer must retry its original receipt, never become a new queued message.
  const disabled = !canSubmitMode(primaryMode);
  const composerModeAttr: ComposerSubmitMode = primaryMode === 'steer'
    ? (unsupportedPrimarySteer ? 'send' : 'steer')
    : primaryMode;

  async function pick(files: File[]) {
    if (!canPick || !files.length) return;
    setPasteBlocked(false);
    const room = MAX_ORIGINAL_IMAGES - imagesRef.current.length - preparingCountRef.current;
    if (room <= 0) return setError(t('composer.maxImages', MAX_ORIGINAL_IMAGES));
    const batch = files.slice(0, room);
    const preDropped = batch.length < files.length;
    setError(preDropped ? t('composer.maxImagesDropped', MAX_ORIGINAL_IMAGES) : null);
    preparingCountRef.current += batch.length;
    setPreparingCount(preparingCountRef.current);
    try {
      const decoded = await Promise.all(batch.map(prepareChatImage));
      const freshRoom = Math.max(0, MAX_ORIGINAL_IMAGES - imagesRef.current.length);
      if (freshRoom <= 0) {
        setError(t('composer.maxImages', MAX_ORIGINAL_IMAGES));
        return;
      }
      const accepted = decoded.slice(0, freshRoom);
      const postDropped = accepted.length < decoded.length;
      const combined = [...imagesRef.current, ...accepted];
      if (chatImageBytes(combined) > MAX_ORIGINAL_IMAGE_BYTES) {
        setError(t('loopx.original.imageBudget'));
        return;
      }
      if (preDropped || postDropped) setError(t('composer.maxImagesDropped', MAX_ORIGINAL_IMAGES));
      updateImages(combined);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('composer.imageFailed'));
    } finally {
      preparingCountRef.current = Math.max(0, preparingCountRef.current - batch.length);
      setPreparingCount(preparingCountRef.current);
    }
  }

  function forgetAttempt() {
    try { sessionStorage.removeItem(storageKey); } catch { setStorageFailed(true); }
    submittedImages.current = [];
    setRetry(null);
    clearComposer();
  }

  function cancelWait() {
    const current = controller.current;
    if (!current) return;
    controller.current = null;
    current.abort();
    setSubmission(null);
    setError(t('loopx.original.receiptTimeout'));
  }

  function clearComposer() {
    updateImages([]);
    setNotePreviewIndex(null);
    setPasteBlocked(false);
    setDraft('');
    resetNoteEdit();
    updateNotes([]);
    setError(null);
  }

  // A Core event can beat the POST response or arrive after the transport failed.
  // Only a direct receipt for this binding, turn and ingress can retire the attempt.
  useLayoutEffect(() => {
    const turnId = retry?.steerTarget;
    if (!turnId || !retry || attemptKey.current !== storageKey) return;
    const event = props.steerEvents?.find(row => row.turnId === turnId && !row.queuedTurnId && row.id === retry.id);
    // Core's steeringMessageId is also present on history-only restores without SSE.
    const marker = { id: retry.id, clientIngressId: retry.id,
      messageId: 'steer-' + hex(hash(new TextEncoder().encode(retry.id))) };
    const stored = props.history?.some(row => !row.queueInputCancelled
      && matchesTurnSteerMarker(row, turnId, marker));
    if (!event && !stored) return;
    controller.current?.abort();
    controller.current = null;
    setSubmission(null);
    if (event && !stored) {
      // Real event markers may omit the submitted text and attachments.
      onSteered?.(turnId, { ...event, clientIngressId: retry.id, message: retry.message,
        images: submittedImages.current });
    }
    forgetAttempt();
  }, [retry, storageKey, props.steerEvents, props.history]);

  async function submit(requestedMode?: ComposerSubmitMode) {
    const mode: ComposerSubmitMode = retry ? primaryMode : (requestedMode ?? primaryMode);
    if (!retry) commitNoteEdit();
    const rawDraft = draft.trim();
    const pendingNotes = notesRef.current;
    const currentImages = imagesRef.current;
    const plainImages = stripChatImageIds(currentImages);
    const resolvedNotes = resolveDraftNotesForSend(pendingNotes, currentImages);
    const message = resolvedNotes.length > 0 ? withNotes(resolvedNotes, rawDraft) : rawDraft;
    if (!canSubmitMode(mode) || controller.current
      || (mode === 'steer' && !retry?.steerTarget && !split.canSteer)) return;
    setPasteBlocked(false);
    const action = new AbortController();
    controller.current = action;
    setError(null);
    // Capture the actual shortcut or menu action before any asynchronous work.
    setSubmission({ key: storageKey, mode: retry?.turnId ? 'send' : mode,
      text: (retry?.message ?? message) || t('images.image') });
    try {
      const key = await imageKey(plainImages);
      if (action.signal.aborted) return;
      if (retry?.imageKey && !retry.turnId && retry.imageKey !== key) throw new Error(t('loopx.original.reselectImages'));
      const streamPath = (turnId: string) =>
        loopxApiPath('/api/loopx/api/chat/sessions/' + encodeURIComponent(target.sessionId) + '/turns/' + encodeURIComponent(turnId) + '/events');

      let fallbackQueuedAttempt: Attempt | null = null;
      if (mode === 'steer') {
        const steerTarget = retry?.steerTarget ?? activeTurn?.turnId;
        if (!steerTarget) return;
        const attempt: Attempt = retry ?? {
          message, id: randomUuid(), steerTarget, imageKey: key,
        };
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        // A retry must resend the frozen attempt.message under the same id/operation_id, never a
        // recomputed draft/note payload that could drift.
        const steerMessage = attempt.message;
        submittedImages.current = plainImages;
        try {
          const receipt = await withReceiptTimeout(
            action.signal,
            receiptTimeoutMs,
            sig => steerOriginalTurn(target, token, steerTarget, steerMessage, attempt.id, sig, plainImages),
          ).catch(cause => {
            if (cause instanceof OriginalReceiptUnknown || cause instanceof TypeError) {
              throw new Error(t('loopx.original.receiptTimeout'));
            }
            throw cause;
          });
          if (action.signal.aborted) return;
          forgetAttempt();
          onSteered?.(steerTarget, { id: attempt.id, clientIngressId: receipt.clientIngressId,
            ...(receipt.messageId ? { messageId: receipt.messageId } : {}),
            message: steerMessage, images: plainImages, turnId: steerTarget });
          return;
        } catch (steerCause) {
          if (
            steerCause instanceof OriginalSteerRefused
            && steerCause.errorCode === 'live_steering_turn_not_started'
            && canSendManagedInstruction(target)
            && (plainImages.length === 0 || imagesEnabled)
          ) {
            // Core confirmed zero bytes were delivered because the active turn is still preparing.
            // Store the message durably in Core's FIFO queue so background execution picks it up.
            fallbackQueuedAttempt = {
              message: steerMessage,
              id: attempt.id,
              imageKey: key,
              queued: true,
            };
            setSubmission({ key: storageKey, mode: 'queue', text: steerMessage || t('images.image') });
          } else {
            throw steerCause;
          }
        }
      }

      let attempt: Attempt = fallbackQueuedAttempt ?? retry ?? {
        message, id: randomUuid(), imageKey: key, queued: mode === 'queue',
      };
      if (!attempt.turnId) {
        if (plainImages.length && !retry && !attempt.queued) {
          const fresh = await withReceiptTimeout(
            action.signal,
            receiptTimeoutMs,
            sig => readOriginalHistory(target, token, sig),
          ).catch(cause => {
            if (cause instanceof OriginalReceiptUnknown || cause instanceof TypeError) {
              throw new Error(t('loopx.original.receiptTimeout'));
            }
            throw cause;
          });
          if (action.signal.aborted) return;
          if (!fresh?.imagesEnabled || fresh.activeTurn) {
            setError(t(fresh?.imagesEnabled ? 'loopx.original.waitForImages' : 'loopx.original.imagesUnavailable'));
            return;
          }
        }
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        // Retry resends the exact frozen attempt.message (same operation_id); only a brand-new
        // attempt uses the freshly composed draft/notes `message`.
        const text = attempt.message || t('images.image');
        const ack = await withReceiptTimeout(
          action.signal,
          receiptTimeoutMs,
          sig => sendManagedInstruction(target, token, text, attempt.id, sig, plainImages),
        ).catch(cause => {
          if (cause instanceof OriginalReceiptUnknown || cause instanceof TypeError) throw new Error(t('loopx.original.receiptTimeout'));
          throw cause;
        });
        if (action.signal.aborted) return;
        const createdAt = new Date().toISOString();
        const input: ManagerMessage = {
          id: attempt.id, turnId: ack.turnId, role: 'user', text, ...(plainImages.length ? { images: plainImages } : {}), createdAt,
        };
        if (activeTurn && ack.status === 'queued') {
          forgetAttempt();
          onTurnQueued?.(ack.turnId, input);
          return;
        }
        attempt = { ...attempt, turnId: ack.turnId };
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        if (onTurnStarted) {
          onTurnStarted({ turnId: ack.turnId, status: 'running', eventsPath: ack.eventsPath, startedAt: createdAt }, input);
          forgetAttempt();
          return;
        }
      }
      let terminal = false;
      let failed = false;
      await streamManagerEvents(token, streamPath(attempt.turnId!), {
        signal: action.signal,
        onEvent: event => {
          if (['turn.completed', 'turn.failed', 'turn.interrupted'].includes(event.kind)) {
            terminal = true;
            failed = event.kind !== 'turn.completed';
          }
        },
      });
      if (!terminal) throw new Error('Stream ended before terminal receipt');
      const latest = await originalHistory(target, token, action.signal);
      if (action.signal.aborted) return;
      onHistory(latest);
      forgetAttempt();
      // A terminal turn failure keeps the words, images and annotations for a retry.
      if (failed) { setDraft(rawDraft); updateImages(currentImages); updateNotes(pendingNotes); }
      setError(failed ? t('loopx.original.sendError') : null);
    } catch (cause) {
      if (!action.signal.aborted) {
        if (cause instanceof OriginalSteerRefused) {
          sessionStorage.removeItem(storageKey);
          setRetry(null);
        }
        setError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.sendError'));
      }
    } finally {
      if (controller.current === action) {
        controller.current = null;
        setSubmission(null);
      }
    }
  }

  const placeholderText = primaryMode === 'steer' ? t(retry ? 'loopx.original.steerPlaceholder' : 'loopx.original.steerPrimaryPlaceholder')
    : primaryMode === 'queue' ? t(split.canSteer && !retry ? 'loopx.original.queuePlaceholder' : 'sideChat.queuePlaceholder')
      : t('loopx.original.message');

  // The ring only mounts when the mapper yields a ring or a sample; mirror that
  // visibility for the narrow-screen wrap class. The active-turn SplitSendButton
  // or a retry/discard row adds enough width that the pill needs the same two-row
  // layout as has-permission. Under the split-send refactor the old secondary
  // controls existed exactly when an active turn was present without a retry.
  const ringData = usageMeterData(target.contextUsage);
  const hasUsageRing = Boolean(ringData.usage || ringData.sample);
  const showModelDial = Boolean(modelHandoff && token && target.executorId);
  const hasCrowdedActions = Boolean(activeTurn || retry || showModelDial);

  const primaryLabel = busy
    ? t('composer.sendingEllipsis')
    : accepted
      ? t('loopx.goal.refresh')
      : retry
        ? t('common.retry')
        : primaryMode === 'queue'
          ? t('loopx.original.queueNext')
          : primaryMode === 'steer' && !unsupportedPrimarySteer
            ? t('loopx.original.steer')
            : t('common.send');

  const primaryTitle = !retry && hasActiveTurn
    ? canSteerActive
      ? t(split.mode === 'steer' ? 'composer.split.steerTitle' : 'composer.split.queueTitle')
      : t('composer.split.strictTitle')
    : undefined;
  const splitLabel = primaryMode === 'steer' ? t('composer.split.steer') : t('composer.split.queue');

  // Empty and unfocused, the whole composer is one quiet pill. Focus, a draft, an attachment,
  // selection notes, recovery, or an open + menu expands it into the full composer card.
  const collapsed = !!pending || (!focused && !draft && images.length === 0 && notes.length === 0 && !retry && !busy);
  const collapsedPlaceholder = hasActiveTurn
    ? t('loopx.original.queueCollapsedPlaceholder')
    : t('loopx.original.speakPlaceholder');
  // Selection notes are real unsent content: the split send button must own the action slot,
  // never the running-turn Stop button, and the pill must not collapse on blur.
  const showStop = Boolean(activeTurn && !draft && images.length === 0 && notes.length === 0 && !retry && stopSlot);
  const showSplit = Boolean(!pending && !retry && activeTurn && hasDraftContent);
  const preview = pending && <div className="queue original-queue-tray" role="status"
    data-queue-pending={pending.mode === 'queue' ? 'true' : undefined}
    data-steer-pending={pending.mode === 'steer' ? 'true' : undefined}>
    <div className="queue-item">
      <span className="queue-badge">{t(pending.mode === 'steer' ? 'loopx.original.steerPending' : 'loopx.original.queuePending')}</span>
      <span className="queue-text" title={pending.text}>{pending.text}</span>
      {images.length > 0 && <span className="queue-attachments">
        {t('loopx.original.queueAttachmentCount', images.length)}
      </span>}
    </div>
  </div>;
  const form = <form className="original-composer" data-original-composer-mode={composerModeAttr}
    onSubmit={e => { e.preventDefault(); return submit(); }}>
    <ConversationImages images={pending ? [] : images} remove={index => {
      if (!canEditImages) return;
      const targetImage = imagesRef.current[index];
      if (!targetImage) return;
      const next = removeDraftImage(notesRef.current, imagesRef.current, targetImage.id);
      updateImages(next.images);
      updateNotes(next.notes);
      setNotePreviewIndex(null);
      setError(null);
    }} />
    {notePreviewIndex !== null && images[notePreviewIndex] && (
      <Lightbox
        images={images.map(img => ({ name: img.name, url: img.data_url }))}
        initialIndex={notePreviewIndex}
        onClose={() => setNotePreviewIndex(null)}
      />
    )}
    {(!imagesEnabled || (retry?.steerTarget && steerImageBlocked)) && images.length > 0 &&
      <p role="status" className="original-steer-notice">{t('loopx.original.imagesUnavailable')}</p>}
    {imagesEnabled && <>
      <input ref={picker} hidden type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple
        onChange={event => { void pick(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
    </>}
    {!pending && notes.length > 0 ? (
      <div className="notes" aria-label={t('composer.notes', notes.length)}>
        {notes.map((n, i) => {
          const boundImages = (n.attachedImageIds ?? [])
            .map((imgId) => {
              const idx = images.findIndex((img) => img.id === imgId);
              return idx >= 0 ? { image: images[idx]!, index: idx } : null;
            })
            .filter((entry): entry is { image: DraftChatImage; index: number } => entry !== null);
          const editing = editingNoteId === n.id;
          return (
            <div key={n.id} className={`note-strip${editing ? ' editing' : ''}`}>
              <span className="note-num">{i + 1}</span>
              <span
                className={`note-body${editing ? ' editing' : ''}`}
                onMouseDown={(e) => {
                  if (!editing && !retry) e.preventDefault();
                }}
                onClick={() => {
                  if (!editing && !retry) startNoteEdit(n.id);
                }}
              >
                {n.file ? <span className="note-file" title={n.file}>{n.file}</span> : null}
                <span className="note-quote" title={n.quote}>{n.quote}</span>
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
                        textarea.current?.focus?.();
                      } else if (action === 'cancel') {
                        e.preventDefault();
                        e.stopPropagation();
                        cancelNoteEdit();
                      }
                    }}
                  />
                ) : (
                  n.comment ? <span className="note-comment">{n.comment}</span> : null
                )}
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
                    {boundImages.slice(0, 3).map((entry) => (
                      <img key={entry.image.id} src={entry.image.data_url} alt={entry.image.name} draggable={false} />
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
                  disabled={Boolean(retry)}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => {
                    if (retry) return;
                    if (editing) {
                      commitNoteEdit(n.id);
                      textarea.current?.focus?.();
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
                  disabled={Boolean(retry)}
                  aria-disabled={Boolean(retry)}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => { if (!retry) removeNote(n.id); }}
                >
                  <IconClose size={13} />
                </button>
              </span>
            </div>
          );
        })}
      </div>
    ) : null}
    <div
      className={`original-composer-pill${permissionControl ? ' has-permission' : ''}${hasUsageRing ? ' has-usage-ring' : ''}${hasCrowdedActions ? ' has-actions' : ''}${collapsed ? ' collapsed' : ''}${dragOver ? ' is-drag-over' : ''}`}
      data-original-menu-open={menuOpen ? 'true' : undefined}
      onFocus={event => {
        // Do not expand on pointer-focusing +: the resulting layout shift can cancel the click.
        if (!event?.target || (event.target as HTMLElement).tagName === 'TEXTAREA') setFocused(true);
      }}
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false);
      }}
      onDragOver={event => {
        if (!Array.from(event.dataTransfer?.types ?? []).includes('Files')) return;
        event.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragOver(false);
      }}
      onDrop={event => {
        const files = clipboardImageFiles(event.dataTransfer);
        setDragOver(false);
        if (!files.length) return;
        event.preventDefault();
        if (imagesEnabled && preparing) return setPasteBlocked(true);
        if (retry && !canPick) return;
        if (canPick) return void pick(files);
        setPasteBlocked(true);
      }}
      onPaste={event => {
        if (event.defaultPrevented) return;
        const files = clipboardImageFiles(event.clipboardData);
        if (!files.length) return;
        event.preventDefault();
        if (imagesEnabled && preparing) return setPasteBlocked(true);
        if (retry && !canPick) return;
        if (canPick) return void pick(files);
        setPasteBlocked(true);
      }}
    >
      <textarea
        ref={textarea}
        className="original-composer-input"
        data-original-composer-input="true"
        rows={1}
        onKeyDown={event => {
          if (event.key !== 'Enter') return;
          if (event.nativeEvent?.isComposing || event.nativeEvent?.keyCode === 229
            || (event as unknown as { isComposing?: boolean }).isComposing) return;
          if (event.altKey) return;
          if (event.shiftKey) return;
          if (event.metaKey || event.ctrlKey) {
            event.preventDefault();
            return submit(activeTurn && !retry ? split.alternate : undefined);
          }
          const fine = typeof window === 'undefined' || typeof window.matchMedia !== 'function'
            || window.matchMedia('(pointer: fine)').matches;
          if (!fine) return;
          event.preventDefault();
          return submit();
        }}
        onPaste={event => {
          const files = clipboardImageFiles(event.clipboardData);
          if (!files.length) return;
          event.preventDefault();
          if (imagesEnabled && preparing) return setPasteBlocked(true);
          if (retry && !canPick) return;
          const text = event.clipboardData.getData?.('text/plain');
          if (text && !retry) {
            const area = event.currentTarget;
            area.setRangeText(text, area.selectionStart, area.selectionEnd, 'end');
            setDraft(area.value);
          }
          if (canPick) return pick(files);
          setPasteBlocked(true);
        }}
        aria-label={t('loopx.original.message')}
        placeholder={collapsed ? collapsedPlaceholder : placeholderText}
        value={pending ? '' : draft}
        readOnly={Boolean(retry)} disabled={busy || accepted || storageFailed}
        onChange={e => { setDraft(e.target.value); setPasteBlocked(false); }}
      />
      <div className="original-composer-bar">
        <div className="original-composer-tools">
          {(imagesEnabled || toolsMenu) && <Popover
            label={t('loopx.original.composerTools')}
            triggerClassName="icon-btn original-composer-add"
            triggerTitle={t('loopx.original.composerTools')}
            triggerLabel={t('loopx.original.composerTools')}
            triggerTestId="original-plus-btn"
            panelClassName="composer-add-menu original-add-menu"
            placement="above"
            align="start"
            trigger={<IconPlus size={19} />}
            onOpenChange={open => {
              setMenuOpen(open);
              if (!open && (typeof document === 'undefined' || document.activeElement !== textarea.current)) setFocused(false);
            }}
          >
            {close => <div className="composer-menu-list">
              {imagesEnabled && <button type="button" role="menuitem" className="pop-item"
                disabled={!canPick || images.length >= MAX_STEWARD_IMAGES}
                onClick={() => { close(); picker.current?.click(); }}>
                <span className="pop-item-icon"><IconImage size={18} /></span>
                <span className="pop-item-text"><span className="pop-item-label">{t('loopx.original.addImage')}</span></span>
                {images.length > 0 && <small className="original-menu-count">{images.length}/{MAX_STEWARD_IMAGES}</small>}
              </button>}
              {imagesEnabled && toolsMenu && <div className="pop-divider" />}
              {typeof toolsMenu === 'function' ? toolsMenu(close) : toolsMenu}
            </div>}
          </Popover>}
          {permissionControl}
        </div>
        <div className="original-composer-actions">
          <ContextUsageMeter
            contextUsage={target.contextUsage}
            threadId={target.sessionId}
            running={Boolean(activeTurn)}
          />
          {showModelDial && <ManagedModelPicker
            key={target.sessionId}
            target={target}
            token={token}
            running={Boolean(activeTurn)}
            blocked={Boolean(modelHandoff?.blocked)}
            onPending={modelHandoff?.onPending}
            onRead={modelHandoff?.onRead}
            onConflict={modelHandoff?.onConflict}
          />}
          {showStop ? stopSlot : showSplit ? <SplitSendButton
            key={activeTurn?.turnId}
            mode={split.mode}
            canSteer={canSteerActive}
            disabled={disabled}
            busy={busy}
            label={splitLabel}
            ariaLabel={primaryTitle ?? splitLabel}
            title={primaryTitle ?? splitLabel}
            primaryClassName="original-composer-submit"
            onModeChange={split.onModeChange}
            primaryData={{
              'data-original-composer-submit': 'true',
              'data-original-composer-queue': primaryMode === 'queue' ? 'true' : undefined,
              'data-original-composer-steer': primaryMode === 'steer' ? 'true' : undefined,
            }}
          /> : <button type="submit"
            className={`primary original-composer-submit${retry && !busy ? ' has-label' : ''}`}
            data-original-composer-submit="true"
            data-original-composer-queue={primaryMode === 'queue' ? 'true' : undefined}
            data-original-composer-steer={primaryMode === 'steer' ? 'true' : undefined}
            data-send-mode={primaryMode}
            title={primaryTitle ?? primaryLabel} aria-label={primaryLabel} disabled={disabled}>
            {retry && !busy ? primaryLabel : busy
              ? <span className="original-composer-spinner" aria-hidden="true" />
              : <IconSend size={17} />}
          </button>}
          {retry && busy && !accepted && <button type="button" className="ghost original-composer-discard"
            data-original-composer-cancel-wait="true" onClick={cancelWait}>
            {t('common.cancel')}
          </button>}
          {retry && !busy && !accepted && <button type="button" className="ghost original-composer-discard" onClick={forgetAttempt}>
            {t('loopx.original.discardAttempt')}
          </button>}
        </div>
      </div>
    </div>
    {needsPermission && <p role="status" className="original-steer-notice">{t('loopx.original.selectAccess')}</p>}
    {pasteBlocked && !imagesEnabled && <p role="alert" className="goal-failure">{t('loopx.original.pasteUnavailable')}</p>}
    {pasteBlocked && imagesEnabled && <p role="status" className="original-steer-notice">{t('loopx.original.pasteAgain')}</p>}
    {missingImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.reselectImages')}</p>}
    {waitForImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.waitForImages')}</p>}
    {(error || storageFailed) && <p role="alert" className="goal-failure">{error || t('loopx.original.sendError')}</p>}
  </form>;
  return <>{preview}{form}</>;
}
