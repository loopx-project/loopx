import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { coerceImageFile, prepareImage } from '../images';
import { Lightbox } from './Lightbox';
import { IconClose, IconImage, IconRefresh, IconSend, IconTarget } from './icons';
import {
  originalHistory,
  readOriginalHistory,
  OriginalSteerRefused,
  steerOriginalTurn,
  type OriginalConversation,
} from '../loopx/original-conversations';
import {
  sendManagerTurn,
  streamManagerEvents,
  type ChatImage,
  type ManagerActiveTurn,
  type ManagerMessage,
} from '../loopx/manager';
import { loopxApiPath } from '../loopx/host-url';
import { dispatchInlineTask, inlineDispatchErrorMessage } from '../loopx/inline-dispatch';

export const SWAP_QUEUE_STEER_KEY = 'loopx.original.swapQueueSteer';
export const SWAP_QUEUE_STEER_EVENT = 'loopx:original-swap-queue-steer';

export type ComposerSubmitMode = 'send' | 'queue' | 'steer';
type Attempt = {
  message: string;
  id: string;
  turnId?: string;
  steerTarget?: string;
  queued?: boolean;
  imageKey?: string;
};
export type SteeringUpdate = { id: string; messageId?: string; message: string; images?: ChatImage[] };
/** A first message picked for an empty conversation: its words, or a switch to dispatching a task. */
export type ConversationStarter = { text?: string; dispatch?: boolean };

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

export function readSwapQueueSteer(): boolean {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(SWAP_QUEUE_STEER_KEY) === '1';
  } catch {
    return false;
  }
}

export function writeSwapQueueSteer(swapped: boolean): void {
  try {
    if (typeof localStorage !== 'undefined') {
      if (swapped) localStorage.setItem(SWAP_QUEUE_STEER_KEY, '1');
      else localStorage.removeItem(SWAP_QUEUE_STEER_KEY);
    }
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
      window.dispatchEvent(new CustomEvent(SWAP_QUEUE_STEER_EVENT));
    }
  } catch {
    // Ephemeral in-memory toggle still applies when browser storage is restricted.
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
async function imageKey(images: ChatImage[]): Promise<string | undefined> {
  if (!images.length) return undefined;
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(images)));
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
}

async function prepareChatImage(file: File): Promise<ChatImage> {
  const image = await prepareImage(file);
  URL.revokeObjectURL(image.previewUrl);
  return { name: image.name, data_url: `data:${image.mimeType};base64,${image.data}` };
}

