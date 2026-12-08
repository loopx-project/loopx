import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api } from '../api';
import { t } from '../i18n';
import {
  fetchLarkBridgeSnapshot,
  isBridgeListenerLive,
  type LarkBridgeSnapshot,
  type LarkListenerStatus,
} from '../loopx/lark-bridge';
import type { LoopxGoal, LoopxNotification } from '../loopx/status';
import type { NotificationsSectionId } from '../settings-routes';
import { BrowserNotifyControl, GoalGroupNotifyList } from './LoopxNotifySettings';
import { SettingsSection } from './PageNavigation';
import { PushSettingsPanel } from './PushSettingsDialog';
import { StewardLarkNotifyControls } from './StewardLarkNotifyControls';

function listenerTone(status: LarkListenerStatus): 'live' | 'warn' | 'muted' {
  if (isBridgeListenerLive(status)) return 'live';
  if (status === 'starting' || status === 'retrying') return 'warn';
  return 'muted';
}

/**
 * Consolidated Notifications settings page (4 orthogonal groups):
 * 1. Browser alerts
 * 2. Steward Feishu notifications (Core owner_attention + monitor/report)
 * 3. Goal Feishu group notifications
 * 4. Local session push (Workbench PushSettings + presets + optional quietHours & Held viewer)
 */
