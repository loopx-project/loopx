import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import type {
  AgentInfo,
  Api,
  FeishuSettings,
  FeishuStatus,
  LarkChannelSettings,
  LarkChannelStatus,
  LarkDiagnostics,
  PushSettings,
} from '../api';
import { t } from '../i18n';
import type { FeishuIntegrationsSectionId } from '../settings-routes';
import { canonicalLarkSurface, deriveUnifiedLarkStatus, type UnifiedLarkFinding } from '../feishu-unified';
import { feishuLine } from '../feishu';
import { fetchLarkBridgeSnapshot, type LarkBridgeSnapshot } from '../loopx/lark-bridge';
import { AssistantSettingsPage } from './AssistantSettingsPage';
import { FeishuSettingsDialog } from './FeishuSettingsDialog';
import { LoopxLarkBridgeSettings } from './LoopxLarkBridgeSettings';
import { SettingsSection } from './PageNavigation';
import { IconChevron } from './icons';

interface HealthInputs {
  bridge: LarkBridgeSnapshot | null;
  feishuSettings: FeishuSettings | null;
  feishuStatus: FeishuStatus | null;
  pushSettings: PushSettings | null;
  larkSettings: LarkChannelSettings | null;
  larkStatus: LarkChannelStatus | null;
  diagnostics: LarkDiagnostics | null;
}

const NO_HEALTH_INPUTS: HealthInputs = {
  bridge: null,
  feishuSettings: null,
  feishuStatus: null,
  pushSettings: null,
  larkSettings: null,
  larkStatus: null,
  diagnostics: null,
};

/** Older/fake/mixed-daemon clients may not implement every optional read; absence is unknown, not an error. */
async function readOptional<T>(api: Api, method: string): Promise<T | null> {
  const candidate = (api as unknown as Record<string, unknown>)[method];
  if (typeof candidate !== 'function') return null;
  try {
    return await (candidate as () => Promise<T>).call(api);
  } catch {
    return null;
  }
}

function useUnifiedHealth(api: Api, token: string | undefined, hostId: string | null, failed: boolean) {
  const [inputs, setInputs] = useState<HealthInputs>(NO_HEALTH_INPUTS);
  const [checking, setChecking] = useState(false);
  const asked = useRef(0);

  const load = useCallback(async () => {
    const ticket = ++asked.current;
    setChecking(true);
    const bridge = failed
      ? Promise.resolve(null)
      : fetchLarkBridgeSnapshot(token, undefined, hostId).catch(() => null);
    const [nextBridge, feishuSettings, feishuStatus, pushSettings, larkSettings, larkStatus, diagnostics] = await Promise.all([
      bridge,
      readOptional<FeishuSettings>(api, 'feishuSettings'),
      readOptional<FeishuStatus>(api, 'feishuStatus'),
      readOptional<PushSettings>(api, 'pushSettings'),
      readOptional<LarkChannelSettings>(api, 'larkChannel'),
      readOptional<LarkChannelStatus>(api, 'larkStatus'),
      readOptional<LarkDiagnostics>(api, 'larkDiagnostics'),
    ]);
    if (ticket !== asked.current) return;
    setInputs({
      bridge: nextBridge,
      feishuSettings,
      feishuStatus,
      pushSettings,
      larkSettings,
      larkStatus,
      diagnostics,
    });
    setChecking(false);
  }, [api, token, hostId, failed]);

  useEffect(() => {
    void load();
    return () => { asked.current++; };
  }, [load]);

  return { inputs, checking, reload: load, setInputs };
}

