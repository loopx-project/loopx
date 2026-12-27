import { useId, useState } from 'react';
import { t } from '../i18n';

/** A form encoder, not a scheduler: Core still admits and evaluates the condition. */
export function localResumeTime(date: string, time: string): string | null {
  if (!/^[1-9]\d{3}-\d{2}-\d{2}$/.test(date) || !/^\d{2}:\d{2}(?::\d{2})?$/.test(time)) return null;
  const [year, month, day] = date.split('-').map(Number);
  const [hour, minute, second = 0] = time.split(':').map(Number);
  const instant = new Date(year, month - 1, day, hour, minute, second);
  const sameWallTime = (value: Date) => value.getFullYear() === year && value.getMonth() === month - 1
    && value.getDate() === day && value.getHours() === hour && value.getMinutes() === minute && value.getSeconds() === second;
  if (!sameWallTime(instant)) return null; // Includes nonexistent local times during a clock change.
  // An overlapping local hour needs an explicit offset; never silently choose one occurrence.
  for (const days of [-1, 1]) {
    const nearbyOffset = new Date(instant.getTime() + days * 86400000).getTimezoneOffset();
    const alternate = new Date(instant.getTime() + (nearbyOffset - instant.getTimezoneOffset()) * 60000);
    if (alternate.getTime() !== instant.getTime() && sameWallTime(alternate)) return null;
  }
  const iso = instant.toISOString();
  return /^\d{4}-/.test(iso) ? `resume_at:${iso.replace('.000Z', 'Z')}` : null;
}

function localZone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone;
}

function initialTime(value: string) {
  if (!/^resume_at:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return null;
  const date = new Date(value.slice('resume_at:'.length));
  if (!Number.isFinite(date.getTime())) return null;
  const pad = (n: number) => String(n).padStart(2, '0');
  return { date: `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`,
    time: `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}` };
}

/** Mounted for one scoped defer draft. Opening it never changes an existing condition. */
export function TodoResumeCondition({ value, onChange, taskIds, disabled = false }: {
  value: string; onChange: (value: string) => void; taskIds: string[]; disabled?: boolean;
}) {
  const id = useId();
  const [initial] = useState(() => initialTime(value));
  const [timed, setTimed] = useState(() => Boolean(initial) || !value);
  const [date, setDate] = useState(initial?.date ?? '');
  const [time, setTime] = useState(initial?.time ?? '');
  const [raw, setRaw] = useState(value);
  const [timedValue, setTimedValue] = useState(initial ? value : '');
  const [edited, setEdited] = useState(false);
  // A redraw can happen in another time zone without a new wall-time edit.
  const [draftZone, setDraftZone] = useState(localZone);
  const changeTime = (nextDate: string, nextTime: string) => {
    setDraftZone(localZone());
    setDate(nextDate); setTime(nextTime); setEdited(true);
    const encoded = localResumeTime(nextDate, nextTime) ?? '';
    setTimedValue(encoded); onChange(encoded);
  };
  const switchMode = (next: boolean) => {
    if (next === timed) return;
    setTimed(next); setEdited(false);
    onChange(next ? timedValue : raw);
  };
  return <div data-todo-resume-condition="true">
    <div className="goal-task-action-row" role="group" aria-label={t('loopx.tasks.field.resumeWhen')}>
      <button type="button" className="goal-task-btn" aria-pressed={timed} disabled={disabled} onClick={() => switchMode(true)}>{t('loopx.tasks.defer.atTime')}</button>
      <button type="button" className="goal-task-btn" aria-pressed={!timed} disabled={disabled} onClick={() => switchMode(false)}>{t('loopx.tasks.defer.condition')}</button>
    </div>
    {timed ? <>
      <div className="goal-task-create-grid">
        <label className="goal-task-field"><span>{t('loopx.tasks.defer.date')}</span><input type="date" value={date} disabled={disabled} onChange={e => changeTime(e.target.value, time)} /></label>
        <label className="goal-task-field"><span>{t('loopx.tasks.defer.time')}</span><input type="time" step="1" value={time} disabled={disabled} onChange={e => changeTime(date, e.target.value)} /></label>
      </div>
      <p>{t('loopx.tasks.defer.zone', timedValue ? draftZone : localZone())}</p>
      {edited && !localResumeTime(date, time) && <p role="alert" className="goal-failure">{t('loopx.tasks.defer.invalid')}</p>}
    </> : <label className="goal-task-field">
      <span>{t('loopx.tasks.field.resumeWhen')}</span>
      <input type="text" value={value} disabled={disabled} list={id} placeholder={t('loopx.tasks.field.resumeWhenPlaceholder')}
        onChange={e => { setRaw(e.target.value); onChange(e.target.value); }} />
      <datalist id={id}>{taskIds.map(taskId => <option key={taskId} value={`todo_done:${taskId}`} />)}</datalist>
    </label>}
  </div>;
}
