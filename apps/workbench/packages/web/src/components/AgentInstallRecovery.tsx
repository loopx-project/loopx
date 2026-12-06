import { useState } from 'react';
import type { AgentInfo } from '../api';
import { t } from '../i18n';

export type CliInstall = NonNullable<AgentInfo['capabilities']['cliInstall']>;

export function AgentInstallRecovery({ guide, prepared, canSend, onFill, onRetry }: {
  guide: CliInstall;
  prepared: boolean;
  canSend: boolean;
  onFill: (text: string) => void;
  onRetry: () => Promise<boolean>;
}) {
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const prompt = t('agentInstall.prompt', guide.name, guide.install, guide.verify);
  const retry = async () => {
    setBusy(true);
    setStatus('');
    try {
      if (!await onRetry()) setStatus(t('agentInstall.stillMissing', guide.name));
    } catch {
      setStatus(t('agentInstall.checkFailed'));
    } finally {
      setBusy(false);
    }
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(`${guide.install}\n${guide.verify}`);
      setStatus(t('agentInstall.copied'));
    } catch {
      setStatus(t('agentInstall.copyFailed'));
    }
  };
  return <section className="agent-login-recovery agent-install-recovery">
    <div className="agent-login-required">
      <div role="status">
        <strong>{t('agentInstall.missing', guide.name)}</strong>
        <div className="muted">{t(prepared
          ? canSend ? 'agentInstall.prepared' : 'agentInstall.noAgent'
          : 'agentInstall.history')}</div>
      </div>
      <div className="agent-install-actions">
        {!prepared && <button type="button" className="ghost" onClick={() => onFill(prompt)}>{t('agentInstall.fill')}</button>}
        {prepared && !canSend && <button type="button" className="ghost" onClick={() => void copy()}>{t('agentInstall.copy')}</button>}
        <button type="button" className="ghost" disabled={busy} onClick={() => void retry()}>{t(busy ? 'agentInstall.checking' : 'agentInstall.recheck')}</button>
        <a href={guide.docs} target="_blank" rel="noreferrer">{t('agentInstall.guide')}</a>
      </div>
    </div>
    {status && <div className="agent-install-status muted" role="status">{status}</div>}
  </section>;
}
