import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { ManagerActiveTurn, ManagerMessage } from '../loopx/manager';
import { IconChevron, IconClose, IconEdit, IconGrip } from './icons';
import { randomUuid } from '../random-id';
import { mutateOriginalQueuedTurn, readOriginalQueue, readOriginalQueuedInput, reorderOriginalQueuedTurns, steerOriginalQueuedTurn,
  OriginalConversationReadError, OriginalQueueMutationError,
  type OriginalConversation, type OriginalQueuedTurn } from '../loopx/original-conversations';
import { loopxApiPath } from '../loopx/host-url';
import type { SteeringUpdate } from './OriginalConversationComposer';
import { applyQueueOrder, useQueueDragReorder } from './queue-reorder';

const QUEUE_ERROR_KEYS = {
  queue_mutation_source_unavailable: 'loopx.original.queueErrorSourceUnavailable',
  queue_steering_source_unavailable: 'loopx.original.queueErrorSteerSourceUnavailable',
  queue_turn_already_started: 'loopx.original.queueErrorAlreadyStarted',
  queue_input_revision_conflict: 'loopx.original.queueErrorRevisionConflict',
  queue_mutation_in_progress: 'loopx.original.queueErrorMutationInProgress',
  queue_steering_in_progress: 'loopx.original.queueErrorSteeringInProgress',
  queue_mutation_identity_conflict: 'loopx.original.queueErrorIdentityConflict',
  queue_steering_attachments_unavailable: 'loopx.original.queueSteerImagesBlocked',
  queue_steering_receipt_conflict: 'loopx.original.queueActionFailed',
  live_steering_turn_mismatch: 'loopx.original.queueSteerUnavailable',
  live_steering_session_not_attached: 'loopx.original.queueSteerUnavailable',
  live_steering_delivery_unresolved: 'loopx.original.queueActionFailed',
  session_closed: 'loopx.original.queueErrorSessionClosed',
} as const;

const SNAKE_CODE_RE = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/;

const SUPPORTS_FIELD_SIZING =
  typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('field-sizing', 'content');

