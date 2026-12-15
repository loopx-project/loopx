import { useEffect, useRef, useState } from 'react';
import type { Thread } from '../api';
import { localeTag, t } from '../i18n';
import { applyAgentHandoff, LoopxError, previewAgentHandoff, type AgentHandoff, type AgentHandoffPreview, type HandoffCadence } from '../loopx/launch';
import { Dialog } from './Dialog';
import { Popover } from './Popover';
import { IconCheck, IconChevron } from './icons';

function failure(err: unknown) {
  switch (err instanceof LoopxError ? err.code : '') {
    case 'handoff_owner': case 'handoff_local_only': return t('loopx.handoff.owner');
    case 'handoff_subscription': return t('loopx.handoff.subscriptionError');
    case 'handoff_busy': return t('loopx.handoff.busy');
    case 'handoff_changed': return t('loopx.handoff.changed');
    case 'handoff_conflict': return t('loopx.handoff.conflict');
    case 'handoff_original': return t('loopx.handoff.original');
    case 'handoff_pending': return t('loopx.handoff.pending');
    case 'handoff_unread': return t('loopx.handoff.unread');
    case 'handoff_binding': case 'handoff_incomplete': return t('loopx.handoff.binding');
    case 'handoff_cadence': return t('loopx.handoff.cadenceError');
    case 'handoff_prepare': return t('loopx.handoff.preparationError');
    case 'handoff_activation': return t('loopx.handoff.activationError');
    case 'handoff_continuation': return t('loopx.handoff.continuation');
    case 'handoff_host_wake': return t('loopx.handoff.hostWakeBlocked');
    case 'handoff_release': return t('loopx.handoff.release');
    case 'handoff_selection': case 'handoff_executor': return t('loopx.handoff.executor');
    case 'handoff_receiver': return t('loopx.handoff.receiver');
    default: return t('loopx.handoff.failed');
  }
}

export function cadenceLabel(cadence: HandoffCadence, { showNext = true } = {}) {
  const minutes = cadence.minIntervalMinutes;
  if (!minutes) return t('loopx.handoff.adaptive');
  const unit = minutes % 60 === 0 ? 'hour' : 'minute';
  const value = unit === 'hour' ? minutes / 60 : minutes;
  const duration = new Intl.NumberFormat(localeTag(), { style: 'unit', unit, unitDisplay: 'long' }).format(value);
  const next = showNext && cadence.eligibleNow === false && cadence.nextEligibleAtMs
    ? new Date(cadence.nextEligibleAtMs).toLocaleString(localeTag(), { dateStyle: 'short', timeStyle: 'short' }) : null;
  return t('loopx.handoff.minimum', duration) + (next ? ' · ' + t('loopx.handoff.earliest', next) : '');
}

export function HandoffChoice({ label, items, value, onChange, locked, placeholder }: {
  label: string; items: Array<{ id: string; label: string }>; value: string; onChange: (id: string) => void; locked: boolean; placeholder?: string;
}) {
  const current = items.find(item => item.id === value)?.label ?? placeholder ?? value;
  return <div className="agent-handoff-row"><span>{label}</span>
    <Popover label={label} triggerLabel={`${label} · ${current}`} align="end" placement="below" disabled={locked}
      triggerClassName="ghost" trigger={<>{current}{!locked && <IconChevron open size={14} />}</>}>
      {close => items.map(item => <button type="button" key={item.id} className="pop-item compact"
        onClick={() => { onChange(item.id); close(); }} aria-pressed={item.id === value}>
        <span className="pop-item-label">{item.label}</span>{item.id === value && <IconCheck size={15} />}
      </button>)}
    </Popover>
  </div>;
}

