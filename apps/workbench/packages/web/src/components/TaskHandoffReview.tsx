import { useContext, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { previewHandoffNote, previewTaskHandoff, taskHandoffBasis } from '../loopx/launch';
import {
  formatManagedOriginalLabel, managedHandoffSource, originalConversations, type OriginalConversation,
} from '../loopx/original-conversations';
import type { TodoDetail } from '../loopx/tasks';
import { HandoffChoice } from './HandoffPicker';
import { handoffHistory, ManagedHandoffOwner } from './ManagedExecutorHandoff';

interface Review {
  token: string;
  original: string | null;
  todoId: string;
  basis: NonNullable<ReturnType<typeof taskHandoffBasis>>;
  onRefresh: () => void;
  onTransfer: (busy: boolean, target?: string, preparedBy?: string) => void;
}

export function TaskHandoffReview({ token, detail, agents, onRefresh, onTransfer }: {
  token: string; detail: TodoDetail; agents: string[]; onRefresh: () => void; onTransfer: (busy: boolean, target?: string, preparedBy?: string) => void;
}) {
  const local = useContext(ManagedHandoffOwner) && !getLoopxHostId();
  const { goalId, todoId, owner } = detail;
  const basis = useMemo(() => taskHandoffBasis(detail.reviewBasis), [detail.reviewBasis]);
  if (!local || detail.role !== 'agent' || detail.state !== 'open' || detail.archiveState !== 'active'
    || !owner || !agents.includes(owner) || !basis) return null;
  const recipients = agents.filter(id => id !== owner);
  if (!recipients.length) return null;
  return <ReviewChoice key={JSON.stringify([goalId, todoId, owner, basis, recipients])}
    original={detail.note} goalId={goalId} owner={owner} recipients={recipients} token={token} todoId={todoId} basis={basis} onRefresh={onRefresh} onTransfer={onTransfer} />;
}

function ReviewChoice({ goalId, owner, recipients, ...review }: Review & {
  goalId: string; owner: string; recipients: string[];
}) {
  const [openedWith, setOpenedWith] = useState<string>();
  const open = openedWith === review.token;
  const [busy, setBusy] = useState(false);
  useLayoutEffect(() => { setOpenedWith(undefined); setBusy(false); }, [review.token]);
  if (!open) return <div>
    <button type="button" className="goal-task-btn" onClick={() => setOpenedWith(review.token)}>
      {t('loopx.handoff.reviewTask')}
    </button>
  </div>;
  return <section className="goal-todo-inspector-section">
    <div className="agent-handoff-row">
      <strong>{t('loopx.handoff.reviewTask')}</strong>
      <button type="button" className="text-btn" disabled={busy} onClick={() => setOpenedWith(undefined)}>{t('common.cancel')}</button>
    </div>
    <SessionChoice busy={busy} setBusy={setBusy} goalId={goalId} owner={owner} recipients={recipients} {...review} />
  </section>;
}

function ReadError({ onRefresh }: Pick<Review, 'onRefresh'>) {
  return <p role="alert">{t('loopx.handoff.tasksUnavailable')}{' '}
    <button type="button" className="text-btn" onClick={onRefresh}>{t('loopx.handoff.refreshTask')}</button>
  </p>;
}

function SessionChoice({ goalId, owner, recipients, busy, setBusy, ...review }: Review & {
  busy: boolean; setBusy: (value: boolean) => void;
  goalId: string; owner: string; recipients: string[];
}) {
  const [sessions, setSessions] = useState<OriginalConversation[] | null>();
  const [session, setSession] = useState('');
  const [target, setTarget] = useState('');
  useLayoutEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]);
    void originalConversations(goalId, owner, review.token, signal, null).then(rows => {
      if (controller.signal.aborted) return;
      if (new Set(rows.map(row => row.sessionId)).size !== rows.length) throw new Error('Ambiguous session');
      setSessions(rows.filter(managedHandoffSource));
    }).catch(() => { if (!controller.signal.aborted) setSessions(null); });
    return () => controller.abort();
  }, [goalId, owner, review.token]);
  if (sessions === undefined) return <p role="status">{t('common.loading')}</p>;
  if (!sessions) return <ReadError onRefresh={review.onRefresh} />;
  if (!sessions.length) return <p role="status">{t('loopx.handoff.noSession')}</p>;
  const source = sessions.length === 1 ? sessions[0] : sessions.find(row => row.sessionId === session);
  const shortIds = new Set(sessions.map(row => row.sessionId.slice(-8))).size === sessions.length;
  const items = sessions.map(row => ({
    id: row.sessionId, label: formatManagedOriginalLabel(row) + ' · ' + formatDateTime(row.updatedAt!),
  }));
  return <>
    {sessions.length === 1
      ? <div className="agent-handoff-row"><span>{t('loopx.handoff.session')}</span><strong>{items[0].label}</strong></div>
      : <HandoffChoice label={t('loopx.handoff.session')} placeholder={t('loopx.switch.select')} locked={busy}
          items={items.map(item => ({ ...item, label: item.label + ' · ' + (shortIds ? item.id.slice(-8) : item.id) }))}
          value={session} onChange={id => { setSession(id); setTarget(''); }} />}
    {source && <HandoffChoice label={t('loopx.handoff.recipient')} placeholder={t('loopx.switch.select')} locked={busy}
      items={recipients.map(id => ({ id, label: id }))} value={target} onChange={id => { if (recipients.includes(id)) setTarget(id); }} />}
    {source && target && <SelectedTask key={target} source={source} busy={busy} setBusy={setBusy} target={target} {...review} />}
    {!target && <p className="agent-handoff-note">{t('loopx.handoff.unchanged')}</p>}
  </>;
}

