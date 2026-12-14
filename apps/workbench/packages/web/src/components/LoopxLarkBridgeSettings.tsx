import { useCallback, useEffect, useRef, useState } from 'react';
import { ExecutorModelEditor } from './ExecutorModelEditor';
import { StewardPreparation } from './StewardPreparation';
import { getLoopxHostId } from '../loopx/host-url';
import { formatDateTime, t } from '../i18n';
import {
  connectLarkBridge,
  disconnectLarkBridge,
  fetchLarkBridgeOptions,
  fetchLarkBridgeSnapshot,
  readBridgeSettings,
  readBridgeDiagnostics,
  isBridgeListenerLive,
  selectAppSteward,
  summarizeStewardMonitorSchedule,
  type GoalTopicConnection,
  type LarkBridgeConnection,
  type LarkBridgeOptions,
  type LarkBridgeSnapshot,
  type LarkListenerStatus,
} from '../loopx/lark-bridge';
import {
  stewardMonitorStatusText,
  stewardOwnerNotifySummary,
  stewardReportStatusText,
  stewardScheduleStateText,
} from './StewardLarkNotifyControls';

function listenerTone(status: LarkListenerStatus): 'live' | 'warn' | 'muted' {
  if (status === 'listening') return 'live';
  if (status === 'starting' || status === 'retrying') return 'warn';
  return 'muted';
}

function ListenerStatusGlyph({ status }: { status: LarkListenerStatus }) {
  const tone = listenerTone(status);
  return (
    <span className={`loopx-bridge-status is-${tone}`} data-listener-status={status}>
      <span className={`loopx-bridge-dot is-${tone}`} aria-hidden="true" />
      <span>{t(`loopx.bridge.listener.${status}` as const)}</span>
    </span>
  );
}

