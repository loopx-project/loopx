import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
import { setStewardRuntimeProfile, TRUSTED_OWNER_ENDPOINTS } from '../loopx/manager';
import { IconCheck, IconHand, IconShield, IconShieldAlert } from './icons';
import { Popover } from './Popover';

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

export type StewardRuntimeProfile = 'trusted_owner' | 'restricted';

const STEWARD_PROFILE_COPY: Record<StewardRuntimeProfile, { title: () => string; hint: () => string }> = {
  trusted_owner: {
    title: () => t('loopx.permissionShield.stewardTrustedTitle'),
    hint: () => t('loopx.permissionShield.stewardTrustedHint'),
  },
  restricted: {
    title: () => t('loopx.permissionShield.stewardRestrictedTitle'),
    hint: () => t('loopx.permissionShield.stewardRestrictedHint'),
  },
};

function errorText(cause: unknown): string {
  return cause instanceof Error && cause.message ? cause.message : String(cause);
}

/**
 * Thrown by the parent when the machine write succeeded but the capabilities read-back
 * or clean session reopen failed. The message is already localized and shown inline.
 */
export class StewardProfileRefreshError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'StewardProfileRefreshError';
  }
}

/** Whether the active executor can run under the trusted-owner tier. */
export function stewardExecutorSupportsTrustedOwner(executorId: string | null | undefined): boolean {
  if (!executorId) return true;
  return TRUSTED_OWNER_ENDPOINTS.has(executorId.trim().toLowerCase());
}

export interface StewardPermissionShieldProps {
  token: string | undefined;
  profile: StewardRuntimeProfile | null | undefined;
  /** A turn is running (busy/streaming/sending/stopping): switching is locked. */
  busy?: boolean;
  /** Active executor endpoint; legacy read-only adapters cannot hold trusted_owner. */
  executorId?: string | null;
  /** Called after the machine write succeeds; the parent refreshes capabilities and reopens the session. */
  onProfileChanged?: (profile: StewardRuntimeProfile, signal?: AbortSignal) => void | Promise<void>;
}

/**
 * Inline switchable two-tier Steward runtime-profile shield.
 *
 * The single Liquid Glass Popover holds both radio tiers and the one-row escalation
 * confirmation (no nested Dialog). Downgrades apply immediately; escalations require
 * an inline confirm. Running turns and unsupported executors lock the relevant action.
 */
