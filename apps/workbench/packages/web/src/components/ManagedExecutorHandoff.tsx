import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { handoffTasks, type HandoffTaskSource } from '../loopx/launch';
import { getLoopxHostId } from '../loopx/host-url';
import {
  canPrepareHandoffTree, changeManagedPermission, handoffManagedSession, managedHandoffDestinations, managedHandoffSource, prepareHandoffTree,
  OriginalConversationReadError, type HandoffDestination, type OriginalConversation,
} from '../loopx/original-conversations';
import { modes, type PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
import { HandoffPicker, LoopPermission, permissionLabel, type HandoffSelection } from './HandoffPicker';
import { Dialog } from './Dialog';
import { Popover } from './Popover';
import { IconAlertTriangle } from './icons';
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
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]);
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

/**
 * Calli-style independent permission shield in the composer bottom bar.
 * The popover is a single Liquid Glass layer: Codex sessions switch inline, while executors whose
 * native CLI fixes the tier only explain the current mode. All PermissionReview safety invariants
 * (running-turn guard, pinned idle revision, external-change alert, 30s request) are preserved.
 */
export function ManagedPermissionShield(props: AccessProps) {
  const owner = useContext(ManagedHandoffOwner);
  const { source } = props;
  if (!owner || !source.requiredMode) return null;
  return <ManagedPermissionPopover key={source.sessionId} {...props} />;
}

function ManagedPermissionPopover(props: AccessProps) {
  const { source } = props;
  const mode = source.requiredMode!;
  const Icon = permissionModeIcon(mode);
  const label = t('statusPanel.permission') + ' · ' + permissionShieldLabel(mode);
  return <Popover
    label={t('statusPanel.permission')}
    triggerClassName={`tool-btn icon-only composer-permission managed-permission-trigger${mode === 'unrestricted_explicit' ? ' warn' : ''}`}
    triggerLabel={label}
    triggerTitle={label}
    triggerTestId="managed-permission-trigger"
    panelClassName="permission-shield-panel managed-permission-panel"
    trigger={<Icon size={17} />}
  >
    {close => <ManagedPermissionCard {...props} close={close} />}
  </Popover>;
}

function ManagedPermissionCard({ source, token, blocked, running, onPending, onRead, close }: AccessProps & { close: () => void }) {
  const [opened] = useState(source);
  const current = source.requiredMode as PermissionMode;
  const [armedFull, setArmedFull] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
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

  // Synchronous request lock plus a one-shot pending lease. The lease is released exactly once,
  // including on unmount, so the parent's handoffPending can never stick true.
  const request = useRef<AbortController | null>(null);
  const leaseActive = useRef(false);
  const mounted = useRef(true);
  const onPendingRef = useRef(onPending);
  onPendingRef.current = onPending;
  const releaseLease = () => {
    if (!leaseActive.current) return;
    leaseActive.current = false;
    onPendingRef.current?.(false);
  };
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      request.current?.abort();
      releaseLease();
    };
    // releaseLease only reads refs; mount-only cleanup is intentional.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const locked = busy || failed || changed;
  const canSwitch = !locked && ready && Boolean(revision);
  const isCodex = source.executorId === 'codex';
  const alert = !busy && (changed || failed || (!active && !ready));

  const apply = async (next: PermissionMode) => {
    if (busy || changed || !ready || !revision || !managedHandoffSource(source) || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    leaseActive.current = true;
    setBusy(true);
    setFailed(false);
    onPending(true);
    try {
      const row = await changeManagedPermission(source, next, token, signal);
      if (controller.signal.aborted || !mounted.current) return;
      onRead(row);
      close();
    } catch {
      if (controller.signal.aborted || !mounted.current) return;
      setFailed(true);
    } finally {
      if (request.current === controller) request.current = null;
      if (mounted.current && !controller.signal.aborted) setBusy(false);
      releaseLease();
    }
  };

  const choose = (next: PermissionMode) => {
    if (!canSwitch) return;
    if (next === current) { close(); return; }
    if (next === 'unrestricted_explicit') {
      // One inline confirmation row inside the same popover — never a second dialog.
      setArmedFull(true);
      return;
    }
    setArmedFull(false);
    void apply(next);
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
        pending={armedFull && option === 'unrestricted_explicit'}
        disabled={!canSwitch}
        onSelect={choose}
      />)}
      {armedFull && !busy && !locked && <div className="permission-full-confirm" role="group" aria-label={t('loopx.switch.allowFull')}>
        <p className="permission-full-note"><IconAlertTriangle size={15} />{t('loopx.switch.fullNote')}</p>
        <div className="permission-full-actions">
          <button type="button" className="ghost" disabled={busy} onClick={() => setArmedFull(false)}>
            {t('common.cancel')}
          </button>
          <button type="button" className="primary permission-full-allow" disabled={!canSwitch} onClick={() => void apply('unrestricted_explicit')}>
            {t('loopx.switch.allowFull')}
          </button>
        </div>
      </div>}
      {busy && <p role="status" className="permission-shield-hint">{t('loopx.permissionShield.managedSaving')}</p>}
      {alert && <p role="alert" className="permission-shield-alert">{t('loopx.switch.changed')}</p>}
    </>}
  </div>;
}

