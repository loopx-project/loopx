import { t } from '../i18n';
import type { PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
import { IconCheck, IconHand, IconShield, IconShieldAlert } from './icons';

/** Calli shield glyph for a managed permission mode (most restrictive first). */
export function permissionModeIcon(mode: PermissionMode) {
  if (mode === 'unrestricted_explicit') return IconShieldAlert;
  if (mode === 'workspace_write') return IconShield;
  return IconHand;
}

export function permissionShieldLabel(mode: PermissionMode): string {
  if (mode === 'read_only') return t('loopx.permissionShield.readOnly');
  if (mode === 'workspace_write') return t('loopx.permissionShield.workspaceWrite');
  return t('loopx.permissionShield.fullAccess');
}

export function permissionShieldHint(mode: PermissionMode): string {
  if (mode === 'read_only') return t('loopx.permissionShield.readOnlyHint');
  if (mode === 'workspace_write') return t('loopx.permissionShield.workspaceWriteHint');
  return t('loopx.permissionShield.fullAccessHint');
}

/** One Calli-style radio row: icon + label + one-line hint + check on the active mode. */
export function PermissionModeRow({ mode, checked, disabled, pending, onSelect }: {
  mode: PermissionMode;
  checked: boolean;
  disabled?: boolean;
  pending?: boolean;
  onSelect?: (mode: PermissionMode) => void;
}) {
  const Icon = permissionModeIcon(mode);
  return (
    <button
      type="button"
      role="menuitemradio"
      aria-checked={checked}
      aria-disabled={disabled || undefined}
      className={`pop-item permission-mode-item${mode === 'unrestricted_explicit' ? ' warn' : ''}${pending ? ' is-pending' : ''}`}
      disabled={disabled}
      onClick={() => onSelect?.(mode)}
    >
      <span className="pop-item-icon"><Icon size={18} /></span>
      <span className="pop-item-text">
        <span className="pop-item-label">{permissionShieldLabel(mode)}</span>
        <span className="pop-item-hint">{permissionShieldHint(mode)}</span>
      </span>
      {checked && <span className="pop-item-check"><IconCheck size={16} /></span>}
    </button>
  );
}
