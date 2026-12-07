import { useEffect, useRef, useState } from 'react';
import { formatDateTime, localeTag, t } from '../i18n';
import {
  BackupApiError,
  MAX_BACKUP_COMPARISON_BYTES,
  compareConfigurationSnapshots,
  exportConfigurationBackup,
  fetchStateRecoveryProfile,
  inspectStateBackup,
  listStateRecoveries,
  parseConfigurationSnapshotText,
  readStateRecovery,
  restoreConfigurationCheckpoint,
  uploadRecoveryInput,
  type ConfigurationBackupComparison,
  type ConfigurationBackupResult,
  type RecoveryComponent,
  type RecoveryHistoryItem,
  type StateRecoveryResult,
} from '../loopx/configuration-backup';
import { sortGoalTree, type LoopxGoal } from '../loopx/status';
import { SettingsSection } from './PageNavigation';

type BackupMode = 'configuration' | 'state';
type SnapshotFile = { name: string; data: Record<string, unknown> };

function ownerLabel(ownerKind: string): string {
  switch (ownerKind) {
    case 'configuration': return t('loopx.backup.owner.configuration');
    case 'coordination_authority': return t('loopx.backup.owner.coordination_authority');
    case 'sqlite_storage': return t('loopx.backup.owner.sqlite_storage');
    case 'recovery': return t('loopx.backup.owner.recovery');
    default: return t('loopx.backup.owner.unknown');
  }
}

function nextActionLabel(nextAction: string): string {
  switch (nextAction) {
    case 'retain_isolated_configuration': return t('loopx.backup.next.retain_isolated_configuration');
    case 'review_goal_identity_before_adoption': return t('loopx.backup.next.review_goal_identity_before_adoption');
    case 'inspect_captured_authority_with_owner': return t('loopx.backup.next.inspect_captured_authority_with_owner');
    case 'use_provider_recovery_owner': return t('loopx.backup.next.use_provider_recovery_owner');
    case 'retain_historical_database': return t('loopx.backup.next.retain_historical_database');
    case 'inspect_database_with_owner': return t('loopx.backup.next.inspect_database_with_owner');
    case 'inspect_configuration_with_owner': return t('loopx.backup.next.inspect_configuration_with_owner');
    case 'classify_remaining_owner_state': return t('loopx.backup.next.classify_remaining_owner_state');
    default: return t('loopx.backup.next.default');
  }
}

function stateErrorLabel(code: string): string {
  switch (code) {
    case 'archive_digest_mismatch': return t('loopx.backup.err.archive_digest_mismatch');
    case 'manifest_disagreement': return t('loopx.backup.err.manifest_disagreement');
    case 'recovery_destination_exists': return t('loopx.backup.err.recovery_destination_exists');
    case 'recovery_capacity_exceeded': return t('loopx.backup.err.recovery_capacity_exceeded');
    case 'recovery_input_unavailable': return t('loopx.backup.err.recovery_input_unavailable');
    case 'recovery_owner_timeout': return t('loopx.backup.err.recovery_owner_timeout');
    case 'authority_history_capacity': return t('loopx.backup.err.authority_history_capacity');
    case 'member_witness_mismatch': return t('loopx.backup.err.member_witness_mismatch');
    default: return t('loopx.backup.err.stateGeneric');
  }
}

function componentStateLabel(state: RecoveryComponent['state']): string {
  if (state === 'readable') return t('loopx.backup.stateReadable');
  if (state === 'historical_only') return t('loopx.backup.stateHistoricalOnly');
  return t('loopx.backup.stateUnknown');
}

function triggerJsonDownload(filename: string, data: Record<string, unknown>): void {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2) + '\n'], { type: 'application/json' }));
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
  } finally {
    URL.revokeObjectURL(url);
  }
}