function PrivateConnectionRow({
  conn,
  hostId,
  revision,
  isPrimarySteward,
  checking,
  onModelSaved,
  onRefresh,
  token,
  busy,
  onBusy,
  onSnapshot,
  onConnection,
  onError,
  onManageNotify,
}: {
  conn: LarkBridgeConnection;
  hostId: string | null;
  revision: number;
  isPrimarySteward: boolean;
  checking: boolean;
  onModelSaved: (label: string, next: LarkBridgeSnapshot) => void;
  onRefresh: () => void;
  token: string | undefined;
  busy: boolean;
  onBusy: (v: boolean) => void;
  onSnapshot: (snap: LarkBridgeSnapshot) => void;
  onConnection: (connection: LarkBridgeConnection) => void;
  onError: (msg: string | null) => void;
  onManageNotify: () => void;
}) {
  const [editModel, setEditModel] = useState(false);
  const [prepareOpen, setPrepareOpen] = useState(false);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const steward = conn.managedSteward;
  const report = steward?.report ?? null;
  const attn = conn.ownerAttention;
  const isOwnerSteward = conn.contextKind === 'steward' && conn.audience === 'owner';

  const runDisconnect = async () => {
    if (busy) return;
    onBusy(true);
    onError(null);
    try {
      const next = await disconnectLarkBridge(token, conn.bindingId, revision);
      setConfirmDisconnect(false);
      onSnapshot(next);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      onBusy(false);
    }
  };

  const runSetSteward = async () => {
    if (busy) return;
    onBusy(true);
    onError(null);
    try {
      await selectAppSteward(token, conn.bindingId, revision);
      const next = await fetchLarkBridgeSnapshot(token);
      onSnapshot(next);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      onBusy(false);
    }
  };

  const grantLabel = conn.grant === 'workspace_write' ? t('loopx.bridge.grant.write') : t('loopx.bridge.grant.read');
  const kindLabel = conn.contextKind === 'steward' ? t('loopx.bridge.kind.steward') : t('loopx.bridge.kind.project');
  const ownerNotify = stewardOwnerNotifySummary(attn);
  // A prepared steward has monitor and report settings worth a line; any other state says why it has none.
  const scheduledSteward = steward?.available && steward.prepared ? steward : null;
  const legacyWakeup = scheduledSteward?.presets === null
    ? summarizeStewardMonitorSchedule(scheduledSteward).nextDueAt
    : null;

  return (
    <li className="loopx-bridge-row" data-bridge-binding={conn.bindingId}>
      <div className="loopx-bridge-row-head">
        <div className="loopx-bridge-row-title">
          <strong>{conn.projectTitle}</strong>
          <span className="loopx-bridge-tag">{kindLabel}</span>
          {isPrimarySteward && <span className="loopx-bridge-tag is-accent">{t('loopx.bridge.appStewardActive')}</span>}
        </div>
        {checking ? <span className="loopx-bridge-status">{t('loopx.bridge.checking')}</span>
          : <ListenerStatusGlyph status={conn.listenerStatus} />}
      </div>

      <p className="loopx-bridge-meta">
        <span>{conn.appRef}</span>
        <span>{[conn.executorEndpointId, conn.executorModel, conn.executorEffort].filter(Boolean).join(' · ')}</span>
        <span>{grantLabel}</span>
        {conn.pendingCount > 0 && <span>{t('loopx.bridge.pendingDeliveries', conn.pendingCount)}</span>}
        {conn.recoveryCount > 0 && <span className="personal-warning">{t('loopx.bridge.recoveryHold', conn.recoveryCount)}</span>}
      </p>

      {/* Status only: the switches and schedule editors live on the Notifications page. */}
      {isOwnerSteward && !checking && (
        <p className="loopx-bridge-meta" data-testid={`steward-notify-summary-${conn.bindingId}`}>
          <span className={ownerNotify.warn ? 'personal-warning' : ''}>{ownerNotify.text}</span>
          {!scheduledSteward ? (
            <span>{stewardScheduleStateText(steward)}</span>
          ) : (
            <>
              <span>{stewardMonitorStatusText(scheduledSteward)}</span>
              {legacyWakeup !== null && (
                <span>{t('loopx.bridge.nextWakeup', formatDateTime(legacyWakeup))}</span>
              )}
              {report && <span>{stewardReportStatusText(report)}</span>}
            </>
          )}
        </p>
      )}

      {prepareOpen && <StewardPreparation key={`${revision}:${token}`} token={token} hostId={hostId} connection={conn}
        onClose={(updated) => { setPrepareOpen(false); if (updated) onConnection(updated); }} />}
      {editModel ? <ExecutorModelEditor key={revision} project={conn} blocked={busy || !!conn.pendingCount || !!conn.recoveryCount} revision={revision} token={token} hostId={hostId}
        onBusy={onBusy} onRefresh={onRefresh} onClose={() => setEditModel(false)} onSaved={onModelSaved} /> : confirmDisconnect ? (
        <div className="loopx-notify-confirm" role="region" aria-label={t('loopx.bridge.disconnect')}>
          <p>{t('loopx.bridge.disconnectConfirm', conn.appRef, conn.projectTitle)}</p>
          <div className="settings-actions-inline">
            <button type="button" className="primary" disabled={busy} onClick={() => void runDisconnect()}>
              {t('loopx.bridge.disconnectConfirmBtn')}
            </button>
            <button type="button" className="ghost" disabled={busy} onClick={() => setConfirmDisconnect(false)}>
              {t('common.cancel')}
            </button>
          </div>
        </div>
      ) : (
        <div className="loopx-bridge-actions">
          {conn.editableProject && (
            <button type="button" className="ghost" disabled={busy || !!conn.pendingCount || !!conn.recoveryCount}
              aria-label={t('pickers.modelAndEffortFor', conn.projectTitle)} onClick={() => setEditModel(true)}>
              {t('pickers.modelAndEffort')}
            </button>
          )}
          {isOwnerSteward && conn.grant === 'portfolio_read' && (
            <button type="button" className="ghost" disabled={busy || checking}
              data-testid={`steward-prepare-${conn.bindingId}`} onClick={() => setPrepareOpen(true)}>
              {checking || steward?.prepared ? t('loopx.prepare.inspect') : t('loopx.prepare.title')}
            </button>
          )}
          {isOwnerSteward && (
            <button type="button" className="ghost" data-testid={`steward-manage-notify-${conn.bindingId}`} onClick={onManageNotify}>
              {t('loopx.bridge.manageNotify')}
            </button>
          )}
          {conn.contextKind === 'steward' && !isPrimarySteward && (
            <button type="button" className="ghost" disabled={busy} onClick={() => void runSetSteward()}>
              {t('loopx.bridge.setAppSteward')}
            </button>
          )}
          <button type="button" className="ghost" disabled={busy} onClick={() => setConfirmDisconnect(true)}>
            {t('loopx.bridge.disconnect')}
          </button>
        </div>
      )}

      <details className="loopx-bridge-diagnostics">
        <summary>{t('loopx.bridge.diagnostics')}</summary>
        <dl className="loopx-bridge-diag-grid">
          <dt>Binding</dt><dd><code>{conn.bindingId}</code></dd>
          <dt>Workspace ref</dt><dd><code>{conn.projectRef}</code></dd>
          <dt>Audience</dt><dd><code>{conn.audience}</code></dd>
          {steward?.goalId && <><dt>Goal</dt><dd><code>{steward.goalId}</code></dd></>}
          {steward?.errorCode && <><dt>Error</dt><dd><code>{steward.errorCode}</code></dd></>}
        </dl>
      </details>
    </li>
  );
}

