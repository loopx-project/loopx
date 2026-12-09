import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { originalHistory, type OriginalConversation } from '../loopx/original-conversations';
import { sendManagerTurn, streamManagerEvents, type ManagerMessage } from '../loopx/manager';
import { loopxApiPath } from '../loopx/host-url';

type Attempt = { message: string; id: string; turnId?: string };

export function OriginalConversationComposer({ target, token, onHistory }: {
  target: OriginalConversation; token?: string; onHistory: (history: ManagerMessage[]) => void;
}) {
  const storageKey = JSON.stringify(['loopx.original.send', target.goalId, target.instance, target.agentId, target.sessionId]);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const pending = useRef<Attempt | null>(null);
  const [storageFailed, setStorageFailed] = useState(false);

  useEffect(() => {
    try {
      const raw = sessionStorage.getItem(storageKey);
      if (raw) {
        const saved: Attempt = JSON.parse(raw);
        if (!saved || typeof saved.message !== 'string' || !saved.id || typeof saved.id !== 'string'
          || (saved.turnId !== undefined && typeof saved.turnId !== 'string')) throw new Error('Invalid saved turn');
        pending.current = saved;
        setDraft(saved.message);
        setAccepted(Boolean(saved.turnId));
      }
    } catch { setStorageFailed(true); }
    return () => controller.current?.abort();
  }, [storageKey]);

  async function submit() {
    const message = draft.trim();
    if (!message || controller.current || storageFailed) return;
    const action = new AbortController();
    controller.current = action;
    setBusy(true);
    setError(false);
    try {
      await originalHistory(target, token, action.signal);
      const attempt = pending.current?.message === message ? pending.current : { message, id: crypto.randomUUID() };
      pending.current = attempt;
      sessionStorage.setItem(storageKey, JSON.stringify(attempt));
      const streamPath = (turnId: string) =>
        loopxApiPath('/api/loopx/api/chat/sessions/' + encodeURIComponent(target.sessionId) + '/turns/' + encodeURIComponent(turnId) + '/events');
      if (!attempt.turnId) {
        const ack = await sendManagerTurn(token, target.sessionId, message, attempt.id, action.signal);
        if (ack.eventsPath !== streamPath(ack.turnId)) throw new Error('Unexpected turn stream');
        attempt.turnId = ack.turnId;
        sessionStorage.setItem(storageKey, JSON.stringify(attempt));
        setAccepted(true);
      }
      let terminal = false;
      let failed = false;
      await streamManagerEvents(token, streamPath(attempt.turnId), { signal: action.signal, onEvent: event => {
        if (['turn.completed', 'turn.failed', 'turn.interrupted'].includes(event.kind)) {
          terminal = true;
          failed = event.kind !== 'turn.completed';
        }
      } });
      if (!terminal) throw new Error('Stream ended before terminal receipt');
      const latest = await originalHistory(target, token, action.signal);
      if (action.signal.aborted) return;
      onHistory(latest);
      sessionStorage.removeItem(storageKey);
      pending.current = null;
      setAccepted(false);
      setDraft(failed ? message : '');
      setError(failed);
    } catch { if (!action.signal.aborted) setError(true); }
    finally {
      controller.current = null;
      if (!action.signal.aborted) setBusy(false);
    }
  }

  return <form className="original-composer" onSubmit={e => { e.preventDefault(); void submit(); }}>
    <textarea aria-label={t('loopx.original.message')} placeholder={t('loopx.original.message')} value={draft}
      disabled={busy || accepted || storageFailed} onChange={e => setDraft(e.target.value)} />
    <button type="submit" className="ghost" disabled={busy || !draft.trim() || storageFailed}>
      {busy ? t('composer.sendingEllipsis') : accepted ? t('loopx.goal.refresh') : t('common.send')}
    </button>
    {(error || storageFailed) && <p role="alert" className="goal-failure">{t('loopx.original.sendError')}</p>}
  </form>;
}
