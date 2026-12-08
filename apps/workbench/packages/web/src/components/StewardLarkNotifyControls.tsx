import { useEffect, useId, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  applyStewardReport,
  configureLarkStewardPresets,
  fetchLarkBridgeSnapshot,
  buildStewardReportSchedule,
  defaultLocalTimeZone,
  formatStewardReportScheduleText,
  isStewardMonitorCadence,
  isValidTimeZone,
  LarkBridgeError,
  parseStewardReportSchedule,
  previewStewardReport,
  setStewardOwnerNotifications,
  STEWARD_REPORT_WEEKDAYS,
  stewardReportScheduleText,
  type GoalTopicConnection,
  type LarkBridgeConnection,
  type LarkBridgeSnapshot,
  type LarkManagedStewardHealth,
  type LarkOwnerAttentionHealth,
  type LarkStewardReportHealth,
  type LarkStewardPreset,
  type LarkStewardPresetSetting,
  type StewardReportFrequency,
  type StewardReportOperation,
  type StewardReportPlanPreview,
  type StewardReportWeekday,
} from '../loopx/lark-bridge';

import { Dialog } from './Dialog';

function formatCadenceMinutes(minutes: number | null): string {
  if (minutes === null || minutes <= 0) return '—';
  if (minutes >= 1440 && minutes % 1440 === 0) return `${minutes / 1440}d`;
  if (minutes >= 60 && minutes % 60 === 0) return `${minutes / 60}h`;
  return `${minutes}m`;
}

const weekdayLabel = (day: StewardReportWeekday) => t(`loopx.bridge.reportControl.day.${day}` as const);

function presetStatus(preset: LarkStewardPreset, goalActive: boolean): string {
  if (preset.skippedReason === 'no_authorized_github_repositories') return t('loopx.bridge.presetNoRepositories');
  if (preset.available === false) return t('loopx.bridge.presetUnavailable');
  if (preset.available !== true || preset.enabled === null) return t('common.unknown');
  if (preset.status === 'unconfigured') return t('loopx.bridge.presetDefault', formatCadenceMinutes(preset.defaultCadenceMinutes));
  if (preset.status === 'blocked' || (preset.enabled && !goalActive)) return t('loopx.bridge.stewardMonitorPaused');
  if (preset.enabled && preset.cadenceMinutes !== null) return t('loopx.bridge.stewardMonitor', formatCadenceMinutes(preset.cadenceMinutes));
  return t('common.unknown');
}

function reportDeliveryLabel(report: LarkStewardReportHealth): string | null {
  switch (report.deliveryStatus) {
    case 'delivered':
      return t('loopx.bridge.reportControl.delivery.delivered');
    case 'generation_failed':
      return t('loopx.bridge.reportControl.delivery.generationFailed');
    case 'generation_cancelled':
      return t('loopx.bridge.reportControl.delivery.generationCancelled');
    case 'unconfirmed':
      return t('loopx.bridge.reportControl.delivery.unconfirmed');
    default:
      if (report.executionFailed) return t('loopx.bridge.reportControl.delivery.executionFailed');
      if (report.generationId) return t('loopx.bridge.reportControl.delivery.pending');
      return null;
  }
}

/**
 * Status lines for a steward binding, each saying its subject so it reads on its own. The
 * Notifications page shows them beside their controls, the bridge page as its only summary.
 */
export function stewardScheduleStateText(steward: LarkManagedStewardHealth | null): string {
  if (!steward) return t('loopx.bridge.stewardNotSupported');
  if (!steward.available) return t('loopx.bridge.stewardIdentityUnavailable');
  return t('loopx.bridge.stewardNotPrepared');
}