export function OriginalConversationComposer({
  target,
  operatorLinkId,
  token,
  activeTurn = null,
  messageReadOnly = false,
  imagesEnabled = false,
  starter = null,
  steeringImages = imagesEnabled,
  onHistory,
  onTurnStarted,
  onTurnQueued,
  onSteered,
}: {
  target: OriginalConversation;
  operatorLinkId?: string;
  token?: string;
  activeTurn?: ManagerActiveTurn | null;
  messageReadOnly?: boolean;
  imagesEnabled?: boolean;
  starter?: ConversationStarter | null;
  steeringImages?: boolean;
  onHistory: (history: ManagerMessage[]) => void;
  onTurnStarted?: (turn: ManagerActiveTurn, input: ManagerMessage) => void;
  onTurnQueued?: (turnId: string, input: ManagerMessage) => void;
  onSteered?: (turnId: string, update: SteeringUpdate) => void;
}) {
  // Keep an owner's pending attempt private when the same browser opens a temporary link.
  const storageKey = JSON.stringify(['loopx.original.send', target.goalId, target.instance, target.agentId, target.sessionId,
    ...(operatorLinkId ? [operatorLinkId] : [])]);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [steeredNotice, setSteeredNotice] = useState<string | null>(null);
  const [queuedNotice, setQueuedNotice] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [swapQueueSteer, setSwapQueueSteer] = useState<boolean>(readSwapQueueSteer);
  const controller = useRef<AbortController | null>(null);
  const [retry, setRetry] = useState<Attempt | null>(null);
  const [dispatchActive, setDispatchActive] = useState(false);
  const [dispatchReceipt, setDispatchReceipt] = useState<string | null>(null);
  const [images, setImages] = useState<ChatImage[]>([]);
  const [pasteBlocked, setPasteBlocked] = useState(false);
  useEffect(() => setPasteBlocked(false), [imagesEnabled]);
  const [preparing, setPreparing] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const preparedImageKey = useRef<string | null>(null);
  const [storageFailed, setStorageFailed] = useState(false);

  // A picked starter fills the composer, or switches it to dispatching; a pending attempt keeps its own words.
  useEffect(() => {
    if (!starter || busy || accepted || storageFailed || retry) return;
    setError(null);
    if (starter.dispatch && !messageReadOnly && !steeringActive) setDispatchActive(true);
    if (starter.text) setDraft(starter.text);
    input.current?.focus();
  }, [starter]);

  useEffect(() => {
    setSwapQueueSteer(readSwapQueueSteer());
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const sync = () => setSwapQueueSteer(readSwapQueueSteer());
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === SWAP_QUEUE_STEER_KEY) sync();
    };
    window.addEventListener('storage', onStorage);
    window.addEventListener(SWAP_QUEUE_STEER_EVENT, sync);
    return () => {
      window.removeEventListener('storage', onStorage);
      window.removeEventListener(SWAP_QUEUE_STEER_EVENT, sync);
    };
  }, []);

  useEffect(() => {
    preparedImageKey.current = null;
    try {
      const raw = sessionStorage.getItem(storageKey);
      if (raw) {
        const saved: Attempt = JSON.parse(raw);
        if (!saved || typeof saved.message !== 'string' || !saved.id || typeof saved.id !== 'string'
          || (saved.steerTarget !== undefined && (typeof saved.steerTarget !== 'string' || !saved.steerTarget || saved.turnId || saved.queued))
          || (saved.queued !== undefined && typeof saved.queued !== 'boolean')
          || (saved.imageKey !== undefined && !/^[a-f\d]{64}$/.test(saved.imageKey))
          || (saved.turnId !== undefined && typeof saved.turnId !== 'string')) throw new Error('Invalid saved turn');
        setRetry(saved);
        setDraft(saved.message);
      }
    } catch { setStorageFailed(true); }
    return () => controller.current?.abort();
  }, [storageKey]);

  useEffect(() => {
    if (activeTurn?.turnId) setDispatchActive(false);
  }, [activeTurn?.turnId]);

  useEffect(() => {
    if (!activeTurn) setQueuedNotice(false);
  }, [activeTurn]);

  const accepted = Boolean(retry?.turnId);
  const hasActiveTurn = Boolean(activeTurn);
  const steeringActive = Boolean(retry ? retry.steerTarget : activeTurn);
  const primaryMode: ComposerSubmitMode = retry
    ? (retry.steerTarget ? 'steer' : retry.queued ? 'queue' : 'send')
    : hasActiveTurn
      ? (swapQueueSteer ? 'steer' : 'queue')
      : 'send';
  const secondaryMode: ComposerSubmitMode | null = !retry && hasActiveTurn
    ? (swapQueueSteer ? 'queue' : 'steer')
    : null;
  const canEditImages = (!retry || !!retry.imageKey) && !busy && !accepted && !storageFailed && !preparing;
  const canPick = imagesEnabled && canEditImages && !dispatchActive;
  const missingImages = Boolean(retry?.imageKey && !images.length && !accepted);
  const steerImageBlocked = !steeringImages && images.length > 0 && !accepted;
  // A fresh or queued image turn works without a live image-steering channel.
  // Block only mid-turn steering when the runtime lacks live image steering.
  const unsupportedPrimarySteer = primaryMode === 'steer' && steerImageBlocked;
  const waitForImages = imagesEnabled && unsupportedPrimarySteer && !retry;
  const baseDisabled = busy || storageFailed || preparing || missingImages
    || (!accepted && !draft.trim() && !images.length) || (images.length > 0 && !imagesEnabled);
  const canSubmitMode = (mode: ComposerSubmitMode): boolean => {
    if (baseDisabled) return false;
    if (mode === 'steer') {
      return !steerImageBlocked && Boolean(retry?.steerTarget ?? activeTurn?.turnId);
    }
    return true;
  };
  const disabled = !canSubmitMode(primaryMode);
  const secondaryDisabled = secondaryMode ? !canSubmitMode(secondaryMode) : true;
  const composerModeAttr: ComposerSubmitMode = primaryMode === 'steer'
    ? (unsupportedPrimarySteer ? 'send' : 'steer')
    : primaryMode;

  function toggleSwapQueueSteer() {
    const next = !swapQueueSteer;
    setSwapQueueSteer(next);
    writeSwapQueueSteer(next);
  }

  async function pick(files: File[]) {
    if (!canPick || !files.length) return;
    setPasteBlocked(false);
    if (images.length + files.length > 4) return setError(t('composer.maxImages', 4));
    setError(null);
    setPreparing(true);
    setSteeredNotice(null);
    setQueuedNotice(false);
    try {
      const next = await Promise.all(files.map(prepareChatImage));
      const nextImages = [...images, ...next];
      const bytes = nextImages.reduce((sum, img) => {
        const encoded = img.data_url.split(',')[1]!;
        return sum + encoded.length * 3 / 4 - (encoded.endsWith('==') ? 2 : encoded.endsWith('=') ? 1 : 0);
      }, 0);
      if (bytes > 12 * 1024 * 1024) return setError(t('loopx.original.imageBudget'));
      preparedImageKey.current = await imageKey(nextImages) ?? null;
      setImages(nextImages);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('composer.imageFailed'));
    } finally { setPreparing(false); }
  }

  function forgetAttempt() {
    sessionStorage.removeItem(storageKey);
    setRetry(null);
    setImages([]);
    preparedImageKey.current = null;
    setPasteBlocked(false);
    setDraft('');
    setError(null);
  }

  async function submit(requestedMode?: ComposerSubmitMode) {
    const mode: ComposerSubmitMode = retry ? primaryMode : (requestedMode ?? primaryMode);
    const message = draft.trim();
    if (!canSubmitMode(mode) || controller.current) return;
    const dispatchTask = mode === 'send' && dispatchActive && !steeringActive && !retry;
    setPasteBlocked(false);
    const action = new AbortController();
    controller.current = action;
    setBusy(true);
    setError(null);
    setSteeredNotice(null);
    setQueuedNotice(false);
    try {
      if (dispatchTask) {
        if (images.length) throw new Error(t('dispatch.textOnly'));
        const result = await dispatchInlineTask({
          token, text: message, signal: action.signal,
          binding: {
            goalId: target.goalId, managedAgentId: target.agentId, goalInstanceId: target.instance,
            permission: messageReadOnly ? 'read_only' : 'workspace',
            managedLaunch: { sessionId: target.sessionId },
          },
        });
        if (action.signal.aborted) return;
        setDraft('');
        setDispatchReceipt(result.todoId);
        return;
      }
      // Paste preparation has usually computed this already; avoid another async boundary before sending.
      const key = images.length
        ? (preparedImageKey.current ?? await imageKey(images))
        : undefined;
      preparedImageKey.current = key ?? null;
      if (action.signal.aborted) return;
      if (retry?.imageKey && !retry.turnId && retry.imageKey !== key) throw new Error(t('loopx.original.reselectImages'));
      const streamPath = (turnId: string) =>
        loopxApiPath('/api/loopx/api/chat/sessions/' + encodeURIComponent(target.sessionId) + '/turns/' + encodeURIComponent(turnId) + '/events');

      if (mode === 'steer') {
        const steerTarget = retry?.steerTarget ?? activeTurn?.turnId;
        if (!steerTarget) return;
        const attempt: Attempt = retry ?? {
          message, id: crypto.randomUUID(), steerTarget, imageKey: key,
        };
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        await steerOriginalTurn(target, token, steerTarget, message, attempt.id, action.signal, images);
        if (action.signal.aborted) return;
        forgetAttempt();
        setSteeredNotice(steerTarget);
        onSteered?.(steerTarget, { id: attempt.id, message, images });
        return;
      }

      if (mode === 'queue') {
        let attempt: Attempt = retry ?? {
          message, id: crypto.randomUUID(), queued: true, imageKey: key,
        };
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        const text = message || t('images.image');
        if (!attempt.turnId) {
          const ack = await sendManagerTurn(token, target.sessionId, text, attempt.id, action.signal, images, { delivery: 'queue' });
          if (action.signal.aborted) return;
          if (ack.eventsPath !== streamPath(ack.turnId)) throw new Error('Unexpected turn stream');
          const createdAt = new Date().toISOString();
          const input: ManagerMessage = {
            id: attempt.id,
            turnId: ack.turnId,
            role: 'user',
            text,
            ...(images.length ? { images } : {}),
            createdAt,
          };
          if (activeTurn && (ack.status === 'queued' || ack.status === undefined)) {
            forgetAttempt();
            setQueuedNotice(true);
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
      }

      let attempt: Attempt = retry ?? {
        message, id: crypto.randomUUID(), imageKey: key,
      };
      if (!attempt.turnId) {
        const fresh = await readOriginalHistory(target, token, action.signal);
        if (action.signal.aborted) return;
        if (images.length && !retry && (!fresh?.imagesEnabled || fresh.activeTurn)) {
          setError(t(fresh?.imagesEnabled ? 'loopx.original.waitForImages' : 'loopx.original.imagesUnavailable'));
          return;
        }
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        const text = message || t('images.image');
        const ack = await sendManagerTurn(token, target.sessionId, text, attempt.id, action.signal, images);
        if (action.signal.aborted) return;
        if (ack.eventsPath !== streamPath(ack.turnId)) throw new Error('Unexpected turn stream');
        attempt = { ...attempt, turnId: ack.turnId };
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        if (onTurnStarted) {
          const startedAt = new Date().toISOString();
          onTurnStarted({ turnId: ack.turnId, status: 'running', eventsPath: ack.eventsPath, startedAt },
            { id: attempt.id, turnId: ack.turnId, role: 'user', text, ...(images.length ? { images } : {}), createdAt: startedAt });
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
      if (failed) {
        preparedImageKey.current = key ?? null;
        setDraft(message);
        setImages(images);
      }
      setError(failed ? t('loopx.original.sendError') : null);
    } catch (cause) {
      if (!action.signal.aborted) {
        if (cause instanceof OriginalSteerRefused) {
          sessionStorage.removeItem(storageKey);
          setRetry(null);
        }
        setError(dispatchTask ? inlineDispatchErrorMessage(cause)
          : cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.sendError'));
      }
    } finally {
      controller.current = null;
      if (!action.signal.aborted) setBusy(false);
    }
  }

  const dispatchPlaceholder = dispatchActive && !steeringActive && !retry;
  const placeholderText = dispatchPlaceholder
    ? t('dispatch.placeholder')
    : !hasActiveTurn && !retry?.steerTarget && !retry?.queued
      ? t('loopx.original.message')
      : primaryMode === 'queue'
        ? t('loopx.original.queuePlaceholder')
        : !unsupportedPrimarySteer
          ? t('loopx.original.steerPrimaryPlaceholder')
          : t('loopx.original.message');

  const primaryLabel = busy
    ? t('composer.sendingEllipsis')
    : accepted
      ? t('loopx.goal.refresh')
      : retry
        ? t('common.retry')
        : primaryMode === 'queue'
          ? t('loopx.original.queue')
          : primaryMode === 'steer' && !unsupportedPrimarySteer
            ? t('loopx.original.steer')
            : messageReadOnly
              ? t('loopx.original.askReadOnly')
              : t('common.send');

  const primaryTitle = !retry && hasActiveTurn
    ? (primaryMode === 'queue' ? t('loopx.original.queueShortcutHint', true) : t('loopx.original.steerShortcutHint', true))
    : undefined;

  const secondaryLabel = secondaryMode === 'steer' ? t('loopx.original.steerShort') : t('loopx.original.queue');
  const secondaryTitle = secondaryMode === 'steer'
    ? (steerImageBlocked && imagesEnabled ? t('loopx.original.waitForImages') : t('loopx.original.steerShortcutHint', false))
    : secondaryMode === 'queue'
      ? t('loopx.original.queueShortcutHint', false)
      : undefined;

  // The shared composer keeps its arrow for a plain send; queue/steer/retry states keep their words.
  const action = primaryLabel;
  const labelled = accepted || Boolean(retry) || hasActiveTurn || messageReadOnly;

  return <form className="original-composer" data-original-composer-mode={composerModeAttr}
    data-original-composer-swapped={swapQueueSteer ? 'true' : 'false'}
    onSubmit={e => { e.preventDefault(); return submit(); }}>
    <ConversationImages images={images} remove={index => {
      if (canEditImages) {
        preparedImageKey.current = null;
        setImages(prev => prev.filter((_, i) => i !== index));
        setError(null);
      }
    }} />
    {(!imagesEnabled || (unsupportedPrimarySteer && retry)) && images.length > 0 &&
      <p role="status" className="original-steer-notice">{t('loopx.original.imagesUnavailable')}</p>}
    {imagesEnabled && !dispatchActive && <>
      <input ref={picker} hidden type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple
        onChange={event => { void pick(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
    </>}
    {/* The shared composer keeps the message above a compact toolbar; queue/steer actions stay beside Send. */}
    <div
      className={`composer-box original-composer-box${dragOver ? ' is-drag-over drag-over' : ''}`}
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
        ref={input}
        rows={1}
        onKeyDown={event => {
          if (event.key !== 'Enter') return;
          if (event.nativeEvent?.isComposing || event.nativeEvent?.keyCode === 229
            || (event as unknown as { isComposing?: boolean }).isComposing) return;
          if (event.altKey) return;
          if (event.shiftKey) return;
          if (event.metaKey || event.ctrlKey) {
            event.preventDefault();
            void submit(retry ? undefined : (secondaryMode ?? primaryMode));
            return;
          }
          const fine = typeof window === 'undefined' || typeof window.matchMedia !== 'function'
            || window.matchMedia('(pointer: fine)').matches;
          if (!fine) return;
          event.preventDefault();
          void submit();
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
        placeholder={placeholderText}
        value={draft}
        readOnly={Boolean(retry)} disabled={busy || accepted || storageFailed}
        onChange={e => { setDraft(e.target.value); setPasteBlocked(false); setSteeredNotice(null); setQueuedNotice(false); }}
      />
      <div className="composer-bar original-composer-bar">
        {!messageReadOnly && !steeringActive && !retry && <button type="button"
          className={`original-dispatch-toggle ${dispatchActive ? 'plan-pill dispatch-pill' : 'tool-btn'}`}
          aria-pressed={dispatchActive}
          aria-label={dispatchActive ? t('composerMenu.dispatchExit') : t('composerMenu.dispatch')}
          title={dispatchActive ? t('composerMenu.dispatchExit') : t('composerMenu.dispatchHint')}
          disabled={busy}
          onClick={() => { setDispatchActive(value => !value); setError(null); }}>
          <IconTarget size={15} /><span>{t('composerMenu.dispatchPill')}</span>
          {dispatchActive && <IconClose size={13} />}
        </button>}
        {imagesEnabled && !dispatchActive && <button type="button" className="tool-btn icon-only original-composer-image" disabled={!canPick || images.length >= 4}
          aria-label={t('loopx.original.addImage')} title={t('loopx.original.addImage')}
          onClick={() => picker.current?.click()}><IconImage size={18} /></button>}
        {retry && !busy && !accepted && <button type="button" className="tool-btn original-composer-discard" onClick={forgetAttempt}>
          {t('loopx.original.discardAttempt')}
        </button>}
        <div className="spacer" />
        <div className="original-composer-actions">
          {secondaryMode && !accepted && <>
            <button
              type="button"
              className="icon-btn original-composer-swap"
              data-original-composer-swap="true"
              aria-pressed={swapQueueSteer}
              aria-label={t(swapQueueSteer ? 'loopx.original.swapToDefault' : 'loopx.original.swapToSteerFirst')}
              title={t(swapQueueSteer ? 'loopx.original.swapToDefault' : 'loopx.original.swapToSteerFirst')}
              disabled={busy || storageFailed}
              onClick={toggleSwapQueueSteer}
            >
              ⇄
            </button>
            <button
              type="button"
              className="ghost original-composer-secondary"
              {...(secondaryMode === 'steer'
                ? { 'data-original-composer-steer': 'true' }
                : { 'data-original-composer-queue': 'true' })}
              title={secondaryTitle}
              disabled={secondaryDisabled}
              onClick={() => void submit(secondaryMode)}
            >
              {secondaryLabel}
            </button>
          </>}
          <button type="submit"
            className={`send-btn original-composer-submit${labelled ? ' labelled' : ''}${busy ? ' sending' : ''}`}
            data-original-composer-submit="true"
            disabled={disabled} aria-label={action} title={primaryTitle ?? action}>
            {busy ? <span className="send-spinner" aria-hidden="true" /> : accepted ? <IconRefresh size={16} /> : <IconSend size={16} />}
            {labelled && action}
          </button>
        </div>
      </div>
    </div>
    {dispatchReceipt && <p role="status" className="original-dispatch-receipt">{t('dispatch.receiptStarted', dispatchReceipt)}</p>}
    {waitForImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.waitForImages')}</p>}
    {pasteBlocked && !imagesEnabled && <p role="alert" className="goal-failure">{t('loopx.original.pasteUnavailable')}</p>}
    {pasteBlocked && imagesEnabled && <p role="status" className="original-steer-notice">{t('loopx.original.pasteAgain')}</p>}
    {missingImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.reselectImages')}</p>}
    {queuedNotice && activeTurn && !error && <p role="status" className="original-steer-notice">{t('loopx.original.queuedSent')}</p>}
    {steeredNotice && steeredNotice === activeTurn?.turnId && !error && <p role="status" className="original-steer-notice">{t('loopx.original.steerSent')}</p>}
    {(error || storageFailed) && <p role="alert" className="goal-failure">{error || t('loopx.original.sendError')}</p>}
  </form>;
}
