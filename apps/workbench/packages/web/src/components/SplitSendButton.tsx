import { t } from '../i18n';
import type { ComposerSubmitMode } from './OriginalConversationComposer';
import { IconChevron } from './icons';
import { Popover } from './Popover';

type Mode = Extract<ComposerSubmitMode, 'queue' | 'steer'>;
const modes: Mode[] = ['queue', 'steer'];

function hint(mode: Mode, primary: boolean) {
  return mode === 'queue' ? t('loopx.original.queueShortcutHint', primary) : t('loopx.original.steerShortcutHint', primary);
}

/** Selection changes Enter's action. Only the form submits. */
export function SplitSendButton({ mode, canSteer, disabled, onModeChange }: {
  mode: Mode;
  canSteer: boolean;
  disabled: boolean;
  onModeChange: (mode: Mode) => void;
}) {
  const label = t('loopx.original.queue') + ' / ' + t('loopx.original.steer');
  const steer = canSteer && mode === 'steer';
  return <div className={`split-send${steer ? ' is-steer' : ''}`}>
    <button type="submit" className="split-send-primary" disabled={disabled}
      aria-label={steer ? t('loopx.original.steer') : t('composer.queueSend')}
      title={canSteer ? hint(mode, true) : undefined}>
      {steer ? t('loopx.original.steerShort') : t('loopx.original.queue')}
    </button>
    {canSteer && <Popover label={label} triggerLabel={label} triggerTitle={label}
      triggerClassName="split-send-toggle" placement="above" align="end"
      disabled={disabled} trigger={<IconChevron size={14} open />}>
      {close => modes.map(item => (
        <button key={item} type="button" role="menuitemradio" aria-checked={mode === item}
          className="pop-item" disabled={disabled} onClick={() => { onModeChange(item); close(); }}>
          <span className="pop-item-icon" aria-hidden="true">{mode === item ? '✓' : ''}</span>
          <span className="pop-item-label">{hint(item, mode === item)}</span>
        </button>
      ))}
    </Popover>}
  </div>;
}
