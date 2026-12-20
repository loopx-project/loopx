import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import {
  handoffManagedSession, managedHandoffDestinations, managedHandoffSource,
  OriginalConversationReadError, type HandoffDestination, type OriginalConversation,
} from '../loopx/original-conversations';
import { HandoffPicker, type HandoffSelection } from './HandoffPicker';
import { Dialog } from './Dialog';

export const ManagedHandoffOwner = createContext(false);

const title = (options: HandoffDestination[]) => options.length === 1
  ? t('loopx.switch.open', options[0].label) : t('loopx.switch.choose');
export interface ManagedHandoffMenuAction {
  label: string;
  disabled: boolean;
  reason?: string;
  error?: string;
  retry?: boolean;
}

type Props = {
  source: OriginalConversation;
  token: string;
  blocked: boolean;
  continuation?: ReactNode;
  onPending: (active: boolean) => void;
  onRead: (row: OriginalConversation) => void;
  openSignal?: number;
  onActionChange?: (action: ManagedHandoffMenuAction | null) => void;
};

export function ManagedExecutorHandoff(props: Props) {
  const owner = useContext(ManagedHandoffOwner);
  const { source, token, blocked, openSignal, onActionChange } = props;
  const [destinations, setDestinations] = useState<HandoffDestination[]>([]);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [review, setReview] = useState<OriginalConversation>();
  const onActionChangeRef = useRef(onActionChange);
  onActionChangeRef.current = onActionChange;
  const lastOpenSignalRef = useRef(openSignal ?? 0);
  const eligible = owner && managedHandoffSource(source);
  useLayoutEffect(() => {
    setDestinations([]);
    setFailed(false);
    setReview(undefined);
    if (!eligible || source.requiredMode === null) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    void managedHandoffDestinations(source.executorId!, token, signal, source.requiredMode).then(option => {
      if (!signal.aborted) setDestinations(option);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [eligible, attempt, token, source.goalId, source.instance, source.agentId, source.sessionId, source.executorId, source.requiredMode]);
  const hasActionChange = Boolean(onActionChange);
  useLayoutEffect(() => {
    const notify = onActionChangeRef.current;
    if (!hasActionChange || !notify) return;
    if (!eligible) { notify(null); return; }
    if (source.requiredMode === null) {
      notify({ label: '', disabled: true, error: t('loopx.switch.permissionChanged') });
      return;
    }
    if (failed) {
      notify({ label: t('loopx.switch.retry'), disabled: blocked, retry: true });
      return;
    }
    if (!destinations.length) { notify(null); return; }
    const available = destinations.some(option => option.available);
    notify({
      label: title(destinations),
      disabled: blocked || !available,
      reason: !available ? t(destinations.some(option => option.supported) ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported') : undefined,
    });
  }, [hasActionChange, eligible, source.requiredMode, failed, destinations, blocked]);
  useLayoutEffect(() => () => { onActionChangeRef.current?.(null); }, []);
  useLayoutEffect(() => {
    const next = openSignal ?? 0;
    if (next === lastOpenSignalRef.current) return;
    lastOpenSignalRef.current = next;
    if (!eligible) return;
    if (failed) { if (!blocked) setAttempt(n => n + 1); return; }
    if (destinations.some(option => option.available) && !blocked) setReview(source);
  }, [openSignal, eligible, failed, destinations, blocked, source]);
  if (onActionChange) {
    return review ? createPortal(<ManagedHandoffReview {...props} source={review} destinations={destinations}
      blocked={blocked || review.updatedAt !== source.updatedAt} close={() => setReview(undefined)} />, document.body) : null;
  }
  if (eligible && source.requiredMode === null) return <span role="alert">{t('loopx.switch.permissionChanged')}</span>;
  if (eligible && failed) return <button type="button" className="ghost" disabled={blocked}
    onClick={() => setAttempt(n => n + 1)}>{t('loopx.switch.retry')}</button>;
  if (!eligible || !destinations.length) return null;
  const available = destinations.some(option => option.available);
  return <>
    <button type="button" className="ghost" data-managed-handoff="true"
      disabled={blocked || !available} onClick={() => setReview(source)}>
      {title(destinations)}
    </button>
    {!available && <span className="original-control-reason">
      {t(destinations.some(option => option.supported) ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')}
    </span>}
    {review && createPortal(<ManagedHandoffReview {...props} source={review} destinations={destinations}
      blocked={blocked || review.updatedAt !== source.updatedAt} close={() => setReview(undefined)} />, document.body)}
  </>;
}

export function ManagedHandoffReview({ source, destinations, token, blocked, close, onPending, onRead, continuation }: Props & { destinations: HandoffDestination[]; close: () => void }) {
  const [selection, setSelection] = useState<HandoffSelection>({ id: destinations.length === 1 ? destinations[0].id : '' });
  const { choice, slot } = selection;
  const destination = destinations.find(option => option.id === selection.id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<AbortController>();
  useLayoutEffect(() => {
    if (!busy) return;
    onPending(true);
    return () => onPending(false);
  }, [busy, onPending]);
  useLayoutEffect(() => () => request.current?.abort(), []);
  const confirm = async () => {
    if (blocked || !destination?.available || !choice || error || request.current) return;
    const controller = request.current = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(90_000)]);
    setBusy(true);
    try {
      const result = await handoffManagedSession(source, destination, choice, token, signal, slot);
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
  const problem = error || (blocked ? t('loopx.switch.changed') : '');
  return <Dialog className="agent-handoff" title={title(destinations)}
    confirmDisabled={!destination?.available || !choice || busy || !!problem} cancelDisabled={busy} danger={destination?.unrestricted}
    confirmLabel={busy ? t('loopx.switch.sending') : t(destination?.unrestricted ? 'loopx.switch.confirm'
      : destination?.lowersPermission ? 'loopx.switch.reduce' : 'loopx.handoff.confirm')}
    onCancel={close} onConfirm={confirm}>
    <div className="agent-handoff-content">
      <div className="handoff-origin">
        <strong>{source.agentId}</strong>
        <span>{t('loopx.switch.current')} · {[source.executorId, source.modelId, source.effort].filter(Boolean).join(' · ')}</span>
      </div>
      <HandoffPicker token={token} goalId={source.goalId} selection={selection} change={setSelection}
        preferredEffort={source.effort} locked={busy || !!problem} destinations={destinations} />
      {continuation && <p className="handoff-schedule">{continuation}</p>}
      <p className="agent-handoff-note">{t('loopx.switch.effects')}</p>
      {source.subscriptionSlot && <p className="agent-handoff-note">{t('loopx.switch.account')}</p>}
    </div>
    {problem && <p role="alert">{problem}</p>}
  </Dialog>;
}