export function AgentHandoffDialog({ thread, token, onClose, onOpen }: {
  thread: Thread; token: string; onClose: () => void; onOpen: (result: AgentHandoff) => void;
}) {
  const [preview, setPreview] = useState<AgentHandoffPreview>();
  const [model, setModel] = useState('');
  const [effort, setEffort] = useState('');
  const [subscription, setSubscription] = useState('');
  const [autoContinue, setAutoContinue] = useState(true);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [running, setRunning] = useState(false);
  const visible = useRef(true);
  const current = useRef(onOpen);
  current.current = onOpen;

  useEffect(() => {
    visible.current = true;
    const controller = new AbortController();
    setPreview(undefined);
    setError('');
    previewAgentHandoff(token, thread.id, controller.signal).then(value => {
      if (controller.signal.aborted) return;
      if (value.handoff?.phase === 'completed') return current.current(value.handoff);
      const first = value.models[0];
      setModel(value.handoff?.model ?? first.id);
      setSubscription(value.handoff?.subscriptionSlot ?? '');
      setEffort(value.handoff?.effort ?? (first.efforts.includes('high') ? 'high' : first.efforts[0]));
      if (value.handoff?.autoContinue !== undefined) setAutoContinue(value.handoff.autoContinue);
      setPreview(value);
    }).catch(err => { if (!controller.signal.aborted) setError(failure(err)); });
    return () => { visible.current = false; controller.abort(); };
  }, [thread.id, token, attempt]);

  const wake = preview?.continuation;
  const stopping = wake && [(wake.hostWake || wake.parked) && t('loopx.handoff.hostWake'), wake.resume && t('auto.resume'),
    wake.autoHandover && t('loopx.handoff.autoHandover'), wake.schedules > 0 && t('loopx.handoff.schedules', wake.schedules)]
    .filter(Boolean).join(' · ');
  const options = preview?.models.find(item => item.id === model)?.efforts ?? [];
  const submit = async () => {
    if (error) { setAttempt(n => n + 1); return; }
    if (!preview || running) return;
    setRunning(true);
    try {
      const result = await applyAgentHandoff(token, thread.id, {
        model, effort, revision: preview.revision, autoContinue, ...(subscription ? { subscriptionSlot: subscription } : {}),
      });
      if (visible.current) current.current(result.handoff);
    } catch (err) {
      if (!visible.current) return;
      setError(failure(err));
      setRunning(false);
    }
  };
  const locked = running || Boolean(preview?.handoff) || Boolean(error);
  return <Dialog className="agent-handoff" title={t('loopx.handoff.title')}
    confirmLabel={error ? t('common.retry') : running ? t('loopx.handoff.progress') : t(preview?.handoff ? 'loopx.handoff.resume' : 'loopx.handoff.confirm')}
    confirmDisabled={!error && (!preview || running || !options.includes(effort))}
    hideCancel={running} onCancel={onClose} onConfirm={() => void submit()}>
    <p className="dialog-message">{thread.title}</p>
    <div className="agent-handoff-content" aria-busy={!preview && !error}>
      {preview ? <>
        <div className="agent-handoff-row"><span>{t('loopx.handoff.identity')}</span><strong>{preview.agentId}</strong></div>
        {preview.updatedAt && <div className="agent-handoff-row"><span>{t('loopx.handoff.updated')}</span>
          <time dateTime={preview.updatedAt}>{new Date(preview.updatedAt).toLocaleString(localeTag(), { dateStyle: 'medium', timeStyle: 'short' })}</time></div>}
        {stopping && <div className="agent-handoff-row"><span>{t('loopx.handoff.stopping')}</span><strong>{stopping}</strong></div>}
        {(subscription || !!preview.subscriptionSlots?.length) && <HandoffChoice label={t('loopx.handoff.subscription')}
          items={[{ id: '', label: t('loopx.handoff.accountDefault') },
            ...(preview.subscriptionSlots ?? []).map(id => ({ id, label: id }))]}
          value={subscription} locked={locked} onChange={setSubscription} />}
        <HandoffChoice label={t('statusPanel.model')} items={preview.models} value={model} locked={locked}
          onChange={id => {
            const levels = preview.models.find(item => item.id === id)!.efforts;
            setModel(id);
            if (!levels.includes(effort)) setEffort(levels[0]);
          }} />
        <HandoffChoice label={t('teams.effort')} items={options.map(id => ({ id, label: id }))} value={effort} locked={locked} onChange={setEffort} />
        <div className="agent-handoff-row">
          <span>{t('loopx.handoff.managedContinue')}</span>
          <button type="button" role="switch" aria-label={t('loopx.handoff.managedContinue')} aria-checked={autoContinue}
            className="ghost" disabled={locked} onClick={() => setAutoContinue(v => !v)}>
            <span aria-hidden="true" className={autoContinue ? 'switch on' : 'switch'}><span className="switch-knob" /></span>
          </button>
        </div>
        {autoContinue && preview.cadence && <div className="agent-handoff-cadence">{cadenceLabel(preview.cadence)}</div>}
      </> : !error && <p role="status">{t('loopx.handoff.checking')}</p>}
    </div>
    {running && <button type="button" className="ghost" onClick={onClose}>{t('loopx.handoff.background')}</button>}
    {error ? <p role="alert">{error}</p> : <p role="status" className="agent-handoff-note">{t(preview?.handoff?.phase === 'activating' ? 'loopx.handoff.activationError' : running ? 'loopx.handoff.reading' : 'loopx.handoff.about')}</p>}
  </Dialog>;
}
