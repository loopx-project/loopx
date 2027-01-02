import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { formatDateTime, t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { copyText } from '../clipboard';
import {
  fetchTaskConversation,
  sendTaskConversationFollowUp,
  TodoApiError,
  taskAccessDenied,
  type TaskConversationSnapshot,
  type TaskSessionOpenTarget,
} from '../loopx/tasks';
import { EntityMarkdown } from './EntityMarkdown';
import { IconCheck, IconClose, IconCopy, IconSend } from './icons';

/** A focused read/follow-up surface for one Core-owned `task.<todo_id>` Session. */
const newClientTurnId = () => globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;

/** Reuse ids only for identical text whose outcome is still uncertain. */
export function createFollowUpTurnIds(randomId: () => string = newClientTurnId) {
  const pending = new Map<string, string>();
  return {
    forText(text: string) {
      const existing = pending.get(text);
      if (existing) return existing;
      const id = randomId();
      pending.set(text, id);
      return id;
    },
    accepted(text: string) { pending.delete(text); },
  };
}

function TaskMessageMeta({ text, createdAt }: { text: string; createdAt: string | null }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(timer);
  }, [copied]);
  const validTime = createdAt && Number.isFinite(Date.parse(createdAt));
  return <div className="goal-task-message-meta">
    <button type="button" className="quiet-btn goal-task-copy" aria-label={t('view.copyAnswer')}
      title={copied ? t('common.copied') : t('view.copyAnswer')}
      onClick={async () => setCopied(await copyText(text))}>
      {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
    </button>
    {validTime ? <time dateTime={createdAt}>{formatDateTime(createdAt, { hour: '2-digit', minute: '2-digit' })}</time> : null}
  </div>;
}

interface ConversationProps {
  token: string | undefined;
  target: TaskSessionOpenTarget;
  readOnly?: boolean;
  onClose: () => void;
}

export function GoalTaskConversation(props: ConversationProps) {
  const { token, target } = props;
  // Keep credentials out of React keys. A new viewer must not inherit drafts,
  // pending follow-up ids or the previous viewer's conversation.
  const [viewer, setViewer] = useState({ token, epoch: 0 });
  if (viewer.token !== token) setViewer({ token, epoch: viewer.epoch + 1 });
  const key = JSON.stringify([viewer.epoch, target.goalId, target.todoId, target.sessionId]);
  return <ConversationDialog key={key} {...props} />;
}

