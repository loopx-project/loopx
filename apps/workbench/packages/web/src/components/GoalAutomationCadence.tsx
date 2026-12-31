import { useEffect, useRef, useState } from 'react';
import type { Api, Thread } from '../api';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { cadenceWriteScope, cadenceWritePending, observeCadenceWrite, runCadenceWrite, isWritableCadenceThread, applyGoalCadence, previewGoalCadence, readGoalCadence, type CadencePreview, type GoalCadence } from '../loopx/automation-cadence';
import { IconChevron } from './icons';

const CADENCE_PRESETS = [15, 30, 60, 360, 0] as const;
function presetLabel(minutes: number): string {
  if (minutes === 0) return t('loopx.cadence.unlimited');
  return minutes % 60 === 0
    ? t('loopx.cadence.presetHours', minutes / 60)
    : t('loopx.cadence.presetMinutes', minutes);
}

export type CadenceContext = {
  api?: Api; threadId?: string | null; threads?: Thread[]; onOpenThread?: (thread: Thread) => void;
};
type Props = CadenceContext & { token?: string; goalId: string; machineAvailable: boolean };
export function GoalAutomationCadence(props: Props) {
  const hostId = getLoopxHostId();
  if (!props.machineAvailable) return <p role="status">{t('loopx.reportSchedule.machineUnavailable')}</p>;
  return <Editor key={JSON.stringify([hostId, props.goalId, props.token, props.threadId, isWritableCadenceThread(props.threads?.find(thread => thread.id === props.threadId), props.goalId)])} {...props} hostId={hostId} />;
}
function Editor({ token, goalId, api, threadId, threads = [], onOpenThread, hostId }: Props & { hostId: string | null }) {
  const [writable, setWritable] = useState(false);
  const [open, setOpen] = useState(false);
  const [read, setRead] = useState<GoalCadence | null>(null);
  const [value, setValue] = useState('');
  const [reduction, setReduction] = useState(false);
  const [plan, setPlan] = useState<CadencePreview | null>(null);
  const [localBusy, setBusy] = useState(false);
  const scope = cadenceWriteScope(token, hostId, goalId, threadId);
  const [writePending, setWritePending] = useState(() => cadenceWritePending(scope));
  const busy = localBusy || writePending;
  const ownWrite = useRef<symbol | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const generation = useRef(0);
  const running = useRef<number | null>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => () => { generation.current++; }, []);
  useEffect(() => {
    let observed = false;
    return observeCadenceWrite(scope, owner => {
      setWritePending(owner !== null);
      // The submitting instance handles its own verified result/errors. A remount
      // only sees occupancy and must read again, never adopt the old result.
      if (ownWrite.current && (owner === ownWrite.current || owner === null)) return;
      if (owner !== null || observed) {
        generation.current++;
        setRead(null); setPlan(null); setWritable(false); setSaved(false);
        setError(null); setUncertain(false);
      }
      observed = owner !== null;
    });
  }, [scope]);
  const active = (id: number) => generation.current === id && getLoopxHostId() === hostId;
  // Visibility generations reject stale results; only the request owner releases its slot.
  // Reopening must wait for that owner, including an already submitted write.
  const release = (id: number) => {
    if (running.current !== id) return;
    running.current = null;
    setBusy(false);
  };
  const accept = (next: GoalCadence) => { setRead(next); setValue(String(next.minutes ?? 0)); setReduction(false); setPlan(null); };
  const editValue = (next: string) => { setValue(next); setReduction(false); setSaved(false); setPlan(null); };
  const verifyContext = async (id: string) => {
    if (!api || api.host !== hostId) throw new Error(t('loopx.cadence.contextUnavailable'));
    const thread = await api.thread(id);
    if (thread.id !== id || !isWritableCadenceThread(thread, goalId)) throw new Error(t('loopx.cadence.contextUnavailable'));
    return thread;
  };
  const openContext = async (thread: Thread) => {
    if (running.current || cadenceWritePending(scope) || !onOpenThread) return;
    const id = ++generation.current;
    running.current = id; setBusy(true); setError(null);
    try { const fresh = await verifyContext(thread.id); if (active(id)) onOpenThread(fresh); }
    catch (e) { if (active(id)) setError(e instanceof Error ? e.message : String(e)); }
    finally { release(id); }
  };
  const load = async () => {
    if (cadenceWritePending(scope)) return;
    if (running.current) { setBusy(true); return; }
    const id = ++generation.current;
    running.current = id; setBusy(true); setError(null); setUncertain(false); setWritable(false); setRead(null); setPlan(null); setSaved(false);
    try {
      const next = await readGoalCadence(token, goalId, hostId);
      if (active(id)) accept(next);
      if (threadId && isWritableCadenceThread(threads.find(thread => thread.id === threadId), goalId)) {
        await verifyContext(threadId);
        if (active(id)) setWritable(true);
      }
    }
    catch (e) { if (active(id)) setError(e instanceof Error ? e.message : String(e)); }
    finally { release(id); }
  };
  const minutes = /^\d+$/.test(value) ? Number(value) : NaN;
  const reducing = read !== null && minutes < (read.minutes ?? 0);
  const valid = Number.isSafeInteger(minutes) && minutes >= 0 && minutes <= 525600 && (!reducing || reduction);
  const act = async (apply: boolean) => {
    if (running.current || cadenceWritePending(scope) || !writable || !read || !valid || (apply ? !plan : !!plan)) return;
    const id = ++generation.current;
    running.current = id; setBusy(true); setError(null); setSaved(false);
    let submitted = false;
    try {
      if (!threadId) return;
      await verifyContext(threadId);
      if (!active(id)) return;
      if (apply && plan) {
        const owner = Symbol('confirmed cadence write');
        ownWrite.current = owner;
        try {
          const current = await runCadenceWrite(scope, owner, () => {
            submitted = true;
            return applyGoalCadence(token, plan);
          });
          if (active(id)) { accept(current); setSaved(true); }
        } finally { ownWrite.current = null; }
      } else {
        const next = await previewGoalCadence(token, read, minutes, reduction);
        if (active(id)) setPlan(next);
      }
    } catch (e) {
      if (active(id)) { setUncertain(submitted); setWritable(false); setPlan(null); setRead(null); setError(e instanceof Error ? e.message : String(e)); }
    } finally { release(id); }
  };
  return <details data-context-thread={threadId ?? ''} className="goal-cadence report-schedule" open={open} onToggle={event => {
    // Toggle events from the nested help disclosure bubble through React; only the editor's own details may reload.
    if (event.target !== event.currentTarget) return;
    if (event.currentTarget.open === open) return;
    setOpen(event.currentTarget.open);
    if (event.currentTarget.open) void load();
    else { generation.current++; setPlan(null); setRead(null); setSaved(false); setBusy(false); }
  }}>
    <summary><span>{t('loopx.cadence.title')}</span><IconChevron size={14} /></summary>
    {open ? <div className="goal-report-schedule-body">
      {busy ? <p role="status">{t('loopx.reportSchedule.loading')}</p> : null}
      {!busy && !read && !error ? <p role="status">{t('loopx.cadence.reloadRequired')}</p> : null}
      {error ? <p className="goal-failure" role="alert">{error} {uncertain ? t('loopx.cadence.writeUnknown') : ''} {t('loopx.cadence.reloadRequired')}</p> : null}
      {saved ? <p role="status">{t('loopx.cadence.saved')}</p> : null}
      {read ? <>
        <p>{read.minutes === null ? t('loopx.cadence.absent') : read.minutes === 0 ? t('loopx.cadence.zero') : t('loopx.cadence.current', read.minutes)}</p>
        {writable ? <>
          <div className="goal-cadence-presets" role="group" aria-label={t('loopx.cadence.presets')}>
            {CADENCE_PRESETS.map(preset => <button type="button" key={preset} data-cadence-preset={preset}
              className={'goal-task-btn goal-cadence-preset' + (minutes === preset ? ' is-active' : '')}
              aria-pressed={minutes === preset} disabled={busy || !!plan}
              onClick={() => editValue(String(preset))}>{presetLabel(preset)}</button>)}
          </div>
          <label className="goal-task-field"><span>{t('loopx.cadence.minutes')}</span><input ref={field} type="text" inputMode="numeric" value={value} readOnly={busy || !!plan} onChange={e => editValue(e.target.value)} /></label>
          {reducing ? <label><input type="checkbox" checked={reduction} disabled={busy || !!plan} onChange={e => setReduction(e.target.checked)} /> {t('loopx.cadence.reduction')}</label> : null}
          <div className="goal-task-action-row">
            {/* Keep the preview trigger mounted/focusable: natural Tab reaches confirm, no late focus grab. */}
            <button className="goal-task-btn" aria-disabled={busy || !!plan || !valid || minutes === read.minutes} onClick={() => { if (minutes !== read.minutes) void act(false); }}>{t('loopx.reportSchedule.preview')}</button>
            {plan ? <><button className="goal-task-btn is-primary" disabled={busy} onClick={() => void act(true)}>{t('loopx.cadence.confirm')}</button><button className="goal-task-btn" disabled={busy} onClick={() => { setPlan(null); field.current?.focus(); }}>{t('loopx.reportSchedule.edit')}</button></> : null}
          </div>
          {plan ? <p role="status">{t('loopx.cadence.preview', plan.change.min_interval_minutes)}</p> : null}
        </> : <>
          <p>{t('loopx.cadence.readOnly')}</p>
          {onOpenThread && api ? <div className="goal-task-action-row">
            {threads.filter(thread => isWritableCadenceThread(thread, goalId)).map(thread =>
              <button key={thread.id} className="goal-task-btn" disabled={busy} onClick={() => void openContext(thread)}>{t('loopx.cadence.openContext', thread.title)}</button>)}
          </div> : null}
        </>}
      </> : null}
      <details className="goal-cadence-about">
        <summary>{t('loopx.cadence.about')}</summary>
        <p>{t('loopx.cadence.boundary')}</p>
        <p>{t('loopx.cadence.range')}</p>
      </details>
      <button className="ghost" disabled={busy} onClick={() => void load()}>{t('loopx.reportSchedule.reload')}</button>
    </div> : null}
  </details>;
}
