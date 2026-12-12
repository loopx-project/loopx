import { useEffect, useState } from 'react';
import { t } from '../i18n';
import { fetchManagedExecutors, type ManagedExecutorOption } from '../loopx/original-conversations';
import { IconCheck, IconChevron } from './icons';
import { Popover } from './Popover';

export function useManagedExecutors(enabled: boolean, token: string | undefined, host: string | null, scope: string) {
  const [options, setOptions] = useState<ManagedExecutorOption[]>([]);
  const [choice, choose] = useState<string>();
  useEffect(() => {
    setOptions([]);
    choose(undefined);
    if (!enabled) return;
    const controller = new AbortController();
    void fetchManagedExecutors(token, controller.signal, host).then(rows => {
      if (!controller.signal.aborted) setOptions(rows.filter(row => row.available));
    }, () => { /* Keep the daemon's configured executor when discovery is unavailable. */ });
    return () => controller.abort();
  }, [enabled, token, host, scope]);
  return { options, choice, choose };
}

export function ManagedExecutorPicker({ options, selected, choose, disabled }: {
  options: { id: string; label: string }[];
  selected?: string;
  choose: (id: string) => void;
  disabled: boolean;
}) {
  return <Popover label={t('loopx.original.executor')} triggerLabel={t('loopx.original.executor')}
    triggerClassName="ghost turn-executor" placement="below" disabled={disabled}
    trigger={<><span>{options.find(item => item.id === selected)?.label ?? selected ?? t('loopx.original.executor')}</span><IconChevron size={12} open /></>}>
    {close => options.map(item => (
      <button key={item.id} type="button" role="menuitemradio" className="pop-item"
        aria-checked={selected === item.id} onClick={() => { choose(item.id); close(); }}>
        <span className="pop-item-text">{item.label}</span>
        {selected === item.id && <IconCheck size={14} />}
      </button>
    ))}
  </Popover>;
}