export function stewardMonitorStatusText(steward: LarkManagedStewardHealth): string {
  if (steward.presets !== null) {
    const running = steward.goalActive
      ? steward.presets.filter(preset => preset.available === true && preset.enabled === true && preset.status === 'open')
      : [];
    if (running.length === 0) return steward.presets.length ? t('loopx.monitors.empty') : t('common.unknown');
    const due = running.reduce<number>((soonest, preset) => {
      const next = preset.nextDueAt ? Date.parse(preset.nextDueAt) : NaN;
      return Number.isFinite(next) ? Math.min(soonest, next) : soonest;
    }, Infinity);
    return t('loopx.monitors.summaryLine', running.length, Number.isFinite(due) ? formatDateTime(due) : t('loopx.monitors.unscheduled'));
  }
  if (steward.schedulingEnabled) return t('loopx.bridge.stewardMonitor', formatCadenceMinutes(steward.monitor?.cadenceMinutes ?? null));
  return steward.monitor ? t('loopx.bridge.stewardMonitorPaused') : `${t('loopx.bridge.monitorControl.label')} · ${t('loopx.bridge.monitorControl.notEnabled')}`;
}

export function stewardReportStatusText(report: LarkStewardReportHealth): string {
  const label = t('loopx.bridge.reportControl.label');
  if (!report.available) return `${label} · ${t('loopx.bridge.reportControl.unavailable')}`;
  if (report.enabled) return `${label} · ${stewardReportScheduleText(report, weekdayLabel) ?? t('loopx.bridge.reportControl.enabled')}`;
  return `${label} · ${report.configured ? t('loopx.bridge.reportControl.paused') : t('loopx.bridge.reportControl.notEnabled')}`;
}

/** "Steward auto alerts: On/Off/Check" for a page that only summarizes the binding. */
export function stewardOwnerNotifySummary(attn: LarkOwnerAttentionHealth | null): { text: string; warn: boolean } {
  if (!attn?.available) return { text: t('loopx.bridge.ownerNotify.unavailable'), warn: false };
  if (!attn.enabled) return { text: t('loopx.bridge.stripOwnerNotifyOff'), warn: false };
  const warn = attn.failedCount > 0 || attn.unconfirmedCount > 0 || Boolean(attn.errorCode);
  return { text: t(warn ? 'loopx.bridge.stripOwnerNotifyWarn' : 'loopx.bridge.stripOwnerNotifyOn'), warn };
}