function ConfigurationComparisonSection({
  token,
  disabled,
  onBusyChange,
  onResetParent,
  onReview,
}: {
  token: string | undefined;
  disabled: boolean;
  onBusyChange: (busy: boolean) => void;
  onResetParent: () => void;
  onReview: (backup: Record<string, unknown>) => void;
}) {
  const [snapshots, setSnapshots] = useState<[SnapshotFile | null, SnapshotFile | null]>([null, null]);
  const [comparison, setComparison] = useState<ConfigurationBackupComparison | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const labels = [t('loopx.backup.compareBefore'), t('loopx.backup.compareAfter')] as const;

  async function selectSnapshot(file: File | undefined, index: 0 | 1) {
    setComparison(null);
    setError('');
    onResetParent();
    setSnapshots(prev => (index === 0 ? [null, prev[1]] : [prev[0], null]));
    if (!file) return;
    setBusy(true);
    onBusyChange(true);
    try {
      if (file.size > MAX_BACKUP_COMPARISON_BYTES) {
        throw new Error(t('loopx.backup.fileTooLarge'));
      }
      const data = parseConfigurationSnapshotText(await file.text());
      if (!alive.current) return;
      const chosen: SnapshotFile = { name: file.name, data };
      setSnapshots(prev => (index === 0 ? [chosen, prev[1]] : [prev[0], chosen]));
    } catch (err) {
      if (alive.current) {
        setError(err instanceof BackupApiError && err.errorCode === 'invalid_snapshot_json'
          ? t('loopx.backup.invalidJson')
          : err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (alive.current) {
        setBusy(false);
        onBusyChange(false);
      }
    }
  }

  async function runCompare() {
    if (!snapshots[0] || !snapshots[1]) return;
    setBusy(true);
    onBusyChange(true);
    setComparison(null);
    setError('');
    onResetParent();
    try {
      const next = await compareConfigurationSnapshots(token, snapshots[0].data, snapshots[1].data);
      if (alive.current) setComparison(next);
    } catch (err) {
      if (alive.current) {
        setError(err instanceof BackupApiError && err.errorCode === 'comparison_size_exceeded'
          ? t('loopx.backup.fileTooLarge')
          : err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (alive.current) {
        setBusy(false);
        onBusyChange(false);
      }
    }
  }

  return (
    <details className="loopx-backup-disclosure">
      <summary>{t('loopx.backup.compareHeading')}</summary>
      <div className="loopx-backup-disclosure-body">
        <p className="loopx-notify-note">{t('loopx.backup.compareHint')}</p>
        <p className="loopx-notify-note">{t('loopx.backup.compareLimits')}</p>
        <div className="loopx-backup-grid">
          {([0, 1] as const).map(idx => (
            <label className="loopx-backup-file-field" key={idx}>
              <span>{labels[idx]}</span>
              <input
                type="file"
                accept=".json,application/json"
                aria-label={labels[idx]}
                disabled={busy || disabled}
                onChange={event => {
                  const file = event.currentTarget.files?.[0];
                  event.currentTarget.value = '';
                  void selectSnapshot(file, idx);
                }}
              />
              <span className="loopx-backup-file-name">{snapshots[idx]?.name ?? t('loopx.backup.noFile')}</span>
            </label>
          ))}
        </div>
        <div className="loopx-bridge-actions">
          <button
            type="button"
            className="ghost"
            disabled={busy || disabled || !snapshots[0] || !snapshots[1]}
            onClick={() => void runCompare()}
          >
            {busy ? t('loopx.backup.compareBusy') : t('loopx.backup.compareRun')}
          </button>
        </div>
        {error && <p className="personal-warning" role="alert">{error}</p>}
        {comparison && (
          <div className="loopx-backup-result">
            <p className="loopx-backup-status-line" role="status">
              {t('loopx.backup.compareStatus', comparison.change_count)}
            </p>
            <div className="loopx-backup-grid">
              {([0, 1] as const).map(idx => {
                const isBefore = idx === 0;
                const snapshot = snapshots[idx];
                const ids = isBefore ? comparison.before_goal_ids : comparison.after_goal_ids;
                const onlyHere = isBefore ? comparison.only_in_before : comparison.only_in_after;
                const hasMachine = isBefore
                  ? comparison.before_machine_configuration_present
                  : comparison.after_machine_configuration_present;
                const digest = isBefore ? comparison.before_sha256 : comparison.after_sha256;
                return (
                  <div className="loopx-backup-card" key={idx}>
                    <strong>{labels[idx]}: {snapshot?.name}</strong>
                    <p className="loopx-notify-note">{t('loopx.backup.summaryCounts', ids.length, hasMachine)}</p>
                    <details className="loopx-bridge-diagnostics">
                      <summary>{t('loopx.backup.compareCohortDetails')}</summary>
                      <dl className="loopx-bridge-diag-grid">
                        <dt>SHA-256</dt>
                        <dd><code>{digest}</code></dd>
                        <dt>{t('loopx.backup.compareGoals')}</dt>
                        <dd>{ids.join(', ') || t('loopx.backup.compareNone')}</dd>
                        <dt>{t('loopx.backup.compareOnlyHere')}</dt>
                        <dd>{onlyHere.join(', ') || t('loopx.backup.compareNone')}</dd>
                      </dl>
                    </details>
                    <button
                      type="button"
                      className="ghost"
                      disabled={busy || disabled}
                      onClick={() => { if (snapshot) onReview(snapshot.data); }}
                    >
                      {isBefore ? t('loopx.backup.reviewBefore') : t('loopx.backup.reviewAfter')}
                    </button>
                  </div>
                );
              })}
            </div>
            {comparison.changes.length === 0 ? (
              <p className="loopx-notify-note">{t('loopx.backup.compareIdentical')}</p>
            ) : (
              <div className="loopx-backup-diffs" aria-label={t('loopx.backup.compareDiffLabel')}>
                {comparison.changes.map(change => (
                  <details className="loopx-backup-diff-item" key={change.path}>
                    <summary><code>{change.path}</code></summary>
                    <div className="loopx-backup-grid">
                      <div>
                        <span className="loopx-backup-diff-label">{labels[0]}</span>
                        <pre className="loopx-backup-pre">
                          {change.before_present
                            ? JSON.stringify(change.before, null, 2)
                            : t('loopx.backup.compareAbsent')}
                        </pre>
                      </div>
                      <div>
                        <span className="loopx-backup-diff-label">{labels[1]}</span>
                        <pre className="loopx-backup-pre">
                          {change.after_present
                            ? JSON.stringify(change.after, null, 2)
                            : t('loopx.backup.compareAbsent')}
                        </pre>
                      </div>
                    </div>
                  </details>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </details>
  );
}

function StateRecoveryPanel({
  token,
  failed,
}: {
  token: string | undefined;
  failed: boolean;
}) {
  const [supported, setSupported] = useState<boolean | null>(null);
  const [archive, setArchive] = useState<File | null>(null);
  const [manifest, setManifest] = useState<File | null>(null);
  const [audit, setAudit] = useState<StateRecoveryResult | null>(null);
  const [history, setHistory] = useState<RecoveryHistoryItem[] | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pendingRef, setPendingRef] = useState<string | null>(null);
  const generation = useRef(0);

  useEffect(() => {
    if (failed) {
      setSupported(null);
      return;
    }
    let active = true;
    void fetchStateRecoveryProfile(token)
      .then(profile => { if (active) setSupported(profile.supported); })
      .catch(() => { if (active) setSupported(false); });
    return () => { active = false; };
  }, [token, failed]);

  async function runStateOp(op: () => Promise<void>) {
    setBusy(true);
    setError('');
    try {
      await op();
    } catch (err) {
      const code = err instanceof BackupApiError ? err.errorCode : '';
      if (code === 'authority_history_capacity') setPendingRef(null);
      setError(stateErrorLabel(code));
    } finally {
      setBusy(false);
    }
  }

  function chooseFile(file: File | null, kind: 'archive' | 'manifest') {
    generation.current++;
    setAudit(null);
    setError('');
    setPendingRef(null);
    if (kind === 'archive') setArchive(file);
    else setManifest(file);
  }

  const controlsDisabled = busy || failed || supported !== true;

  return (
    <div className="loopx-backup-panel" role="tabpanel" aria-label={t('loopx.backup.mode.state')}>
      {supported === false && !failed && (
        <p className="personal-warning" role="alert">{t('loopx.backup.stateUnsupported')}</p>
      )}
      <p className="loopx-notify-note">{t('loopx.backup.stateHint')}</p>

      <div className="loopx-backup-grid">
        <label className="loopx-backup-file-field">
          <span>{t('loopx.backup.stateArchive')}</span>
          <input
            type="file"
            accept=".gz,.tgz"
            aria-label={t('loopx.backup.stateArchive')}
            disabled={controlsDisabled}
            onChange={event => chooseFile(event.currentTarget.files?.[0] ?? null, 'archive')}
          />
          <span className="loopx-backup-file-name">{archive?.name ?? t('loopx.backup.noFile')}</span>
        </label>
        <label className="loopx-backup-file-field">
          <span>{t('loopx.backup.stateManifest')}</span>
          <input
            type="file"
            accept=".json,application/json"
            aria-label={t('loopx.backup.stateManifest')}
            disabled={controlsDisabled}
            onChange={event => chooseFile(event.currentTarget.files?.[0] ?? null, 'manifest')}
          />
          <span className="loopx-backup-file-name">{manifest?.name ?? t('loopx.backup.noFile')}</span>
        </label>
      </div>

      <div className="loopx-bridge-actions">
        <button
          type="button"
          className="primary"
          disabled={controlsDisabled || !archive || !manifest}
          onClick={() => void runStateOp(async () => {
            if (!archive || !manifest) return;
            const current = generation.current;
            setAudit(null);
            setPendingRef(null);
            const savedArchive = await uploadRecoveryInput(token, archive, 'archive');
            const savedManifest = await uploadRecoveryInput(token, manifest, 'manifest');
            if (current !== generation.current) return;
            setPendingRef(savedArchive.checkpoint_ref ?? null);
            const verified = await inspectStateBackup(token, savedArchive.input_ref, savedManifest.input_ref);
            if (current === generation.current) {
              setAudit(verified);
              setPendingRef(null);
            }
          })}
        >
          {busy ? t('loopx.backup.restoring') : t('loopx.backup.stateVerify')}
        </button>
        <button
          type="button"
          className="ghost"
          disabled={controlsDisabled}
          onClick={() => void runStateOp(async () => {
            const listed = await listStateRecoveries(token);
            setHistory(listed.items);
            setHasMore(listed.has_more);
          })}
        >
          {t('loopx.backup.stateHistory')}
        </button>
      </div>

      {error && <p className="personal-warning" role="alert">{error}</p>}
      {error && pendingRef && (
        <div className="loopx-bridge-actions">
          <button
            type="button"
            className="ghost"
            disabled={busy}
            onClick={() => void runStateOp(async () => {
              const recovered = await readStateRecovery(token, pendingRef);
              setAudit(recovered);
              setPendingRef(null);
            })}
          >
            {t('loopx.backup.stateCheckExisting')}
          </button>
        </div>
      )}

      {audit && (
        <div className="loopx-backup-result" aria-label={t('loopx.backup.checkpointDetails')}>
          <p className="loopx-backup-status-line" role="status">
            {audit.historical_readback
              ? t('loopx.backup.stateStatusHistorical')
              : t('loopx.backup.stateStatusFresh')}
          </p>
          <p className="loopx-notify-note">
            {t('loopx.backup.stateObservedAt')}: <time dateTime={audit.observed_at}>{formatDateTime(audit.observed_at)}</time>
          </p>
          <dl className="loopx-backup-metrics">
            <div>
              <dt>{t('loopx.backup.stateReadable')}</dt>
              <dd>{audit.summary.readable}</dd>
            </div>
            <div>
              <dt>{t('loopx.backup.stateHistoricalOnly')}</dt>
              <dd>{audit.summary.historical_only}</dd>
            </div>
            <div>
              <dt>{t('loopx.backup.stateUnknown')}</dt>
              <dd>{audit.summary.unknown}</dd>
            </div>
          </dl>
          <p className="loopx-notify-note">{t('loopx.backup.stateLegacyWarning')}</p>
          <ul className="loopx-bridge-list">
            {audit.components.map(row => (
              <li className="loopx-bridge-row" key={row.component_id}>
                <div className="loopx-bridge-row-head">
                  <div className="loopx-bridge-row-title">
                    <strong>{ownerLabel(row.owner_kind)}</strong>
                    {typeof row.facts.goal_id === 'string' && (
                      <span className="loopx-bridge-tag">{row.facts.goal_id}</span>
                    )}
                  </div>
                  <span className="loopx-bridge-tag">{componentStateLabel(row.state)}</span>
                </div>
                {typeof row.facts.todo_count === 'number' && (
                  <p className="loopx-bridge-meta">
                    <span>{t('loopx.backup.stateTasksCommits', row.facts.todo_count, String(row.facts.history_commits ?? '—'))}</span>
                  </p>
                )}
                <p className="loopx-notify-note">{nextActionLabel(row.next_action)}</p>
              </li>
            ))}
          </ul>
          <details className="loopx-bridge-diagnostics">
            <summary>{t('loopx.backup.checkpointDetails')}</summary>
            <dl className="loopx-bridge-diag-grid">
              <dt>recovery_id</dt>
              <dd><code>{audit.recovery_id}</code></dd>
              <dt>checkpoint_ref</dt>
              <dd><code>{audit.checkpoint_ref}</code></dd>
              {audit.measurements ? (
                <>
                  <dt>{t('loopx.backup.stateArchiveBytes')}</dt>
                  <dd>{audit.measurements.archive_bytes.toLocaleString(localeTag())}</dd>
                  <dt>{t('loopx.backup.stateRegularBytes')}</dt>
                  <dd>{audit.measurements.regular_file_bytes.toLocaleString(localeTag())}</dd>
                  <dt>{t('loopx.backup.stateProcessingMs')}</dt>
                  <dd>{audit.measurements.archive_processing_ms.toLocaleString(localeTag())} ms</dd>
                  <dt>{t('loopx.backup.stateOwnerReadMs')}</dt>
                  <dd>{audit.measurements.owner_read_ms.toLocaleString(localeTag())} ms</dd>
                </>
              ) : (
                <>
                  <dt>measurements</dt>
                  <dd>{t('loopx.backup.stateNoMeasurements')}</dd>
                </>
              )}
            </dl>
            <ul className="loopx-backup-diag-list">
              {audit.components.map(row => (
                <li key={row.component_id}>
                  <code>{row.component_id}: {row.reason_code}</code>
                  {row.owner_kind === 'coordination_authority' && row.state === 'readable' && (
                    <span className="loopx-backup-diag-extra">
                      {typeof row.facts.provider_revision === 'string'
                        ? ` · ${t('loopx.backup.stateStorageCheckpoint')}: ${row.facts.provider_revision} · ${t('loopx.backup.stateCursor')}: ${String(row.facts.cursor)}`
                        : ` · ${t('loopx.backup.stateNoCheckpoint')}`}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </details>
        </div>
      )}

      {history !== null && (
        <div className="loopx-backup-history">
          <h3 className="settings-subtitle">{t('loopx.backup.stateHistory')}</h3>
          {history.length === 0 ? (
            <p className="loopx-notify-note">{t('loopx.backup.stateHistoryEmpty')}</p>
          ) : (
            <ul className="loopx-bridge-list">
              {history.map(item => (
                <li className="loopx-bridge-row" key={item.checkpoint_ref}>
                  <div className="loopx-bridge-row-head">
                    <code>{item.checkpoint_ref.slice(0, 12)}</code>
                    {item.observed_at && (
                      <span className="loopx-bridge-meta">{formatDateTime(item.observed_at)}</span>
                    )}
                    {item.available ? (
                      <button
                        type="button"
                        className="ghost"
                        disabled={busy}
                        onClick={() => void runStateOp(async () => {
                          setAudit(await readStateRecovery(token, item.checkpoint_ref));
                        })}
                      >
                        {t('loopx.backup.stateHistoryLoad')}
                      </button>
                    ) : (
                      <span className="loopx-bridge-tag">{t('loopx.backup.stateHistoryUnavailable')}</span>
                    )}
                  </div>
                  {item.summary && (
                    <p className="loopx-bridge-meta">
                      <span>{t('loopx.backup.stateReadable')}: {item.summary.readable}</span>
                      <span>{t('loopx.backup.stateHistoricalOnly')}: {item.summary.historical_only}</span>
                      <span>{t('loopx.backup.stateUnknown')}: {item.summary.unknown}</span>
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
          {hasMore && <p className="loopx-notify-note">{t('loopx.backup.stateHistoryMore')}</p>}
        </div>
      )}
    </div>
  );
}

/**
 * Settings → Backup & recovery:
 * Absorbs legacy dashboard Configuration Backup, Snapshot Comparison, and Full State Archive Inspection
 * directly into Workbench over LoopX Core's loopback HTTP endpoints.
 */
export function LoopxBackupSettings({
  token,
  goals,
  failed,
}: {
  token: string | undefined;
  goals: LoopxGoal[];
  failed: boolean;
}) {
  const [mode, setMode] = useState<BackupMode>('configuration');
  const [scopeGoalId, setScopeGoalId] = useState<string>('');
  const [backup, setBackup] = useState<Record<string, unknown> | null>(null);
  const [result, setResult] = useState<ConfigurationBackupResult | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);

  const activeGoals = sortGoalTree(goals.filter(g => g.activationState === 'active'));

  useEffect(() => {
    generation.current++;
    setBackup(null);
    setResult(null);
    setError('');
    setBusy(false);
    return () => { generation.current++; };
  }, [scopeGoalId]);

  async function runConfigOp(action: (isCurrent: () => boolean) => Promise<void>) {
    const reqId = generation.current;
    const isCurrent = () => reqId === generation.current;
    setBusy(true);
    setError('');
    try {
      await action(isCurrent);
    } catch (err) {
      if (isCurrent()) {
        setError(err instanceof BackupApiError && err.errorCode === 'invalid_snapshot_json'
          ? t('loopx.backup.invalidJson')
          : err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  return (
    <SettingsSection title={t('loopx.backup.title')} hint={t('loopx.backup.hint')} className="loopx-backup">
      {failed && <p className="personal-warning" role="alert">{t('loopx.backup.coreDown')}</p>}

      <div className="loopx-backup-tabs" role="tablist" aria-label={t('loopx.backup.modeLabel')}>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'configuration'}
          className={`loopx-backup-tab${mode === 'configuration' ? ' is-active' : ''}`}
          disabled={busy}
          onClick={() => setMode('configuration')}
        >
          {t('loopx.backup.mode.configuration')}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'state'}
          className={`loopx-backup-tab${mode === 'state' ? ' is-active' : ''}`}
          disabled={busy}
          onClick={() => setMode('state')}
        >
          {t('loopx.backup.mode.state')}
        </button>
      </div>

      {mode === 'configuration' ? (
        <div className="loopx-backup-panel" role="tabpanel" aria-label={t('loopx.backup.mode.configuration')}>
          <p className="loopx-notify-note">{t('loopx.backup.privacyNote')}</p>

          <div className="loopx-backup-export-bar">
            <label className="loopx-backup-scope">
              <span>{t('loopx.backup.scope')}</span>
              <select
                aria-label={t('loopx.backup.scope')}
                disabled={busy || failed}
                value={scopeGoalId}
                onChange={event => setScopeGoalId(event.target.value)}
              >
                <option value="">{t('loopx.backup.scopeAll')}</option>
                {activeGoals.map(goal => (
                  <option key={goal.goalId} value={goal.goalId}>{goal.title}</option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="primary"
              disabled={busy || failed}
              onClick={() => void runConfigOp(async isCurrent => {
                const exported = await exportConfigurationBackup(token, scopeGoalId ? [scopeGoalId] : undefined);
                if (!isCurrent()) return;
                const filename = scopeGoalId
                  ? `loopx-configuration-backup-${scopeGoalId}.json`
                  : 'loopx-configuration-backup.json';
                triggerJsonDownload(filename, exported.backup);
                setBackup(null);
                setResult(exported);
              })}
            >
              {busy ? t('loopx.backup.downloading') : t('loopx.backup.download')}
            </button>
          </div>

          <div className="loopx-backup-section">
            <h3 className="settings-subtitle">{t('loopx.backup.restoreHeading')}</h3>
            <label className="loopx-backup-file-field">
              <span>{t('loopx.backup.restoreChoose')}</span>
              <input
                type="file"
                accept=".json,application/json"
                aria-label={t('loopx.backup.restoreChoose')}
                disabled={busy || failed}
                onChange={event => {
                  const file = event.currentTarget.files?.[0];
                  event.currentTarget.value = '';
                  setBackup(null);
                  setResult(null);
                  if (!file) return;
                  void runConfigOp(async isCurrent => {
                    const candidate = parseConfigurationSnapshotText(await file.text());
                    const preview = await restoreConfigurationCheckpoint(token, candidate, false);
                    if (isCurrent()) {
                      setBackup(candidate);
                      setResult(preview);
                    }
                  });
                }}
              />
            </label>

            {backup && result?.status === 'preview' && (
              <div className="loopx-bridge-actions">
                <button
                  type="button"
                  className="primary"
                  disabled={busy || failed}
                  onClick={() => void runConfigOp(async isCurrent => {
                    const restored = await restoreConfigurationCheckpoint(token, backup, true);
                    if (isCurrent()) setResult(restored);
                  })}
                >
                  {busy ? t('loopx.backup.restoring') : t('loopx.backup.restoreConfirm')}
                </button>
              </div>
            )}

            {result && (
              <div className="loopx-backup-result">
                <p className="loopx-backup-status-line" role="status">
                  {result.status === 'restored'
                    ? t('loopx.backup.statusRestored')
                    : t('loopx.backup.statusVerified')}
                  {' · '}
                  {t('loopx.backup.summaryCounts', result.goal_count, result.machine_configuration_present)}
                </p>
                {(result.sha256 || result.checkpoint_ref) && (
                  <details className="loopx-bridge-diagnostics">
                    <summary>{t('loopx.backup.checkpointDetails')}</summary>
                    <dl className="loopx-bridge-diag-grid">
                      {result.sha256 && (
                        <>
                          <dt>SHA-256</dt>
                          <dd><code>{result.sha256}</code></dd>
                        </>
                      )}
                      {result.checkpoint_ref && (
                        <>
                          <dt>checkpoint_ref</dt>
                          <dd><code>{result.checkpoint_ref}</code></dd>
                        </>
                      )}
                    </dl>
                  </details>
                )}
              </div>
            )}

            {error && <p className="personal-warning" role="alert">{error}</p>}
          </div>

          <ConfigurationComparisonSection
            token={token}
            disabled={busy || failed}
            onBusyChange={setBusy}
            onResetParent={() => {
              setBackup(null);
              setResult(null);
              setError('');
            }}
            onReview={candidate => {
              setBackup(null);
              setResult(null);
              void runConfigOp(async isCurrent => {
                const preview = await restoreConfigurationCheckpoint(token, candidate, false);
                if (isCurrent()) {
                  setBackup(candidate);
                  setResult(preview);
                }
              });
            }}
          />
        </div>
      ) : (
        <StateRecoveryPanel token={token} failed={failed} />
      )}
    </SettingsSection>
  );
}
