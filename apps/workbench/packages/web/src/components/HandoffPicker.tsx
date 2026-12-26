import { useEffect, useState } from 'react';
import { t } from '../i18n';
import {
  fetchManagedSubscriptions, handoffModels, type HandoffDestination, type ManagedLaunchOption,
} from '../loopx/original-conversations';
import { modes, type PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
import { Popover } from './Popover';
import { IconAlertTriangle, IconCheck, IconChevron } from './icons';

export function HandoffChoice({ label, items, value, onChange, locked, placeholder }: {
  label: string; items: Array<{ id: string; label: string }>; value: string; onChange: (id: string) => void; locked: boolean; placeholder?: string;
}) {
  const current = items.find(item => item.id === value)?.label ?? placeholder ?? value;
  return <div className="agent-handoff-row"><span>{label}</span>
    <Popover label={label} triggerLabel={`${label} · ${current}`} align="end" placement="below" disabled={locked}
      triggerClassName="ghost" trigger={<>{current}{!locked && <IconChevron open size={14} />}</>}>
      {close => items.map(item => <button type="button" key={item.id} className="pop-item compact"
        onClick={() => { onChange(item.id); close(); }} aria-pressed={item.id === value}>
        <span className="pop-item-label">{item.label}</span>{item.id === value && <IconCheck size={15} />}
      </button>)}
    </Popover>
  </div>;
}

export interface HandoffSelection {
  id: string;
  permission?: PermissionMode;
  choice?: ManagedLaunchOption;
  slot?: string;
}

/** Keep short, consequential choices visible. Long catalogs use the same popover as the model. */
function Options(props: Parameters<typeof HandoffChoice>[0]) {
  const { label, items, locked, value, onChange } = props;
  if (items.length > 4 || items.reduce((n, item) => n + item.label.length, 0) > 42) return <HandoffChoice {...props} />;
  return <div className="handoff-options" role="group" aria-label={label}>
    <span>{label}</span>
    <div>{items.map(item => <button type="button" key={item.id} aria-pressed={item.id === value}
      disabled={locked} onClick={() => item.id !== value && onChange(item.id)}>{item.label}</button>)}</div>
  </div>;
}

type Models = NonNullable<Awaited<ReturnType<typeof handoffModels>>>;

export function HandoffModel({ models, model, effort, locked, onChange }: {
  models: Models; model: string; effort?: string; locked: boolean;
  onChange: (model: string, effort?: string) => void;
}) {
  const levels = models.find(row => row.id === model)?.efforts ?? [];
  return <>
    <HandoffChoice label={t('statusPanel.model')} placeholder={t('loopx.switch.select')}
      items={models} locked={locked} value={model} onChange={id => {
        const next = models.find(row => row.id === id);
        if (!next) return;
        const preferred = effort && next.efforts.includes(effort) ? effort : 'high';
        onChange(id, next.efforts.includes(preferred) ? preferred : next.efforts[0]);
      }} />
    {levels.length > 0 && <Options label={t('teams.effort')} items={levels.map(id => ({ id, label: id }))}
      value={effort ?? ''} locked={locked} onChange={id => onChange(model, id)} />}
  </>;
}

type PickerProps = {
  token: string;
  goalId: string;
  locked: boolean;
  selection: HandoffSelection;
  change: (selection: HandoffSelection) => void;
  preferredEffort?: string;
};

export const permissionLabel = (value: PermissionMode) => t(value === 'read_only' ? 'loopx.switch.read'
  : value === 'workspace_write' ? 'loopx.switch.workspace' : 'loopx.switch.full');

// Preserve old grants for display. A new grant must be an explicit execution choice.
export const loopAccessOptions = (options: readonly PermissionMode[] = modes) =>
  options.filter(mode => mode !== 'read_only');

export function LoopPermission({ value, options = modes, onChange, locked }: {
  value: PermissionMode; options?: readonly PermissionMode[]; onChange: (value: PermissionMode) => void; locked: boolean;
}) {
  return <>
    <Options label={t('statusPanel.permission')} items={loopAccessOptions(options).map(id => ({ id, label: permissionLabel(id) }))}
      locked={locked} value={value} onChange={id => { const next = options.find(v => v === id); if (next) onChange(next); }} />
    {value === 'unrestricted_explicit' && <p className="handoff-warning">
      <IconAlertTriangle size={16} />{t('loopx.switch.fullNote')}</p>}
  </>;
}

export function HandoffPermission({ currentPermission, permissionMode, lowersPermission, label, subscriptions }:
  Pick<HandoffDestination, 'currentPermission' | 'permissionMode' | 'lowersPermission' | 'label' | 'subscriptions'>) {
  const mode = permissionLabel;
  const unchanged = currentPermission === permissionMode;
  return <div className="handoff-permission">
    <div className="agent-handoff-row">
      <span>{t(unchanged ? 'loopx.switch.keep' : lowersPermission ? 'loopx.switch.lower' : 'loopx.switch.minimum')}</span>
      <strong>{unchanged ? mode(permissionMode) : mode(currentPermission) + ' → ' + mode(permissionMode)}</strong>
    </div>
    {permissionMode === 'unrestricted_explicit' && <p className="handoff-warning">
      <IconAlertTriangle size={16} />{t('loopx.switch.permission', label)}</p>}
    {permissionMode === 'workspace_write' && <p className="agent-handoff-note">{t('loopx.switch.native')}</p>}
    {subscriptions && <p className="agent-handoff-note">{t('loopx.switch.subscription')}</p>}
  </div>;
}

export function HandoffPicker({ destinations, reader, ...props }: PickerProps & {
  destinations: HandoffDestination[];
  reader?: string;
}) {
  const { selection, change, locked } = props;
  const target = destinations.find(row => row.id === selection.id);
  const destinationItems = destinations.map(row => ({
    id: row.id,
    label: row.inPlace ? t('loopx.switch.inPlaceOption', row.label) : row.label,
  }));
  return <>
    {(reader || destinations.length > 1) && <Options label={t('loopx.switch.target')} locked={locked}
      items={[...(reader ? [{ id: reader, label: reader }] : []), ...destinationItems]}
      value={selection.id} placeholder={t('loopx.switch.select')} onChange={id => {
        if (id !== selection.id) change({ id });
      }} />}
    {target && <>
      {target.available ? <TargetModels key={target.id} target={target} {...props} /> :
        <p role="alert">{t(target.supported ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')}</p>}
      {target.available && (target.permissions ? <LoopPermission options={target.permissions} locked={locked}
        value={selection.permission ?? target.permissionMode} onChange={permission => change({ ...selection, permission })} /> :
        <HandoffPermission {...target} currentPermission={reader ? 'read_only' : target.currentPermission} />)}
    </>}
  </>;
}

function TargetModels({ target, selection, change, locked, token, goalId, preferredEffort }: PickerProps & { target: HandoffDestination }) {
  const [options, setOptions] = useState<Models | null>();
  const [attempt, setAttempt] = useState(0);
  const [slots, setSlots] = useState<string[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    setOptions(undefined);
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    void Promise.all([
      handoffModels(goalId, target, token, signal),
      target.subscriptions ? fetchManagedSubscriptions(token, signal) : [],
    ]).then(([models, accounts]) => {
      if (controller.signal.aborted) return;
      setSlots(accounts.map(row => row.value));
      setOptions(models);
    }).catch(() => { if (!controller.signal.aborted) setOptions([]); });
    return () => controller.abort();
  }, [target, token, goalId, attempt]);
  if (options === undefined) return <p role="status" className="agent-handoff-note">{t('common.loading')}</p>;
  if (!options?.length) return <p role="alert">{t(options === null ? 'loopx.switch.noCatalog' : 'loopx.switch.modelChanged')}{' '}
    <button type="button" className="text-btn" disabled={locked} onClick={() => setAttempt(n => n + 1)}>{t('common.retry')}</button>
  </p>;
  return <>
    <HandoffModel models={options} model={selection.choice?.value ?? ''} locked={locked}
      effort={selection.choice?.effort ?? preferredEffort} onChange={(value, effort) => {
        const row = options.find(item => item.id === value);
        if (row) change({ ...selection, choice: { value, label: row.label, effort } });
      }} />
    {slots.length > 0 && <HandoffChoice label={t('loopx.handoff.subscription')}
      items={[{ id: '', label: t('loopx.handoff.accountDefault') }, ...slots.map(id => ({ id, label: id }))]}
      value={selection.slot ?? ''} locked={locked} onChange={id => change({ ...selection, slot: id || undefined })} />}
  </>;
}
