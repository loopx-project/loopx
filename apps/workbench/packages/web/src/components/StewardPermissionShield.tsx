import { useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import {
  readManagerCapabilities, readStewardPermissionSource, setStewardRuntimeProfile, type StewardRuntimeProfile,
} from '../loopx/manager';
import { IconCheck, IconShield, IconShieldAlert } from './icons';
import { Popover } from './Popover';

type Source = Awaited<ReturnType<typeof readStewardPermissionSource>>;
interface Props {
  token?: string;
  hostId?: string | null;
  sessionId: string;
  profile: StewardRuntimeProfile;
  executorId: string;
  busy: boolean;
  saving: boolean;
  onSavingChange: (saving: boolean) => void;
  onReopen: (expected: StewardRuntimeProfile) => void;
}

export function StewardPermissionShield({
  token, hostId = getLoopxHostId(), sessionId, profile, executorId, busy, saving, onSavingChange, onReopen,
}: Props) {
  const [open, setOpen] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [source, setSource] = useState<Source>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const request = useRef<AbortController | null>(null);

  useLayoutEffect(() => {
    setConfirming(false);
    setError('');
    setSource(undefined);
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    void readStewardPermissionSource(token, hostId, signal).catch(() => null).then(result => {
      if (signal.aborted) return;
      setSource(result);
      if (!result) setError(t('loopx.permissionShield.unverified'));
    });
    return () => controller.abort();
  }, [open, retry, token, hostId, sessionId, executorId, profile]);

  // Closing the menu discards consent, but must not cancel verification of an accepted write.
  useLayoutEffect(() => () => {
    request.current?.abort();
    request.current = null;
    onSavingChange(false);
  }, [token, hostId, sessionId, executorId, profile, onSavingChange]);
  useLayoutEffect(() => {
    if (!busy) return;
    setConfirming(false);
    if (request.current) {
      request.current.abort();
      request.current = null;
      onSavingChange(false);
      setSource(null);
      setError(t('loopx.permissionShield.unverified'));
    }
  }, [busy, onSavingChange]);

  const adapter = source?.caps.adapters.find(row => row.agentId === executorId);
  const trusted = profile === 'trusted_owner';
  const allowed = trusted ? adapter?.restrictedStewardSupported === true
    : adapter?.available && adapter.trustedOwnerStewardSupported === true;
  const current = source?.caps.runtimeProfile;
  const locked = busy || saving || !allowed || current !== profile;
  const rows = [
    { id: 'restricted', title: t('loopx.permissionShield.restricted'), hint: t('loopx.permissionShield.restrictedHint'), Icon: IconShield },
    { id: 'trusted_owner', title: t('loopx.permissionShield.trusted'), hint: t('loopx.permissionShield.trustedHint'), Icon: IconShieldAlert },
  ] as const;
  const active = trusted ? rows[1] : rows[0];
  const label = t('loopx.permissionShield.scope') + ' · ' + active.title;
  const apply = async (next: StewardRuntimeProfile, close: () => void) => {
    if (!source || locked || next === profile || (next === 'trusted_owner' && !confirming) || request.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    request.current = controller;
    onSavingChange(true);
    setConfirming(false);
    try {
      await setStewardRuntimeProfile(token, next, signal, source);
      if (signal.aborted) return;
      const caps = await readManagerCapabilities(token, null, signal, undefined, hostId);
      if (signal.aborted) return;
      if (caps?.runtimeProfile !== next) {
        setSource(null);
        setError(t('loopx.permissionShield.unverified'));
        return;
      }
      close();
      onReopen(next);
    } catch {
      if (signal.aborted) return;
      setSource(null);
      setError(t('loopx.permissionShield.switchFailed'));
    } finally {
      if (request.current === controller) {
        request.current = null;
        onSavingChange(false);
      }
    }
  };

  return <Popover label={t('statusPanel.permission')} triggerLabel={label} triggerTitle={label}
    triggerClassName="tool-btn icon-only composer-permission steward-permission-trigger"
    triggerTestId="steward-permission-trigger" trigger={<active.Icon size={18} />}
    triggerBusy={saving} disabled={saving} panelClassName="steward-permission-panel"
    onOpenChange={setOpen} suspendDismissal={saving}>
    {close => <>
      <div className="pop-title">{t('loopx.permissionShield.scope')}</div>
      {rows.map(({ id, title, hint, Icon }) => <button key={id} type="button" role="menuitemradio"
        data-steward-tier={id} aria-label={title} aria-checked={id === profile} className="pop-item"
        disabled={locked || id === profile} onClick={() => {
          if (locked || id === profile) return;
          if (id === 'trusted_owner') setConfirming(true);
          else void apply(id, close);
        }}>
        <span className="pop-item-icon"><Icon size={18} /></span>
        <span className="pop-item-text">
          <span className="pop-item-label">{title}</span>
          <span className="pop-item-hint">{hint}</span>
        </span>
        {id === profile && <span className="pop-item-check"><IconCheck size={16} /></span>}
      </button>)}
      {error ? <div className="steward-permission-note">
        <span role="alert">{error}</span>
        <button type="button" className="ghost" onClick={() => setRetry(value => value + 1)}>{t('common.retry')}</button>
      </div> : current && current !== profile ? <div className="steward-permission-note">
        <span role="status">{t('loopx.permissionShield.changed')}</span>
        <button type="button" className="ghost" disabled={busy} onClick={() => { close(); onReopen(current); }}>
          {t('loopx.permissionShield.reopen')}
        </button>
      </div> : confirming && !locked ? <div className="steward-permission-note">
        <span>{t('loopx.permissionShield.escalateNote')}</span>
        <div>
          <button type="button" className="ghost" onClick={() => setConfirming(false)}>{t('common.cancel')}</button>
          <button type="button" className="primary" onClick={() => void apply('trusted_owner', close)}>
            {t('loopx.permissionShield.confirmTrusted')}
          </button>
        </div>
      </div> : locked && <div role="status" className="steward-permission-note">
        {saving ? t('loopx.permissionShield.saving') : busy ? t('loopx.permissionShield.busyLocked')
          : !source ? t('common.loading') : t('loopx.permissionShield.executorLimited')}
      </div>}
    </>}
  </Popover>;
}
