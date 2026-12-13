import { useEffect, useState } from 'react';
import { t } from '../i18n';
import { bridgeExecutors, bridgeModels, readStewardModel, saveStewardModel } from '../loopx/executor-model';
import { connectLarkBridge, type LarkBridgeConnection, type LarkBridgeSnapshot } from '../loopx/lark-bridge';
import { getLoopxHostId } from '../loopx/host-url';
import { IconCheck, IconChevron } from './icons';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { Popover } from './Popover';

type Option = { value: string; label: string };
function Field({ label, options, value, select }: {
  label: string; options: Option[]; value: string; select: (next: string) => void;
}) {
  const display = options.find(item => item.value === value)?.label ?? value;
  return <div className="bridge-model-field">
    <span>{label}</span>
    <Popover label={label} triggerLabel={label + ' · ' + display} triggerClassName="bridge-model-choice"
      disabled={!options.length} trigger={<><span>{display || '—'}</span><IconChevron size={14} /></>}>
      {close => options.map(item => <button type="button" className="pop-item compact" key={item.value}
        role="menuitemradio" aria-checked={value === item.value} onClick={() => { select(item.value); close(); }}>
        <span className="pop-item-label">{item.label}</span>
        {value === item.value && <span className="pop-item-check"><IconCheck size={16} /></span>}
      </button>)}
    </Popover>
  </div>;
}

type HostProps = { token?: string; hostId: string | null };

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

export function ExecutorModelEditor(props: EditorProps) {
  const { project, token, hostId } = props;
  const [saved, setSaved] = useState('');
  const [source, setSource] = useState<Awaited<ReturnType<typeof readStewardModel>>>();
  const [executors, setExecutors] = useState<Option[]>([]);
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
  const levels = models?.find(m => m.value === model)?.efforts ?? [];
  const changed = !!endpoint && (endpoint !== originalEndpoint || model !== (original ?? '') || effort !== (originalEffort ?? ''));
  usePageDraft(changed, saving);
  const blocked = project && props.blocked;
  const ready = !blocked && changed && levels.includes(effort) && executors.some(item => item.value === endpoint);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    Promise.all([bridgeExecutors(token, hostId, signal), project ? undefined : readStewardModel(token, hostId, signal)])
      .then(([options, settings]) => {
        if (signal.aborted) return;
        const defaults = settings?.config;
        const available = defaults?.selection_policy === 'flexible'
          ? options.filter(item => defaults.eligible_endpoints?.includes(item.value)) : options;
        if (!available.length) throw new Error(t('pickers.noModels'));
        setExecutors(available);
        setSource(settings);
        setEndpoint(project?.executorEndpointId ?? defaults?.executor_endpoint ?? '');
        setModel(project?.executorModel ?? defaults?.executor_model ?? '');
        setEffort(project?.executorEffort ?? defaults?.executor_reasoning_effort ?? '');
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
        const next = await saveStewardModel(token, source, { endpoint, model, effort });
        if (getLoopxHostId() === hostId) {
          setSource(next);
          setSaved(label);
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

  return <div className="bridge-model-editor" role="group" aria-label={t('pickers.modelAndEffort')}>
    <fieldset disabled={saving} className="bridge-model-fields" aria-busy={!models && !error}>
      <Field label={t('loopx.bridge.executor')} options={executors} value={endpoint} select={next => {
        if (next === endpoint) return;
        setError(''); setModels(undefined); setEndpoint(next);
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
    <p className="loopx-notify-note">{project ? t('loopx.bridge.modelProject') : t('loopx.bridge.modelShared')}</p>
    {error && <p role="alert" className="personal-warning">{error}</p>}
    {saved && !changed && !error && <p className="bridge-model-saved" role="status">{t('loopx.bridge.modelSaved', saved)}</p>}
    {(project || changed || error || saving) && <div className="settings-actions-inline">
      {(project || changed) && <button type="button" className="ghost" disabled={saving} onClick={() => {
        if (props.project) return props.onClose();
        if (endpoint !== originalEndpoint) setModels(undefined);
        setEndpoint(originalEndpoint ?? '');
        setModel(original ?? '');
        setEffort(originalEffort ?? '');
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