type Selection = Review & {
  busy: boolean; setBusy: (value: boolean) => void;
  source: OriginalConversation; target: string;
};

function SelectedTask(props: Selection) {
  const { token, todoId, basis, onRefresh, source, target, busy, setBusy, onTransfer } = props;
  const sending = useRef(false);
  const [uncertain, setUncertain] = useState(false);
  const [result, setResult] = useState<Awaited<ReturnType<typeof previewTaskHandoff>> | null>();
  useLayoutEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]);
    void previewTaskHandoff(token, source, todoId, target, basis, signal).then(value => {
      if (!controller.signal.aborted) setResult(value);
    }).catch(() => { if (!controller.signal.aborted) setResult(null); });
    return () => controller.abort();
  }, [token, source, todoId, target, basis]);
  if (result === null) return <ReadError onRefresh={onRefresh} />;
  if (!result) return <p role="status">{t('loopx.handoff.readingTasks')}</p>;
  if (result.note === 'missing') return <HandoffNote {...props} />;
  if (!result.transfer) return <p role="status">
    {handoffHistory(result)} · {result.otherSession && t('loopx.handoff.differentSession')}{' '}
    {t(result.outputs?.ready === false ? 'loopx.handoff.restoreFiles'
      : result.needsProof ? 'loopx.handoff.proofNeeded' : 'loopx.handoff.leaseBlocked')}
  </p>;
  const send = async () => {
    if (sending.current || !result.transfer) return;
    sending.current = true;
    setBusy(true);
    onTransfer(true);
    try {
      await result.transfer();
      onTransfer(false, target);
    } catch {
      onTransfer(false);
      setUncertain(true);
    } finally {
      sending.current = false;
      setBusy(false);
    }
  };
  return <>
    <p role="status">{handoffHistory(result)} · {t('loopx.handoff.checkedFiles', result.outputs!.count)}</p>
    {uncertain && <p role="alert">{t('loopx.handoff.verifyOwner')}{' '}
      <button type="button" className="text-btn" disabled={busy} onClick={onRefresh}>{t('loopx.handoff.refreshTask')}</button>
    </p>}
    <button type="button" className="goal-task-btn is-primary" disabled={busy} onClick={send}>
      {busy ? t('common.loading') : t(uncertain ? 'loopx.handoff.retryTransfer' : 'loopx.handoff.transferTask', target)}
    </button>
  </>;
}

