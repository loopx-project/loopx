import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import {
  bridgeExecutorOptions, bridgeModels, parseManagerRuntimeProfile, parseStewardModel,
  readMachineConfiguration, readManagerRuntimeProfile, readStewardExecutorCatalog, readStewardModel,
  saveManagerRuntimeProfile, saveStewardModel, stewardPolicyEditable, validateStewardPool,
  type ExecutorOption, type MachineConfigurationPayload, type ManagerCapabilitiesFallback,
  type ManagerRuntimeConfigSnapshot, type ManagerRuntimeProfile, type StewardExecutorCatalog,
  type StewardModelSource,
} from '../loopx/executor-model';
import { TRUSTED_OWNER_ENDPOINTS } from '../loopx/manager';
import { callBridge, connectLarkBridge, type LarkBridgeConnection, type LarkBridgeSnapshot } from '../loopx/lark-bridge';
import { getLoopxHostId } from '../loopx/host-url';
import { IconCheck, IconChevron } from './icons';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { Popover } from './Popover';

type Option = { value: string; label: string; hint?: string; disabled?: boolean };
function Field({ label, options, value, select, disabled, note }: {
  label: string; options: Option[]; value: string; select: (next: string) => void; disabled?: boolean; note?: string;
}) {
  const display = options.find(item => item.value === value)?.label ?? value;
  return <div className="bridge-model-field">
    <span>{label}</span>
    <Popover label={label} triggerLabel={label + ' · ' + display} triggerClassName="bridge-model-choice"
      disabled={!options.length || disabled} trigger={<><span>{display || '—'}</span><IconChevron size={14} /></>}>
      {close => options.map(item => <button type="button" className="pop-item compact" key={item.value}
        role="menuitemradio" aria-checked={value === item.value} disabled={item.disabled}
        onClick={() => { select(item.value); close(); }}>
        <span className="pop-item-text">
          <span className="pop-item-label">{item.label}</span>
          {item.hint && <span className="pop-item-hint">{item.hint}</span>}
        </span>
        {value === item.value && <span className="pop-item-check"><IconCheck size={16} /></span>}
      </button>)}
    </Popover>
    {note && <span className="bridge-model-field-note">{note}</span>}
  </div>;
}

function executorHint(row: ExecutorOption): string {
  if (row.status === 'uninstalled' && row.executable) return t('loopx.bridge.executorNotInstalled', row.executable);
  if (row.status === 'unconfigured' && row.environmentVariable) return t('loopx.bridge.executorUnconfigured', row.environmentVariable);
  if (row.status === 'restricted') return t('loopx.bridge.executorManagedGoalOnly');
  return t('loopx.bridge.executorUnavailable');
}

function policyLabel(value: string): string {
  return value === 'preferred' ? t('loopx.bridge.policyPreferred')
    : value === 'pinned' ? t('loopx.bridge.policyPinned')
    : value === 'flexible' ? t('loopx.bridge.policyFlexible') : value;
}

type HostProps = { token?: string; hostId: string | null };

type SharedMachineConfig =
  | { status: 'loading'; hostId: string | null }
  | { status: 'ready'; data: MachineConfigurationPayload; hostId: string | null; version: number; isRefresh: boolean }
  | { status: 'error'; error: string; hostId: string | null; version: number; isRefresh: boolean };

