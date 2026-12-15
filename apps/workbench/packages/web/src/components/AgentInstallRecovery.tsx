import { useState } from 'react';
import type { AgentInfo, Thread } from '../api';
import { t } from '../i18n';

export type CliInstall = NonNullable<AgentInfo['capabilities']['cliInstall']>;

/**
 * True when the currently open conversation is driven externally by Antigravity desktop App
 * (for example via its built-in language_server + Core binding on macOS) rather than failing to
 * find a required local CLI binary. New drafts and broken custom executable paths keep the full
 * CLI installation/recovery banner so real CLI-missing limits are never hidden.
 */
export function isExternalAppDrivenSession(
  thread: Pick<Thread, 'agent' | 'origin' | 'loopx' | 'loopxInfo'> | null | undefined,
  agent: Pick<AgentInfo, 'id' | 'adapter' | 'available' | 'externalApp' | 'capabilities'> | undefined,
  activeInstallDraft: unknown,
): boolean {
  if (!thread || activeInstallDraft || !agent || agent.available || thread.loopx?.handoff) return false;
  const guide = agent.capabilities.cliInstall;
  if (!guide || 'configuredExecutable' in guide) return false;
  const isAgy = agent.adapter === 'agy' || agent.id === 'agy' || thread.agent === 'agy';
  if (!isAgy) return false;
  if (thread.origin === 'app') return true;
  if (thread.origin === 'cli') return false;
  const basis = thread.loopx?.basis ?? thread.loopxInfo?.basis;
  return basis === 'core' && Boolean(agent.externalApp);
}

export function ExternalAppNotice({ guide }: { guide: Extract<CliInstall, { docs: string }> }) {
  return <div className="notice-row" role="status">
    <span>{t('agentInstall.externalAppDriven', guide.name)}</span>
    <a className="notice-act" href={guide.docs} target="_blank" rel="noreferrer">{t('agentInstall.guide')}</a>
  </div>;
}

export function AgentInstallRecovery({ guide, prepared, canSend, onFill, onRetry }: {
  guide: CliInstall;
  prepared: boolean;
  canSend: boolean;
  onFill: (text: string) => void;
  onRetry: () => Promise<boolean>;
}) {
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const configured = 'configuredExecutable' in guide;
  const prompt = configured
    ? t('agentInstall.configuredPrompt', JSON.stringify(guide.configuredExecutable))
    : t('agentInstall.prompt', guide.name, guide.install, guide.verify);
  const initialDescription = configured ? 'agentInstall.configuredHistory' : 'agentInstall.history';
  const draftDescription = configured
    ? 'agentInstall.recoveryPrepared'
    : canSend ? 'agentInstall.prepared' : 'agentInstall.noAgent';
  const retry = async () => {
    setBusy(true);
    setStatus('');
    try {
      if (!await onRetry()) setStatus(configured
        ? t('agentInstall.configuredStillMissing')
        : t('agentInstall.stillMissing', guide.name));
    } catch {
      setStatus(t('agentInstall.checkFailed'));
    } finally {
      setBusy(false);
    }
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(configured ? prompt : `${guide.install}\n${guide.verify}`);
      setStatus(t(configured ? 'agentInstall.recoveryCopied' : 'agentInstall.copied'));
    } catch {
      setStatus(t(configured ? 'agentInstall.recoveryCopyFailed' : 'agentInstall.copyFailed'));
    }
  };
  return <section className="agent-login-recovery agent-install-recovery">
    <div className="agent-login-required">
      <div role="status">
        <strong>{configured ? t('agentInstall.configuredMissing') : t('agentInstall.missing', guide.name)}</strong>
        {configured && <code className="agent-install-executable">{guide.configuredExecutable}</code>}
        <div className="muted">{t(prepared ? draftDescription : initialDescription)}</div>
      </div>
      <div className="agent-install-actions">
        {!prepared && <button type="button" className="ghost" onClick={() => onFill(prompt)}>{t('agentInstall.fill')}</button>}
        {prepared && !canSend && <button type="button" className="ghost" onClick={() => void copy()}>{t(configured ? 'agentInstall.copyRecovery' : 'agentInstall.copy')}</button>}
        <button type="button" className="ghost" disabled={busy} onClick={() => void retry()}>{t(busy ? 'agentInstall.checking' : 'agentInstall.recheck')}</button>
        {!configured && <a href={guide.docs} target="_blank" rel="noreferrer">{t('agentInstall.guide')}</a>}
      </div>
    </div>
    {status && <div className="agent-install-status muted" role="status">{status}</div>}
  </section>;
}
