import { useEffect, useState } from 'react';
import { t } from '../i18n';
import {
  bridgeExecutorOptions, bridgeModels, notifyStewardDefaultsChanged, readStewardExecutorCatalog, readStewardModel, saveStewardModel,
  stewardPolicyEditable, validateStewardPool, type ExecutorOption, type StewardExecutorCatalog,
} from '../loopx/executor-model';
import { connectLarkBridge, type LarkBridgeConnection, type LarkBridgeSnapshot } from '../loopx/lark-bridge';
import { getLoopxHostId } from '../loopx/host-url';
import { IconCheck, IconChevron } from './icons';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { notifyLoopDefaultsChanged } from '../loopx/launch';
import { applyMachineNamespace } from '../loopx/manager';
import type { PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
import { loopAccessOptions, permissionLabel } from './HandoffPicker';
import { Dialog } from './Dialog';
import { Popover } from './Popover';

type Option = { value: string; label: string; hint?: string; disabled?: boolean };
function Field({ label, options, value, select, disabled, note, displayValue }: {
  label: string; options: Option[]; value: string; select: (next: string) => void; disabled?: boolean; note?: string; displayValue?: string;
}) {
  const display = displayValue ?? options.find(item => item.value === value)?.label ?? value;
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

type Settings = Awaited<ReturnType<typeof readStewardModel>>;

function LocalLoopDefault({ token, source, onSaved }: { token?: string; source: Settings; onSaved: (data: Settings) => void }) {
  const current = source.loop;
  const [next, setNext] = useState<PermissionMode>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  if (!current || getLoopxHostId()) return null;
  const full = next === 'unrestricted_explicit';
  const save = async () => {
    if (!next || busy || getLoopxHostId()) return;
    setBusy(true);
    try {
      const saved = await applyMachineNamespace(token, 'managed_loop', {
        schema_version: 'managed_loop_defaults_v1', permission_mode: next, confirm_unrestricted: full, all_supported_executors: true,
      }, AbortSignal.timeout(30_000), { hostId: null, revision: current.revision });
      const observed = await readStewardModel(token, null);
      if (!saved || observed.loop?.mode !== next || observed.loop.codexOnly || getLoopxHostId()) throw new Error();
      onSaved(observed);
      notifyLoopDefaultsChanged();
      setNext(undefined);
    } catch { setFailed(true); }
    finally { setBusy(false); }
  };
  return <>
    <Field label={t('loopx.switch.default')} note={current.codexOnly ? t('loopx.switch.codexOnly') : undefined} options={loopAccessOptions().map(value => ({ value, label: permissionLabel(value) }))}
      displayValue={permissionLabel(current.mode)}
      value={current.mode} disabled={busy} select={value => {
        setFailed(false);
        setNext(loopAccessOptions().find(item => item === value && (current.codexOnly || item !== current.mode)));
      }} />
    {next && <Dialog title={t('loopx.switch.default')} danger={full} confirmDisabled={busy || failed}
      confirmLabel={t(full ? 'loopx.switch.allowFull' : 'loopx.switch.saveAccess')} cancelDisabled={busy}
      onConfirm={save} onCancel={() => setNext(undefined)}>
      <strong>{next === current.mode ? permissionLabel(next) : permissionLabel(current.mode) + ' → ' + permissionLabel(next)}</strong>
      <p>{t('loopx.switch.newOnly')}</p>
      {full && <p>{t('loopx.switch.fullNote')}</p>}
      {failed && <p role="alert">{t('loopx.switch.changed')}</p>}
    </Dialog>}
  </>;
}

export function StewardSettings({ token, hostId, onNavigate }: HostProps & { onNavigate: (path: string) => void }) {
  return <SettingsSection title={t('loopx.steward')}>
    <h3 className="settings-subtitle">{t('loopx.bridge.stewardModel')}</h3>
    <ExecutorModelEditor hostId={hostId} token={token} />
    <button type="button" className="settings-link-row" onClick={() => onNavigate('notifications/steward')}>
      <span>{t('notifications.group.steward')}</span><IconChevron size={16} />
    </button>
  </SettingsSection>;
}

type EditorProps = HostProps & ({
  project: LarkBridgeConnection; blocked: boolean; revision: number; onRefresh: () => void;
  onBusy: (busy: boolean) => void; onSaved: (label: string, next: LarkBridgeSnapshot) => void; onClose: () => void;
} | { project?: undefined });

const EMPTY_CATALOG: StewardExecutorCatalog = { endpointOptions: [], policyOptions: [] };

export function ExecutorModelEditor(props: EditorProps) {
  const { project, token, hostId } = props;
  const [saved, setSaved] = useState('');
  const [source, setSource] = useState<Awaited<ReturnType<typeof readStewardModel>>>();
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
    Promise.all([
      bridgeExecutorOptions(token, hostId, signal, true),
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
  }, [token, hostId, project?.bindingId, attempt]);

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
          notifyStewardDefaultsChanged(hostId, { endpoint, model, effort });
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
    {!project && !hostId && source && !changed && !saving &&
      <LocalLoopDefault token={token} source={source} onSaved={setSource} />}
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
        setError(''); setSaved(''); setExecutors([]); setEndpoint(''); setModels(undefined); setAttempt(n => n + 1);
      }}>{t('loopx.bridge.refresh')}</button> :
        <button type="button" className="primary" disabled={!ready || saving} onClick={() => void save()}>
          {saving ? t('general.saving') : !models ? t('common.loading') : t('actions.save')}
        </button>}
    </div>}
  </div>;
}
