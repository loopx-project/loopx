import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { handoffTasks, type HandoffTaskSource } from '../loopx/launch';
import { getLoopxHostId } from '../loopx/host-url';
import {
  changeManagedPermission, handoffManagedSession, managedHandoffDestinations, managedHandoffSource,
  OriginalConversationReadError, type HandoffDestination, type OriginalConversation,
} from '../loopx/original-conversations';
import { modes, type PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
import { HandoffPicker, type HandoffSelection } from './HandoffPicker';
import { Dialog } from './Dialog';
import { Popover } from './Popover';
import { PermissionModeRow, permissionModeIcon, permissionShieldLabel } from './PermissionShield';

export const ManagedHandoffOwner = createContext(false);

type TaskSummary = Awaited<ReturnType<typeof handoffTasks>>;

function summaryLabel({ count, note, failures }: TaskSummary) {
  if (!count) return t('loopx.handoff.noClaims');
  const claims = t('loopx.handoff.claims', count);
  if (count !== 1) return claims;
  return claims + ' · ' + handoffHistory({ note, failures });
}

export function handoffHistory({ note, failures }: Pick<TaskSummary, 'note' | 'failures'>) {
  return note === 'stale' ? t('loopx.handoff.staleNote') : note === 'missing' ? t('loopx.handoff.missingNote')
    : failures == null ? t('loopx.handoff.unrecorded') : t('loopx.handoff.attempts', failures);
}

export function HandoffTasks({ token, source }: { token: string; source: HandoffTaskSource }) {
  const local = useContext(ManagedHandoffOwner) && !getLoopxHostId();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<TaskSummary | null>();
  useLayoutEffect(() => {
    setResult(undefined);
    if (!local) return;
    const controller = new AbortController();
    const signal = controller.signal;
    void handoffTasks(token, source, signal).then(value => {
      if (!controller.signal.aborted) setResult(value);
    }).catch(() => { if (!controller.signal.aborted) setResult(null); });
    return () => controller.abort();
  }, [token, source, local, attempt]);
  if (!local) return null;
  return <span className="handoff-tasks" role="status">
    {result === null ? <>{t('loopx.handoff.tasksUnavailable')}{' '}
      <button type="button" onClick={() => setAttempt(n => n + 1)}>{t('common.retry')}</button></>
      : result ? summaryLabel(result) : t('loopx.handoff.readingTasks')}
  </span>;
}

const title = (options: HandoffDestination[]) => options.length === 1
  ? t(options[0].inPlace ? 'loopx.switch.openInPlace' : 'loopx.switch.open', options[0].label)
  : t('loopx.switch.choose');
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
  const [review, setReview] = useState<{ source: OriginalConversation; preferredDestinationId?: string }>();
  const eligible = Boolean(source && owner && managedHandoffSource(source));
  useLayoutEffect(() => {
    setDestinations([]);
    setFailed(false);
    setReview(undefined);
    if (!eligible || !source || source.requiredMode === null) return;
    const controller = new AbortController();
    const signal = controller.signal;
    void managedHandoffDestinations(source.executorId!, token, signal, source.requiredMode).then(option => {
      if (!signal.aborted) setDestinations(option);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [eligible, attempt, token, source?.goalId, source?.instance, source?.agentId, source?.sessionId, source?.executorId, source?.requiredMode]);
  const available = destinations.some(option => option.available);
  const reviewDialog = review && source && destinations.length ? <ManagedHandoffReview {...props}
    source={review.source} destinations={destinations} preferredDestinationId={review.preferredDestinationId}
    blocked={blocked || review.source.updatedAt !== source.updatedAt} close={() => setReview(undefined)} /> : null;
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
    openReview: (preferredDestinationId?: string) => { if (source) setReview({ source, preferredDestinationId }); },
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
      disabled={blocked || !handoff.available} onClick={() => handoff.openReview()}>
      {handoff.buttonLabel}
    </button>
    {handoff.unavailableReason && <span className="original-control-reason">
      {handoff.unavailableReason}
    </span>}
    {handoff.reviewDialog && createPortal(handoff.reviewDialog, document.body)}
  </>;
}

type AccessProps = Props & { running?: boolean };

// The session owns both an unconfirmed draft and any save in flight.
export function ManagedPermissionShield(props: AccessProps) {
  const owner = useContext(ManagedHandoffOwner);
  const { source } = props;
  if (!owner || !source.requiredMode) return null;
  return <ManagedPermissionPopover key={source.sessionId} {...props} />;
}

function ManagedPermissionPopover({ source, token, blocked, running, onPending, onRead }: AccessProps) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const mode = source.requiredMode!;
  const Icon = permissionModeIcon(mode);
  const label = busy ? t('loopx.permissionShield.managedSaving')
    : t('statusPanel.permission') + ' · ' + permissionShieldLabel(mode);

  // The session owns the write. Dismissing the menu must not abort it or release the send guard.
  const request = useRef<AbortController | null>(null);
  const onPendingRef = useRef(onPending);
  onPendingRef.current = onPending;
  useEffect(() => () => {
    if (!request.current) return;
    request.current.abort();
    request.current = null;
    onPendingRef.current(false);
  }, []);

  const apply = async (next: PermissionMode) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    onPending(true);
    try {
      const signal = controller.signal;
      const row = await changeManagedPermission(source, next, token, signal);
      if (!controller.signal.aborted) onRead(row);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (request.current === controller) {
        request.current = null;
        setBusy(false);
        onPendingRef.current(false);
      }
    }
  };

  const active = running || source.status === 'busy' || !!source.activeTurnId;
  const idle = !active && source.status === 'ready' && managedHandoffSource(source);
  const [review, setReview] = useState<{
    opened: OriginalConversation; revision: string | null; draft?: PermissionMode;
  }>();
  const { opened = source, revision = null, draft } = review ?? {};
  const changed = source.goalId !== opened.goalId || source.instance !== opened.instance
    || source.sessionId !== opened.sessionId || source.agentId !== opened.agentId
    || source.executorId !== opened.executorId || source.subscriptionSlot !== opened.subscriptionSlot
    || source.requiredMode !== opened.requiredMode || (revision !== null && revision !== source.updatedAt);
  // A running session changes its timestamp. Pin the first idle revision even with the menu closed.
  useLayoutEffect(() => {
    if (review && !changed && idle && revision === null) setReview({ ...review, revision: source.updatedAt });
  }, [review, changed, idle, revision, source.updatedAt]);

  const locked = failed || changed || blocked || (!active && !idle);
  const canSave = !locked && idle && !!revision;
  const save = (next: PermissionMode, close: () => void) => {
    if (!canSave) return;
    setReview(undefined);
    close();
    if (next !== mode) void apply(next);
  };

  return <Popover
    label={t('statusPanel.permission')}
    triggerClassName={`tool-btn icon-only composer-permission managed-permission-trigger${mode === 'unrestricted_explicit' ? ' warn' : ''}`}
    triggerLabel={label}
    triggerTitle={label}
    triggerTestId="managed-permission-trigger"
    panelClassName="permission-shield-panel managed-permission-panel"
    triggerBusy={busy} disabled={busy}
    openSignal={failed ? 1 : undefined}
    onOpenChange={open => {
      if (open) setReview(prev => prev ?? { opened: source, revision: idle ? source.updatedAt : null });
      else {
        setFailed(false);
        if (!draft || changed) setReview(undefined);
      }
    }}
    trigger={busy ? <span className="spinner" role="status" aria-label={label} /> : <Icon size={17} />}
  >
    {close => <div className="permission-shield-card">
      <div className="pop-title">{t('statusPanel.permission')}</div>
      {source.executorId !== 'codex' ? <>
        <PermissionModeRow mode={mode} checked disabled />
        <p className="permission-shield-note">{t('loopx.switch.fixedAccess')}</p>
      </> : <>
        {active && !locked && <p role="status" className="permission-shield-hint">{t('loopx.switch.waitAccess')}</p>}
        {modes.map(option => <PermissionModeRow
          key={option}
          mode={option}
          checked={option === (changed ? mode : draft ?? mode)}
          disabled={locked}
          onSelect={next => {
            if (locked || !review) return;
            if (active || draft) setReview({ opened, revision, draft: next === mode ? undefined : next });
            else save(next, close);
          }}
        />)}
        {draft && !changed && <button type="button" className="primary" data-testid="confirm-permission"
          disabled={!canSave} onClick={() => save(draft, close)}>
          {t(draft === 'unrestricted_explicit' ? 'loopx.switch.allowFull' : 'loopx.switch.saveAccess')}
        </button>}
        {(changed || failed || (!active && !idle)) && <p role="alert" className="permission-shield-alert">{t('loopx.switch.changed')}</p>}
      </>}
    </div>}
  </Popover>;
}

export function ManagedHandoffReview({ source, destinations, preferredDestinationId, token, blocked, close, onPending, onRead, continuation }: Props & {
  destinations: HandoffDestination[]; preferredDestinationId?: string; close: () => void;
}) {
  const initialDestinationId = preferredDestinationId && destinations.some(option => option.id === preferredDestinationId && option.available)
    ? preferredDestinationId
    : destinations.length === 1 ? destinations[0].id : '';
  const [selection, setSelection] = useState<HandoffSelection>({ id: initialDestinationId });
  const { choice, slot } = selection;
  const endpoint = destinations.find(option => option.id === selection.id);
  const permission = selection.permission;
  const destination = permission && endpoint?.permissions?.includes(permission)
    ? { ...endpoint, permissionMode: permission, unrestricted: permission === 'unrestricted_explicit',
        lowersPermission: permission !== endpoint.currentPermission && (permission === 'read_only' || endpoint.currentPermission === 'unrestricted_explicit') }
    : endpoint?.permissionMode === 'read_only' ? undefined : endpoint;
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<number>();
  const request = useRef<AbortController>();
  useLayoutEffect(() => {
    if (!busy) return;
    onPending(true);
    return () => onPending(false);
  }, [busy, onPending]);
  useLayoutEffect(() => () => request.current?.abort(), []);
  const confirm = async () => {
    if (blocked || !destination?.available || !choice || failure !== undefined || request.current) return;
    const controller = request.current = new AbortController();
    const signal = controller.signal;
    setBusy(true);
    try {
      const result = await handoffManagedSession(source, destination, choice, token, signal, slot);
      signal.throwIfAborted();
      onRead(result);
    } catch (cause) {
      if (controller.signal.aborted) return;
      setFailure(cause instanceof OriginalConversationReadError ? cause.status : 0);
      setBusy(false);
    }
  };
  const problem = (blocked && !busy) || failure === 409 || failure === 404 ? t('loopx.switch.changed')
    : failure === 424 ? t('loopx.switch.modelChanged') : failure !== undefined ? t('loopx.switch.unknown') : '';
  const conflict = useContext(ManagedHandoffOwner) && !blocked && failure === 409;
  return <Dialog className="agent-handoff" title={title(destinations)}
    confirmDisabled={!conflict && (!destination?.available || !choice || busy || !!problem)}
    hideCancel={conflict} danger={!conflict && destination?.unrestricted}
    confirmLabel={conflict ? t('common.close') : busy ? t('loopx.switch.sending')
      : t(destination?.unrestricted ? 'loopx.switch.confirm'
        : destination?.lowersPermission ? 'loopx.switch.reduce' : 'loopx.handoff.confirm')}
    onCancel={() => {
      if (!busy) return close();
      request.current?.abort();
      setBusy(false);
      setFailure(0);
    }} onConfirm={conflict ? close : confirm}>
    <div className="agent-handoff-content">
      <div className="handoff-origin">
        <strong>{source.agentId}</strong>
        <span>{t('loopx.switch.current')} · {[source.executorId, source.modelId, source.effort].filter(Boolean).join(' · ')}</span>
        {!blocked && !busy && <HandoffTasks token={token} source={source} />}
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
