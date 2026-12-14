import { useEffect, useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { durationLabel, runSummary, type Step } from '../timeline';
import { ActivityIcon, IconChevron } from './icons';

/** Tick only the label while work is in progress. A closed turn needs both timestamps. */
export function useWorkDuration(live: boolean, startedAt?: string | null, endedAt?: string | null): string {
  const [now, setNow] = useState(() => new Date(Date.now()).toISOString());
  useEffect(() => {
    if (!live || !startedAt) return;
    const tick = () => setNow(new Date(Date.now()).toISOString());
    tick();
    const timer = setInterval(tick, 1000);
    const hasDoc = typeof document !== 'undefined' && typeof document.addEventListener === 'function';
    if (hasDoc) document.addEventListener('visibilitychange', tick);
    return () => {
      clearInterval(timer);
      if (hasDoc) document.removeEventListener('visibilitychange', tick);
    };
  }, [live, startedAt]);

  if (!startedAt || !Number.isFinite(Date.parse(startedAt))) return '';
  if (live) return durationLabel(startedAt, now);
  return endedAt && Date.parse(endedAt) > Date.parse(startedAt) ? durationLabel(startedAt, endedAt) : '';
}

/** Keep one action visible. The caller also keeps any actions in flight outside the disclosure. */
export const RUN_FOLD_MIN = 2;

export function WorkRun({ steps, children }: { steps: Step[]; children: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  const summary = runSummary(steps);
  return (
    <div className="step-run">
      <button type="button" className="step-head run-head" onClick={() => setOpen(v => !v)} aria-expanded={open}>
        <ActivityIcon kind={summary.kind} />
        <span className="run-title">{summary.text}</span>
        <IconChevron size={13} open={open} />
      </button>
      {open && <div className="run-body">{children()}</div>}
    </div>
  );
}

export function ResourceStatus({ resource }: { resource: { loading: boolean; error: boolean; retry: () => void } }) {
  if (resource.error) return <div className="history-status" role="status"><span>{t('view.detailFailed')}</span><button type="button" className="text-btn" onClick={resource.retry}>{t('common.retry')}</button></div>;
  if (resource.loading) return <div className="history-status" role="status">{t('common.loading')}</div>;
  return null;
}

export function HistoryMore({ disabled, onClick }: { disabled?: boolean; onClick: () => void }) {
  return <button type="button" className="text-btn history-more" disabled={disabled} onClick={onClick}>{t('view.detailMore')}</button>;
}
