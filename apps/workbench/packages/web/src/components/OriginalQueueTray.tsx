import { useEffect, useState } from 'react';
import { t } from '../i18n';
import { useIsNarrow } from '../hooks';
import type { ManagerMessage } from '../loopx/manager';
import type { OriginalQueuedTurn } from '../loopx/original-conversations';
import { IconChevron, IconClose, IconEdit } from './icons';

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
  error: string | null;
  readOnly?: boolean;
  messageForTurn: (turnId: string) => ManagerMessage | undefined;
  onSteer: (turn: OriginalQueuedTurn) => void;
  onEdit: (turn: OriginalQueuedTurn, text: string) => Promise<boolean>;
  onCancel: (turn: OriginalQueuedTurn) => void;
}) {
  const narrow = useIsNarrow();
  const [open, setOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const collapsible = narrow && turns.length > 1;
  const expanded = !collapsible || open;

  useEffect(() => {
    if (turns.length <= 1) setOpen(false);
    if (editingId && !turns.some(turn => turn.turnId === editingId)) setEditingId(null);
  }, [turns, editingId]);

  if (!turns.length) return error ? <p role="alert" className="goal-failure original-queue-error">{error}</p> : null;

  const startEdit = (turn: OriginalQueuedTurn) => {
    const stored = messageForTurn(turn.turnId);
    setDraft(stored?.text || turn.preview);
    setEditingId(turn.turnId);
  };

  const saveEdit = async (turn: OriginalQueuedTurn) => {
    const text = draft.trim();
    if (!text || saving || busyTurnId) return;
    setSaving(true);
    try {
      if (await onEdit(turn, text)) setEditingId(null);
    } finally {
      setSaving(false);
    }
  };

  return <div className={`queue original-queue-tray${collapsible && open ? ' queue-expanded' : ''}`}
    aria-label={t('composer.queued')} aria-live="polite" data-original-queue="true"
    data-queued-count={turns.length}>
    {collapsible && <button type="button" className="queue-summary" data-queue-summary="true"
      aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <span className="queue-text">{t('composer.queueCount', turns.length)}</span>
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
                onChange={event => setDraft(event.target.value)}
                onKeyDown={event => {
                  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                    event.preventDefault();
                    void saveEdit(turn);
                  }
                  if (event.key === 'Escape') {
                    event.preventDefault();
                    setEditingId(null);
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
                disabled={!draft.trim() || busy} onClick={() => void saveEdit(turn)}>
                {t('actions.save')}
              </button>
              <button type="button" className="queue-remove" data-queue-edit-cancel="true"
                aria-label={t('common.cancel')} title={t('common.cancel')}
                disabled={busy} onClick={() => setEditingId(null)}>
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
                disabled={busy} onClick={() => startEdit(turn)}>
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
      </div>;
    })}
    {activeTurnId && !steeringSupported && !readOnly && <p className="queue-strict-note" data-queue-strict-fifo="true">
      {t('loopx.original.queueStrictFifo')}
    </p>}
    {error && <p role="alert" className="goal-failure original-queue-error">{error}</p>}
  </div>;
}
