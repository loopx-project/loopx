import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { ManagerActiveTurn, ManagerMessage } from '../loopx/manager';
import { IconAlertTriangle, IconChevron, IconClose, IconEdit, IconInfo } from './icons';
import { randomUuid } from '../random-id';
import { mutateOriginalQueuedTurn, readOriginalQueue, readOriginalQueuedInput, steerOriginalQueuedTurn,
  OriginalConversationReadError, OriginalQueueMutationError,
  type OriginalConversation, type OriginalQueuedTurn } from '../loopx/original-conversations';
import { loopxApiPath } from '../loopx/host-url';
import type { SteeringUpdate } from './OriginalConversationComposer';

export type OriginalQueueNoticeTone = 'info' | 'error';

export interface OriginalQueueNotice {
  text: string;
  tone: OriginalQueueNoticeTone;
  code: string | null;
}

const RAW_MACHINE_CODE_RE = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/;

/** Map raw Core queue/steering rejection codes to calm owner-language copy. */
export function resolveOriginalQueueNotice(
  cause: unknown,
  action: 'edit' | 'cancel' | 'steer' = 'cancel',
): OriginalQueueNotice {
  const rawMessage = cause instanceof Error ? cause.message.trim() : '';
  const explicitCode = cause instanceof OriginalQueueMutationError && cause.errorCode
    ? cause.errorCode.trim()
    : null;
  const code = explicitCode || (RAW_MACHINE_CODE_RE.test(rawMessage) ? rawMessage : null);
  switch (code) {
    case 'queue_turn_already_started':
      return {
        text: t(action === 'steer' ? 'loopx.original.queueAlreadyStartedSteer' : 'loopx.original.queueAlreadyStarted'),
        tone: 'info',
        code,
      };
    case 'live_steering_turn_mismatch':
      return { text: t('loopx.original.queueTurnChanged'), tone: 'info', code };
    case 'queue_input_revision_conflict':
    case 'queue_mutation_identity_conflict':
      return { text: t('loopx.original.queueRevisionConflict'), tone: 'info', code };
    case 'queue_mutation_in_progress':
    case 'queue_steering_in_progress':
    case 'queue_steering_receipt_conflict':
      return { text: t('loopx.original.queueInProgress'), tone: 'info', code };
    case 'queue_steering_source_unavailable':
    case 'queue_mutation_source_unavailable':
      return { text: t('loopx.original.queueSourceUnavailable'), tone: 'info', code };
    case 'queue_steering_attachments_unavailable':
      return { text: t('loopx.original.queueSteerImagesBlocked'), tone: 'info', code };
    case 'session_closed':
      return { text: t('loopx.original.queueSessionClosed'), tone: 'error', code };
    default:
      break;
  }
  // Never leak unrecognized raw snake_case protocol codes directly into the UI.
  if (!rawMessage || RAW_MACHINE_CODE_RE.test(rawMessage)) {
    return { text: t('loopx.original.queueActionFailed'), tone: 'error', code };
  }
  return { text: rawMessage, tone: 'error', code };
}

function QueueNotice({ notice, onDismiss }: { notice: OriginalQueueNotice; onDismiss?: () => void }) {
  return <div
    role={notice.tone === 'error' ? 'alert' : 'status'}
    className={`original-queue-notice is-${notice.tone}`}
    data-original-queue-notice="true"
    data-notice-tone={notice.tone}
    data-notice-code={notice.code ?? undefined}
  >
    <span className="original-queue-notice-icon" aria-hidden="true">
      {notice.tone === 'error' ? <IconAlertTriangle size={14} /> : <IconInfo size={14} />}
    </span>
    <span className="original-queue-notice-text">{notice.text}</span>
    {onDismiss && <button
      type="button"
      className="original-queue-notice-dismiss"
      data-queue-notice-dismiss="true"
      aria-label={t('common.close')}
      title={t('common.close')}
      onClick={onDismiss}
    >
      <IconClose size={13} />
    </button>}
  </div>;
}

