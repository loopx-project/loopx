import { useContext, useEffect, useMemo, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import { projectTaskReturnEpisode } from '../loopx/correction-episodes';
import { getLoopxHostId } from '../loopx/host-url';
import { taskHandoffBasis } from '../loopx/launch';
import { fetchTaskReturns, TodoApiError, type TodoDetail } from '../loopx/tasks';
import { GoalItemActions } from './GoalItemActions';
import { L1CorrectionEpisodeBar } from './L1CorrectionEpisodeBar';
import { ManagedHandoffOwner } from './ManagedExecutorHandoff';
import { IconChevron } from './icons';

type Page = Awaited<ReturnType<typeof fetchTaskReturns>>;
type Request = Page['requests'][number];

function delivery(status: string | null) {
  switch (status) {
    case 'delivered': return t('loopx.returns.delivered');
    case 'queued':
    case 'admitted': return t('loopx.returns.pending');
    case 'retry_pending': return t('loopx.returns.retryPending');
    case 'superseded': return t('loopx.returns.superseded');
    default: return t('loopx.returns.unverified');
  }
}

function decision(row: Request) {
  switch (row.decision) {
    case 'adopt': return t('loopx.returns.adopt');
    case 'reject': return t('loopx.returns.reject');
    case 'defer': return t('loopx.returns.defer');
    case 'no_change': return t('loopx.returns.noChange');
    case 'not_recorded': return row.read === 'supplied_to_receiver' ? t('loopx.returns.supplied') : t('loopx.returns.noDecision');
    default: return t('common.unknown');
  }
}

function CheckedOutput({ check }: { check: Request['results'][number]['check'] }) {
  const [open, setOpen] = useState(false);
  if (check === undefined) return null;
  if (!check) return <p className="task-return-check goal-failure">{t('loopx.returns.unavailable')}</p>;
  const label = check.state === 'current' ? t('loopx.returns.matches')
    : check.state === 'stale' ? t('loopx.returns.changedOutput') : t('loopx.returns.unavailable');
  return <div className="task-return-check">
    <button type="button" className={check.state === 'current' ? 'goal-discuss' : 'goal-discuss goal-failure'}
      aria-expanded={open} onClick={() => setOpen(!open)}>
      <bdi>{check.ref.split('/').pop()}</bdi>{label}<IconChevron size={14} open={open} />
    </button>
    {open && <dl>
      <dt>{t('loopx.returns.file')}</dt><dd><bdi>{check.ref}</bdi></dd>
      <dt>{t('loopx.returns.criterion')}</dt><dd>{check.criterion}</dd>
      <dt>{t('diag.checkedAt')}</dt><dd><time dateTime={check.checkedAt}>{formatDateTime(check.checkedAt)}</time></dd>
      <dt>{t('loopx.returns.sha256')}</dt><dd><code>{check.sha256}</code></dd>
    </dl>}
  </div>;
}

function ReturnRow({ reply }: { reply: Request['results'][number] }) {
  const label = reply.decision ? t('loopx.returns.decision') : t('loopx.returns.result');
  const sequence = reply.key.split('-')[1];
  const disposition = reply.status === 'delivered' ? reply.disposition : null;
  return <div className="task-return">
    <span>{[reply.revision && t('loopx.returns.revision', reply.revision),
      sequence ? label + ' #' + Number(sequence) : label,
      reply.created && Number.isFinite(Date.parse(reply.created)) ? formatDateTime(reply.created) : t('common.unknown'),
    ].filter(Boolean).join(' · ')}</span>
    <span>{delivery(reply.status)}{!reply.decision && <> · {disposition === 'accepted'
      ? t('loopx.returns.accepted') : disposition === 'rejected'
        ? <strong>{t('loopx.returns.rejected')}</strong> : t('loopx.returns.unknown')}</>}</span>
    <CheckedOutput check={reply.check} />
  </div>;
}

function RequestHistory({ row, readOnly }: { row: Request; readOnly: boolean }) {
  const actions = useContext(GoalItemActions);
  const episode = useMemo(() => projectTaskReturnEpisode(
    {
      id: row.id,
      requester: row.requester,
      receiver: row.receiver,
      revision: row.revision,
      delivery: row.delivery,
      read: row.read,
      decision: row.decision,
      evidenceCount: row.evidence,
      warning: row.warning,
      totalReplies: row.total,
      results: row.results.map(reply => ({
        key: reply.key,
        isDecision: reply.decision,
        revision: reply.revision,
        status: reply.status,
        disposition: reply.disposition,
        createdAt: reply.created,
        check: reply.check ? {
          ...reply.check,
          state: reply.check.state === 'current' || reply.check.state === 'stale' ? reply.check.state : 'unavailable',
        } : null,
      })),
    },
    { localOwner: true, readOnly, canDiscuss: Boolean(actions?.discuss) },
  ), [row, readOnly, actions?.discuss]);
  return <article className="task-request">
    <header>
      <strong>{row.requester ?? t('loopx.returns.requester')} → {row.receiver}</strong>
      <code title={row.id}>{row.id.slice(0, 8)}</code>
    </header>
    <L1CorrectionEpisodeBar episode={episode} onDiscuss={actions?.discuss} />
    <p>{[row.revision && t('loopx.returns.revision', row.revision), delivery(row.delivery), decision(row),
      row.evidence && t('loopx.returns.references', row.evidence)].filter(Boolean).join(' · ')}</p>
    {row.warning && <p className="goal-failure">{t('loopx.returns.warning')}</p>}
    {!row.total && !row.warning && <p>{t('loopx.returns.noReply')}</p>}
    {row.total > row.results.length && <p>{t('loopx.returns.limited', row.results.length, row.total)}</p>}
    {row.results.map(reply => <ReturnRow key={reply.key} reply={reply} />)}
  </article>;
}

export function TaskReturns({ task, token, readOnly = false, onRefresh }: {
  task: TodoDetail; token: string; readOnly?: boolean; onRefresh: () => void;
}) {
  const owner = useContext(ManagedHandoffOwner) && !getLoopxHostId();
  const scope = useMemo(() => owner && token && task.role === 'agent' && taskHandoffBasis(task.reviewBasis)
    ? { task, token } : null, [owner, token, task]);
  const [read, setRead] = useState<{ scope: typeof scope; offset: number }>();
  const [result, setResult] = useState<{ read: typeof read; page?: Page; stale?: boolean }>();
  const active = scope && read?.scope === scope ? read : null;
  useEffect(() => {
    setResult(undefined);
    if (!active?.scope) return;
    const controller = new AbortController();
    const { signal } = controller;
    void fetchTaskReturns(active.scope.token, active.scope.task, active.offset, signal).then(
      page => { if (!signal.aborted) setResult({ read: active, page }); },
      error => { if (!signal.aborted) setResult({ read: active, stale: error instanceof TodoApiError && error.status === 409 }); },
    );
    return () => controller.abort();
  }, [active]);
  if (!scope) return null;
  const current = result?.read === active ? result : null;
  const page = current?.page;
  const load = (offset: number) => setRead({ scope, offset });
  return <section className="goal-todo-inspector-section task-returns">
    <button type="button" className="goal-discuss" aria-expanded={!!active}
      onClick={() => active ? setRead(undefined) : load(0)}>
      {t('loopx.returns.title')}<IconChevron size={14} open={!!active} />
    </button>
    {active && (!current ? <p role="status">{t('common.loading')}</p> : !page ?
      <div className="goal-todo-inspector-links" role="alert">
        {current.stale ? t('loopx.returns.stale') : t('loopx.returns.error')}
        <button type="button" className="goal-task-btn" onClick={current.stale ? onRefresh : () => load(active.offset)}>
          {current.stale ? t('loopx.handoff.refreshTask') : t('common.retry')}
        </button>
      </div> : <>
        {page.partial && <p className="goal-failure" role="status">{t('loopx.returns.partial')}</p>}
        {!!page.requests.length && <p>{t('loopx.returns.scope')}</p>}
        {page.requests.map(row => <RequestHistory key={row.id} row={row} readOnly={readOnly} />)}
        {!page.requests.length && !page.partial &&
          <p role="status">{page.offset ? t('loopx.returns.changed') : t('loopx.returns.empty')}</p>}
        <div className="goal-todo-inspector-links">
          {page.offset > 0 && <button type="button" className="goal-task-btn"
            onClick={() => load(Math.max(0, page.offset - 8))}>{t('loopx.turnCosts.previous')}</button>}
          {page.offset + page.requests.length < page.matched && <button type="button" className="goal-task-btn"
            onClick={() => load(page.offset + page.requests.length)}>{t('loopx.turnCosts.next')}</button>}
          <button type="button" className="goal-discuss" onClick={() => load(0)}>{t('loopx.returns.reload')}</button>
        </div>
      </>)}
  </section>;
}