function HandoffConflict({ source, token }: Pick<Props, 'source' | 'token'>) {
  const owner = useContext(ManagedHandoffOwner);
  const [available, setAvailable] = useState(false);
  const [message, setMessage] = useState('');
  const request = useRef<AbortController>();
  useLayoutEffect(() => {
    setAvailable(false);
    setMessage('');
    if (!owner) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    void canPrepareHandoffTree(source, token, signal).then(allowed => {
      if (!signal.aborted) setAvailable(allowed);
    }).catch(() => { /* Keep the original conflict. */ });
    return () => {
      controller.abort();
      request.current?.abort();
      request.current = undefined;
    };
  }, [owner, source, token]);

  const prepare = async () => {
    if (!owner || !available || request.current) return;
    const controller = request.current = new AbortController();
    setMessage(t('loopx.handoff.preparing'));
    try {
      await prepareHandoffTree(source, token, AbortSignal.any([controller.signal, AbortSignal.timeout(120_000)]));
      if (!controller.signal.aborted) setMessage(t('loopx.switch.treeReady'));
    } catch {
      if (!controller.signal.aborted) setMessage(t('loopx.switch.treeUnconfirmed'));
    }
  };
  if (!available) return <p role="alert">{t('loopx.switch.changed')}</p>;
  if (message) return <p className="agent-handoff-note" role="status">{message}</p>;
  return <>
    <p role="alert">{t('loopx.switch.checkTree')}</p>
    <button type="button" className="ghost" onClick={prepare}>{t('loopx.switch.prepareTree')}</button>
  </>;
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
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(90_000)]);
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
  const problem = blocked || failure === 409 || failure === 404 ? t('loopx.switch.changed')
    : failure === 424 ? t('loopx.switch.modelChanged') : failure !== undefined ? t('loopx.switch.unknown') : '';
  const conflict = useContext(ManagedHandoffOwner) && !blocked && failure === 409;
  return <Dialog className="agent-handoff" title={title(destinations)}
    confirmDisabled={!conflict && (!destination?.available || !choice || busy || !!problem)}
    hideCancel={conflict} cancelDisabled={busy} danger={!conflict && destination?.unrestricted}
    confirmLabel={conflict ? t('common.close') : busy ? t('loopx.switch.sending')
      : t(destination?.unrestricted ? 'loopx.switch.confirm'
        : destination?.lowersPermission ? 'loopx.switch.reduce' : 'loopx.handoff.confirm')}
    onCancel={close} onConfirm={conflict ? close : confirm}>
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
    {conflict ? <HandoffConflict source={source} token={token} />
      : problem && <p role="alert">{problem}</p>}
  </Dialog>;
}