export function NotificationsSettings({
  api,
  token,
  goals,
  notifications,
  failed,
  onChanged,
  focusSection,
  onNavigate,
}: {
  api: Api;
  token: string | undefined;
  goals: LoopxGoal[];
  notifications: LoopxNotification[];
  failed: boolean;
  onChanged: () => void;
  focusSection: NotificationsSectionId | null;
  onNavigate: (path: string) => void;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  const [bridgeSnap, setBridgeSnap] = useState<LarkBridgeSnapshot | null>(null);
  const [bridgeLoading, setBridgeLoading] = useState(!failed);
  const [bridgeError, setBridgeError] = useState<string | null>(null);
  const [bridgeBusy, setBridgeBusy] = useState(false);
  const [feishuChatEnabled, setFeishuChatEnabled] = useState(false);

  const loadBridge = useCallback(async (signal?: AbortSignal) => {
    setBridgeLoading(true);
    setBridgeError(null);
    try {
      const snap = await fetchLarkBridgeSnapshot(token, signal);
      if (signal?.aborted) return;
      setBridgeSnap(snap);
    } catch (err) {
      if (signal?.aborted) return;
      setBridgeError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!signal?.aborted) setBridgeLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (failed) {
      setBridgeLoading(false);
      return;
    }
    const controller = new AbortController();
    void loadBridge(controller.signal);
    return () => controller.abort();
  }, [failed, loadBridge]);

  useEffect(() => {
    let active = true;
    void api
      .feishuSettings()
      .then((settings) => {
        if (active) setFeishuChatEnabled(settings.enabled === true);
      })
      .catch(() => {
        if (active) setFeishuChatEnabled(false);
      });
    return () => {
      active = false;
    };
  }, [api]);

  useEffect(() => {
    if (!focusSection || !rootRef.current) return;
    const target = rootRef.current.querySelector<HTMLElement>(`[data-settings-group="${focusSection}"]`);
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'start' });
    }
  }, [focusSection]);

  const stewardConnections = (bridgeSnap?.connections ?? [])
    .filter((conn) => conn.contextKind === 'steward' && conn.audience === 'owner')
    .sort((a, b) => {
      const aPrimary = bridgeSnap?.appStewardBindingId === a.bindingId ? 0 : 1;
      const bPrimary = bridgeSnap?.appStewardBindingId === b.bindingId ? 0 : 1;
      return aPrimary - bPrimary;
    });

  const anyStewardAutoNotifyEnabled = stewardConnections.some(
    (conn) => conn.ownerAttention?.available && conn.ownerAttention.enabled,
  );

  return (
    <SettingsSection title={t('notifications.title')} className="notifications-page">
      <div ref={rootRef} className="settings-consolidated-groups">
        <section
          className={`settings-group-block${focusSection === 'browser' ? ' is-focused' : ''}`}
          data-settings-group="browser"
          aria-label={t('notifications.group.browser')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('notifications.group.browser')}</h3>
          </div>
          <BrowserNotifyControl />
        </section>

        <section
          className={`settings-group-block${focusSection === 'steward' ? ' is-focused' : ''}`}
          data-settings-group="steward"
          aria-label={t('notifications.group.steward')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('notifications.group.steward')}</h3>
            <div className="settings-actions-inline">
              {!failed && (
                <button
                  type="button"
                  className="ghost"
                  disabled={bridgeLoading || bridgeBusy}
                  onClick={() => void loadBridge()}
                >
                  {t('loopx.bridge.refresh')}
                </button>
              )}
              <button
                type="button"
                className="text-btn"
                onClick={() => onNavigate('feishu-integrations/bridge')}
              >
                {t('notifications.manageStewardBridge')}
              </button>
            </div>
          </div>

          {failed && (
            <p className="personal-warning" role="alert">
              {t('loopx.bridge.coreDown')}
            </p>
          )}
          {!failed && bridgeError && (
            <p className="personal-warning" role="alert">
              {bridgeError}{' '}
              <button type="button" className="ghost" onClick={() => void loadBridge()}>
                {t('common.retry')}
              </button>
            </p>
          )}
          {!failed && bridgeLoading && !bridgeSnap && <p role="status">{t('common.loading')}</p>}

          {!failed && bridgeSnap && stewardConnections.length === 0 && (
            <div className="settings-empty-action" data-testid="notifications-steward-empty">
              <p className="loopx-notify-note">{t('notifications.stewardNotConnected')}</p>
              <button
                type="button"
                className="ghost"
                onClick={() => onNavigate('feishu-integrations/bridge')}
              >
                {t('notifications.connectStewardBridge')}
              </button>
            </div>
          )}

          {!failed && bridgeSnap && stewardConnections.length > 0 && (
            <ul className="loopx-bridge-list">
              {stewardConnections.map((conn) => {
                const isPrimary = bridgeSnap.appStewardBindingId === conn.bindingId;
                const tone = listenerTone(conn.listenerStatus);
                return (
                  <li key={conn.bindingId} className="loopx-bridge-row" data-steward-notify-row={conn.bindingId}>
                    <div className="loopx-bridge-row-head">
                      <div className="loopx-bridge-row-title">
                        <strong>{conn.projectTitle}</strong>
                        <span className="loopx-bridge-tag">{conn.appRef}</span>
                        {isPrimary && (
                          <span className="loopx-bridge-tag is-accent">{t('loopx.bridge.appStewardActive')}</span>
                        )}
                      </div>
                      <span className={`loopx-bridge-status is-${tone}`} data-listener-status={conn.listenerStatus}>
                        <span className={`loopx-bridge-dot is-${tone}`} aria-hidden="true" />
                        <span>{t(`loopx.bridge.listener.${conn.listenerStatus}` as const)}</span>
                      </span>
                    </div>
                    <StewardLarkNotifyControls
                      conn={conn}
                      revision={bridgeSnap.revision}
                      token={token}
                      busy={bridgeBusy}
                      onBusy={setBridgeBusy}
                      onSnapshot={setBridgeSnap}
                      currentGoalState={{
                        goalConnections: bridgeSnap.goalConnections,
                        goalConnectionsError: bridgeSnap.goalConnectionsError,
                      }}
                    />
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section
          className={`settings-group-block${focusSection === 'goals' ? ' is-focused' : ''}`}
          data-settings-group="goals"
          aria-label={t('notifications.group.goals')}
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('notifications.group.goals')}</h3>
          </div>
          <GoalGroupNotifyList
            token={token}
            goals={goals}
            notifications={notifications}
            failed={failed}
            onChanged={onChanged}
            stewardAutoNotifyEnabled={anyStewardAutoNotifyEnabled}
          />
        </section>

        <div
          className={`settings-group-block${focusSection === 'push' ? ' is-focused' : ''}`}
          data-settings-group="push"
        >
          <div className="settings-group-head">
            <h3 className="settings-group-title">{t('notifications.group.localPush')}</h3>
          </div>
          <PushSettingsPanel
            api={api}
            embedded
            feishuChatEnabled={feishuChatEnabled}
            onOpenFeishuBot={() => onNavigate('feishu-integrations/bot')}
          />
        </div>
      </div>
    </SettingsSection>
  );
}
