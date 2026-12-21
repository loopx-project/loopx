import { useContext, useLayoutEffect, useMemo, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { previewTaskHandoff, taskHandoffBasis } from '../loopx/launch';
import {
  formatManagedOriginalLabel, managedHandoffSource, originalConversations, type OriginalConversation,
} from '../loopx/original-conversations';
import type { TodoDetail } from '../loopx/tasks';
import { HandoffChoice } from './HandoffPicker';
import { handoffHistory, ManagedHandoffOwner } from './ManagedExecutorHandoff';

interface Review {
  token: string;
  todoId: string;
  basis: NonNullable<ReturnType<typeof taskHandoffBasis>>;
  onRefresh: () => void;
}

export function TaskHandoffReview({ token, detail, agents, onRefresh }: {
  token: string; detail: TodoDetail; agents: string[]; onRefresh: () => void;
}) {
  const local = useContext(ManagedHandoffOwner) && !getLoopxHostId();
  const { goalId, todoId, owner } = detail;
  const basis = useMemo(() => taskHandoffBasis(detail.reviewBasis), [detail.reviewBasis]);
  if (!local || detail.role !== 'agent' || detail.state !== 'open' || detail.archiveState !== 'active'
    || !owner || !agents.includes(owner) || !basis) return null;
  const recipients = agents.filter(id => id !== owner);
  if (!recipients.length) return null;
  return <ReviewChoice key={JSON.stringify([goalId, todoId, owner, basis, recipients])}
    goalId={goalId} owner={owner} recipients={recipients} token={token} todoId={todoId} basis={basis} onRefresh={onRefresh} />;
}

function ReviewChoice({ goalId, owner, recipients, ...review }: Review & {
  goalId: string; owner: string; recipients: string[];
}) {
  const [openedWith, setOpenedWith] = useState<string>();
  const open = openedWith === review.token;
  useLayoutEffect(() => { setOpenedWith(undefined); }, [review.token]);
  if (!open) return <div>
    <button type="button" className="goal-task-btn" onClick={() => setOpenedWith(review.token)}>
      {t('loopx.handoff.reviewTask')}
    </button>
  </div>;
  return <section className="goal-todo-inspector-section">
    <div className="agent-handoff-row">
      <strong>{t('loopx.handoff.reviewTask')}</strong>
      <button type="button" className="text-btn" onClick={() => setOpenedWith(undefined)}>{t('common.cancel')}</button>
    </div>
    <SessionChoice goalId={goalId} owner={owner} recipients={recipients} {...review} />
  </section>;
}

function ReadError({ onRefresh }: Pick<Review, 'onRefresh'>) {
  return <p role="alert">{t('loopx.handoff.tasksUnavailable')}{' '}
    <button type="button" className="text-btn" onClick={onRefresh}>{t('loopx.handoff.refreshTask')}</button>
  </p>;
}

function SessionChoice({ goalId, owner, recipients, ...review }: Review & {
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
      : <HandoffChoice label={t('loopx.handoff.session')} placeholder={t('loopx.switch.select')} locked={false}
          items={items.map(item => ({ ...item, label: item.label + ' · ' + (shortIds ? item.id.slice(-8) : item.id) }))}
          value={session} onChange={id => { setSession(id); setTarget(''); }} />}
    {source && <HandoffChoice label={t('loopx.handoff.recipient')} placeholder={t('loopx.switch.select')} locked={false}
      items={recipients.map(id => ({ id, label: id }))} value={target} onChange={id => { if (recipients.includes(id)) setTarget(id); }} />}
    {source && target && <SelectedTask key={target} source={source} target={target} {...review} />}
    <p className="agent-handoff-note">{t('loopx.handoff.unchanged')}</p>
  </>;
}

function SelectedTask({ token, todoId, basis, onRefresh, source, target }: Review & {
  source: OriginalConversation; target: string;
}) {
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
  return <p role="status">{result ? <>
    {handoffHistory(result)} · {result.otherSession && t('loopx.handoff.differentSession')}{' '}
    {t(result.needsProof ? 'loopx.handoff.proofNeeded' : 'loopx.handoff.leaseBlocked')}
  </> : t('loopx.handoff.readingTasks')}</p>;
}
