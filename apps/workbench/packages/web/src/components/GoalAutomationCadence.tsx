import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { applyGoalCadence, previewGoalCadence, readGoalCadence, type CadencePreview, type GoalCadence } from '../loopx/automation-cadence';

type Props = { token?: string; goalId: string; writable: boolean; machineAvailable: boolean };
export function GoalAutomationCadence(props: Props) {
  const hostId = getLoopxHostId();
  if (!props.machineAvailable) return <p role="status">{t('loopx.reportSchedule.machineUnavailable')}</p>;
  return <Editor key={JSON.stringify([hostId, props.goalId, props.token, props.writable])} {...props} hostId={hostId} />;
}
function Editor({ token, goalId, writable, hostId }: Props & { hostId: string | null }) {
  const [open, setOpen] = useState(false);
  const [read, setRead] = useState<GoalCadence | null>(null);
  const [value, setValue] = useState('');
  const [reduction, setReduction] = useState(false);
  const [plan, setPlan] = useState<CadencePreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const generation = useRef(0);
  const running = useRef(false);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => () => { generation.current++; }, []);
  const active = (id: number) => generation.current === id && getLoopxHostId() === hostId;
  const accept = (next: GoalCadence) => { setRead(next); setValue(String(next.minutes ?? 0)); setReduction(false); setPlan(null); };
  const load = async () => {
    if (running.current) { setBusy(true); return; }
    const id = ++generation.current;
    running.current = true; setBusy(true); setError(null); setUncertain(false); setRead(null); setPlan(null); setSaved(false);
    try { const next = await readGoalCadence(token, goalId, hostId); if (active(id)) accept(next); }
    catch (e) { if (active(id)) setError(e instanceof Error ? e.message : String(e)); }
    finally { running.current = false; setBusy(false); }
  };
  const minutes = /^\d+$/.test(value) ? Number(value) : NaN;
  const reducing = read !== null && minutes < (read.minutes ?? 0);
  const valid = Number.isSafeInteger(minutes) && minutes >= 0 && minutes <= 525600 && (!reducing || reduction);
  const act = async (apply: boolean) => {
    if (running.current || !writable || !read || !valid || (apply ? !plan : !!plan)) return;
    const id = ++generation.current;
    running.current = true; setBusy(true); setError(null); setSaved(false);
    try {
      if (apply && plan) {
        const current = await applyGoalCadence(token, plan);
        if (active(id)) { accept(current); setSaved(true); }
      } else {
        const next = await previewGoalCadence(token, read, minutes, reduction);
        if (active(id)) setPlan(next);
      }
    } catch (e) {
      if (active(id)) { setUncertain(apply); setPlan(null); setRead(null); setError(e instanceof Error ? e.message : String(e)); }
    } finally { running.current = false; setBusy(false); }
  };
  return <details className="goal-cadence report-schedule" open={open} onToggle={event => {
    if (event.currentTarget.open === open) return;
    setOpen(event.currentTarget.open);
    if (event.currentTarget.open) void load();
    else { generation.current++; setPlan(null); setRead(null); setSaved(false); setBusy(false); }
  }}>
    <summary>{t('loopx.cadence.title')}</summary>
    {open ? <div className="goal-report-schedule-body">
      <p className="goal-acceptance-note">{t('loopx.cadence.boundary')}</p>
      {busy ? <p role="status">{t('loopx.reportSchedule.loading')}</p> : null}
      {!busy && !read && !error ? <p role="status">{t('loopx.cadence.reloadRequired')}</p> : null}
      {error ? <p className="goal-failure" role="alert">{error} {uncertain ? t('loopx.cadence.writeUnknown') : ''} {t('loopx.cadence.reloadRequired')}</p> : null}
      {saved ? <p role="status">{t('loopx.cadence.saved')}</p> : null}
      {read ? <>
        <p>{read.minutes === null ? t('loopx.cadence.absent') : read.minutes === 0 ? t('loopx.cadence.zero') : t('loopx.cadence.current', read.minutes)}</p>
        {writable ? <>
          <label className="goal-task-field"><span>{t('loopx.cadence.minutes')}</span><input ref={field} type="text" inputMode="numeric" value={value} readOnly={busy || !!plan} onChange={e => { setValue(e.target.value); setReduction(false); setSaved(false); }} /></label>
          <p className="goal-acceptance-note">{t('loopx.cadence.range')}</p>
          {reducing ? <label><input type="checkbox" checked={reduction} disabled={busy || !!plan} onChange={e => setReduction(e.target.checked)} /> {t('loopx.cadence.reduction')}</label> : null}
          <div className="goal-task-action-row">
            {/* Keep the preview trigger mounted/focusable: natural Tab reaches confirm, no late focus grab. */}
            <button className="goal-task-btn" aria-disabled={busy || !!plan || !valid || minutes === read.minutes} onClick={() => { if (minutes !== read.minutes) void act(false); }}>{t('loopx.reportSchedule.preview')}</button>
            {plan ? <><button className="goal-task-btn is-primary" disabled={busy} onClick={() => void act(true)}>{t('loopx.cadence.confirm')}</button><button className="goal-task-btn" disabled={busy} onClick={() => { setPlan(null); field.current?.focus(); }}>{t('loopx.reportSchedule.edit')}</button></> : null}
          </div>
          {plan ? <p role="status">{t('loopx.cadence.preview', plan.change.min_interval_minutes)}</p> : null}
        </> : <p>{t('loopx.cadence.readOnly')}</p>}
      </> : null}
      <button className="ghost" disabled={busy} onClick={() => void load()}>{t('loopx.reportSchedule.reload')}</button>
    </div> : null}
  </details>;
}
