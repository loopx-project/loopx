import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { prepareImage } from '../images';
import { Lightbox } from './Lightbox';
import { IconClose, IconImage, IconRefresh, IconSend, IconTarget } from './icons';
import { isImeComposing } from './Composer';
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

type Attempt = { message: string; id: string; turnId?: string; steerTarget?: string; imageKey?: string };
export type SteeringUpdate = { id: string; messageId?: string; message: string; images?: ChatImage[] };
/** A first message picked for an empty conversation: its words, or a switch to dispatching a task. */
export type ConversationStarter = { text?: string; dispatch?: boolean };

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
  onSteered?: (turnId: string, update: SteeringUpdate) => void;
}) {
  // Keep an owner's pending attempt private when the same browser opens a temporary link.
  const storageKey = JSON.stringify(['loopx.original.send', target.goalId, target.instance, target.agentId, target.sessionId,
    ...(operatorLinkId ? [operatorLinkId] : [])]);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [steeredNotice, setSteeredNotice] = useState<string | null>(null);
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
    try {
      const raw = sessionStorage.getItem(storageKey);
      if (raw) {
        const saved: Attempt = JSON.parse(raw);
        if (!saved || typeof saved.message !== 'string' || !saved.id || typeof saved.id !== 'string'
          || (saved.steerTarget !== undefined && (typeof saved.steerTarget !== 'string' || !saved.steerTarget || saved.turnId))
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

  const accepted = Boolean(retry?.turnId);
  const steeringActive = Boolean(retry ? retry.steerTarget : activeTurn);
  const canEditImages = (!retry || !!retry.imageKey) && !busy && !accepted && !storageFailed && !preparing;
  const canPick = imagesEnabled && canEditImages && !dispatchActive;
  const missingImages = Boolean(retry?.imageKey && !images.length && !accepted);
  // A fresh image turn can be supported without a live image-steering channel.
  // Keep its preview local until the user can submit the complete message.
  const unsupportedSteer = !steeringImages && images.length > 0 && steeringActive && !accepted;
  const waitForImages = imagesEnabled && unsupportedSteer && !retry;
  const showSteer = steeringActive && !unsupportedSteer;
  const disabled = busy || storageFailed || preparing || missingImages || unsupportedSteer
    || (!accepted && !draft.trim() && !images.length) || (images.length > 0 && !imagesEnabled);

  async function pick(files: File[]) {
    if (!canPick || !files.length) return;
    setPasteBlocked(false);
    if (images.length + files.length > 4) return setError(t('composer.maxImages', 4));
    setError(null);
    setPreparing(true);
    setSteeredNotice(null);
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

  async function submit() {
    const message = draft.trim();
    if (disabled || controller.current) return;
    setPasteBlocked(false);
    const action = new AbortController();
    controller.current = action;
    setBusy(true);
    setError(null);
    setSteeredNotice(null);
    try {
      if (dispatchActive && !steeringActive && !retry) {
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
      const key = await imageKey(images);
      if (action.signal.aborted) return;
      if (retry?.imageKey && !retry.turnId && retry.imageKey !== key) throw new Error(t('loopx.original.reselectImages'));
      let attempt: Attempt = retry ?? {
        message, id: crypto.randomUUID(), steerTarget: activeTurn?.turnId, imageKey: key,
      };
      if (attempt.steerTarget) {
        setRetry(attempt);
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        await steerOriginalTurn(target, token, attempt.steerTarget, message, attempt.id, action.signal, images);
        if (action.signal.aborted) return;
        forgetAttempt();
        setSteeredNotice(attempt.steerTarget);
        onSteered?.(attempt.steerTarget, { id: attempt.id, message, images });
        return;
      }

      const fresh = await readOriginalHistory(target, token, action.signal);
      if (action.signal.aborted) return;
      if (images.length && !retry && (!fresh?.imagesEnabled || fresh.activeTurn)) {
        setError(t(fresh?.imagesEnabled ? 'loopx.original.waitForImages' : 'loopx.original.imagesUnavailable'));
        return;
      }
      setRetry(attempt);
      sessionStorage.setItem(storageKey, JSON.stringify(attempt));
      const streamPath = (turnId: string) =>
        loopxApiPath('/api/loopx/api/chat/sessions/' + encodeURIComponent(target.sessionId) + '/turns/' + encodeURIComponent(turnId) + '/events');
      if (!attempt.turnId) {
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
            { id: attempt.id, turnId: ack.turnId, role: 'user', text, images, createdAt: startedAt });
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
        setError(dispatchActive && !steeringActive ? inlineDispatchErrorMessage(cause)
          : cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.original.sendError'));
      }
    } finally {
      controller.current = null;
      if (!action.signal.aborted) setBusy(false);
    }
  }

  // The button keeps its arrow while it simply sends. A state that changes what it does keeps its word.
  const action = busy ? t('composer.sendingEllipsis') : accepted ? t('loopx.goal.refresh') : retry ? t('common.retry') : showSteer ? t('loopx.original.steer')
    : messageReadOnly ? t('loopx.original.askReadOnly') : t('common.send');
  const labelled = accepted || Boolean(retry) || showSteer || messageReadOnly;

  return <form className="original-composer" data-original-composer-mode={showSteer ? 'steer' : 'send'} onSubmit={e => { e.preventDefault(); return submit(); }}>
    <ConversationImages images={images} remove={index => {
      if (canEditImages) {
        setImages(prev => prev.filter((_, i) => i !== index));
        setError(null);
      }
    }} />
    {(!imagesEnabled || (unsupportedSteer && retry)) && images.length > 0 &&
      <p role="status" className="original-steer-notice">{t('loopx.original.imagesUnavailable')}</p>}
    {imagesEnabled && !dispatchActive && <>
      <input ref={picker} hidden type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple
        onChange={event => { void pick(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
    </>}
    {/* The same composer as every other conversation: the message above a compact toolbar, actions at
        the left, Send at the lower right. A state that changes what the button does keeps its word. */}
    <div className="composer-box original-composer-box">
      <textarea
        ref={input}
        rows={1}
        onKeyDown={event => {
          // As in every conversation: Enter sends from a keyboard, Shift+Enter starts a new line.
          const fine = typeof window !== 'undefined' && window.matchMedia?.('(pointer: fine)').matches;
          if (fine && event.key === 'Enter' && !event.shiftKey && !isImeComposing(event)) {
            event.preventDefault();
            void submit();
          }
        }}
        onPaste={event => {
          const files = Array.from(event.clipboardData.files).filter(file => file.type.startsWith('image/'));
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
        placeholder={showSteer ? t('loopx.original.steerPlaceholder') : dispatchActive ? t('dispatch.placeholder') : t('loopx.original.message')}
        value={draft}
        readOnly={Boolean(retry)} disabled={busy || accepted || storageFailed}
        onChange={e => { setDraft(e.target.value); setPasteBlocked(false); setSteeredNotice(null); }}
      />
      <div className="composer-bar">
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
        <button type="submit" className={`send-btn${labelled ? ' labelled' : ''}${busy ? ' sending' : ''}`}
          disabled={disabled} aria-label={action} title={action}>
          {busy ? <span className="send-spinner" aria-hidden="true" /> : accepted ? <IconRefresh size={16} /> : <IconSend size={16} />}
          {labelled && action}
        </button>
      </div>
    </div>
    {dispatchReceipt && <p role="status" className="original-dispatch-receipt">{t('dispatch.receiptStarted', dispatchReceipt)}</p>}
    {waitForImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.waitForImages')}</p>}
    {pasteBlocked && !imagesEnabled && <p role="alert" className="goal-failure">{t('loopx.original.pasteUnavailable')}</p>}
    {pasteBlocked && imagesEnabled && <p role="status" className="original-steer-notice">{t('loopx.original.pasteAgain')}</p>}
    {missingImages && !error && <p role="status" className="original-steer-notice">{t('loopx.original.reselectImages')}</p>}
    {steeredNotice && steeredNotice === activeTurn?.turnId && !error && <p role="status" className="original-steer-notice">{t('loopx.original.steerSent')}</p>}
    {(error || storageFailed) && <p role="alert" className="goal-failure">{error || t('loopx.original.sendError')}</p>}
  </form>;
}