export function StewardPermissionShield({
  token,
  profile,
  busy = false,
  executorId = null,
  onProfileChanged,
}: StewardPermissionShieldProps) {
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const tokenRef = useRef(token);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestRef.current?.abort();
      requestRef.current = null;
    };
  }, []);

  // A stale escalation confirmation must never survive a change of ambient context:
  // the popover can be reopened for a different token/tier/executor or while a turn is
  // busy, and the old confirm button would otherwise act on that stale context.
  useEffect(() => {
    setConfirming(false);
  }, [token, profile, executorId, busy]);

  // The inline error describes the last switch attempt. Only a real token/executor
  // change (plus popover close and a fresh runSwitch start, handled at those sites)
  // clears it. In particular a busy toggle true -> false after a failed refresh must
  // never wipe an active role="alert" before the person can retry.
  useEffect(() => {
    setError(null);
  }, [token, executorId]);

  // A token change invalidates any in-flight shield write/readback (not only unmount),
  // so a late response can never write or report against the previous token.
  useEffect(() => {
    if (tokenRef.current === token) return;
    tokenRef.current = token;
    requestRef.current?.abort();
    requestRef.current = null;
    setPending(false);
  }, [token]);

  if (profile !== 'trusted_owner' && profile !== 'restricted') return null;

  const trustedSupported = stewardExecutorSupportsTrustedOwner(executorId);
  const locked = busy || pending;
  const trusted = profile === 'trusted_owner';
  const Icon = trusted ? IconShieldAlert : IconShield;
  const label = t('statusPanel.permission') + ' · ' + STEWARD_PROFILE_COPY[profile].title();

  const runSwitch = async (next: StewardRuntimeProfile, close: () => void) => {
    // Re-entry guard: never run while a switch is in flight, a turn is busy, the target
    // tier is already current, or the active executor cannot hold trusted_owner. The
    // confirmation button invokes this directly, so the guard lives here, not only in
    // selectTier. requestRef is read synchronously: two clicks in the same tick happen
    // before any re-render flips the `pending` closure, so the ref is the only lock that
    // suppresses the duplicate write.
    if (requestRef.current || pending || busy || next === profile || (next === 'trusted_owner' && !trustedSupported)) return;
    const submittedToken = token;
    const controller = new AbortController();
    // The guard above guarantees requestRef.current is null here (no await between), so
    // there is no stale controller to abort; the new controller becomes the single lock.
    requestRef.current = controller;
    setPending(true);
    setError(null);
    try {
      await setStewardRuntimeProfile(token, next, controller.signal);
      if (controller.signal.aborted || requestRef.current !== controller) return;
      // Parent read-back/reopen is part of the success path; a failure here keeps the
      // popover open with an honest inline alert instead of a false "applied" state.
      await onProfileChanged?.(next, controller.signal);
      if (controller.signal.aborted || requestRef.current !== controller || tokenRef.current !== submittedToken) return;
      if (!mountedRef.current) return;
      setConfirming(false);
      close();
    } catch (cause) {
      if (controller.signal.aborted || requestRef.current !== controller) return;
      if (!mountedRef.current) return;
      if (cause instanceof StewardProfileRefreshError) setError(errorText(cause));
      else setError(t('loopx.permissionShield.switchFailed'));
    } finally {
      if (requestRef.current === controller) {
        requestRef.current = null;
        if (mountedRef.current) setPending(false);
      }
    }
  };

  const selectTier = (next: StewardRuntimeProfile, close: () => void) => {
    if (locked || next === profile) return;
    if (next === 'trusted_owner') {
      if (!trustedSupported) return;
      setError(null);
      setConfirming(true);
      return;
    }
    // Downgrade applies immediately.
    setConfirming(false);
    void runSwitch('restricted', close);
  };

  return (
    <Popover
      label={t('statusPanel.permission')}
      triggerClassName={`tool-btn icon-only composer-permission steward-permission-trigger${trusted ? ' warn' : ''}`}
      triggerLabel={label}
      triggerTitle={label}
      triggerBusy={pending}
      triggerData={{ 'data-steward-permission-trigger': 'true' }}
      panelClassName="permission-shield-panel steward-permission-panel"
      trigger={<Icon size={17} />}
      onOpen={() => { setError(null); }}
      onOpenChange={open => {
        if (!open) {
          // Closing discards a half-finished escalation so reopening never shows a
          // stale confirmation (and its direct runSwitch call) against old context.
          setConfirming(false);
          setError(null);
        }
      }}
    >
      {close => (
        <div className="permission-shield-card steward-permission-card" data-testid="steward-permission-card">
          <div className="pop-title">{t('statusPanel.permission')}</div>
          {busy ? (
            <p className="permission-shield-hint steward-permission-lock-hint" role="status">
              {t('loopx.permissionShield.busyLocked')}
            </p>
          ) : null}
          <div className="steward-profile-tiers" role="radiogroup" aria-label={t('statusPanel.permission')}>
            <button
              type="button"
              role="menuitemradio"
              aria-checked={profile === 'restricted'}
              aria-disabled={locked || undefined}
              data-steward-tier="restricted"
              className={`pop-item permission-profile-row${profile === 'restricted' ? ' is-current' : ''}${pending ? ' is-pending' : ''}`}
              disabled={locked}
              onClick={() => selectTier('restricted', close)}
            >
              <span className="pop-item-icon"><IconShield size={18} /></span>
              <span className="pop-item-text">
                <span className="pop-item-label">{t('loopx.permissionShield.stewardRestrictedTitle')}</span>
                <span className="pop-item-hint">{t('loopx.permissionShield.stewardRestrictedHint')}</span>
              </span>
              {profile === 'restricted' && <span className="pop-item-check"><IconCheck size={16} /></span>}
            </button>
            <button
              type="button"
              role="menuitemradio"
              aria-checked={trusted}
              aria-disabled={locked || !trustedSupported || undefined}
              data-steward-tier="trusted_owner"
              className={`pop-item permission-profile-row warn${trusted ? ' is-current' : ''}${pending ? ' is-pending' : ''}`}
              disabled={locked || !trustedSupported}
              onClick={() => selectTier('trusted_owner', close)}
            >
              <span className="pop-item-icon"><IconShieldAlert size={18} /></span>
              <span className="pop-item-text">
                <span className="pop-item-label">{t('loopx.permissionShield.stewardTrustedTitle')}</span>
                <span className="pop-item-hint">{t('loopx.permissionShield.stewardTrustedHint')}</span>
              </span>
              {trusted && <span className="pop-item-check"><IconCheck size={16} /></span>}
            </button>
          </div>
          {!trustedSupported ? (
            <p className="permission-shield-hint steward-permission-executor-hint" role="note">
              {t('loopx.permissionShield.executorLimited')}
            </p>
          ) : null}
          {confirming ? (
            <div className="permission-full-confirm steward-escalation-confirm" data-testid="steward-escalation-confirm">
              <p className="permission-full-note">
                <IconShieldAlert size={16} />
                <span>{t('loopx.permissionShield.escalateNote')}</span>
              </p>
              <div className="permission-full-actions">
                <button type="button" className="ghost" data-testid="steward-escalation-cancel"
                  disabled={pending} onClick={() => { setConfirming(false); setError(null); }}>
                  {t('common.cancel')}
                </button>
                <button type="button" className="permission-full-allow" data-testid="steward-escalation-confirm-btn"
                  disabled={locked || !trustedSupported} onClick={() => void runSwitch('trusted_owner', close)}>
                  {pending ? t('loopx.permissionShield.switching') : t('loopx.permissionShield.confirmTrusted')}
                </button>
              </div>
            </div>
          ) : null}
          {pending && !confirming ? (
            <p className="permission-shield-hint" role="status">{t('loopx.permissionShield.switching')}</p>
          ) : null}
          {error ? <p className="permission-shield-alert" role="alert">{error}</p> : null}
        </div>
      )}
    </Popover>
  );
}