export function StewardSettings({ token, hostId, onNavigate, onRuntimeSaved }: HostProps & {
  onNavigate: (path: string) => void;
  onRuntimeSaved?: (profile: ManagerRuntimeProfile, configuredEndpoint?: string | null) => void;
}) {
  const [sharedConfig, setSharedConfig] = useState<SharedMachineConfig>({ status: 'loading', hostId });
  const [refreshReq, setRefreshReq] = useState({ nonce: 0, isRefresh: false });
  const refreshShared = () => setRefreshReq(prev => ({ nonce: prev.nonce + 1, isRefresh: true }));

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    if (refreshReq.isRefresh && getLoopxHostId() !== hostId) return () => controller.abort();
    if (!refreshReq.isRefresh) {
      setSharedConfig({ status: 'loading', hostId });
    }
    readMachineConfiguration(token, hostId, signal).then(data => {
      if (signal.aborted || (refreshReq.isRefresh && getLoopxHostId() !== hostId)) return;
      setSharedConfig({ status: 'ready', data, hostId, version: refreshReq.nonce, isRefresh: refreshReq.isRefresh });
    }).catch(err => {
      if (signal.aborted || (refreshReq.isRefresh && getLoopxHostId() !== hostId)) return;
      setSharedConfig({
        status: 'error',
        error: err instanceof Error ? err.message : String(err),
        hostId,
        version: refreshReq.nonce,
        isRefresh: refreshReq.isRefresh,
      });
    });
    return () => controller.abort();
  }, [token, hostId, refreshReq]);

  return <SettingsSection title={t('loopx.steward')}>
    <h3 className="settings-subtitle">{t('loopx.bridge.stewardModel')}</h3>
    <ExecutorModelEditor
      hostId={hostId}
      token={token}
      sharedConfig={sharedConfig}
      onRefreshShared={refreshShared}
      onConfigSaved={refreshShared}
    />
    <h3 className="settings-subtitle">{t('loopx.stewardRuntime.title')}</h3>
    <ManagerRuntimeEditor
      hostId={hostId}
      token={token}
      sharedConfig={sharedConfig}
      onRefreshShared={refreshShared}
      onSaved={(profile, configuredEndpoint) => {
        refreshShared();
        onRuntimeSaved?.(profile, configuredEndpoint);
      }}
    />
    <button type="button" className="settings-link-row" onClick={() => onNavigate('notifications/steward')}>
      <span>{t('notifications.group.steward')}</span><IconChevron size={16} />
    </button>
  </SettingsSection>;
}