function HandoffNote({ token, todoId, basis, original, source, busy, setBusy, onTransfer, onRefresh }: Selection) {
  const [entered, setFields] = useState({ summary: '', next: '', file: '', attempt: '', reason: '' });
  const fields = { summary: entered.summary, next: entered.next.trim(), file: entered.file.trim(),
    attempt: entered.attempt.trim(), reason: entered.reason.trim() };
  const [draft, setDraft] = useState<Awaited<ReturnType<typeof previewHandoffNote>>>();
  const [failed, setFailed] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => pending.current?.abort(), []);
  const submit = async () => {
    if (pending.current) return;
    const controller = pending.current = new AbortController();
    setBusy(true);
    setFailed(false);
    try {
      if (draft) {
        onTransfer(true);
        await draft.save();
        onTransfer(false, undefined, source.agentId);
      } else {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
        const value = await previewHandoffNote(token, source, todoId, basis, { ...fields, original }, signal);
        if (!controller.signal.aborted) setDraft(value);
      }
    } catch {
      if (draft) onTransfer(false);
      setFailed(true);
    } finally {
      pending.current = null;
      setBusy(false);
    }
  };
  const field = (key: keyof typeof fields, label: string, maxLength = 300) => (
    <label className="goal-task-field">{label}
      <input value={entered[key]} disabled={busy} maxLength={maxLength} autoComplete="off"
        onChange={e => { setFailed(false); setFields({ ...entered, [key]: e.target.value }); }} />
    </label>
  );
  const unpaired = Boolean(fields.attempt) !== Boolean(fields.reason);
  const incomplete = unpaired || (!original && !fields.summary.trim());
  return <>
    {original && <details>
      <summary>{t('loopx.handoff.keepOriginal')}</summary>
      <p className="goal-todo-inspector-text">{original}</p>
    </details>}
    {draft ? <>
      {!original && <p className="goal-todo-inspector-text">{draft.summary}</p>}
      {fields.next && <p className="goal-todo-inspector-text">{t('loopx.handoff.reviewStep')} · {fields.next}</p>}
      {fields.attempt && <p className="goal-todo-inspector-text">{fields.attempt} · {fields.reason}</p>}
      {fields.file && <p className="goal-todo-inspector-text">{fields.file}</p>}
      <p role="status">{handoffHistory({ failures: draft.failures })} · {t('loopx.handoff.checkedFiles', draft.outputs.count)}</p>
      <p>{t('loopx.handoff.saveEffect', source.agentId)}</p>
    </> : <>
      {!original &&
        <label className="goal-task-field">{t('loopx.handoff.workSummary')}
          <textarea rows={2} maxLength={2000} disabled={busy} autoComplete="off" value={fields.summary}
            onChange={e => { setFailed(false); setFields({ ...entered, summary: e.target.value }); }} />
        </label>}
      {field('next', t('loopx.handoff.nextStep'))}
      <details>
        <summary>{t('loopx.handoff.moreContext')}</summary>
        {field('file', t('loopx.handoff.editedFile'), 240)}
        <div className="goal-task-create-grid">
          {field('attempt', t('loopx.handoff.attempt'))}
          {field('reason', t('loopx.handoff.failureReason'))}
        </div>
      </details>
      {unpaired && <p role="status">{t('loopx.handoff.bothNeeded')}</p>}
    </>}
    {failed && <p role="alert">{t(draft ? 'loopx.handoff.saveUnknown' : 'loopx.handoff.checkDraft')}{' '}
      <button type="button" className="text-btn" onClick={onRefresh}>{t('loopx.handoff.refreshTask')}</button>
    </p>}
    <div className="goal-task-action-row">
      <button key={draft ? "save" : "preview"} type="button" className="goal-task-btn is-primary" disabled={busy || incomplete} onClick={submit}>
        {busy ? t('common.loading') : t(!draft ? 'loopx.handoff.previewNote' : failed ? 'common.retry' : 'loopx.handoff.saveNote')}
      </button>
      {draft && !failed && <button type="button" className="text-btn" disabled={busy} onClick={() => setDraft(undefined)}>
        {t('loopx.handoff.editNote')}
      </button>}
    </div>
  </>;
}
