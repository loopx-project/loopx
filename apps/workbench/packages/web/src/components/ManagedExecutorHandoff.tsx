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
import { HandoffPicker, LoopPermission, permissionLabel, type HandoffSelection } from './HandoffPicker';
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
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => request.current?.abort(), []);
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
    if (disabled || request.current) return;
    const controller = request.current = new AbortController();
    setBusy(true);
    onPending(true);
    try {
      const row = await changeManagedPermission(source, mode, token, controller.signal);
      if (controller.signal.aborted) return;
      onRead(row);
      close();
    } catch { if (!controller.signal.aborted) setFailed(true); }
    finally { if (!controller.signal.aborted) { setBusy(false); onPending(false); } }
  };
  const full = mode === 'unrestricted_explicit';
  return <Dialog className="agent-handoff" title={label}
    confirmDisabled={disabled} danger={full}
    confirmLabel={t(full ? 'loopx.switch.allowFull' : 'loopx.switch.saveAccess')} onCancel={() => { if (!busy) return close(); request.current?.abort(); setFailed(true); setBusy(false); onPending(false); }} onConfirm={save}>
    <div className="agent-handoff-content">
      {active && !locked && <p role="status">{t('loopx.switch.waitAccess')}</p>}
      <LoopPermission value={mode} locked={locked} onChange={setMode} />
      {!busy && (changed || failed || (!active && !ready)) && <p role="alert">{t('loopx.switch.changed')}</p>}
    </div>
  </Dialog>;
}

/**
 * Calli-style independent permission shield in the composer bottom bar.
 * The popover is a single Liquid Glass layer: Codex sessions switch inline, while executors whose
 * native CLI fixes the tier only explain the current mode. All PermissionReview safety invariants
 * (running-turn guard, pinned idle revision, external-change alert, scoped cancellation) are preserved.
 */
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

  return <Popover
    label={t('statusPanel.permission')}
    triggerClassName={`tool-btn icon-only composer-permission managed-permission-trigger${mode === 'unrestricted_explicit' ? ' warn' : ''}`}
    triggerLabel={label}
    triggerTitle={label}
    triggerTestId="managed-permission-trigger"
    panelClassName="permission-shield-panel managed-permission-panel"
    triggerBusy={busy} disabled={busy}
    openSignal={failed ? 1 : undefined}
    onOpenChange={open => { if (!open) setFailed(false); }}
    trigger={busy ? <span className="spinner" role="status" aria-label={label} /> : <Icon size={17} />}
  >
    {close => <ManagedPermissionCard source={source} blocked={blocked} running={running}
      failed={failed} apply={apply} close={close} />}
  </Popover>;
}

function ManagedPermissionCard({ source, blocked, running, failed, apply, close }: Pick<AccessProps, 'source' | 'blocked' | 'running'> & {
  failed: boolean; apply: (mode: PermissionMode) => void; close: () => void;
}) {
  const [opened] = useState(source);
  const current = source.requiredMode as PermissionMode;
  const active = running || source.status === 'busy' || !!source.activeTurnId;
  const ready = !blocked && !active && managedHandoffSource(source);
  // Pin the first idle revision; never rebase a confirmed choice onto a newer timestamp.
  const [revision, setRevision] = useState(ready ? source.updatedAt : null);
  const changed = source.goalId !== opened.goalId || source.instance !== opened.instance
    || source.sessionId !== opened.sessionId || source.agentId !== opened.agentId
    || source.executorId !== opened.executorId || source.subscriptionSlot !== opened.subscriptionSlot
    || source.requiredMode !== opened.requiredMode || (revision !== null && revision !== source.updatedAt);
  useLayoutEffect(() => {
    if (!changed && ready && revision === null) setRevision(source.updatedAt);
  }, [changed, ready, revision, source.updatedAt]);

  const canSwitch = !failed && !changed && ready && Boolean(revision);
  const isCodex = source.executorId === 'codex';
  const alert = changed || failed || (!active && !ready);

  const choose = (next: PermissionMode) => {
    if (!canSwitch) return;
    close();
    if (next !== current) apply(next);
  };

  return <div className="permission-shield-card">
    <div className="pop-title">{t('statusPanel.permission')}</div>
    {active && <p role="status" className="permission-shield-hint">{t('loopx.switch.waitAccess')}</p>}
    {!isCodex ? <>
      <PermissionModeRow mode={current} checked disabled />
      <p className="permission-shield-note">{t('loopx.switch.fixedAccess')}</p>
    </> : <>
      {modes.map(option => <PermissionModeRow
        key={option}
        mode={option}
        checked={option === current}
        disabled={!canSwitch}
        onSelect={choose}
      />)}
      {alert && <p role="alert" className="permission-shield-alert">{t('loopx.switch.changed')}</p>}
    </>}
  </div>;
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
