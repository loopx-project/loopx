import { useEffect, useMemo, useRef, useState } from 'react';
import { t } from '../i18n';
import { EFFORT_LABELS } from '../permissions';
import { EffortSlider } from './EffortSlider';
import { Popover } from './Popover';
import { IconAlertTriangle, IconCheck, IconEffortGauge, IconRefresh } from './icons';
import { useManagedExecutorHandoff } from './ManagedExecutorHandoff';
import { permissionLabel } from './HandoffPicker';
import {
  handoffManagedSession,
  handoffModels,
  OriginalConversationReadError,
  type HandoffDestination,
  type ManagedLaunchOption,
  type OriginalConversation,
} from '../loopx/original-conversations';

/** Canonical effort ladder used to size the green dial when no model catalog is open. */
const EFFORT_LADDER = ['off', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];

/** Fraction (0..1) of the Calli gauge arc to fill for the pinned effort; null = agent default. */
export function managedEffortGaugeLevel(effort: string | null | undefined, levels?: readonly string[]): number | null {
  if (!effort) return null;
  if (levels && levels.length > 0) {
    const index = levels.indexOf(effort);
    if (index >= 0) return (index + 1) / levels.length;
  }
  const index = EFFORT_LADDER.indexOf(effort.trim().toLowerCase());
  if (index < 0) return null;
  return (index + 1) / EFFORT_LADDER.length;
}

/**
 * A stale legacy `antigravity` row can linger beside the canonical `agy-cli`
 * runtime in the local adapter directory. The two are the same OAR runtime;
 * never offer the duplicate as a separate destination.
 */
export function filterManagedDestinations(destinations: readonly HandoffDestination[], currentExecutorId?: string | null): HandoffDestination[] {
  const hasAgyCli = destinations.some(item => item.id === 'agy-cli') || currentExecutorId === 'agy-cli';
  if (!hasAgyCli) return [...destinations];
  return destinations.filter(item => item.id !== 'antigravity');
}

function effortLabel(effort: string | null | undefined): string {
  if (!effort) return t('pickers.defaultEffort');
  return EFFORT_LABELS[effort] ?? effort;
}

export interface ManagedModelPickerProps {
  target: OriginalConversation;
  token?: string;
  /** A turn is running: discovery may be unavailable and apply stays locked. */
  running?: boolean;
  /** Parent control busy / refresh failure blocks handoff. */
  blocked?: boolean;
  onPending?: (active: boolean) => void;
  onRead?: (row: OriginalConversation) => void;
}

/**
 * Calli-style circular green effort dial for a Managed Loop composer. The
 * single Liquid Glass panel pins the current executor/model/effort and performs
 * a direct managed handoff via the same Core endpoint as the + menu Dialog.
 */
export function ManagedModelPicker({ target, token, running = false, blocked = false, onPending, onRead }: ManagedModelPickerProps) {
  const handoff = useManagedExecutorHandoff({
    source: running ? null : target,
    token: token ?? '',
    blocked,
    onPending: onPending ?? (() => {}),
    onRead: onRead ?? (() => {}),
  });
  const destinations = useMemo(
    () => filterManagedDestinations(handoff.destinations, target.executorId),
    [handoff.destinations, target.executorId],
  );
  const executor = target.executorId || '';
  const model = target.modelId || '';
  const effort = target.effort || null;
  const gaugeLevel = managedEffortGaugeLevel(effort);
  const routeSummary = [executor, model, effort ? effortLabel(effort) : null].filter(Boolean).join(' · ');
  const ariaLabel = routeSummary ? `${t('loopx.original.modelDial')} · ${routeSummary}` : t('loopx.original.modelDial');

  return <Popover
    label={t('loopx.original.modelDial')}
    panelClassName="model-control-panel managed-model-panel"
    placement="above"
    align="end"
    triggerClassName="model-control-trigger dial-only managed-model-dial"
    triggerTestId="managed-model-dial"
    triggerTitle={ariaLabel}
    triggerLabel={ariaLabel}
    trigger={<IconEffortGauge size={20} level={gaugeLevel} />}
  >
    {close => <ManagedModelPanel
      target={target}
      token={token ?? ''}
      running={running}
      blocked={blocked}
      destinations={destinations}
      failed={handoff.failed}
      unavailableReason={handoff.unavailableReason}
      onRetry={handoff.retry}
      onPending={onPending}
      onRead={onRead}
      close={close}
    />}
  </Popover>;
}