function ConversationDialog({ token, target, readOnly = false, onClose }: ConversationProps) {
  const hostId = useRef(getLoopxHostId()).current;
  const [sendDenied, setSendDenied] = useState<string | null>(null);
  const [readback, setSnapshot] = useState<TaskConversationSnapshot | null>(null);
  const snapshot = sendDenied ? null : readback;
  const messages = snapshot?.messages;
  const activeTurnId = snapshot?.session.activeTurnId;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const issue = sendDenied ?? error;
  const stale = issue !== null;
  const canSend = !readOnly && !!snapshot && !stale && !loading;
  const [draft, setDraft] = useState('');
  const draftRevision = useRef(0);
  const [sending, setSending] = useState(false);
  const retryFocus = useRef(false);
  const [revision, setRevision] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const stickToBottom = useRef(true);
  // Replaying the same text after an uncertain failure reuses its id; edited text
  // gets a different id, so Core dedup cannot swallow the new message.
  const pendingTurnIds = useRef(createFollowUpTurnIds());
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const initialFocus = textareaRef.current ?? boxRef.current?.querySelector?.('button');
    initialFocus?.focus?.({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== 'Tab' || !boxRef.current) return;
      const items = [...boxRef.current.querySelectorAll<HTMLElement>('button:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])')]
        .filter(node => node.getClientRects().length > 0);
      if (!items.length) return;
      const first = items[0]!;
      const last = items.at(-1)!;
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      previous?.focus?.({ preventScroll: true });
    };
  }, []);

  useEffect(() => {
    if (sendDenied) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;
    const load = async () => {
      controller?.abort();
      controller = new AbortController();
      if (getLoopxHostId() !== hostId) {
        if (alive) {
          setSnapshot(null);
          setLoading(false);
          setError(t('loopx.tasks.create.scopeChanged'));
        }
        return;
      }
      try {
        const snapshot = await fetchTaskConversation(token, target, { signal: controller.signal, hostId });
        if (!alive || controller.signal.aborted) return;
        if (getLoopxHostId() !== hostId) throw new TodoApiError(409, 'host_changed', 'Host changed');
        setSnapshot(snapshot);
        setError(null);
        setLoading(false);
        timer = setTimeout(load, snapshot.session.activeTurnId ? 2500 : 7000);
      } catch (cause) {
        if (!alive || controller.signal.aborted) return;
        setLoading(false);
        const api = cause instanceof TodoApiError ? cause : null;
        const hostChanged = getLoopxHostId() !== hostId || api?.code === 'host_changed';
        const unavailable = api?.code === 'wrong_task_session' || api?.code === 'bad_task_session'
          || api?.status === 404 || api?.status === 410;
        const denied = taskAccessDenied(cause);
        if (denied || unavailable || hostChanged) setSnapshot(null);
        setError(hostChanged ? t('loopx.tasks.create.scopeChanged')
          : denied ? t('loopx.taskConversation.restricted')
          : unavailable ? t('loopx.taskConversation.unavailable')
          : t('loopx.taskConversation.loadFailed'));
        if (hostChanged) return;
        timer = setTimeout(load, 12_000);
      }
    };
    void load();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      controller?.abort();
    };
  }, [token, target.goalId, target.todoId, target.sessionId, hostId, revision, sendDenied]);

  useEffect(() => {
    const box = scrollRef.current;
    if (box && stickToBottom.current) box.scrollTop = box.scrollHeight;
  }, [messages, activeTurnId]);

  useEffect(() => {
    if (retryFocus.current && !loading) {
      retryFocus.current = false;
      const focus = textareaRef.current ?? boxRef.current?.querySelector?.('button');
      focus?.focus?.({ preventScroll: true });
    }
  }, [loading]);

  const submit = async () => {
    const text = draft.trim();
    if (!canSend || !text || sending || getLoopxHostId() !== hostId) return;
    const submittedRevision = draftRevision.current;
    setSending(true);
    setSendError(null);
    const clientTurnId = pendingTurnIds.current.forText(text);
    try {
      await sendTaskConversationFollowUp(token, target, text, {
        hostId,
        clientTurnId,
      });
      pendingTurnIds.current.accepted(text);
      // The composer stays editable while the Turn is being admitted. Never erase
      // a newer draft B merely because the delayed acknowledgement belongs to A.
      if (draftRevision.current === submittedRevision) setDraft('');
      setRevision(value => value + 1);
    } catch (cause) {
      if (taskAccessDenied(cause) || (cause instanceof TodoApiError && cause.code === 'host_changed')) {
        setSnapshot(null);
        setSendDenied(taskAccessDenied(cause) ? t('loopx.taskConversation.sendRestricted') : t('loopx.tasks.create.scopeChanged'));
      } else {
        setSendError(t('loopx.taskConversation.sendFailed'));
      }
    } finally {
      setSending(false);
    }
  };

  const dialog = <div className="dialog-scrim goal-task-dialog-scrim" onMouseDown={event => {
    if (event.target === event.currentTarget) onClose();
  }}>
    <section ref={boxRef} className="goal-task-dialog" role="dialog" aria-modal="true" aria-labelledby="goal-task-dialog-title">
      <header className="goal-task-dialog-head">
        <div className="goal-task-dialog-heading">
          <h2 id="goal-task-dialog-title">{target.title || t('loopx.taskConversation.title')}</h2>
          {snapshot && <div className="goal-task-dialog-state">
            <bdi>{snapshot.session.agentId ?? t('common.unknown')}</bdi>
            <span className="goal-task-state-separator" aria-hidden="true">·</span>
            <span className={`sidebar-ws-dot ${activeTurnId && !stale ? 'is-running is-live' : 'is-idle'}`} aria-hidden="true" />
            <span>{stale ? t('loopx.dispatch.staleShort') : activeTurnId ? t('status.running') : t('loopx.tasks.session.open')}</span>
          </div>}
        </div>
        <button type="button" className="icon-btn" aria-label={t('common.close')} onClick={onClose}><IconClose size={17} /></button>
      </header>
      <div ref={scrollRef} className="goal-task-dialog-messages" onScroll={event => {
        const box = event.currentTarget;
        stickToBottom.current = box.scrollHeight - box.scrollTop - box.clientHeight <= 24;
      }}>
        {loading && !messages?.length ? <p className="goal-task-dialog-empty" role="status">{t('common.loading')}</p> : null}
        {!loading && !snapshot && issue ? (
          <div className="goal-task-dialog-empty goal-task-read-error">
            <p role="alert">{issue}</p>
            {!sendDenied && getLoopxHostId() === hostId && (
              <button type="button" className="goal-task-btn" onClick={() => {
                retryFocus.current = true;
                setLoading(true);
                setRevision(value => value + 1);
              }}>{t('common.retry')}</button>
            )}
          </div>
        ) : null}
        {!loading && !stale && !messages?.length ? <p className="goal-task-dialog-empty">{t('loopx.taskConversation.empty')}</p> : null}
        {messages?.map(message => <article key={message.id} className={`goal-task-message is-${message.role}`}>
          {message.role === 'user'
            ? <p>{message.text}</p>
            : message.role === 'error'
              ? <p className="goal-failure">{message.text}</p>
              : <>
                  <EntityMarkdown className="markdown goal-task-markdown" text={message.text} />
                  <TaskMessageMeta text={message.text} createdAt={message.createdAt} />
                </>}
        </article>)}
        {activeTurnId && !stale ? <div className="goal-task-running" role="status">
          <span className="goal-task-running-dot" aria-hidden="true" />
          {t('status.running')}
        </div> : null}
      </div>
      {snapshot && error ? <p role="alert" className="goal-failure goal-task-dialog-error">{error}</p> : null}
      {sendError ? <p role="alert" className="goal-failure goal-task-dialog-error">{sendError}</p> : null}
      {readOnly ? <footer className="goal-task-dialog-composer">
        <span className="goal-task-dialog-queue">{t('loopx.taskConversation.readOnly')}</span>
      </footer> : <footer className="goal-task-dialog-composer">
        {activeTurnId && !stale ? <span className="goal-task-dialog-queue">{t('loopx.taskConversation.queueHint')}</span> : null}
        <div className="goal-task-dialog-input">
          <textarea
            ref={textareaRef}
            rows={1}
            value={draft}
            placeholder={t('loopx.taskConversation.placeholder')}
            aria-label={t('loopx.taskConversation.placeholder')}
            onChange={event => { draftRevision.current++; setDraft(event.target.value); setSendError(null); }}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void submit();
              }
            }}
          />
          <button type="button" className="send-btn" disabled={!canSend || !draft.trim() || sending} onClick={() => void submit()}
            aria-label={t('loopx.taskConversation.send')} title={t('loopx.taskConversation.send')}>
            <IconSend size={16} />
          </button>
        </div>
      </footer>}
    </section>
  </div>;
  return typeof document === 'undefined' ? null : createPortal(dialog, document.body);
}