/** The queue belongs to a session. Stopping the active turn must not abort edits on queued turns. */
export function useOriginalQueue({
  selected, active, token, canReply, activeTurn, steering, messages, onEdit,
}: {
  selected: OriginalConversation | null; active: boolean; token?: string; canReply: boolean;
  activeTurn: ManagerActiveTurn | null; steering?: { images: boolean }; messages: ManagerMessage[];
  onEdit: (turnId: string, text: string) => void;
}) {
  const turnId = activeTurn?.turnId;
  const [rows, setRows] = useState<OriginalQueuedTurn[]>([]);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<OriginalQueueNotice | null>(null);
  const sawActiveDuringNotice = useRef(false);
  const [cancelled, setCancelled] = useState<Set<string>>(new Set());
  const [promoted, setPromoted] = useState<Map<string, string>>(new Map());
  const [insertions, setInsertions] = useState<SteeringUpdate[]>([]);
  const mutation = useRef<AbortController>();
  const refresh = () => setRevision(n => n + 1);
  const turns = rows.filter(row => !cancelled.has(row.turnId) && !promoted.has(row.turnId));
  const latest = useRef({ turns, messages });
  latest.current = { turns, messages };
  const messageForTurn = (id: string) =>
    latest.current.messages.find(message => message.role === 'user' && message.turnId === id);
  const canSteer = Boolean(steering && activeTurn && ['starting', 'running'].includes(activeTurn.status));

  useLayoutEffect(() => {
    setRows([]);
    setNotice(null);
    sawActiveDuringNotice.current = false;
    setCancelled(new Set());
    setPromoted(new Map());
    setRevision(0);
  }, [selected?.sessionId, selected?.instance, token]);
  useLayoutEffect(() => {
    setInsertions([]);
  }, [selected?.sessionId, selected?.instance, token, turnId]);
  useLayoutEffect(() => {
    setBusy(null);
    return () => {
      mutation.current?.abort();
      mutation.current = undefined;
    };
  }, [selected?.sessionId, selected?.instance, active, canReply, token]);

  useEffect(() => {
    if (!selected || !active || (!turnId && !revision)) return;
    const controller = new AbortController();
    void readOriginalQueue(selected, token, controller.signal).then(snapshot => {
      if (!controller.signal.aborted) setRows(snapshot.turns);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      // Older Cores have no queue endpoint. Never drop the last verified rows on a transient error.
      if (cause instanceof OriginalConversationReadError && [404, 405, 501].includes(cause.status)) setRows([]);
    });
    return () => controller.abort();
  }, [selected, token, active, turnId, revision]);

  useEffect(() => {
    if (!notice) {
      sawActiveDuringNotice.current = false;
      return;
    }
    if (turnId) {
      sawActiveDuringNotice.current = true;
      return;
    }
    if (sawActiveDuringNotice.current && turns.length === 0) {
      setNotice(null);
    }
  }, [notice, turnId, turns.length]);

  function enqueue(id: string, input: ManagerMessage) {
    setNotice(null);
    setRows(previous => [...previous.filter(row => row.turnId !== id), {
      turnId: id, createdAt: input.createdAt, origin: 'web', preview: input.text.slice(0, 240),
      characterCount: input.text.length, attachmentCount: input.images?.length ?? 0,
      steering: null, inputRevision: 0, inputMutationAllowed: false, mutation: null,
    }]);
    refresh();
  }

  // A promoted input has distinct POST and SSE ingress ids. Core keeps its original queued id.
  function inserted(target: string, update: SteeringUpdate) {
    setNotice(null);
    const queued = update.queuedTurnId;
    if (queued) {
      setPromoted(prev => new Map(prev).set(queued, target));
      refresh();
    }
    setInsertions(previous => {
      const same = (row: SteeringUpdate) => row.turnId === target && Boolean(
        (queued && row.queuedTurnId === queued) || (update.id && row.id === update.id)
        || (update.messageId && row.messageId === update.messageId));
      const prior = previous.find(same);
      const next = { ...prior, ...update, turnId: target, messageId: update.messageId ?? prior?.messageId,
        message: prior && !update.clientIngressId ? prior.message : update.message };
      return prior ? previous.map(row => row === prior ? next : row) : [...previous, next];
    });
  }

  function observeSteer(target: string, payload: Record<string, unknown>) {
    const id = payload.client_ingress_id;
    if (typeof id !== 'string' || !id) return;
    const queued = typeof payload.queued_turn_id === 'string' ? payload.queued_turn_id : undefined;
    const stored = queued && messageForTurn(queued);
    const message = (typeof payload.message === 'string' && payload.message.trim())
      || (stored && stored.text) || latest.current.turns.find(row => row.turnId === queued)?.preview
      || t('loopx.original.steerSent');
    inserted(target, { id, message, queuedTurnId: queued,
      messageId: typeof payload.message_id === 'string' ? payload.message_id : undefined });
  }

  async function change(turn: OriginalQueuedTurn, action: 'edit' | 'cancel' | 'steer', text?: string) {
    if (!selected || !active || !canReply || mutation.current) return false;
    if (action === 'steer' ? !canSteer || (turn.attachmentCount > 0 && !steering?.images) : !turn.inputMutationAllowed) return false;
    const controller = new AbortController();
    const { signal } = controller;
    const id = turn.turnId;
    const operationId = randomUuid();
    mutation.current = controller;
    setBusy(id);
    setNotice(null);
    try {
      if (action === 'steer') {
        if (!turnId) return false;
        const stored = messageForTurn(id);
        const receipt = await steerOriginalQueuedTurn(selected, token, id, {
          targetTurnId: turnId, clientIngressId: operationId,
        }, signal);
        if (signal.aborted) return false;
        inserted(turnId, { id: operationId, clientIngressId: receipt.clientIngressId, messageId: receipt.messageId,
          message: stored?.text || turn.preview, images: stored?.images, queuedTurnId: id });
      } else {
        const result = await mutateOriginalQueuedTurn(selected, token, id, {
          operationId, action, expectedRevision: turn.inputRevision, message: text,
        }, signal);
        if (signal.aborted) return false;
        if (action === 'cancel') setCancelled(previous => new Set(previous).add(id));
        else if (text) {
          setRows(old => old.map(row => row.turnId === id ? { ...row, preview: text.slice(0, 240),
            characterCount: text.length, inputRevision: result.inputRevision, mutation: null } : row));
          onEdit(id, text);
        }
        refresh();
      }
      return true;
    } catch (cause) {
      if (!signal.aborted) {
        setNotice(resolveOriginalQueueNotice(cause, action));
        refresh();
      }
      return false;
    } finally {
      if (mutation.current === controller) {
        mutation.current = undefined;
        setBusy(null);
      }
    }
  }

  const queuedIds = new Set(turns.map(row => row.turnId));
  const visibleMessages = messages.filter(message => {
    const id = message.turnId;
    if (message.queueInputCancelled) return false;
    if (message.role !== 'user' || !id) return true;
    return !queuedIds.has(id) && !cancelled.has(id) && !(turnId && promoted.get(id) === turnId);
  });
  const liveSteered = insertions.filter(update => update.turnId === turnId && !messages.some(message =>
    message.role === 'user' && message.turnId === turnId && (message.id === update.messageId
      || message.clientIngressId === update.id || (update.clientIngressId && message.clientIngressId === update.clientIngressId))));
  const tray = (turns.length > 0 || notice) && <OriginalQueueTray
    key={JSON.stringify([selected?.goalId, selected?.agentId, selected?.sessionId, selected?.instance,
      active, canReply, token, loopxApiPath('')])}
    loadInput={(turn, signal) => {
      if (!selected || !active || !canReply) return Promise.reject(new Error('Conversation unavailable'));
      return readOriginalQueuedInput(selected, turn, token, signal);
    }}
    turns={turns} activeTurnId={turnId ?? null} steeringSupported={!!steering} canSteer={canSteer}
    steeringImages={!!steering?.images} busyTurnId={busy} notice={notice} onDismissNotice={() => setNotice(null)}
    readOnly={!canReply}
    messageForTurn={messageForTurn} onSteer={turn => { void change(turn, 'steer'); }}
    onEdit={(turn, text) => change(turn, 'edit', text)} onCancel={turn => { void change(turn, 'cancel'); }} />;
  return { refresh, tray, enqueue, inserted, observeSteer, visibleMessages, liveSteered, promoted };
}



