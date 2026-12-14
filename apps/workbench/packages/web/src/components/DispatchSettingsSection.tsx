import { useEffect, useMemo, useState } from 'react';
import {
  normalizeDispatchPermissionForAgent,
  resolvePersistedDispatchPreset,
  supportedDispatchPermissionModes,
  type DispatchPresetSettings,
} from '../../../daemon/src/dispatch-presets';
import type { AgentInfo, Api, ModelOption, StewardTaskPermissionMode, Thread } from '../api';
import { t } from '../i18n';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { effortsForModel, ModelPicker } from './Pickers';
import { Popover } from './Popover';
import { EFFORT_LABELS } from '../permissions';
import {
  AgentMark,
  IconAgent,
  IconCheck,
  IconChevron,
  IconEye,
  IconHand,
  IconShield,
  IconShieldAlert,
} from './icons';

function formatPresetChipLabel(
  item: { agent: string; model?: string | null; effort?: string | null },
  agents: readonly AgentInfo[],
  modelsByAgent: Record<string, ModelOption[]>,
): string {
  const agentInfo = agents.find((a) => a.id === item.agent);
  const agentLabel = agentInfo?.label ?? item.agent;
  const modelLabel =
    (modelsByAgent[item.agent] ?? []).find((m) => m.id === item.model)?.label ??
    item.model ??
    t('dispatchPreset.primaryModel');
  const effortLabel = item.effort ? (EFFORT_LABELS[item.effort] ?? item.effort) : null;
  return [agentLabel, modelLabel, effortLabel].filter(Boolean).join(' · ');
}

const GLOBAL_DISPATCH_DEFAULT_ID = 'global_dispatch_default';

export interface DispatchSettingsSectionProps {
  api: Api;
  agents: readonly AgentInfo[];
  modelsByAgent: Record<string, ModelOption[]>;
  threads: readonly Thread[];
  settings: DispatchPresetSettings;
  onSettingsChange: (next: DispatchPresetSettings) => void;
  onNeedModels?: (agentId: string) => void;
}

function permissionLabel(mode: StewardTaskPermissionMode): string {
  if (mode === 'read_only') return t('mainConv.dock.permReadOnly');
  if (mode === 'ask') return t('mainConv.dock.permAsk');
  if (mode === 'full_access') return t('mainConv.dock.permFullAccess');
  return t('mainConv.dock.permAutoEdit');
}

function renderPermissionIcon(mode: StewardTaskPermissionMode, size = 14) {
  if (mode === 'read_only') return <IconEye size={size} />;
  if (mode === 'ask') return <IconHand size={size} />;
  if (mode === 'full_access') return <IconShieldAlert size={size} />;
  return <IconShield size={size} />;
}

/**
 * Settings page owner for remembered task dispatch defaults:
 * manages the global default Agent / Model / Effort / Permission, global auto-dispatch toggle,
 * and clearing per-thread remembered overrides — kept strictly separate from per-task dispatch editing.
 */