function GoalConnectionRow({ conn }: { conn: GoalTopicConnection }) {
  const kindLabel = conn.conversationKind === 'manager' ? t('loopx.bridge.kind.manager') : t('loopx.bridge.kind.goal');
  return (
    <li className="loopx-bridge-row" data-goal-connection={conn.connectionId}>
      <div className="loopx-bridge-row-head">
        <div className="loopx-bridge-row-title">
          <strong>{conn.chatName}</strong>
          <span className="loopx-bridge-tag">{kindLabel}</span>
          <span className="loopx-bridge-tag">{conn.goalTitle}</span>
        </div>
        <ListenerStatusGlyph status={conn.listenerStatus} />
      </div>

      <p className="loopx-bridge-meta">
        <span>{conn.appLabel}</span>
        {conn.agentId && <span>{conn.agentId}</span>}
        <span className={conn.replyReady ? '' : 'personal-warning'}>
          {conn.replyReady ? t('loopx.bridge.replyReady') : t('loopx.bridge.replyBlocked')}
        </span>
        {conn.topicSetupRequired && <span className="personal-warning">{t('loopx.bridge.topicSetupNeeded')}</span>}
      </p>

      <details className="loopx-bridge-diagnostics">
        <summary>{t('loopx.bridge.diagnostics')}</summary>
        <dl className="loopx-bridge-diag-grid">
          <dt>Goal</dt><dd><code>{conn.goalId}</code></dd>
          <dt>Connection</dt><dd><code>{conn.connectionId}</code></dd>
          <dt>Mode</dt><dd><code>{conn.ingressMode} / {conn.replyMode}</code></dd>
          {conn.healthErrorCode && <><dt>Health</dt><dd><code>{conn.healthErrorCode}</code></dd></>}
        </dl>
      </details>
    </li>
  );
}

/**
 * The Feishu Integrations page's bridge group: readback and lifecycle controls over Core's native
 * bridge APIs. Notification switches for a steward binding are on the Notifications page; `onManageNotify` opens it.
 */
