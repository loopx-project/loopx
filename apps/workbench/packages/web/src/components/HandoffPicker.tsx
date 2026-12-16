import { useEffect, useState } from 'react';
import { t } from '../i18n';
import {
  fetchManagedSubscriptions, handoffModels, type HandoffDestination, type ManagedLaunchOption,
} from '../loopx/original-conversations';
import { Popover } from './Popover';
import { IconCheck, IconChevron } from './icons';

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
  choice?: ManagedLaunchOption;
  slot?: string;
}

type PickerProps = {
  token: string;
  goalId: string;
  locked: boolean;
  selection: HandoffSelection;
  change: (selection: HandoffSelection) => void;
};

/** The initial reader stays selected until an attached source explicitly opts into a second step. */
export function HandoffPermission({ currentPermission, permissionMode, lowersPermission, label, subscriptions }:
  Pick<HandoffDestination, 'currentPermission' | 'permissionMode' | 'lowersPermission' | 'label' | 'subscriptions'>) {
  const mode = (id: HandoffDestination['permissionMode']) => t(id === 'read_only' ? 'loopx.switch.read'
    : id === 'workspace_write' ? 'loopx.switch.workspace' : 'loopx.switch.full');
  const unchanged = currentPermission === permissionMode;
  return <>
    <div className="agent-handoff-row">
      <span>{t(unchanged ? 'loopx.switch.keep' : lowersPermission ? 'loopx.switch.lower' : 'loopx.switch.minimum')}</span>
      <strong>{unchanged ? mode(permissionMode) : mode(currentPermission) + ' → ' + mode(permissionMode)}</strong>
    </div>
    {permissionMode === 'unrestricted_explicit' && <p className="agent-handoff-note">{t('loopx.switch.permission', label)}</p>}
    {permissionMode === 'workspace_write' && <p className="agent-handoff-note">{t('loopx.switch.native')}</p>}
    {subscriptions && <p className="agent-handoff-note">{t('loopx.switch.subscription')}</p>}
  </>;
}

export function HandoffPicker({ destinations, reader, ...props }: PickerProps & {
  destinations: HandoffDestination[];
  reader?: string;
}) {
  const { selection, change, locked } = props;
  const target = destinations.find(row => row.id === selection.id);
  return <>
    {(reader || destinations.length > 1) && <HandoffChoice label={t('loopx.switch.target')} locked={locked}
      items={[...(reader ? [{ id: reader, label: reader }] : []), ...destinations]}
      value={selection.id} placeholder={t('loopx.switch.select')} onChange={id => change({ id })} />}
    {target && <>
      {target.available ? <TargetModels key={target.id} target={target} {...props} /> :
        <p role="alert">{t(target.supported ? 'loopx.switch.unavailable' : 'loopx.switch.unsupported')}</p>}
      <HandoffPermission {...target} currentPermission={reader ? 'read_only' : target.currentPermission} />
    </>}
  </>;
}

const key = (item: ManagedLaunchOption) => JSON.stringify([item.value, item.effort]);
function TargetModels({ target, selection, change, locked, token, goalId }: PickerProps & { target: HandoffDestination }) {
  const [options, setOptions] = useState<ManagedLaunchOption[] | null>();
  const [slots, setSlots] = useState<string[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    void Promise.all([
      handoffModels(goalId, target, token, signal),
      target.subscriptions ? fetchManagedSubscriptions(token, signal) : [],
    ]).then(([models, accounts]) => {
      if (controller.signal.aborted) return;
      setSlots(accounts.map(row => row.value));
      setOptions(models && models.flatMap<ManagedLaunchOption>(row => row.efforts.length
        ? row.efforts.map(effort => ({ value: row.id, label: row.label + ' · ' + effort, effort }))
        : [{ value: row.id, label: row.label }]));
    }).catch(() => { if (!controller.signal.aborted) setOptions([]); });
    return () => controller.abort();
  }, [target, token, goalId]);
  if (options === null) return <p role="alert">{t('loopx.switch.noCatalog')}</p>;
  if (!options) return <p role="status" className="agent-handoff-note">{t('common.loading')}</p>;
  if (!options.length) return <p role="alert">{t('loopx.switch.modelChanged')}</p>;
  return <>
    <HandoffChoice label={t('loopx.switch.model')} placeholder={t('loopx.switch.select')}
      locked={locked} items={options.map(item => ({ id: key(item), label: item.label }))}
      value={selection.choice ? key(selection.choice) : ''}
      onChange={id => change({ ...selection, choice: options.find(item => key(item) === id) })} />
    {slots.length > 0 && <HandoffChoice label={t('loopx.handoff.subscription')}
      items={[{ id: '', label: t('loopx.handoff.accountDefault') }, ...slots.map(id => ({ id, label: id }))]}
      value={selection.slot ?? ''} locked={locked} onChange={id => change({ ...selection, slot: id || undefined })} />}
  </>;
}