function StewardPresetDialog({ presets, bindingId, goalId, token, busy, onBusy, onSnapshot, onClose }: {
  presets: LarkStewardPreset[];
  bindingId: string;
  goalId: string;
  token: string | undefined;
  busy: boolean;
  onBusy: (value: boolean) => void;
  onSnapshot: (snapshot: LarkBridgeSnapshot) => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState(() => {
    const firstSetup = !presets.some(preset => preset.todoId !== null || preset.enabled === true);
    return presets.map(preset => ({
      preset,
      enabled: preset.enabled === true || (firstSetup && preset.status === 'unconfigured'
        && preset.available === true && preset.defaultEnabled === true),
      cadence: String(preset.cadenceMinutes ?? preset.defaultCadenceMinutes),
    }));
  });
  const [error, setError] = useState<string | null>(null);
  const settings: LarkStewardPresetSetting[] = draft.flatMap(({ preset, enabled, cadence }) => {
    const canChange = preset.enabled === true || (preset.enabled === false && preset.available === true);
    const originalCadence = preset.cadenceMinutes ?? preset.defaultCadenceMinutes;
    const changed = enabled !== preset.enabled || (preset.available === true && enabled && Number(cadence) !== originalCadence);
    return canChange && changed ? [{ id: preset.id, enabled, ...(enabled ? { cadenceMinutes: Number(cadence) } : {}) }] : [];
  });
  const invalid = settings.some(setting => setting.enabled && !isStewardMonitorCadence(setting.cadenceMinutes));

  const submit = async () => {
    if (busy || invalid || !settings.length || error) return;
    onBusy(true);
    try {
      const snapshot = await configureLarkStewardPresets(token, { bindingId, goalId, settings });
      onSnapshot(snapshot);
      onClose();
    } catch {
      setError(t('loopx.bridge.presetSaveUnconfirmed'));
    } finally {
      onBusy(false);
    }
  };

  const refresh = async () => {
    if (busy) return;
    onBusy(true);
    try {
      onSnapshot(await fetchLarkBridgeSnapshot(token));
      onClose();
    } catch {
      setError(t('loopx.bridge.presetSaveUnconfirmed'));
    } finally {
      onBusy(false);
    }
  };

  return (
    <Dialog title={t('loopx.bridge.configurePresets')} confirmLabel={t('loopx.bridge.savePresets')}
      onConfirm={() => void submit()} onCancel={onClose} cancelDisabled={busy}
      confirmDisabled={busy || invalid || !settings.length || !!error}>
      {draft.map(({ preset, enabled, cadence }, index) => (
        <div className="loopx-steward-preset-field" key={preset.id}>
          <label className="dialog-option">
            <input type="checkbox" checked={enabled} disabled={busy || preset.enabled === null || (preset.available !== true && !preset.enabled)}
              onChange={event => setDraft(rows => rows.map((row, at) => at === index ? { ...row, enabled: event.target.checked } : row))} />
            <span className="dialog-option-text">
              <span>{t(`loopx.bridge.preset.${preset.id}`)}</span>
              {preset.available !== true && <span className="dialog-option-hint">{presetStatus(preset, true)}</span>}
            </span>
          </label>
          {preset.available === true && (
            <label className="loopx-steward-preset-cadence dialog-field">
              <span>{t('loopx.bridge.presetCadence')}</span>
              <input type="number" inputMode="numeric" min={30} max={10080} step={1} value={cadence}
                disabled={busy || preset.enabled === null || !enabled} aria-invalid={enabled && !isStewardMonitorCadence(Number(cadence))}
                onChange={event => setDraft(rows => rows.map((row, at) => at === index ? { ...row, cadence: event.target.value } : row))} />
              <span>{formatCadenceMinutes(Number(cadence))}</span>
            </label>
          )}
        </div>
      ))}
      {invalid && <p className="dialog-message" role="status">{t('loopx.bridge.presetCadenceRange')}</p>}
      {error && <p className="dialog-message" role="alert">{error} <button type="button" className="ghost" disabled={busy} onClick={() => void refresh()}>{t('loopx.bridge.refreshPresets')}</button></p>}
    </Dialog>
  );
}

export function StewardLarkNotifyControls({
  conn,
  revision,
  token,
  busy,
  onBusy,
  onSnapshot,
  onReload,
  onError,
  currentGoalState,
}: {
  conn: LarkBridgeConnection;
  revision: number;
  token: string | undefined;
  busy: boolean;
  onBusy: (v: boolean) => void;
  onSnapshot: (snap: LarkBridgeSnapshot) => void;
  /** Reads the connections again: after Core refuses a change, what this page holds may be out of date. */
  onReload: () => void;
  onError?: (msg: string | null) => void;
  currentGoalState?: {
    goalConnections: GoalTopicConnection[];
    goalConnectionsError: { code: string; message: string } | null;
  };
}) {
  const idPrefix = useId();
  const attn = conn.ownerAttention;
  const steward = conn.managedSteward;
  const report = steward?.report ?? null;
  const scheduleReady = Boolean(steward?.available && steward.prepared);

  const [localError, setLocalError] = useState<string | null>(null);
  const [enableRefused, setEnableRefused] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const [presetEditorOpen, setPresetEditorOpen] = useState(false);

  const parsedSchedule = parseStewardReportSchedule(report?.schedule, defaultLocalTimeZone());
  const scheduleSig = JSON.stringify(report?.schedule ?? null);
  const [reportEditorOpen, setReportEditorOpen] = useState(false);
  const [reportFreq, setReportFreq] = useState<StewardReportFrequency>(parsedSchedule.frequency);
  const [reportWeekday, setReportWeekday] = useState<StewardReportWeekday>(parsedSchedule.weekday);
  const [reportTime, setReportTime] = useState<string>(`${parsedSchedule.hour}:${parsedSchedule.minute}`);
  const [reportTz, setReportTz] = useState<string>(parsedSchedule.timezone);
  const [reportPreview, setReportPreview] = useState<StewardReportPlanPreview | null>(null);

  useEffect(() => {
    const next = parseStewardReportSchedule(report?.schedule, defaultLocalTimeZone());
    setReportFreq(next.frequency);
    setReportWeekday(next.weekday);
    setReportTime(`${next.hour}:${next.minute}`);
    setReportTz(next.timezone);
  }, [scheduleSig]);

  if (conn.contextKind !== 'steward' || conn.audience !== 'owner') return null;

  const setError = (msg: string | null) => {
    setLocalError(msg);
    onError?.(msg);
  };

  const toggleOwnerNotifications = async () => {
    if (busy || !attn?.available || !conn.contextAvailable) return;
    const targetEnabled = !attn.enabled;
    onBusy(true);
    setError(null);
    setEnableRefused(false);
    try {
      const next = await setStewardOwnerNotifications(
        token,
        {
          bindingId: conn.bindingId,
          bindingRevision: revision,
          revision: attn.revision,
          enabled: targetEnabled,
        },
        currentGoalState,
      );
      onSnapshot(next);
    } catch (err) {
      // Core answers a stale revision, a changed binding and a missing private-chat route with the
      // same 400. This page cannot tell them apart, so it says that and reads the connection again.
      if (err instanceof LarkBridgeError && err.status === 400) {
        if (targetEnabled) setEnableRefused(true);
        onReload();
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      onBusy(false);
    }
  };

  const currentDraftSchedule = () => {
    const [hour = '09', minute = '00'] = reportTime.split(':');
    return buildStewardReportSchedule({
      frequency: reportFreq,
      weekday: reportWeekday,
      hour,
      minute,
      timezone: reportTz,
      startDate: parsedSchedule.startDate || undefined,
      scheduleId: parsedSchedule.scheduleId,
    });
  };

  const formatReportError = (err: unknown): string => {
    if (err instanceof LarkBridgeError && err.code === 'managed_steward_report_pending') {
      return t('loopx.bridge.reportControl.pendingError');
    }
    return err instanceof Error ? err.message : String(err);
  };

  const startReportPreview = async (operation: StewardReportOperation) => {
    if (busy) return;
    onBusy(true);
    setError(null);
    setNotice(null);
    try {
      const schedule = operation === 'enable' ? currentDraftSchedule() : undefined;
      const preview = await previewStewardReport(token, {
        bindingId: conn.bindingId,
        operation,
        schedule,
      });
      setReportPreview(preview);
    } catch (err) {
      setError(formatReportError(err));
    } finally {
      onBusy(false);
    }
  };

  const confirmReportPreview = async () => {
    if (busy || !reportPreview) return;
    onBusy(true);
    setError(null);
    try {
      const result = await applyStewardReport(token, {
        bindingId: conn.bindingId,
        operation: reportPreview.operation,
        schedule: reportPreview.schedule,
        planId: reportPreview.planId,
      });
      setReportPreview(null);
      setReportEditorOpen(false);
      // The snapshot already shows the plan as cancelled; the open question is only whether the run stopped.
      setNotice(result.stopUnconfirmed ? t('loopx.bridge.reportControl.stopUnconfirmed') : null);
      onSnapshot(result.snapshot);
    } catch (err) {
      setError(formatReportError(err));
    } finally {
      onBusy(false);
    }
  };

  const tzValid = isValidTimeZone(reportTz);
  const timeValid = /^([01]\d|2[0-3]):([0-5]\d)$/.test(reportTime);
  const executionAvailable = steward?.executionAvailable !== false;
  const canConfigureManaged = Boolean(conn.contextAvailable && executionAvailable && steward?.available && steward.prepared);
  const canEnableManaged = canConfigureManaged && steward?.goalActive !== false;

  const ownerHealthLine = (() => {
    if (!attn || !attn.available) {
      return { text: t('loopx.bridge.ownerNotify.unavailable'), warn: false };
    }
    if (!attn.enabled) {
      return {
        text: enableRefused ? t('loopx.bridge.ownerNotify.enableRefused') : t('loopx.bridge.ownerNotify.off'),
        warn: enableRefused,
      };
    }
    if (attn.errorCode === 'source_incomplete' && attn.sourceCoverage && attn.failedCount === 0) {
      return {
        text: t(
          'loopx.bridge.ownerNotify.partialSource',
          attn.sourceCoverage.unavailableGoalCount,
          attn.sourceCoverage.readGoalCount,
        ),
        warn: true,
      };
    }
    if (attn.errorCode || attn.failedCount > 0) {
      return {
        text:
          attn.failedCount > 0
            ? t('loopx.bridge.ownerNotify.failedSummary', attn.failedCount, attn.pendingCount)
            : t('loopx.bridge.ownerNotify.errorRecovery'),
        warn: true,
      };
    }
    const base =
      attn.pendingCount > 0
        ? t('loopx.bridge.ownerNotify.activePending', attn.pendingCount)
        : t('loopx.bridge.ownerNotify.active');
    return {
      text: attn.unconfirmedCount > 0 ? `${base} · ${t('loopx.bridge.ownerNotify.unconfirmed', attn.unconfirmedCount)}` : base,
      warn: attn.unconfirmedCount > 0,
    };
  })();

  const deliveryText = report?.available ? reportDeliveryLabel(report) : null;
  const scheduleLine = report && report.available ? stewardReportScheduleText(report, weekdayLabel) : null;

  return (
    <div className="steward-notify-controls" data-testid={`steward-notify-controls-${conn.bindingId}`}>
      <div className="steward-notify-switch-row" data-testid={`steward-owner-notify-${conn.bindingId}`}>
        <div className="steward-notify-switch-copy">
          <span className="steward-notify-label">{t('loopx.bridge.ownerNotify.title')}</span>
          <span className={`steward-notify-health${ownerHealthLine.warn ? ' personal-warning' : ''}`} role="status">
            {ownerHealthLine.text}
          </span>
        </div>
        <button
          type="button"
          className="personal-switch"
          role="switch"
          aria-label={t('loopx.bridge.ownerNotify.switchAria', conn.projectTitle)}
          aria-checked={Boolean(attn?.available && attn.enabled)}
          disabled={busy || !attn?.available || !conn.contextAvailable}
          onClick={() => void toggleOwnerNotifications()}
        >
          <span />
        </button>
      </div>

      {attn?.available && attn.enabled && attn.sourceFailures.length > 0 && (
        <details className="loopx-bridge-diagnostics">
          <summary>{t('loopx.bridge.ownerNotify.unavailableGoals', attn.sourceFailures.length)}</summary>
          <ul className="steward-source-failures">
            {attn.sourceFailures.map((item) => (
              <li key={item.goalId}>
                <code>{item.goalId}</code> · {item.errorCode}
              </li>
            ))}
          </ul>
        </details>
      )}

      {!scheduleReady && (
        <p className="steward-notify-health" role="status" data-testid={`steward-schedule-state-${conn.bindingId}`}>
          {stewardScheduleStateText(steward)}
        </p>
      )}

      {scheduleReady && steward && (
        <div className="steward-schedule-controls">
          {!executionAvailable && (
            <p className="steward-notify-health personal-warning" role="status">
              {t('loopx.bridge.stewardExecUnavailable')}
            </p>
          )}
          {steward?.goalActive === false && (
            <p className="steward-notify-health personal-warning" role="status">
              {t('loopx.bridge.stewardGoalStopped')}
            </p>
          )}

          <div className="steward-control-block" data-testid={`steward-monitor-controls-${conn.bindingId}`}>
            <div className="steward-control-head">
              <span className="steward-notify-label">{t('loopx.bridge.monitorControl.label')}</span>
              {steward.presets && steward.presets.length > 0 && canEnableManaged && steward.goalId && (
                <button type="button" className="ghost" disabled={busy} onClick={() => {
                  setReportPreview(null);
                  setPresetEditorOpen(true);
                }}>
                  {t('loopx.bridge.configurePresets')}
                </button>
              )}
            </div>
            {steward.presets === null ? (
              <span className="steward-notify-health">
                {stewardMonitorStatusText(steward)}
              </span>
            ) : steward.presets.map(preset => (
              <p className="loopx-bridge-meta" key={preset.id}>
                <span>{t(`loopx.bridge.preset.${preset.id}`)}</span>
                <span>{presetStatus(preset, steward.goalActive)}</span>
                {preset.enabled && steward.goalActive && preset.available === true && preset.nextDueAt
                    && Number.isFinite(Date.parse(preset.nextDueAt)) && (
                  <span>{t('loopx.bridge.nextWakeup', formatDateTime(preset.nextDueAt))}</span>
                )}
              </p>
            ))}
            {presetEditorOpen && canEnableManaged && steward.goalId && steward.presets && (
              <StewardPresetDialog
                key={conn.bindingId}
                presets={steward.presets} bindingId={conn.bindingId} goalId={steward.goalId}
                token={token} busy={busy} onBusy={onBusy} onSnapshot={onSnapshot}
                onClose={() => setPresetEditorOpen(false)}
              />
            )}
          </div>

          {report && (
            <div className="steward-control-block" data-testid={`steward-report-controls-${conn.bindingId}`}>
              <div className="steward-control-head">
                <div className="steward-control-title-group">
                  <span className="steward-notify-label">{t('loopx.bridge.reportControl.label')}</span>
                  {!report.available ? (
                    <span className="steward-notify-health personal-warning">
                      {t('loopx.bridge.reportControl.unavailable')}
                    </span>
                  ) : (
                    <span className="steward-notify-health">
                      {report.enabled
                        ? `${t('loopx.bridge.reportControl.enabled')}${scheduleLine ? ` · ${scheduleLine}` : ''}`
                        : report.configured
                          ? t('loopx.bridge.reportControl.paused')
                          : t('loopx.bridge.reportControl.notEnabled')}
                      {report.enabled && report.nextDueAt && Number.isFinite(Date.parse(report.nextDueAt))
                        ? ` · ${t('loopx.bridge.nextWakeup', formatDateTime(report.nextDueAt))}`
                        : ''}
                      {deliveryText ? ` · ${deliveryText}` : ''}
                    </span>
                  )}
                </div>
                {report.available && (
                  <div className="steward-control-inline">
                    <button
                      type="button"
                      className="ghost"
                      disabled={busy || !canEnableManaged}
                      onClick={() => {
                        setReportPreview(null);
                        setReportEditorOpen((open) => !open);
                      }}
                    >
                      {reportEditorOpen
                        ? t('common.cancel')
                        : report.enabled
                          ? t('loopx.bridge.reportControl.edit')
                          : t('loopx.bridge.reportControl.configure')}
                    </button>
                    {report.enabled && (
                      <button
                        type="button"
                        className="ghost"
                        disabled={busy || !canConfigureManaged}
                        onClick={() => void startReportPreview('pause')}
                      >
                        {t('loopx.bridge.reportControl.pause')}
                      </button>
                    )}
                    {report.configured && (
                      <button
                        type="button"
                        className="ghost"
                        disabled={busy || !canConfigureManaged}
                        onClick={() => void startReportPreview('cancel')}
                      >
                        {report.deliveryStatus === 'generation_failed'
                          ? t('loopx.bridge.reportControl.cancelFailed')
                          : t('loopx.bridge.reportControl.cancel')}
                      </button>
                    )}
                  </div>
                )}
              </div>

              {report.available && reportEditorOpen && (
                <div className="steward-report-editor" data-testid="steward-report-editor">
                  <div className="steward-report-grid">
                    <label className="goal-task-field" htmlFor={`${idPrefix}-rep-freq`}>
                      <span>{t('loopx.bridge.reportControl.frequency')}</span>
                      <select
                        id={`${idPrefix}-rep-freq`}
                        value={reportFreq}
                        disabled={busy || !canEnableManaged}
                        onChange={(e) => setReportFreq(e.target.value === 'WEEKLY' ? 'WEEKLY' : 'DAILY')}
                      >
                        <option value="DAILY">{t('loopx.bridge.reportControl.daily')}</option>
                        <option value="WEEKLY">{t('loopx.bridge.reportControl.weekly')}</option>
                      </select>
                    </label>
                    {reportFreq === 'WEEKLY' && (
                      <label className="goal-task-field" htmlFor={`${idPrefix}-rep-day`}>
                        <span>{t('loopx.bridge.reportControl.weekday')}</span>
                        <select
                          id={`${idPrefix}-rep-day`}
                          value={reportWeekday}
                          disabled={busy || !canEnableManaged}
                          onChange={(e) => setReportWeekday(e.target.value as StewardReportWeekday)}
                        >
                          {STEWARD_REPORT_WEEKDAYS.map((day) => (
                            <option key={day} value={day}>
                              {weekdayLabel(day)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    <label className="goal-task-field" htmlFor={`${idPrefix}-rep-time`}>
                      <span>{t('loopx.bridge.reportControl.time')}</span>
                      <input
                        id={`${idPrefix}-rep-time`}
                        type="time"
                        value={reportTime}
                        disabled={busy || !canEnableManaged}
                        onChange={(e) => setReportTime(e.target.value)}
                      />
                    </label>
                    <label className="goal-task-field" htmlFor={`${idPrefix}-rep-tz`}>
                      <span>{t('loopx.bridge.reportControl.timezone')}</span>
                      <input
                        id={`${idPrefix}-rep-tz`}
                        type="text"
                        value={reportTz}
                        aria-invalid={!tzValid}
                        disabled={busy || !canEnableManaged}
                        onChange={(e) => setReportTz(e.target.value)}
                      />
                    </label>
                  </div>
                  {!tzValid && (
                    <p className="personal-warning" role="alert">
                      {t('loopx.bridge.reportControl.invalidTimezone')}
                    </p>
                  )}
                  <div className="settings-actions-inline">
                    <button
                      type="button"
                      className="primary"
                      disabled={busy || !canEnableManaged || !tzValid || !timeValid}
                      onClick={() => void startReportPreview('enable')}
                    >
                      {report.enabled
                        ? t('loopx.bridge.reportControl.updateSchedule')
                        : t('loopx.bridge.reportControl.enable')}
                    </button>
                  </div>
                </div>
              )}

              {reportPreview && (
                <div
                  className="loopx-notify-confirm steward-preview-confirm"
                  role="region"
                  data-testid="steward-report-confirm"
                  aria-label={t('loopx.bridge.reportControl.label')}
                >
                  <p>
                    {reportPreview.operation === 'enable'
                      ? t(
                          'loopx.bridge.reportControl.confirmEnable',
                          formatStewardReportScheduleText(reportPreview.schedule, weekdayLabel) ?? reportTime,
                        )
                      : reportPreview.operation === 'pause'
                        ? t('loopx.bridge.reportControl.confirmPause')
                        : t('loopx.bridge.reportControl.confirmCancel')}
                  </p>
                  <div className="settings-actions-inline">
                    <button type="button" className="primary" disabled={busy} onClick={() => void confirmReportPreview()}>
                      {t('loopx.bridge.previewConfirm')}
                    </button>
                    <button type="button" className="ghost" disabled={busy} onClick={() => setReportPreview(null)}>
                      {t('common.cancel')}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {notice && (
        <p className="steward-notify-health" role="status" data-testid="steward-report-notice">
          {notice}
        </p>
      )}
      {localError && (
        <p className="personal-warning steward-notify-error" role="alert">
          {localError}
        </p>
      )}
    </div>
  );
}
