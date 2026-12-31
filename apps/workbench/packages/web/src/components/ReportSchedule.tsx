import { getLoopxHostId } from '../loopx/host-url';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { applyReportSchedule, changeReportSchedule, previewReportSchedule, readReportSchedule, ReportScheduleError, reportWeekdays,
  type ReportScheduleRead, type ReportSchedulePlan, type ScheduleFields } from '../loopx/report-schedule';

/** Mounted per Goal; collapsing/unmounting invalidates any late response, never retries a write. */
type Props = { token: string | undefined; goalId: string; readOnly: boolean; machineAvailable?: boolean };
export function ReportSchedule(props: Props) {
  const hostId = getLoopxHostId();
  if (props.machineAvailable === false) return <p role="status">{t('loopx.reportSchedule.machineUnavailable')}</p>;
  return <ScheduleEditor key={hostId ?? 'local'} {...props} hostId={hostId} />;
}
function ScheduleEditor({ token, goalId, readOnly, hostId }: Props & { hostId: string | null }) {
  const [open, setOpen] = useState(false);
  const [read, setRead] = useState<ReportScheduleRead | null>(null);
  const [fields, setFields] = useState<ScheduleFields | null>(null);
  const [plan, setPlan] = useState<ReportSchedulePlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const generation = useRef(0);
  const confirmation = useRef<HTMLParagraphElement>(null);
  const timeField = useRef<HTMLInputElement>(null);
  const focusStep = useRef<{ id: number; source: HTMLElement; target: 'confirm' | 'edit' } | null>(null);
  useEffect(() => {
    if (typeof document === 'undefined') return () => { generation.current++; };
    const cancel = () => { focusStep.current = null; };
    const moved = (event: Event) => {
      // Disabling the submitting button can leave focus on body; an intentional move cancels handoff.
      if (focusStep.current && event.target !== focusStep.current.source && (event.type === 'pointerdown' || event.target !== document.body)) cancel();
    };
    document.addEventListener('focusin', moved);
    document.addEventListener('pointerdown', moved);
    window.addEventListener('blur', cancel);
    return () => {
      generation.current++; cancel();
      document.removeEventListener('focusin', moved);
      document.removeEventListener('pointerdown', moved);
      window.removeEventListener('blur', cancel);
    };
  }, []);
  useLayoutEffect(() => {
    const step = focusStep.current;
    if (!step || busy) return;
    focusStep.current = null;
    if (!open || step.id !== generation.current || getLoopxHostId() !== hostId || !document.hasFocus()
      || (document.activeElement !== document.body && document.activeElement !== step.source)) return;
    (step.target === 'confirm' ? confirmation.current : timeField.current)?.focus();
  }, [plan, busy, open, hostId]);
  const load = async () => {
    const id = ++generation.current;
    setBusy(true); setError(null); setRead(null); setPlan(null); setFields(null);
    try {
      const next = await readReportSchedule(token, goalId, hostId);
      if (generation.current !== id) return;
      setRead(next); setFields(next.fields);
    } catch (cause) { if (generation.current === id) { setSaved(false); setError(String(cause instanceof Error ? cause.message : cause)); } }
    finally { if (generation.current === id) setBusy(false); }
  };
  const change = (patch: Partial<ScheduleFields>) => { setFields(f => f && { ...f, ...patch }); setPlan(null); setSaved(false); };
  const act = async (apply: boolean, source?: HTMLButtonElement) => {
    if (!read || !fields || !read.configuration || readOnly || busy) return;
    const id = ++generation.current;
    focusStep.current = !apply && source && document.activeElement === source && document.hasFocus()
      ? { id, source, target: 'confirm' } : null;
    setBusy(true); setError(null); setSaved(false);
    try {
      if (apply && plan) {
        await applyReportSchedule(token, goalId, plan);
        if (generation.current !== id) return;
        setSaved(true);
        await load();
      } else {
        const next = await previewReportSchedule(token, goalId, read, changeReportSchedule(read.configuration, fields));
        if (generation.current === id) setPlan(next);
      }
    } catch (cause) {
      if (generation.current !== id) return;
      setPlan(null); setRead(null); setFields(null);
      setError(`${cause instanceof ReportScheduleError && cause.sourceWritten ? t('loopx.reportSchedule.partial') + ' ' : ''}${cause instanceof Error ? cause.message : String(cause)}`);
    } finally { if (generation.current === id) setBusy(false); }
  };
  const editable = read?.reason === 'editable' && fields && !readOnly;
  const unchanged = fields && read?.fields && JSON.stringify(fields) === JSON.stringify(read.fields);
  return <details className="report-schedule" open={open} onToggle={event => {
    const next = event.currentTarget.open;
    if (next === open) return;
    setOpen(next); setSaved(false);
    if (next) void load();
    else { generation.current++; setPlan(null); setRead(null); setFields(null); setBusy(false); }
  }}>
    <summary>{t('loopx.reportSchedule.title')}</summary>
    {open ? <div className="goal-report-schedule-body">
      {busy ? <p role="status">{t('loopx.reportSchedule.loading')}</p> : null}
      {error ? <p className="goal-failure" role="alert">{error} {t('loopx.reportSchedule.reloadRequired')}</p> : null}
      {saved ? <p role="status">{t('loopx.reportSchedule.saved')}</p> : null}
      {read ? <>
        {read.reason !== 'editable' ? <p>{t(`loopx.reportSchedule.${read.reason}`)}</p> : null}
        {read.configuration ? <p className="goal-acceptance-note">{String(read.configuration.timezone ?? '')} · {read.configuration.enabled === true ? t('loopx.reportSchedule.enabled') : t('loopx.reportSchedule.paused')}</p> : null}
        {readOnly ? <p>{t('loopx.reportSchedule.readOnly')}</p> : null}
        {editable ? <>
          {!plan ? <fieldset disabled={busy}>
            <legend>{t('loopx.reportSchedule.frequency')}</legend>
            <div className="report-schedule-frequency">{(['DAILY', 'WEEKLY'] as const).map(value => <label key={value}><input type="radio" name={`report-frequency-${goalId}`} checked={fields.frequency === value} onChange={() => change({ frequency: value })} />{t(value === 'DAILY' ? 'loopx.reportSchedule.daily' : 'loopx.reportSchedule.weekly')}</label>)}</div>
            {fields.frequency === 'WEEKLY' ? <div className="report-schedule-days" role="group" aria-label={t('loopx.reportSchedule.weekday')}>
              {reportWeekdays.map((day, i) => <button type="button" className="goal-task-btn" aria-pressed={fields.day.split(',').includes(day)} key={day} onClick={() => change({ day: reportWeekdays.filter(d => d === day ? !fields.day.split(',').includes(d) : fields.day.split(',').includes(d)).join(',') })}>{t('loopx.reportSchedule.day', i)}</button>)}
            </div> : null}
            {fields.frequency === 'WEEKLY' ? <><button type="button" className="goal-task-btn" onClick={() => change({ day: 'MO,TU,WE,TH,FR' })}>{t('loopx.reportSchedule.weekdays')}</button><p className="goal-acceptance-note">{t('loopx.reportSchedule.deliveryDays')}</p>{!fields.day ? <p role="status">{t('loopx.reportSchedule.chooseDay')}</p> : null}</> : null}
            <label className="goal-task-field"><span>{t('loopx.reportSchedule.time')}</span><input ref={timeField} type="time" required value={fields.time} onChange={e => change({ time: e.target.value })} /></label>
            <label className="goal-task-field"><span>{t('loopx.reportSchedule.startDate')}</span><input type="date" value={fields.startDate} onChange={e => change({ startDate: e.target.value })} /></label>
          </fieldset> : null}
          {plan ? <div role="status"><p ref={confirmation} tabIndex={-1}>{t('loopx.reportSchedule.confirmHint')}</p><p>{fields.frequency === 'DAILY' ? t('loopx.reportSchedule.daily') : `${t('loopx.reportSchedule.weekly')} ${fields.day.split(',').map(day => t('loopx.reportSchedule.day', reportWeekdays.indexOf(day))).join(' · ')}`} · {fields.time} · {String(read.configuration?.timezone)}{fields.startDate ? ` · ${fields.startDate}` : ''}</p></div> : null}
          <div className="goal-task-action-row">
            {plan ? <><button className="goal-task-btn is-primary" disabled={busy} onClick={() => void act(true)}>{t('loopx.reportSchedule.confirm')}</button><button className="goal-task-btn" disabled={busy} onClick={event => {
              focusStep.current = document.activeElement === event.currentTarget && document.hasFocus()
                ? { id: generation.current, source: event.currentTarget, target: 'edit' } : null;
              setPlan(null);
            }}>{t('loopx.reportSchedule.edit')}</button></> : <button className="goal-task-btn" disabled={busy || Boolean(unchanged) || !fields.time || (fields.frequency === 'WEEKLY' && !fields.day)} onClick={event => void act(false, event.currentTarget)}>{t('loopx.reportSchedule.preview')}</button>}
          </div>
        </> : null}
      </> : null}
      <button className="ghost" disabled={busy} onClick={() => { setSaved(false); void load(); }}>{t('loopx.reportSchedule.reload')}</button>
    </div> : null}
  </details>;
}
