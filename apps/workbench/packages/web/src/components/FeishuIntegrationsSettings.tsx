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
 * 1. Core Steward & Workspace Bridge (`LoopxLarkBridgeSettings`): connections, their status, lifecycle
 * 2. Workbench Feishu Private Chat Bot (`FeishuSettingsDialog`)
 * 3. Personal Feishu Signal Capture (direct entry to `assistant/lark`, read-only signal capture)
 */
export function FeishuIntegrationsSettings({
  api,
  agents,
  token,
  hostId,
  failed,
  focusSection,
  subview,
  onNavigate,
}: {
  api: Api;
  agents: AgentInfo[];
  token: string | undefined;
  hostId: string | null;
  failed: boolean;
  focusSection: FeishuIntegrationsSectionId | null;
  subview: 'assistant-lark' | null;
  onNavigate: (path: string) => void;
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
            <div className="settings-group-heading">
              <div className="settings-group-title-row">
                <h3 className="settings-group-title">{t('feishuIntegrations.group.bridge')}</h3>
                <span className="settings-group-badge is-recommended" data-testid="feishu-group-badge-bridge">
                  {t('feishuIntegrations.badge.bridge')}
                </span>
              </div>
              <p className="settings-group-desc">{t('feishuIntegrations.hint.bridge')}</p>
            </div>
          </div>
          <LoopxLarkBridgeSettings key={`${hostId}:${token}`} hostId={hostId} token={token} failed={failed} onManageNotify={() => onNavigate('notifications/steward')} />
        </section>

        <div
          className={`settings-group-block${focusSection === 'bot' ? ' is-focused' : ''}`}
          data-settings-group="bot"
        >
          <div className="settings-group-head">
            <div className="settings-group-heading">
              <div className="settings-group-title-row">
                <h3 className="settings-group-title">{t('feishuIntegrations.group.bot')}</h3>
                <span className="settings-group-badge" data-testid="feishu-group-badge-bot">
                  {t('feishuIntegrations.badge.bot')}
                </span>
              </div>
              <p className="settings-group-desc">{t('feishuIntegrations.hint.bot')}</p>
            </div>
          </div>
          <FeishuSettingsDialog api={api} agents={agents} />
        </div>

        <section
          className={`settings-group-block${focusSection === 'signals' ? ' is-focused' : ''}`}
          data-settings-group="signals"
          aria-label={t('feishuIntegrations.group.signals')}
        >
          <div className="settings-group-head">
            <div className="settings-group-heading">
              <div className="settings-group-title-row">
                <h3 className="settings-group-title">{t('feishuIntegrations.group.signals')}</h3>
                <span className="settings-group-badge" data-testid="feishu-group-badge-signals">
                  {t('feishuIntegrations.badge.signals')}
                </span>
              </div>
              <p className="settings-group-desc">{t('feishuIntegrations.hint.signals')}</p>
            </div>
          </div>
          <div className="personal-setting-line feishu-signals-row" data-testid="feishu-signals-entry">
            <span>{t('feishuIntegrations.signals.title')}</span>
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
