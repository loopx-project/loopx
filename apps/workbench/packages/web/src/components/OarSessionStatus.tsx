import { useEffect, useState } from 'react';
import type { Api } from '../api';
import { t } from '../i18n';
import { originalOarStatus, parseOarObservation, type OriginalConversation, type OriginalOarStatus } from '../loopx/original-conversations';

type Source = { source: 'core'; target: OriginalConversation; token?: string } | { source: 'thread'; id: string; api: Api };

/** Read only the selected live binding, and only while its details are open. */
export function OarSessionStatus(props: Source) {
  const target = props.source === 'core' ? props.target : undefined;
  const id = props.source === 'thread' ? props.id : undefined;
  const token = props.source === 'core' ? props.token : undefined;
  const api = props.source === 'thread' ? props.api : undefined;
  const [open, setOpen] = useState(false);
  const [revision, refresh] = useState(0);
  const [status, setStatus] = useState<OriginalOarStatus | null | 'loading' | 'error'>('loading');
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setStatus('loading');
    const read = props.source === 'core' ? originalOarStatus(props.target, props.token, controller.signal)
      : props.api.threadOarStatus(props.id, controller.signal).then(raw => parseOarObservation(raw, 'thread', props.id));
    void read.then(
      value => { if (!controller.signal.aborted) setStatus(value); },
      () => { if (!controller.signal.aborted) setStatus('error'); },
    );
    return () => controller.abort();
  }, [open, revision, target, id, api, token]);

  const label = status === 'loading' ? t('common.loading')
    : status === 'error' ? t('oarStatus.unavailable')
    : status === null ? t('oarStatus.unbound')
    : [status.kind === 'running' && status.phase ? t(`oarStatus.${status.phase}`) : t(`status.${status.kind}`),
      status.kind === 'idle' && status.lastOutcome && t(`oarStatus.${status.lastOutcome}`),
      status.contextPercent !== undefined && t('oarStatus.context', Math.round(status.contextPercent))].filter(Boolean).join(' · ');
  return <details className="oar-session-status" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>{t('oarStatus.title')}</summary>
    {open && <>
      <p role={status === 'error' ? 'alert' : 'status'}>{label}</p>
      {status && typeof status === 'object' && <>
        {status.persistenceDegraded && <p>{status.failedRecordCount
          ? t('oarStatus.failedRecords', status.failedRecordCount) : t('oarStatus.persistenceDegraded')}</p>}
        {status.model && <p>{t('oarStatus.reportedModel', status.model)}</p>}
        {status.effort && <p>{t('oarStatus.reportedEffort', status.effort)}</p>}
      </>}
      <button className="text-btn" type="button" disabled={status === 'loading'} onClick={() => refresh(n => n + 1)}>
        {t(status === 'error' ? 'common.retry' : 'loopx.goal.refresh')}
      </button>
    </>}
  </details>;
}
