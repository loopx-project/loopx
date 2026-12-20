import type { PointerEvent as ReactPointerEvent } from 'react';
import { t } from '../i18n';
import { IconChevron } from './icons';
import { Popover } from './Popover';

export type SplitSendMode = 'queue' | 'steer';

/**
 * The single active-turn send control. Its left side executes the displayed
 * default; the chevron only changes that default for the current session/turn.
 * When live steering is unavailable the chevron is not rendered at all.
 */
export function SplitSendButton({
  mode,
  canSteer,
  disabled = false,
  busy = false,
  label,
  ariaLabel,
  title,
  primaryClassName = '',
  primaryData,
  submit = false,
  onPrimary,
  onModeChange,
  onPrimaryPointerDown,
  onPrimaryPointerMove,
  onPrimaryPointerUp,
  onPrimaryPointerCancel,
}: {
  mode: SplitSendMode;
  canSteer: boolean;
  disabled?: boolean;
  busy?: boolean;
  label: string;
  ariaLabel?: string;
  title?: string;
  primaryClassName?: string;
  primaryData?: Record<string, string | boolean | undefined>;
  submit?: boolean;
  onPrimary?: () => void;
  onModeChange: (mode: SplitSendMode) => void;
  onPrimaryPointerDown?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
  onPrimaryPointerMove?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
  onPrimaryPointerUp?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
  onPrimaryPointerCancel?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
}) {
  const steerDefault = canSteer && mode === 'steer';
  return <div
    className={`split-send${steerDefault ? ' is-steer-default' : ''}${canSteer ? '' : ' is-strict'}${disabled ? ' is-disabled' : ''}`}
    data-split-send="true"
    data-send-mode={mode}
    data-split-send-strict={canSteer ? undefined : 'true'}
  >
    <button
      type={submit ? 'submit' : 'button'}
      className={`split-send-primary${primaryClassName ? ` ${primaryClassName}` : ''}`}
      data-split-send-primary="true"
      data-send-mode={mode}
      aria-label={ariaLabel ?? label}
      title={title}
      aria-busy={busy || undefined}
      disabled={disabled}
      onClick={onPrimary}
      onPointerDown={onPrimaryPointerDown}
      onPointerMove={onPrimaryPointerMove}
      onPointerUp={onPrimaryPointerUp}
      onPointerCancel={onPrimaryPointerCancel}
      {...primaryData}
    >
      {busy ? <span className="split-send-spinner" aria-hidden="true" />
        : <span className="split-send-label" data-split-send-label="true">{label}</span>}
    </button>
    {canSteer && <Popover
      label={t('composer.split.menuLabel')}
      triggerLabel={t('composer.split.toggle')}
      triggerTitle={t('composer.split.toggle')}
      triggerClassName="split-send-toggle"
      triggerData={{ 'data-split-send-toggle': 'true' }}
      panelClassName="split-send-menu"
      placement="above"
      align="end"
      disabled={disabled}
      trigger={<IconChevron size={14} open />}
    >
      {close => <>
        <div className="split-send-menu-heading">{t('composer.split.heading')}</div>
        {(['queue', 'steer'] as const).map(item => {
          const selected = mode === item;
          return <button
            key={item}
            type="button"
            role="menuitemradio"
            aria-checked={selected}
            className="pop-item split-send-option"
            data-split-send-option={item}
            data-selected={selected ? 'true' : undefined}
            onClick={() => { onModeChange(item); close(); }}
          >
            <span className="pop-item-check split-send-check" aria-hidden="true">{selected ? '✓' : ''}</span>
            <span className="pop-item-text">
              <span className="pop-item-label">{t(item === 'queue' ? 'composer.split.queueMenu' : 'composer.split.steerMenu')}</span>
              <small className="pop-item-hint">{t(item === 'queue' ? 'composer.split.queueHint' : 'composer.split.steerHint')}</small>
            </span>
            <kbd className="split-send-shortcut" aria-hidden="true">{selected ? 'Enter' : '⌘↩'}</kbd>
          </button>;
        })}
      </>}
    </Popover>}
  </div>;
}