export function LoopxLarkBridgeSettings({
  token,
  hostId = getLoopxHostId(),
  failed,
  onManageNotify,
}: {
  token: string | undefined;
  hostId?: string | null;
  failed: boolean;
  onManageNotify: () => void;
}) {
  const [saved, setSaved] = useState('');
  const [checking, setChecking] = useState(false);
  const request = useRef(0);
  const publishSnapshot = (next: LarkBridgeSnapshot) => {
    request.current++;
    setSaved('');
    setChecking(false);
    setLoading(false);
    setSnapshot(next);
  };
  const [snapshot, setSnapshot] = useState<LarkBridgeSnapshot | null>(null);
  const [options, setOptions] = useState<LarkBridgeOptions | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [connectOpen, setConnectOpen] = useState(false);
  const [appRef, setAppRef] = useState('');
  const [projectRef, setProjectRef] = useState('');
  const [executorId, setExecutorId] = useState('codex');
  const [projectGrant, setProjectGrant] = useState<'workspace_read' | 'workspace_write'>('workspace_read');

  const load = useCallback(async (signal?: AbortSignal, previous?: LarkBridgeSnapshot | null) => {
    const id = ++request.current;
    setLoading(true);
    setLoadError(null);
    try {
      // Bindings are cheap. Diagnostic scans can take much longer on busy machines.
      const settingsRead = readBridgeSettings(token, signal, hostId).then(settings => {
        if (signal?.aborted || id !== request.current) return;
        setSnapshot(prev => prev && prev.revision >= settings.revision ? prev
          : { ...settings, goalConnections: prev?.goalConnections ?? [], goalConnectionsError: null });
        setChecking(true);
        return settings;
      }).catch(() => undefined); // Older Core versions only serve a combined snapshot.
      const [settings, snap] = await Promise.all([settingsRead, fetchLarkBridgeSnapshot(token, signal, hostId)]);
      if (signal?.aborted || id !== request.current) return;
      const current = previous && (!settings || previous.revision > settings.revision) ? previous : settings;
      if (current && current.revision > snap.revision) {
        const groups = { goalConnections: snap.goalConnections, goalConnectionsError: snap.goalConnectionsError };
        setSnapshot({ ...current, ...groups });
        setChecking(true);
        const checked = await readBridgeDiagnostics(token, current, signal, hostId);
        if (signal?.aborted || id !== request.current) return;
        setSnapshot({ ...checked, ...groups });
      } else {
        setSnapshot(snap);
      }
      setChecking(false);
    } catch (err) {
      if (signal?.aborted || id !== request.current) return;
      setLoadError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!signal?.aborted && id === request.current) {
        request.current++;
        setLoading(false);
      }
    }
  }, [token, hostId]);

  useEffect(() => {
    setSnapshot(null);
    setChecking(false);
    setSaved('');
    setOptions(null);
    if (failed) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    void load(controller.signal);
    return () => { controller.abort(); request.current++; };
  }, [failed, load]);

  useEffect(() => {
    if (snapshot?.connections.length === 0) setConnectOpen(true);
  }, [snapshot]);

  useEffect(() => {
    if (!connectOpen || failed || options) return;
    const controller = new AbortController();
    void fetchLarkBridgeOptions(token, controller.signal)
      .then((opts) => {
        if (controller.signal.aborted) return;
        setOptions(opts);
        if (!appRef && opts.apps[0]) setAppRef(opts.apps[0].appRef);
        if (!projectRef && opts.projects[0]) setProjectRef(opts.projects[0].projectRef);
        const preferred = opts.executors.find((e) => e.available && e.agentId === 'codex') ?? opts.executors.find((e) => e.available);
        if (preferred) setExecutorId(preferred.agentId);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setActionError(err instanceof Error ? err.message : String(err));
      });
    return () => controller.abort();
  }, [connectOpen, failed, options, token, appRef, projectRef]);

  const submitConnect = async () => {
    if (!appRef || !projectRef || !executorId || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      const next = await connectLarkBridge(token, {
        appRef,
        projectRef,
        executorEndpointId: executorId,
        projectGrant,
      });
      publishSnapshot(next);
      setConnectOpen(false);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const modelSaved = (label: string, next: LarkBridgeSnapshot) => {
    setSaved(label);
    setChecking(true);
    setSnapshot(prev => ({ ...next, goalConnections: prev?.goalConnections ?? [], goalConnectionsError: prev?.goalConnectionsError ?? null }));
    void load(undefined, next);
  };
  const liveCount = snapshot?.connections.filter((c) => isBridgeListenerLive(c.listenerStatus)).length ?? 0;
  const refresh = () => {
    setOptions(null);
    setSaved('');
    void load(undefined, snapshot);
  };
  const refreshButton = !failed ? (
    <button
      type="button"
      className="ghost"
      disabled={loading || busy}
      onClick={refresh}
    >
      {t('loopx.bridge.refresh')}
    </button>
  ) : null;

  const content = (
    <>
      {failed && <p className="personal-warning" role="alert">{t('loopx.bridge.coreDown')}</p>}
      {!failed && loadError && (
        <p className="personal-warning" role="alert">
          {loadError}{' '}
          <button type="button" className="ghost" onClick={() => void load(undefined, snapshot)}>{t('common.retry')}</button>
        </p>
      )}
      {actionError && <p className="personal-warning" role="alert">{actionError}</p>}

      {!failed && loading && !snapshot && <p role="status">{t('common.loading')}</p>}

      {!failed && snapshot && (
        <>
          <div className="loopx-bridge-section-head">
            <h3 className="settings-subtitle">
              {t('loopx.bridge.connections')}
              {!checking && snapshot.connections.length > 0 && (
                <span className="loopx-bridge-count"> · {liveCount}/{snapshot.connections.length}</span>
              )}
            </h3>
            <div className="settings-actions-inline">
              {!connectOpen && (
                <button type="button" className="ghost" onClick={() => setConnectOpen(true)}>
                  {t('loopx.bridge.connectOpen')}
                </button>
              )}
              {refreshButton}
            </div>
          </div>

          {saved && <p className="bridge-model-saved" role="status">{t('loopx.bridge.modelSaved', saved)}</p>}
          {snapshot.stopRecoveries.length > 0 && (
            <p className="personal-warning" role="status">
              {t('loopx.bridge.stopRecoveries', snapshot.stopRecoveries.length)}
            </p>
          )}

          {snapshot.connections.length > 0 ? (
            <ul className="loopx-bridge-list">
              {snapshot.connections.map((conn) => (
                <PrivateConnectionRow
                  key={`${hostId}:${conn.bindingId}`}
                  hostId={hostId}
                  conn={conn}
                  checking={checking}
                  onRefresh={refresh}
                  onModelSaved={(label, next) => modelSaved(conn.projectTitle + ' · ' + label, next)}
                  revision={snapshot.revision}
                  isPrimarySteward={snapshot.appStewardBindingId === conn.bindingId}
                  token={token}
                  busy={busy}
                  onBusy={active => { if (active) setSaved(''); setBusy(active); }}
                  onSnapshot={publishSnapshot}
                  onConnection={(updated) => setSnapshot(prev => prev ? {
                    ...prev, connections: prev.connections.map(item => item.bindingId === updated.bindingId ? updated : item),
                  } : prev)}
                  onError={setActionError}
                  onManageNotify={onManageNotify}
                />
              ))}
            </ul>
          ) : (
            <p className="loopx-notify-note">{t('loopx.bridge.empty')}</p>
          )}

          {connectOpen && (
            <div className="loopx-bridge-connect" data-testid="lark-bridge-connect-form">
              {!options ? (
                <p role="status">{t('common.loading')}</p>
              ) : (
                <>
                  {!options.larkCliAvailable && (
                    <p className="personal-warning" role="status">{t('loopx.bridge.cliUnavailable')}</p>
                  )}
                  {options.appsError && (
                    <p className="personal-warning" role="alert">{options.appsError.message}</p>
                  )}
                  {options.apps.length === 0 && !options.appsError && (
                    <p className="loopx-notify-note">{t('loopx.bridge.noApps')}</p>
                  )}
                  {options.projects.length === 0 && (
                    <p className="loopx-notify-note">{t('loopx.bridge.noProjects')}</p>
                  )}
                  {options.apps.length > 0 && options.projects.length > 0 && (
                    <div className="loopx-bridge-form-grid">
                      <label className="goal-task-field">
                        <span>{t('loopx.bridge.app')}</span>
                        <select value={appRef} onChange={(e) => setAppRef(e.target.value)}>
                          {options.apps.map((app) => (
                            <option key={app.appRef} value={app.appRef}>
                              {app.label} ({app.appRef})
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="goal-task-field">
                        <span>{t('loopx.bridge.workspace')}</span>
                        <select value={projectRef} onChange={(e) => setProjectRef(e.target.value)}>
                          {options.projects.map((proj) => (
                            <option key={proj.projectRef} value={proj.projectRef}>
                              {proj.title}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="goal-task-field">
                        <span>{t('loopx.bridge.executor')}</span>
                        <select value={executorId} onChange={(e) => setExecutorId(e.target.value)}>
                          {options.executors.filter((ex) => ex.available).map((ex) => (
                            <option key={ex.agentId} value={ex.agentId}>
                              {ex.displayName}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="goal-task-field">
                        <span>{t('loopx.bridge.grant')}</span>
                        <select
                          value={projectGrant}
                          onChange={(e) => setProjectGrant(e.target.value === 'workspace_write' ? 'workspace_write' : 'workspace_read')}
                        >
                          <option value="workspace_read">{t('loopx.bridge.grant.read')}</option>
                          <option value="workspace_write">{t('loopx.bridge.grant.write')}</option>
                        </select>
                      </label>
                    </div>
                  )}
                  <div className="settings-actions-inline">
                    {options.apps.length > 0 && options.projects.length > 0 && (
                      <button
                        type="button"
                        className="primary"
                        disabled={busy || !appRef || !projectRef || !executorId}
                        onClick={() => void submitConnect()}
                      >
                        {busy ? t('loopx.bridge.connecting') : t('loopx.bridge.connectSubmit')}
                      </button>
                    )}
                    {snapshot.connections.length > 0 && (
                      <button type="button" className="ghost" disabled={busy} onClick={() => setConnectOpen(false)}>
                        {t('common.cancel')}
                      </button>
                    )}
                  </div>
                </>
              )}
            </div>
          )}

          <h3 className="settings-subtitle">{t('loopx.bridge.goalChannels')}</h3>
          {checking && !snapshot.goalConnections.length ? <p role="status">{loadError || t('common.loading')}</p> : snapshot.goalConnectionsError ? (
            <p className="loopx-notify-note" role="status">
              {snapshot.goalConnectionsError.code === 'lark_cli_not_installed' || snapshot.goalConnectionsError.code === 'lark_cli_unavailable'
                ? t('loopx.bridge.cliUnavailable')
                : snapshot.goalConnectionsError.message}
            </p>
          ) : snapshot.goalConnections.length > 0 ? (
            <ul className="loopx-bridge-list">
              {snapshot.goalConnections.map((conn) => (
                <GoalConnectionRow key={conn.connectionId} conn={conn} />
              ))}
            </ul>
          ) : (
            <p className="loopx-notify-note">{t('loopx.bridge.noGoalChannels')}</p>
          )}
        </>
      )}
    </>
  );

  return <div className="loopx-bridge-settings is-embedded">{content}</div>;
}
