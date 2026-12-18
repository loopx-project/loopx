import { useCallback, useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import {
  AUTO_FOLD_MODES,
  MANAGED_OPERATOR_PRESET_CHOICES,
  META_DECISION_OPERATOR_KEYS,
  ManagedOperatorsError,
  configureGoalManagedOperators,
  configureSessionManagedOperators,
  formatAutoFoldBadgeText,
  formatAutoFoldThresholdSummary,
  formatDegradedOperatorReason,
  formatMetaOperatorChipLabel,
  formatMetaOperatorHint,
  formatMetaOperatorTitle,
  formatOperatorSourceLabel,
  readGoalManagedOperators,
  readSessionLaunchFingerprint,
  readSessionManagedOperators,
  shortFingerprint,
  summarizeActiveOperatorsBadge,
  type AutoFoldMode,
  type GoalManagedOperatorPatch,
  type GoalManagedOperatorsReadback,
  type ManagedOperatorConfigured,
  type ManagedOperatorEvaluationBlock,
  type ManagedOperatorLifecycleState,
  type ManagedOperatorPresetChoice,
  type MetaDecisionOperatorKey,
  type OperatorEffectiveStatus,
  type SessionIdentityTarget,
  type SessionLaunchFingerprintReadback,
  type SessionManagedOperatorPatch,
  type SessionManagedOperatorsReadback,
} from '../loopx/managed-operators';
import { Popover } from './Popover';
import { IconAlertTriangle, IconChevron } from './icons';

function stateGlyph(state: ManagedOperatorLifecycleState | 'unavailable'): string {
  if (state === 'effective') return '●';
  if (state === 'pending_next_turn') return '◐';
  return '○';
}

function operatorRuntimePill(
  status: OperatorEffectiveStatus,
  lifecycleState: ManagedOperatorLifecycleState,
  configuredOn: boolean,
): { label: string; tone: 'off' | 'active' | 'pending' | 'warn' | 'denied' } {
  if (status === 'permission_denied') {
    return { label: t('loopx.operators.status.permissionDenied'), tone: 'denied' };
  }
  if (status === 'capability_unavailable') {
    return { label: t('loopx.operators.status.capabilityUnavailable'), tone: 'warn' };
  }
  if (lifecycleState === 'pending_next_turn' && configuredOn) {
    return { label: t('loopx.operators.status.pending'), tone: 'pending' };
  }
  if (status === 'effective') {
    return { label: t('loopx.operators.status.effective'), tone: 'active' };
  }
  return { label: t('loopx.operators.status.off'), tone: 'off' };
}

function OperatorSwitchControls({
  scopePrefix,
  configured,
  runtimeEvaluation,
  lifecycleState,
  disabled,
  onSelectPreset,
  onSelectAutoFold,
  onToggleOperator,
}: {
  scopePrefix: 'goal' | 'session';
  configured: ManagedOperatorConfigured;
  runtimeEvaluation?: ManagedOperatorEvaluationBlock | null;
  lifecycleState: ManagedOperatorLifecycleState;
  disabled: boolean;
  onSelectPreset: (preset: ManagedOperatorPresetChoice) => void;
  onSelectAutoFold: (mode: AutoFoldMode) => void;
  onToggleOperator: (key: MetaDecisionOperatorKey, next: boolean) => void;
}) {
  const autoFoldStatus = runtimeEvaluation?.autoFold;
  const autoFoldDegraded =
    autoFoldStatus &&
    (autoFoldStatus.status === 'capability_unavailable' || autoFoldStatus.status === 'permission_denied')
      ? formatDegradedOperatorReason(autoFoldStatus.reason, autoFoldStatus.status)
      : null;

  return (
    <div className="managed-ops-editor">
      <div className="managed-ops-group">
        <div className="managed-ops-group-head">
          <span className="managed-ops-group-label">{t('loopx.operators.presetsLabel')}</span>
          {configured.preset === 'custom' && (
            <span className="managed-ops-pill is-neutral" data-testid={`${scopePrefix}-preset-custom-chip`}>
              {t('loopx.operators.presetCustom')}
            </span>
          )}
        </div>
        <div
          className="managed-ops-presets"
          role="group"
          aria-label={t('loopx.operators.presetsLabel')}
          data-testid={`${scopePrefix}-operator-presets`}
        >
          {MANAGED_OPERATOR_PRESET_CHOICES.map((preset) => {
            const active = configured.preset === preset;
            const label =
              preset === 'interactive'
                ? t('loopx.operators.presetInteractive')
                : preset === 'long_horizon_bench'
                  ? t('loopx.operators.presetBench')
                  : t('loopx.operators.presetOff');
            return (
              <button
                key={preset}
                type="button"
                className={`managed-ops-preset-btn${active ? ' is-selected' : ''}`}
                aria-pressed={active}
                disabled={disabled}
                data-testid={`${scopePrefix}-preset-${preset}`}
                onClick={() => onSelectPreset(preset)}
              >
                <span>{label}</span>
                {preset === 'long_horizon_bench' && (
                  <small className="managed-ops-rec-tag">{t('loopx.operators.presetRecommended')}</small>
                )}
              </button>
            );
          })}
        </div>
      </div>

      <div className="managed-ops-group">
        <div className="managed-ops-group-head">
          <span className="managed-ops-group-label">{t('loopx.operators.autoFoldLabel')}</span>
          {autoFoldStatus && configured.autoFold !== 'off' && (
            (() => {
              const pill = operatorRuntimePill(autoFoldStatus.status, lifecycleState, true);
              return (
                <span className={`managed-ops-pill is-${pill.tone}`}>
                  {pill.label}
                </span>
              );
            })()
          )}
        </div>
        <div
          className="managed-ops-autofold"
          role="group"
          aria-label={t('loopx.operators.autoFoldLabel')}
          data-testid={`${scopePrefix}-autofold-modes`}
        >
          {AUTO_FOLD_MODES.map((mode) => {
            const selected = configured.autoFold === mode;
            const label =
              mode === 'off'
                ? t('loopx.operators.autoFoldOff')
                : mode === 'interactive'
                  ? t('loopx.operators.autoFoldInteractive')
                  : t('loopx.operators.autoFoldCacheSafe');
            return (
              <button
                key={mode}
                type="button"
                className={`managed-ops-mode-btn${selected ? ' is-selected' : ''}`}
                aria-pressed={selected}
                disabled={disabled}
                data-testid={`${scopePrefix}-autofold-${mode}`}
                onClick={() => onSelectAutoFold(mode)}
              >
                {label}
              </button>
            );
          })}
        </div>
        <p className="managed-ops-caption" data-testid={`${scopePrefix}-autofold-thresholds`}>
          {formatAutoFoldThresholdSummary(configured.autoFold, configured.autoFoldThresholds)}
        </p>
        {autoFoldDegraded && (
          <p className="managed-ops-degraded-note" role="status">
            <IconAlertTriangle size={13} />
            <span>{autoFoldDegraded}</span>
          </p>
        )}
      </div>

      <div className="managed-ops-group">
        <span className="managed-ops-group-label">{t('loopx.operators.metaGroupLabel')}</span>
        <ul className="managed-ops-switch-list" data-testid={`${scopePrefix}-meta-operators`}>
          {META_DECISION_OPERATOR_KEYS.map((key) => {
            const checked = configured.metaDecisionOperators[key];
            const runtime = runtimeEvaluation?.metaDecisionOperators[key];
            const pill = runtime ? operatorRuntimePill(runtime.status, lifecycleState, checked) : null;
            const degradedReason =
              runtime && (runtime.status === 'capability_unavailable' || runtime.status === 'permission_denied')
                ? formatDegradedOperatorReason(runtime.reason, runtime.status)
                : null;
            const title = formatMetaOperatorTitle(key);
            return (
              <li key={key} className="managed-ops-switch-row" data-operator-key={key}>
                <div className="managed-ops-switch-copy">
                  <div className="managed-ops-switch-title">
                    <span>{title}</span>
                    {pill && runtime && (runtime.configured || runtime.status !== 'off') && (
                      <span
                        className={`managed-ops-pill is-${pill.tone}`}
                        data-testid={`${scopePrefix}-operator-status-${key}`}
                      >
                        {pill.label}
                      </span>
                    )}
                  </div>
                  <small className="managed-ops-switch-hint">
                    {degradedReason ?? formatMetaOperatorHint(key)}
                  </small>
                </div>
                <button
                  type="button"
                  role="switch"
                  className="personal-switch managed-ops-switch-btn"
                  aria-label={title}
                  aria-checked={checked}
                  disabled={disabled}
                  data-testid={`${scopePrefix}-operator-switch-${key}`}
                  onClick={() => onToggleOperator(key, !checked)}
                >
                  <span />
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- Goal Settings Drawer Surface

export function GoalManagedOperators({
  token,
  goalId,
  readOnly = false,
  machineAvailable = true,
  onChanged,
}: {
  token?: string;
  goalId: string;
  readOnly?: boolean;
  machineAvailable?: boolean;
  onChanged?: () => void;
}) {
  const [data, setData] = useState<GoalManagedOperatorsReadback | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [busy, setBusy] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState(false);
  const generation = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    if (!machineAvailable || !token) return;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generation.current;
    setBusy(true);
    setMutationError(null);
    try {
      const next = await readGoalManagedOperators(token, goalId, ctrl.signal);
      if (gen !== generation.current) return;
      setData(next);
      setUnavailable(false);
    } catch (cause) {
      if (ctrl.signal.aborted || gen !== generation.current) return;
      setData(null);
      setUnavailable(true);
      if (cause instanceof ManagedOperatorsError && cause.kind === 'request_failed') {
        setUnavailable(false);
        setMutationError(cause.message);
      }
    } finally {
      if (gen === generation.current) setBusy(false);
    }
  }, [token, goalId, machineAvailable]);

  useEffect(() => {
    setData(null);
    setUnavailable(false);
    setMutationError(null);
    setSavedNotice(false);
    if (machineAvailable && token) {
      void load();
    }
    return () => {
      generation.current += 1;
      abortRef.current?.abort();
    };
  }, [load, machineAvailable, token]);

  const applyPatch = async (patch: GoalManagedOperatorPatch) => {
    if (readOnly || !machineAvailable || !token || busy) return;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generation.current;
    setBusy(true);
    setMutationError(null);
    setSavedNotice(false);
    try {
      const updated = await configureGoalManagedOperators(token, goalId, patch, ctrl.signal);
      if (gen !== generation.current) return;
      setData(updated);
      setUnavailable(false);
      setSavedNotice(true);
      onChanged?.();
    } catch (cause) {
      if (ctrl.signal.aborted || gen !== generation.current) return;
      if (cause instanceof ManagedOperatorsError && cause.kind === 'unavailable') {
        setUnavailable(true);
      } else {
        setMutationError(cause instanceof Error ? cause.message : t('loopx.operators.unavailableGoal'));
      }
    } finally {
      if (gen === generation.current) setBusy(false);
    }
  };

  if (!machineAvailable || !token) {
    return (
      <section
        className="goal-governance-card managed-ops-goal-card"
        aria-label={t('loopx.operators.title')}
        data-testid="goal-managed-operators"
      >
        <header className="goal-governance-head">
          <h3>{t('loopx.operators.title')}</h3>
        </header>
        <p className="goal-governance-muted" role="status">
          {t('loopx.operators.readOnlyGoal')}
        </p>
      </section>
    );
  }

  return (
    <section
      className="goal-governance-card managed-ops-goal-card"
      aria-label={t('loopx.operators.title')}
      data-testid="goal-managed-operators"
    >
      <header className="goal-governance-head">
        <div className="managed-ops-card-title">
          <h3>{t('loopx.operators.title')}</h3>
          {data && (
            <span className="managed-ops-pill is-neutral" data-testid="goal-operators-source">
              {formatOperatorSourceLabel(data.configured.source)}
            </span>
          )}
          {data?.configuredFingerprint && (
            <code
              className="managed-ops-fp-inline"
              title={data.configuredFingerprint}
              data-testid="goal-operators-fingerprint"
            >
              {shortFingerprint(data.configuredFingerprint)}
            </code>
          )}
        </div>
        <div className="managed-ops-head-actions">
          {!readOnly && data?.explicitlyConfigured && (
            <button
              type="button"
              className="ghost"
              disabled={busy}
              data-testid="goal-operators-reset"
              onClick={() => void applyPatch({ reset: true })}
            >
              {t('loopx.operators.resetGoal')}
            </button>
          )}
          <button
            type="button"
            className="ghost"
            disabled={busy}
            data-testid="goal-operators-refresh"
            onClick={() => void load()}
          >
            {t('loopx.governance.refresh')}
          </button>
        </div>
      </header>

      <p className="goal-governance-muted">{t('loopx.operators.subtitleGoal')}</p>

      {unavailable && (
        <div className="managed-ops-unavailable" role="status" data-testid="goal-operators-unavailable">
          <span>{t('loopx.operators.unavailableGoal')}</span>
          <button type="button" className="ghost" disabled={busy} onClick={() => void load()}>
            {t('common.retry')}
          </button>
        </div>
      )}

      {!data && !unavailable && !mutationError && (
        <p className="goal-empty" role="status">
          {t('common.loading')}
        </p>
      )}

      {data && (
        <>
          {readOnly && (
            <p className="goal-governance-muted" role="status">
              {t('loopx.operators.readOnlyGoal')}
            </p>
          )}
          <OperatorSwitchControls
            scopePrefix="goal"
            configured={data.configured}
            lifecycleState="configured"
            disabled={readOnly || busy}
            onSelectPreset={(preset) => void applyPatch({ preset })}
            onSelectAutoFold={(autoFold) => void applyPatch({ autoFold })}
            onToggleOperator={(key, next) =>
              void applyPatch({ metaDecisionOperators: { [key]: next } })
            }
          />
        </>
      )}

      {savedNotice && (
        <p role="status" className="managed-ops-saved" data-testid="goal-operators-saved">
          {t('loopx.operators.savedNextTurn')}
        </p>
      )}
      {mutationError && (
        <p role="alert" className="goal-failure" data-testid="goal-operators-error">
          {mutationError}
        </p>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- Managed Thread Top Bar & Active Operators Badge

export function ActiveOperatorsBadge({
  readback,
  unavailable = false,
}: {
  readback: SessionManagedOperatorsReadback | null;
  unavailable?: boolean;
}) {
  if (unavailable || !readback) {
    return (
      <span
        className="active-operators-badge is-unavailable"
        data-testid="active-operators-badge"
        data-operator-state="unavailable"
      >
        <span className="active-operators-state">
          <span aria-hidden="true">{stateGlyph('unavailable')}</span>
          <span>{t('loopx.operators.state.unavailable')}</span>
        </span>
      </span>
    );
  }

  const summary = summarizeActiveOperatorsBadge(readback);
  return (
    <span
      className={`active-operators-badge is-${summary.lifecycleState}${summary.degraded.length > 0 ? ' has-degraded' : ''}`}
      data-testid="active-operators-badge"
      data-operator-state={summary.lifecycleState}
    >
      <span className="active-operators-state" data-testid="active-operators-state">
        <span aria-hidden="true">{stateGlyph(summary.lifecycleState)}</span>
        <span>{summary.stateLabel}</span>
      </span>

      {summary.activeAutoFoldText && (
        <span className="active-operators-chip is-autofold" data-testid="active-autofold-chip">
          {summary.activeAutoFoldText}
        </span>
      )}

      {summary.activeOperatorChips.map((chip, idx) => (
        <span
          key={summary.activeOperatorKeys[idx]}
          className="active-operators-chip"
          data-testid={`active-operator-chip-${summary.activeOperatorKeys[idx]}`}
        >
          {chip}
        </span>
      ))}

      {summary.activeCount === 0 && (
        <span className="active-operators-empty">
          {t(
            summary.lifecycleState === 'pending_next_turn'
              ? 'loopx.operators.badge.currentOff'
              : 'loopx.operators.badge.allOff',
          )}
        </span>
      )}

      {summary.pendingTargetText && (
        <span className="active-operators-pending" data-testid="pending-operators-preview">
          {summary.pendingTargetText}
        </span>
      )}

      {summary.degraded.length > 0 && (
        <span className="active-operators-degraded" data-testid="degraded-operators-pill">
          <IconAlertTriangle size={12} />
          <span>{t('loopx.operators.badge.degradedCount', summary.degraded.length)}</span>
        </span>
      )}
    </span>
  );
}

export function ManagedSessionOperatorsBar({
  target,
  token,
  writable,
  activeTurnId,
  onReadbackChange,
}: {
  target: SessionIdentityTarget;
  token?: string;
  writable: boolean;
  activeTurnId?: string | null;
  onReadbackChange?: (readback: SessionManagedOperatorsReadback | null) => void;
}) {
  const [readback, setReadback] = useState<SessionManagedOperatorsReadback | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState(false);
  const generation = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const onReadbackRef = useRef(onReadbackChange);
  onReadbackRef.current = onReadbackChange;

  const load = useCallback(async () => {
    if (!token) {
      setLoading(false);
      setUnavailable(true);
      return;
    }
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generation.current;
    setLoading(true);
    try {
      const next = await readSessionManagedOperators(target, token, ctrl.signal);
      if (gen !== generation.current) return;
      setReadback(next);
      setUnavailable(false);
      onReadbackRef.current?.(next);
    } catch (cause) {
      if (ctrl.signal.aborted || gen !== generation.current) return;
      setReadback(null);
      setUnavailable(true);
      onReadbackRef.current?.(null);
      if (cause instanceof ManagedOperatorsError && cause.kind === 'request_failed') {
        setMutationError(cause.message);
      }
    } finally {
      if (gen === generation.current) setLoading(false);
    }
  }, [target.sessionId, target.goalId, target.agentId, target.instance, token]);

  useEffect(() => {
    setMutationError(null);
    setSavedNotice(false);
    void load();
    return () => {
      generation.current += 1;
      abortRef.current?.abort();
    };
  }, [load, activeTurnId]);

  const applyPatch = async (patch: SessionManagedOperatorPatch) => {
    if (!writable || !token || busy) return;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generation.current;
    setBusy(true);
    setMutationError(null);
    setSavedNotice(false);
    try {
      const updated = await configureSessionManagedOperators(target, token, patch, ctrl.signal);
      if (gen !== generation.current) return;
      setReadback(updated);
      setUnavailable(false);
      setSavedNotice(true);
      onReadbackRef.current?.(updated);
    } catch (cause) {
      if (ctrl.signal.aborted || gen !== generation.current) return;
      if (cause instanceof ManagedOperatorsError && cause.kind === 'unavailable') {
        setUnavailable(true);
      } else {
        setMutationError(cause instanceof Error ? cause.message : t('loopx.operators.unavailableSession'));
      }
    } finally {
      if (gen === generation.current) setBusy(false);
    }
  };

  if (loading && !readback && !unavailable) {
    return null;
  }

  const runtimeEval =
    readback?.state === 'pending_next_turn' && readback.pendingNextTurn
      ? readback.pendingNextTurn.preflightEffective
      : (readback?.effective ?? null);

  return (
    <div className="managed-session-ops-bar" data-testid="managed-session-operators-bar">
      <ActiveOperatorsBadge readback={readback} unavailable={unavailable} />
      {writable && (
        <Popover
          label={t('loopx.operators.title')}
          triggerClassName="ghost managed-ops-trigger"
          triggerTestId="managed-operators-trigger"
          panelClassName="managed-operators-popover"
          placement="below"
          align="end"
          trigger={
            <>
              <span>{t('loopx.operators.sessionTrigger')}</span>
              <IconChevron size={12} />
            </>
          }
        >
          {() => (
            <div className="managed-ops-popover-body" data-testid="managed-operators-popover-body">
              <header className="managed-ops-popover-head">
                <div className="managed-ops-card-title">
                  <strong>{t('loopx.operators.title')}</strong>
                  {readback && (
                    <span className="managed-ops-pill is-neutral" data-testid="session-operators-source">
                      {formatOperatorSourceLabel(readback.configured.source)}
                    </span>
                  )}
                </div>
                <div className="managed-ops-head-actions">
                  {readback?.configured.source === 'session_override' && (
                    <button
                      type="button"
                      className="ghost"
                      disabled={busy}
                      data-testid="session-operators-inherit-goal"
                      onClick={() => void applyPatch({ inheritGoalDefault: true })}
                    >
                      {t('loopx.operators.inheritGoal')}
                    </button>
                  )}
                  <button
                    type="button"
                    className="ghost"
                    disabled={busy}
                    data-testid="session-operators-refresh"
                    onClick={() => void load()}
                  >
                    {t('loopx.governance.refresh')}
                  </button>
                </div>
              </header>

              <p className="managed-ops-popover-sub">{t('loopx.operators.subtitleSession')}</p>

              {unavailable || !readback ? (
                <div className="managed-ops-unavailable" role="status" data-testid="session-operators-unavailable">
                  <span>{t('loopx.operators.unavailableSession')}</span>
                  <button type="button" className="ghost" disabled={busy} onClick={() => void load()}>
                    {t('common.retry')}
                  </button>
                </div>
              ) : (
                <>
                  <div className="managed-ops-popover-meta">
                    <span className={`managed-ops-lifecycle is-${readback.state}`}>
                      <span aria-hidden="true">{stateGlyph(readback.state)}</span>
                      <span>{summarizeActiveOperatorsBadge(readback).stateLabel}</span>
                    </span>
                    <code
                      className="managed-ops-fp-inline"
                      title={readback.launchFingerprint.launchFingerprint}
                      data-testid="session-popover-launch-fp"
                    >
                      {shortFingerprint(readback.launchFingerprint.launchFingerprint)}
                    </code>
                  </div>

                  <OperatorSwitchControls
                    scopePrefix="session"
                    configured={readback.configured}
                    runtimeEvaluation={runtimeEval}
                    lifecycleState={readback.state}
                    disabled={busy}
                    onSelectPreset={(preset) => void applyPatch({ preset })}
                    onSelectAutoFold={(autoFold) => void applyPatch({ autoFold })}
                    onToggleOperator={(key, next) =>
                      void applyPatch({ metaDecisionOperators: { [key]: next } })
                    }
                  />
                </>
              )}

              {savedNotice && (
                <p role="status" className="managed-ops-saved" data-testid="session-operators-saved">
                  {t('loopx.operators.savedNextTurn')}
                </p>
              )}
              {mutationError && (
                <p role="alert" className="goal-failure" data-testid="session-operators-error">
                  {mutationError}
                </p>
              )}
            </div>
          )}
        </Popover>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Launch Fingerprint View (Technical Details Fold)

function FingerprintRow({
  label,
  value,
  testId,
}: {
  label: string;
  value: string | null | undefined;
  testId: string;
}) {
  const [copied, setCopied] = useState(false);
  const full = typeof value === 'string' ? value.trim() : '';
  if (!full) return null;

  const copy = () => {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(full).then(
        () => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        },
        () => {},
      );
    }
  };

  return (
    <div className="managed-fp-row" data-testid={testId}>
      <span className="managed-fp-label">{label}</span>
      <div className="managed-fp-val">
        <code title={full}>{shortFingerprint(full, 16)}</code>
        <button type="button" className="ghost managed-fp-copy" onClick={copy}>
          {t(copied ? 'loopx.operators.fingerprint.copied' : 'loopx.operators.fingerprint.copy')}
        </button>
      </div>
    </div>
  );
}

export function ManagedLaunchFingerprintView({
  target,
  token,
  liveReadback,
}: {
  target: SessionIdentityTarget;
  token?: string;
  liveReadback?: SessionManagedOperatorsReadback | null;
}) {
  const [data, setData] = useState<SessionLaunchFingerprintReadback | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);

  const load = useCallback(async () => {
    if (!token) {
      setLoading(false);
      setUnavailable(true);
      return;
    }
    const gen = ++generation.current;
    setLoading(true);
    try {
      const next = await readSessionLaunchFingerprint(target, token);
      if (gen !== generation.current) return;
      setData(next);
      setUnavailable(false);
    } catch {
      if (gen !== generation.current) return;
      setData(null);
      setUnavailable(true);
    } finally {
      if (gen === generation.current) setLoading(false);
    }
  }, [target.sessionId, target.goalId, target.agentId, target.instance, token]);

  useEffect(() => {
    void load();
    return () => {
      generation.current += 1;
    };
  }, [load, liveReadback?.configured.configuredFingerprint, liveReadback?.state, liveReadback?.effective.effectiveFingerprint]);

  const resolved: SessionLaunchFingerprintReadback | null =
    liveReadback && (!data || data.configuredFingerprint !== liveReadback.configured.configuredFingerprint || data.state !== liveReadback.state)
      ? {
          ...liveReadback.launchFingerprint,
          sessionId: liveReadback.sessionId,
          goalId: liveReadback.goalId,
          managedAgentId: liveReadback.managedAgentId,
          goalInstanceId: liveReadback.goalInstanceId,
          activeTurnId: liveReadback.activeTurnId,
          configured: liveReadback.configured,
          pendingNextTurn: liveReadback.pendingNextTurn,
          effective: liveReadback.effective,
        }
      : data;

  if (loading && !resolved && !unavailable) {
    return (
      <p className="goal-governance-muted" role="status">
        {t('common.loading')}
      </p>
    );
  }

  if (unavailable || !resolved) {
    return (
      <div
        className="managed-launch-fp is-unavailable"
        role="status"
        data-testid="managed-launch-fingerprint"
      >
        <span>{t('loopx.operators.unavailableSession')}</span>
        <button type="button" className="ghost" onClick={() => void load()}>
          {t('common.retry')}
        </button>
      </div>
    );
  }

  const evalBlock =
    resolved.state === 'pending_next_turn' && resolved.pendingNextTurn
      ? resolved.pendingNextTurn.preflightEffective
      : resolved.effective;

  const adoptedTurn = resolved.adoptedTurnId ?? resolved.effective.adoptedTurnId;
  const foldEffectiveBadge =
    resolved.effective.adopted &&
    resolved.effective.autoFold.active &&
    resolved.effective.autoFold.status === 'effective'
      ? formatAutoFoldBadgeText(resolved.effective.autoFold.effectiveMode, resolved.effective.autoFold.thresholds)
      : null;

  return (
    <section
      className="managed-launch-fp"
      aria-label={t('loopx.operators.fingerprint.title')}
      data-testid="managed-launch-fingerprint"
      data-fingerprint-state={resolved.state}
    >
      <header className="managed-launch-fp-head">
        <div className="managed-ops-card-title">
          <strong>{t('loopx.operators.fingerprint.title')}</strong>
          <span className={`managed-ops-lifecycle is-${resolved.state}`}>
            <span aria-hidden="true">{stateGlyph(resolved.state)}</span>
            <span>
              {resolved.state === 'effective'
                ? t('loopx.operators.state.effective')
                : resolved.state === 'pending_next_turn'
                  ? t(
                      resolved.pendingNextTurn?.reason === 'active_turn_in_flight'
                        ? 'loopx.operators.state.pendingInFlight'
                        : 'loopx.operators.state.pendingDispatch',
                    )
                  : t('loopx.operators.state.configured')}
            </span>
          </span>
          <span className="managed-ops-pill is-neutral">
            {formatOperatorSourceLabel(resolved.configured.source)}
          </span>
        </div>
        <small className="managed-launch-fp-turn">
          {adoptedTurn
            ? t('loopx.operators.fingerprint.adoptedTurn', adoptedTurn)
            : t('loopx.operators.fingerprint.unadopted')}
        </small>
      </header>

      <div className="managed-fp-ledger">
        <FingerprintRow
          label={t('loopx.operators.fingerprint.launch')}
          value={resolved.launchFingerprint}
          testId="fp-row-launch"
        />
        <FingerprintRow
          label={t('loopx.operators.fingerprint.effective')}
          value={resolved.effectiveFingerprint}
          testId="fp-row-effective"
        />
        <FingerprintRow
          label={t('loopx.operators.fingerprint.configured')}
          value={resolved.configuredFingerprint}
          testId="fp-row-configured"
        />
        {resolved.pendingConfiguredFingerprint &&
          resolved.pendingConfiguredFingerprint !== resolved.effective.configuredFingerprint && (
            <FingerprintRow
              label={t('loopx.operators.fingerprint.pending')}
              value={resolved.pendingConfiguredFingerprint}
              testId="fp-row-pending"
            />
          )}
        {resolved.roleLaunchFingerprint && (
          <FingerprintRow
            label={t('loopx.operators.fingerprint.role')}
            value={resolved.roleLaunchFingerprint}
            testId="fp-row-role"
          />
        )}
      </div>

      <ul className="managed-fp-operators" data-testid="fp-operators-breakdown">
        <li className="managed-fp-op-item">
          <span>{t('loopx.operators.autoFoldLabel')}</span>
          <span className="managed-fp-op-detail">
            {foldEffectiveBadge ??
              (resolved.configured.autoFold === 'off'
                ? t('loopx.operators.autoFoldOff')
                : formatAutoFoldBadgeText(
                    resolved.configured.autoFold,
                    resolved.configured.autoFoldThresholds,
                  ))}
          </span>
          {(() => {
            const pill = operatorRuntimePill(
              evalBlock.autoFold.status,
              resolved.state,
              resolved.configured.autoFold !== 'off',
            );
            return <span className={`managed-ops-pill is-${pill.tone}`}>{pill.label}</span>;
          })()}
        </li>
        {META_DECISION_OPERATOR_KEYS.map((key) => {
          const opState = evalBlock.metaDecisionOperators[key];
          const configuredOn = resolved.configured.metaDecisionOperators[key];
          const pill = operatorRuntimePill(opState.status, resolved.state, configuredOn);
          const degradedText =
            opState.status === 'capability_unavailable' || opState.status === 'permission_denied'
              ? formatDegradedOperatorReason(opState.reason, opState.status)
              : null;
          return (
            <li key={key} className="managed-fp-op-item" data-fp-operator={key}>
              <span>{formatMetaOperatorChipLabel(key)}</span>
              {degradedText && <small className="managed-fp-op-reason">{degradedText}</small>}
              <span className={`managed-ops-pill is-${pill.tone}`}>{pill.label}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
