import { createContext, useContext, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import {
  fetchReviewedModels, handoffManagedSession, managedHandoffDestination, managedHandoffSource,
  OriginalConversationReadError, type ManagedLaunchOption, type OriginalConversation,
} from '../loopx/original-conversations';
import { HandoffChoice } from './AgentHandoffDialog';
import { Dialog } from './Dialog';

export const ManagedHandoffOwner = createContext(false);

type Destination = NonNullable<Awaited<ReturnType<typeof managedHandoffDestination>>>;
type Props = {
  source: OriginalConversation;
  token: string;
  blocked: boolean;
  onPending: (active: boolean) => void;
  onRead: (row: OriginalConversation) => void;
};

export function ManagedExecutorHandoff(props: Props) {
  const owner = useContext(ManagedHandoffOwner);
  const { source, token, blocked } = props;
  const [destination, setDestination] = useState<Destination | null>(null);
  const [review, setReview] = useState<OriginalConversation>();
  const eligible = owner && managedHandoffSource(source);
  useLayoutEffect(() => {
    setDestination(null);
    setReview(undefined);
    if (!eligible) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    void managedHandoffDestination(token, signal).then(option => {
      if (!signal.aborted) setDestination(option);
    }).catch(() => {});
    return () => controller.abort();
  }, [eligible, token, source.goalId, source.instance, source.agentId, source.sessionId]);
  if (!eligible || !destination) return null;
  return <>
    <button type="button" className="ghost" data-managed-handoff="true"
      disabled={blocked || !destination.available} onClick={() => setReview(source)}>
      {t('loopx.switch.open', destination.label)}
    </button>
    {!destination.available && <span className="original-control-reason">
      {t(destination.supported ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')}
    </span>}
    {review && createPortal(<ManagedHandoffReview {...props} source={review} destination={destination}
      blocked={blocked || review.updatedAt !== source.updatedAt} close={() => setReview(undefined)} />, document.body)}
  </>;
}

export function ManagedHandoffReview({ source, destination, token, blocked, close, onPending, onRead }: Props & { destination: Destination; close: () => void }) {
  const [options, setOptions] = useState<ManagedLaunchOption[]>();
  const [choice, setChoice] = useState<ManagedLaunchOption>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<AbortController>();
  useLayoutEffect(() => {
    if (!busy) return;
    onPending(true);
    return () => onPending(false);
  }, [busy, onPending]);
  useLayoutEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    void fetchReviewedModels(destination.id, token, signal).then(list => {
      if (!controller.signal.aborted) setOptions(list?.filter(item => item.effort) ?? []);
    }).catch(() => { if (!controller.signal.aborted) setOptions([]); });
    return () => { controller.abort(); request.current?.abort(); };
  }, [destination, token]);
  const confirm = async () => {
    if (blocked || !choice || error || request.current) return;
    const controller = request.current = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(90_000)]);
    setBusy(true);
    try {
      const result = await handoffManagedSession(source, choice, token, signal);
      signal.throwIfAborted();
      onRead(result);
    } catch (cause) {
      if (controller.signal.aborted) return;
      const status = cause instanceof OriginalConversationReadError ? cause.status : null;
      setBusy(false);
      setError(t(status === 424 ? 'loopx.switch.modelChanged'
        : status === 409 || status === 404 ? 'loopx.switch.changed' : 'loopx.switch.unknown'));
    }
  };
  const key = (item: ManagedLaunchOption) => JSON.stringify([item.value, item.effort]);
  const problem = error || (blocked ? t('loopx.switch.changed') : options?.length === 0 ? t('loopx.switch.modelChanged') : '');
  return <Dialog className="agent-handoff" title={t('loopx.switch.open', destination.label)}
    confirmDisabled={!choice || busy || !!problem} cancelDisabled={busy} danger
    confirmLabel={busy ? t('loopx.switch.sending') : t('loopx.switch.confirm')} onCancel={close} onConfirm={confirm}>
    <div className="agent-handoff-content">
      <div className="agent-handoff-row"><span>{t('loopx.handoff.identity')}</span><strong>{source.agentId}</strong></div>
      <div className="agent-handoff-row"><span>{t('loopx.original.executor')}</span><strong>{source.executorId} → {destination.id}</strong></div>
      {!options ? <p role="status" className="agent-handoff-note">{t('common.loading')}</p> :
        options.length > 0 && <HandoffChoice label={t('loopx.switch.model')} placeholder={t('loopx.switch.select')}
          locked={busy || !!problem} items={options.map(item => ({ id: key(item), label: item.label }))}
          value={choice ? key(choice) : ''} onChange={id => setChoice(options.find(item => key(item) === id))} />}
      <p className="agent-handoff-note">{t('loopx.switch.effects')}</p>
      <p className="agent-handoff-note">{t('loopx.switch.permission', destination.label)}</p>
      {source.subscriptionSlot && <p className="agent-handoff-note">{t('loopx.switch.account')}</p>}
    </div>
    {problem && <p role="alert">{problem}</p>}
  </Dialog>;
}