export function DispatchSettingsSection({
  api,
  agents,
  modelsByAgent,
  threads,
  settings,
  onSettingsChange,
  onNeedModels,
}: DispatchSettingsSectionProps) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const availableAgents = useMemo(() => {
    const live = agents.filter((a) => !a.hidden && a.available);
    return live.length ? live : agents.filter((a) => !a.hidden);
  }, [agents]);

  const savedGlobal = useMemo(
    () => resolvePersistedDispatchPreset(settings, null),
    [settings],
  );

  const activeAgent = savedGlobal?.agent ?? availableAgents[0]?.id ?? '';
  const activeAgentInfo = agents.find((a) => a.id === activeAgent);
  const selectableAgents =
    !activeAgent || availableAgents.some((a) => a.id === activeAgent)
      ? availableAgents
      : [
          ...availableAgents,
          ...(activeAgentInfo
            ? [activeAgentInfo]
            : [{ id: activeAgent, label: activeAgent, icon: '', available: true, capabilities: {} } as AgentInfo]),
        ];

  const activeModels = activeAgent ? (modelsByAgent[activeAgent] ?? []) : [];
  const activeModel = savedGlobal?.model ?? null;
  const activeEffort = savedGlobal?.effort ?? null;
  const activeEffortFallback = activeAgentInfo?.capabilities?.effortLevels ?? [];
  const supportedPerms = supportedDispatchPermissionModes(activeAgentInfo);
  const activePerm = normalizeDispatchPermissionForAgent(
    savedGlobal?.permissionMode ?? 'auto_edit',
    activeAgentInfo,
  );

  useEffect(() => {
    if (!onNeedModels) return;
    for (const agent of availableAgents) {
      if (agent.capabilities?.modelCatalog !== false) {
        onNeedModels(agent.id);
      }
    }
  }, [availableAgents, onNeedModels]);

  usePageDraft(false, saving);

  const runPatch = async (patch: Parameters<Api['patchDispatchPresets']>[0]) => {
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      const updated = await api.patchDispatchPresets(patch);
      onSettingsChange(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const saveGlobalConfig = (next: {
    agent: string;
    model: string | null;
    effort: string | null;
    permissionMode: StewardTaskPermissionMode;
    autoDispatchWithPreset?: boolean;
  }) => {
    if (!next.agent) return;
    const normalizedPerm = normalizeDispatchPermissionForAgent(
      next.permissionMode,
      agents.find((a) => a.id === next.agent),
    );
    const name = formatPresetChipLabel(next, agents, modelsByAgent) || next.agent;
    void runPatch({
      upsertPreset: {
        id: GLOBAL_DISPATCH_DEFAULT_ID,
        name,
        agent: next.agent,
        model: next.model,
        effort: next.effort,
        permissionMode: normalizedPerm,
      },
      globalDefaultPresetId: GLOBAL_DISPATCH_DEFAULT_ID,
      ...(next.autoDispatchWithPreset !== undefined
        ? { autoDispatchWithPreset: next.autoDispatchWithPreset }
        : {}),
    });
  };

  const handleAgentChange = (nextAgent: string) => {
    const nextAgentInfo = agents.find((a) => a.id === nextAgent);
    const nextModels = modelsByAgent[nextAgent] ?? [];
    const nextEfforts = effortsForModel(nextModels, null, nextAgentInfo?.capabilities?.effortLevels ?? []);
    const nextEffort = activeEffort && nextEfforts.includes(activeEffort) ? activeEffort : null;
    const nextPerm = normalizeDispatchPermissionForAgent(activePerm, nextAgentInfo);
    onNeedModels?.(nextAgent);
    saveGlobalConfig({
      agent: nextAgent,
      model: null,
      effort: nextEffort,
      permissionMode: nextPerm,
    });
  };

  const handleModelChange = (nextModel: string | null) => {
    if (!activeAgent) return;
    const nextEfforts = effortsForModel(activeModels, nextModel, activeEffortFallback);
    const nextEffort = activeEffort && nextEfforts.includes(activeEffort) ? activeEffort : null;
    saveGlobalConfig({
      agent: activeAgent,
      model: nextModel,
      effort: nextEffort,
      permissionMode: activePerm,
    });
  };

  const handleEffortChange = (nextEffort: string | null) => {
    if (!activeAgent) return;
    saveGlobalConfig({
      agent: activeAgent,
      model: activeModel,
      effort: nextEffort,
      permissionMode: activePerm,
    });
  };

  const handlePermissionChange = (nextPerm: StewardTaskPermissionMode) => {
    if (!activeAgent) return;
    saveGlobalConfig({
      agent: activeAgent,
      model: activeModel,
      effort: activeEffort,
      permissionMode: nextPerm,
    });
  };

  const handleAutoDispatchChange = (enabled: boolean) => {
    if (enabled && !savedGlobal && activeAgent) {
      saveGlobalConfig({
        agent: activeAgent,
        model: activeModel,
        effort: activeEffort,
        permissionMode: activePerm,
        autoDispatchWithPreset: true,
      });
      return;
    }
    void runPatch({ autoDispatchWithPreset: enabled });
  };

  const handleResetGlobal = () => {
    void runPatch({ globalDefaultPresetId: null, autoDispatchWithPreset: false });
  };

  const handleClearThread = (threadId: string) => {
    void runPatch({ threadDefault: { threadId, presetId: null } });
  };

  const threadOverrides = useMemo(() => {
    return Object.keys(settings.threadDefaults).map((threadId) => {
      const resolved = resolvePersistedDispatchPreset(settings, threadId);
      const thread = threads.find((item) => item.id === threadId);
      const summary = resolved
        ? `${formatPresetChipLabel(resolved, agents, modelsByAgent)} · ${permissionLabel(resolved.permissionMode)}`
        : settings.threadDefaults[threadId] ?? '';
      return {
        threadId,
        title: thread?.title?.trim() || threadId.slice(0, 8),
        summary,
        autoDirect: settings.autoDispatchByThread?.[threadId] === true,
      };
    });
  }, [agents, modelsByAgent, settings, threads]);

  const hasSavedGlobal = Boolean(savedGlobal || settings.autoDispatchWithPreset);

  return (
    <SettingsSection
      title={t('dispatchSettings.title')}
      hint={t('dispatchSettings.hint')}
      className="dispatch-settings"
    >
      {selectableAgents.length === 0 ? (
        <p className="panel-hint">{t('dispatchPreset.noAgents')}</p>
      ) : (
        <div className="dispatch-settings-block" data-testid="dispatch-settings-section">
          <div className="dispatch-settings-field">
            <span className="dispatch-settings-label">
              {t('planCard.agentLabel')} · {t('planCard.modelLabel')}
            </span>
            <div className="dispatch-settings-composer-bar" data-testid="dispatch-settings-composer-bar">
              <Popover
                label={t('planCard.agentLabel')}
                align="start"
                placement="below"
                panelClassName="dispatch-settings-pop-panel"
                triggerClassName="context-btn agent-btn dispatch-settings-agent-trigger"
                triggerTestId="dispatch-settings-agent"
                disabled={saving}
                trigger={
                  <>
                    {activeAgentInfo?.icon ? (
                      <AgentMark path={activeAgentInfo.icon} size={14} />
                    ) : (
                      <IconAgent size={14} />
                    )}
                    <span>{activeAgentInfo?.label ?? activeAgent}</span>
                    <IconChevron size={12} open />
                  </>
                }
              >
                {(close) => (
                  <>
                    <div className="pop-title">{t('pickers.whichAgent')}</div>
                    {selectableAgents.map((agent) => {
                      const checked = agent.id === activeAgent;
                      return (
                        <button
                          key={agent.id}
                          type="button"
                          role="menuitemradio"
                          aria-checked={checked}
                          className="pop-item compact"
                          data-testid="dispatch-settings-agent-option"
                          data-agent-id={agent.id}
                          onClick={() => {
                            handleAgentChange(agent.id);
                            close();
                          }}
                        >
                          <span className="pop-item-icon">
                            {agent.icon ? <AgentMark path={agent.icon} size={15} /> : <IconAgent size={15} />}
                          </span>
                          <span className="pop-item-text">
                            <span className="pop-item-label">{agent.label}</span>
                          </span>
                          {checked && (
                            <span className="pop-item-check">
                              <IconCheck size={15} />
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </>
                )}
              </Popover>

              <div className="dispatch-settings-model-slot" data-testid="dispatch-settings-model-picker">
                <ModelPicker
                  catalog={activeAgentInfo?.capabilities?.modelCatalog}
                  models={activeModels}
                  model={activeModel === 'default' ? null : activeModel}
                  efforts={activeEffortFallback}
                  effort={activeEffort}
                  quietFor={activeAgentInfo?.label ?? activeAgent}
                  onOpen={() => onNeedModels?.(activeAgent)}
                  onModel={handleModelChange}
                  onEffort={handleEffortChange}
                />
              </div>
            </div>
          </div>

          <div className="personal-setting-line general-setting-line">
            <span>{t('dispatchSettings.defaultPermission')}</span>
            <Popover
              label={t('dispatchSettings.defaultPermission')}
              triggerLabel={t('dispatchSettings.defaultPermission')}
              placement="below"
              align="end"
              triggerClassName="context-btn general-select"
              panelClassName="dispatch-settings-pop-panel"
              triggerTestId="dispatch-settings-permission"
              disabled={saving}
              trigger={
                <>
                  {renderPermissionIcon(activePerm, 14)}
                  <span>{permissionLabel(activePerm)}</span>
                  <IconChevron size={12} open />
                </>
              }
            >
              {(close) =>
                supportedPerms.map((perm) => (
                  <button
                    key={perm}
                    type="button"
                    className="pop-item compact"
                    role="menuitemradio"
                    aria-checked={activePerm === perm}
                    data-testid="dispatch-settings-permission-option"
                    data-permission={perm}
                    onClick={() => {
                      close();
                      handlePermissionChange(perm);
                    }}
                  >
                    <span className="pop-item-icon">{renderPermissionIcon(perm, 15)}</span>
                    <span className="pop-item-label">{permissionLabel(perm)}</span>
                    <span className="pop-item-check">{activePerm === perm && <IconCheck size={14} />}</span>
                  </button>
                ))
              }
            </Popover>
          </div>

          <div className="personal-setting-line">
            <span>
              {t('dispatchSettings.autoDispatch')}
              <small>{t('dispatchSettings.autoDispatchHint')}</small>
            </span>
            <button
              type="button"
              className="personal-switch"
              role="switch"
              aria-label={t('dispatchSettings.autoDispatch')}
              aria-checked={settings.autoDispatchWithPreset}
              data-testid="dispatch-settings-auto-dispatch"
              disabled={saving}
              onClick={() => handleAutoDispatchChange(!settings.autoDispatchWithPreset)}
            >
              <span />
            </button>
          </div>

          {hasSavedGlobal && (
            <div className="dispatch-settings-reset-row">
              <button
                type="button"
                className="ghost dispatch-settings-reset-btn"
                data-testid="dispatch-settings-reset"
                disabled={saving}
                onClick={handleResetGlobal}
              >
                {t('dispatchSettings.resetGlobal')}
              </button>
            </div>
          )}

          {threadOverrides.length > 0 && (
            <div className="dispatch-settings-threads" data-testid="dispatch-settings-threads">
              <h3 className="dispatch-settings-subhead">{t('dispatchSettings.threadOverrides')}</h3>
              <ul className="dispatch-settings-thread-list">
                {threadOverrides.map((item) => (
                  <li key={item.threadId} className="dispatch-settings-thread-row" data-testid="dispatch-settings-thread-row">
                    <div className="dispatch-settings-thread-info">
                      <span className="dispatch-settings-thread-title">{item.title}</span>
                      <span className="dispatch-settings-thread-meta">
                        {item.summary}
                        {item.autoDirect ? ` · ${t('dispatchSettings.threadAutoTag')}` : ''}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="ghost dispatch-settings-clear-btn"
                      data-testid="dispatch-settings-clear-thread"
                      data-thread-id={item.threadId}
                      disabled={saving}
                      onClick={() => handleClearThread(item.threadId)}
                    >
                      {t('dispatchSettings.clear')}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {saving && <p className="sr-only" role="status">{t('general.saving')}</p>}
      {error && <p className="panel-error" role="alert">{error}</p>}
    </SettingsSection>
  );
}
