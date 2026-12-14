import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { isWritableCadenceThread } from '../loopx/automation-cadence';
import { observeScopedWrite, runScopedWrite, scopedWritePending } from '../loopx/scoped-write';
import { ReviewPolicyError, canRestoreReviewInheritance, applyReviewPolicy, previewReviewPolicy, readReviewPolicy, reviewPolicyChange, type ReviewPolicy, type ReviewPolicyPlan } from '../loopx/review-policy';
import type { CadenceContext } from './GoalAutomationCadence';
type Props = CadenceContext & { token?: string; goalId: string; machineAvailable: boolean };
export function GoalReviewPolicy(props: Props) {
  const hostId = getLoopxHostId();
  if (!props.machineAvailable) return null;
  return <Editor key={JSON.stringify([props.token, hostId, props.goalId, props.threadId,
    isWritableCadenceThread(props.threads?.find(row => row.id === props.threadId), props.goalId)])} {...props} hostId={hostId} />;
}
function Editor({ token, goalId, hostId, api, threadId, threads = [], onOpenThread }: Props & { hostId: string | null }) {
  const [open, setOpen] = useState(false), [read, setRead] = useState<ReviewPolicy | null>(null);
  const [override, setOverride] = useState(false), [wait, setWait] = useState(true);
  const [order, setOrder] = useState<ReviewPolicy['order']>('forward');
  const [plan, setPlan] = useState<ReviewPolicyPlan | null>(null), [writable, setWritable] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [saved, setSaved] = useState(false);
  const scope = JSON.stringify(['review-policy', token ?? null, hostId, goalId, threadId ?? null]);
  const [pending, setPending] = useState(() => scopedWritePending(scope));
  const generation = useRef(0), running = useRef<number | null>(null), ownWrite = useRef<symbol | null>(null);
  const confirmation = useRef<HTMLParagraphElement>(null), field = useRef<HTMLButtonElement>(null), overrideField = useRef<HTMLButtonElement>(null);
  const focus = useRef<{ source: HTMLElement; id: number } | null>(null);
  const valid = (id: number) => id === generation.current && getLoopxHostId() === hostId;
  useEffect(() => {
    if (typeof document === 'undefined' || typeof window === 'undefined') return () => { generation.current++; };
    const cancel = () => { focus.current = null; };
    const moved = (event: Event) => {
      if (focus.current && event.target !== focus.current.source && (event.type === 'pointerdown' || event.target !== document.body)) cancel();
    };
    document.addEventListener('focusin', moved); document.addEventListener('pointerdown', moved); window.addEventListener('blur', cancel);
    return () => { generation.current++; document.removeEventListener('focusin', moved); document.removeEventListener('pointerdown', moved); window.removeEventListener('blur', cancel); };
  }, []);
  useEffect(() => {
    let observed = false;
    return observeScopedWrite(scope, owner => {
      setPending(owner !== null);
      if (ownWrite.current && (owner === ownWrite.current || owner === null)) return;
      if (owner !== null || observed) { generation.current++; setRead(null); setPlan(null); setWritable(false); setSaved(false); }
      observed = owner !== null;
    });
  }, [scope]);
  useLayoutEffect(() => {
    const step = focus.current;
    if (!step || busy) return;
    focus.current = null;
    if (open && valid(step.id) && document.hasFocus() && (document.activeElement === step.source || document.activeElement === document.body)) {
      (plan ? confirmation.current : field.current?.disabled ? overrideField.current : field.current)?.focus();
    }
  }, [busy, plan, open]);
  const release = (id: number) => { if (running.current === id) { running.current = null; setBusy(false); } };
  const accept = (next: ReviewPolicy) => { setRead(next); setOverride(next.override); setWait(next.waitForCi); setOrder(next.order); setPlan(null); };
  const context = async (id: string) => {
    if (!api || api.host !== hostId) throw new Error(t('loopx.cadence.contextUnavailable'));
    const row = await api.thread(id);
    if (row.id !== id || !isWritableCadenceThread(row, goalId)) throw new Error(t('loopx.cadence.contextUnavailable'));
    return row;
  };
  const load = async () => {
    if (running.current || scopedWritePending(scope)) return;
    const id = ++generation.current; running.current = id; setBusy(true); setError(''); setSaved(false); setRead(null); setPlan(null); setWritable(false);
    try {
      const next = await readReviewPolicy(token, goalId, hostId);
      if (valid(id)) accept(next);
      if (threadId && isWritableCadenceThread(threads.find(row => row.id === threadId), goalId)) {
        await context(threadId); if (valid(id)) setWritable(next.writable);
      }
    } catch (cause) { if (valid(id)) setError(String(cause instanceof Error ? cause.message : cause)); }
    finally { release(id); }
  };
  const openContext = async (id: string) => {
    if (running.current || scopedWritePending(scope) || !onOpenThread) return;
    const gen = ++generation.current; running.current = gen; setBusy(true); setError('');
    try { const row = await context(id); if (valid(gen)) onOpenThread(row); }
    catch (cause) { if (valid(gen)) setError(String(cause instanceof Error ? cause.message : cause)); }
    finally { release(gen); }
  };
  const act = async (apply: boolean, source: HTMLButtonElement) => {
    if (!read || !writable || !threadId || running.current || scopedWritePending(scope) || (apply && !plan)) return;
    const id = ++generation.current; running.current = id; setBusy(true); setError(''); setSaved(false);
    focus.current = document.activeElement === source ? { source, id } : null;
    try {
      await context(threadId); if (!valid(id)) return;
      if (apply && plan) {
        const owner = Symbol(); ownWrite.current = owner;
        const next = await runScopedWrite(scope, owner, () => applyReviewPolicy(token, plan));
        if (valid(id)) { accept(next); setSaved(true); }
      } else {
        const next = await previewReviewPolicy(token, read, reviewPolicyChange(read, override, wait, order));
        if (valid(id)) setPlan(next);
      }
    } catch (cause) {
      if (valid(id)) { setError(`${cause instanceof ReviewPolicyError && cause.sourceWritten ? t('loopx.reviewPolicy.partial') + ' ' : ''}${cause instanceof Error ? cause.message : String(cause)}`); setRead(null); setPlan(null); setWritable(false); }
    } finally { ownWrite.current = null; release(id); }
  };
  const changed = read && (override !== read.override || (override && (wait !== read.waitForCi || order !== read.order)));
  const locked = busy || pending;
  return <details className="goal-review-policy report-schedule" open={open} onToggle={event => {
    const next = event.currentTarget.open; if (next === open) return;
    setOpen(next); setSaved(false); setRead(null); setPlan(null); setWritable(false); generation.current++;
    if (next) void load();
  }}>
    <summary>{t('loopx.reviewPolicy.title')}</summary>
    {open && <div className="goal-report-schedule-body">
      {locked && <p role="status">{t('common.loading')}</p>}
      {error && <p role="alert" className="goal-failure">{error}</p>}
      {!read && !locked && <p>{t('loopx.reviewPolicy.reloadRequired')}</p>}
      {saved && <p role="status">{t('loopx.reviewPolicy.saved')}</p>}
      {read && <>
        <p>{t(read.override ? 'loopx.reviewPolicy.goal' : 'loopx.reviewPolicy.inherited')} · {t(read.waitForCi ? 'loopx.reviewPolicy.wait' : 'loopx.reviewPolicy.local')} · {t(read.order === 'forward' ? 'loopx.reviewPolicy.forward' : 'loopx.reviewPolicy.reverse')}</p>
        <p className="goal-acceptance-note">{t('loopx.reviewPolicy.boundary')}</p>
        {!writable && <>
          <p>{t('loopx.reviewPolicy.readOnly')}</p>
          {onOpenThread && threads.filter(row => isWritableCadenceThread(row, goalId)).map(row => <button key={row.id} type="button" className="ghost" disabled={locked} onClick={() => void openContext(row.id)}>{t('loopx.reviewPolicy.openContext', row.title)}</button>)}
        </>}
        {writable && !plan && <fieldset disabled={locked}>
          <legend>{t('loopx.reviewPolicy.source')}</legend>
          <div className="explore-segment" role="group" aria-label={t('loopx.reviewPolicy.source')}>
            <button ref={field} type="button" aria-pressed={!override} disabled={!canRestoreReviewInheritance(read)} onClick={() => { setOverride(false); setSaved(false); }}>{t('loopx.reviewPolicy.inherit')}</button>
            <button ref={overrideField} type="button" aria-pressed={override} onClick={() => { setOverride(true); setSaved(false); }}>{t('loopx.reviewPolicy.override')}</button>
          </div>
          {!canRestoreReviewInheritance(read) && <p className="goal-acceptance-note">{t('loopx.reviewPolicy.resetUnsupported')}</p>}
          {override && <>
            <label><input type="checkbox" checked={wait} onChange={event => { setWait(event.target.checked); setSaved(false); }} />{t('loopx.reviewPolicy.wait')}</label>
            <div role="group" aria-label={t('loopx.reviewPolicy.direction')} className="explore-segment">
              {(['forward', 'reverse'] as const).map(value => <button type="button" key={value} aria-pressed={order === value} onClick={() => { setOrder(value); setSaved(false); }}>{t(value === 'forward' ? 'loopx.reviewPolicy.forward' : 'loopx.reviewPolicy.reverse')}</button>)}
            </div>
          </>}
          <button type="button" className="primary" disabled={!changed} onClick={event => void act(false, event.currentTarget)}>{t('loopx.reportSchedule.preview')}</button>
        </fieldset>}
        {writable && plan && <>
          <p tabIndex={-1} ref={confirmation}>{t('loopx.reviewPolicy.confirmation')} {t(override ? 'loopx.reviewPolicy.override' : 'loopx.reviewPolicy.inherit')}{override ? ` · ${t(wait ? 'loopx.reviewPolicy.wait' : 'loopx.reviewPolicy.local')} · ${t(order === 'forward' ? 'loopx.reviewPolicy.forward' : 'loopx.reviewPolicy.reverse')}` : ''}</p>
          <div className="settings-actions-inline"><button type="button" className="primary" disabled={locked} onClick={event => void act(true, event.currentTarget)}>{t('loopx.reviewPolicy.confirm')}</button>
          <button type="button" className="ghost" disabled={locked} onClick={event => { focus.current = { source: event.currentTarget, id: generation.current }; setPlan(null); }}>{t('loopx.reportSchedule.edit')}</button></div>
        </>}
      </>}
      <button type="button" className="ghost" disabled={locked} onClick={() => void load()}>{t('loopx.reportSchedule.reload')}</button>
    </div>}
  </details>;
}