export function formatQueueMutationError(cause: unknown): string {
  if (cause instanceof OriginalQueueMutationError) {
    const rawCode = cause.errorCode?.trim();
    const rawMessage = cause.message.trim();
    if (rawCode && Object.hasOwn(QUEUE_ERROR_KEYS, rawCode)) {
      return t(QUEUE_ERROR_KEYS[rawCode as keyof typeof QUEUE_ERROR_KEYS]);
    }
    if (rawMessage && Object.hasOwn(QUEUE_ERROR_KEYS, rawMessage)) {
      return t(QUEUE_ERROR_KEYS[rawMessage as keyof typeof QUEUE_ERROR_KEYS]);
    }
    if (rawMessage && !SNAKE_CODE_RE.test(rawMessage)) return rawMessage;
    return t('loopx.original.queueActionFailed');
  }
  if (cause instanceof Error) {
    const rawMessage = cause.message.trim();
    if (rawMessage && Object.hasOwn(QUEUE_ERROR_KEYS, rawMessage)) {
      return t(QUEUE_ERROR_KEYS[rawMessage as keyof typeof QUEUE_ERROR_KEYS]);
    }
    if (rawMessage && !SNAKE_CODE_RE.test(rawMessage)) return rawMessage;
  }
  return t('loopx.original.queueActionFailed');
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
  const [error, setError] = useState<string | null>(null);
  const [cancelled, setCancelled] = useState<Set<string>>(new Set());
  const [promoted, setPromoted] = useState<Map<string, string>>(new Map());
  const [insertions, setInsertions] = useState<SteeringUpdate[]>([]);
  const mutation = useRef<AbortController>();
  const reload = () => setRevision(n => n + 1);
  const clearError = () => setError(null);
  const refresh = () => {
    setError(null);
    setRevision(n => n + 1);
  };
  // A slow or failed FIFO read cannot put an already claimed input back
  // behind itself. Unlike cancellation, claiming keeps the prompt in history.
  const [departed, setDeparted] = useState<Set<string>>(new Set());
  const turns = rows.filter(row => row.turnId !== turnId && !departed.has(row.turnId)
    && !cancelled.has(row.turnId) && !promoted.has(row.turnId));
  const latest = useRef({ turns, messages });
  latest.current = { turns, messages };
  const messageForTurn = (id: string) =>
    latest.current.messages.find(message => message.role === 'user' && message.turnId === id);
  const canSteer = Boolean(steering && activeTurn && ['starting', 'running'].includes(activeTurn.status));

  useLayoutEffect(() => {
    setRows([]);
    setError(null);
    setCancelled(new Set());
    setDeparted(new Set());
    setPromoted(new Map());
    setRevision(0);
  }, [selected?.sessionId, selected?.instance, token]);
  useLayoutEffect(() => {
    setInsertions([]);
    if (turnId) setRows(previous => previous.filter(row => row.turnId !== turnId));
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
      if (!controller.signal.aborted) {
        setRows(snapshot.turns.filter(row => row.turnId !== snapshot.activeTurnId && row.turnId !== turnId));
      }
    }).catch(cause => {
      if (controller.signal.aborted) return;
      // Older Cores have no queue endpoint. Never drop the last verified rows on a transient error.
      if (cause instanceof OriginalConversationReadError && [404, 405, 501].includes(cause.status)) setRows([]);
    });
    return () => controller.abort();
  }, [selected, token, active, turnId, revision]);

  function enqueue(id: string, input: ManagerMessage) {
    setRows(previous => [...previous.filter(row => row.turnId !== id), {
      turnId: id, createdAt: input.createdAt, origin: 'web', preview: input.text.slice(0, 240),
      characterCount: input.text.length, attachmentCount: input.images?.length ?? 0,
      steering: null, inputRevision: 0, inputMutationAllowed: false, mutation: null,
    }]);
    reload();
  }

  // A promoted input has distinct POST and SSE ingress ids. Core keeps its original queued id.
  function inserted(target: string, update: SteeringUpdate) {
    const queued = update.queuedTurnId;
    if (queued) {
      setPromoted(prev => new Map(prev).set(queued, target));
      reload();
    }
    setInsertions(previous => {
      const same = (row: SteeringUpdate) => row.turnId === target && Boolean(
        (queued && row.queuedTurnId === queued)
        || (update.id && (row.id === update.id || row.clientIngressId === update.id))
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
    const hasStoredMedia = Boolean(stored && (stored.images?.length || stored.hasAttachments));
    const message = (typeof payload.message === 'string' && payload.message.trim())
      || (stored && stored.text) || latest.current.turns.find(row => row.turnId === queued)?.preview
      || (hasStoredMedia ? '' : t('loopx.original.steerSent'));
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
    setError(null);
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
        reload();
      }
      return true;
    } catch (cause) {
      if (!signal.aborted) {
        if (cause instanceof OriginalQueueMutationError && cause.errorCode === 'queue_turn_already_started') {
          setDeparted(previous => new Set(previous).add(id));
        } else {
          setError(formatQueueMutationError(cause));
        }
        reload();
      }
      return false;
    } finally {
      if (mutation.current === controller) {
        mutation.current = undefined;
        setBusy(null);
      }
    }
  }

  async function reorder(nextTurnIds: string[]) {
    if (!selected || !active || !canReply || mutation.current || nextTurnIds.length < 2) return false;
    const controller = new AbortController();
    const { signal } = controller;
    mutation.current = controller;
    setBusy(nextTurnIds[0]);
    setError(null);
    try {
      const confirmed = await reorderOriginalQueuedTurns(selected, token, nextTurnIds, signal);
      if (signal.aborted) return false;
      setRows((previous) => applyQueueOrder(previous, (row) => row.turnId, confirmed));
      reload();
      return true;
    } catch (cause) {
      if (!signal.aborted) {
        setError(formatQueueMutationError(cause));
        reload();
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
  const tray = (turns.length > 0 || error) && <OriginalQueueTray
    key={JSON.stringify([selected?.goalId, selected?.agentId, selected?.sessionId, selected?.instance,
      active, canReply, token, loopxApiPath('')])}
    loadInput={(turn, signal) => {
      if (!selected || !active || !canReply) return Promise.reject(new Error('Conversation unavailable'));
      return readOriginalQueuedInput(selected, turn, token, signal);
    }}
    turns={turns} activeTurnId={turnId ?? null} steeringSupported={!!steering} canSteer={canSteer}
    steeringImages={!!steering?.images} busyTurnId={busy} error={error} readOnly={!canReply}
    messageForTurn={messageForTurn} onSteer={turn => { void change(turn, 'steer'); }}
    onEdit={(turn, text) => change(turn, 'edit', text)} onCancel={turn => { void change(turn, 'cancel'); }}
    onReorder={reorder} onClearError={clearError} />;
  return { refresh, reload, tray, count: turns.length, enqueue, inserted, observeSteer, visibleMessages, liveSteered, insertions, promoted };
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
  error,
  readOnly = false,
  messageForTurn,
  loadInput,
  onSteer,
  onEdit,
  onCancel,
  onReorder,
  onClearError,
}: {
  turns: OriginalQueuedTurn[];
  activeTurnId: string | null;
  steeringSupported: boolean;
  canSteer: boolean;
  steeringImages: boolean;
  busyTurnId: string | null;
  error: string | null;
  readOnly?: boolean;
  messageForTurn: (turnId: string) => ManagerMessage | undefined;
  loadInput: (turn: OriginalQueuedTurn, signal: AbortSignal) => Promise<string>;
  onSteer: (turn: OriginalQueuedTurn) => void;
  onEdit: (turn: OriginalQueuedTurn, text: string) => Promise<boolean>;
  onCancel: (turn: OriginalQueuedTurn) => void;
  onReorder?: (turnIds: string[]) => Promise<boolean>;
  onClearError?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [editingTurn, setEditingTurn] = useState<OriginalQueuedTurn | null>(null);
  const [loadError, setLoadError] = useState(false);
  const inputRead = useRef<AbortController>();
  const editInputRef = useRef<HTMLTextAreaElement>(null);
  const latestTurns = useRef(turns);
  latestTurns.current = turns;
  const cancelEdit = () => { inputRead.current?.abort(); setEditingId(null); setEditingTurn(null); setLoadError(false); };
  const dismissEdit = () => { cancelEdit(); onClearError?.(); };
  useEffect(() => () => inputRead.current?.abort(), []);
  const [saving, setSaving] = useState(false);
  const canReorder = Boolean(!readOnly && onReorder && turns.length > 1 && turns.every((turn) => turn.origin === 'web'));
  const drag = useQueueDragReorder({
    ids: turns.map((turn) => turn.turnId),
    enabled: canReorder && !editingId && !busyTurnId && !saving,
    onReorder,
  });
  const orderedTurns = applyQueueOrder(turns, (turn) => turn.turnId, drag.pendingOrder);
  const collapsible = orderedTurns.length > 1;
  const expanded = !collapsible || open;
  const nextPreview = orderedTurns[0] ? (messageForTurn(orderedTurns[0].turnId)?.text || orderedTurns[0].preview) : '';

  useEffect(() => {
    if (turns.length <= 1) setOpen(false);
    if (editingId) {
      const current = turns.find(turn => turn.turnId === editingId);
      if (!current || !current.inputMutationAllowed) cancelEdit();
    }
  }, [turns, editingId]);

  useLayoutEffect(() => {
    const el = editInputRef.current;
    if (!el || SUPPORTS_FIELD_SIZING) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [editingId, draft, expanded]);

  if (!turns.length) return error ? <p role="alert" className="goal-failure original-queue-error">{error}</p> : null;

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
    {expanded && orderedTurns.map((turn, index) => {
      const busy = Boolean(busyTurnId) || saving;
      const editing = editingId === turn.turnId;
      const imagesBlocked = turn.attachmentCount > 0 && !steeringImages;
      const insertDisabled = busy || !canSteer || imagesBlocked;
      const insertTitle = imagesBlocked
        ? t('loopx.original.queueSteerImagesBlocked')
        : !canSteer ? t('loopx.original.queueSteerUnavailable') : t('loopx.original.steerQueuedNow');
      const isDragging = drag.draggingId === turn.turnId;
      const dropBefore = drag.dropTarget?.beforeId === turn.turnId;
      const dropAfter = drag.dropTarget !== null && drag.dropTarget.beforeId === null && index === orderedTurns.length - 1;
      return <div
        className={`queue-entry${editing ? ' editing' : ''}${isDragging ? ' dragging' : ''}${dropBefore ? ' drop-before' : ''}${dropAfter ? ' drop-after' : ''}`}
        key={turn.turnId} data-queue-turn={turn.turnId} data-queue-drag-id={turn.turnId}>
        <div className="queue-item" data-queue-item={turn.turnId}>
          {canReorder && !editing && (
            <button
              type="button"
              className="queue-grip"
              data-queue-grip={turn.turnId}
              aria-label={t('composer.dragQueued')}
              title={t('composer.dragQueued')}
              disabled={busy || Boolean(editingId)}
              onPointerDown={(event) => drag.startDrag(event, turn.turnId)}
              onKeyDown={(event) => drag.onKeyDown(event, turn.turnId)}
            >
              <IconGrip size={14} />
            </button>
          )}
          <span className="queue-badge">{t('composer.queue')}</span>
          {editing
            ? <textarea ref={editInputRef} className="queue-edit-input" data-queue-edit-input="true"
                rows={2}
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
                    dismissEdit();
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
                disabled={busy} onClick={dismissEdit}>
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
        {editing && loadError && <p role="alert" className="goal-failure original-queue-error">
          {t('loopx.original.queueInputUnavailable')}
        </p>}
      </div>;
    })}
    {activeTurnId && !steeringSupported && !readOnly && !canReorder && <p className="queue-strict-note" data-queue-strict-fifo="true">
      {t('loopx.original.queueStrictFifo')}
    </p>}
    {error && <p role="alert" className="goal-failure original-queue-error">{error}</p>}
  </div>;
}
