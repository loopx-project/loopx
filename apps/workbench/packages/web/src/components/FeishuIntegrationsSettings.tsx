import { useEffect, useRef } from 'react';
import type { AgentInfo, Api } from '../api';
import { t } from '../i18n';
import type { FeishuIntegrationsSectionId } from '../settings-routes';
import { AssistantSettingsPage } from './AssistantSettingsPage';
import { FeishuSettingsDialog } from './FeishuSettingsDialog';
import { LoopxLarkBridgeSettings } from './LoopxLarkBridgeSettings';
import { SettingsSection } from './PageNavigation';

/**
 * Consolidated Feishu Integrations settings page (3 orthogonal groups):
 * 1. Core Steward & Workspace Bridge (`LoopxLarkBridgeSettings`, including P0-2 controls)
 * 2. Workbench Feishu Private Chat Bot (`FeishuSettingsDialog`)
 * 3. Personal Feishu Signal Capture (direct entry to `assistant/lark`, read-only signal capture)
 */
export function FeishuIntegrationsSettings({
  api,
  agents,
  token,
  failed,
  focusSection,
  subview,
  onNavigate,
  onClose,
}: {
  api: Api;
  agents: AgentInfo[];
  token: string | undefined;
  failed: boolean;
  focusSection: FeishuIntegrationsSectionId | null;
  subview: 'assistant-lark' | null;
  onNavigate: (path: string) => void;
  onClose: () => void;
}) {
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (subview || !focusSection || !rootRef.current) return;
    const target = rootRef.current.querySelector<HTMLElement>(`[data-settings-group="${focusSection}"]`);
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'start' });
    }
  }, [focusSection, subview]);

  if (subview === 'assistant-lark') {
    return (
      <AssistantSettingsPage
        api={api}
        agents={agents}
        path="assistant/lark"
        onNavigate={(next) => onNavigate(next === 'assistant' || !next ? 'feishu-integrations' : next)}
        onSave={() => {}}
      />
    );
  }

  return (
    <SettingsSection title={t('feishuIntegrations.title')} className="feishu-integrations-page">
      <div ref={rootRef} className="settings-consolidated-groups">
        <section
          className={`settings-group-block${focusSection === 'bridge' ? ' is-focused' : ''}`}
          data-settings-group="bridge"
          aria-label={t('feishuIntegrations.group.bridge')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('feishuIntegrations.group.bridge')}</h3>
          </div>
          <LoopxLarkBridgeSettings token={token} failed={failed} embedded />
        </section>

        <div
          className={`settings-group-block${focusSection === 'bot' ? ' is-focused' : ''}`}
          data-settings-group="bot"
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('feishuIntegrations.group.bot')}</h3>
          </div>
          <FeishuSettingsDialog api={api} agents={agents} onClose={onClose} embedded />
        </div>

        <section
          className={`settings-group-block${focusSection === 'signals' ? ' is-focused' : ''}`}
          data-settings-group="signals"
          aria-label={t('feishuIntegrations.group.signals')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('feishuIntegrations.group.signals')}</h3>
          </div>
          <div className="personal-setting-line feishu-signals-row" data-testid="feishu-signals-entry">
            <span>
              {t('feishuIntegrations.signals.title')}
              <small>{t('feishuIntegrations.signals.note')}</small>
            </span>
            <button
              type="button"
              className="ghost"
              onClick={() => onNavigate('assistant/lark')}
            >
              {t('feishuIntegrations.signals.open')}
            </button>
          </div>
        </section>
      </div>
    </SettingsSection>
  );
}