/**
 * Consolidated Feishu Integrations settings page (3 orthogonal roles):
 * 1. Core Steward & Workspace Bridge (`LoopxLarkBridgeSettings`)
 * 2. Workbench Feishu Bot (`FeishuSettingsDialog`)
 * 3. Personal Feishu Signal Capture (`assistant/lark`, read-only user identity)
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
  const botPanelId = useId();
  const [revealSection, setRevealSection] = useState<FeishuIntegrationsSectionId | null>(null);
  const [botOpen, setBotOpen] = useState<boolean | null>(null);
  const { inputs, checking, reload, setInputs } = useUnifiedHealth(api, token, hostId, failed);
  const unified = useMemo(() => deriveUnifiedLarkStatus(inputs), [inputs]);
  const effectiveFocus = revealSection ?? focusSection;

  const bridgeActive = unified.summary.bridge.active;
  const botConfigured = inputs.feishuStatus?.configured;
  const canAutoCollapseBot = bridgeActive && botConfigured === false && inputs.feishuSettings?.enabled !== true;
  const botExpanded = botOpen ?? !canAutoCollapseBot;
  const canToggleBot = canAutoCollapseBot || botOpen !== null;
  const botLine = feishuLine(inputs.feishuStatus);
  // A same-App pair already explains the busy lease on either named surface; do not repeat it.
  const visibleFindings = unified.findings.filter(finding => {
    if (finding.code !== 'busy-elsewhere') return true;
    return !unified.findings.some(other => other.code === 'same-app-conflict'
      && finding.surfaces.every(surface => other.surfaces.includes(surface)));
  });

  useEffect(() => {
    if (focusSection === 'bot' || inputs.feishuSettings?.enabled === true) setBotOpen(true);
  }, [focusSection, inputs.feishuSettings?.enabled]);

  // Following a new settings route clears a local "reveal" chosen by a health action.
  useEffect(() => { setRevealSection(null); }, [focusSection]);

  useEffect(() => {
    if (subview || !effectiveFocus || !rootRef.current) return;
    const target = rootRef.current.querySelector<HTMLElement>(`[data-settings-group="${effectiveFocus}"]`);
    if (target && typeof target.scrollIntoView === 'function') target.scrollIntoView({ block: 'start' });
  }, [effectiveFocus, subview]);

  const focusGroup = (section: FeishuIntegrationsSectionId) => {
    setRevealSection(section);
    if (section === 'bot') setBotOpen(true);
    const target = rootRef.current?.querySelector<HTMLElement>(`[data-settings-group="${section}"]`);
    if (target && typeof target.scrollIntoView === 'function') target.scrollIntoView({ block: 'start' });
  };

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

  const surfaceLabel = (raw: string | undefined): string => {
    const surface = canonicalLarkSurface(raw);
    switch (surface) {
      case 'bridge': return t('feishuIntegrations.surface.bridge');
      case 'bot': return t('feishuIntegrations.surface.bot');
      case 'signals': return t('feishuIntegrations.surface.signals');
      case 'push': return t('feishuIntegrations.surface.push');
      default: return raw ? raw : t('feishuIntegrations.surface.diagnostic');
    }
  };

  const findingCopy = (finding: UnifiedLarkFinding): string => {
    if (finding.code === 'same-app-conflict') {
      const owners = finding.owners.map(canonicalLarkSurface);
      const a = finding.surfaces[0] ?? owners[0];
      const b = finding.surfaces[1] ?? (finding.surfaces.length === 1 ? owners[1] : undefined) ?? finding.surfaces[0] ?? owners[0];
      return t('feishuIntegrations.health.sameApp', surfaceLabel(a), surfaceLabel(b));
    }
    if (finding.code === 'busy-elsewhere') {
      return t('feishuIntegrations.health.busy', surfaceLabel(finding.surfaces[0]));
    }
    return t(finding.surfaces.includes('push')
      ? 'feishuIntegrations.health.unpinnedPush'
      : 'feishuIntegrations.health.unpinnedSignals');
  };

  return (
    <SettingsSection title={t('feishuIntegrations.title')} className="feishu-integrations-page">
      <div ref={rootRef} className="settings-consolidated-groups">
        {unified.showHealthStrip && <section
          className="feishu-health-strip"
          aria-label={t('feishuIntegrations.health.title')}
          data-testid="feishu-health-strip"
        >
          <div className="feishu-health-head">
            <h3>{t('feishuIntegrations.health.title')}</h3>
            <button type="button" className="text-btn" disabled={checking} onClick={() => void reload()}>
              {t('feishuIntegrations.health.recheck')}
            </button>
          </div>
          <ul>
            {visibleFindings.map(finding => {
              const actions: Array<{ key: string; label: string; run: () => void }> = [];
              const addAction = (key: string, label: string, run: () => void) => {
                if (!actions.some(action => action.key === key)) actions.push({ key, label, run });
              };
              if (finding.surfaces.includes('bridge')) addAction('bridge', t('feishuIntegrations.health.reviewBridge'), () => focusGroup('bridge'));
              if (finding.surfaces.includes('bot')) addAction('bot', t('feishuIntegrations.health.reviewBot'), () => focusGroup('bot'));
              if (finding.surfaces.includes('signals')) addAction('signals', t('feishuIntegrations.health.openSignals'), () => onNavigate('assistant/lark'));
              if (finding.surfaces.includes('push')) addAction('push', t('feishuIntegrations.health.openPush'), () => onNavigate('notifications/push'));
              const identity = finding.appId || finding.profile;
              return <li key={finding.id} data-finding-code={finding.code}>
                <div className="feishu-health-copy">
                  <span>{findingCopy(finding)}</span>
                  {identity && <code className="feishu-health-id">{identity}</code>}
                </div>
                {actions.length > 0 && <div className="feishu-health-actions">
                  {actions.map(action => <button key={action.key} type="button" className="text-btn" onClick={action.run}>{action.label}</button>)}
                </div>}
              </li>;
            })}
          </ul>
        </section>}

        <section
          className={`settings-group-block${effectiveFocus === 'bridge' ? ' is-focused' : ''}`}
          data-settings-group="bridge"
          aria-label={t('feishuIntegrations.group.bridge')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('feishuIntegrations.group.bridge')}</h3>
          </div>
          <p className="settings-group-hint">{t('feishuIntegrations.group.bridgeHint')}</p>
          <LoopxLarkBridgeSettings key={`${hostId}:${token}`} hostId={hostId} token={token} failed={failed} onManageNotify={() => onNavigate('notifications/steward')} />
        </section>

        <section
          className={`settings-group-block${effectiveFocus === 'bot' ? ' is-focused' : ''}`}
          data-settings-group="bot"
          aria-label={t('feishuIntegrations.group.bot')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('feishuIntegrations.group.bot')}</h3>
            {canToggleBot && <button
              type="button"
              className="text-btn feishu-group-toggle"
              aria-expanded={botExpanded}
              aria-controls={botPanelId}
              onClick={() => setBotOpen(current => !(current ?? !canAutoCollapseBot))}
            >
              {t(botExpanded ? 'feishuIntegrations.bot.hide' : 'feishuIntegrations.bot.show')}
              <IconChevron size={12} open={botExpanded} />
            </button>}
          </div>
          <p className="settings-group-hint">{t('feishuIntegrations.group.botHint')}</p>
          {!botExpanded && <p className={`feishu-bot-summary${botLine?.warn ? ' personal-warning' : ''}`}>
            {botConfigured === false ? t('feishuIntegrations.bot.setupNeeded') : botLine?.text}
          </p>}
          <div id={botPanelId} className="feishu-bot-panel" hidden={!botExpanded}>
            <FeishuSettingsDialog
              api={api}
              agents={agents}
              onSaved={next => {
                setInputs(current => ({ ...current, feishuSettings: next }));
                void reload();
              }}
            />
          </div>
        </section>

        <section
          className={`settings-group-block${effectiveFocus === 'signals' ? ' is-focused' : ''}`}
          data-settings-group="signals"
          aria-label={t('feishuIntegrations.group.signals')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('feishuIntegrations.group.signals')}</h3>
          </div>
          <p className="settings-group-hint">{t('feishuIntegrations.group.signalsHint')}</p>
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