export function ManagerRuntimeEditor({ token, hostId, externalRefreshKey, sharedConfig, onRefreshShared, onSaved }: HostProps & {
  externalRefreshKey?: number;
  sharedConfig?: SharedMachineConfig;
  onRefreshShared?: () => void;
  onSaved?: (profile: ManagerRuntimeProfile, configuredEndpoint?: string | null) => void;
}) {
  const [source, setSource] = useState<ManagerRuntimeConfigSnapshot | null>(null);
  const [profile, setProfile] = useState<ManagerRuntimeProfile | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState('');
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  const original = source?.profile ?? null;
  const configuredEndpoint = source?.configuredEndpoint ?? '';
  const changed = Boolean(source && profile && (profile !== original || source.invalid));
  const changedRef = useRef(changed);
  changedRef.current = changed;
  usePageDraft(changed, saving);

  useEffect(() => {
    if (sharedConfig !== undefined) return;
    const controller = new AbortController();
    const { signal } = controller;
    setError('');
    readManagerRuntimeProfile(token, hostId, signal).then(runtime => {
      if (signal.aborted) return;
      setSource(runtime);
      setProfile(runtime.profile);
    }).catch(err => {
      if (!signal.aborted) setError(err instanceof Error ? err.message : String(err));
    });
    return () => controller.abort();
  }, [token, hostId, attempt, sharedConfig === undefined]);

  useEffect(() => {
    if (sharedConfig === undefined || sharedConfig.hostId !== hostId || sharedConfig.status === 'loading') return;
    if (sharedConfig.status === 'error') {
      setError(sharedConfig.error);
      return;
    }
    let parsed: ReturnType<typeof parseManagerRuntimeProfile>;
    try {
      parsed = parseManagerRuntimeProfile(sharedConfig.data, hostId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      return;
    }
    if (!parsed.needsCapsFallback) {
      setSource(parsed.snapshot);
      if (!sharedConfig.isRefresh || !changedRef.current) setProfile(parsed.snapshot.profile);
      return;
    }
    const controller = new AbortController();
    const { signal } = controller;
    callBridge<ManagerCapabilitiesFallback>(token, '/api/chat/capabilities', { signal }, hostId)
      .then(caps => {
        if (signal.aborted || (sharedConfig.isRefresh && getLoopxHostId() !== hostId)) return;
        const resolved = parseManagerRuntimeProfile(sharedConfig.data, hostId, caps).snapshot;
        setSource(resolved);
        if (!sharedConfig.isRefresh || !changedRef.current) setProfile(resolved.profile);
      })
      .catch(() => {
        if (signal.aborted || (sharedConfig.isRefresh && getLoopxHostId() !== hostId)) return;
        setSource(parsed.snapshot);
        if (!sharedConfig.isRefresh || !changedRef.current) setProfile(parsed.snapshot.profile);
      });
    return () => controller.abort();
  }, [sharedConfig, token, hostId]);

  useEffect(() => {
    if (sharedConfig !== undefined || !externalRefreshKey) return;
    const controller = new AbortController();
    const { signal } = controller;
    readManagerRuntimeProfile(token, hostId, signal).then(runtime => {
      if (signal.aborted || getLoopxHostId() !== hostId) return;
      setSource(runtime);
      if (!changedRef.current) setProfile(runtime.profile);
    }).catch(err => {
      if (!signal.aborted) setError(err instanceof Error ? err.message : String(err));
    });
    return () => controller.abort();
  }, [externalRefreshKey, sharedConfig === undefined, token, hostId]);

  const modeLabel = (value: ManagerRuntimeProfile) =>
    t(value === 'trusted_owner' ? 'loopx.stewardRuntime.trustedOwner' : 'loopx.stewardRuntime.restricted');

  const unsupportedTrusted = Boolean(
    profile === 'trusted_owner' && configuredEndpoint && !TRUSTED_OWNER_ENDPOINTS.has(configuredEndpoint),
  );

  const save = async () => {
    if (!source || !profile || saving || getLoopxHostId() !== hostId) return;
    setSaving(true);
    setError('');
    setSaved('');
    try {
      const next = await saveManagerRuntimeProfile(token, source, profile);
      if (getLoopxHostId() === hostId) {
        setSource(next);
        setProfile(next.profile);
        setSaved(modeLabel(next.profile));
        onSaved?.(next.profile, next.configuredEndpoint);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return <div className="bridge-model-editor steward-runtime-editor" role="group" aria-label={t('loopx.stewardRuntime.title')}>
    <div className="steward-runtime-row">
      <span>{t('loopx.stewardRuntime.title')}</span>
      <div className="desk-segment" role="group" aria-label={t('loopx.stewardRuntime.title')}>
        {(['trusted_owner', 'restricted'] as const).map(value => (
          <button
            key={value}
            type="button"
            disabled={!profile || saving}
            aria-pressed={profile === value}
            onClick={() => { setError(''); setSaved(''); setProfile(value); }}
          >
            {modeLabel(value)}
          </button>
        ))}
      </div>
    </div>
    {source?.invalid && <p role="alert" className="personal-warning">{t('loopx.stewardRuntime.invalid')}</p>}
    {unsupportedTrusted && <p role="alert" className="personal-warning">{t('loopx.stewardRuntime.unsupportedEndpoint', configuredEndpoint)}</p>}
    {profile && !source?.invalid && !unsupportedTrusted && (
      <p className="loopx-notify-note">
        {t(profile === 'trusted_owner' ? 'loopx.stewardRuntime.trustedOwnerHint' : 'loopx.stewardRuntime.restrictedHint')}
      </p>
    )}
    {error && <p role="alert" className="personal-warning">{error}</p>}
    {saved && !changed && !error && <p className="bridge-model-saved" role="status">{t('loopx.stewardRuntime.saved', saved)}</p>}
    {(changed || error || saving) && <div className="settings-actions-inline">
      {changed && <button type="button" className="ghost" disabled={saving} onClick={() => {
        setProfile(original);
        setError('');
        setSaved('');
      }}>{t('common.cancel')}</button>}
      {error ? <button type="button" className="ghost" onClick={() => {
        setError(''); setSaved(''); setSource(null); setProfile(null);
        if (onRefreshShared) onRefreshShared();
        else setAttempt(n => n + 1);
      }}>{t('loopx.bridge.refresh')}</button> : (
        <button type="button" className="primary" disabled={!changed || unsupportedTrusted || saving} onClick={() => void save()}>
          {saving ? t('general.saving') : t('actions.save')}
        </button>
      )}
    </div>}
  </div>;
}

type EditorProps = HostProps & ({
  project: LarkBridgeConnection; blocked: boolean; revision: number; onRefresh: () => void;
  onBusy: (busy: boolean) => void; onSaved: (label: string, next: LarkBridgeSnapshot) => void; onClose: () => void;
} | {
  project?: undefined;
  externalRefreshKey?: number;
  sharedConfig?: SharedMachineConfig;
  onRefreshShared?: () => void;
  onConfigSaved?: () => void;
});

const EMPTY_CATALOG: StewardExecutorCatalog = { endpointOptions: [], policyOptions: [] };

export function ExecutorModelEditor(props: EditorProps) {
  const { project, token, hostId } = props;
  const sharedConfig = props.project ? undefined : props.sharedConfig;
  const [saved, setSaved] = useState('');
  const [source, setSource] = useState<StewardModelSource>();
  const [executors, setExecutors] = useState<ExecutorOption[]>([]);
  const [catalog, setCatalog] = useState<StewardExecutorCatalog>(EMPTY_CATALOG);
  const [policy, setPolicy] = useState('preferred');
  const [pool, setPool] = useState<string[]>([]);
  const [models, setModels] = useState<Awaited<ReturnType<typeof bridgeModels>>>();
  const [endpoint, setEndpoint] = useState('');
  const [model, setModel] = useState('');
  const [effort, setEffort] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const config = source?.config;
  const original = project?.executorModel ?? config?.executor_model;
  const originalEffort = project?.executorEffort ?? config?.executor_reasoning_effort;
  const originalEndpoint = project?.executorEndpointId ?? config?.executor_endpoint;
  const originalPolicy = config?.selection_policy ?? 'preferred';
  const originalPool = config?.eligible_endpoints ?? [];
  const levels = models?.find(m => m.value === model)?.efforts ?? [];
  // The vocabulary Core publishes for the machine default; without it the editor
  // degrades to the historical behavior and the save surfaces the core's verdict.
  const vocabulary = catalog.endpointOptions.length ? catalog.endpointOptions : executors.filter(row => row.available).map(row => row.value);
  // Same version gate as the writer: a stored v0 record cannot carry the policy
  // fields, so editing them here would only promise what the save drops.
  const policyEditable = !project && stewardPolicyEditable(config);
  const policyChanged = policyEditable && (policy !== originalPolicy || pool.join(',') !== originalPool.join(','));
  const changed = !!endpoint && (endpoint !== originalEndpoint || model !== (original ?? '') || effort !== (originalEffort ?? '') || policyChanged);
  const changedRef = useRef(changed);
  changedRef.current = changed;
  usePageDraft(changed, saving);
  const blocked = project && props.blocked;
  const poolError = project ? null : validateStewardPool(pool, endpoint, policy);
  const ready = !blocked && changed && levels.includes(effort) && !poolError
    && (project ? executors.some(item => item.value === endpoint && item.available) : vocabulary.includes(endpoint));

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    if (project) {
      Promise.all([
        bridgeExecutorOptions(token, hostId, signal),
        readStewardExecutorCatalog(token, hostId, signal),
      ]).then(([options, editorCatalog]) => {
        if (signal.aborted) return;
        if (!options.length) throw new Error(t('pickers.noModels'));
        setExecutors(options);
        setCatalog(editorCatalog);
        setEndpoint(project.executorEndpointId ?? '');
        setModel(project.executorModel ?? '');
        setEffort(project.executorEffort ?? '');
      }).catch(err => { if (!signal.aborted) setError(err.message); });
      return () => controller.abort();
    }
    if (sharedConfig !== undefined) {
      bridgeExecutorOptions(token, hostId, signal).then(options => {
        if (signal.aborted) return;
        if (!options.length) throw new Error(t('pickers.noModels'));
        setExecutors(options);
      }).catch(err => { if (!signal.aborted) setError(err.message); });
      return () => controller.abort();
    }
    Promise.all([
      bridgeExecutorOptions(token, hostId, signal),
      readStewardModel(token, hostId, signal),
    ]).then(([options, settings]) => {
      if (signal.aborted) return;
      if (!options.length) throw new Error(t('pickers.noModels'));
      const defaults = settings.config;
      setExecutors(options);
      setCatalog(settings.catalog);
      setSource(settings);
      setPolicy(defaults.selection_policy ?? 'preferred');
      setPool(defaults.eligible_endpoints ?? []);
      setEndpoint(defaults.executor_endpoint ?? '');
      setModel(defaults.executor_model ?? '');
      setEffort(defaults.executor_reasoning_effort ?? '');
    }).catch(err => { if (!signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [token, hostId, project?.bindingId, attempt, sharedConfig === undefined]);

  useEffect(() => {
    if (project || sharedConfig === undefined || sharedConfig.hostId !== hostId || sharedConfig.status === 'loading') return;
    if (sharedConfig.status === 'error') {
      setError(sharedConfig.error);
      return;
    }
    try {
      const settings = parseStewardModel(sharedConfig.data, hostId);
      setSource(settings);
      setCatalog(settings.catalog);
      if (!sharedConfig.isRefresh || !changedRef.current) {
        const defaults = settings.config;
        setPolicy(defaults.selection_policy ?? 'preferred');
        setPool(defaults.eligible_endpoints ?? []);
        setEndpoint(defaults.executor_endpoint ?? '');
        setModel(defaults.executor_model ?? '');
        setEffort(defaults.executor_reasoning_effort ?? '');
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [project, sharedConfig, hostId]);

  const externalRefreshKey = props.project ? undefined : props.externalRefreshKey;
  useEffect(() => {
    if (project || sharedConfig !== undefined || !externalRefreshKey) return;
    const controller = new AbortController();
    const { signal } = controller;
    readStewardModel(token, hostId, signal).then(settings => {
      if (signal.aborted || getLoopxHostId() !== hostId) return;
      setSource(settings);
      setCatalog(settings.catalog);
      if (!changedRef.current) {
        const defaults = settings.config;
        setPolicy(defaults.selection_policy ?? 'preferred');
        setPool(defaults.eligible_endpoints ?? []);
        setEndpoint(defaults.executor_endpoint ?? '');
        setModel(defaults.executor_model ?? '');
        setEffort(defaults.executor_reasoning_effort ?? '');
      }
    }).catch(err => {
      if (!signal.aborted) setError(err instanceof Error ? err.message : String(err));
    });
    return () => controller.abort();
  }, [externalRefreshKey, project, sharedConfig === undefined, token, hostId]);

  useEffect(() => {
    if (!endpoint) return;
    const controller = new AbortController();
    const { signal } = controller;
    bridgeModels(token, hostId, endpoint, project?.projectRef, signal).then(rows => {
      if (signal.aborted) return;
      setModels(rows);
      if (!rows.length) setError(t('pickers.noModels'));
    }).catch(err => { if (!signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [endpoint, project?.projectRef, hostId, token]);

  const save = async () => {
    if (!ready || saving || getLoopxHostId() !== hostId) return;
    setSaving(true);
    if (props.project) props.onBusy(true);
    try {
      const label = [model, effort].join(' · ');
      if (project && (project.grant === 'workspace_read' || project.grant === 'workspace_write')) {
        const next = await connectLarkBridge(token, {
          appRef: project.appRef, projectRef: project.projectRef, projectGrant: project.grant, executorEndpointId: endpoint,
          change: { bindingId: project.bindingId, revision: props.revision, model, effort, hostId },
        });
        if (getLoopxHostId() === hostId) props.onSaved(label, next);
      } else if (source) {
        const next = await saveStewardModel(token, source, { endpoint, model, effort }, policyEditable
          ? { selection_policy: policy, eligible_endpoints: policy === 'flexible' ? pool : [] }
          : undefined);
        if (getLoopxHostId() === hostId) {
          setSource(next);
          setSaved(label);
          if (!props.project) props.onConfigSaved?.();
        }
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setError([...new Set([t('loopx.bridge.modelStale'), message])].join(' '));
    } finally {
      if (props.project) props.onBusy(false);
      setSaving(false);
    }
  };

  const executorOptions: Option[] = executors.map(row => {
    const selectable = project ? row.available : vocabulary.includes(row.value);
    const hint = project
      ? (row.available ? undefined : executorHint(row))
      : (vocabulary.includes(row.value)
        ? (row.available ? undefined : executorHint(row))
        : (row.managedGoalOnly ? t('loopx.bridge.executorManagedGoalOnly') : t('loopx.bridge.executorSessionOnly')));
    return { value: row.value, label: row.label, hint, disabled: !selectable };
  });
  const policyOptions: Option[] = catalog.policyOptions.map(value => ({ value, label: policyLabel(value) }));

  return <div className="bridge-model-editor" role="group" aria-label={t('pickers.modelAndEffort')}>
    <fieldset disabled={saving} className="bridge-model-fields" aria-busy={!models && !error}>
      <Field label={t('loopx.bridge.executor')} options={executorOptions} value={endpoint} select={next => {
        if (next === endpoint) return;
        setError(''); setModels(undefined); setEndpoint(next);
        if (!project && policy === 'flexible') setPool(prev => prev.includes(next) ? prev : [...prev, next]);
        setModel(next === originalEndpoint ? original ?? '' : config?.endpoint_models?.[next]?.model ?? '');
        setEffort((next === originalEndpoint ? originalEffort : config?.endpoint_models?.[next]?.reasoning_effort) ?? originalEffort ?? '');
      }} />
      <Field label={t('statusPanel.model')} options={models ?? []} value={model} select={next => {
        const allowed = models?.find(item => item.value === next)?.efforts ?? [];
        setModel(next);
        if (!allowed.includes(effort)) setEffort(allowed.length === 1 ? allowed[0] : '');
      }} />
      <Field label={t('effort.label')} options={levels.map(value => ({ value, label: value }))}
        value={levels.includes(effort) ? effort : ''} select={setEffort} />
    </fieldset>
    {!project && <details className="bridge-model-advanced">
      <summary>{t('loopx.bridge.advanced')}</summary>
      <Field label={t('loopx.bridge.selectionPolicy')} options={policyOptions} value={policy} disabled={!policyEditable}
        note={policyEditable ? undefined : t('loopx.bridge.policyLegacy')} select={next => {
        if (next === policy) return;
        setError(''); setPolicy(next);
        if (next === 'flexible') setPool(prev => prev.includes(endpoint) ? prev : [...prev, endpoint].filter(Boolean));
        else setPool([]);
      }} />
      {policyEditable && policy === 'flexible' && <div className="bridge-model-pool" role="group" aria-label={t('loopx.bridge.poolTitle')}>
        {vocabulary.map(id => {
          const row = executors.find(item => item.value === id);
          return <label key={id}><input type="checkbox" checked={pool.includes(id)} disabled={saving}
            onChange={e => { setError(''); setPool(prev => e.target.checked ? [...prev, id] : prev.filter(x => x !== id)); }} />
            <span>{row?.label ?? id}{row && !row.available ? ` · ${executorHint(row)}` : ''}</span></label>;
        })}
        <p className="bridge-model-pool-note">{poolError === 'poolEmpty' ? t('loopx.bridge.poolEmpty')
          : poolError === 'poolMissingPrimary' ? t('loopx.bridge.poolMissingPrimary') : t('loopx.bridge.poolHint')}</p>
      </div>}
    </details>}
    <p className="loopx-notify-note">{project ? t('loopx.bridge.modelProject')
      : policyEditable ? t('loopx.bridge.modelSharedPolicy', policyLabel(policy)) : t('loopx.bridge.modelShared')}</p>
    {error && <p role="alert" className="personal-warning">{error}</p>}
    {saved && !changed && !error && <p className="bridge-model-saved" role="status">{t('loopx.bridge.modelSaved', saved)}</p>}
    {(project || changed || error || saving) && <div className="settings-actions-inline">
      {(project || changed) && <button type="button" className="ghost" disabled={saving} onClick={() => {
        if (props.project) return props.onClose();
        if (endpoint !== originalEndpoint) setModels(undefined);
        setEndpoint(originalEndpoint ?? '');
        setModel(original ?? '');
        setEffort(originalEffort ?? '');
        setPolicy(originalPolicy);
        setPool(originalPool);
        setSaved('');
      }}>{t('common.cancel')}</button>}
      {error ? <button type="button" className="ghost" onClick={() => {
        if (props.project) props.onRefresh();
        setError(''); setSaved(''); setExecutors([]); setEndpoint(''); setModels(undefined);
        if (!props.project && props.onRefreshShared) props.onRefreshShared();
        setAttempt(n => n + 1);
      }}>{t('loopx.bridge.refresh')}</button> :
        <button type="button" className="primary" disabled={!ready || saving} onClick={() => void save()}>
          {saving ? t('general.saving') : !models ? t('common.loading') : t('actions.save')}
        </button>}
    </div>}
  </div>;
}