type CatalogModel = { id: string; label: string; efforts: string[] };

function ManagedModelPanel({
  target, token, running, blocked, destinations, failed, unavailableReason, onRetry, onPending, onRead, close,
}: Omit<ManagedModelPickerProps, 'token'> & {
  token: string;
  destinations: HandoffDestination[];
  failed: boolean;
  unavailableReason: string;
  onRetry: () => void;
  close: () => void;
}) {
  const [destinationId, setDestinationId] = useState(destinations[0]?.id ?? '');
  // The open panel mounts fresh; keep the selection valid as destinations resolve.
  const destination = destinations.find(item => item.id === destinationId) ?? destinations[0] ?? null;
  const [catalog, setCatalog] = useState<CatalogModel[] | null | undefined>(undefined);
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const [modelId, setModelId] = useState('');
  const [effort, setEffort] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 409/404 mean the pinned revision/route changed and the user must re-pick; other failures
  // stay retryable in place without reopening the popover.
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  // Escalation to an unrestricted_explicit OAR executor is armed by one inline confirmation row
  // inside this same popover; never send confirm_unrestricted on the first green click.
  const [armedUnrestricted, setArmedUnrestricted] = useState(false);
  // Pin the route snapshot captured when the panel opened. The handoff must carry this exact
  // revision (if_session_updated_at) and never silently rebase onto a newer live target.
  const [opened] = useState(target);
  const request = useRef<AbortController | null>(null);
  // One pending lease per apply; released exactly once so the parent's
  // handoffPending never sticks true after an abort/unmount.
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
    setDestinationId(destinations[0]?.id ?? '');
  }, [destinations.length, destinations[0]?.id]);

  // Any destination switch invalidates the armed escalation and the previously selected
  // model/effort: a stale modelId must never be submitted against the new catalog. The new
  // catalog effect repopulates a valid selection once it resolves.
  useEffect(() => {
    setArmedUnrestricted(false);
    setModelId('');
    setEffort(null);
  }, [destination?.id]);

  useEffect(() => {
    if (!destination) {
      setCatalog(null);
      setModelId('');
      setEffort(null);
      return;
    }
    const controller = new AbortController();
    setCatalog(undefined);
    setError(null);
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    void handoffModels(target.goalId, destination, token, signal)
      .then(rows => {
        if (controller.signal.aborted) return;
        const models: CatalogModel[] = rows ?? [];
        setCatalog(models);
        setModelId(previous => {
          if (previous && models.some(item => item.id === previous)) return previous;
          const current = models.find(item => item.id === target.modelId);
          return current?.id ?? models[0]?.id ?? '';
        });
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        // A failed catalog must not leave a prior/stale modelId armed for submit.
        setCatalog([]);
        setModelId('');
        setEffort(null);
      });
    return () => controller.abort();
  }, [destination?.id, target.goalId, target.modelId, token, catalogAttempt]);

  useEffect(() => {
    if (!modelId || !catalog) return;
    const row = catalog.find(item => item.id === modelId);
    const levels = row?.efforts ?? [];
    setEffort(previous => {
      if (previous && levels.includes(previous)) return previous;
      if (target.effort && levels.includes(target.effort)) return target.effort;
      return levels[0] ?? null;
    });
  }, [modelId, catalog, target.effort]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      // Abort the in-flight handoff; the finally releases the lease, and this
      // backstop releases it synchronously when the panel is closed mid-request.
      request.current?.abort();
      releaseLease();
    };
    // releaseLease only reads refs, so the mount-only cleanup is safe.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const levels = catalog?.find(item => item.id === modelId)?.efforts ?? [];
  const selectedModel = catalog?.find(item => item.id === modelId);
  const routeSummary = [target.executorId, target.modelId, target.effort ? effortLabel(target.effort) : null]
    .filter(Boolean).join(' · ');
  // The live route diverged from the pinned opening snapshot. Block submit instead of
  // rebasing if_session_updated_at onto the newer revision (same guard as the handoff review
  // and permission card).
  const targetChanged = target.updatedAt !== opened.updatedAt
    || target.sessionId !== opened.sessionId
    || target.executorId !== opened.executorId
    || target.requiredMode !== opened.requiredMode;
  // The dial has no permission chooser. A resolved read_only tier has no executable mode to
  // hand off to (same rule as ManagedHandoffReview), so block instead of posting invalid params.
  const readOnlyBlocked = destination?.permissionMode === 'read_only';
  const conflictLocked = errorStatus === 409 || errorStatus === 404;
  // !catalog covers the undefined loading state and the null/[] failed-or-empty states;
  // !selectedModel ensures modelId exists in the resolved catalog (never a stale id).
  const applyDisabled = running || blocked || busy || !destination?.available || !modelId
    || !catalog || !selectedModel || readOnlyBlocked || conflictLocked || targetChanged;
  // Escalation from a restricted tier to an unrestricted OAR executor needs the inline arm row.
  const escalationPending = Boolean(destination?.unrestricted) && !armedUnrestricted;
  // While the inline full-access confirmation is the actionable surface, the bottom CTA is a
  // dead duplicate (its click only re-arms); hide it and show fullNote exactly once.
  const escalationConfirmVisible = Boolean(destination?.unrestricted && armedUnrestricted && !busy);

  async function apply(confirmedUnrestricted = false) {
    if (applyDisabled || !destination || !modelId || request.current) return;
    if (destination.unrestricted && !confirmedUnrestricted) {
      setArmedUnrestricted(true);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(90_000)]);
    leaseActive.current = true;
    setBusy(true);
    setError(null);
    setErrorStatus(null);
    onPending?.(true);
    try {
      const choice: ManagedLaunchOption = {
        value: modelId,
        label: selectedModel?.label ?? modelId,
        ...(effort ? { effort } : {}),
      };
      const result = await handoffManagedSession(opened, destination, choice, token, signal);
      if (controller.signal.aborted) return;
      onRead?.(result);
      close();
    } catch (cause) {
      if (controller.signal.aborted) return;
      const status = cause instanceof OriginalConversationReadError ? cause.status : null;
      setErrorStatus(status);
      setError(t(status === 424 ? 'loopx.switch.modelChanged'
        : status === 409 || status === 404 ? 'loopx.switch.changed' : 'loopx.switch.unknown'));
    } finally {
      // Always clear the guard so a failed request can be retried after a
      // selection change; release the parent pending lease even when aborted.
      if (request.current === controller) request.current = null;
      if (mounted.current && !controller.signal.aborted) setBusy(false);
      releaseLease();
    }
  }

  return <div className="managed-dial" data-managed-model-panel="true">
    <div className="managed-dial-status" data-managed-dial-status="true">
      <span className="managed-dial-status-label">{t('loopx.original.dialCurrent')}</span>
      <strong title={routeSummary}>{routeSummary || t('common.unknown')}</strong>
    </div>

    {running && <p className="managed-dial-hint" role="status">{t('loopx.original.handoffWhileRunning')}</p>}

    {failed && <div className="managed-dial-failed">
      <span>{t('loopx.original.dialLoadFailed')}</span>
      <button type="button" className="text-btn" onClick={onRetry}>{t('common.retry')}</button>
    </div>}

    {!running && destinations.length > 0 && destination && <>
      <div className={`managed-dial-permission${destination.unrestricted ? ' is-full' : ''}`}
        data-managed-dial-permission="true" data-permission-mode={destination.permissionMode}>
        <span className="managed-dial-permission-label">{t('statusPanel.permission')}</span>
        <strong>{permissionLabel(destination.permissionMode)}</strong>
        {destination.unrestricted && <span className="managed-dial-permission-escalation" data-managed-dial-escalation-tag="true">
          {t('loopx.original.dialEscalation')}
        </span>}
      </div>
      {destination.unrestricted && !escalationConfirmVisible && <p className="managed-dial-permission-note" role="note">
        <IconAlertTriangle size={14} />{t('loopx.switch.fullNote')}
      </p>}

      <div className="managed-dial-group">
        <span className="managed-dial-group-label">{t('loopx.original.executor')}</span>
        <div className="managed-dial-pills" role="group" aria-label={t('loopx.switch.target')}>
          {destinations.map(item => <button
            key={item.id}
            type="button"
            className={`managed-dial-pill${item.id === destination.id ? ' selected' : ''}`}
            aria-pressed={item.id === destination.id}
            disabled={!item.available || busy}
            title={item.available ? item.label : t(item.supported ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')}
            onClick={() => { setDestinationId(item.id); setModelId(''); setEffort(null); setError(null); setErrorStatus(null); setArmedUnrestricted(false); }}
          >
            <span>{item.label}</span>
            {item.id === destination.id && <IconCheck size={12} />}
          </button>)}
        </div>
      </div>

      <div className="managed-dial-group">
        <span className="managed-dial-group-label">{t('loopx.goal.model')}</span>
        {catalog === undefined && <p className="managed-dial-note" role="status">{t('common.loading')}</p>}
        {catalog && catalog.length === 0 && <div className="managed-dial-catalog-error">
          <span>{error ?? t('loopx.switch.modelChanged')}</span>
          <button type="button" className="icon-btn" aria-label={t('pickers.refreshModels')}
            onClick={() => setCatalogAttempt(n => n + 1)}><IconRefresh size={15} /></button>
        </div>}
        {catalog && catalog.length > 0 && <div className="managed-dial-models" role="radiogroup" aria-label={t('loopx.goal.model')}>
          {catalog.map(row => <button
            key={row.id}
            type="button"
            role="radio"
            aria-checked={row.id === modelId}
            className={`managed-dial-model${row.id === modelId ? ' selected' : ''}`}
            disabled={busy}
            onClick={() => { setModelId(row.id); setError(null); setErrorStatus(null); setArmedUnrestricted(false); }}
          >
            <span className="managed-dial-model-name">{row.label}</span>
            {row.id === modelId && <IconCheck size={14} />}
          </button>)}
        </div>}
      </div>

      {levels.length > 0 && <div className="managed-dial-group">
        <span className="managed-dial-group-label">{t('loopx.goal.effort')}</span>
        <EffortSlider levels={levels} value={effort} disabled={busy}
          onChange={v => { setEffort(v); setError(null); setErrorStatus(null); setArmedUnrestricted(false); }}
          onPreview={() => {}} />
      </div>}

      {error && <p className="managed-dial-error" role="alert">{error}</p>}
      {targetChanged && <p className="managed-dial-error" role="alert" data-managed-dial-changed="true">
        {t('loopx.switch.changed')}
      </p>}
      {readOnlyBlocked && <p className="managed-dial-hint" role="status" data-managed-dial-readonly-blocked="true">
        {t('loopx.switch.readOnlyNoExecution')}
      </p>}
      {!destination.available && <p className="managed-dial-hint">{t(destination.supported ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')}</p>}
      {escalationConfirmVisible && <div className="permission-full-confirm"
        role="group" aria-label={t('loopx.switch.allowFull')} data-managed-dial-escalation-confirm="true">
        <p className="permission-full-note"><IconAlertTriangle size={15} />{t('loopx.switch.fullNote')}</p>
        <div className="permission-full-actions">
          <button type="button" className="ghost" disabled={busy}
            onClick={() => setArmedUnrestricted(false)}>{t('common.cancel')}</button>
          <button type="button" className="primary permission-full-allow" data-managed-dial-confirm-escalation="true"
            disabled={applyDisabled} onClick={() => void apply(true)}>
            {t('loopx.switch.allowFull')}
          </button>
        </div>
      </div>}
      {!escalationConfirmVisible && <button type="button" className="managed-dial-apply" data-managed-dial-apply="true"
        disabled={applyDisabled} aria-busy={busy}
        data-escalation-armed={armedUnrestricted ? 'true' : undefined}
        onClick={() => void apply()}>
        {busy ? t('loopx.switch.sending')
          : escalationPending ? t('loopx.original.dialApplyEscalate') : t('loopx.original.dialApply')}
      </button>}
    </>}

    {!running && (destinations.length === 0 || !destination) && !failed &&
      <p className="managed-dial-hint" data-managed-dial-readonly="true">
        {unavailableReason || t('loopx.original.dialNoDestinations')}
      </p>}
  </div>;
}
