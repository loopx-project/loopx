import { useEffect, useState, type ButtonHTMLAttributes } from 'react';
import { t } from '../i18n';
import { IconChevron } from './icons';
import { Popover } from './Popover';

type Mode = 'queue' | 'steer';
export type ComposerSubmitMode = 'send' | Mode;
const modes: Mode[] = ['queue', 'steer'];

function hint(mode: Mode, primary: boolean) {
  return mode === 'queue' ? t('loopx.original.queueShortcutHint', primary) : t('loopx.original.steerShortcutHint', primary);
}

// A choice belongs to one eligible turn. Never carry it into a new session or turn.
export function useTurnSendMode(turn: string | undefined) {
  const [selected, setSelected] = useState<string>();
  useEffect(() => { if (selected && selected !== turn) setSelected(undefined); }, [selected, turn]);
  const mode: Mode = turn && selected === turn ? 'steer' : 'queue';
  const alternate: Mode = turn && mode === 'queue' ? 'steer' : 'queue';
  return {
    mode, alternate,
    canSteer: Boolean(turn),
    onModeChange: (mode: Mode) => setSelected(mode === 'steer' ? turn : undefined),
  };
}

type PrimaryEvents = Pick<ButtonHTMLAttributes<HTMLButtonElement>,
  'onClick' | 'onPointerDown' | 'onPointerMove' | 'onPointerUp' | 'onPointerCancel'>;

/** Selection changes Enter's action. Native chat keeps its touch handlers, forms submit normally. */
export function SplitSendButton({ mode, canSteer, disabled, onModeChange, primaryEvents, disabledTitle }: {
  primaryEvents?: PrimaryEvents;
  disabledTitle?: string;
  mode: Mode;
  canSteer: boolean;
  disabled: boolean;
  onModeChange: (mode: Mode) => void;
}) {
  const label = t('loopx.original.queue') + ' / ' + t('loopx.original.steer');
  const steer = canSteer && mode === 'steer';
  return <div className={`split-send${steer ? ' is-steer' : ''}`}>
    <button type={primaryEvents ? 'button' : 'submit'} className="split-send-primary" disabled={disabled} {...primaryEvents}
      aria-label={steer ? t('loopx.original.steer') : t('composer.queueSend')}
      title={disabledTitle ?? (canSteer ? hint(mode, true) : undefined)}>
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