/**
 * Persisted FIFO input waiting behind the active managed Loop turn. These rows
 * are deliberately not part of the delivered transcript until Core starts them.
 */
export function OriginalQueueTray({
  turns,
  activeTurnId,
  steeringSupported,
  canSteer,
  steeringImages,
  busyTurnId,
  notice,
  onDismissNotice,
  readOnly = false,
  messageForTurn,
  loadInput,
  onSteer,
  onEdit,
  onCancel,
}: {
  turns: OriginalQueuedTurn[];
  activeTurnId: string | null;
  steeringSupported: boolean;
  canSteer: boolean;
  steeringImages: boolean;
  busyTurnId: string | null;
  notice: OriginalQueueNotice | null;
  onDismissNotice?: () => void;
  readOnly?: boolean;
  messageForTurn: (turnId: string) => ManagerMessage | undefined;
  loadInput: (turn: OriginalQueuedTurn, signal: AbortSignal) => Promise<string>;
  onSteer: (turn: OriginalQueuedTurn) => void;
  onEdit: (turn: OriginalQueuedTurn, text: string) => Promise<boolean>;
  onCancel: (turn: OriginalQueuedTurn) => void;
}) {
  const [open, setOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [editingTurn, setEditingTurn] = useState<OriginalQueuedTurn | null>(null);
  const [loadError, setLoadError] = useState(false);
  const inputRead = useRef<AbortController>();
  const latestTurns = useRef(turns);
  latestTurns.current = turns;
  const cancelEdit = () => { inputRead.current?.abort(); setEditingId(null); setEditingTurn(null); };
  useEffect(() => () => inputRead.current?.abort(), []);
  const [saving, setSaving] = useState(false);
  const collapsible = turns.length > 1;
  const expanded = !collapsible || open;
  const nextPreview = turns[0] ? (messageForTurn(turns[0].turnId)?.text || turns[0].preview) : '';

  useEffect(() => {
    if (turns.length <= 1) setOpen(false);
    if (editingId && !turns.some(turn => turn.turnId === editingId)) cancelEdit();
  }, [turns, editingId]);

  if (!turns.length) return notice ? <QueueNotice notice={notice} onDismiss={onDismissNotice} /> : null;

  const startEdit = async (turn: OriginalQueuedTurn) => {
    if (readOnly || !turn.inputMutationAllowed) return;
    inputRead.current?.abort();
    const controller = new AbortController();
    inputRead.current = controller;
    setDraft('');
    setEditingTurn(null);
    setLoadError(false);
    setEditingId(turn.turnId);
    try {
      const text = await loadInput(turn, controller.signal);
      if (controller.signal.aborted) return;
      const current = latestTurns.current.find(row => row.turnId === turn.turnId);
      if (!current?.inputMutationAllowed || current.inputRevision !== turn.inputRevision) throw new Error('Input changed');
      setDraft(text);
      setEditingTurn(turn);
    } catch {
      if (!controller.signal.aborted) setLoadError(true);
    }
  };

  const saveEdit = async (turn: OriginalQueuedTurn) => {
    const text = draft.trim();
    if (!text || !editingTurn || editingTurn.turnId !== turn.turnId || saving || busyTurnId || readOnly) return;
    setSaving(true);
    try {
      if (await onEdit(editingTurn, text)) cancelEdit();
    } finally {
      setSaving(false);
    }
  };

  return <div className={`queue original-queue-tray${collapsible && open ? ' queue-expanded' : ''}`}
    aria-label={t('composer.queued')} aria-live="polite" data-original-queue="true"
    data-queued-count={turns.length}>
    {collapsible && <button type="button" className="queue-summary" data-queue-summary="true"
      aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <span className="queue-summary-count">{t('composer.queueCount', turns.length)}</span>
      {!open && nextPreview && <span className="queue-text queue-summary-preview" title={nextPreview}>{nextPreview}</span>}
      <IconChevron size={14} open={open} />
    </button>}
    {expanded && turns.map(turn => {
      const busy = Boolean(busyTurnId) || saving;
      const editing = editingId === turn.turnId;
      const imagesBlocked = turn.attachmentCount > 0 && !steeringImages;
      const insertDisabled = busy || !canSteer || imagesBlocked;
      const insertTitle = imagesBlocked
        ? t('loopx.original.queueSteerImagesBlocked')
        : !canSteer ? t('loopx.original.queueSteerUnavailable') : t('loopx.original.steerQueuedNow');
      return <div className={`queue-entry${editing ? ' editing' : ''}`} key={turn.turnId}
        data-queue-turn={turn.turnId}>
        <div className="queue-item" data-queue-item={turn.turnId}>
          <span className="queue-badge">{t('composer.queue')}</span>
          {editing
            ? <textarea className="queue-text queue-edit-input" data-queue-edit-input="true"
                aria-label={t('composer.edit')} value={draft} autoFocus
                readOnly={!editingTurn || saving} aria-busy={!editingTurn && !loadError}
                placeholder={!editingTurn && !loadError ? t('common.loading') : undefined}
                onChange={event => { if (editingTurn && !saving) setDraft(event.target.value); }}
                onKeyDown={event => {
                  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                    event.preventDefault();
                    void saveEdit(turn);
                  }
                  if (event.key === 'Escape') {
                    event.preventDefault();
                    cancelEdit();
                  }
                }} />
            : <span className="queue-text" title={messageForTurn(turn.turnId)?.text || turn.preview}>
                {messageForTurn(turn.turnId)?.text || turn.preview}
              </span>}
          {turn.attachmentCount > 0 && <span className="queue-attachments"
            title={t('loopx.original.queueAttachmentCount', turn.attachmentCount)}>
            {t('loopx.original.queueAttachmentCount', turn.attachmentCount)}
          </span>}
          <span className="queue-actions">
            {editing ? <>
              <button type="button" className="queue-now queue-save" data-queue-save="true"
                disabled={!editingTurn || !draft.trim() || busy} onClick={() => void saveEdit(turn)}>
                {t('actions.save')}
              </button>
              <button type="button" className="queue-remove" data-queue-edit-cancel="true"
                aria-label={t('common.cancel')} title={t('common.cancel')}
                disabled={busy} onClick={cancelEdit}>
                <IconClose size={15} />
              </button>
            </> : <>
              {!readOnly && steeringSupported && activeTurnId && <button type="button" className="queue-now"
                data-queue-now="true" data-turn-id={turn.turnId}
                title={insertTitle} aria-label={t('loopx.original.steerQueuedNow')}
                disabled={insertDisabled} onClick={() => onSteer(turn)}>
                {t('loopx.original.steerQueuedNow')}
              </button>}
              {!readOnly && turn.inputMutationAllowed && <button type="button" className="queue-remove queue-edit"
                data-queue-edit="true" aria-label={t('composer.edit')} title={t('composer.edit')}
                disabled={busy} onClick={() => void startEdit(turn)}>
                <IconEdit size={15} />
              </button>}
              {!readOnly && turn.inputMutationAllowed && <button type="button" className="queue-remove"
                data-queue-cancel="true" aria-label={t('composer.cancelQueued')}
                title={t('composer.cancelQueued')} disabled={busy}
                onClick={() => onCancel(turn)}>
                <IconClose size={15} />
              </button>}
            </>}
          </span>
        </div>
        {editing && loadError && <QueueNotice notice={{ text: t('loopx.original.queueInputUnavailable'), tone: 'error', code: null }} />}
      </div>;
    })}
    {activeTurnId && !steeringSupported && !readOnly && <p className="queue-strict-note" data-queue-strict-fifo="true">
      {t('loopx.original.queueStrictFifo')}
    </p>}
    {notice && <QueueNotice notice={notice} onDismiss={onDismissNotice} />}
  </div>;
}
