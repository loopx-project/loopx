import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import {
  changeManagedPermission, handoffManagedSession, managedHandoffDestinations, managedHandoffSource,
  OriginalConversationReadError, type HandoffDestination, type OriginalConversation,
} from '../loopx/original-conversations';
import { HandoffPicker, LoopPermission, permissionLabel, type HandoffSelection } from './HandoffPicker';
import { Dialog } from './Dialog';

export const ManagedHandoffOwner = createContext(false);

const title = (options: HandoffDestination[]) => options.length === 1
  ? t('loopx.switch.open', options[0].label) : t('loopx.switch.choose');
type Props = {
  source: OriginalConversation;
  token: string;
  blocked: boolean;
  continuation?: ReactNode;
  onPending: (active: boolean) => void;
  onRead: (row: OriginalConversation) => void;
};

/**
 * Destination discovery and review lifetime live above the + popover. The menu can therefore
 * close before the Dialog opens without aborting discovery or unmounting the review.
 */
export function useManagedExecutorHandoff(props: Omit<Props, 'source'> & { source: OriginalConversation | null | undefined }) {
  const owner = useContext(ManagedHandoffOwner);
  const { source, token, blocked } = props;
  const [destinations, setDestinations] = useState<HandoffDestination[]>([]);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [review, setReview] = useState<OriginalConversation>();
  const eligible = Boolean(source && owner && managedHandoffSource(source));
  useLayoutEffect(() => {
    setDestinations([]);
    setFailed(false);
    setReview(undefined);
    if (!eligible || !source || source.requiredMode === null) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    void managedHandoffDestinations(source.executorId!, token, signal, source.requiredMode).then(option => {
      if (!signal.aborted) setDestinations(option);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [eligible, attempt, token, source?.goalId, source?.instance, source?.agentId, source?.sessionId, source?.executorId, source?.requiredMode]);
  const available = destinations.some(option => option.available);
  const reviewDialog = review && source && destinations.length ? <ManagedHandoffReview {...props}
    source={review} destinations={destinations}
    blocked={blocked || review.updatedAt !== source.updatedAt} close={() => setReview(undefined)} /> : null;
  return {
    source,
    eligible,
    failed,
    retry: () => setAttempt(n => n + 1),
    destinations,
    available,
    buttonLabel: title(destinations),
    permissionChanged: eligible && source?.requiredMode === null,
    unavailableReason: !available && destinations.length
      ? t(destinations.some(option => option.supported) ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')
      : '',
    openReview: () => { if (source) setReview(source); },
    closeReview: () => setReview(undefined),
    reviewDialog,
  };
}

export function ManagedExecutorHandoff(props: Props) {
  const { blocked } = props;
  const handoff = useManagedExecutorHandoff(props);
  if (handoff.permissionChanged) return <span role="alert">{t('loopx.switch.permissionChanged')}</span>;
  if (handoff.failed) return <button type="button" className="ghost" disabled={blocked}
    onClick={handoff.retry}>{t('loopx.switch.retry')}</button>;
  if (!handoff.eligible || !handoff.destinations.length) return null;
  return <>
    <button type="button" className="ghost" data-managed-handoff="true"
      disabled={blocked || !handoff.available} onClick={handoff.openReview}>
      {handoff.buttonLabel}
    </button>
    {handoff.unavailableReason && <span className="original-control-reason">
      {handoff.unavailableReason}
    </span>}
    {handoff.reviewDialog && createPortal(handoff.reviewDialog, document.body)}
  </>;
}

type AccessProps = Props & { running?: boolean };

export function ManagedPermissionButton(props: AccessProps) {
  const owner = useContext(ManagedHandoffOwner);
  const { source } = props;
  const [editing, setEditing] = useState(false);
  if (!owner || !source.requiredMode) return null;
  return <>
    <button type="button" role="menuitem" className="original-loop-permission" data-permission={source.requiredMode}
      aria-haspopup="dialog" aria-expanded={editing} aria-label={t('statusPanel.permission') + ' · ' + permissionLabel(source.requiredMode)}
      onClick={() => setEditing(true)}>
      {permissionLabel(source.requiredMode)}
    </button>
    {editing && createPortal(<PermissionReview {...props} initial={source.requiredMode}
      close={() => setEditing(false)} />, document.body)}
  </>;
}

export function PermissionReview({ source, token, initial, blocked, running, onPending, onRead, close }: AccessProps & {
  initial: HandoffDestination['permissionMode']; close: () => void;
}) {
  const [opened] = useState(source);
  const [mode, setMode] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const active = running || source.status === 'busy' || !!source.activeTurnId;
  const ready = !blocked && !active && managedHandoffSource(source);
  // A running turn updates its timestamp. Pin the first idle revision, never rebase a confirmed choice.
  const [revision, setRevision] = useState(ready ? source.updatedAt : null);
  const changed = source.goalId !== opened.goalId || source.instance !== opened.instance
    || source.sessionId !== opened.sessionId || source.agentId !== opened.agentId
    || source.executorId !== opened.executorId || source.subscriptionSlot !== opened.subscriptionSlot
    || source.requiredMode !== opened.requiredMode || (revision !== null && revision !== source.updatedAt);
  useLayoutEffect(() => {
    if (!changed && ready && revision === null) setRevision(source.updatedAt);
  }, [changed, ready, revision, source.updatedAt]);

  const label = source.agentId + ' · ' + t('statusPanel.permission');
  if (source.executorId !== 'codex') return <Dialog title={label} hideCancel confirmLabel={t('common.close')}
    onConfirm={close} onCancel={close} message={t('loopx.switch.fixedAccess')} />;
  const locked = busy || failed || changed;
  const disabled = locked || !ready || !revision || mode === initial;
  const save = async () => {
    if (disabled) return;
    setBusy(true);
    onPending(true);
    try {
      onRead(await changeManagedPermission(source, mode, token, AbortSignal.timeout(30_000)));
      close();
    } catch { setFailed(true); }
    finally { setBusy(false); onPending(false); }
  };
  const full = mode === 'unrestricted_explicit';
  return <Dialog className="agent-handoff" title={label}
    confirmDisabled={disabled} cancelDisabled={busy} danger={full}
    confirmLabel={t(full ? 'loopx.switch.allowFull' : 'loopx.switch.saveAccess')} onCancel={close} onConfirm={save}>
    <div className="agent-handoff-content">
      {active && !locked && <p role="status">{t('loopx.switch.waitAccess')}</p>}
      <LoopPermission value={mode} locked={locked} onChange={setMode} />
      {!busy && (changed || failed || (!active && !ready)) && <p role="alert">{t('loopx.switch.changed')}</p>}
    </div>
  </Dialog>;
}

export function ManagedHandoffReview({ source, destinations, token, blocked, close, onPending, onRead, continuation }: Props & { destinations: HandoffDestination[]; close: () => void }) {
  const [selection, setSelection] = useState<HandoffSelection>({ id: destinations.length === 1 ? destinations[0].id : '' });
  const { choice, slot } = selection;
  const endpoint = destinations.find(option => option.id === selection.id);
  const permission = selection.permission;
  const destination = permission && endpoint?.permissions?.includes(permission)
    ? { ...endpoint, permissionMode: permission, unrestricted: permission === 'unrestricted_explicit',
        lowersPermission: permission !== endpoint.currentPermission && (permission === 'read_only' || endpoint.currentPermission === 'unrestricted_explicit') }
    : endpoint?.permissionMode === 'read_only' ? undefined : endpoint;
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
