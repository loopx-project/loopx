import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { randomUuid } from '../random-id';
import { coerceImageFile, prepareImage } from '../images';
import { Lightbox } from './Lightbox';
import { Popover } from './Popover';
import { SplitSendButton } from './SplitSendButton';
import { IconClose, IconImage, IconPlus, IconSend } from './icons';
import {
  originalHistory,
  readOriginalHistory,
  OriginalSteerRefused,
  steerOriginalTurn,
  sendManagedInstruction,
  supportsManagedQueueSteering,
  type OriginalConversation,
} from '../loopx/original-conversations';
import {
  streamManagerEvents,
  type ChatImage,
  type ManagerActiveTurn,
  type ManagerMessage,
} from '../loopx/manager';
import { loopxApiPath } from '../loopx/host-url';

export type ComposerSubmitMode = 'send' | 'queue' | 'steer';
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
  permissionControl,
  toolsMenu,
  stopSlot,
  imagesEnabled = false,
  steeringImages = imagesEnabled,
  steeringSupported,
  onHistory,
  onTurnStarted,
  onTurnQueued,
  onSteered,
}: {
  target: OriginalConversation;
  operatorLinkId?: string;
  token?: string;
  activeTurn?: ManagerActiveTurn | null;
  permissionControl?: React.ReactNode;
  /** Occasional managed controls, rendered inside the + menu. */
  toolsMenu?: ReactNode | ((close: () => void) => ReactNode);
  /** Quick stop button supplied by the managed header logic. */
  stopSlot?: ReactNode;
  imagesEnabled?: boolean;
  steeringImages?: boolean;
  /** Exact executor capability; omitted in isolated composer tests/fallback callers. */
  steeringSupported?: boolean;
  onHistory: (history: ManagerMessage[]) => void;
  onTurnStarted?: (turn: ManagerActiveTurn, input: ManagerMessage) => void;
  onTurnQueued?: (turnId: string, input: ManagerMessage) => void;
  onSteered?: (turnId: string, update: SteeringUpdate) => void;
}) {
  // Keep an owner's pending attempt private when the same browser opens a temporary link.
  const storageKey = JSON.stringify(['loopx.managed.instruction', target.goalId, target.instance, target.agentId, target.sessionId,
    target.executorId, target.requiredMode,
    ...(operatorLinkId ? [operatorLinkId] : [])]);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [steeredNotice, setSteeredNotice] = useState<string | null>(null);
  const [queuedNotice, setQueuedNotice] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [focused, setFocused] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  // Never persist or globalize this choice. A new session or active turn starts safely queued.
  const [sendMode, setSendMode] = useState<'queue' | 'steer'>('queue');
  const controller = useRef<AbortController | null>(null);
  const [retry, setRetry] = useState<Attempt | null>(null);
  const [images, setImages] = useState<ChatImage[]>([]);
  const [pasteBlocked, setPasteBlocked] = useState(false);
  useEffect(() => setPasteBlocked(false), [imagesEnabled]);
  const [preparing, setPreparing] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const [storageFailed, setStorageFailed] = useState(false);

  useEffect(() => {
    try {
      setRetry(null);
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
    if (!activeTurn) setQueuedNotice(false);
  }, [activeTurn]);

  useEffect(() => {
    setSendMode('queue');
  }, [target.sessionId, activeTurn?.turnId]);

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
  const hasDraftContent = Boolean(draft.trim() || images.length > 0);
  const steerImageBlocked = !steeringImages && images.length > 0 && !accepted;
  const executorCanSteer = steeringSupported ?? supportsManagedQueueSteering(target.executorId);
  const canSteerActive = !retry && hasActiveTurn && executorCanSteer && !steerImageBlocked;
  const primaryMode: ComposerSubmitMode = retry
    ? (retry.steerTarget ? 'steer' : retry.queued ? 'queue' : 'send')
    : hasActiveTurn
      ? (canSteerActive ? sendMode : 'queue')
      : 'send';
  const canEditImages = (!retry || !!retry.imageKey) && !busy && !accepted && !storageFailed && !preparing;
  const canPick = imagesEnabled && canEditImages;
  const missingImages = Boolean(retry?.imageKey && !images.length && !accepted);
  // A fresh or queued image turn works without a live image-steering channel.
  // Block only mid-turn steering when the runtime lacks live image steering.
  const unsupportedPrimarySteer = primaryMode === 'steer' && steerImageBlocked;
  const waitForImages = imagesEnabled && unsupportedPrimarySteer && !retry;
  const needsPermission = target.requiredMode === 'read_only';
  const baseDisabled = needsPermission || busy || storageFailed || preparing || missingImages
    || (!accepted && !draft.trim() && !images.length) || (images.length > 0 && !imagesEnabled);
  const canSubmitMode = (mode: ComposerSubmitMode): boolean => {
    if (baseDisabled) return false;
    if (mode === 'steer') {
      return !steerImageBlocked && Boolean(retry?.steerTarget ?? activeTurn?.turnId);
    }
    return true;
  };
  const disabled = !canSubmitMode(primaryMode);
  const composerModeAttr: ComposerSubmitMode = primaryMode === 'steer'
    ? (unsupportedPrimarySteer ? 'send' : 'steer')
    : primaryMode;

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
      const bytes = [...images, ...next].reduce((sum, img) => {
        const encoded = img.data_url.split(',')[1]!;
        return sum + encoded.length * 3 / 4 - (encoded.endsWith('==') ? 2 : encoded.endsWith('=') ? 1 : 0);
      }, 0);
      if (bytes > 12 * 1024 * 1024) return setError(t('loopx.original.imageBudget'));
      setImages(previous => [...previous, ...next]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('composer.imageFailed'));
    } finally { setPreparing(false); }
  }

  function forgetAttempt() {
    sessionStorage.removeItem(storageKey);
    setRetry(null);
    setImages([]);
    setPasteBlocked(false);
    setDraft('');
    setError(null);
  }

  async function submit(requestedMode?: ComposerSubmitMode) {
    const mode: ComposerSubmitMode = retry ? primaryMode : (requestedMode ?? primaryMode);
    const message = draft.trim();
    if (!canSubmitMode(mode) || controller.current) return;
    setPasteBlocked(false);
    const action = new AbortController();
    controller.current = action;
    setBusy(true);
    setError(null);
    setSteeredNotice(null);
    setQueuedNotice(false);
    try {
      const key = await imageKey(images);
      if (action.signal.aborted) return;
      if (retry?.imageKey && !retry.turnId && retry.imageKey !== key) throw new Error(t('loopx.original.reselectImages'));
      const streamPath = (turnId: string) =>
        loopxApiPath('/api/loopx/api/chat/sessions/' + encodeURIComponent(target.sessionId) + '/turns/' + encodeURIComponent(turnId) + '/events');

      if (mode === 'steer') {
        const steerTarget = retry?.steerTarget ?? activeTurn?.turnId;
        if (!steerTarget) return;
        const attempt: Attempt = retry ?? {
          message, id: randomUuid(), steerTarget, imageKey: key,
        };
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        const receipt = await steerOriginalTurn(target, token, steerTarget, message, attempt.id, action.signal, images);
        if (action.signal.aborted) return;
        forgetAttempt();
        setSteeredNotice(steerTarget);
        onSteered?.(steerTarget, { id: attempt.id, clientIngressId: receipt.clientIngressId,
          ...(receipt.messageId ? { messageId: receipt.messageId } : {}),
          message, images, turnId: steerTarget });
        return;
      }

      let attempt: Attempt = retry ?? {
        message, id: randomUuid(), imageKey: key, queued: mode === 'queue',
      };
      if (!attempt.turnId) {
        if (images.length && !retry && !attempt.queued) {
          const fresh = await readOriginalHistory(target, token, action.signal);
          if (action.signal.aborted) return;
          if (!fresh?.imagesEnabled || fresh.activeTurn) {
            setError(t(fresh?.imagesEnabled ? 'loopx.original.waitForImages' : 'loopx.original.imagesUnavailable'));
            return;
          }
        }
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        const text = message || t('images.image');
        const ack = await sendManagedInstruction(target, token, text, attempt.id, action.signal, images);
        if (action.signal.aborted) return;
        const createdAt = new Date().toISOString();
        const input: ManagerMessage = {
          id: attempt.id, turnId: ack.turnId, role: 'user', text, ...(images.length ? { images } : {}), createdAt,
        };
        if (activeTurn && ack.status === 'queued') {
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
      if (failed) { setDraft(message); setImages(images); }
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
      controller.current = null;
      if (!action.signal.aborted) setBusy(false);
    }
  }

  const placeholderText = !hasActiveTurn && !retry?.steerTarget && !retry?.queued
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
          ? t('loopx.original.queueNext')
          : primaryMode === 'steer' && !unsupportedPrimarySteer
            ? t('loopx.original.steer')
            : t('common.send');

  const primaryTitle = !retry && hasActiveTurn
    ? canSteerActive
      ? t(sendMode === 'steer' ? 'composer.split.steerTitle' : 'composer.split.queueTitle')
      : t('composer.split.strictTitle')
    : undefined;
  const splitLabel = primaryMode === 'steer' ? t('composer.split.steer') : t('composer.split.queue');

  // Empty and unfocused, the whole composer is one quiet pill. Focus, a draft, an attachment,
  // recovery, or an open + menu expands it into the full composer card.
  const collapsed = !focused && !draft && images.length === 0 && !retry && !busy;
  const collapsedPlaceholder = hasActiveTurn
    ? t('loopx.original.queueCollapsedPlaceholder')
    : t('loopx.original.speakPlaceholder');
  const showStop = Boolean(activeTurn && !draft && images.length === 0 && !retry && stopSlot);
  const showSplit = Boolean(!retry && activeTurn && hasDraftContent);

  return <form className="original-composer" data-original-composer-mode={composerModeAttr}
    onSubmit={e => { e.preventDefault(); return submit(); }}>
    <ConversationImages images={images} remove={index => {
      if (canEditImages) {
        setImages(prev => prev.filter((_, i) => i !== index));
        setError(null);
      }
    }} />
    {(!imagesEnabled || (unsupportedPrimarySteer && retry)) && images.length > 0 &&
      <p role="status" className="original-steer-notice">{t('loopx.original.imagesUnavailable')}</p>}
    {imagesEnabled && <>
      <input ref={picker} hidden type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple
        onChange={event => { void pick(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
    </>}
    <div
      className={`original-composer-pill${permissionControl ? ' has-permission' : ''}${collapsed ? ' collapsed' : ''}${dragOver ? ' is-drag-over' : ''}`}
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
            if (retry) return submit();
            if (!hasActiveTurn) return submit('send');
            if (!canSteerActive) return submit('queue');
            return submit(sendMode === 'queue' ? 'steer' : 'queue');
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
        value={draft}
        readOnly={Boolean(retry)} disabled={busy || accepted || storageFailed}
        onChange={e => { setDraft(e.target.value); setPasteBlocked(false); setSteeredNotice(null); setQueuedNotice(false); }}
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
                disabled={!canPick || images.length >= 4}
                onClick={() => { close(); picker.current?.click(); }}>
                <span className="pop-item-icon"><IconImage size={18} /></span>
                <span className="pop-item-text"><span className="pop-item-label">{t('loopx.original.addImage')}</span></span>
                {images.length > 0 && <small className="original-menu-count">{images.length}/4</small>}
              </button>}
              {imagesEnabled && permissionControl && <div className="pop-divider" />}
              {permissionControl && <div className="original-permission-menu" role="none">{permissionControl}</div>}
              {(imagesEnabled || permissionControl) && toolsMenu && <div className="pop-divider" />}
              {typeof toolsMenu === 'function' ? toolsMenu(close) : toolsMenu}
            </div>}
          </Popover>}
        </div>
        <div className="original-composer-actions">
          {showStop ? stopSlot : showSplit ? <SplitSendButton
            mode={primaryMode === 'steer' ? 'steer' : 'queue'}
            canSteer={canSteerActive}
            disabled={disabled}
            busy={busy}
            label={splitLabel}
            ariaLabel={primaryTitle ?? splitLabel}
            title={primaryTitle ?? splitLabel}
            primaryClassName="original-composer-submit"
            submit
            onModeChange={setSendMode}
            primaryData={{
              'data-original-composer-submit': 'true',
              'data-original-composer-queue': primaryMode === 'queue' ? 'true' : undefined,
              'data-original-composer-steer': primaryMode === 'steer' ? 'true' : undefined,
            }}
          /> : <button type="submit"
            className={`primary original-composer-submit${retry ? ' has-label' : ''}`}
            data-original-composer-submit="true"
            data-original-composer-queue={primaryMode === 'queue' ? 'true' : undefined}
            data-original-composer-steer={primaryMode === 'steer' ? 'true' : undefined}
            data-send-mode={primaryMode}
            title={primaryTitle ?? primaryLabel} aria-label={primaryLabel} disabled={disabled}>
            {retry ? primaryLabel : busy
              ? <span className="original-composer-spinner" aria-hidden="true" />
              : <IconSend size={17} />}
          </button>}
          {retry && !busy && !accepted && <button type="button" className="ghost original-composer-discard" onClick={forgetAttempt}>
            {t('loopx.original.discardAttempt')}
          </button>}
        </div>
      </div>
    </div>
    {needsPermission && <p role="status" className="original-steer-notice">{t('loopx.original.selectAccess')}</p>}
    {waitForImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.waitForImages')}</p>}
    {pasteBlocked && !imagesEnabled && <p role="alert" className="goal-failure">{t('loopx.original.pasteUnavailable')}</p>}
    {pasteBlocked && imagesEnabled && <p role="status" className="original-steer-notice">{t('loopx.original.pasteAgain')}</p>}
    {missingImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.reselectImages')}</p>}
    {queuedNotice && activeTurn && !error && <p role="status" className="original-steer-notice">{t('loopx.original.queuedSent')}</p>}
    {steeredNotice && steeredNotice === activeTurn?.turnId && !error && <p role="status" className="original-steer-notice">{t('loopx.original.steerSent')}</p>}
    {(error || storageFailed) && <p role="alert" className="goal-failure">{error || t('loopx.original.sendError')}</p>}
  </form>;
}
