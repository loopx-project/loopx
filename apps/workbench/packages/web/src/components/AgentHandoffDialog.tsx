import { useEffect, useRef, useState } from 'react';
import type { Thread } from '../api';
import { localeTag, t } from '../i18n';
import { applyAgentHandoff, LoopxError, previewAgentHandoff, type AgentHandoff, type AgentHandoffPreview, type HandoffCadence } from '../loopx/launch';
import { Dialog } from './Dialog';
import { HandoffTasks } from './ManagedExecutorHandoff';
import { HandoffChoice, HandoffModel, HandoffPermission, HandoffPicker, type HandoffSelection } from './HandoffPicker';

function failure(err: unknown) {
  switch (err instanceof LoopxError ? err.code : '') {
    case 'handoff_destination': return t('loopx.switch.modelChanged');
    case 'handoff_owner': case 'handoff_local_only': return t('loopx.handoff.owner');
    case 'handoff_subscription': return t('loopx.handoff.subscriptionError');
    case 'handoff_busy': return t('loopx.handoff.busy');
    case 'handoff_changed': return t('loopx.handoff.changed');
    case 'handoff_conflict': return t('loopx.handoff.conflict');
    case 'handoff_original': return t('loopx.handoff.original');
    case 'handoff_recheck': return t('loopx.handoff.checkRead');
    case 'handoff_pending': return t('loopx.handoff.pending');
    case 'handoff_unread': return t('loopx.handoff.unread');
    case 'handoff_binding': case 'handoff_incomplete': return t('loopx.handoff.binding');
    case 'handoff_cadence': return t('loopx.handoff.cadenceError');
    case 'handoff_prepare': return t('loopx.handoff.preparationError');
    case 'handoff_launch_guard': return t('loopx.handoff.launchGuard');
    case 'handoff_activation': return t('loopx.handoff.activationError');
    case 'handoff_continuation': return t('loopx.handoff.continuation');
    case 'handoff_host_wake': return t('loopx.handoff.hostWakeBlocked');
    case 'handoff_release': return t('loopx.handoff.release');
    case 'handoff_selection': case 'handoff_executor': return t('loopx.handoff.executor');
    case 'handoff_quota': return t('loopx.handoff.quota');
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

export function AgentHandoffDialog({ thread, token, onClose, onOpen, onOpenConflict }: {
  thread: Thread; token: string; onClose: () => void; onOpen: (result: AgentHandoff) => void;
  onOpenConflict?: (goalId: string) => void;
}) {
  const [review, setPreview] = useState<AgentHandoffPreview & { threadId: string }>();
  const preview = review?.threadId === thread.id ? review : undefined;
  const [model, setModel] = useState('');
  const [effort, setEffort] = useState('');
  const [subscription, setSubscription] = useState('');
  const [selection, setSelection] = useState<HandoffSelection>({ id: '' });
  const [autoContinue, setAutoContinue] = useState(true);
  const [error, setError] = useState('');
  const [errorCode, setErrorCode] = useState('');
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
    setErrorCode('');
    previewAgentHandoff(token, thread.id, controller.signal).then(value => {
      if (controller.signal.aborted) return;
      if (value.handoff?.phase === 'completed') return current.current(value.handoff);
      const first = value.models[0];
      setSelection({ id: value.handoff?.destination?.executor ?? value.destinations?.[0]?.from ?? '' });
      setModel(value.handoff?.model ?? first.id);
      setSubscription(value.handoff?.subscriptionSlot ?? '');
      setEffort(value.handoff?.effort ?? (first.efforts.includes('high') ? 'high' : first.efforts[0]));
      if (value.handoff?.autoContinue !== undefined) setAutoContinue(value.handoff.autoContinue);
      setPreview({ ...value, threadId: thread.id });
    }).catch(err => {
      if (!controller.signal.aborted) {
        setErrorCode(err instanceof LoopxError && err.code ? err.code : '');
        setError(failure(err));
      }
    });
    return () => { visible.current = false; controller.abort(); };
  }, [thread.id, token, attempt]);

  const wake = preview?.continuation;
  const stopping = wake && [(wake.hostWake || wake.parked) && t('loopx.handoff.hostWake'), wake.resume && t('auto.resume'),
    wake.autoHandover && t('loopx.handoff.autoHandover'), wake.schedules > 0 && t('loopx.handoff.schedules', wake.schedules)]
    .filter(Boolean).join(' · ');
  const options = preview?.models.find(item => item.id === model)?.efforts ?? [];
  const reader = preview?.destinations?.[0]?.from;
  const external = !!preview?.handoff?.destination || (!!reader && selection.id !== reader);
  const target = preview?.destinations?.find(d => d.id === selection.id);
  const destination = preview?.handoff?.destination ?? (external && target?.available && selection.choice ? {
    executor: selection.id, model: selection.choice.value, effort: selection.choice.effort ?? null,
    permissionMode: target.permissionMode, confirmUnrestricted: target.unrestricted,
  } : undefined);
  const submit = async () => {
    if (error) { setAttempt(n => n + 1); return; }
    if (!preview || running || (external && !destination)) return;
    setRunning(true);
    try {
      const result = await applyAgentHandoff(token, thread.id, {
        ...(preview.resumeRead && { resumeRead: preview.resumeRead }),
        model, effort, destination, revision: preview.revision, autoContinue, ...(subscription ? { subscriptionSlot: subscription } : {}),
      });
      if (visible.current) current.current(result.handoff);
    } catch (err) {
      if (!visible.current) return;
      setErrorCode(err instanceof LoopxError && err.code ? err.code : '');
      setError(failure(err));
      setRunning(false);
    }
  };
  const reviewing = !running && !error;
  const locked = !reviewing || Boolean(preview?.handoff);
  const showTasks = !running && (!preview?.handoff || preview.handoff.phase === 'reading');
  const readerSettings = preview && <>
    {(subscription || !!preview.subscriptionSlots?.length) && <HandoffChoice label={t('loopx.handoff.subscription')}
      items={[{ id: '', label: t('loopx.handoff.accountDefault') },
        ...(preview.subscriptionSlots ?? []).map(id => ({ id, label: id }))]}
      value={subscription} locked={locked} onChange={setSubscription} />}
    <HandoffModel models={preview.models} model={model} effort={effort} locked={locked}
      onChange={(id, level) => { setModel(id); setEffort(level ?? ''); }} />
  </>;
  return <Dialog className="agent-handoff" danger={!error && destination?.confirmUnrestricted} title={t('loopx.handoff.title')}
    confirmLabel={error ? t('loopx.handoff.recheck') : running ? t('loopx.handoff.progress')
      : preview?.resumeRead ? t('loopx.handoff.resumeRead') : t(destination?.confirmUnrestricted ? 'loopx.switch.confirm' : preview?.handoff ? 'loopx.handoff.resume' : 'loopx.handoff.confirm')}
    confirmDisabled={!error && (!preview || running || !options.includes(effort) || (external && !destination))}
    hideCancel={running} onCancel={onClose} onConfirm={() => void submit()}>
    <div className="agent-handoff-content" aria-busy={!preview && !error}>
      {preview ? <>
        <div className="handoff-origin">
          <strong>{thread.title}</strong>
          <span>{t('loopx.handoff.identity')} · {preview.agentId}</span>
          {preview.updatedAt && <time dateTime={preview.updatedAt}>{t('loopx.handoff.updated')}{' '}
            {new Date(preview.updatedAt).toLocaleString(localeTag(), { dateStyle: 'short', timeStyle: 'short' })}</time>}
          {showTasks && <HandoffTasks token={token} source={preview} />}
        </div>
        {preview.handoff?.destination ? <>
          <div className="agent-handoff-row"><span>{t('loopx.switch.target')}</span>
            <strong>{[destination?.executor, destination?.model, destination?.effort].filter(Boolean).join(' · ')}</strong></div>
          <HandoffPermission currentPermission="read_only" permissionMode={preview.handoff.destination.permissionMode}
            lowersPermission={false} label={selection.id} subscriptions={false} />
        </> : !preview.handoff && !!preview.destinations?.length && <HandoffPicker token={token}
          reader={reader} goalId={preview.goalId} destinations={preview.destinations} locked={locked}
          selection={selection} change={setSelection} />}
        {external ? <details className="handoff-reader">
          <summary>{t('loopx.switch.verify')}<span>{[reader, subscription].filter(Boolean).join(' · ')}</span></summary>
          <p className="agent-handoff-note">{t('loopx.switch.reader')}</p>
          {readerSettings}
        </details> : readerSettings}
        {stopping && <div className="agent-handoff-row"><span>{t('loopx.handoff.stopping')}</span><strong>{stopping}</strong></div>}
        <div className="agent-handoff-row">
          <span>{t('loopx.handoff.managedContinue')}
            {autoContinue && preview.cadence && <small className="agent-handoff-cadence">{cadenceLabel(preview.cadence)}</small>}
          </span>
          <button type="button" role="switch" aria-label={t('loopx.handoff.managedContinue')} aria-checked={autoContinue}
            className="ghost" disabled={locked} onClick={() => setAutoContinue(v => !v)}>
            <span aria-hidden="true" className={autoContinue ? 'switch on' : 'switch'}><span className="switch-knob" /></span>
          </button>
        </div>
      </> : !error && <p role="status">{t('loopx.handoff.checking')}</p>}
    </div>
    {running && <button type="button" className="ghost" onClick={onClose}>{t('loopx.handoff.background')}</button>}
    {errorCode === 'handoff_conflict' && onOpenConflict && (preview?.goalId ?? thread.loopx?.goalId) && (
      <button type="button" className="ghost" data-open-conflict="true"
        onClick={() => onOpenConflict((preview?.goalId ?? thread.loopx?.goalId)!)}>{t('loopx.handoff.open')}</button>
    )}
    {error ? <p role="alert">{error}</p> : <p role="status" className="agent-handoff-note">{t(preview?.handoff?.phase === 'activating' ? 'loopx.handoff.activationError' : running ? 'loopx.handoff.reading' : preview?.resumeRead ? 'loopx.handoff.queued' : 'loopx.handoff.about')}</p>}
  </Dialog>;
}
