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

export function SplitSendButton({ mode, canSteer, disabled, onModeChange, primaryEvents, disabledTitle,
  busy = false, label, ariaLabel, title, primaryClassName = '', primaryData }: {
  primaryEvents?: PrimaryEvents;
  disabledTitle?: string;
  mode: Mode;
  canSteer: boolean;
  disabled: boolean;
  onModeChange: (mode: Mode) => void;
  busy?: boolean;
  label?: string;
  ariaLabel?: string;
  title?: string;
  primaryClassName?: string;
  primaryData?: Record<string, string | boolean | undefined>;
}) {
  const popoverLabel = t('loopx.original.queue') + ' / ' + t('loopx.original.steer');
  const steer = canSteer && mode === 'steer';
  const defaultLabel = steer ? t('loopx.original.steerShort') : t('loopx.original.queue');
  const primaryLabel = label ?? defaultLabel;
  const aria = ariaLabel ?? (steer ? t('loopx.original.steer') : t('composer.queueSend'));
  return <div
    className={`split-send${steer ? ' is-steer' : ''}${canSteer ? '' : ' is-strict'}${disabled ? ' is-disabled' : ''}`}
    data-split-send="true"
    data-send-mode={mode}
    data-split-send-strict={canSteer ? undefined : 'true'}
  >
    <button
      type={primaryEvents ? 'button' : 'submit'}
      className={`split-send-primary${primaryClassName ? ` ${primaryClassName}` : ''}`}
      data-split-send-primary="true"
      data-send-mode={mode}
      disabled={disabled}
      aria-label={aria}
      aria-busy={busy || undefined}
      title={title ?? disabledTitle ?? (canSteer ? hint(mode, true) : undefined)}
      {...primaryEvents}
      {...primaryData}
    >
      {busy ? <span className="split-send-spinner" aria-hidden="true" />
        : <span className="split-send-label" data-split-send-label="true">{primaryLabel}</span>}
    </button>
    {canSteer && <Popover label={t('composer.split.menuLabel')} triggerLabel={popoverLabel} triggerTitle={popoverLabel}
      triggerClassName="split-send-toggle" placement="above" align="end"
      disabled={disabled} triggerTestId="split-send-toggle"
      trigger={<IconChevron size={14} open />}>
      {close => modes.map(item => (
        <button key={item} type="button" role="menuitemradio" aria-checked={mode === item}
          className="pop-item" disabled={disabled} data-split-send-option={item}
          onClick={() => { onModeChange(item); close(); }}>
          <span className="pop-item-icon" aria-hidden="true">{mode === item ? '✓' : ''}</span>
          <span className="pop-item-label">{hint(item, mode === item)}</span>
        </button>
      ))}
    </Popover>}
  </div>;
}
